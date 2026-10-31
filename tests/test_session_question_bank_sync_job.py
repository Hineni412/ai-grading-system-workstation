from __future__ import annotations
import hashlib
import json
from question_bank.stored_json import load_stored_json
from pathlib import Path
from typing import Any
from dataclasses import replace
import pytest
from backend.config_workspace.publish import load_editor_config
from backend.config_workspace.deferred_analysis import DeferredAnalysisArtifact, DeferredAnalysisArtifactStore
from backend.jobs.manager import JobContext
from backend.jobs.question_bank_sync import _adopt_deferred_analysis_with_links, run_session_question_bank_sync_job
from backend.jobs.store import JobStore
from backend.repositories.db_manager import DBManager
from question_bank.database.schema import connect, initialize_database
from question_bank.models.question import QuestionCreate
from tests.current_knowledge_support import install_current_knowledge
from question_bank.services.question_write_service import QuestionBankWriteService
from tests.question_bank_support import QuestionBankTestStore
from question_bank.solution_evidence import SolutionEvidenceRepository
from question_bank.training_criteria import ConfigQuestionAnalysisSource, GatewayBatchResponse, DeferredAnalysisFailure, DeferredCombinedQuestionAnalysisModule, question_analysis_input_from_config_source
from backend.repositories.grading_database import open_grading_repositories


def test_stale_job_cannot_overwrite_a_newer_sync_owner(
    tmp_path: Path,
) -> None:
    db, session_id, _source, source_sha256, _revision = _configured_session(tmp_path)
    store = JobStore(db.db_path)
    newer_revision = "d" * 64
    db.sessions.update_question_bank_sync_state(
        session_id,
        state="running",
        details={
            "config_revision": newer_revision,
            "job_id": 99,
            "source_paper_sha256": source_sha256,
            "stage": "tagging",
        },
    )

    assert (
        store.transition_question_bank_sync_state_if_owned(
            session_id=session_id,
            job_id=98,
            source_paper_sha256=source_sha256,
            config_revision="e" * 64,
            state="not_started",
            details={"stage": "stale"},
        )
        is False
    )

    unchanged = db.sessions.get_grading_session(session_id)
    assert unchanged is not None
    assert unchanged["question_bank_sync_state"] == "running"
    assert json.loads(unchanged["question_bank_sync_details_json"]) == {
        "config_revision": newer_revision,
        "job_id": 99,
        "source_paper_sha256": source_sha256,
        "stage": "tagging",
    }


