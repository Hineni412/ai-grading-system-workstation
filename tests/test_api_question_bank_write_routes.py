from __future__ import annotations
import gzip
import sqlite3
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from question_bank.database.schema import initialize_database
from question_bank.services.question_write_service import ConfirmedQuestionTag, QuestionBankWriteService, QuestionWriteConflict

from question_bank.database.schema import connect
from question_bank.services.question_read_service import QuestionBankReadService
from question_bank.services.question_write_service import PaperPermanentDeleteSelection
from tests.current_knowledge_support import install_current_knowledge


from question_bank.importers import batch_importer
from question_bank.importers.batch_importer import ScannedPaper
from question_bank.importers.types import ExtractedDocument


@pytest.fixture
def write_seed(
    tmp_path: Path,
) -> tuple[QuestionBankWriteService, int, str]:
    db_path = tmp_path / "question_bank.db"
    initialize_database(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO papers (id, title, import_status)
            VALUES (1, 'Paper', 'success')
            """
        )
        conn.execute(
            """
            INSERT INTO questions (
                id, paper_id, question_number, question_text
            ) VALUES (1, 1, '1', 'Question')
            """
        )
        conn.execute(
            """
            INSERT INTO question_tags (
                question_id, tag_type, tag_value, confidence, source, model_name
            ) VALUES (1, 'knowledge_point', '旧标签', 0.7, 'ai', 'model-x')
            """
        )
        conn.commit()
    service = QuestionBankWriteService(
        db_path,
        data_root=tmp_path / "data",
    )
    return service, 1, service.get_revision(1)


def _load_tags(db_path: Path, question_id: int) -> list[sqlite3.Row]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            """
            SELECT tag_type, tag_value, confidence, source, model_name
            FROM question_tags
            WHERE question_id = ?
            ORDER BY id
            """,
            (question_id,),
        ).fetchall()
    finally:
        conn.close()


def test_replace_tags_conflicts_instead_of_overwriting_newer_state(
    write_seed,
) -> None:
    service, question_id, revision = write_seed
    service.replace_tags(
        question_id,
        expected_revision=revision,
        tags=[ConfirmedQuestionTag("knowledge_point", "一次函数", 1.0)],
    )

    with pytest.raises(QuestionWriteConflict) as caught:
        service.replace_tags(
            question_id,
            expected_revision=revision,
            tags=[ConfirmedQuestionTag("knowledge_point", "二次函数", 1.0)],
        )

    assert caught.value.current_revision != revision
    assert _load_tags(service.db_path, question_id)[0]["tag_value"] == "一次函数"


def _write_client(service: QuestionBankWriteService) -> TestClient:
    from backend.api.app import create_app
    from backend.api.dependencies import get_question_bank_write_service

    app = create_app()
    app.dependency_overrides[get_question_bank_write_service] = lambda: service
    return TestClient(app)


def test_question_delete_and_restore_routes(write_seed) -> None:
    service, question_id, revision = write_seed
    client = _write_client(service)

    deleted = client.request(
        "DELETE",
        f"/api/question-bank/questions/{question_id}",
        json={"expected_revision": revision},
    )
    restored = client.post(
        f"/api/question-bank/questions/{question_id}/restore",
        json={"expected_revision": deleted.json()["revision"]},
    )

    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    assert restored.status_code == 200
    assert restored.json()["deleted"] is False


def test_teacher_type_edit_updates_all_current_point_copies_and_keeps_other_links(write_seed, monkeypatch):
    import json
    from tests.current_knowledge_support import install_current_knowledge
    from question_bank.current_knowledge import CurrentKnowledgeResolver
    from question_bank.question_types import is_type_key
    from question_bank.database.schema import connect
    from question_bank.services.question_write_service import sync_question_type_labels
    from question_bank.solution_evidence.knowledge_links import load_point_links
    service, qid, _ = write_seed
    release_id = install_current_knowledge(service.db_path, taxonomy_revision=11)
    resolver = CurrentKnowledgeResolver.from_active_database(service.db_path)
    types = [node.stable_key for node in resolver.nodes if is_type_key(node.stable_key)][:2]
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume
    from question_bank.training_criteria import QuestionAnalysisInputLoader, solution_evidence_source_content_hash
    volume = curriculum_volume(volume_id='bnu24-math-g8-upper')
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute('UPDATE papers SET grade=?,semester=?,textbook_version=? WHERE id=1', (volume['grade'], volume['semester'], volume['textbook_version']))
        conn.execute("UPDATE questions SET answer_text='TEST-参考答案' WHERE id=?", (qid,))
    question = QuestionAnalysisInputLoader(db_path=service.db_path, data_root=service.data_root).load([qid])[0]
    source_hash = solution_evidence_source_content_hash(question)
    # A successful no-match survives reopening and unrelated standard releases.
    # It is reconsidered only when the question or offered type definitions change.
    from dataclasses import replace
    from types import SimpleNamespace
    from backend.jobs.question_bank_repair import _with_type_contracts, _current_type_review, repair_preview
    from question_bank.taxonomy.governance import TaxonomyGovernance
    from question_bank.training_criteria.adapters import ExistingTagProjectionWriter, OpenAICombinedAnalysisGateway
    from question_bank.training_criteria import CombinedAnalysisRepository, CombinedQuestionAnalysisModule, QuestionAnalysisWorkItem
    governance = TaxonomyGovernance(state_path=service.data_root / 'taxonomy_state.json',
                                    knowledge_graph_db_path=service.db_path)
    scoped_question = replace(question, tagging_context=replace(question.tagging_context, curriculum_volume_id=volume['id']))
    typed_question = _with_type_contracts([scoped_question], service.db_path, governance)[0]
    from question_bank.training_criteria.analysis import PlannedAnalysisBatch
    request_samples = []
    def sample_response(**kwargs):
        request_samples.append(kwargs['kwargs'])
        return SimpleNamespace(output_text='{"results":[]}')
    sample_batch = PlannedAnalysisBatch((typed_question,), 0, 0)
    OpenAICombinedAnalysisGateway(protocol_adapter=SimpleNamespace(responses=sample_response),
        model_name='TEST-model').analyze(sample_batch, operation_id='TEST-old-A', request_id='TEST-old-A-1', projection='both')
    OpenAICombinedAnalysisGateway(protocol_adapter=SimpleNamespace(responses=sample_response),
        model_name='TEST-model', deferred_links=True).analyze(sample_batch, operation_id='TEST-new-A', request_id='TEST-new-A-1', projection='both')
    def request_payload(request):
        return json.loads(request['input'][-1]['content'][0]['text'])
    def knowledge_ids(value):
        if isinstance(value, dict):
            return ([value['id']] if isinstance(value.get('id'), str) else []) + [key for item in value.values() for key in knowledge_ids(item)]
        if isinstance(value, list):
            if value and isinstance(value[0], str) and value[0].startswith(('kp_', 'sk_')):
                return [value[0]]
            return [key for item in value for key in knowledge_ids(item)]
        return []
    old_payload, new_payload = map(request_payload, request_samples)
    old_candidates = knowledge_ids(old_payload['questions'][0]['candidate_contract']['candidates']['knowledge'])
    new_candidates = knowledge_ids(new_payload['questions'][0]['candidate_contract']['candidates']['knowledge'])
    assert all(is_type_key(key) for key in new_candidates) and new_candidates
    assert any(not is_type_key(key) for key in old_candidates)
    assert 'fine_term_links 只能引用' not in new_payload['rules']
    assert 'fine_term_links 只能引用' in old_payload['rules']
    print('TEST-A-request', json.dumps({'old_chars': len(json.dumps(request_samples[0], ensure_ascii=False)),
        'new_chars': len(json.dumps(request_samples[1], ensure_ascii=False)),
        'old_candidates': len(old_candidates), 'new_candidates': len(new_candidates)}))
    tag_writer = ExistingTagProjectionWriter(write_service=service, tagging_service=SimpleNamespace())
    no_match = {'primary_type_id': '', 'secondary_type_ids': [],
                'proposed_type_name': '', 'reason': 'TEST-当前候选不覆盖本题核心任务'}
    model_calls = []

    def analyze_type_response(payload, operation_id, work_question=None):
        from question_bank.training_criteria.repository import AnalysisResponseArchive
        archive = AnalysisResponseArchive(service.data_root)
        def respond(**kwargs):
            assert kwargs['allow_retry'] is False
            model_calls.append(kwargs['request_id'])
            return SimpleNamespace(output_text=json.dumps(payload),
                                   usage={'prompt_tokens': 7, 'completion_tokens': 3, 'total_tokens': 10})
        module = CombinedQuestionAnalysisModule(
            repository=CombinedAnalysisRepository(service.db_path),
            gateway=OpenAICombinedAnalysisGateway(
                protocol_adapter=SimpleNamespace(responses=respond), model_name='TEST-model',
                response_archive=archive, type_only_question_ids=[qid], max_auto_retries=3),
            tag_writer=tag_writer, repair_missing_only=True)
        if operation_id == 'TEST-no-match':
            import sqlite3
            finish = module.repository.record_request_finished
            def fail_after_return(**kwargs):
                import sys
                assert kwargs['status'] == 'succeeded', repr(sys.exception())
                raise sqlite3.OperationalError('database is locked')
            module.repository.record_request_finished = fail_after_return
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                module.analyze_work_items(operation_id=operation_id, work_items=[QuestionAnalysisWorkItem(
                    question=typed_question, analyze_tag=True, analyze_solution_evidence=False,
                    tag_persistence='question_types')])
            assert len(model_calls) == 1
            assert module.gateway.max_auto_retries == 0
            saved = archive.records(operation_id + ':tag')
            assert len(saved) == 1 and json.loads(saved[0]['raw_response']) == payload
            assert saved[0]['state'] == 'received'
            module.repository.record_request_finished = finish
            restarted = CombinedQuestionAnalysisModule(repository=CombinedAnalysisRepository(service.db_path),
                gateway=None, tag_writer=tag_writer, repair_missing_only=True)
            restored = restarted.recover_saved_results(operation_id=operation_id + ':tag',
                questions=[typed_question], response_archive=archive)
            assert restored['model_calls'] == 0 and len(model_calls) == 1
            assert restored['remaining'] == []
            assert restored['request_count'] == 1
            assert restored['usage']['total_tokens'] == 10
            assert saved[0]['type_only_question_ids'] == [qid]
            # A second local recovery does not rewrite or request the completed item.
            again = restarted.recover_saved_results(operation_id=operation_id + ':tag',
                questions=[typed_question], response_archive=archive, type_only_question_ids=[qid])
            assert again['recovered_question_ids'] == [] and len(model_calls) == 1
            # Recovery is a separate job route and never builds a paid service.
            import backend.api.app
            from backend.api.routers.question_bank import recover_tagging_job
            from backend.api.schemas.question_bank import QuestionJobRetryRequest
            from backend.api.app import ApiError
            from backend.jobs.store import JobStore
            from backend.jobs.manager import JobContext
            from backend.jobs.default_handlers import _build_tagging_sync_handler
            recovery_store = JobStore(service.data_root / 'TEST-recovery-jobs.db')
            source_job = recovery_store.create_job('tagging_sync', {'question_ids': [qid]})
            route_manager = SimpleNamespace(store=recovery_store, submit=recovery_store.create_job)
            with pytest.raises(ApiError):
                recover_tagging_job(source_job.id, QuestionJobRetryRequest(), manager=route_manager)
            recovery_store.finish(source_job.id, 'failed')
            with pytest.raises(ApiError):
                recover_tagging_job(source_job.id, QuestionJobRetryRequest(question_ids=[qid + 100]), manager=route_manager)
            local_job = recover_tagging_job(source_job.id, QuestionJobRetryRequest(), manager=route_manager)
            assert recover_tagging_job(source_job.id, QuestionJobRetryRequest(), manager=route_manager).id == local_job.id
            handler = _build_tagging_sync_handler(question_bank_db_path=service.db_path,
                data_root=service.data_root, taxonomy_governance=governance,
                tagging_sync_runner=lambda **kw: pytest.fail('本地恢复不能进入付费分析入口'),
                ai_service_factory=lambda: pytest.fail('本地恢复不能构造模型服务'))
            local_result = handler(JobContext(local_job.id, 'tagging_sync', dict(local_job.payload), recovery_store))
            assert local_result['model_calls'] == 0 and len(model_calls) == 1
            assert local_result['failed_count'] == len(local_result['failures'])
            assert {row['question_id'] for row in local_result['failures']} == set(local_result['failed_question_ids'])
            return restored
        return module.analyze_work_items(operation_id=operation_id, work_items=[
            QuestionAnalysisWorkItem(question=work_question or typed_question, analyze_tag=True,
                analyze_solution_evidence=False, tag_persistence='question_types')])

    # Actual provider shape: array, result wrapper, nested labels and null blanks.
    outcome = analyze_type_response([{'question_id': qid, 'result': {'tag_analysis': {
        'question_type_labels': {**no_match, 'primary_type_id': None, 'proposed_type_name': None,
                                 'confidence': 0.91}}}}],
        'TEST-no-match')
    assert outcome['items'][0]['tag_status'] == 'succeeded'
    assert len(model_calls) == 1
    with connect(service.db_path, data_root=service.data_root) as conn:
        saved = json.loads(conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='tag_status'", (qid,)).fetchone()[0])
        assert saved['reason'] == no_match['reason']
        assert saved['review_source'] == 'model_result'
        assert saved['operation_id'] == 'TEST-no-match:tag'
        saved['release_id'] = 'TEST-previous-release-with-same-types'
        conn.execute("UPDATE question_tags SET tag_value=? WHERE question_id=? AND tag_type='tag_status'", (json.dumps(saved), qid))
    # Conflicting identities, out-of-catalog labels and an empty reason never overwrite saved decisions.
    rejected = analyze_type_response({'question_id': qid, 'result': {
        'question_id': qid + 1, 'question_type_labels': no_match}}, 'TEST-type-conflict')
    assert rejected['items'][0]['tag_status'] == 'failed'
    assert '内外层题号或结果冲突' in rejected['items'][0]['tag_error_detail']
    rejected = analyze_type_response({'results': [{'question_id': qid, 'question_type_labels': {
        **no_match, 'primary_type_id': 'kp_TEST_outside_t99'}}]}, 'TEST-type-outside')
    assert rejected['items'][0]['tag_status'] == 'failed'
    rejected = analyze_type_response({'results': [{'question_id': qid, 'tag_analysis': {
        'question_type_labels': {**no_match, 'primary_type_id': None, 'reason': ''}}}]},
        'TEST-type-no-reason')
    assert rejected['items'][0]['tag_status'] == 'failed'
    assert len(model_calls) == 4
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert json.loads(conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='tag_status'", (qid,)).fetchone()[0]) == saved
    reopened = QuestionAnalysisInputLoader(db_path=service.db_path, data_root=service.data_root).load([qid], curriculum_volume_id=volume['id'])[0]
    reopened = _with_type_contracts([reopened], service.db_path, governance)[0]
    assert _current_type_review(json.dumps(saved), reopened)
    # An old unclassified marker is not evidence of a model no-match decision.
    legacy = {key: value for key, value in saved.items() if key not in {'reason', 'review_source', 'operation_id'}}
    assert not _current_type_review(json.dumps(legacy), reopened)
    assert not _current_type_review(json.dumps({**legacy, 'reason': 'TEST-未归类备注'}), reopened)
    assert not _current_type_review(json.dumps({**saved, 'reason': '  '}), reopened)
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("UPDATE question_tags SET tag_value=? WHERE question_id=? AND tag_type='tag_status'", (json.dumps(legacy), qid))
    legacy_preview = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all', [qid])
    assert legacy_preview['repairable_count'] == 1
    assert legacy_preview['items'][0]['type_pending_reason'] == ''
    assert legacy_preview['items'][0]['blocked_reason'] == ''
    assert legacy_preview['items'][0]['legacy_unclassified'] is True
    assert legacy_preview['items'][0]['no_match'] == {}
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("UPDATE question_tags SET tag_value=? WHERE question_id=? AND tag_type='tag_status'", (json.dumps(saved), qid))
    # 在临时库的活动版本里给八下小节挂一个测试题型，让 junior 候选真正扩大。
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume_contract
    cross_key = 'kp_test_cross_volume_t99'
    with connect(service.db_path, data_root=service.data_root) as conn:
        release_row = conn.execute(
            "SELECT payload_json FROM knowledge_graph_releases WHERE release_id=?",
            (release_id,)).fetchone()
        raw = release_row[0]
        release_payload = json.loads(
            __import__('gzip').decompress(raw) if raw[:2] == b'\x1f\x8b' else raw)
        lower_section = curriculum_volume_contract('bnu24-math-g8-lower')['sections'][0]
        import re as _re
        template_node = next(node for node in release_payload['core_nodes']
                             if _re.fullmatch(r'kp_[a-z0-9_]+_t\d{2}', str(node.get('stable_key') or '')))
        release_payload['core_nodes'].append(
            {**template_node, 'stable_key': cross_key, 'display_name': 'TEST-跨册题型'})
        template_relation = next(rel for rel in release_payload['relations']
                                 if rel.get('relation_type') == 'parent'
                                 and _re.fullmatch(r'kp_[a-z0-9_]+_t\d{2}', str(rel.get('source_key') or '')))
        release_payload['relations'].append({
            **template_relation,
            'relation_key': f'{cross_key}>parent>TEST',
            'source_key': cross_key,
            'target_key': str(lower_section.get('knowledge_id') or lower_section.get('id'))})
        from hashlib import sha256 as _sha256
        release_payload['content_hash'] = _sha256(b'TEST-cross-volume-type').hexdigest()
        packed = json.dumps(release_payload).encode()
        conn.execute("UPDATE knowledge_graph_releases SET payload_json=?, content_hash=? WHERE release_id=?",
                     (__import__('gzip').compress(packed) if raw[:2] == b'\x1f\x8b' else packed,
                      release_payload['content_hash'], release_id))
    resolver = CurrentKnowledgeResolver.from_active_database(service.db_path)
    preview = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all')
    # 路由层预览缓存键必须随写入失效：直接调路由应返回与即时计算相同的清单。
    import backend.api.app  # 先加载 app，避免 routers 包初始化顺序问题
    from backend.api.routers.question_bank import question_repair_preview
    preview_route_manager = SimpleNamespace(
        store=SimpleNamespace(find_latest_job_by_payload=lambda **kwargs: None, list_jobs=lambda **kwargs: ([], 0)))
    preview_route = json.loads(question_repair_preview('all',
        service=QuestionBankReadService(service.db_path, data_root=service.data_root),
        manager=preview_route_manager).body)
    assert preview_route['items'] == preview['items']
    # 本册无匹配不是全范围结论，显式继续时只补缺项。
    assert preview['items'][0]['type_scope'] == 'junior'
    assert 'types' not in preview['items'][0]['no_match']
    assert preview['items'][0]['type_pending_reason'] == ''
    assert preview['items'][0]['legacy_unclassified'] is False
    assert preview['repairable_count'] == 1
    assert not preview['items'][0]['blocked_reason']
    junior_typed = _with_type_contracts(
        [reopened], service.db_path, governance, junior_ids={qid})[0]
    assert junior_typed.taxonomy_contract.get('type_candidate_scope') == 'junior'
    junior_types = {row['id'] for row in junior_typed.taxonomy_contract['candidates']['knowledge']
                    if is_type_key(row['id'])}
    volume_types = {row['id'] for row in reopened.taxonomy_contract['candidates']['knowledge']
                    if is_type_key(row['id'])}
    assert junior_types > volume_types
    assert cross_key in junior_types
    # junior 无匹配结论保存全初中候选指纹，进入新题型储备且不再提交。
    junior_outcome = analyze_type_response([{'question_id': qid, 'result': {'tag_analysis': {
        'question_type_labels': no_match}}}], 'TEST-junior-no-match', junior_typed)
    assert junior_outcome['items'][0]['tag_status'] == 'succeeded'
    pool_preview = repair_preview(QuestionBankReadService(
        service.db_path, data_root=service.data_root), 'all')
    pool_route = json.loads(question_repair_preview('all',
        service=QuestionBankReadService(service.db_path, data_root=service.data_root),
        manager=preview_route_manager).body)
    assert pool_route['items'] == pool_preview['items']
    # junior 无匹配进入储备语义：题型部分不再提交；本题其他缺失仍可补，故不整体阻断。
    assert 'AI 已核对全初中候选题型' in pool_preview['items'][0]['no_match']['types']
    assert pool_preview['items'][0]['type_scope'] == 'volume'
    assert pool_preview['items'][0]['blocked_reason'] == ''
    assert not ('types' in pool_preview['items'][0]['missing']
                and 'types' not in pool_preview['items'][0]['no_match'])
    # 不带 allow_cross_volume 的直存仍拒绝跨册首题型。
    from question_bank.services.question_write_service import sync_question_type_labels
    upper_section = curriculum_volume_contract(volume['id'])['sections'][0]
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("INSERT OR REPLACE INTO question_scope_summary "
                     "(question_id, primary_section_id, direct_section_ids_json) VALUES (?, ?, '[]')",
                     (qid, str(upper_section.get('knowledge_id') or upper_section.get('id'))))
    with connect(service.db_path, data_root=service.data_root) as conn, pytest.raises(ValueError, match='current chapter'):
        sync_question_type_labels(conn, qid, cross_key, [], resolver,
                                  source='taxonomy', data_root=service.data_root)
    # junior 合同 + 模型返回跨册题型：写入路径经 allow_cross_volume 保存为首题型。
    matched = analyze_type_response({'question_id': qid, 'result': {'tag_analysis': {
        'question_type_labels': {**no_match, 'primary_type_id': cross_key}}}},
        'TEST-junior-match', junior_typed)
    assert matched['items'][0]['tag_status'] == 'succeeded'
    from question_bank.services.question_skill_index import load_skill_inventory
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT 1 FROM question_tags WHERE question_id=? AND tag_type='knowledge_point' "
                            "AND tag_value=? AND source='taxonomy'", (qid, cross_key)).fetchone()
        assert qid in set(load_skill_inventory(conn)['volumes'][volume['id']])
        # 还原，避免影响后续既有断言。
        conn.execute("DELETE FROM question_tags WHERE question_id=? AND tag_value=?", (qid, cross_key))
        conn.execute("DELETE FROM question_scope_summary WHERE question_id=?", (qid,))
    # Normal later-volume analysis offers and saves earlier-volume types without
    # asking for a second all-junior analysis request.
    cumulative_question = _with_type_contracts([replace(reopened,
        tagging_context=replace(reopened.tagging_context, curriculum_volume_id='bnu24-math-g9-upper'))],
        service.db_path, governance)[0]
    assert cumulative_question.taxonomy_contract['type_candidate_scope'] == 'cumulative'
    assert cross_key in {row['id'] for row in cumulative_question.taxonomy_contract['candidates']['knowledge']}
    assert cross_key not in volume_types
    cumulative_match = analyze_type_response({'question_id': qid, 'question_type_labels': {
        **no_match, 'primary_type_id': cross_key}}, 'TEST-cumulative-match', cumulative_question)
    assert cumulative_match['items'][0]['tag_status'] == 'succeeded'
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT 1 FROM question_tags WHERE question_id=? AND tag_value=?",
                            (qid, cross_key)).fetchone()
        conn.execute("DELETE FROM question_tags WHERE question_id=? AND tag_value=?", (qid, cross_key))
        conn.execute("DELETE FROM question_scope_summary WHERE question_id=?", (qid,))
    changed_question = replace(reopened, tagging_context=replace(reopened.tagging_context, question_text='TEST-新的核心任务'))
    assert not _current_type_review(json.dumps(saved), changed_question)
    changed_contract = reopened.taxonomy_snapshot.to_dict()
    changed_type = next(row for row in changed_contract['candidates']['knowledge'] if is_type_key(row['id']))
    changed_type['definition'] += ' TEST-扩展适用范围'
    assert not _current_type_review(json.dumps(saved), replace(reopened, taxonomy_contract=changed_contract))
    evidence = {'parts': [{'part_id': 'part-1', 'evidence_points': [
        {'evidence_point_id': 'p1', 'target': '原判定点一'}, {'evidence_point_id': 'p2', 'target': '原判定点二'}]}]}
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute('INSERT INTO question_scope_summary(question_id,primary_section_id,direct_section_ids_json) VALUES(?,?,?)', (qid, types[0].rsplit('_t', 1)[0], '[]'))
        conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by,graph_release_id) VALUES(?,?,?,'question-solution-evidence-v2','cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc',?,'approved','combined_model','TEST-type-edit','test',?)",
            ('a' * 64, qid, source_hash, json.dumps(evidence), release_id))
        for point in ('p1', 'p2'):
            conn.execute("INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,weight,source_kind) VALUES(?,?,'part-1',?,?,'direct','sk_TEST','sk_TEST','resolved',0.75,'link_job')", ('a' * 64, qid, point, release_id))
    outcome = analyze_type_response({'question_id': qid, 'result': {'question_type_labels': {
        **no_match, 'primary_type_id': types[1], 'confidence': 0.87}}}, 'TEST-type-match')
    assert outcome['items'][0]['tag_status'] == 'succeeded'
    assert len(model_calls) == 8
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point' AND tag_value LIKE '%_t%'", (qid,)).fetchone()[0] == types[1]
        assert conn.execute("SELECT COUNT(*) FROM question_tags WHERE question_id=? AND tag_type='tag_status'", (qid,)).fetchone()[0] == 0
    # 顶层 {"result": {...}} 没有 question_id 时，整体按单题结果读取。
    outcome = analyze_type_response({'result': {'question_id': qid, 'question_type_labels': {
        **no_match, 'primary_type_id': types[0]}}}, 'TEST-type-result-wrap')
    assert outcome['items'][0]['tag_status'] == 'succeeded'
    assert len(model_calls) == 9
    # 跨章次题型被舍弃并写入说明，不再丢弃整份结果。
    other_chapter_type = next(node.stable_key for node in resolver.nodes
                              if is_type_key(node.stable_key)
                              and not node.stable_key.startswith('kp_bnu24_math_g8_upper_1_'))
    outcome = analyze_type_response({'question_id': qid, 'result': {'question_type_labels': {
        **no_match, 'primary_type_id': types[0], 'secondary_type_ids': [other_chapter_type]}}},
        'TEST-type-cross-chapter')
    item = outcome['items'][0]
    assert item['tag_status'] == 'succeeded'
    assert '已舍弃跨章次题型' in item['type_note']
    assert len(model_calls) == 10
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point' AND tag_value=?", (qid, types[0])).fetchone() is not None
        assert conn.execute("SELECT COUNT(*) FROM question_tags WHERE question_id=? AND (tag_type='secondary_type' OR tag_value=?)", (qid, other_chapter_type)).fetchone()[0] == 0
    revision = service.get_revision(qid)
    response = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': revision, 'primary_type_key': types[0], 'secondary_type_keys': [types[1]]})
    assert response.status_code == 200
    assert response.json()['revision'] != revision
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT COUNT(*) FROM question_tags WHERE question_id=? AND tag_type='tag_status'", (qid,)).fetchone()[0] == 0
        links = load_point_links(service.db_path, ['a' * 64], release_id, connection=conn)['a' * 64]
        assert all({link.stable_key for link in point_links} == {'sk_TEST', types[0]} for point_links in links.values())
        assert all(next(link.weight for link in point_links if link.stable_key == 'sk_TEST') == pytest.approx(0.75 / 1.75) for point_links in links.values())
        assert json.loads(conn.execute('SELECT evidence_json FROM question_solution_evidence_versions').fetchone()[0]) == evidence
        assert conn.execute('SELECT COUNT(*) FROM question_solution_evidence_versions').fetchone()[0] == 1
        sync_question_type_labels(conn, qid, types[1], [], resolver, source='ai')
        assert conn.execute("SELECT tag_value FROM question_tags WHERE tag_type='knowledge_point' AND tag_value LIKE '%_t%' ").fetchone()[0] == types[0]
    conflict = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': revision, 'primary_type_key': types[1], 'secondary_type_keys': []})
    assert conflict.status_code == 409
    invalid = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': response.json()['revision'], 'primary_type_key': types[0], 'secondary_type_keys': [types[0]]})
    assert invalid.status_code == 422

    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("UPDATE question_solution_evidence_versions SET source_content_hash=? WHERE evidence_version_id=?", ('f' * 64, 'a' * 64))
        conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by,graph_release_id) SELECT ?,question_id,?,schema_version,content_hash,evidence_json,'proposed',source_kind,'TEST-current-proposed',created_by,graph_release_id FROM question_solution_evidence_versions WHERE evidence_version_id=?", ('d' * 64, source_hash, 'a' * 64))
        old = [tuple(row) for row in conn.execute('SELECT * FROM evidence_point_knowledge_links WHERE evidence_version_id=?', ('a' * 64,))]
        old_versions = [tuple(row) for row in conn.execute('SELECT * FROM question_solution_evidence_versions')]
    updated = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': service.get_revision(qid), 'primary_type_key': types[1], 'secondary_type_keys': []})
    assert updated.status_code == 200, updated.text
    new_links = load_point_links(service.db_path, ['d' * 64], release_id)['d' * 64]
    assert all({link.stable_key for link in rows} == {types[1]} for rows in new_links.values())
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert [row[0] for row in conn.execute("SELECT tag_value FROM question_tags WHERE tag_type='knowledge_point' AND tag_value LIKE '%_t%' ORDER BY tag_value")] == [types[1]]
        assert [tuple(row) for row in conn.execute('SELECT * FROM evidence_point_knowledge_links WHERE evidence_version_id=?', ('a' * 64,))] == old
        assert [tuple(row) for row in conn.execute('SELECT * FROM question_solution_evidence_versions')] == old_versions

    with connect(service.db_path, data_root=service.data_root) as conn:
        protected_before = [tuple(row) for row in conn.execute("SELECT tag_type,tag_value,confidence,source,model_name FROM question_tags WHERE tag_type IN ('knowledge_point','secondary_type','prerequisite') ORDER BY tag_type,tag_value")]
        links_before = [tuple(row) for row in conn.execute('SELECT * FROM evidence_point_knowledge_links')]
    service.replace_tags(qid, expected_revision=service.get_revision(qid), tags=[
        ConfirmedQuestionTag('ability', '运算能力'), ConfirmedQuestionTag('knowledge_point', 'TEST-非法整题知识点')])
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert [tuple(row) for row in conn.execute("SELECT tag_type,tag_value,confidence,source,model_name FROM question_tags WHERE tag_type IN ('knowledge_point','secondary_type','prerequisite') ORDER BY tag_type,tag_value")] == protected_before
        assert [tuple(row) for row in conn.execute('SELECT * FROM evidence_point_knowledge_links')] == links_before

    # 关键步骤词表规则：客观题判定点不产生缺口、不计入“缺关键步骤”。
    from question_bank.services.question_skill_index import build_skill_snapshot
    from question_bank.solution_evidence.knowledge_links import project_embedded_links
    with connect(service.db_path, data_root=service.data_root) as conn:
        for new_id, number in ((2, '2'), (3, '3')):
            conn.execute("INSERT INTO questions (id, paper_id, question_number, question_text) VALUES (?, 1, ?, 'KeyStepRule')", (new_id, number))
        conn.execute(
            "INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by) VALUES(?,2,?, 'question-solution-evidence-v2',?,?,'approved','combined_model','TEST-skill-gaps','test')",
            ('e' * 64, 'a' * 64, 'b' * 64, json.dumps({'parts': [
                {'part_id': 'part-1', 'response_mode': 'exact_objective',
                 'evidence_points': [{'evidence_point_id': 'o2', 'target': '作答为'}]},
                {'part_id': 'part-2',
                 'evidence_points': [{'evidence_point_id': 's2', 'target': '写出过程'}]},
            ]})),
        )
        conn.execute(
            "INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by) VALUES(?,3,?, 'question-solution-evidence-v2',?,?,'approved','combined_model','TEST-skill-gaps','test')",
            ('f' * 64, 'a' * 64, 'b' * 64, json.dumps({'parts': [
                {'part_id': 'part-1', 'response_mode': 'exact_objective',
                 'evidence_points': [{'evidence_point_id': 'o3', 'target': '作答为'}]},
            ]})),
        )
        snapshot = build_skill_snapshot(conn, service.db_path, service.data_root)
    assert qid not in snapshot['unlinked']
    assert 2 in snapshot['unlinked']
    assert 3 not in snapshot['unlinked']
    assert [gap['point_id'] for gap in snapshot['gap_points'][2]] == ['s2']
    assert 3 not in snapshot['gap_points']
    # A prerequisite skill is already a valid association for the import flow.
    # It keeps its original role and is excluded from paid gap filling.
    prerequisite_skill = next(node.stable_key for node in resolver.nodes if node.stable_key.startswith('sk_'))
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,"
            "evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,weight,source_kind,source_reference) "
            "VALUES(?,2,'part-2','s2',?,'supporting_prerequisite',?,?,'resolved',1.0,'link_job','TEST-prerequisite')",
            ('e' * 64, release_id, prerequisite_skill, prerequisite_skill))
        with_prerequisite = build_skill_snapshot(conn, service.db_path, service.data_root)
    assert with_prerequisite['gap_points'][2][0]['prerequisite_skill_linked'] is True
    assert not with_prerequisite['by_question'].get(2)  # No promotion to a direct training target.
    prerequisite_preview = repair_preview(QuestionBankReadService(service.db_path,
        data_root=service.data_root), 'skills', [2])
    assert prerequisite_preview['items'] == [] and prerequisite_preview['counts']['skills'] == 0
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT role FROM evidence_point_knowledge_links WHERE source_reference='TEST-prerequisite'").fetchone()[0] == 'supporting_prerequisite'
        conn.execute("DELETE FROM evidence_point_knowledge_links WHERE source_reference='TEST-prerequisite'")

    # 内嵌挂接写入同样遵守：客观题点不落 sk、每点最多一条 direct sk。
    embedded = {'parts': [
        {'part_id': 'obj', 'response_mode': 'exact_objective', 'evidence_points': [
            {'evidence_point_id': 'eo', 'fine_term_links': [
                {'fine_term_id': 'sk_TEST', 'role': 'direct',
                 'core_resolution': {'status': 'resolved', 'stable_keys': ['sk_TEST']}}]}]},
        {'part_id': 'subj', 'evidence_points': [
            {'evidence_point_id': 'es', 'fine_term_links': [
                {'fine_term_id': 'sk_TEST', 'role': 'direct',
                 'core_resolution': {'status': 'resolved', 'stable_keys': ['sk_TEST']}},
                {'fine_term_id': 'sk_TEST2', 'role': 'direct',
                 'core_resolution': {'status': 'resolved', 'stable_keys': ['sk_TEST2']}}]}]},
    ]}
    with connect(service.db_path, data_root=service.data_root) as conn:
        project_embedded_links(conn, evidence_version_id='f' * 64, question_id=3,
                               evidence_payload=embedded, default_release_id=release_id)
        rows = conn.execute(
            "SELECT part_id,evidence_point_id,stable_key FROM evidence_point_knowledge_links "
            "WHERE evidence_version_id=? AND role='direct' AND stable_key LIKE 'sk_%' ORDER BY rowid",
            ('f' * 64,)).fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [('subj', 'es', 'sk_TEST')]

    # Appending links must not bypass the same one-direct-step rule.
    from question_bank.solution_evidence.knowledge_links import replace_point_links
    with connect(service.db_path, data_root=service.data_root) as conn:
        before_links = [tuple(r) for r in conn.execute('SELECT * FROM evidence_point_knowledge_links ORDER BY rowid')]
        with pytest.raises(ValueError, match='最多一个直接关键步骤'):
            replace_point_links(conn, evidence_version_id='e' * 64, question_id=2,
                graph_release_id=release_id, points=[{'part_id': 'part-2', 'evidence_point_id': 's2', 'links': [
                    {'term_id': 'sk_TEST', 'role': 'direct'}, {'term_id': 'sk_TEST2', 'role': 'direct'}]}],
                replace=False, refresh_projections=False)
        assert [tuple(r) for r in conn.execute('SELECT * FROM evidence_point_knowledge_links ORDER BY rowid')] == before_links
        replace_point_links(conn, evidence_version_id='e' * 64, question_id=2, graph_release_id=release_id,
            points=[{'part_id': 'part-2', 'evidence_point_id': 's2', 'links': [{'term_id': 'sk_TEST', 'role': 'direct'}]}],
            replace=False, refresh_projections=False, source_reference='TEST-single-step')
        with pytest.raises(ValueError, match='最多一个直接关键步骤'):
            replace_point_links(conn, evidence_version_id='e' * 64, question_id=2, graph_release_id=release_id,
                points=[{'part_id': 'part-2', 'evidence_point_id': 's2', 'links': [{'term_id': 'sk_TEST2', 'role': 'direct'}]}],
                replace=False, refresh_projections=False)
        with pytest.raises(ValueError, match='客观结果点不挂关键步骤'):
            replace_point_links(conn, evidence_version_id='e' * 64, question_id=2, graph_release_id=release_id,
                points=[{'part_id': 'part-1', 'evidence_point_id': 'o2', 'links': [{'term_id': 'sk_TEST', 'role': 'direct'}]}],
                replace=False, refresh_projections=False)
        assert conn.execute("SELECT COUNT(*) FROM evidence_point_knowledge_links WHERE source_reference='TEST-single-step'").fetchone()[0] == 1
        conn.execute("DELETE FROM evidence_point_knowledge_links WHERE source_reference='TEST-single-step'")

    # sk_ 链接不参与小节归属：增删 direct sk 后重算，scope summary 不变。
    from question_bank.solution_evidence.knowledge_links import refresh_question_scope_summary
    scope_fields = ("SELECT question_id,evidence_version_id,graph_release_id,primary_section_id,"
                    "direct_section_ids_json,supporting_max_volume_order,has_cross_chapter_direct"
                    " FROM question_scope_summary WHERE question_id=?")
    with connect(service.db_path, data_root=service.data_root) as conn:
        refresh_question_scope_summary(conn, qid)
        scope_row = tuple(conn.execute(scope_fields, (qid,)).fetchone())
        conn.execute("INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,weight,source_kind) VALUES(?,?,'part-1','p1',?,'direct','sk_NEW','sk_NEW','resolved',9.0,'link_job')", ('a' * 64, qid, release_id))
        conn.execute("DELETE FROM evidence_point_knowledge_links WHERE stable_key='sk_TEST' AND role='direct'")
        refresh_question_scope_summary(conn, qid)
        assert tuple(conn.execute(scope_fields, (qid,)).fetchone()) == scope_row

    # 兼容旧的模型空知识结论；新状态仍把它列为缺细项知识点。
    from backend.jobs.knowledge_link_job import run_knowledge_link_job, _is_fine_knowledge_key
    from backend.jobs.manager import JobContext
    from backend.jobs.question_bank_repair import run_question_bank_repair_job
    from question_bank.training_criteria.analysis import solution_evidence_source_content_hash

    def _seed_link_question(question_id: int, number: str, *, typed: bool, paper_id: int = 1) -> str:
        """完整标签、判定资料与一条 sk_ 链接齐备；唯一缺口是知识点关联。"""
        evidence = {'parts': [{'part_id': 'part-1', 'evidence_points': [
            {'evidence_point_id': f'{number}p1', 'target': 'TEST-待补知识点判定点'}]}]}
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO questions (id, paper_id, question_number, question_text, answer_text, difficulty) VALUES (?, ?, ?, 'TEST-补挂记忆题', 'TEST-参考答案', 5)", (question_id, paper_id, number))
            conn.execute("INSERT INTO question_tags (question_id, tag_type, tag_value, confidence, source) VALUES (?, 'ability', '运算能力', 1.0, 'ai')", (question_id,))
            conn.execute("INSERT INTO question_tags (question_id, tag_type, tag_value, confidence, source) VALUES (?, 'curriculum_section', 'TEST-章节', 1.0, 'ai')", (question_id,))
            conn.execute("INSERT INTO question_tags (question_id, tag_type, tag_value, confidence, source) VALUES (?, 'knowledge_point', ?, 1.0, 'ai')",
                (question_id, types[0] if typed else 'TEST-知识点'))
        loaded = QuestionAnalysisInputLoader(db_path=service.db_path, data_root=service.data_root).load([question_id])[0]
        version_id = f'{question_id:064x}'
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by,graph_release_id) VALUES(?,?,?,'question-solution-evidence-v2',?,?,'approved','combined_model','TEST-link-memory','test',?)",
                (version_id, question_id, solution_evidence_source_content_hash(loaded), version_id, json.dumps(evidence), release_id))
            conn.execute("INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,weight,source_kind) VALUES(?,?,'part-1',?,?,'direct','sk_TEST','sk_TEST','resolved',1.0,'link_job')", (version_id, question_id, f'{number}p1', release_id))
            shared_source = release_id + '-TEST-source'
            conn.execute("INSERT OR IGNORE INTO knowledge_graph_releases(release_id,schema_version,taxonomy_revision,content_hash,payload_json,source_reference,created_by) "
                "VALUES(?,'knowledge-graph-release-v1',11,?,'{}','TEST-inherited-link','test')",
                (shared_source, '0' * 64))
            conn.execute("UPDATE evidence_point_knowledge_links SET graph_release_id=? WHERE evidence_version_id=?", (shared_source, version_id))
            conn.execute("INSERT INTO evidence_link_release_sources(evidence_version_id,question_id,graph_release_id,source_release_id,effective_only) VALUES(?,?,?,?,0)",
                (version_id, question_id, release_id, shared_source))
        return version_id

    store = SimpleNamespace(update_progress=lambda *args, **kwargs: None,
                            is_cancel_requested=lambda job_id: False)
    # 同一次补齐先保存 A，再为同一题执行 B；两个阶段均使用替身。
    from backend.jobs.tagging_sync import run_tagging_sync_job
    from tests.test_session_question_bank_sync_job import _deferred_sync_result
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("INSERT INTO questions(id,paper_id,question_number,question_text,answer_text,question_type) VALUES(9060,1,'9060','TEST-选择正确选项','B','选择题')")
    flow_calls = []
    physical_calls = []
    def flow_response(**kwargs):
        physical_calls.append('A')
        sent = request_payload(kwargs['kwargs'])
        candidates = knowledge_ids(sent['questions'][0]['candidate_contract']['candidates']['knowledge'])
        assert all(is_type_key(key) for key in candidates)
        reply = _deferred_sync_result(sent['questions'][0]['question_id'])
        reply['results'][0]['solution_evidence']['parts'][0]['evidence_points'][0]['fine_term_links'] = []
        reply['results'][0]['question_type_labels'] = {'primary_type_id': candidates[0],
            'secondary_type_ids': [], 'proposed_type_name': '', 'reason': 'TEST-主题型'}
        reply['results'][0]['tag_analysis']['ability_tags'].append('ability_TEST_outside')
        reply['results'][0]['tag_analysis'].update(method_tags=['method_TEST_outside'],
            thought_tags=['thought_TEST_outside'], math_model_tags=['model_TEST_outside'], special_type_tags=['special_TEST_outside'])
        return SimpleNamespace(output_text=json.dumps(reply))
    from question_bank.services.ai_tagging_service import AITaggingService
    flow_service = AITaggingService(env={'QUESTION_BANK_TAGGING_MODEL': 'TEST-model',
        'QUESTION_BANK_TAGGING_API_KEY': 'TEST-not-a-real-key', 'QUESTION_BANK_TAGGING_REVIEW_MODEL': ''},
        protocol_adapter=SimpleNamespace(responses=flow_response), taxonomy_governance=governance)
    def flow_tagging(**kwargs):
        flow_calls.append(('A', kwargs['context'].payload['question_ids']))
        assert 'link_authorization' not in kwargs['context'].payload
        result = run_tagging_sync_job(**kwargs)
        intermediate = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all', [9060])
        assert not set(intermediate['items'][0]['missing']) & {'tags', 'evidence', 'criteria'}, json.dumps(result.get('failures'), ensure_ascii=False)
        return result
    def flow_link_gateway(request):
        physical_calls.append('B')
        return {entry['question_id']: [{'evidence_point_id': point['evidence_point_id'],
            'links': [{'fine_term_id': next(candidate['id'] for candidate in entry['candidates']
                        if _is_fine_knowledge_key(candidate['id'])), 'role': 'direct'}], 'no_match_reason': ''}
            for part in entry['parts'] for point in part['points']] for entry in request['questions']}
    def flow_linking(**kwargs):
        flow_calls.append((kwargs['context'].payload['mode'], kwargs['context'].payload['question_ids']))
        assert kwargs['context'].payload['authorization']['request_limit'] == 2
        return run_knowledge_link_job(**kwargs)
    flow_preview = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all', [9060])
    assert flow_preview['request_plan'] == {'analysis_questions': 1, 'link_questions': 1, 'analysis_requests': 1,
                                            'repair_requests': 1, 'link_requests': 2, 'classification_requests': 1, 'request_limit': 5}
    flow_result = run_question_bank_repair_job(context=JobContext(job_id=889, job_type='question_bank_repair',
        payload={'kind': 'all', 'question_ids': [9060], 'revisions': {'9060': flow_preview['items'][0]['revision']},
                 'request_plan': flow_preview['request_plan']}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        tagging_runner=flow_tagging, link_runner=flow_linking, ai_service_factory=lambda: flow_service,
        link_gateway_factory=lambda: flow_link_gateway, taxonomy_governance=governance)
    assert flow_calls == [('A', [9060]), ('missing_links', [9060])]
    assert physical_calls == ['A', 'B'] and flow_result['remaining'] == []
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert [row[0] for row in conn.execute("SELECT tag_value FROM question_tags WHERE question_id=9060 AND tag_type='ability'")] == ['运算能力']
        assert conn.execute("SELECT COUNT(*) FROM question_tags WHERE question_id=9060 AND tag_type IN ('method','thought','math_model','special_type')").fetchone()[0] == 0
    assert any('已丢弃' in note['message'] and 'ability_TEST_outside' in note['message'] for note in flow_result['notes'])
    # 收到缺特征的返回只修一次；已成功的解题证据不重写。未知结果不修复。
    with connect(service.db_path, data_root=service.data_root) as conn:
        for repair_id in (9061, 9062, 9063):
            conn.execute("INSERT INTO questions(id,paper_id,question_number,question_text,answer_text,question_type) VALUES(?,1,?,'TEST-选择正确选项','B','选择题')",
                (repair_id, str(repair_id)))
    repair_calls = []
    def repair_response(**kwargs):
        repair_calls.append(kwargs['kwargs'])
        sent = request_payload(kwargs['kwargs'])
        result = json.loads(flow_response(**kwargs).output_text)
        if len(repair_calls) == 1 or sent['questions'][0]['question_id'] == 9063:
            del result['results'][0]['tag_analysis']['part_features'][0]['computation']
        if len(repair_calls) == 2:
            question_payload = sent['questions'][0]
            assert question_payload['repair_context']['scopes'] == ['tag']
            assert 'solution_evidence' not in question_payload['repair_context']['previous_result']
            assert question_payload['expected_projection'] == 'tag'
            assert all(is_type_key(key) for key in knowledge_ids(question_payload['candidate_contract']['candidates']['knowledge']))
        return SimpleNamespace(output_text=json.dumps(result))
    repair_service = AITaggingService(env={'QUESTION_BANK_TAGGING_MODEL': 'TEST-model',
        'QUESTION_BANK_TAGGING_API_KEY': 'TEST-not-a-real-key', 'QUESTION_BANK_TAGGING_REVIEW_MODEL': ''},
        protocol_adapter=SimpleNamespace(responses=repair_response), taxonomy_governance=governance)
    repaired = run_tagging_sync_job(context=JobContext(job_id=880, job_type='tagging_sync',
        payload={'question_ids': [9061], 'curriculum_volume_id': volume['id']}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        ai_service_factory=lambda: repair_service, taxonomy_governance=governance)
    assert len(repair_calls) == 2 and repaired['successful_question_ids'] == [9061], repaired
    repair_calls.clear()
    still_missing = run_tagging_sync_job(context=JobContext(job_id=882, job_type='tagging_sync',
        payload={'question_ids': [9063], 'curriculum_volume_id': volume['id']}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        ai_service_factory=lambda: repair_service, taxonomy_governance=governance)
    assert len(repair_calls) == 2 and still_missing['failed_question_ids'] == [9063]
    transport_calls = []
    def transport_failure(**kwargs):
        transport_calls.append(kwargs['request_id'])
        raise TimeoutError('TEST-结果未知')
    transport_service = AITaggingService(env={'QUESTION_BANK_TAGGING_MODEL': 'TEST-model',
        'QUESTION_BANK_TAGGING_API_KEY': 'TEST-not-a-real-key', 'QUESTION_BANK_TAGGING_REVIEW_MODEL': ''},
        protocol_adapter=SimpleNamespace(responses=transport_failure), taxonomy_governance=governance)
    unknown = run_tagging_sync_job(context=JobContext(job_id=881, job_type='tagging_sync',
        payload={'question_ids': [9062], 'curriculum_volume_id': volume['id']}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        ai_service_factory=lambda: transport_service, taxonomy_governance=governance)
    assert len(transport_calls) == 1 and unknown['failed_question_ids'] == [9062]
    # 连续三次渠道故障停止派发，计数跨 A 的不同投影保持；未发送与未知结果分开。
    channel_ids = [9070, 9071, 9072, 9073, 9074]
    for channel_id in channel_ids:
        _seed_link_question(channel_id, str(channel_id), typed=True)
    channel_questions = tuple(replace(typed_question, question_id=channel_id,
        tagging_context=replace(typed_question.tagging_context, question_text='TEST-渠道故障【探究】'),
        taxonomy_contract=typed_question.taxonomy_contract.to_dict()) for channel_id in channel_ids)
    # Paid returns survive local schema/disk failures; neither failure asks the model to repair.
    from unittest.mock import patch
    from backend.schema_migrations import SchemaVersionError
    from question_bank.training_criteria.repository import AnalysisResponseArchive
    storage_questions = tuple(replace(question, tagging_context=replace(question.tagging_context,
        question_text='TEST-保存故障【探究】')) for question in _with_type_contracts(
            QuestionAnalysisInputLoader(db_path=service.db_path, data_root=service.data_root).load(
                channel_ids, curriculum_volume_id=volume['id']),
            service.db_path, governance))
    storage_sends = []
    def storage_response(**kwargs):
        sent = request_payload(kwargs['kwargs'])
        storage_sends.append([item['question_id'] for item in sent['questions']])
        reply = _deferred_sync_result(sent['questions'][0]['question_id'])
        reply['results'][0]['question_type_labels'] = {'primary_type_id': knowledge_ids(
            sent['questions'][0]['candidate_contract']['candidates']['knowledge'])[0],
            'secondary_type_ids': [], 'proposed_type_name': '', 'reason': 'TEST-主题型'}
        return SimpleNamespace(output_text=json.dumps(reply))
    storage_archive = AnalysisResponseArchive(service.data_root)
    storage_tag_writer = ExistingTagProjectionWriter(write_service=service,
        tagging_service=SimpleNamespace(taxonomy_governance=governance))
    def schema_failed(*args, **kwargs):
        raise SchemaVersionError('TEST-newer-database-schema')
    storage_gateway = OpenAICombinedAnalysisGateway(protocol_adapter=SimpleNamespace(responses=storage_response),
        model_name='TEST-model', deferred_links=True, response_archive=storage_archive,
        repair_budget=1)
    storage_module = CombinedQuestionAnalysisModule(repository=CombinedAnalysisRepository(service.db_path),
        gateway=storage_gateway, tag_writer=storage_tag_writer, evidence_writer=SimpleNamespace(write=schema_failed))
    with patch.object(storage_tag_writer, 'write', side_effect=schema_failed):
        storage_result = storage_module.analyze_work_items(operation_id='TEST-local-schema', work_items=[
            QuestionAnalysisWorkItem(question=question, analyze_tag=index < 3,
                                     analyze_solution_evidence=index >= 3)
            for index, question in enumerate(storage_questions)])
    assert storage_sends == [[9070]], storage_result
    assert [item['tag_error_category'] for item in storage_result['items'][:3]] == ['local_storage'] * 3
    assert [item['criteria_error_category'] for item in storage_result['items'][3:]] == ['local_storage'] * 2
    storage_operation = storage_result['operation_ids']['tag']
    assert len(storage_archive.records(storage_operation)) == 1
    assert storage_archive.records(storage_operation)[0]['state'] == 'received'
    restored_storage = storage_module.recover_saved_results(operation_id=storage_operation,
        questions=storage_questions[:1], response_archive=storage_archive)
    assert restored_storage['remaining'] == []
    assert restored_storage['model_calls'] == 0 and restored_storage['recovered_question_ids'] == [9070]
    assert storage_sends == [[9070]]
    storage_sends.clear()
    def disk_failed(*args, **kwargs):
        raise OSError('TEST-disk-save-failed')
    disk_module = CombinedQuestionAnalysisModule(repository=CombinedAnalysisRepository(service.db_path),
        gateway=storage_gateway, tag_writer=storage_tag_writer, evidence_writer=SimpleNamespace(write=disk_failed))
    disk_result = disk_module.analyze(operation_id='TEST-local-disk', questions=storage_questions,
                                     projection='training_criteria')
    assert storage_sends == [[9070]]
    assert [item['criteria_error_category'] for item in disk_result['items']] == ['local_storage'] * 5
    assert storage_archive.records('TEST-local-disk')[0]['state'] == 'received'
    server_calls = []
    def server_unavailable(batch, **kwargs):
        server_calls.append(batch.question_ids)
        error = RuntimeError('TEST-channel-unavailable')
        error.status_code = 503
        raise error
    failed_gateway = SimpleNamespace(analyze=server_unavailable, max_parallel_requests=1, repair_budget=1)
    channel_module = CombinedQuestionAnalysisModule(repository=CombinedAnalysisRepository(service.db_path),
        gateway=failed_gateway, tag_writer=tag_writer)
    channel_result = channel_module.analyze_work_items(operation_id='TEST-channel-pause', work_items=[
        QuestionAnalysisWorkItem(question=question, analyze_tag=True, analyze_solution_evidence=index < 2)
        for index, question in enumerate(channel_questions)])
    assert server_calls == [(9070,), (9071,), (9072,)]
    assert [item['tag_error_category'] for item in channel_result['items']] == [
        'server_transient', 'server_transient', 'server_transient', 'channel_paused', 'channel_paused']
    server_calls.clear()
    from question_bank.training_criteria.analysis import GatewayResponseParseError
    def intermittent_channel(batch, **kwargs):
        if len(server_calls) == 2:
            server_calls.append(batch.question_ids)
            raise GatewayResponseParseError('TEST-json-parse', raw_text='{')
        return server_unavailable(batch, **kwargs)
    reset_module = CombinedQuestionAnalysisModule(repository=CombinedAnalysisRepository(service.db_path),
        gateway=SimpleNamespace(analyze=intermittent_channel, max_parallel_requests=1), tag_writer=tag_writer)
    reset_result = reset_module.analyze(operation_id='TEST-channel-reset', questions=channel_questions, projection='tag')
    assert len(server_calls) == 5 and all(item['tag_error_category'] != 'channel_paused' for item in reset_result['items'])
    server_calls.clear()
    from question_bank.training_criteria import ConfigQuestionAnalysisSource, DeferredCombinedQuestionAnalysisModule
    deferred_channel = DeferredCombinedQuestionAnalysisModule(gateway=failed_gateway).analyze(
        operation_id='TEST-exam-channel-pause', curriculum_volume_id=volume['id'], sources=tuple(
            ConfigQuestionAnalysisSource(f'Q{question.question_id}', question) for question in channel_questions))
    assert server_calls == [(9070,), (9071,), (9072,)]
    assert [failure.category for failure in deferred_channel.failures] == [
        'server_transient', 'server_transient', 'server_transient', 'channel_paused', 'channel_paused']
    link_channel_calls = []
    def link_unavailable(request):
        link_channel_calls.append([entry['question_id'] for entry in request['questions']])
        error = RuntimeError('TEST-channel-unavailable')
        error.status_code = 503
        raise error
    link_paused = run_knowledge_link_job(context=JobContext(job_id=883, job_type='knowledge_link', payload={
        'question_ids': channel_ids, 'mode': 'missing_links', 'batch_size': 1}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=link_unavailable, taxonomy_governance=governance)
    assert link_channel_calls == [[9070], [9071], [9072]]
    assert link_paused['stop_category'] == 'channel_paused' and link_paused['not_sent'] == [9073, 9074]
    assert all(item['category'] == 'channel_paused' for item in link_paused['not_sent_reasons'])
    # A deterministic request rejection must not be repeated on later B batches.
    rejected_calls = []
    def link_rejected(request):
        rejected_calls.append(request)
        error = RuntimeError('TEST-request-rejected')
        error.status_code = 400
        raise error
    rejected = run_knowledge_link_job(context=JobContext(job_id=884, job_type='knowledge_link', payload={
        'question_ids': channel_ids, 'mode': 'missing_links', 'batch_size': 1}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=link_rejected, taxonomy_governance=governance)
    assert len(rejected_calls) == 1 and rejected['requests_sent'] == 1
    assert rejected['stop_category'] == 'invalid_request' and rejected['not_sent'] == channel_ids[1:]
    with patch('backend.jobs.knowledge_link_job.replace_point_links',
               side_effect=sqlite3.IntegrityError('TEST-FOREIGN KEY constraint failed')):
        save_failed = run_knowledge_link_job(context=JobContext(job_id=885, job_type='knowledge_link', payload={
            'question_ids': channel_ids, 'mode': 'missing_links', 'batch_size': 1}, store=store),
            question_bank_db_path=service.db_path, data_root=service.data_root,
            link_gateway=flow_link_gateway, taxonomy_governance=governance)
    assert save_failed['requests_sent'] == 1 and save_failed['repair_requests'] == 0
    assert save_failed['stop_category'] == 'local_storage' and save_failed['not_sent'] == channel_ids[1:]
    assert save_failed['receive_failures'][0]['category'] == 'local_storage'
    assert all(item['reason'] == '本地保存失败，后续关联未发送' for item in save_failed['not_sent_reasons'])
    # 导入接续只创建一个带授权的 B 任务；费用预估变化拒绝提交。
    from backend.jobs.default_handlers import register_default_job_handlers
    from backend.jobs.store import JobStore, TaggingSyncJobRequestConflictError
    from backend.api.routers.question_bank import preview_tagging_job, submit_tagging_sync_job, retry_tagging_sync_job, submit_question_repair
    from backend.api.schemas.question_bank import QuestionTaggingJobRequest, QuestionJobRetryRequest, QuestionRepairJobRequest
    from backend.api.app import ApiError
    chain_store = JobStore(service.data_root / 'TEST-link-chain.db')
    handlers = {}
    chain_manager = SimpleNamespace(store=chain_store, get=chain_store.get_job,
        register=lambda name, handler: handlers.__setitem__(name, handler),
        submit=chain_store.create_job, submit_idempotent_question_repair=lambda payload:
            chain_store.create_idempotent_tagging_sync_job(payload, job_type='question_bank_repair'))
    register_default_job_handlers(chain_manager, db_path=service.db_path, reports_dir=service.data_root / 'reports',
        data_root=service.data_root, question_bank_db_path=service.db_path, taxonomy_governance=governance,
        tagging_sync_runner=lambda **kwargs: {'successful_question_ids': [9060]})
    read_for_chain = QuestionBankReadService(service.db_path, data_root=service.data_root)
    tagging_preview = preview_tagging_job(QuestionTaggingJobRequest(question_ids=[9060], curriculum_volume_id=volume['id']), service=read_for_chain)
    assert tagging_preview['link_plan'] == {'question_count': 1, 'request_limit': 2,
        'completion_version': 1, 'classification_request_limit': 1}
    with pytest.raises(ApiError) as changed_limit:
        submit_tagging_sync_job(QuestionTaggingJobRequest(question_ids=[9060], curriculum_volume_id=volume['id'],
            link_authorization={'confirmed': True, 'question_count': 1, 'request_limit': 1}), service=read_for_chain, manager=chain_manager)
    assert changed_limit.value.status_code == 409
    source_chain = submit_tagging_sync_job(QuestionTaggingJobRequest(question_ids=[9060], curriculum_volume_id=volume['id'],
        link_authorization={**tagging_preview['link_plan'], 'confirmed': True}), service=read_for_chain, manager=chain_manager)
    chain_context = JobContext(source_chain.id, 'tagging_sync', source_chain.payload, chain_store)
    first_chain = handlers['tagging_sync'](chain_context)
    assert handlers['tagging_sync'](chain_context)['link_job_id'] == first_chain['link_job_id']
    linked_job = chain_store.get_job(first_chain['link_job_id'])
    assert linked_job.payload == {'question_ids': [9060], 'mode': 'missing_links', 'source_job_id': source_chain.id,
        'analysis_source_job_id': source_chain.id, 'chapter_type_authorization': None,
        'authorization': {**tagging_preview['link_plan'], 'confirmed': True}}
    chain_store.finish(source_chain.id, 'succeeded', result=first_chain)
    idempotent = {'question_ids': [9060], 'curriculum_volume_id': volume['id'], 'client_request_token': '8' * 32,
        'link_authorization': {'question_count': 1, 'request_limit': 2, 'confirmed': True}}
    chain_store.create_idempotent_tagging_sync_job(idempotent)
    with pytest.raises(TaggingSyncJobRequestConflictError):
        chain_store.create_idempotent_tagging_sync_job({**idempotent, 'link_authorization': None})
    retry_source = chain_store.create_job('tagging_sync', {'question_ids': [9060], 'curriculum_volume_id': volume['id']})
    chain_store.finish(retry_source.id, 'succeeded', result={'retryable': True, 'failed_question_ids': [9060]})
    retried = retry_tagging_sync_job(retry_source.id, QuestionJobRetryRequest(question_ids=[9060],
        link_authorization={'question_count': 1, 'request_limit': 2, 'confirmed': True}), manager=chain_manager)
    assert retried.payload['link_authorization']['request_limit'] == 2
    capped_preview = repair_preview(read_for_chain, 'all')
    cap_item = next(item for item in capped_preview['items'] if item['id'] == 9074)
    from backend.jobs.question_bank_repair import repair_request_plan
    cap_plan = repair_request_plan([cap_item])
    # B 按册别候选集分批：跨册补齐按各册别批数之和授权。
    plan_items = [{'id': 1 + index, 'question_number': str(index), 'missing': ['knowledge_points'],
                   'blocked_reason': '', 'no_match': {},
                   'curriculum_volume_id': 'v2' if index else 'v1'}
                  for index in range(4)]
    assert repair_request_plan(plan_items)['link_requests'] == 4
    assert repair_request_plan([{'id': 1, 'missing': ['types'], 'blocked_reason': ''}], completion=False) == {
        'analysis_questions': 1, 'link_questions': 1, 'analysis_requests': 1, 'repair_requests': 1,
        'link_requests': 2, 'request_limit': 4}
    assert repair_request_plan([{**item, 'curriculum_volume_id': 'v1'}
                                for item in plan_items])['link_requests'] == 2
    with pytest.raises(ApiError) as cap_changed:
        submit_question_repair(QuestionRepairJobRequest(kind='all', question_ids=[9074], revisions={'9074': cap_item['revision']},
            request_plan={**cap_plan, 'request_limit': cap_plan['request_limit'] + 1}, client_request_token='9' * 32),
            service=read_for_chain, manager=chain_manager)
    assert cap_changed.value.status_code == 409
    cap_job = submit_question_repair(QuestionRepairJobRequest(kind='all', question_ids=[9074], revisions={'9074': cap_item['revision']},
        request_plan=cap_plan, client_request_token='9' * 32), service=read_for_chain, manager=chain_manager)
    assert cap_job.payload['request_plan'] == cap_plan
    # B 步同时补知识与技能，逐点理由和原有关联一起保存；补发只覆盖仍缺的题。
    from backend.jobs.knowledge_link_job import _is_fine_knowledge_key, link_request_schema
    link_versions = {key: _seed_link_question(key, str(key), typed=True) for key in (9040, 9041, 9042)}
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("DELETE FROM evidence_point_knowledge_links WHERE question_id IN (9040,9041)")
        for key in (9040, 9041):
            conn.execute("INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,weight,source_kind) VALUES(?,?,'part-1',?,?,'direct',?,?,'resolved',1,'migrated_from_embedded')",
                (link_versions[key], key, f'{key}p1', release_id, types[0], types[0]))
    link_calls = []
    earlier_skill = []
    def combined_link_gateway(request):
        link_calls.append(request)
        results = {}
        for entry in request['questions']:
            key = entry['question_id']
            assert all(not is_type_key(candidate['id']) for candidate in entry['candidates'])
            fine = next(candidate['id'] for candidate in entry['candidates'] if _is_fine_knowledge_key(candidate['id']))
            links = [] if key == 9042 else [{'fine_term_id': fine, 'role': 'direct'}]
            if key == 9040:
                skill = next(candidate['id'] for candidate in entry['candidates']
                    if candidate['id'].startswith('sk_') and 'g7' in candidate.get('volume_id', ''))
                earlier_skill.append(skill)
                links.append({'fine_term_id': skill, 'role': 'direct'})
            point = entry['parts'][0]['points'][0]
            assert point['needs_skill'] is (key in (9040, 9041))
            results[key] = [{'evidence_point_id': point['evidence_point_id'], 'links': links,
                'no_match_reason': '本小节无合适技能：TEST-没有可观察操作候选' if key == 9041 else ''}]
        return results
    combined_links = run_knowledge_link_job(
        context=JobContext(job_id=890, job_type='knowledge_link',
            payload={'mode': 'missing_links', 'question_ids': [9040, 9041, 9042], 'authorization': {'request_limit': 2}}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=combined_link_gateway, taxonomy_governance=governance)
    assert [[entry['question_id'] for entry in request['questions']] for request in link_calls] == [[9040, 9041, 9042], [9042]]
    assert link_calls[1]['round'] == 2 and link_calls[1]['questions'][0]['missing']
    assert combined_links['requests_sent'] == 2 and combined_links['repair_requests'] == 1
    assert combined_links['skill_reason_points'] == 1 and combined_links['not_sent'] == []
    assert any(item['reason_code'] == 'earlier_volume_skill' for item in combined_links['downgraded_links'])
    saved_links = load_point_links(service.db_path, list(link_versions.values()), release_id)
    assert (earlier_skill[0], 'supporting_prerequisite') in {
        (link.stable_key, link.role) for link in saved_links[link_versions[9040]]['9040p1']}
    assert all(types[0] in {link.stable_key for link in saved_links[link_versions[key]][f'{key}p1']} for key in (9040, 9041))
    assert 'sk_TEST' in {link.stable_key for link in saved_links[link_versions[9042]]['9042p1']}
    with connect(service.db_path, data_root=service.data_root) as conn:
        reason = json.loads(conn.execute("SELECT tag_value FROM question_tags WHERE question_id=9041 AND tag_type='tag_status'").fetchone()[0])
    assert reason['part'] == 'skills' and reason['review_source'] == 'model_result'
    assert reason['point_reasons'] == {'9041p1': '本小节无合适技能：TEST-没有可观察操作候选'}
    assert 'no_match_reason' in link_request_schema('missing_links')['properties']['questions']['items']['properties']['points']['items']['required']
    assert 'no_match_reason' not in link_request_schema()['properties']['questions']['items']['properties']['points']['items']['required']
    # A narrow no-match remains pending. One authorized full-field request is
    # shared by reopening/continuing and preserves the existing knowledge/type.
    assert repair_preview(read_for_chain, 'all', [9041])['completion_by_question'][9041]['workflow'] == 'needs_attention'
    full_calls = []
    def full_skill_response(request):
        full_calls.append(request)
        assert request['mode'] == 'intake_completion'
        assert set(request['candidate_catalogs']) == {'skills'}
        assert {(u['field'], u['point_id']) for u in request['questions'][0]['units']} == {('skills', '9041p1')}
        return {9041: [{'field': 'skills', 'point_id': '9041p1', 'term_ids': [], 'role': 'direct',
                        'reason': 'TEST-六册已发布技能均未描述此处的数学操作'}]}
    completed_links = run_knowledge_link_job(context=JobContext(job_id=899, job_type='knowledge_link', payload={
        'mode': 'missing_links', 'question_ids': [9041], 'authorization': {'confirmed': True,
            'completion_version': 1, 'request_limit': 2, 'classification_request_limit': 1}}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=full_skill_response, taxonomy_governance=governance)
    assert completed_links['classification_completion']['requests_sent'] == 1 and len(full_calls) == 1
    assert completed_links['classification_completion']['results'][0]['state'] == 'no_match', completed_links
    again_links = run_knowledge_link_job(context=JobContext(job_id=899, job_type='knowledge_link', payload={
        'mode': 'missing_links', 'question_ids': [9041], 'authorization': {'confirmed': True,
            'completion_version': 1, 'request_limit': 2, 'classification_request_limit': 1}}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=lambda request: pytest.fail('全范围结论不重复收费'), taxonomy_governance=governance)
    assert again_links['classification_completion']['requests_sent'] == 0
    assert {link.stable_key for link in load_point_links(service.db_path, [link_versions[9041]], release_id)[link_versions[9041]]['9041p1']} == {
        link.stable_key for link in saved_links[link_versions[9041]]['9041p1']}
    # One response fills a cross-volume type, point knowledge and ability. The
    # new type's point copy and the pre-existing skill must survive that write.
    from backend.jobs.knowledge_link_job import _complete_intake_classification
    simultaneous_version = _seed_link_question(9050, '9050', typed=False)
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("DELETE FROM question_tags WHERE question_id=9050 AND tag_type='ability'")
    simultaneous_calls = []
    simultaneous_fine = []
    def simultaneous_response(request):
        simultaneous_calls.append(request)
        assert set(request['candidate_catalogs']) == {'types', 'knowledge', 'ability'}
        chosen_fine = next(row['id'] for row in request['candidate_catalogs']['knowledge']
            if row.get('volume_id') == 'bnu24-math-g8-lower')
        simultaneous_fine.append(chosen_fine)
        ability = next(row['id'] for row in request['candidate_catalogs']['ability'] if row['name'] == '运算能力')
        return {9050: [{'field': unit['field'], 'point_id': unit['point_id'], 'role': 'direct', 'reason': '',
            'term_ids': [cross_key if unit['field'] == 'types' else ability if unit['field'] == 'ability' else chosen_fine]}
            for unit in request['questions'][0]['units']]}
    simultaneous = _complete_intake_classification(context=JobContext(job_id=898, job_type='knowledge_link', payload={
        'question_ids': [9050], 'authorization': {'confirmed': True, 'classification_request_limit': 1}}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root, taxonomy_governance=governance,
        link_gateway=simultaneous_response, prior_summary={})
    assert simultaneous['requests_sent'] == 1 and len(simultaneous_calls) == 1
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT tag_value FROM question_tags WHERE question_id=9050 AND tag_type='ability'").fetchone()[0] == '运算能力'
        actual = {(row[0], row[1]) for row in conn.execute('SELECT stable_key,role FROM effective_evidence_point_knowledge_links '
            'WHERE evidence_version_id=? AND graph_release_id=?', (simultaneous_version, release_id))}
        assert {(cross_key, 'direct'), (simultaneous_fine[0], 'direct'), ('sk_TEST', 'direct')} <= actual
    limited_links = run_knowledge_link_job(
        context=JobContext(job_id=891, job_type='knowledge_link', payload={'mode': 'missing_links',
            'question_ids': [9040, 9041, 9042], 'authorization': {'request_limit': 0}}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=lambda request: pytest.fail('达到授权上限后不得发送'), taxonomy_governance=governance)
    assert limited_links['not_sent'] == [9042] and limited_links['requests_sent'] == 0
    link_preview = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root),
        'all', [9040, 9041, 9042])
    link_states = link_preview['completion_by_question']
    assert [link_states[key]['workflow'] for key in (9040, 9041, 9042)] == [
        'complete', 'awaiting_classification', 'needs_attention'], json.dumps(next(row for row in link_preview['items'] if row['id'] == 9041), ensure_ascii=False)
    assert next(item for item in link_preview['items'] if item['id'] == 9042)['attention_reason'] == '缺细项知识点：AI 未给出'
    summary_states = link_preview['completion_summary']
    assert sum(summary_states[key] for key in ('complete_count', 'awaiting_classification_count', 'needs_attention_count')) == 3
    version9043 = _seed_link_question(9043, '9043', typed=True)
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("DELETE FROM evidence_point_knowledge_links WHERE question_id=9043")
        conn.execute("UPDATE question_solution_evidence_versions SET evidence_json=? WHERE evidence_version_id=?",
            (json.dumps({'parts': [{'part_id': 'part-1', 'evidence_points': [
                {'evidence_point_id': '9043p1', 'target': 'TEST-第一步'},
                {'evidence_point_id': '9043p2', 'target': 'TEST-第二步'}]}]}), version9043))
        fine = next(link.stable_key for link in saved_links[link_versions[9041]]['9041p1'] if _is_fine_knowledge_key(link.stable_key))
        conn.execute("INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,weight,source_kind) VALUES(?,9043,'part-1','9043p1',?,'direct',?,?,'resolved',1,'link_job')",
            (version9043, release_id, fine, fine))
        conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source) VALUES(9043,'tag_status',?,'taxonomy')",
            (json.dumps({'status': 'link_unmatched', 'part': 'skills', 'review_source': 'model_result',
                'evidence_version_id': version9043, 'graph_release_id': release_id,
                'point_reasons': {'9043p1': '本小节无合适技能：TEST-边界不覆盖'}}),))
    partial_reason = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all', [9043])['items'][0]
    assert partial_reason['completion']['workflow'] == 'needs_attention'
    assert partial_reason['attention_reason'] == '第 1、2 步没有关联技能，也没有说明'
    assert 'skills' not in partial_reason['no_match']
    # 分批助手：按候选集分组不混批，题数与点数同时封顶，超点数的题单独成批。
    from backend.jobs.knowledge_link_job import _link_batches
    def _points_item(key: str, count: int) -> dict:
        return {'key': key, 'parts': [{'points': [{}] * count}]}
    keyed = _link_batches([_points_item('a', 1), _points_item('b', 1), _points_item('a', 1)],
                          lambda item: item['key'], 8)
    assert [[item['key'] for item in batch] for batch in keyed] == [['a', 'a'], ['b']]
    sized = _link_batches([_points_item('a', 1) for _ in range(3)], lambda item: item['key'], 2)
    assert [len(batch) for batch in sized] == [2, 1]
    pointed = _link_batches([_points_item('a', 50), _points_item('a', 40), _points_item('a', 30)],
                            lambda item: item['key'], 8)
    assert [sum(len(part['points']) for part in item['parts'])
            for batch in pointed for item in batch] == [50, 40, 30]
    oversize = _link_batches([_points_item('a', 10), _points_item('a', 100), _points_item('a', 10)],
                             lambda item: item['key'], 8)
    assert [len(batch) for batch in oversize] == [1, 1, 1]
    assert oversize[1][0]['parts'][0]['points'] == [{}] * 100
    # 不同册别的候选集不混入同一请求。
    g7_volume = curriculum_volume(volume_id='bnu24-math-g7-upper')
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("INSERT INTO papers(id,title,grade,semester,textbook_version,import_status) "
            "VALUES(2,'TEST-七上试卷',?,?,?,'success')",
            (g7_volume['grade'], g7_volume['semester'], g7_volume['textbook_version']))
    _seed_link_question(9057, '9057', typed=True)
    _seed_link_question(9058, '9058', typed=True, paper_id=2)
    _seed_link_question(9059, '9059', typed=True)
    mixed_calls = []
    def mixed_gateway(request):
        mixed_calls.append(request)
        return {entry['question_id']: [{'evidence_point_id': point['evidence_point_id'], 'links': [
            {'fine_term_id': next(candidate['id'] for candidate in entry['candidates']
                if _is_fine_knowledge_key(candidate['id'])), 'role': 'direct'}], 'no_match_reason': ''}
            for part in entry['parts'] for point in part['points']] for entry in request['questions']}
    run_knowledge_link_job(
        context=JobContext(job_id=886, job_type='knowledge_link',
            payload={'mode': 'missing_links', 'question_ids': [9057, 9058, 9059]}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=mixed_gateway, taxonomy_governance=governance)
    assert [[entry['question_id'] for entry in request['questions']] for request in mixed_calls] == [
        [9057, 9059], [9058]]
    per_request_sets = [
        {tuple(sorted(candidate['id'] for candidate in entry['candidates']))
         for entry in request['questions']}
        for request in mixed_calls]
    assert all(len(candidate_sets) == 1 for candidate_sets in per_request_sets)
    assert per_request_sets[0] != per_request_sets[1]
    # 同册题目按题数拆成多个首轮批次后，各批遗留的题合并为一次补发。
    merge_ids = [9051, 9052, 9053, 9054, 9055]
    for merge_id in merge_ids:
        _seed_link_question(merge_id, str(merge_id), typed=True)
    merge_calls = []
    def merge_gateway(request):
        merge_calls.append(request)
        return {entry['question_id']: [{'evidence_point_id': point['evidence_point_id'], 'links': (
            [] if entry['question_id'] in (9051, 9054) else
            [{'fine_term_id': next(candidate['id'] for candidate in entry['candidates']
                if _is_fine_knowledge_key(candidate['id'])), 'role': 'direct'}]),
            'no_match_reason': ''}
            for part in entry['parts'] for point in part['points']] for entry in request['questions']}
    merged = run_knowledge_link_job(
        context=JobContext(job_id=887, job_type='knowledge_link',
            payload={'mode': 'missing_links', 'question_ids': merge_ids, 'batch_size': 2}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=merge_gateway, taxonomy_governance=governance)
    assert [[entry['question_id'] for entry in request['questions']] for request in merge_calls] == [
        [9051, 9052], [9053, 9054], [9055], [9051, 9054]]
    assert merge_calls[3]['round'] == 2
    assert merged['requests_sent'] == 4 and merged['repair_requests'] == 1
    # 首轮发完达到授权上限：池中补发的题记入未发送。
    capped_ids = [9081, 9082, 9083, 9084, 9085]
    for capped_id in capped_ids:
        _seed_link_question(capped_id, str(capped_id), typed=True)
    capped_calls = []
    def capped_gateway(request):
        capped_calls.append(request)
        return {entry['question_id']: [{'evidence_point_id': point['evidence_point_id'], 'links': (
            [] if entry['question_id'] in (9081, 9084) else
            [{'fine_term_id': next(candidate['id'] for candidate in entry['candidates']
                if _is_fine_knowledge_key(candidate['id'])), 'role': 'direct'}]),
            'no_match_reason': ''}
            for part in entry['parts'] for point in part['points']] for entry in request['questions']}
    capped = run_knowledge_link_job(
        context=JobContext(job_id=888, job_type='knowledge_link', payload={'mode': 'missing_links',
            'question_ids': capped_ids, 'batch_size': 2, 'authorization': {'request_limit': 3}}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=capped_gateway, taxonomy_governance=governance)
    assert len(capped_calls) == 3 and capped['requests_sent'] == 3
    assert capped['stop_category'] == 'authorization_limit' and capped['not_sent'] == [9081, 9084]
    assert [item['category'] for item in capped['not_sent_reasons']] == ['authorization_limit'] * 2
    version4 = _seed_link_question(4, '4', typed=True)
    version5 = _seed_link_question(5, '5', typed=False)
    shared_summary = run_knowledge_link_job(
        context=JobContext(job_id=900, job_type='knowledge_link', payload={'mode':'missing_only','question_ids':[4,5]}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=lambda request: pytest.fail('Shared published links must not cause another model call'), taxonomy_governance=governance)
    assert shared_summary['questions_pending'] == 0
    calls = {'gateway': 0, 'link': 0}

    def empty_gateway(request):
        calls['gateway'] += 1
        return {int(entry['question_id']): [
            {'evidence_point_id': point['evidence_point_id'], 'links': []}
            for part in entry['parts'] for point in part['points']]
            for entry in request['questions']}

    summary = run_knowledge_link_job(
        context=JobContext(job_id=901, job_type='knowledge_link',
                           payload={'mode': 'missing_knowledge', 'question_ids': [4, 5]}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=empty_gateway, taxonomy_governance=governance)
    assert calls['gateway'] == 1
    assert sorted(summary['no_match_question_ids']) == [4, 5]
    with connect(service.db_path, data_root=service.data_root) as conn:
        records = {int(row[0]): json.loads(row[1]) for row in conn.execute(
            "SELECT question_id,tag_value FROM question_tags WHERE question_id IN (4,5) AND tag_type='tag_status'")}
    for question_id, version_id in ((4, version4), (5, version5)):
        record = records[question_id]
        assert record['status'] == 'link_unmatched' and record['part'] == 'knowledge_points'
        assert record['review_source'] == 'model_result' and record['point_ids'] == [f'{question_id}p1']
        assert record['evidence_version_id'] == version_id and record['graph_release_id'] == release_id
        assert record['taxonomy_revision'] == governance.snapshot()['revision']
    preview = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all', [4, 5])
    item4 = next(item for item in preview['items'] if item['id'] == 4)
    item5 = next(item for item in preview['items'] if item['id'] == 5)
    assert item4['missing'] == ['knowledge_points'] and 'knowledge_points' not in item4['no_match']
    assert item4['completion']['workflow'] == 'needs_attention' and item4['attention_reason'] == '缺细项知识点：AI 未给出'
    assert 'knowledge_points' not in item5['no_match'] and not item5['blocked_reason']
    assert [item['id'] for item in preview['items'] if not item['blocked_reason']] == [4, 5]
    assert preview['repairable_count'] == 2
    # AI 打标签记录待审新词会推进词表修订号；已核对的无匹配结论不失效。
    revision_before = governance.snapshot()['revision']
    governance.constrain(
        {'knowledge': [], 'proposed_tags': [{'dimension': 'knowledge', 'name': 'TEST-词表建议'}]},
        context={'persist_proposals': True, 'expected_revision': revision_before,
                 'question_ref': '4', 'model': 'TEST'})
    assert governance.snapshot()['revision'] > revision_before
    preview = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all', [4, 5])
    item4 = next(item for item in preview['items'] if item['id'] == 4)
    item5 = next(item for item in preview['items'] if item['id'] == 5)
    assert 'knowledge_points' not in item4['no_match'] and not item4['blocked_reason']
    assert 'knowledge_points' not in item5['no_match']
    assert preview['repairable_count'] == 2
    # 补齐任务仍复核预览：已核对部分不提交，未核对部分（如题型）照常走原流程。
    def unsent_linking(**kwargs):
        calls['link'] += 1
        return {'not_sent': [4], 'stop_category': 'authorization_limit',
            'not_sent_reasons': [{'question_id': 4, 'category': 'authorization_limit',
                                 'reason': '费用授权次数已用完，关联未发送'}]}
    result = run_question_bank_repair_job(
        context=JobContext(job_id=902, job_type='question_bank_repair',
                           payload={'question_ids': [4, 5], 'curriculum_volume_id': volume['id'], 'kind': 'all',
                                    'revisions': {str(item['id']): item['revision'] for item in preview['items']}},
                           store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        tagging_runner=lambda **kwargs: {
            'failures': [{'question_id': 5, 'message': '分析结果未通过保存检查。',
                          'detail': 'TEST-模型返回缺少题型结果。'}]},
        link_runner=unsent_linking,
        ai_service_factory=lambda: None, link_gateway_factory=lambda: empty_gateway,
        taxonomy_governance=governance)
    assert calls['link'] == 1 and calls['gateway'] == 1
    assert next(item['reason'] for item in result['remaining'] if item['id'] == 4) == '费用授权次数已用完，关联未发送'
    assert result['link_not_sent'] == [4] and result['link_stop_category'] == 'authorization_limit'
    assert next(item['reason'] for item in result['remaining'] if item['id'] == 5) == '分析结果未通过保存检查。；TEST-模型返回缺少题型结果。'
    local_stopped = run_question_bank_repair_job(
        context=JobContext(job_id=908, job_type='question_bank_repair', payload={
            'question_ids': [4, 5], 'kind': 'all',
            'revisions': {str(item['id']): item['revision'] for item in preview['items']}}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        tagging_runner=lambda **kwargs: {'failures': [{'question_id': 5, 'category': 'local_storage',
                                                       'message': 'TEST-本地保存失败'}]},
        link_runner=lambda **kwargs: pytest.fail('A 本地保存失败后不能派发付费 B'),
        ai_service_factory=lambda: None, link_gateway_factory=lambda: empty_gateway,
        taxonomy_governance=governance)
    assert local_stopped['link_stop_category'] == 'local_storage' and local_stopped['link_not_sent'] == [4]
    assert next(item['reason'] for item in local_stopped['remaining'] if item['id'] == 4) == 'A 本地保存失败，后续关联未发送'
    # 剩余题目全是“完成·待归类”时补齐任务记为完成；仍需处理才是部分完成。
    awaiting_preview = repair_preview(read_for_chain, 'all', [9041])
    awaiting_item = next(item for item in awaiting_preview['items'] if item['id'] == 9041)
    completed_repair = run_question_bank_repair_job(
        context=JobContext(job_id=911, job_type='question_bank_repair', payload={
            'question_ids': [9041], 'kind': 'all',
            'revisions': {'9041': awaiting_item['revision']}}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        tagging_runner=lambda **kwargs: pytest.fail('待归类题不再派发分析'),
        link_runner=lambda **kwargs: pytest.fail('待归类题不再派发关联'),
        ai_service_factory=lambda: None, link_gateway_factory=lambda: empty_gateway,
        taxonomy_governance=governance)
    assert completed_repair['outcome'] == 'complete'
    assert completed_repair['awaiting_classification_count'] == 1
    assert completed_repair['needs_attention_count'] == 0
    attention_preview = repair_preview(read_for_chain, 'all', [9042])
    attention_item = next(item for item in attention_preview['items'] if item['id'] == 9042)
    def unsent_attention(**kwargs):
        return {'not_sent': [9042], 'stop_category': 'authorization_limit',
            'not_sent_reasons': [{'question_id': 9042, 'category': 'authorization_limit',
                                 'reason': '已达本次确认的请求次数上限'}]}
    partial_repair = run_question_bank_repair_job(
        context=JobContext(job_id=912, job_type='question_bank_repair', payload={
            'question_ids': [9042], 'kind': 'all',
            'revisions': {'9042': attention_item['revision']}}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        tagging_runner=lambda **kwargs: {'failures': [], 'notes': []},
        link_runner=unsent_attention,
        ai_service_factory=lambda: None, link_gateway_factory=lambda: empty_gateway,
        taxonomy_governance=governance)
    assert partial_repair['outcome'] == 'partial'
    assert partial_repair['needs_attention_count'] == 1
    assert partial_repair['awaiting_classification_count'] == 0
    # 请求失败不保存结论：同一题下次仍可重试。
    def failing_gateway(request):
        calls['gateway'] += 1
        raise RuntimeError('TEST-网关失败')
    _seed_link_question(6, '6', typed=True)
    summary = run_knowledge_link_job(
        context=JobContext(job_id=903, job_type='knowledge_link',
                           payload={'mode': 'missing_knowledge', 'question_ids': [6]}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=failing_gateway, taxonomy_governance=governance)
    assert calls['gateway'] == 2 and summary['no_match_question_ids'] == []
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT COUNT(*) FROM question_tags WHERE question_id=6 AND tag_type='tag_status'").fetchone()[0] == 0
    # 判定点版本变化后，保存的结论不再阻断，该题重新可由 AI 处理。
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by,graph_release_id) SELECT ?,question_id,source_content_hash,schema_version,content_hash,evidence_json,'approved',source_kind,'TEST-version-bump',created_by,graph_release_id FROM question_solution_evidence_versions WHERE evidence_version_id=?",
            ('9' * 64, version4))
    preview = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all', [4])
    assert preview['items'][0]['blocked_reason'] == '' and preview['repairable_count'] == 1

    # 统一接收：parts 嵌套与 knowledge_id/relation 别名被规整后照常进入逐题流程；
    # 无法识别题目编号的条目不挂到任何题，缺判定点列表的题记接收失败。
    from backend.jobs.knowledge_link_job import _receive_link_response, build_knowledge_link_gateway
    received, errors = _receive_link_response({'questions': [
        {'question_id': 'x', 'points': []},
        {'question_id': '6', 'parts': [{'part_id': 'part-1', 'points': [
            {'evidence_point_id': '6p1',
             'links': [{'knowledge_id': 'kp_TEST', 'relation': 'direct'}]}]}]},
        {'question_id': 7},
    ]})
    assert received == {6: [{'part_id': 'part-1', 'evidence_point_id': '6p1',
                             'links': [{'fine_term_id': 'kp_TEST', 'role': 'direct'}]}]}
    assert errors == {7: '响应缺少可用判定点列表'}

    def nested_gateway(request):
        calls['gateway'] += 1
        received, _errors = _receive_link_response({'questions': [
            {'question_id': entry['question_id'], 'parts': [
                {'part_id': part['part_id'], 'points': [
                    {'evidence_point_id': point['evidence_point_id'],
                     'links': [{'knowledge_id': 'kp_TEST', 'relation': 'direct'}]}
                    for point in part['points']]}
                for part in entry['parts']]}
            for entry in request['questions']]})
        return received
    summary = run_knowledge_link_job(
        context=JobContext(job_id=904, job_type='knowledge_link',
                           payload={'mode': 'missing_knowledge', 'question_ids': [6]}, store=store),
        question_bank_db_path=service.db_path, data_root=service.data_root,
        link_gateway=nested_gateway, taxonomy_governance=governance)
    assert calls['gateway'] == 3 and summary['questions_failed'] == 0
    assert {'question_id': 6, 'evidence_point_id': '6p1',
            'submitted_id': 'kp_TEST', 'reason_code': 'outside_candidates'} in summary['unresolved_links']
    # 已计费响应本地再接收：命中诊断记录时不再请求模型。
    from unittest.mock import patch
    nested_json = json.dumps({'result': {'questions': [
        {'question_id': '6', 'parts': [{'part_id': 'part-1', 'points': [
            {'evidence_point_id': '6p1',
             'links': [{'knowledge_id': 'kp_TEST', 'relation': 'direct'}]}]}]}]}})
    fake_service = SimpleNamespace(
        mock_mode=False, model='TEST-model', taxonomy_governance=governance,
        _protocol_adapter=lambda: pytest.fail('已保存响应不得再次请求模型'))
    gateway = build_knowledge_link_gateway(fake_service, data_root=service.data_root, recover_only=True)
    with patch('backend.llm.diagnostics.JsonlDiagnosticJournal.saved_response',
               return_value=nested_json):
        reused = gateway({'questions': [{'question_id': 6}]})
    assert getattr(gateway, 'reused_saved_response', False) is True
    assert getattr(gateway, 'receive_errors', None) == {}
    assert reused == {6: [{'part_id': 'part-1', 'evidence_point_id': '6p1',
                           'links': [{'fine_term_id': 'kp_TEST', 'role': 'direct'}]}]}
    with patch('backend.llm.diagnostics.JsonlDiagnosticJournal.saved_response', return_value=None):
        assert gateway({'questions': [{'question_id': 6}]}) == reused
    # A malformed billed return must not fall through into a fresh paid call.
    with patch('backend.llm.diagnostics.JsonlDiagnosticJournal.saved_response', return_value='{"questions":'):
        with pytest.raises(ValueError):
            gateway({'questions': [{'question_id': 7}]})
    from question_bank.training_criteria.analysis import AnalysisRecoveryError
    physical_sends = []
    def unknown_send(**kwargs):
        physical_sends.append(kwargs['request_id'])
        raise TimeoutError('TEST-outcome-unknown')
    unknown_gateway = build_knowledge_link_gateway(SimpleNamespace(mock_mode=False, model='TEST-model',
        _protocol_adapter=lambda: SimpleNamespace(responses=unknown_send)), data_root=service.data_root)
    with patch('backend.llm.diagnostics.JsonlDiagnosticJournal.saved_response', return_value=None):
        with pytest.raises(TimeoutError):
            unknown_gateway({'questions': [{'question_id': 8}]})
        with pytest.raises(AnalysisRecoveryError):
            unknown_gateway({'questions': [{'question_id': 8}]})
    assert len(physical_sends) == 1

    # Eight B questions share A's lossless tables without widening allowed sets.
    compact_sends = []
    def compact_send(**kwargs):
        compact_sends.append(kwargs)
        return SimpleNamespace(output_text='{"questions":[]}', model='TEST-model')
    compact_gateway = build_knowledge_link_gateway(SimpleNamespace(mock_mode=False, model='TEST-model',
        _protocol_adapter=lambda: SimpleNamespace(responses=compact_send)), data_root=service.data_root)
    candidates = [dict(id=f'kp_TEST_{index}', name=f'TEST-知识{index}', volume_id='TEST-volume', level=3,
        definition='TEST-定义', include_scope='TEST-定义', exclude_scope='TEST-排除',
        observable_evidence='TEST-定义') for index in range(4)]
    compact_request = {'mode': 'missing_links', 'questions': [
        {'question_id': 9800 + index, 'evidence_version_id': 'TEST-evidence',
         'candidates': candidates if index < 6 else candidates[:2], 'parts': []}
        for index in range(8)]}
    with patch('backend.llm.diagnostics.JsonlDiagnosticJournal.saved_response', return_value=None):
        compact_gateway(compact_request)
        sent = compact_sends[0]['kwargs']
        payload = json.loads(sent['input'].split('\n')[-1])
        assert len(payload['candidate_catalogs']) == 2
        assert sent['max_output_tokens'] == 32768 and compact_sends[0]['allow_retry'] is False
        restored = {}
        for ref, catalog in payload['candidate_catalogs'].items():
            rows = []
            for group in catalog['groups']:
                if isinstance(group, list):
                    rows.extend(group)
                else:
                    for table in group['tables']:
                        rows.extend({**table.get('defaults', {}), **dict(zip(table['columns'], row))}
                                    for row in table['rows'])
            for row in rows:
                row.setdefault('include_scope', row.get('definition'))
                row.setdefault('observable_evidence', row.get('definition'))
            restored[ref] = rows
        for source, received_question in zip(compact_request['questions'], payload['questions']):
            assert 'candidates' not in received_question
            assert restored[received_question['candidate_catalog_ref']] == source['candidates']
        # Re-entering uses the paid receipt; large inputs are also sent without a local estimate gate.
        assert compact_gateway(compact_request) == {}
        assert len(compact_sends) == 1
        oversized = {'mode': 'missing_links', 'questions': [
            {'question_id': 9830, 'question_text': '较大题面' * 60000,
             'candidates': candidates, 'parts': []}]}
        assert compact_gateway(oversized) == {}
        assert compact_gateway(oversized) == {}
        assert len(compact_sends) == 2

    # Formatting upgrades must not bypass the pre-existing unknown-request lock.
    legacy_unknown = {'mode': 'missing_links', 'questions': [{'question_id': 9840, 'candidates': candidates}]}
    from backend.jobs.knowledge_link_job import _LINK_RULES, link_request_schema
    import hashlib
    legacy_rules = _LINK_RULES.replace('连小节也不能确定时返回空 links。', '') + (
        '每道缺知识的题至少给一个判定点关联1个 level=3 的细项知识点。'
        'needs_skill=true 的点必须在 links 给出 sk_ 技能，或在 no_match_reason 写'
        '“本小节无合适技能：<具体理由>”；其他点的 no_match_reason 写空串。'
        '以前学期的技能只能标 supporting_prerequisite。不得用无匹配理由代替细项知识点。')
    legacy_id = 'knowledge_link:' + hashlib.sha256(('TEST-model\n' + legacy_rules + '\n'
        + json.dumps(legacy_unknown, ensure_ascii=False) + '\n'
        + json.dumps(link_request_schema('missing_links'), sort_keys=True)).encode('utf-8')).hexdigest()[:32]
    from question_bank.training_criteria.repository import AnalysisResponseArchive
    AnalysisResponseArchive(service.data_root).prepare_request(operation_id=legacy_id, request_id=legacy_id,
        model_name='TEST-model', projection='knowledge_links', request=legacy_unknown,
        question_sources={'9840': ''}, taxonomy_contracts={'9840': candidates})
    with pytest.raises(AnalysisRecoveryError):
        compact_gateway(legacy_unknown)
    assert len(compact_sends) == 2

    # 人工选题型可用判定点直接小节关联到的其他章；未关联章仍被拒。
    all_type_keys = [node.stable_key for node in resolver.nodes if is_type_key(node.stable_key)]
    chapter2_type = next(key for key in all_type_keys if key.startswith('kp_bnu24_math_g8_upper_2_'))
    chapter3_type = next(key for key in all_type_keys if key.startswith('kp_bnu24_math_g8_upper_3_'))
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("INSERT INTO question_scope_summary(question_id,primary_section_id,direct_section_ids_json) VALUES(?,?,?) "
                     "ON CONFLICT(question_id) DO UPDATE SET direct_section_ids_json=excluded.direct_section_ids_json",
                     (qid, 'kp_bnu24_math_g8_upper_1_1', json.dumps(['kp_bnu24_math_g8_upper_1_1', 'kp_bnu24_math_g8_upper_2_1'])))
    linked = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': service.get_revision(qid), 'primary_type_key': chapter2_type, 'secondary_type_keys': []})
    assert linked.status_code == 200, linked.text
    unlinked = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': linked.json()['revision'], 'primary_type_key': chapter3_type, 'secondary_type_keys': []})
    assert unlinked.status_code == 422

    # 中考首次归类使用全初中候选，不要求卷资料带单一册别或沿用旧主章。
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("INSERT INTO papers(id,title,exam_type,grade,import_status) VALUES(99,'TEST-中考跨册归类','中考','九年级','success')")
        conn.execute("INSERT INTO questions(id,paper_id,question_number,question_text,answer_text) VALUES(99,99,'1','TEST-题型首次补齐','TEST-参考答案')")
        conn.execute("INSERT INTO question_scope_summary(question_id,primary_section_id,direct_section_ids_json) VALUES(99,?,?)",
                     ('kp_bnu24_math_g8_upper_1_1', json.dumps(['kp_bnu24_math_g8_upper_1_1'])))
        sync_question_type_labels(conn, 99, chapter2_type, [], resolver, source='taxonomy')
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert [tuple(row) for row in conn.execute("SELECT tag_type,tag_value,source FROM question_tags WHERE question_id=99")] == [
            ('knowledge_point', chapter2_type, 'taxonomy')]
        # 已有归类继续受原章保护，不能借首次补齐改写成其他章。
        with pytest.raises(ValueError, match='current chapter'):
            sync_question_type_labels(conn, 99, chapter3_type, [], resolver, source='taxonomy')


    import contextlib
    import json
    from types import SimpleNamespace
    from tests.current_knowledge_support import install_current_knowledge
    from backend.jobs.manager import JobContext
    from backend.jobs.pool_types import run_pool_type_job, run_pool_type_publish_job
    from backend.jobs.question_bank_repair import _with_type_contracts, repair_preview
    from question_bank.database.schema import connect
    from question_bank.knowledge_graph_release.repository import load_active_release
    from question_bank.question_types import is_type_key, type_candidate_fingerprint
    from question_bank.services.pool_type_service import (
        PoolTypeInvalid, load_pool_question_rows, pool_model_payload, validate_pool_result)
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume, curriculum_volume_contract
    from question_bank.taxonomy.governance import TaxonomyGovernance
    from question_bank.training_criteria import QuestionAnalysisInputLoader, solution_evidence_source_content_hash
    # 新题型储备：AI 整理一次请求、教师勾选发布、未发布的题留在储备。
    service, _, _ = write_seed
    release_id = load_active_release(service.db_path).release_id
    from question_bank.current_knowledge import CurrentKnowledgeResolver
    resolver = CurrentKnowledgeResolver.from_active_database(service.db_path)
    from question_bank.taxonomy.curriculum_catalog import curriculum_knowledge_node
    kp_node = next(n.stable_key for n in resolver.nodes
                   if not is_type_key(n.stable_key)
                   and (lambda d: d is not None and d['level'] == 3)(curriculum_knowledge_node(n.stable_key)))
    sk_node = next(n.stable_key for n in resolver.nodes if n.stable_key.startswith('sk_'))
    volume = curriculum_volume(volume_id='bnu24-math-g8-upper')
    _type_sections = {r['target_key'] for r in load_active_release(service.db_path).payload['relations']
                      if r['relation_type'] == 'parent' and is_type_key(str(r['source_key']))}
    _section_row = next(s for s in curriculum_volume_contract(volume['id'])['sections']
                        if s['knowledge_id'] in _type_sections)
    section_id = _section_row['knowledge_id']
    section_tag = str(_section_row['id'])
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute('UPDATE papers SET grade=?,semester=?,textbook_version=? WHERE id=1',
                     (volume['grade'], volume['semester'], volume['textbook_version']))
    governance = TaxonomyGovernance(knowledge_graph_db_path=service.db_path)

    def seed_pool_question(qid: int, number: str) -> None:
        evidence = {'parts': [{'part_id': 'part-1', 'evidence_points': [
            {'evidence_point_id': f'{number}p1', 'target': 'TEST-储备题判定点'}]}]}
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO questions (id, paper_id, question_number, question_text, answer_text, difficulty) "
                         "VALUES (?, 1, ?, ?, 'TEST-参考答案', 5)", (qid, number, f'TEST-储备题{number}'))
            for tag_type, value in (('ability', '运算能力'), ('curriculum_section', section_tag),
                                    ('knowledge_point', 'TEST-知识点')):
                conn.execute("INSERT INTO question_tags (question_id, tag_type, tag_value, confidence, source) "
                             "VALUES (?, ?, ?, 1.0, 'ai')", (qid, tag_type, value))
        loaded = QuestionAnalysisInputLoader(db_path=service.db_path, data_root=service.data_root).load(
            [qid], curriculum_volume_id=volume['id'])[0]
        version_id = f'{qid + 100:064x}'
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,"
                "source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,"
                "created_by,graph_release_id) VALUES(?,?,?,'question-solution-evidence-v2',?,?,'approved',"
                "'combined_model','TEST-pool','test',?)",
                (version_id, qid, solution_evidence_source_content_hash(loaded), version_id,
                 json.dumps(evidence), release_id))
            conn.execute("INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,"
                "evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,weight,source_kind) "
                "VALUES(?,?,'part-1',?,?,'direct',?,?,'resolved',1.0,'link_job')",
                (version_id, qid, f'{number}p1', release_id, kp_node, kp_node))
            conn.execute("INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,"
                "evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,weight,source_kind) "
                "VALUES(?,?,'part-1',?,?,'direct',?,?,'resolved',1.0,'link_job')",
                (version_id, qid, f'{number}p1', release_id, sk_node, sk_node))
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT OR REPLACE INTO question_scope_summary "
                         "(question_id, primary_section_id, direct_section_ids_json) VALUES (?, ?, '[]')",
                         (qid, section_id))
        typed = _with_type_contracts([loaded], service.db_path, governance, junior_ids={qid})[0]
        review = {'status': 'type_unclassified', 'review_source': 'model_result',
                  'operation_id': 'TEST-pool-seed',
                  'release_id': typed.taxonomy_snapshot.knowledge_graph_release_id,
                  'source_hash': typed.source_content_hash,
                  'type_candidate_fingerprint': type_candidate_fingerprint(typed.taxonomy_contract),
                  'reason': 'TEST-全初中无合适题型'}
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) "
                         "VALUES(?,'tag_status',?,'taxonomy',NULL)",
                         (qid, json.dumps(review, ensure_ascii=False, sort_keys=True)))

    qids = [10, 11, 12, 13, 14, 15, 16, 17]
    for qid in qids:
        seed_pool_question(qid, str(qid))
    preview = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all')
    # 本题型的种子题在本测试库里走 type_pending（chapter 候选为空时 junior 不适用），
    # 关键语义是 junior 复核结论被识别且题型部分不再提交。
    pool_items = {item['id']: item for item in preview['items'] if item['id'] in qids}
    assert sorted(pool_items) == qids
    for item in pool_items.values():
        assert item['missing'] == ['types'] and 'types' in item['no_match'] and item['blocked_reason']

    rows = load_pool_question_rows(service.db_path, service.data_root, qids)
    payload = pool_model_payload(load_active_release(service.db_path), rows)
    existing_name = next(node['display_name'].rsplit('题型·', 1)[-1]
                         for node in load_active_release(service.db_path).payload['core_nodes']
                         if is_type_key(str(node.get('stable_key') or '')))
    base_type = {'type_id': 'new_pool_a', 'name': 'TEST-新题型甲', 'definition': 'd',
                 'include_scope': 'i', 'exclude_scope': 'e', 'section_id': section_id,
                 'anchors': ['q10', 'q11']}
    base_assign = [{'question_ref': f'q{q}', 'primary_type_id': 'new_pool_a'} for q in (10, 11, 12)]
    with pytest.raises(PoolTypeInvalid):
        validate_pool_result({'types': [base_type], 'assignments': base_assign[:2]}, payload)
    with pytest.raises(PoolTypeInvalid):
        validate_pool_result({'types': [{**base_type, 'section_id': 'bad'}], 'assignments': base_assign}, payload)
    with pytest.raises(PoolTypeInvalid):
        validate_pool_result({'types': [{**base_type, 'name': existing_name}], 'assignments': base_assign}, payload)
    with pytest.raises(PoolTypeInvalid):
        validate_pool_result({'types': [{**base_type, 'anchors': ['q17']}], 'assignments': base_assign}, payload)

    response = {'types': [base_type,
                          {'type_id': 'new_pool_b', 'name': 'TEST-新题型乙', 'definition': 'd',
                           'include_scope': 'i', 'exclude_scope': 'e', 'section_id': section_id,
                           'anchors': ['q14']}],
                'assignments': [{'question_ref': f'q{q}', 'primary_type_id': 'new_pool_a'}
                                for q in (10, 11, 12, 13)]
                            + [{'question_ref': f'q{q}', 'primary_type_id': 'new_pool_b'}
                               for q in (14, 15, 16)]}
    calls = []
    gateway = SimpleNamespace(organize_pool_types=lambda request: (calls.append(request), response)[1])
    store = SimpleNamespace(update_progress=lambda *a, **k: None,
                            is_cancel_requested=lambda job_id: False)
    job_ctx = JobContext(job_id=910, job_type='question_type_pool', store=store,
                         payload={'curriculum_volume_id': volume['id'], 'question_ids': qids,
                                  'input_fingerprint': 'f' * 64, 'client_request_token': 'a' * 32})
    result = run_pool_type_job(context=job_ctx, question_bank_db_path=service.db_path,
                               data_root=service.data_root, ai_service_factory=lambda: gateway)
    assert result['outcome'] == 'ready_for_review' and len(calls) == 1 and result['model_calls'] == 1
    assert result['unassigned_question_ids'] == [17]
    assert {t['type_id'] for t in result['proposal']['types']} == {'new_pool_a', 'new_pool_b'}
    rerun = run_pool_type_job(context=job_ctx, question_bank_db_path=service.db_path,
                              data_root=service.data_root,
                              ai_service_factory=lambda: pytest.fail('不应再调用'))
    assert rerun['outcome'] == 'ready_for_review' and len(calls) == 1

    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("UPDATE questions SET question_text='TEST-改动后的题干' WHERE id IN (13, 14)")
    pub_ctx = JobContext(job_id=911, job_type='question_type_pool_publish', store=store,
                         payload={'source_job_id': 910, 'type_ids': ['new_pool_a', 'new_pool_b'],
                                  'curriculum_volume_id': volume['id']})
    summary = run_pool_type_publish_job(context=pub_ctx, question_bank_db_path=service.db_path,
                                        data_root=service.data_root,
                                        publication_guard=contextlib.nullcontext)
    assert summary['outcome'] == 'published'
    assert [t['type_id'] for t in summary['published_types']] == ['new_pool_a']
    assert sorted(summary['excluded'], key=lambda row: row['id']) == [
        {'id': 13, 'reason': '题目或判定资料已变化'}, {'id': 14, 'reason': '题目或判定资料已变化'}]
    assert summary['dropped_types'] == [{'type_id': 'new_pool_b', 'name': 'TEST-新题型乙',
                                         'reason': '可归类题目不足 3 道'}]
    assert summary['assigned_count'] == 3
    assert sorted(summary['remaining_pool_ids']) == [13, 14, 15, 16, 17]
    new_key = summary['published_types'][0]['stable_key']
    active = load_active_release(service.db_path)
    node = next(n for n in active.payload['core_nodes'] if n['stable_key'] == new_key)
    assert node['status'] == 'active'
    parent = next(r for r in active.payload['relations']
                  if r['source_key'] == new_key and r['relation_type'] == 'parent')
    assert parent['target_key'] == section_id
    with connect(service.db_path, data_root=service.data_root) as conn:
        for qid in (10, 11, 12):
            assert conn.execute("SELECT 1 FROM question_tags WHERE question_id=? AND tag_type='knowledge_point' "
                                "AND tag_value=? AND source='taxonomy'", (qid, new_key)).fetchone()
    after = repair_preview(QuestionBankReadService(service.db_path, data_root=service.data_root), 'all')
    by_id = {item['id']: item for item in after['items']}
    for qid in (15, 16, 17):
        assert 'types' in by_id[qid]['no_match'] and by_id[qid]['blocked_reason'], (qid, by_id[qid])
    for qid in (13, 14):
        assert by_id[qid]['blocked_kind'] != 'type_pool'
    again = run_pool_type_publish_job(context=pub_ctx, question_bank_db_path=service.db_path,
                                      data_root=service.data_root,
                                      publication_guard=contextlib.nullcontext)
    assert again == summary
    # 待发布提案存在时再次整理被拒（paid 防重复）；放弃后才可重新提交。
    from backend.api.dependencies import get_job_manager, get_question_bank_read_service
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    from question_bank.atomic_files import write_json_atomic
    job_store = JobStore(service.data_root / 'jobs' / 'TEST-pool-jobs.db')
    job_store.initialize()
    pool_manager = JobManager(job_store, max_workers=1, cleanup_interrupted=False)
    pool_manager.register('question_type_pool', lambda ctx: {})
    pool_manager.register('question_type_pool_publish', lambda ctx: {})
    client = _write_client(service)
    client.app.dependency_overrides[get_question_bank_read_service] = (
        lambda: QuestionBankReadService(service.db_path, data_root=service.data_root))
    client.app.dependency_overrides[get_job_manager] = lambda: pool_manager
    pending_rec = job_store.create_job('question_type_pool', {
        'curriculum_volume_id': volume['id'], 'question_ids': qids,
        'input_fingerprint': 'f' * 64, 'client_request_token': 't' * 32})
    job_store.finish(pending_rec.id, 'succeeded', result=result)
    write_json_atomic(service.data_root / 'question_bank' / 'pool_type_runs'
                      / f'job-{pending_rec.id}.json',
                      {'status': 'ready_for_review', 'result': result})
    resp = client.post('/api/question-bank/pool-type-jobs', json={
        'question_ids': qids,
        'input_fingerprint': 'f' * 64, 'client_request_token': 'b' * 32})
    assert resp.status_code == 409 and resp.json()['error']['code'] == 'pool_review_pending', resp.text
    dismissed = client.post(f'/api/question-bank/pool-type-jobs/{pending_rec.id}/dismiss')
    assert dismissed.status_code == 200
    # 放弃后不再被 paid 重复保护拦截（本库题型测试题落到 type_pending，子集校验另论）。
    resub = client.post('/api/question-bank/pool-type-jobs', json={
        'question_ids': qids,
        'input_fingerprint': 'f' * 64, 'client_request_token': 'c' * 32})
    assert not (resub.status_code == 409
                and resub.json().get('error', {}).get('code') == 'pool_review_pending'), resub.text

    # 崩溃恢复：状态停在 publishing 且候选已是活动版 → 补齐收尾且不重复写复核。
    state_path = service.data_root / 'question_bank' / 'pool_type_runs' / 'job-910.json'
    state_obj = json.loads(state_path.read_text(encoding='utf-8'))
    with connect(service.db_path, data_root=service.data_root) as conn:
        review_count = conn.execute(
            "SELECT COUNT(*) FROM question_tags WHERE tag_type='tag_status' "
            "AND tag_value LIKE '%pool-organize-910%'").fetchone()[0]
    state_obj['status'] = 'publishing'
    state_path.write_text(json.dumps(state_obj, ensure_ascii=False), encoding='utf-8')
    recovered = run_pool_type_publish_job(context=pub_ctx, question_bank_db_path=service.db_path,
                                          data_root=service.data_root,
                                          publication_guard=contextlib.nullcontext)
    assert recovered['outcome'] == 'published' and recovered['assigned_count'] == 3
    assert [t['type_id'] for t in recovered['published_types']] == ['new_pool_a']
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM question_tags WHERE tag_type='tag_status' "
            "AND tag_value LIKE '%pool-organize-910%'").fetchone()[0] == review_count

    # 未归入题的复核指纹与补齐预演计算的一致（不会被重复送检）。
    loaded15 = QuestionAnalysisInputLoader(db_path=service.db_path, data_root=service.data_root).load(
        [15], curriculum_volume_id=volume['id'])
    expected_fp = type_candidate_fingerprint(
        _with_type_contracts(loaded15, service.db_path, junior_ids={15})[0].taxonomy_contract)
    with connect(service.db_path, data_root=service.data_root) as conn:
        saved_review = json.loads(conn.execute(
            "SELECT tag_value FROM question_tags WHERE question_id=15 AND tag_type='tag_status' "
            "ORDER BY id").fetchall()[-1][0])
    assert saved_review['type_candidate_fingerprint'] == expected_fp

    # 发布任务失败后允许新建发布任务（成功的才算重复）。
    pub_rec = job_store.create_job('question_type_pool_publish',
                                   {'source_job_id': pending_rec.id, 'type_ids': ['new_pool_a']})
    job_store.finish(pub_rec.id, 'failed', error='TEST-failed')
    repub = client.post(f'/api/question-bank/pool-type-jobs/{pending_rec.id}/publish',
                        json={'type_ids': ['new_pool_a']})
    assert repub.status_code == 409 and repub.json()['error']['code'] == 'pool_review_not_ready', repub.text

    # 中考题按直接知识点进入对应学期待处理；尚无知识点的中考题每个学期都列。
    # 首轮题型候选已是全初中，已核对无匹配的结论直入新题型储备，不重复送检。
    other_volume = curriculum_volume(volume_id='bnu24-math-g7-upper')
    kp_g8 = next(node.stable_key for node in resolver.nodes
                 if not is_type_key(node.stable_key)
                 and (lambda n: n is not None and n['level'] == 3
                      and n['volume_id'] == volume['id'])(
                     curriculum_knowledge_node(node.stable_key)))
    entrance_loader = QuestionAnalysisInputLoader(db_path=service.db_path, data_root=service.data_root)

    def seed_entrance_question(question_id: int, number: str, *, knowledge: bool) -> None:
        """完整标签与判定点证据齐备的中考题；knowledge=False 时不挂任何知识点。"""
        entrance_evidence = {'parts': [{'part_id': 'part-1', 'evidence_points': [
            {'evidence_point_id': f'{number}p1', 'target': 'TEST-中考判定点'}]}]}
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO questions (id, paper_id, question_number, question_text, answer_text, difficulty) "
                         "VALUES (?, 99, ?, ?, 'TEST-参考答案', 5)", (question_id, number, f'TEST-中考题{number}'))
            for tag_type, value in (('ability', '运算能力'), ('curriculum_section', 'TEST-章节'),
                                    ('knowledge_point', 'TEST-知识点')):
                conn.execute("INSERT INTO question_tags (question_id, tag_type, tag_value, confidence, source) "
                             "VALUES (?, ?, ?, 1.0, 'ai')", (question_id, tag_type, value))
        loaded = entrance_loader.load([question_id], curriculum_volume_id=volume['id'])[0]
        version_id = f'{question_id:064x}'
        active_release_id = load_active_release(service.db_path).release_id
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,"
                "source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,"
                "created_by,graph_release_id) VALUES(?,?,?,'question-solution-evidence-v2',?,?,'approved',"
                "'combined_model','TEST-entrance','test',?)",
                (version_id, question_id, solution_evidence_source_content_hash(loaded), version_id,
                 json.dumps(entrance_evidence), active_release_id))
            if knowledge:
                conn.execute("INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,"
                    "evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,weight,source_kind) "
                    "VALUES(?,?,'part-1',?,?,'direct',?,?,'resolved',1.0,'link_job')",
                    (version_id, question_id, f'{number}p1', active_release_id, kp_g8, kp_g8))

    # 已核对全初中无匹配的中考题：判定点只挂八上知识点，缺题型但保存有效结论。
    seed_entrance_question(20, '20', knowledge=True)
    typed20 = _with_type_contracts(
        entrance_loader.load([20], curriculum_volume_id=volume['id']), service.db_path, governance)[0]
    junior20 = _with_type_contracts(
        entrance_loader.load([20], curriculum_volume_id=volume['id']), service.db_path, governance,
        junior_ids={20})[0]
    # 中考题的册别候选与全初中候选是同一批：保存的核对结论同时命中两份合同。
    assert typed20.taxonomy_contract.get('question_type_mode') is True
    assert (type_candidate_fingerprint(typed20.taxonomy_contract)
            == type_candidate_fingerprint(junior20.taxonomy_contract))
    # 无知识点关联的中考题：证据已审但没有任何 direct 知识点。
    seed_entrance_question(21, '21', knowledge=False)
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) "
                     "VALUES(20,'tag_status',?,'taxonomy',NULL)",
                     (json.dumps({'status': 'type_unclassified', 'review_source': 'model_result',
                                  'operation_id': 'TEST-entrance-no-match',
                                  'release_id': junior20.taxonomy_snapshot.knowledge_graph_release_id,
                                  'source_hash': junior20.source_content_hash,
                                  'type_candidate_fingerprint': type_candidate_fingerprint(junior20.taxonomy_contract),
                                  'reason': 'TEST-全初中无合适题型'},
                                 ensure_ascii=False, sort_keys=True),))

    read = QuestionBankReadService(service.db_path, data_root=service.data_root)
    preview = repair_preview(read, 'all')
    items = {item['id']: item for item in preview['items']}
    # 全部试卷一份清单：学期试卷题与中考题（有无知识点）各出现一次。
    assert 2 in items and 20 in items and 21 in items and 99 in items
    assert len(preview['items']) == len(items)
    from backend.jobs.question_bank_repair import ENTRANCE_ANALYSIS_VOLUME, analysis_volumes
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert analysis_volumes(conn, [2, 21], {20, 21, 99}) == {2: volume['id'], 21: ENTRANCE_ANALYSIS_VOLUME}
    # 已核对无匹配直入新题型储备；不进入“到全初中题型里找”步骤。
    assert items[20]['missing'] == ['types']
    assert items[20]['completion']['basic'] == 'complete'
    assert items[20]['completion']['classification'] == 'unmatched'
    assert items[20]['completion']['workflow'] == 'awaiting_classification'
    # A no-match decision does not hide a missing mandatory reference answer.
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute('UPDATE questions SET answer_text=NULL WHERE id=20')
    answer_missing = repair_preview(read, 'all', [20])
    assert answer_missing['items'][0]['completion']['workflow'] == 'needs_attention'
    assert answer_missing['items'][0]['blocked_reason'] == '缺少参考答案，请先核对原卷并补齐答案'
    assert answer_missing['repairable_count'] == 0
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("UPDATE questions SET answer_text='TEST-参考答案' WHERE id=20")
    # Refresh once after the intentional source edits before checking that
    # subsequent unchanged reads reuse the saved conclusions.
    preview = repair_preview(read, 'all')
    assert items[20]['completion']['diagnostics'] == 'out_of_scope'
    completion_summary = preview['completion_summary']
    assert completion_summary['question_count'] == preview['scanned_count']
    assert (completion_summary['complete_count'] + completion_summary['awaiting_classification_count']
            + completion_summary['needs_attention_count']) == preview['scanned_count']
    assert (completion_summary['classification_matched_count']
            + completion_summary['classification_unmatched_count']
            + completion_summary['classification_pending_count']) == preview['scanned_count']
    assert items[20]['blocked_kind'] == 'type_pool'
    assert items[20]['type_scope'] != 'junior'
    assert 'AI 已核对全初中候选题型' in items[20]['no_match']['types']
    # 中考题不报关键步骤缺口；学期卷上同样未挂接的题在该学期仍正常报。
    assert 'skills' not in items[20]['missing'] and 'skills' not in items[21]['missing']
    assert 'skills' not in items[99]['missing']
    assert ('skills' in items[2]['missing']) == (volume['id'] in preview['key_step_volume_ids'])
    # 兜底：即使 junior 合同与首轮指纹不一致，保存的有效结论仍直入储备，
    # 不回落到“到全初中题型里找”重复送检。
    from backend.jobs import question_bank_repair as repair_module
    real_contracts = repair_module._with_type_contracts

    def skewed_contracts(questions, db_path, governance=None, junior_ids=None):
        planned = real_contracts(questions, db_path, governance=governance,
                                 junior_ids=junior_ids)
        if not junior_ids:
            return planned
        skewed = []
        for question in planned:
            contract = dict(question.taxonomy_contract)
            candidates = dict(contract.get('candidates', {}))
            knowledge = list(candidates.get('knowledge', ()))
            drop = next((row for row in knowledge if is_type_key(row.get('id'))), None)
            if drop is not None:
                knowledge.remove(drop)
            candidates['knowledge'] = knowledge
            contract['candidates'] = candidates
            skewed.append(replace(question, taxonomy_contract=contract))
        return skewed

    repair_module._with_type_contracts = skewed_contracts
    try:
        skewed = repair_preview(read, 'all', [20])
    finally:
        repair_module._with_type_contracts = real_contracts
    assert skewed['items'][0]['blocked_kind'] == 'type_pool'
    assert skewed['items'][0]['type_scope'] != 'junior'
    # 重新打开保留已保存的结论，保存的新标签在题目中可见。
    assert repair_preview(read, 'all')['items'] == preview['items']
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("INSERT INTO question_tags (question_id, tag_type, tag_value, confidence, source) "
                     "VALUES (21, 'method', 'TEST-方法', 1.0, 'teacher')")
    stored = {item['id']: item for item in repair_preview(read, 'all')['items']}
    assert any(tag['tag_type'] == 'method' and tag['tag_value'] == 'TEST-方法'
               for tag in read.get_questions([21])[0]['tags'])
    assert stored[21] == repair_preview(read, 'all', [21])['items'][0]
    # A pre-completion display snapshot is unreadable until the existing free
    # maintenance path regenerates it. Reading never silently accepts its pool.
    from question_bank.services.question_projection import projection_path, maintain_read_models
    from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable
    with sqlite3.connect(projection_path(service.db_path, service.data_root)) as projection:
        projection.execute("UPDATE repair_row_basis SET basis=json_set(basis,'$.rules',10) WHERE id=1")
    with pytest.raises(QuestionBankSnapshotUnavailable):
        repair_preview(read, 'all')
    maintain_read_models(service.db_path, service.data_root)
    assert repair_preview(read, 'all')['items'] == list(stored.values())
    # 提交只核对已保存的逐题修订号：过期修订号被拒，不发起任务。
    stale = client.post('/api/question-bank/repair-jobs', json={
        'kind': 'all', 'question_ids': [21], 'revisions': {'21': '0' * 64},
        'client_request_token': 'd' * 32})
    assert stale.status_code == 409 and stale.json()['error']['code'] == 'repair_preview_changed', stale.text
    with pytest.raises(ValueError, match='补齐题目已不存在'):
        repair_preview(read, 'all', [987654])

    # 各字段共用“储备→提案→人工确认”；整理本身不能发布新词。
    from backend.jobs.classifications import run_classification_job, run_classification_publish_job
    from question_bank.services.classification_reserve import prepare_reserve, reserve_items
    from question_bank.services.taxonomy_review_suggestions import TaxonomySuggestionService
    suggestions = TaxonomySuggestionService(state_path=service.data_root / 'TEST-suggestions.json',
        governance=governance, question_loader=read.get_questions)
    def full_skill_no_match(qid, reason):
        from question_bank.services.intake_classification import complete_candidates, scope_proof, save_marker
        from backend.jobs.question_bank_repair import load_inputs_by_volume
        loaded = load_inputs_by_volume(service.db_path, service.data_root, [qid])[0]
        with connect(service.db_path, data_root=service.data_root) as conn:
            save_marker(conn, qid, {'field': 'skills', 'point_id': f'{qid}p1', 'state': 'no_match',
                'source_hash': loaded.source_content_hash, 'evidence_version_id': f'{qid + 100:064x}',
                'full_scope': True, 'reason': reason, 'scope': scope_proof('skills',
                    complete_candidates(governance)['skills'],
                    release_id=load_active_release(service.db_path).release_id,
                    taxonomy_revision=governance.snapshot()['revision'])})
    current_release = load_active_release(service.db_path).release_id
    for qid in (40, 41, 42, 43):
        seed_pool_question(qid, str(qid))
        version = f'{qid + 100:064x}'
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("DELETE FROM evidence_point_knowledge_links WHERE question_id=? AND stable_key LIKE 'sk_%'", (qid,))
            conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source) VALUES(?,'tag_status',?,'taxonomy')",
                (qid, json.dumps({'status': 'link_unmatched', 'part': 'skills', 'review_source': 'model_result',
                    'evidence_version_id': version, 'graph_release_id': current_release, 'point_ids': [f'{qid}p1'],
                    'point_reasons': {f'{qid}p1': '本小节无合适技能：TEST-操作边界缺候选'}})))
        full_skill_no_match(qid, 'TEST-全六册技能均不覆盖这个数学操作')
    prepared = prepare_reserve(read, suggestions, 'skills', [f'skills:{qid}' for qid in (40, 41, 42, 43)])
    assert prepared['question_count'] == 4 and prepared['planned_requests'] == 1
    class_calls = []
    def organize_classifications(request):
        class_calls.append(request)
        return {'groups': [{'id': 'new-step', 'action': 'new', 'target_id': '',
            'name': 'TEST-确认后才启用的关键步骤', 'definition': '观察指定数学操作',
            'include_scope': '操作证据明确', 'exclude_scope': '只有最后答案',
            'section_id': section_id, 'reason': '四道题显示同一种可观察操作',
            'members': [item['id'] for item in request['items']]}]}
    class_payload = {'field': 'skills', 'item_keys': prepared['item_keys'],
        'question_ids': prepared['question_ids'], 'input_fingerprint': prepared['input_fingerprint'],
        'fingerprint': prepared['input_fingerprint'], 'client_request_token': '7' * 32}
    direct_submit = client.post('/api/jobs/classification_organize', json={'payload': class_payload})
    assert direct_submit.status_code == 422 and direct_submit.json()['error']['code'] == 'dedicated_job_endpoint_required'
    class_record = job_store.create_job('classification_organize', class_payload)
    class_context = JobContext(job_id=class_record.id, job_type='classification_organize', store=job_store, payload=class_payload)
    class_result = run_classification_job(context=class_context, read_service=read, taxonomy_suggestions=suggestions,
        ai_service_factory=lambda: SimpleNamespace(organize_classifications=organize_classifications))
    job_store.finish(class_record.id, 'failed', error='TEST-返回保存后中断')
    assert class_result['outcome'] == 'ready_for_review' and len(class_calls) == 1
    from backend.jobs.classifications import classification_state_path
    received_path = classification_state_path(service.data_root, class_record.id)
    received = json.loads(received_path.read_text(encoding='utf-8'))
    received['status'] = 'received'
    received.pop('result', None)
    write_json_atomic(received_path, received)
    recovered_response = client.post('/api/question-bank/classification-jobs', json={
        'field': 'skills', 'item_keys': prepared['item_keys'], 'input_fingerprint': prepared['input_fingerprint'],
        'client_request_token': '7' * 32})
    assert recovered_response.status_code == 202 and recovered_response.json()['status'] == 'succeeded', recovered_response.text
    assert recovered_response.json()['result'] == class_result
    assert run_classification_job(context=class_context, read_service=read, taxonomy_suggestions=suggestions,
        ai_service_factory=lambda: pytest.fail('已收到的模型结果应免费恢复')) == class_result
    assert load_active_release(service.db_path).release_id == current_release
    assert not any('TEST-确认后才启用' in node['display_name'] for node in load_active_release(service.db_path).payload['core_nodes'])
    assert run_classification_job(context=class_context, read_service=read, taxonomy_suggestions=suggestions,
        ai_service_factory=lambda: pytest.fail('重入不能增加模型费用')) == class_result
    reused, created = job_store.create_idempotent_tagging_sync_job(
        {**class_payload, 'client_request_token': '8' * 32}, job_type='classification_organize')
    assert not created and reused.id == class_record.id
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("UPDATE questions SET question_text='TEST-整理后修改，旧建议不得覆盖' WHERE id=43")
    held = client.post(f'/api/question-bank/classification-jobs/{class_record.id}/dismiss')
    assert held.status_code == 200 and held.json()['result']['outcome'] == 'dismissed', held.text
    publication = job_store.create_job('classification_publish', {'source_job_id': class_record.id, 'group_ids': ['new-step']})
    publication_context = JobContext(job_id=publication.id, job_type='classification_publish',
        store=job_store, payload=publication.payload)
    outcome = run_classification_publish_job(context=publication_context, db_path=service.db_path,
        data_root=service.data_root, publication_guard=contextlib.nullcontext)
    assert outcome['published_count'] == 1 and outcome['assigned_count'] == 3
    assert outcome['excluded'] == [{'id': 43, 'reason': '题目、判定资料或教师确认的关联已变化'}]
    skill_key = outcome['published_groups'][0]['stable_key']
    assert skill_key.startswith('sk_')
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert [int(row[0]) for row in conn.execute(
            "SELECT DISTINCT question_id FROM effective_evidence_point_knowledge_links WHERE graph_release_id=? AND stable_key=? ORDER BY question_id",
            (outcome['release_id'], skill_key))] == [40, 41, 42]
    assert job_store.get_job(class_record.id).result['outcome'] == 'published'
    assert run_classification_publish_job(context=publication_context, db_path=service.db_path,
        data_root=service.data_root, publication_guard=contextlib.nullcontext) == outcome
    remaining_skills = next(field for field in reserve_items(read, suggestions)['fields'] if field['key'] == 'skills')
    assert not {40, 41, 42}.intersection(remaining_skills['question_ids'])
    assert len(class_calls) == 1
    # 普通字段只留下提词草稿，多个字段不相互挤掉，也不写入正常标签。
    constrained = governance.constrain({'proposed_tags': [
        {'dimension': 'method', 'name': 'TEST-待归并的方法', 'reason': '当前无合适方法'},
        {'dimension': 'model', 'name': 'TEST-待归并的模型', 'reason': '当前无合适模型'},
        {'dimension': 'ability', 'name': 'TEST-待归并的能力', 'reason': '当前无合适能力'}]},
        context={'allowed_term_ids': {key: [] for key in ('knowledge', 'method', 'thought', 'ability', 'model', 'special_type', 'curriculum')}})
    assert {p['dimension'] for p in constrained['proposals']} == {'method', 'model', 'ability'}
    assert all(not constrained['accepted_analysis'][key] for key in ('method', 'model', 'ability'))
    # 对同一批题确认方法词：发布后能读取，也不妨碍以后发布题型。
    from question_bank.services.classification_publish import publish_classifications
    from question_bank.services.pool_type_service import pool_question_snapshot
    method_units = [{'id': f'm{qid}', 'question_id': qid, 'part_id': '', 'point_id': '',
        'reserve_key': 'term:TEST-method'} for qid in (40, 41, 42)]
    method_prepared = {'field': 'method', 'question_ids': [40, 41, 42],
        'base_release_id': outcome['release_id'], 'question_snapshots': pool_question_snapshot(service.db_path, service.data_root, [40, 41, 42]),
        'payload': {'items': method_units}}
    method_group = {'id': 'method', 'action': 'new', 'target_id': '', 'name': 'TEST-确认的方法',
        'definition': '使用明确的变形步骤', 'include_scope': '有完整操作证据', 'exclude_scope': '只有数值结果',
        'section_id': '', 'section_label': '', 'reason': '三题具有相同操作', 'members': [u['id'] for u in method_units]}
    method_outcome = publish_classifications(db_path=service.db_path, data_root=service.data_root,
        prepared=method_prepared, groups=[method_group], source_job_id=class_record.id + 1000,
        on_candidate=lambda *args: None)
    current_catalog = __import__('question_bank.knowledge_graph_release.loader', fromlist=['load_taxonomy_catalog_for_release']).load_taxonomy_catalog_for_release(load_active_release(service.db_path))
    assert any(term['name'] == 'TEST-确认的方法' and term['dimension'] == 'method' for term in current_catalog['terms'])
    from question_bank.taxonomy.attribute_definitions import enrich_attribute_definitions
    assert enrich_attribute_definitions(current_catalog)['revision'] == load_active_release(service.db_path).taxonomy_revision
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert [row[0] for row in conn.execute("SELECT question_id FROM question_tags WHERE tag_type='method' AND tag_value=? ORDER BY question_id",
            (method_outcome['published_groups'][0]['stable_key'],))] == [40, 41, 42]

    # A single reviewed non-mathematical point can finish without a vocabulary release.
    from question_bank.services.classification_reserve import validate_classification_result, ClassificationReserveInvalid
    from question_bank.solution_evidence.knowledge_links import review_skill_requirement, reviewed_skill_points
    review_release = load_active_release(service.db_path).release_id
    for review_qid in (44, 45, 46):
        seed_pool_question(review_qid, str(review_qid))
        with connect(service.db_path, data_root=service.data_root) as conn:
            sync_question_type_labels(conn, review_qid, new_key, [], CurrentKnowledgeResolver.from_connection(conn),
                source='taxonomy', data_root=service.data_root)
            conn.execute("DELETE FROM evidence_point_knowledge_links WHERE question_id=? AND stable_key LIKE 'sk_%'", (review_qid,))
            conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source) VALUES(?,'tag_status',?,'taxonomy')",
                (review_qid, json.dumps({'status': 'link_unmatched', 'part': 'skills', 'review_source': 'model_result',
                    'evidence_version_id': f'{review_qid + 100:064x}', 'graph_release_id': review_release,
                    'point_reasons': {f'{review_qid}p1': 'TEST-等待审定的步骤'}})))
        full_skill_no_match(review_qid, 'TEST-全六册技能均不覆盖，等待教师审定')
    one = prepare_reserve(read, suggestions, 'skills', ['skills:44'])
    assert one['question_count'] == 1
    review_group = {'id': 'not-required', 'action': 'not_applicable', 'target_id': '',
        'name': '', 'definition': '', 'include_scope': '', 'exclude_scope': '', 'section_id': '',
        'reason': 'TEST-本点只写明所选条件，独立数学推理由后续判定点考查',
        'members': [unit['id'] for unit in one['payload']['items']]}
    confirmed = validate_classification_result({'groups': [review_group]}, one['payload'])
    with pytest.raises(ClassificationReserveInvalid, match='至少 3 道'):
        validate_classification_result({'groups': [{**review_group, 'action': 'new', 'name': 'TEST-不足三题',
            'definition': '定义', 'include_scope': '纳入', 'exclude_scope': '排除', 'section_id': section_id}]}, one['payload'])
    with pytest.raises(ClassificationReserveInvalid, match='只有关键步骤'):
        validate_classification_result({'groups': [review_group]}, {**one['payload'], 'field': 'types'})
    one_result = publish_classifications(db_path=service.db_path, data_root=service.data_root,
        prepared=one, groups=confirmed, source_job_id=9890, on_candidate=lambda *args: pytest.fail('审定不发布词表'))
    assert one_result['published_count'] == 0 and one_result['assigned_count'] == 1
    assert load_active_release(service.db_path).release_id == review_release
    assert repair_preview(read, 'all', [44])['completion_by_question'][44]['workflow'] == 'complete'
    assert publish_classifications(db_path=service.db_path, data_root=service.data_root,
        prepared=one, groups=confirmed, source_job_id=9890, on_candidate=lambda *args: None) == one_result
    with connect(service.db_path, data_root=service.data_root) as conn:
        review_skill_requirement(conn, question_id=44, evidence_version_id=f'{144:064x}',
            point_reasons={'44p1': 'TEST-撤回审定'}, source_reference='TEST-revoke', required=True)
    assert repair_preview(read, 'skills', [44])['counts']['skills'] == 1
    with connect(service.db_path, data_root=service.data_root) as conn:
        review_skill_requirement(conn, question_id=44, evidence_version_id=f'{144:064x}',
            point_reasons={'44p1': review_group['reason']}, source_reference='classification:9890')
        assert reviewed_skill_points(conn, [44])[f'{144:064x}']['44p1'] == review_group['reason']
        conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by,graph_release_id,created_at) "
            "SELECT ?,question_id,source_content_hash,schema_version,content_hash,evidence_json,'approved',source_kind,'TEST-review-version',created_by,graph_release_id,'2099-01-01' "
            "FROM question_solution_evidence_versions WHERE evidence_version_id=?", ('b4' * 32, f'{144:064x}'))
    assert repair_preview(read, 'skills', [44])['counts']['skills'] == 1
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("DELETE FROM question_solution_evidence_versions WHERE evidence_version_id=?", ('b4' * 32,))

    # Shrink the batch in this isolated flow to prove the next question advances.
    from question_bank.services import classification_reserve as reserve_module
    keep_calls = []
    def keep_reserve(request):
        keep_calls.append(request['questions'][0]['id'])
        return {'groups': [{**review_group, 'id': 'wait', 'action': 'keep',
            'reason': 'TEST-等待新证据', 'members': [unit['id'] for unit in request['items']]}]}
    with monkeypatch.context() as patch:
        patch.setattr(reserve_module, 'MAX_QUESTIONS', 1)
        first = prepare_reserve(read, suggestions, 'skills', ['skills:45', 'skills:46'])
        assert first['question_ids'] == [45]
        first_job = job_store.create_job('classification_organize', {'field': 'skills',
            'item_keys': first['item_keys'], 'input_fingerprint': first['input_fingerprint']})
        first_ctx = JobContext(job_id=first_job.id, job_type='classification_organize', store=job_store, payload=first_job.payload)
        first_result = run_classification_job(context=first_ctx, read_service=read, taxonomy_suggestions=suggestions,
            ai_service_factory=lambda: SimpleNamespace(organize_classifications=keep_reserve))
        assert first_result['outcome'] == 'no_suggestions'
        assert run_classification_job(context=first_ctx, read_service=read, taxonomy_suggestions=suggestions,
            ai_service_factory=lambda: pytest.fail('同一批不能重复收费')) == first_result
        second = prepare_reserve(read, suggestions, 'skills', ['skills:45', 'skills:46'])
        assert second['question_ids'] == [46]
        second_job = job_store.create_job('classification_organize', {'field': 'skills',
            'item_keys': second['item_keys'], 'input_fingerprint': second['input_fingerprint']})
        second_ctx = JobContext(job_id=second_job.id, job_type='classification_organize', store=job_store, payload=second_job.payload)
        run_classification_job(context=second_ctx, read_service=read, taxonomy_suggestions=suggestions,
            ai_service_factory=lambda: SimpleNamespace(organize_classifications=keep_reserve))
        with pytest.raises(ClassificationReserveInvalid):
            prepare_reserve(read, suggestions, 'skills', ['skills:45', 'skills:46'])
    assert keep_calls == [45, 46]
    # 章节整理也只产出草稿；使用同一确认发布路径，不再自动落正式题型。
    from backend.jobs import chapter_types as chapter_job
    from question_bank.services.chapter_type_service import _chapter_inputs
    frozen_base = load_active_release(service.db_path)
    frozen_volume, chapter_groups = _chapter_inputs(service.db_path, service.data_root, volume['id'])
    chapter_rows = [row for rows_ in chapter_groups.values() for row in rows_ if row['id'] in {40, 41, 42}]
    assert len(chapter_rows) == 3
    chapter = {'chapter_id': chapter_rows[0]['chapter_id'], 'label': 'TEST-章节提案'}
    authorization = {'input_fingerprint': 'e' * 64, 'volume_id': volume['id'], 'request_limit': 1}
    chapter_record = job_store.create_job('chapter_type_organize', {'authorization': authorization})
    chapter_ctx = JobContext(job_id=chapter_record.id, job_type='chapter_type_organize', store=job_store, payload=chapter_record.payload)
    chapter_calls = []
    def chapter_response(request):
        chapter_calls.append(request)
        return {'types': [{'type_id': 'new_chapter_confirm', 'name': 'TEST-章节确认题型', 'definition': 'd',
            'include_scope': 'i', 'exclude_scope': 'e', 'section_id': section_id, 'anchors': ['q40']}],
            'assignments': [{'question_ref': f'q{qid}', 'primary_type_id': 'new_chapter_confirm', 'secondary_type_ids': []}
                for qid in (40, 41, 42)]}
    original_authorized = chapter_job.authorized_chapter_inputs
    chapter_job.authorized_chapter_inputs = lambda **kwargs: (frozen_base, frozen_volume, [(chapter, chapter_rows)])
    try:
        chapter_result = chapter_job.run_chapter_type_job(context=chapter_ctx, question_bank_db_path=service.db_path,
            data_root=service.data_root, ai_service_factory=lambda: SimpleNamespace(organize_chapter_types=chapter_response),
            publication_guard=contextlib.nullcontext)
        assert chapter_result['outcome'] == 'ready_for_review' and chapter_result['published_count'] == 0
        assert load_active_release(service.db_path).release_id == frozen_base.release_id
        assert len(chapter_calls) == 1
        assert chapter_job.run_chapter_type_job(context=chapter_ctx, question_bank_db_path=service.db_path,
            data_root=service.data_root, ai_service_factory=lambda: pytest.fail('等待确认期间不能重新计费'),
            publication_guard=contextlib.nullcontext) == chapter_result
    finally:
        chapter_job.authorized_chapter_inputs = original_authorized
    job_store.finish(chapter_record.id, 'succeeded', result=chapter_result)
    chapter_publish = JobContext(job_id=chapter_record.id + 1, job_type='question_type_pool_publish', store=job_store,
        payload={'source_job_id': chapter_record.id, 'type_ids': [chapter_result['proposal']['types'][0]['type_id']]})
    final_chapter = run_pool_type_publish_job(context=chapter_publish, question_bank_db_path=service.db_path,
        data_root=service.data_root, publication_guard=contextlib.nullcontext)
    assert final_chapter['assigned_count'] == 3 and len(chapter_calls) == 1
    assert job_store.get_job(chapter_record.id).result['outcome'] == 'published'
question_bank_paper_trash__CURRENT_PAPER_QUESTION_FK_CHILDREN = {
    ("authoring_works", "questions", "source_question_id"),
    ("evidence_point_knowledge_links", "questions", "question_id"),
    ("evidence_link_release_sources", "questions", "question_id"),
    ("grading_question_links", "questions", "bank_question_id"),
    ("paper_question_occurrences", "papers", "paper_id"),
    ("paper_question_occurrences", "questions", "question_id"),
    ("question_analysis_items", "questions", "question_id"),
    ("question_content_index", "questions", "question_id"),
    ("question_content_revisions", "questions", "question_id"),
    ("question_document_items", "questions", "bank_question_id"),
    ("question_document_publications", "papers", "paper_id"),
    ("question_duplicate_links", "questions", "question_id"),
    ("question_duplicate_links", "questions", "duplicate_of_question_id"),
    ("question_error_patterns", "questions", "question_id"),
    ("question_fingerprints", "questions", "question_id"),
    ("question_frequency_cache", "questions", "question_id"),
    ("question_part_difficulty_features", "questions", "question_id"),
    ("question_previews", "questions", "question_id"),
    ("question_scope_summary", "questions", "question_id"),
    ("question_solution_evidence_versions", "questions", "question_id"),
    ("question_tags", "questions", "question_id"),
    ("questions", "papers", "paper_id"),
    ("taxonomy_review_applications", "questions", "question_id"),
    ("training_criterion_backfill_items", "questions", "question_id"),
    ("training_criterion_events", "questions", "question_id"),
    ("training_criterion_heads", "questions", "question_id"),
    ("training_criterion_versions", "questions", "question_id"),
    ("training_set_items", "questions", "question_id"),
    ("training_task_items", "questions", "bank_question_id"),
}


def question_bank_paper_trash__paper_question_fk_children(conn) -> set[tuple[str, str, str]]:
    tables = [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    ]
    return {
        (table, str(foreign_key[2]), str(foreign_key[3]))
        for table in tables
        for foreign_key in conn.execute(
            f'PRAGMA foreign_key_list("{table}")'
        ).fetchall()
        if str(foreign_key[2]) in {"papers", "questions"}
    }


def question_bank_paper_trash__seed_complete_analysis_dependencies(
    conn,
    *,
    paper_id: int,
    question_id: int,
) -> None:
    tag_id = int(
        conn.execute(
            "SELECT id FROM question_tags WHERE question_id = ? ORDER BY id LIMIT 1",
            (question_id,),
        ).fetchone()[0]
    )
    stable_key = str(
        conn.execute(
            "SELECT stable_key FROM knowledge_tag_identities ORDER BY stable_key LIMIT 1"
        ).fetchone()[0]
    )
    conn.execute(
        """
        INSERT INTO knowledge_tag_identity_mappings (
            question_tag_id, stable_key, source_value_snapshot
        ) VALUES (?, ?, '全等三角形')
        """,
        (tag_id, stable_key),
    )
    conn.execute(
        """
        INSERT INTO question_fingerprints (
            question_id, base_fingerprint
        ) VALUES (?, 'synthetic-fingerprint')
        """,
        (question_id,),
    )
    conn.execute(
        "INSERT INTO question_frequency_cache (question_id) VALUES (?)",
        (question_id,),
    )
    conn.execute(
        "INSERT INTO authoring_works (work_id, kind, source_question_id, source_snapshot_json) "
        "VALUES ('TEST-kept-authoring', 'adapt', ?, '{\"question\":\"TEST-frozen-source\"}')",
        (question_id,),
    )
    conn.execute(
        """
        INSERT INTO question_previews (
            question_id, preview_type, source_file, image_path
        ) VALUES (?, 'image', 'question_bank/raw_papers/source.docx',
                  'question_bank/previews/q1.png')
        """,
        (question_id,),
    )
    conn.execute(
        """
        INSERT INTO grading_question_links (
            grading_session_id, source_question_id, bank_question_id,
            link_method, status
        ) VALUES ('synthetic-session', 'Q1', ?, 'manual', 'confirmed')
        """,
        (question_id,),
    )

    training_set_id = int(
        conn.execute(
            "INSERT INTO training_sets (name) VALUES ('完整分析测试训练集')"
        ).lastrowid
    )
    conn.execute(
        """
        INSERT INTO training_set_items (training_set_id, question_id)
        VALUES (?, ?)
        """,
        (training_set_id, question_id),
    )
    task_id = int(
        conn.execute(
            "INSERT INTO training_tasks (task_code) VALUES ('delete-snapshot-task')"
        ).lastrowid
    )
    variant_id = int(
        conn.execute(
            """
            INSERT INTO training_variants (
                task_id, variant_key, variant_type
            ) VALUES (?, 'student-variant', 'individual')
            """,
            (task_id,),
        ).lastrowid
    )
    conn.execute(
        """
        INSERT INTO training_task_items (
            variant_id, task_item_code, bank_question_id, stage,
            question_snapshot_json
        ) VALUES (?, 'delete-snapshot-item', ?, 'direct', '{"question":"snapshot"}')
        """,
        (variant_id, question_id),
    )
    conn.execute(
        """
        INSERT INTO training_attempts (task_item_code, student_id)
        VALUES ('delete-snapshot-item', 'synthetic-student')
        """
    )

    analysis_operation = "delete-complete-analysis"
    conn.execute(
        """
        INSERT INTO question_analysis_operations (
            operation_id, input_fingerprint, contract_version,
            requested_projection, status
        ) VALUES (?, ?, 'combined-v2', 'both', 'succeeded')
        """,
        (analysis_operation, "1" * 64),
    )
    conn.execute(
        """
        INSERT INTO question_analysis_items (
            operation_id, question_id, source_content_hash,
            tag_status, criteria_status, tag_payload_hash,
            criteria_payload_json
        ) VALUES (?, ?, ?, 'succeeded', 'succeeded', ?, '{}')
        """,
        (analysis_operation, question_id, "2" * 64, "3" * 64),
    )
    conn.execute(
        """
        INSERT INTO question_analysis_requests (
            request_id, operation_id, projection, batch_hash,
            question_ids_json, status
        ) VALUES (?, ?, 'both', ?, ?, 'succeeded')
        """,
        ("4" * 64, analysis_operation, "5" * 64, f"[{question_id}]"),
    )

    criterion_version_id = "6" * 64
    conn.execute(
        """
        INSERT INTO training_criterion_versions (
            version_id, question_id, version_number, source_content_hash,
            schema_version, status, source_kind, source_reference,
            criteria_json, criteria_hash, quality_status, created_by,
            decision_by, decided_at
        ) VALUES (?, ?, 1, ?, 'training-criteria-draft-v1', 'approved',
                  'combined_model', 'synthetic-analysis', '{}', ?, 'passed',
                  'test', 'teacher', '2026-08-09 10:00:00')
        """,
        (criterion_version_id, question_id, "7" * 64, "8" * 64),
    )
    conn.execute(
        """
        INSERT INTO training_criterion_heads (
            question_id, current_version_id, approved_version_id,
            current_source_hash
        ) VALUES (?, ?, ?, ?)
        """,
        (question_id, criterion_version_id, criterion_version_id, "7" * 64),
    )
    conn.execute(
        """
        INSERT INTO training_criterion_events (
            question_id, version_id, event_type, actor_ref, reason,
            to_status, resulting_revision
        ) VALUES (?, ?, 'approved', 'teacher', 'synthetic approval',
                  'approved', 1)
        """,
        (question_id, criterion_version_id),
    )
    backfill_run_id = "9" * 64
    conn.execute(
        """
        INSERT INTO training_criterion_backfill_runs (
            run_id, request_token, input_fingerprint, question_ids_json,
            status
        ) VALUES (?, ?, ?, ?, 'succeeded')
        """,
        (backfill_run_id, "a" * 32, "b" * 64, f"[{question_id}]"),
    )
    conn.execute(
        """
        INSERT INTO training_criterion_backfill_items (
            run_id, question_id, status, version_id, attempt_count
        ) VALUES (?, ?, 'succeeded', ?, 1)
        """,
        (backfill_run_id, question_id, criterion_version_id),
    )

    publication_operation = "delete-document-publication"
    conn.execute(
        """
        INSERT INTO question_document_publications (
            operation_id, source_revision, snapshot_revision, state,
            manifest_sha256, paper_id, question_ids_json
        ) VALUES (?, ?, ?, 'published', ?, ?, ?)
        """,
        (
            publication_operation,
            "c" * 64,
            "d" * 64,
            "e" * 64,
            paper_id,
            f"[{question_id}]",
        ),
    )
    conn.execute(
        """
        INSERT INTO question_document_items (
            operation_id, source_question_id, content_revision,
            bank_question_id, rich_content_path, asset_paths_json, state
        ) VALUES (?, 'Q1', ?, ?,
                  'question_bank/rich_content/question_1.json',
                  '["question_bank/rich_content/question_1.png"]',
                  'published')
        """,
        (publication_operation, "f" * 64, question_id),
    )
    conn.execute(
        """
        INSERT INTO question_content_revisions (
            question_id, content_revision, source_revision,
            source_regions_json, rich_content_path
        ) VALUES (?, ?, ?, '[]',
                  'question_bank/rich_content/question_1.json')
        """,
        (question_id, "f" * 64, "c" * 64),
    )
    conn.execute(
        """
        INSERT INTO question_document_publication_outbox (
            outbox_id, operation_id, payload_sha256, payload_json,
            status
        ) VALUES (?, ?, ?, '{}', 'delivered')
        """,
        ("0" * 64, publication_operation, "1" * 64),
    )
    conn.execute(
        """
        INSERT INTO taxonomy_review_applications (
            operation_id, proposal_id, question_id, question_tag_id,
            tag_type, tag_value, write_status, undo_status
        ) VALUES ('delete-taxonomy-operation', 'proposal-1', ?, ?,
                  'knowledge_point', '全等三角形', 'written', 'available')
        """,
        (question_id, tag_id),
    )
    conn.execute(
        """
        INSERT INTO question_solution_evidence_versions (
            evidence_version_id, question_id, source_content_hash,
            schema_version, content_hash, evidence_json, status,
            source_kind, source_reference, created_by,
            decision_by, decided_at
        ) VALUES (?, ?, ?, 'question-solution-evidence-v2', ?, '{}',
                  'approved', 'combined_model', 'synthetic-analysis', 'test',
                  'teacher', '2026-08-09 10:00:00')
        """,
        ("2" * 64, question_id, "3" * 64, "4" * 64),
    )
    conn.executemany(
        "INSERT INTO knowledge_graph_releases(release_id,schema_version,taxonomy_revision,content_hash,payload_json,source_reference,created_by) "
        "VALUES(?,'knowledge-graph-release-v1',1,?,'{}','TEST-delete-shared-links','test')",
        [("kgr_TEST-delete-source", "5" * 64), ("kgr_TEST-delete-target", "6" * 64)],
    )
    conn.execute(
        "INSERT INTO evidence_point_knowledge_links(evidence_version_id,question_id,part_id,evidence_point_id,graph_release_id,role,term_id,stable_key,resolution_status,source_kind) "
        "VALUES(?,?,'part-1','point-1','kgr_TEST-delete-source','direct','TEST-key','TEST-key','resolved','teacher')",
        ("2" * 64, question_id),
    )
    conn.execute(
        "INSERT INTO evidence_link_release_sources(evidence_version_id,question_id,graph_release_id,source_release_id,effective_only) "
        "VALUES(?,?,'kgr_TEST-delete-target','kgr_TEST-delete-source',0)", ("2" * 64, question_id),
    )
    conn.execute(
        """
        INSERT INTO question_part_difficulty_features (
            question_id, part_id, features_json, formula_difficulty,
            formula_version, source_content_hash
        ) VALUES (?, 'part-1', '{}', 3.0, 'std-difficulty-v1', 'synthetic')
        """,
        (question_id,),
    )
    kept_question_id = int(
        conn.execute(
            "INSERT INTO questions (question_number, question_text) "
            "VALUES ('kept-outside-paper', '独立保留的合成题目')"
        ).lastrowid
    )
    other_deleted_id = int(
        conn.execute(
            "SELECT id FROM questions WHERE paper_id = ? AND id != ? ORDER BY id LIMIT 1",
            (paper_id, question_id),
        ).fetchone()[0]
    )
    # Cover both foreign-key directions with the other endpoint outside the paper.
    conn.executemany(
        "INSERT INTO question_duplicate_links "
        "(question_id, duplicate_of_question_id, signature) VALUES (?, ?, 'synthetic')",
        [(question_id, kept_question_id), (kept_question_id, other_deleted_id)],
    )
    conn.execute(
        """
        INSERT INTO question_content_index (question_id, content_key)
        VALUES (?, 'synthetic-content-key')
        """,
        (question_id,),
    )
    conn.execute(
        """
        INSERT INTO paper_question_occurrences (
            paper_id, question_id, question_number, signature
        ) VALUES (?, ?, '9', 'synthetic-content-key')
        """,
        (paper_id, question_id),
    )


def question_bank_paper_trash__seed_paper(
    tmp_path: Path,
) -> tuple[QuestionBankWriteService, QuestionBankReadService, int, str, Path]:
    data_root = tmp_path / "data"
    db_path = data_root / "databases" / "question_bank.db"
    initialize_database(db_path)
    install_current_knowledge(db_path)
    source_path = data_root / "question_bank" / "raw_papers" / "source.docx"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(b"source-stays")
    with connect(db_path) as conn:
        paper_id = int(
            conn.execute(
                """
                INSERT INTO papers (
                    title, source_file, import_status, updated_at
                ) VALUES (?, ?, 'completed', ?)
                """,
                ("测试卷", str(source_path), "2026-07-29 12:00:00.000000"),
            ).lastrowid
        )
        first_id = int(
            conn.execute(
                """
                INSERT INTO questions (
                    paper_id, question_number, question_text, is_deleted
                ) VALUES (?, '1', '第一题', 0)
                """,
                (paper_id,),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO questions (
                paper_id, question_number, question_text, is_deleted
            ) VALUES (?, '2', '第二题', 0)
            """,
            (paper_id,),
        )
        previously_deleted_id = int(
            conn.execute(
                """
                INSERT INTO questions (
                    paper_id, question_number, question_text,
                    is_deleted, deleted_at
                ) VALUES (?, '3', '此前单独删除的题', 1, ?)
                """,
                (paper_id, "2026-07-28 09:00:00"),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO question_tags (
                question_id, tag_type, tag_value, source
            ) VALUES (?, 'knowledge_point', '全等三角形', 'manual')
            """,
            (first_id,),
        )
    return (
        QuestionBankWriteService(db_path, data_root=data_root),
        QuestionBankReadService(db_path, data_root=data_root),
        paper_id,
        "2026-07-29 12:00:00.000000",
        source_path,
    )


def test_permanent_delete_handles_every_current_fk_child_of_a_complete_analysis(
    tmp_path: Path,
) -> None:
    writer, _reader, paper_id, version, source_path = question_bank_paper_trash__seed_paper(tmp_path)
    with connect(writer.db_path) as conn:
        question_id = int(
            conn.execute(
                "SELECT id FROM questions WHERE paper_id = ? ORDER BY id LIMIT 1",
                (paper_id,),
            ).fetchone()[0]
        )
        assert question_bank_paper_trash__paper_question_fk_children(conn) == (
            question_bank_paper_trash__CURRENT_PAPER_QUESTION_FK_CHILDREN
        )
        question_bank_paper_trash__seed_complete_analysis_dependencies(
            conn,
            paper_id=paper_id,
            question_id=question_id,
        )
    with connect(writer.db_path) as conn:
        other_question_id = int(
            conn.execute(
                "SELECT id FROM questions WHERE paper_id = ? AND id <> ? "
                "ORDER BY id LIMIT 1",
                (paper_id, question_id),
            ).fetchone()[0]
        )
    rich_content_path = (
        writer.data_root / "question_bank" / "rich_content" / "question_1.json"
    )
    rich_content_path.parent.mkdir(parents=True, exist_ok=True)
    rich_content_path.write_text('{"type":"doc"}', encoding="utf-8")
    other_sidecar_json = rich_content_path.with_name(
        f"question_{other_question_id}.json"
    )
    other_sidecar_gz = rich_content_path.with_name(
        f"question_{other_question_id}.json.gz"
    )
    other_sidecar_json.write_text('{"type":"doc"}', encoding="utf-8")
    other_sidecar_gz.write_bytes(
        gzip.compress(
            (
                f'{{"version":3,"question_id":{other_question_id},'
                '"question_blocks":[{"text":"第二题富文本"}],"answer_blocks":[]}'
            ).encode(),
            mtime=0,
        )
    )
    gz_item = _reader.get_question(other_question_id)
    assert gz_item["rich_content"]["question_blocks"][0]["text"] == "第二题富文本"
    publication_asset_path = rich_content_path.with_suffix(".png")
    publication_asset_path.write_bytes(b"published-asset")

    impact = writer.preview_paper_permanent_delete(
        [PaperPermanentDeleteSelection(paper_id, version)]
    )
    result = writer.permanently_delete_papers(
        [PaperPermanentDeleteSelection(paper_id, version)],
        confirmation_phrase="彻底删除 1 份试卷",
        request_token="f" * 32,
    )

    assert impact.question_count == 3
    assert impact.analysis_record_count == 6
    assert impact.tag_count == 1
    assert impact.training_link_count == 2
    assert impact.knowledge_graph_link_count == 1
    assert impact.owned_file_count == 3
    assert impact.shared_file_count == 1
    assert result.deleted_paper_ids == (paper_id,)
    assert result.deleted_question_count == impact.question_count
    assert result.deleted_tag_count == impact.tag_count
    assert result.deleted_analysis_record_count == impact.analysis_record_count
    assert result.removed_training_link_count == impact.training_link_count
    assert (
        result.removed_knowledge_graph_link_count == impact.knowledge_graph_link_count
    )
    assert result.deleted_file_count == impact.owned_file_count
    assert result.skipped_shared_file_count == impact.shared_file_count
    assert not source_path.exists()
    assert not other_sidecar_json.exists()
    assert not other_sidecar_gz.exists()
    assert rich_content_path.read_text(encoding="utf-8") == '{"type":"doc"}'
    assert publication_asset_path.read_bytes() == b"published-asset"
    with connect(writer.db_path) as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM papers WHERE id = ?", (paper_id,)
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM questions WHERE paper_id = ?", (paper_id,)
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT bank_question_id FROM training_task_items "
                "WHERE task_item_code = 'delete-snapshot-item'"
            ).fetchone()[0]
            is None
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM training_attempts "
                "WHERE task_item_code = 'delete-snapshot-item'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT bank_question_id FROM question_document_items "
                "WHERE operation_id = 'delete-document-publication'"
            ).fetchone()[0]
            is None
        )
        assert (
            conn.execute(
                "SELECT paper_id FROM question_document_publications "
                "WHERE operation_id = 'delete-document-publication'"
            ).fetchone()[0]
            is None
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM question_part_difficulty_features"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM question_duplicate_links").fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM questions WHERE question_number = 'kept-outside-paper'"
            ).fetchone()[0]
            == 1
        )
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        authoring = conn.execute(
            "SELECT source_question_id, source_snapshot_json FROM authoring_works "
            "WHERE work_id='TEST-kept-authoring'"
        ).fetchone()
        assert tuple(authoring) == (None, '{"question":"TEST-frozen-source"}')


def test_paper_delete_rehomes_canonical_question_to_surviving_paper(
    tmp_path: Path,
) -> None:
    """A canonical question referenced by another paper is never deleted."""
    writer, _reader, paper_id, version, _source_path = question_bank_paper_trash__seed_paper(tmp_path)
    with connect(writer.db_path) as conn:
        canonical_id = int(
            conn.execute(
                "SELECT id FROM questions WHERE paper_id = ? ORDER BY id LIMIT 1",
                (paper_id,),
            ).fetchone()[0]
        )
        surviving_paper_id = int(
            conn.execute(
                """
                INSERT INTO papers (
                    title, source_file, import_status, updated_at
                ) VALUES ('2025深圳中考留存卷', 'other-source.docx', 'completed', ?)
                """,
                ("2026-07-30 12:00:00.000000",),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO paper_question_occurrences (
                paper_id, question_id, question_number, signature
            ) VALUES (?, ?, '7', 'shared-content-key')
            """,
            (surviving_paper_id, canonical_id),
        )

    starred = writer.set_exam_reference(surviving_paper_id,
        expected_updated_at="2026-07-30 12:00:00.000000", starred=True)
    assert writer.set_exam_reference(surviving_paper_id,
        expected_updated_at="2026-07-30 12:00:00.000000", starred=True) == starred
    # Reopening the library retains the star, inferred year and paper occurrence.
    reopened = QuestionBankReadService(writer.db_path, data_root=writer.data_root)
    reference = reopened.entrance_exam_profile()
    assert reference["paper_count"] == 1
    assert reference["papers"][0]["year"] == 2025
    assert reopened.exam_references().assess(canonical_id)["status"] == "reference"

    trashed = writer.set_paper_deleted(
        paper_id,
        expected_updated_at=version,
        deleted=True,
    )
    with connect(writer.db_path) as conn:
        row = conn.execute(
            "SELECT paper_id, question_number, is_deleted FROM questions WHERE id = ?",
            (canonical_id,),
        ).fetchone()
        assert int(row["paper_id"]) == surviving_paper_id
        assert str(row["question_number"]) == "7"
        assert int(row["is_deleted"] or 0) == 0

    result = writer.permanently_delete_papers(
        [PaperPermanentDeleteSelection(paper_id, trashed.updated_at)],
        confirmation_phrase="彻底删除 1 份试卷",
        request_token="b" * 32,
    )
    assert result.deleted_paper_ids == (paper_id,)
    with connect(writer.db_path) as conn:
        row = conn.execute(
            "SELECT paper_id, question_number FROM questions WHERE id = ?",
            (canonical_id,),
        ).fetchone()
        assert row is not None, "canonical question must survive its host paper"
        assert int(row["paper_id"]) == surviving_paper_id
        assert str(row["question_number"]) == "7"
        assert (
            conn.execute("SELECT COUNT(*) FROM paper_question_occurrences").fetchone()[
                0
            ]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM questions WHERE paper_id = ?",
                (paper_id,),
            ).fetchone()[0]
            == 0
        )


