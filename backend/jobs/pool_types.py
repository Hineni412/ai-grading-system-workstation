"""新题型储备：一次 AI 整理请求 + 教师勾选后的本地发布。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.files.data_transfer_service import ensure_controlled_path
from question_bank.atomic_files import write_json_atomic
from question_bank.knowledge_graph_release.repository import load_active_release
from question_bank.services.pool_type_service import (
    PoolTypeInvalid, load_pool_question_rows, pool_model_payload,
    pool_question_snapshot, publish_pool_types, validate_pool_result,
)


def _state_path(data_root: Path, job_id: int) -> Path:
    path = Path(data_root) / 'question_bank' / 'pool_type_runs' / f'job-{int(job_id)}.json'
    ensure_controlled_path(path, Path(data_root) / 'question_bank')
    return path


def _load_state(path: Path, fingerprint: str) -> dict[str, Any]:
    state = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {
        'input_fingerprint': fingerprint, 'requests': [], 'status': 'pending'}
    if state.get('input_fingerprint') != fingerprint:
        raise PoolTypeInvalid('任务编号对应的新题型整理请求发生变化')
    return state


def run_pool_type_job(*, context, question_bank_db_path: Path, data_root: Path,
                      ai_service_factory) -> dict[str, Any]:
    payload = context.payload
    volume_id = str(payload.get('curriculum_volume_id') or '')
    question_ids = [int(q) for q in payload.get('question_ids') or []]
    fingerprint = str(payload.get('input_fingerprint') or '')
    path = _state_path(data_root, int(context.job_id))
    state = _load_state(path, fingerprint)
    if state.get('status') in {'ready_for_review', 'published'}:
        return dict(state['result'])
    if any(row.get('status') in {'running', 'outcome_unknown', 'failed'} for row in state['requests']):
        for row in state['requests']:
            if row.get('status') == 'running':
                row['status'] = 'outcome_unknown'
        state['status'] = 'outcome_unknown'
        write_json_atomic(path, state)
        return {'outcome': 'outcome_unknown', 'volume_id': volume_id, 'model_calls': len(state['requests']),
                'retryable': False, 'reason': '已有请求结果未知或失败，本次不会自动追加费用。'}
    context.raise_if_cancelled()
    base = load_active_release(question_bank_db_path)
    if base is None:
        raise PoolTypeInvalid('当前没有已发布的知识标准，无法整理新题型')
    rows = load_pool_question_rows(question_bank_db_path, data_root, question_ids)
    request_payload = pool_model_payload(base, rows)
    if 'question_snapshots' not in state:
        state['question_snapshots'] = {str(qid): snapshot for qid, snapshot in
            pool_question_snapshot(question_bank_db_path, data_root, question_ids).items()}
        write_json_atomic(path, state)
    record = next((item for item in state['requests'] if item.get('question_ids') == question_ids), None)
    if record and record.get('status') in {'validated', 'received'}:
        response = validate_pool_result(record['response'], request_payload)
        record['status'] = 'validated'
        write_json_atomic(path, state)
        model_calls = len(state['requests'])
    else:
        gateway = ai_service_factory()
        organize = getattr(gateway, 'organize_pool_types', None)
        if not callable(organize):
            raise PoolTypeInvalid('题库模型不支持新题型整理，未发起请求')
        record = {'question_ids': question_ids, 'status': 'running'}
        state['requests'].append(record)
        state['status'] = 'running'
        write_json_atomic(path, state)
        context.report(0.3, '整理新题型', f'正在整理 {len(rows)} 道储备题。')
        try:
            raw = organize(request_payload)
        except Exception:
            record['status'] = 'outcome_unknown'
            write_json_atomic(path, state)
            raise PoolTypeInvalid('新题型整理请求结果未知，不自动重发。')
        record.update(status='received', response=raw)
        write_json_atomic(path, state)
        try:
            response = validate_pool_result(raw, request_payload)
        except Exception:
            record['status'] = 'failed'
            write_json_atomic(path, state)
            raise
        record['status'] = 'validated'
        write_json_atomic(path, state)
        model_calls = len(state['requests'])
    snapshots = {int(qid): snapshot for qid, snapshot in state.get('question_snapshots', {}).items()}
    if not snapshots:
        snapshots = pool_question_snapshot(question_bank_db_path, data_root, question_ids)
    section_lookup = {row['section_id']: row for row in request_payload['sections']}
    proposal_types = [{
        'type_id': row['type_id'], 'name': row['name'], 'definition': row['definition'],
        'include_scope': row['include_scope'], 'exclude_scope': row['exclude_scope'],
        'section_id': row['section_id'],
        'section_label': (lambda s: f"{s['volume']} · {s['chapter']} · {s['name']}")(
            section_lookup.get(row['section_id'], {'volume': '', 'chapter': '', 'name': row['section_id']})),
        'anchors': row['anchors'],
        'question_count': sum(1 for a in response['assignments'] if a['primary_type_id'] == row['type_id']),
    } for row in response['types']]
    result = {'outcome': 'ready_for_review', 'volume_id': volume_id,
              'job_id': int(context.job_id), 'model_calls': model_calls,
              'base_release_id': base.release_id,
              'proposal': {'types': proposal_types, 'assignments': response['assignments']},
              'question_snapshots': {str(qid): snapshots[qid] for qid in snapshots},
              'unassigned_question_ids': sorted(set(question_ids) - {
                  int(a['question_ref'][1:]) for a in response['assignments']})}
    state.update(status='ready_for_review', result=result)
    write_json_atomic(path, state)
    context.report(1.0, '整理完成', '新题型提案已就绪，等待教师勾选发布。')
    return result


def run_pool_type_publish_job(*, context, question_bank_db_path: Path, data_root: Path,
                              publication_guard) -> dict[str, Any]:
    payload = context.payload
    source_job_id = int(payload.get('source_job_id') or 0)
    type_ids = [str(t) for t in payload.get('type_ids') or []]
    if not source_job_id or not type_ids:
        raise PoolTypeInvalid('发布缺少整理任务或题型勾选')
    source_path = _state_path(data_root, source_job_id)
    if not source_path.is_file():
        raise PoolTypeInvalid('整理任务不存在或已清理')
    state = json.loads(source_path.read_text(encoding='utf-8'))
    if state.get('status') == 'published':
        if callable(getattr(getattr(context, 'store', None), 'complete_classification_review', None)):
            context.store.complete_classification_review(source_job_id, 'published')
        return dict(state.get('publish_summary') or state['result'])
    result = state['result']
    snapshots = {int(k): v for k, v in result['question_snapshots'].items()}
    volume_id = str(payload.get('curriculum_volume_id') or result['volume_id'])
    if state.get('status') == 'publishing':
        # 上次发布在激活后中断：候选已是活动版则补齐收尾，绝不报“标准已变化”。
        active = load_active_release(question_bank_db_path)
        candidate_id = str(state.get('candidate_release_id') or '')
        if active is not None and active.release_id == candidate_id:
            prep = state.get('publish_prep') or {}
            kept = {str(ref): str(key) for ref, key in (prep.get('kept') or {}).items()}
            ref_to_qid_r = {f'q{qid}': qid for qid in snapshots}
            from question_bank.database.schema import connect
            with connect(question_bank_db_path) as conn:
                assigned = sorted(
                    ref_to_qid_r[ref] for ref, key in kept.items() if ref in ref_to_qid_r
                    and conn.execute(
                        "SELECT 1 FROM question_tags WHERE question_id=? AND tag_type='knowledge_point' "
                        "AND tag_value=?", (ref_to_qid_r[ref], key)).fetchone())
            if not state.get('unassigned_reviews_saved') and result.get('candidate_scope') != 'chapter':
                _save_unassigned_reviews(
                    question_bank_db_path, data_root, source_job_id, volume_id,
                    [qid for qid in snapshots if qid not in set(assigned)], snapshots)
                state['unassigned_reviews_saved'] = True
            summary = {'outcome': 'published', 'volume_id': volume_id,
                       'source_job_id': source_job_id, 'release_id': candidate_id,
                       'published_types': prep.get('published') or [],
                       'assigned_count': len(assigned),
                       'excluded': prep.get('excluded') or [],
                       'dropped_types': prep.get('dropped_types') or [],
                       'remaining_pool_ids': [qid for qid in snapshots if qid not in set(assigned)]}
            state.update(status='published', publish_summary=summary)
            write_json_atomic(source_path, state)
            if callable(getattr(getattr(context, 'store', None), 'complete_classification_review', None)):
                context.store.complete_classification_review(source_job_id, 'published')
            context.report(1.0, '新题型已发布', f"发布 {len(summary['published_types'])} 个题型。")
            return summary
        if active is not None and active.release_id == str(result['base_release_id']):
            # 激活尚未发生，回到就绪态后按原流程重走。
            state['status'] = 'ready_for_review'
        else:
            raise PoolTypeInvalid('知识标准已变化，请重新整理')
    if state.get('status') != 'ready_for_review':
        raise PoolTypeInvalid('整理结果尚未就绪，不能发布')
    base_release_id = str(result['base_release_id'])
    selected = [row for row in result['proposal']['types'] if row['type_id'] in set(type_ids)]
    if not selected:
        raise PoolTypeInvalid('勾选的题型不在本次整理提案中')
    ref_to_qid = {f'q{qid}': qid for qid in (int(a['question_ref'][1:]) for a in result['proposal']['assignments'])}
    assignments = {a['question_ref']: a['primary_type_id'] for a in result['proposal']['assignments']
                   if a['primary_type_id'] in {row['type_id'] for row in selected}}

    def _persist_publishing(candidate_release_id: str, kept_keys: dict, published: list,
                            excluded: list, dropped: list) -> None:
        state.update(status='publishing', candidate_release_id=candidate_release_id,
                     publish_prep={'kept': kept_keys, 'published': published,
                                   'excluded': excluded, 'dropped_types': dropped})
        write_json_atomic(source_path, state)

    with publication_guard():
        context.raise_if_cancelled()
        outcome = publish_pool_types(
            db_path=question_bank_db_path, data_root=data_root, base_release_id=base_release_id,
            selected=selected, assignments=assignments,
            snapshots=snapshots, ref_to_qid=ref_to_qid, on_candidate=_persist_publishing)
        # 未归入已发布题型的题：写入 junior 范围复核，避免候选集变大后被重复送检。
        if result.get('candidate_scope') != 'chapter':
            _save_unassigned_reviews(
                question_bank_db_path, data_root, source_job_id, volume_id,
                [qid for qid in snapshots if qid not in set(outcome['assigned'])],
                snapshots)
        state['unassigned_reviews_saved'] = True
        summary = {'outcome': 'published', 'volume_id': volume_id,
                   'source_job_id': source_job_id, 'release_id': outcome['release_id'],
                   'published_types': outcome['published'],
                   'assigned_count': len(outcome['assigned']),
                   'excluded': outcome['excluded'], 'dropped_types': outcome['dropped_types'],
                   'remaining_pool_ids': [qid for qid in snapshots
                                          if qid not in set(outcome['assigned'])]}
        state.update(status='published', publish_summary=summary)
        write_json_atomic(source_path, state)
        if callable(getattr(getattr(context, 'store', None), 'complete_classification_review', None)):
            context.store.complete_classification_review(source_job_id, 'published')
        context.report(1.0, '新题型已发布', f"发布 {len(summary['published_types'])} 个题型。")
        return summary


def _save_unassigned_reviews(db_path: Path, data_root: Path, organize_job_id: int,
                             volume_id: str, question_ids: list[int],
                             snapshots: dict[int, dict[str, Any]]) -> None:
    """为未被发布的整理题写入 junior 复核结论，防止候选集变大后重复送检。"""
    if not question_ids:
        return
    from backend.jobs.question_bank_repair import _with_type_contracts, load_inputs_by_volume
    from question_bank.database.schema import connect
    from question_bank.question_types import is_type_key, type_candidate_fingerprint
    from question_bank.solution_evidence.part_assessments import source_input_key
    # 与补齐预演同一路径构造 junior 契约：默认 governance 带统一的 state_path；
    # 每题按其分析册别读取（全部试卷共用一个新题型储备）。
    loaded = load_inputs_by_volume(db_path, data_root, question_ids)
    typed = _with_type_contracts(loaded, db_path, junior_ids=set(question_ids))
    with connect(db_path, data_root=data_root) as conn:
        for question in typed:
            saved = snapshots.get(question.question_id)
            qrow = conn.execute(
                'SELECT * FROM questions WHERE id=? AND is_deleted=0',
                (question.question_id,)).fetchone()
            if saved is None or qrow is None or source_input_key(dict(qrow)) != saved['source_hash']:
                continue
            has_type = any(is_type_key(str(row[0])) for row in conn.execute(
                "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point'",
                (question.question_id,)))
            if has_type:
                continue
            review = {'status': 'type_unclassified', 'review_source': 'model_result',
                      'operation_id': f'pool-organize-{int(organize_job_id)}',
                      'release_id': question.taxonomy_snapshot.knowledge_graph_release_id,
                      'source_hash': question.source_content_hash,
                      'type_candidate_fingerprint': type_candidate_fingerprint(question.taxonomy_contract),
                      'reason': '整理新题型时未归入已发布的新题型'}
            conn.execute(
                "INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) "
                "VALUES(?,'tag_status',?,'taxonomy',NULL)",
                (question.question_id, json.dumps(review, ensure_ascii=False, sort_keys=True)))