def _configured_session(
    tmp_path: Path,
) -> tuple[DBManager, int, Path, str, str]:
    data_root = tmp_path / "data"
    databases = data_root / "databases"
    databases.mkdir(parents=True)
    db = open_grading_repositories(databases / "grading.db")
    db.initialize()
    rubric_path = data_root / "config" / "rubric.json"
    answer_path = data_root / "config" / "answer.json"
    rubric_path.parent.mkdir(parents=True)
    rubric_path.write_text(
        json.dumps(
            {
                "total_score": 100,
                "questions": [
                    {
                        "question_id": "Q1",
                        "question_type": "choice",
                        "max_score": 100,
                        "parts": [
                            {
                                "part_id": "Q1",
                                "part_score": 100,
                                "response_mode": "exact_objective",
                                "steps": [
                                    {
                                        "step_id": "S1",
                                        "step_score": 100,
                                        "core_goal": "选择正确选项",
                                        "required_elements": ["B"],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    answer_path.write_text(
        json.dumps(
            {
                "questions": [
                    {
                        "question_id": "Q1",
                        "canonical_answer": "B",
                        "parts": [{"part_id": "Q1", "answer": "B"}],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    source = data_root / "question_bank" / "raw_papers" / "paper.docx"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"controlled source paper")
    source_sha256 = hashlib.sha256(source.read_bytes()).hexdigest()
    session_id = db.sessions.create_grading_session(
        "同步测试",
        str(rubric_path),
        str(answer_path),
        source_paper_path=str(source),
        source_paper_sha256=source_sha256,
    )
    revision = load_editor_config(db, session_id).revision
    return db, session_id, source, source_sha256, revision


def _deferred_sync_contract() -> dict[str, Any]:
    return {
        "taxonomy_revision": 2,
        "allowed_dimensions": ["knowledge", "ability"],
        "candidates": {
            "knowledge": [
                {
                    "id": "kp_alg_linear_equation",
                    "name": "一元一次方程",
                    "aliases": ["一次方程"],
                }
            ],
            "ability": [
                {
                    "id": "ability-calculation",
                    "name": "运算能力",
                    "aliases": [],
                }
            ],
        },
    }


def _deferred_sync_result(question_id: int) -> dict[str, Any]:
    return {
        "results": [
            {
                "question_id": question_id,
                "tag_analysis": {
                    "method_tags": [],
                    "thought_tags": ["方程思想"],
                    "ability_tags": ["运算能力"],
                    "math_model_tags": [],
                    "special_type_tags": [],
                    "curriculum_sections": ["已废弃的整题章节字段"],
                    "predicted_error_patterns": [],
                    "part_features": [
                        {
                            "part_id": "part-1",
                            "part_label": "第1题",
                            "solo": 1,
                            "reasoning": 0,
                            "computation": 1,
                            "context": 0,
                            "hidden": 0,
                            "cases": 0,
                            "param_dynamic": 0,
                            "trap": 0,
                            "knowledge": 0,
                            "context_kind": "无情境",
                            "evidence": "合成逐小问特征。",
                        }
                    ],
                    "proposed_tags": [],
                },
                "solution_evidence": {
                    "parts": [
                        {
                            "part_id": "part-1",
                            "label": "第1题",
                            "response_mode": "exact_objective",
                            "canonical_answer": "B",
                            "accepted_forms": ["B"],
                            "full_answer": "B",
                            "proof_obligations": [],
                            "visual_requirements": [],
                            "deduction_policy": ["答案不等价则未达成"],
                            "allow_alternative_methods": False,
                            "evidence_points": [
                                {
                                    "evidence_point_id": "answer-1",
                                    "target": "选出正确答案",
                                    "observable_evidence": "作答为 B",
                                    "fine_term_links": [
                                        {
                                            "fine_term_id": "kp_alg_linear_equation",
                                            "fine_term_name": "一元一次方程",
                                            "role": "direct",
                                        }
                                    ],
                                    "equivalent_rules": [],
                                    "counterexamples": ["作答为 A"],
                                }
                            ],
                        }
                    ],
                    "auxiliary_rules": [],
                    "rationale": "合成延期证据。",
                    "confidence": 0.95,
                },
            }
        ]
    }


class _DeferredSyncGateway:
    def __init__(self) -> None:
        self.calls: list[tuple[int, ...]] = []

    def analyze(self, batch: Any, **_kwargs: Any) -> GatewayBatchResponse:
        self.calls.append(batch.question_ids)
        payload = {
            "results": [
                item
                for qid in batch.question_ids
                for item in _deferred_sync_result(qid)["results"]
            ]
        }
        return GatewayBatchResponse(payload=payload, model_name="synthetic-combined-v3")


class _PassThroughTaxonomyGovernance:
    def snapshot(self) -> dict[str, Any]:
        return {
            "terms_by_dimension": {
                "knowledge": [
                    {
                        "id": "kp_alg_linear_equation",
                        "name": "一元一次方程",
                        "aliases": ["一次方程"],
                    }
                ]
            }
        }

    def resolve_term(
        self,
        dimension: str,
        name: str,
    ) -> dict[str, Any] | None:
        if dimension != "knowledge" or name not in {
            "一元一次方程",
            "一次方程",
        }:
            return None
        return {
            "id": "kp_alg_linear_equation",
            "name": "一元一次方程",
            "aliases": ["一次方程"],
        }

    def constrain(
        self,
        raw_analysis: dict[str, Any],
        context: object = None,
    ) -> dict[str, Any]:
        del context
        accepted_fields = {
            field: list(raw_analysis.get(field) or [])
            for field in (
                "knowledge_points",
                "method_tags",
                "thought_tags",
                "ability_tags",
                "math_model_tags",
                "special_type_tags",
                "textbook_chapters",
            )
        }
        return {
            "accepted_fields": accepted_fields,
            "accepted_terms": {
                "knowledge": [
                    {
                        "id": "kp_alg_linear_equation",
                        "name": "一元一次方程",
                    }
                ]
            },
            "proposals": [],
            "retrieval_misses": [],
            "taxonomy_revision": 2,
            "status": "complete",
            "notes": [],
        }


class _DeferredAdoptionTaggingService:
    model = "synthetic-combined-v3"

    def __init__(self, taxonomy_governance: Any | None = None) -> None:
        self.taxonomy_governance = (
            taxonomy_governance or _PassThroughTaxonomyGovernance()
        )

    def taxonomy_contracts(
        self,
        contexts: dict[int, object],
    ) -> dict[int, dict[str, Any]]:
        return {question_id: _deferred_sync_contract() for question_id in contexts}


def _run_deferred_adoption(
    tmp_path: Path,
) -> tuple[dict[str, object], _DeferredSyncGateway, list[int], Path, Path]:
    db, session_id, _source, source_sha256, revision = _configured_session(tmp_path)
    question_bank_db = tmp_path / "data" / "databases" / "question_bank.db"
    initialize_database(question_bank_db)
    install_current_knowledge(question_bank_db)
    source_question = question_analysis_input_from_config_source(
        {
            "question_id": "Q1",
            "question_text": "1 + 1 = ?",
            "answer_text": "",
            "question_type": "choice",
        },
        question_id=1,
        curriculum_volume_id="bnu24-math-g7-upper",
        taxonomy_contract=_deferred_sync_contract(),
    )
    gateway = _DeferredSyncGateway()
    bundle = DeferredCombinedQuestionAnalysisModule(
        gateway=gateway, taxonomy_governance=None
    ).analyze(
        operation_id="config:synthetic:deferred-adoption",
        curriculum_volume_id="bnu24-math-g7-upper",
        sources=(ConfigQuestionAnalysisSource("Q1", source_question),),
    )
    artifact_id = "a" * 32
    source_id = "b" * 32
    source_revision = "c" * 64
    artifact_root = tmp_path / "analysis-artifacts"
    artifact_store = DeferredAnalysisArtifactStore(artifact_root)
    # A saved pre-upgrade rejection must recover after restart without buying
    # the same analysis again. The mathematical result is deliberately intact.
    request = bundle.requests[-1]
    previous = replace(bundle, items=(), failures=(DeferredAnalysisFailure(
        source_question_ref="Q1", analysis_question_id=1,
        request_id=request.request_id, batch_hash=request.batch_hash,
        category="solution_evidence_contract",
        validation_error="solution evidence question_id is invalid",
        rejected_result=_deferred_sync_result(1)["results"][0],
    ),), requests=(*bundle.requests[:-1], replace(request, status="partial", raw_payload={"results": []})))
    artifact_store.save(
        artifact_id=artifact_id, session_id=session_id, source_id=source_id,
        source_revision=source_revision, curriculum_volume_id="bnu24-math-g7-upper", bundle=previous,
    )
    restored = artifact_store.load(
        artifact_id, session_id=session_id, source_id=source_id,
        source_revision=source_revision, curriculum_volume_id="bnu24-math-g7-upper",
    )
    bundle = DeferredCombinedQuestionAnalysisModule(gateway=gateway).retry_failed(
        restored.bundle, sources=(ConfigQuestionAnalysisSource("Q1", source_question),),
        curriculum_volume_id="bnu24-math-g7-upper",
    )
    assert bundle.status == "succeeded"
    assert bundle.items[0].tag_analysis["difficulty"] is None
    from question_bank.training_criteria.analysis import training_criteria_from_solution_evidence
    from question_bank.training_criteria.versioning import evaluate_criterion_quality
    draft = training_criteria_from_solution_evidence(bundle.items[0].solution_evidence, question=source_question)
    assert evaluate_criterion_quality(source_question, draft).passed
    assert "objective_answer_missing" in evaluate_criterion_quality(
        source_question, replace(draft, embedded_evidence_json=""),
    ).codes
    # A full response with a missing key quote is recoverable without another
    # request. A cut-off answer is not, and local-only recovery must stop there.
    import json
    from backend.llm.diagnostics import JsonlDiagnosticJournal
    from backend.llm.json_repair import parse_json_object_locally
    raw = json.dumps(_deferred_sync_result(1), ensure_ascii=False, indent=2).replace('"hidden":', '"hidden:')
    assert "close_object_key_quote" in parse_json_object_locally(raw).report.operations
    with pytest.raises(ValueError):
        parse_json_object_locally('{"answer": "unfinished')
    preserved_string = '{"note": "hidden: 1,", "hidden": 0}'
    assert parse_json_object_locally(preserved_string).payload["note"] == "hidden: 1,"
    failed_parse = replace(previous, failures=(replace(previous.failures[0], category="parse", rejected_result=None),))
    unresolved = DeferredCombinedQuestionAnalysisModule(gateway=gateway).retry_failed(
        failed_parse, sources=(ConfigQuestionAnalysisSource("Q1", source_question),),
        curriculum_volume_id="bnu24-math-g7-upper", local_only=True,
    )
    assert unresolved.failed_source_refs == ("Q1",)
    import hashlib
    journal_path = tmp_path / "TEST-diagnostics.jsonl"
    call_id = hashlib.sha256(f"{request.request_id}\0{1}".encode()).hexdigest()[:24]
    journal_path.write_text(json.dumps({
        "event": "response", "call_id": call_id, "request_id": request.request_id, "attempt": 1,
        "operation_id": previous.operation_id, "raw_response": raw, "response_chars": len(raw),
        "response_sha256": hashlib.sha256(raw.encode()).hexdigest(),
    }), encoding="utf-8")
    journal = JsonlDiagnosticJournal(journal_path)
    assert journal.saved_response(request.request_id, "other-operation") is None
    bundle = DeferredCombinedQuestionAnalysisModule(gateway=gateway).retry_failed(
        failed_parse, sources=(ConfigQuestionAnalysisSource("Q1", source_question),),
        curriculum_volume_id="bnu24-math-g7-upper", local_only=True, saved_response=journal.saved_response,
    )
    assert bundle.status == "succeeded"
    from types import SimpleNamespace
    latex_journal = JsonlDiagnosticJournal(tmp_path / "TEST-diagnostics-latex.jsonl")
    latex_text = json.dumps({"parts": [{"a": "-1+\\sqrt{5}", "b": "\\frac{14}{3}\\sqrt{3}",
                                       "c": "\\left\\{x=1\\right.", "d": "2\\cdot\\sqrt{3}"}]},
                            ensure_ascii=False)
    latex_journal.record_response(
        operation_id=previous.operation_id, request_id="TEST-latex-request", attempt=1,
        request_kind="combined", protocol="responses", model="TEST-model",
        endpoint_host="TEST-host", response=SimpleNamespace(output_text=latex_text),
        elapsed_ms=1)
    assert latex_journal.saved_response("TEST-latex-request", previous.operation_id) == latex_text
    latest_text = '{"TEST-latest":2}'
    latex_journal.record_response(
        operation_id=previous.operation_id, request_id='TEST-latex-request', attempt=2,
        request_kind='combined', protocol='responses', model='TEST-model',
        endpoint_host='TEST-host', response=SimpleNamespace(output_text=latest_text), elapsed_ms=1)
    assert latex_journal.saved_response('TEST-latex-request', previous.operation_id) == latest_text
    latex_journal.record_request(
        operation_id=previous.operation_id, request_id='TEST-latex-request', attempt=3,
        request_kind='combined', protocol='responses', model='TEST-model', endpoint_host='TEST-host',
        kwargs={'input': 'TEST'}, retry_limit=0, retry_index=0, timeout_seconds=1)
    assert latex_journal.saved_response('TEST-latex-request', previous.operation_id) is None
    path_text = json.dumps({"a": "D:\\TEST-data\\user_data\\a.json", "b": "\\\\TEST-host\\share\\a.json"})
    path_journal = JsonlDiagnosticJournal(tmp_path / "TEST-diagnostics-paths.jsonl")
    path_journal.record_response(
        operation_id=previous.operation_id, request_id="TEST-path-request", attempt=1,
        request_kind="combined", protocol="responses", model="TEST-model",
        endpoint_host="TEST-host", response=SimpleNamespace(output_text=path_text),
        elapsed_ms=1)
    assert path_journal.saved_response("TEST-path-request", previous.operation_id) is None
    path_call = path_journal.get_call(
        hashlib.sha256(b"TEST-path-request\x001").hexdigest()[:24])
    path_call_text = json.dumps(path_call, ensure_ascii=False)
    assert "[LOCAL_PATH_REDACTED]" in path_call_text
    assert "TEST-data" not in path_call_text and "TEST-host\\share" not in path_call_text
    artifact = artifact_store.save(
        artifact_id=artifact_id,
        session_id=session_id,
        source_id=source_id,
        source_revision=source_revision,
        curriculum_volume_id="bnu24-math-g7-upper",
        bundle=bundle,
    )
    store = JobStore(db.db_path)
    job = store.create_job(
        "question_bank_sync",
        {
            "session_id": session_id,
            "mode": "sync",
            "config_revision": revision,
            "source_paper_sha256": source_sha256,
            "curriculum_volume_id": "bnu24-math-g7-upper",
            "analysis_artifact_id": artifact.artifact_id,
            "analysis_artifact_hash": artifact.content_hash,
            "analysis_source_id": source_id,
            "analysis_source_revision": source_revision,
        },
    )
    assert store.mark_running(job.id)
    context = JobContext(
        job_id=job.id, job_type=job.job_type, payload=job.payload, store=store
    )
    imported_ids: list[int] = []

    def import_runner(**_kwargs: Any) -> dict[str, object]:
        if imported_ids:
            return {
                "outcome": "complete",
                "successful_question_ids": [imported_ids[0]],
                "failed_question_ids": [],
                "failed_count": 0,
                "retryable": False,
            }
        with connect(question_bank_db) as connection:
            numbers = ("1",)
            question_ids = [
                int(
                    connection.execute(
                        "\n                        INSERT INTO questions (\n                            question_number, question_type, question_text,\n                            answer_text, source_file\n                        ) VALUES (?, 'choice', ?, 'B', 'paper.docx')\n                        ",
                        (number, f"{number} + 1 = ?"),
                    ).lastrowid
                )
                for number in numbers
            ]
        imported_ids.extend(question_ids)
        return {
            "outcome": "complete",
            "successful_question_ids": question_ids,
            "failed_question_ids": [],
            "failed_count": 0,
            "retryable": False,
        }

    def unexpected_tagging_runner(**_kwargs: Any) -> dict[str, object]:
        pytest.fail("deferred adoption must not call the tagging model runner")

    governance = _PassThroughTaxonomyGovernance()
    result = run_session_question_bank_sync_job(
        context=context,
        grading_db=db,
        question_bank_db_path=question_bank_db,
        data_root=tmp_path / "data",
        write_service=QuestionBankWriteService(
            question_bank_db, data_root=tmp_path / "data"
        ),
        question_import_runner=import_runner,
        tagging_sync_runner=unexpected_tagging_runner,
        ai_service_factory=lambda: _DeferredAdoptionTaggingService(governance),
        taxonomy_governance=governance,
        analysis_artifact_root=artifact_root,
    )
    return (
        result,
        gateway,
        imported_ids,
        question_bank_db,
        artifact_root / f"deferred_question_analysis_{artifact.artifact_id}.json",
    )


def test_sync_adopts_deferred_tags_and_evidence_without_tagging_model(
    tmp_path: Path,
) -> None:
    # 考试配置仍向网关提供完整知识候选，题库开关不改变默认请求。
    from types import SimpleNamespace
    from question_bank.training_criteria.adapters import OpenAICombinedAnalysisGateway
    from question_bank.training_criteria.analysis import PlannedAnalysisBatch
    request_samples = []
    exam_question = question_analysis_input_from_config_source({'question_id': 'Q1',
        'question_text': 'TEST-考试题', 'answer_text': 'B', 'question_type': 'choice'}, question_id=1,
        curriculum_volume_id='bnu24-math-g7-upper', taxonomy_contract=_deferred_sync_contract())
    def exam_response(**kwargs):
        request_samples.append(kwargs['kwargs'])
        return SimpleNamespace(output_text=json.dumps(_deferred_sync_result(1)))
    OpenAICombinedAnalysisGateway(protocol_adapter=SimpleNamespace(responses=exam_response), model_name='TEST-model').analyze(
        PlannedAnalysisBatch((exam_question,), 0, 0), operation_id='TEST-exam-default', request_id='TEST-exam-default-1', projection='both')
    exam_prompt = json.loads(request_samples[0]['input'][-1]['content'][0]['text'])
    assert 'kp_alg_linear_equation' in json.dumps(exam_prompt['questions'][0]['candidate_contract'])
    assert 'fine_term_links 只能引用' in exam_prompt['rules']
    result, gateway, imported_ids, question_bank_db, artifact_path = (
        _run_deferred_adoption(tmp_path)
    )

    assert result["outcome"] == "complete", result
    assert result["tagged_count"] == 1
    assert result["evidence_count"] == 1
    assert result["criteria_count"] == 1
    assert result["taxonomy_review_count"] == 0
    assert result["taxonomy_review_question_ids"] == []
    assert result["retryable"] is False
    assert result["analysis_artifact_consumed"] is True
    assert gateway.calls == [(1,)]
    saved = QuestionBankTestStore(question_bank_db).get_question(imported_ids[0])
    assert saved is not None
    assert float(saved["difficulty"]) == 1.5  # Formula from features, no legacy model score.
    # 整题知识点改由判定点关联派生，模型标签只带能力等维度。
    assert any(
        tag["tag_type"] == "ability" and tag["tag_value"] == "运算能力"
        for tag in saved["tags"]
    )
    assert not any(
        tag["tag_type"] == "knowledge_point" and tag["tag_value"] == "一元一次方程"
        for tag in saved["tags"]
    )
    evidence = SolutionEvidenceRepository(question_bank_db).latest(imported_ids[0])
    assert evidence is not None
    assert evidence["evidence"]["question_id"] == imported_ids[0]
    assert evidence["evidence"]["schema_version"] == "question-solution-evidence-v2"
    assert evidence["evidence"]["parts"][0]["canonical_answer"] == "B"
    assert (
        evidence["evidence"]["parts"][0]["evidence_points"][0]["fine_term_links"][0][
            "role"
        ]
        == "direct"
    )
    with connect(question_bank_db) as connection:
        criterion = connection.execute(
            """
            SELECT source_kind, criteria_json
            FROM training_criterion_versions
            WHERE question_id = ?
            """,
            (imported_ids[0],),
        ).fetchone()
    assert criterion is not None
    assert criterion["source_kind"] == "confirmed_rubric_adapter"
    criterion_payload = load_stored_json(criterion["criteria_json"])
    assert criterion_payload["points"][0]["target"] == "给出正确或等价答案"
    assert criterion_payload["points"][0]["observable_evidence"] == "B"
    assert not artifact_path.exists()

    # Receive-time feature details survive taxonomy normalization. The saved
    # numeric outliers are clamped once and retain their correction through saves.
    from question_bank.models.tag_schema import TagAnalysis, TaggingContext
    from question_bank.services.ai_tagging_service import AITaggingResult, _with_quality
    feature = _deferred_sync_result(1)['results'][0]['tag_analysis']['part_features'][0]
    bad_feature = {**feature, 'part_id': 'part-3', 'part_label': '（3）', 'knowledge': 3}
    context = TaggingContext(question_text='TEST-题干', question_type='解答题',
                             evidence_parts=[{'part_id': 'part-3'}])
    corrected = _with_quality(AITaggingResult(ok=True, mock_mode=False,
        analysis=TagAnalysis.from_dict({'ability_tags': ['运算能力'], 'part_features': [bad_feature]})),
        context, governance=_PassThroughTaxonomyGovernance(), taxonomy_contract=_deferred_sync_contract())
    assert corrected.quality_status == 'complete'
    assert corrected.analysis.part_features[0]['knowledge'] == 2
    corrections = [{'field': 'knowledge', 'returned': 3, 'saved': 2}]
    assert corrected.analysis.part_features[0]['corrections'] == corrections
    assert any('已校正' in note and 'knowledge' in note and '3' in note and '2' in note for note in corrected.quality_notes)
    reparsed = TagAnalysis.from_dict(corrected.analysis.to_dict())
    assert reparsed.part_features[0]['corrections'] == corrections
    assert 'part_feature_issues' not in reparsed.to_dict()
    from question_bank.services.standard_difficulty import save_assessment, load_assessment
    with connect(question_bank_db) as conn:
        assessment = save_assessment(conn, question_id=imported_ids[0], part_features=reparsed.part_features,
            content_fingerprint='f' * 64, model_name='TEST-model')
        raw_features = json.loads(conn.execute('SELECT features_json FROM question_part_difficulty_features WHERE question_id=? AND is_active=1',
            (imported_ids[0],)).fetchone()[0])
    assert raw_features['knowledge'] == 2 and raw_features['corrections'] == corrections
    assert assessment['question_formula'] == 2.2
    reopened_assessment = load_assessment(question_bank_db, question_id=imported_ids[0], current_fingerprint='f' * 64)
    assert reopened_assessment['parts'][0]['corrections'] == corrections
    assert reopened_assessment['question_formula'] == 2.2
    missing_feature = {**bad_feature, 'knowledge': 0}
    del missing_feature['computation']
    missing = _with_quality(AITaggingResult(ok=True, mock_mode=False,
        analysis=TagAnalysis.from_dict({'ability_tags': ['运算能力'], 'part_features': [missing_feature]})),
        context, governance=_PassThroughTaxonomyGovernance(), taxonomy_contract=_deferred_sync_contract())
    assert missing.quality_status == 'invalid'
    assert any('computation' in note and '缺失' in note and '0～2' in note for note in missing.quality_notes)
    wrong_part = _with_quality(AITaggingResult(ok=True, mock_mode=False,
        analysis=TagAnalysis.from_dict({'ability_tags': ['运算能力'], 'part_features': [feature]})),
        context, governance=_PassThroughTaxonomyGovernance(), taxonomy_contract=_deferred_sync_contract())
    assert wrong_part.quality_status == 'invalid'
    assert any('part-3' in note and '缺少' in note for note in wrong_part.quality_notes)
    assert any('part-1' in note and '未知小问标识' in note for note in wrong_part.quality_notes)
    assert gateway.calls == [(1,)]


def test_deferred_adoption_isolates_unreadable_questions_without_new_model_calls(tmp_path):
    database = tmp_path / 'TEST-deferred-isolation.db'
    initialize_database(database)
    install_current_knowledge(database)
    question_ids = [QuestionBankTestStore(database).add_question(
        QuestionCreate(question_number=str(index), question_text=f'{index} + 1 = ?',
            answer_text='B', question_type='choice')) for index in (1, 2)]
    sources = tuple(ConfigQuestionAnalysisSource(f'Q{index}',
        question_analysis_input_from_config_source({
            'question_id': f'Q{index}', 'question_text': f'{index} + 1 = ?',
            'answer_text': 'B', 'question_type': 'choice',
        }, question_id=index, curriculum_volume_id='bnu24-math-g7-upper',
        taxonomy_contract=_deferred_sync_contract())) for index in (1, 2))
    gateway = _DeferredSyncGateway()
    bundle = DeferredCombinedQuestionAnalysisModule(gateway=gateway).analyze(
        operation_id='config:TEST-deferred-isolation',
        curriculum_volume_id='bnu24-math-g7-upper', sources=sources)
    calls_before_adoption = list(gateway.calls)
    artifact = DeferredAnalysisArtifact(artifact_id='a' * 32, session_id=1,
        source_id='b' * 32, source_revision='c' * 64,
        curriculum_volume_id='bnu24-math-g7-upper', bundle=bundle, content_hash='d' * 64)
    damaged_id = question_ids[1]
    sidecar = tmp_path / f'question_bank/rich_content/question_{damaged_id}.json'
    sidecar.parent.mkdir(parents=True)
    sidecar.write_text('{TEST-corrupt', encoding='utf-8')
    result = _adopt_deferred_analysis_with_links(artifact=artifact, session_id=1,
        question_bank_db_path=database, data_root=tmp_path,
        links={f'Q{index}': {'bank_question_id': qid}
            for index, qid in enumerate(question_ids, 1)},
        ai_service_factory=_DeferredAdoptionTaggingService,
        taxonomy_governance=_PassThroughTaxonomyGovernance())
    assert result['outcome'] == 'partial'
    assert result['requested_count'] == 2
    assert result['successful_question_ids'] == question_ids[:1]
    assert result['failed_question_ids'] == [damaged_id]
    assert result['failed_count'] == 1
    assert result['tagged_count'] == result['evidence_count'] == result['criteria_count'] == 1
    assert result['failures'][0]['reason_code'] == 'rich_content_invalid_json'
    assert result['adoption_results'][1]['input_error_code'] == 'rich_content_invalid_json'
    assert gateway.calls == calls_before_adoption
    assert SolutionEvidenceRepository(database).latest(damaged_id) is None
    assert QuestionBankTestStore(database).get_question(damaged_id)['tags'] == []