question_import_duplicates_QUESTION_TEXT = "这是长度足够的测试题目"


question_import_duplicates_ANSWER_TEXT = "42"


question_import_duplicates_PAPER_TEXT = f"1. {question_import_duplicates_QUESTION_TEXT}\n答案：\n1. {question_import_duplicates_ANSWER_TEXT}"


def question_import_duplicates__fake_extract(text: str):
    def extract(path, **_kwargs):
        return ExtractedDocument(
            source_file=str(path),
            page_range="document",
            text=text,
        )

    return extract


def question_import_duplicates__import_paper(
    tmp_path: Path,
    db_path: Path,
    data_root: Path,
    *,
    name: str,
    text: str,
    content: bytes | None = None,
) -> batch_importer.PaperImportFileResult:
    source = tmp_path / name
    source.write_bytes(content if content is not None else f"content-of-{name}".encode("utf-8"))
    result = batch_importer.import_scanned_papers(
        [
            ScannedPaper(
                source_file=str(source), file_type="docx", title=Path(name).stem
            )
        ],
        db_path,
        data_root=data_root,
        archive_sources=False,
    )
    assert result.failed_files == 0
    assert len(result.files) == 1
    return result.files[0]


def question_import_duplicates__single_question_id(db_path: Path, paper_title: str) -> int:
    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT q.id
            FROM questions q
            JOIN papers p ON p.id = q.paper_id
            WHERE p.title = ?
            """,
            (paper_title,),
        ).fetchone()
    assert row is not None
    return int(row["id"])


def question_import_duplicates__seed_tags(db_path: Path, question_id: int) -> None:
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO question_tags (question_id, tag_type, tag_value, confidence, source)
            VALUES (?, 'knowledge_point', '一元一次方程', 0.9, 'test'),
                   (?, 'ability', '运算能力', 0.8, 'test'),
                   (?, 'exam_scope', '中考', 0.7, 'test')
            """,
            (question_id, question_id, question_id),
        )
        conn.execute(
            "UPDATE questions SET difficulty = '4', reason = '基础题' WHERE id = ?",
            (question_id,),
        )


@pytest.fixture()
def question_import_duplicates_bank(tmp_path: Path) -> dict[str, Path]:
    data_root = tmp_path / "user_data"
    db_path = data_root / "databases" / "question_bank.db"
    initialize_database(db_path)
    return {"db": db_path, "data_root": data_root}


def test_identical_stem_with_different_answer_preserves_both_sources_for_review(
    question_import_duplicates_bank: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
) -> None:
    from io import BytesIO
    from docx import Document
    from docx.oxml import parse_xml
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    from docx.opc.constants import RELATIONSHIP_TYPE
    from question_bank.importers import mathtype
    from PIL import Image

    drawing = BytesIO()
    Image.new("RGB", (48, 40), "black").save(drawing, format="PNG")

    # Exercise the real Word import and persistence. Only the installed native
    # translator is replaced; the saved answer must remain searchable text.
    monkeypatch.setattr(mathtype, "_mtef", lambda blob: blob)
    monkeypatch.setattr(mathtype, "_translate_batch", lambda values: {
        key: f'<math xmlns="http://www.w3.org/1998/Math/MathML"><mn>{value.decode()}</mn></math>'
        for key, value in values.items()
    })

    def word_with_formula_answer(answer: str, *, inline: bool = False) -> bytes:
        document = Document()

        def add_formula(paragraph, value):
            part = Part(PackURI(f"/word/embeddings/equation{len(document.part.rels)}.bin"),
                        "application/vnd.openxmlformats-officedocument.oleObject", value.encode())
            relationship_id = document.part.relate_to(part, RELATIONSHIP_TYPE.OLE_OBJECT)
            paragraph.add_run()._r.append(parse_xml(
                '<w:object xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:o="urn:schemas-microsoft-com:office:office" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f'<o:OLEObject ProgID="Equation.DSMT4" r:id="{relationship_id}"/>'
                '</w:object>'
            ))

        document.add_paragraph(f"1. {question_import_duplicates_QUESTION_TEXT}")
        formula_paragraph = document.add_paragraph()
        add_formula(formula_paragraph, "102.56")
        formula_paragraph.add_run().add_picture(BytesIO(drawing.getvalue()))
        if inline:
            formula_paragraph.add_run("【答")
            formula_paragraph.add_run("案】")
            add_formula(formula_paragraph, answer)
        else:
            document.add_paragraph("答案：")
            add_formula(document.add_paragraph("1. "), answer)
        output = BytesIO()
        document.save(output)
        return output.getvalue()

    first_content = word_with_formula_answer("42")
    question_import_duplicates__import_paper(
        tmp_path, question_import_duplicates_bank["db"], question_import_duplicates_bank["data_root"],
        name="a.docx", text=question_import_duplicates_PAPER_TEXT, content=first_content,
    )
    source_id = question_import_duplicates__single_question_id(question_import_duplicates_bank["db"], "a")
    question_import_duplicates__seed_tags(question_import_duplicates_bank["db"], source_id)

    changed = f"1. {question_import_duplicates_QUESTION_TEXT}\n答案：\n1. 43"
    second = question_import_duplicates__import_paper(
        tmp_path, question_import_duplicates_bank["db"], question_import_duplicates_bank["data_root"],
        name="b.docx", text=changed, content=word_with_formula_answer("43", inline=True),
    )

    assert second.question_count == 1
    assert second.exact_duplicate_count == 0
    hint = second.near_duplicate_hints[0]
    assert hint["match_kind"] == "answer_conflict"
    assert hint["matched_paper_title"] == "a"
    assert hint["matched_question_number"] == "1"
    new_id = question_import_duplicates__single_question_id(question_import_duplicates_bank["db"], "b")
    assert hint["question_id"] == new_id
    with connect(question_import_duplicates_bank["db"]) as conn:
        occurrence = conn.execute(
            """
            SELECT occ.question_id
            FROM paper_question_occurrences occ
            JOIN papers p ON p.id = occ.paper_id
            WHERE p.title = 'b'
            """,
        ).fetchone()
        tags = conn.execute(
            "SELECT COUNT(*) AS n FROM question_tags WHERE question_id = ?",
            (source_id,),
        ).fetchone()
    # 答案冲突不能悄悄用旧答案覆盖新来源，也不能传播尚未核对的分析。
    assert occurrence is None
    assert int(tags["n"]) == 3
    with connect(question_import_duplicates_bank["db"]) as conn:
        assert (
            conn.execute(
                "SELECT answer_text FROM questions WHERE id=?", (source_id,)
            ).fetchone()[0]
            == "42"
        )
        imported = conn.execute(
            "SELECT q.answer_text,q.needs_review FROM questions q JOIN papers p ON q.paper_id=p.id WHERE p.title='b'"
        ).fetchone()
        assert tuple(imported) == ("【答案】43", 1)
    assert (tmp_path / "a.docx").read_bytes() == first_content
    reopened = QuestionBankReadService(question_import_duplicates_bank["db"],
                                      data_root=question_import_duplicates_bank["data_root"])
    assert reopened.get_question_for_preview(source_id)["answer_text"] == "42"
    imported_question = reopened.get_question_for_preview(new_id)
    assert imported_question["question_text"] == question_import_duplicates_QUESTION_TEXT + "\n102.56"
    assert imported_question["answer_text"] == "【答案】43"
    from question_bank.services.rich_content_service import load_question_rich_content
    rich = load_question_rich_content(
        new_id, root=question_import_duplicates_bank["data_root"] / "question_bank" / "rich_content",
    )
    assert len(rich["question_blocks"]) == 2
    assert rich["question_blocks"][0]["text"] == "1. " + question_import_duplicates_QUESTION_TEXT
    assert rich["question_blocks"][1]["text"].startswith("102.56[[IMAGE:")
    assert len(parse_xml(rich["question_blocks"][1]["xml"]).xpath('.//*[local-name()="blip"]')) == 1
    assert not parse_xml(rich["answer_blocks"][0]["xml"]).xpath('.//*[local-name()="blip"]')
    assert [block["text"] for block in rich["answer_blocks"]] == ["【答案】43"]
    assert "<m:t>43</m:t>" not in rich["question_blocks"][1]["xml"]
    assert "<m:t>102.56</m:t>" not in rich["answer_blocks"][0]["xml"]
    from question_bank.services.question_read_service import QuestionReadFilters
    matches = reopened.list_questions(QuestionReadFilters(keyword="102.56"))
    assert {item["id"] for item in matches.items} == {source_id, new_id}

    # Confirmed corrections preserve both sources and rich blocks. A conflict
    # on either answer must leave the entire correction unapplied.
    from question_bank.services.question_revision import question_revisions
    from question_bank.services.question_write_service import QuestionWriteConflict
    with connect(question_import_duplicates_bank['db']) as conn:
        revisions = question_revisions(conn, [source_id, new_id])
        original_rows = {row['id']: dict(row) for row in conn.execute(
            'SELECT * FROM questions WHERE id IN (?,?)', (source_id, new_id))}
    writer = QuestionBankWriteService(question_import_duplicates_bank['db'],
        data_root=question_import_duplicates_bank['data_root'])
    corrections = {source_id: 'TEST-核对答案42', new_id: 'TEST-核对答案43'}
    with pytest.raises(QuestionWriteConflict):
        writer.replace_reference_answers(corrections,
            expected_revisions={**revisions, new_id: 'outdated'})
    assert reopened.get_question_for_preview(source_id)['answer_text'] == '42'
    saved_revisions = writer.replace_reference_answers(corrections, expected_revisions=revisions)
    assert saved_revisions != revisions
    assert writer.replace_reference_answers(corrections,
        expected_revisions=revisions) == saved_revisions
    with connect(question_import_duplicates_bank['db']) as conn:
        for row in conn.execute('SELECT * FROM questions WHERE id IN (?,?)', (source_id, new_id)):
            assert row['answer_text'] == corrections[row['id']]
            assert {key: row[key] for key in row.keys() if key not in {'answer_text', 'updated_at'}} == {
                key: value for key, value in original_rows[row['id']].items()
                if key not in {'answer_text', 'updated_at'}}
        assert conn.execute('SELECT COUNT(*) FROM question_tags WHERE question_id=?',
                            (source_id,)).fetchone()[0] == 3
    assert reopened.get_question_for_preview(new_id)['answer_text'] == corrections[new_id]
    assert load_question_rich_content(new_id,
        root=question_import_duplicates_bank['data_root'] / 'question_bank' / 'rich_content') == rich

    # The Q19 answer starts with numbered material before its analysis label.
    # The plain-text answer and rich blocks must keep the same main boundary.
    material = Document()
    material.add_paragraph('TEST-答案边界与图片角色')
    material.add_paragraph('18. TEST-题干图')
    material.add_picture(BytesIO(drawing.getvalue()))
    material.add_paragraph('19. TEST-只有答案图')
    material.add_paragraph('20. TEST-两侧都有图')
    material.add_picture(BytesIO(drawing.getvalue()))
    material.add_paragraph('21. TEST-缺少必需题干图')
    material.add_paragraph('参考答案')
    material.add_paragraph('18. 【答案】TEST-A18')
    material.add_paragraph('【分析】TEST-分析18')
    material.add_paragraph('19. TEST-材料19')
    material.add_paragraph('1. TEST-材料内部一')
    material.add_paragraph('2. TEST-材料内部二')
    material.add_table(rows=1, cols=1).cell(0, 0).text = 'TEST-表格19'
    material.add_paragraph('【分析】TEST-分析19')
    material.add_paragraph('【答案】TEST-A19')
    material.add_picture(BytesIO(drawing.getvalue()))
    material.add_paragraph('20. 【答案】TEST-A20')
    material.add_picture(BytesIO(drawing.getvalue()))
    material.add_paragraph('21. 【答案】TEST-A21')
    material.add_picture(BytesIO(drawing.getvalue()))
    material_bytes = BytesIO()
    material.save(material_bytes)
    imported_material = question_import_duplicates__import_paper(
        tmp_path, question_import_duplicates_bank['db'], question_import_duplicates_bank['data_root'],
        name='TEST-numbered-material.docx', text='', content=material_bytes.getvalue())
    assert imported_material.question_count == 4
    with connect(question_import_duplicates_bank['db']) as conn:
        material_rows = {row['question_number']: dict(row) for row in conn.execute(
            'SELECT id,question_number,answer_text FROM questions WHERE paper_id=?',
            (imported_material.paper_id,))}
        conn.execute('UPDATE questions SET has_images=1 WHERE id=?', (material_rows['21']['id'],))
    assert 'TEST-A18' in material_rows['18']['answer_text']
    assert 'TEST-材料19' not in material_rows['18']['answer_text']
    assert 'TEST-材料内部二' in material_rows['19']['answer_text']
    assert 'TEST-表格19' in material_rows['19']['answer_text']
    assert 'TEST-A19' in material_rows['19']['answer_text']
    assert 'TEST-A20' not in material_rows['19']['answer_text']
    answer_rich = load_question_rich_content(material_rows['19']['id'],
        root=question_import_duplicates_bank['data_root'] / 'question_bank' / 'rich_content')
    assert 'TEST-A19' in '\n'.join(block['text'] for block in answer_rich['answer_blocks'])
    from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader
    image_inputs = QuestionAnalysisInputLoader(db_path=question_import_duplicates_bank['db'],
        data_root=question_import_duplicates_bank['data_root']).load([material_rows[n]['id'] for n in ('18','19','20','21')])
    assert {image.role for image in image_inputs[0].images} == {'question'}
    assert {image.role for image in image_inputs[1].images} == {'answer'}
    assert not image_inputs[1].tagging_context.has_images and image_inputs[1].has_required_images
    from dataclasses import replace
    previous_answer_only = replace(image_inputs[1],
        tagging_context=replace(image_inputs[1].tagging_context, has_images=True))
    assert previous_answer_only.source_content_hash == image_inputs[1].source_content_hash
    assert {image.role for image in image_inputs[2].images} == {'question', 'answer'}
    assert image_inputs[2].has_required_images
    assert {image.role for image in image_inputs[3].images} == {'answer'}
    assert image_inputs[3].tagging_context.has_images and not image_inputs[3].has_required_images


def test_exact_duplicate_entries_report_matched_paper_and_number(
    question_import_duplicates_bank: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
) -> None:
    from unittest.mock import Mock

    from backend.jobs.manager import JobContext
    from backend.jobs.question_import import run_question_import_job
    from backend.jobs.store import JobStore

    monkeypatch.setattr(batch_importer, "_extract_paper", question_import_duplicates__fake_extract(question_import_duplicates_PAPER_TEXT))
    question_import_duplicates__import_paper(
        tmp_path, question_import_duplicates_bank["db"], question_import_duplicates_bank["data_root"], name="a.docx", text=question_import_duplicates_PAPER_TEXT
    )
    source_id = question_import_duplicates__single_question_id(question_import_duplicates_bank["db"], "a")

    data_root = question_import_duplicates_bank["data_root"]
    db_path = question_import_duplicates_bank["db"]
    service = QuestionBankWriteService(db_path, data_root=data_root)
    upload = service.stage_upload(filename="b.docx", content=b"synthetic-paper-b")
    request = service.create_import_request(upload_id=upload.upload_id)
    staged_source = service.load_import_resource(request.request_id).source_path
    store = JobStore(tmp_path / "jobs.db")
    payload = {"request_id": request.request_id}
    failed_job = store.create_job("question_import", payload)
    with monkeypatch.context() as failing:
        failing.setattr(batch_importer, "_extract_paper", Mock(side_effect=RuntimeError("synthetic import failure")))
        failed = run_question_import_job(
            context=JobContext(failed_job.id, "question_import", payload, store),
            question_bank_db_path=db_path, data_root=data_root, write_service=service,
        )
    assert failed["outcome"] == "failed"
    assert failed["retryable"] is True
    assert staged_source.read_bytes() == b"synthetic-paper-b"
    assert service.load_import_resource(request.request_id).source_path == staged_source

    retry_job = store.create_job("question_import", payload)
    second = run_question_import_job(
        context=JobContext(retry_job.id, "question_import", payload, store),
        question_bank_db_path=db_path, data_root=data_root, write_service=service,
    )

    assert second["outcome"] == "complete"
    assert second["exact_duplicate_count"] == 1
    assert second["exact_duplicates"] == [
        {
            "question_number": "1",
            "matched_question_id": source_id,
            "matched_paper_title": "a",
            "matched_question_number": "1",
        }
    ]
    assert not staged_source.exists()
    reopened_service = QuestionBankWriteService(db_path, data_root=data_root)
    resource = reopened_service.load_import_resource(request.request_id)
    assert resource.source_path.parent == data_root / "question_bank" / "raw_papers"
    assert resource.source_path.read_bytes() == b"synthetic-paper-b"
    assert resource.filename == "b.docx"
    assert reopened_service.create_import_request(upload_id=upload.upload_id) == request
    read_service = QuestionBankReadService(db_path, data_root=data_root)
    assert read_service.import_task_filename(request.request_id) == "b.docx"
    with connect(db_path) as conn:
        imported_source = conn.execute(
            "SELECT source_file FROM papers WHERE id = ?",
            (second["imported_paper_ids"][0],),
        ).fetchone()[0]
    assert (data_root / imported_source).read_bytes() == b"synthetic-paper-b"
    preview = read_service.get_question_for_preview(source_id)
    assert Path(preview["source_file"]).read_bytes() == b"content-of-a.docx"

    replay_job = store.create_job("question_import", payload)
    with monkeypatch.context() as replaying:
        extraction = Mock(side_effect=AssertionError("completed import must not extract again"))
        replaying.setattr(batch_importer, "_extract_paper", extraction)
        replay = run_question_import_job(
            context=JobContext(replay_job.id, "question_import", payload, store),
            question_bank_db_path=db_path, data_root=data_root, write_service=reopened_service,
        )
    assert replay["outcome"] == "complete"
    assert replay["imported_papers"] == 0
    extraction.assert_not_called()

    # 超过 30 天未归档的上传副本由后台回收；上传说明与请求记录保留，
    # 之后的重试走既有的“未找到”路径而不是 500。
    import json
    import os
    import time

    from question_bank.services.question_write_service import (
        QuestionImportUploadNotFound,
    )

    uploads_root = data_root / "question_bank" / "import_staging" / "uploads"
    stale_upload = service.stage_upload(filename="stale.docx", content=b"stale-paper")
    stale_request = service.create_import_request(upload_id=stale_upload.upload_id)
    stale_dir = uploads_root / stale_upload.upload_id
    stale_source = stale_dir / "source.docx"
    old_stamp = time.time() - 31 * 24 * 60 * 60
    os.utime(stale_source, (old_stamp, old_stamp))
    fresh_upload = service.stage_upload(filename="fresh.docx", content=b"fresh-paper")
    fresh_source = uploads_root / fresh_upload.upload_id / "source.docx"
    recent_stamp = time.time() - 29 * 24 * 60 * 60
    os.utime(fresh_source, (recent_stamp, recent_stamp))

    recycled = service.recycle_stale_import_uploads()
    assert [item["upload_id"] for item in recycled] == [stale_upload.upload_id]
    assert recycled[0]["freed_bytes"] == len(b"stale-paper")
    assert not stale_source.exists()
    stale_manifest = json.loads((stale_dir / "upload.json").read_text(encoding="utf-8"))
    assert stale_manifest["upload_id"] == stale_upload.upload_id
    assert stale_manifest["payload_recycled_at"]
    assert (stale_dir.parent.parent / "requests" / f"{stale_request.request_id}.json").exists()
    assert fresh_source.read_bytes() == b"fresh-paper"
    assert "payload_recycled_at" not in json.loads(
        (uploads_root / fresh_upload.upload_id / "upload.json").read_text(encoding="utf-8")
    )
    # 已归档上传不含待回收副本，说明保持原样。
    archived_manifest = json.loads(
        (uploads_root / upload.upload_id / "upload.json").read_text(encoding="utf-8")
    )
    assert archived_manifest["archived_source"]
    assert "payload_recycled_at" not in archived_manifest

    with pytest.raises(QuestionImportUploadNotFound):
        service.load_import_resource(stale_request.request_id)
    recycle_retry_job = store.create_job(
        "question_import", {"request_id": stale_request.request_id}
    )
    with pytest.raises(ValueError, match="question import request is unavailable"):
        run_question_import_job(
            context=JobContext(
                recycle_retry_job.id,
                "question_import",
                {"request_id": stale_request.request_id},
                store,
            ),
            question_bank_db_path=db_path,
            data_root=data_root,
            write_service=service,
        )




