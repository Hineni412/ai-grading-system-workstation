from __future__ import annotations
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from question_bank.database.schema import connect, initialize_database


import fitz


from question_bank.personalized_papers import PersonalizedPaperModule
from question_bank.personalized_papers.latex_render import LatexRenderError
from question_bank.recommendation.personalized import PersonalizedRecommendationConfig, PersonalizedRecommendationModule
from tests.training.test_personalized_recommendation import NOW, SK_PARENTS, _diagnosis, _install_release_with_skills, _seed_recommendation_sources
from typing import Any
from question_bank.solution_evidence import CoreResolution


from backend.api.app import create_app
from backend.api.dependencies import get_data_root, get_job_manager, get_question_bank_db_path, get_training_criterion_module
from backend.jobs.manager import JobManager
from backend.jobs.store import JobStore

from question_bank.models.tag_schema import TaggingContext
from question_bank.training_criteria import (ApprovedCriterionMissing, CriterionReviewCommand,
    QuestionAnalysisInput, TrainingCriteriaDraft, TrainingCriterionModule)


from dataclasses import replace
from io import BytesIO

import cv2

import numpy

from question_bank.training_submissions import CreateScanBatchCommand, IngestUploadCommand, TrainingSubmissionModule














def personalized_papers__diagnosis(**kwargs):
    """Keep export fixtures within their candidate bank's 4-6 difficulty band."""
    diagnosis = _diagnosis(**kwargs)
    for student in diagnosis["students"]:
        for point in student["weak_points"]:
            for ref in point["source_question_refs"]:
                ref["score_awarded"] = 0.8 * ref["full_score"]
    return diagnosis


class personalized_papers_SyntheticPdfConverter:
    def __init__(self, *, fail: bool = False, pages: int = 2) -> None:
        self.fail = fail
        self.pages = pages

    def convert(self, source_docx: Path, output_pdf: Path) -> None:
        if self.fail:
            raise OSError("synthetic conversion failure")
        document = fitz.open()
        try:
            for page_number in range(1, self.pages + 1):
                page = document.new_page(width=595, height=842)
                page.insert_text(
                    fitz.Point(72, 96),
                    f"Synthetic reviewed page {page_number}",
                    fontsize=14,
                )
            document.save(output_pdf)
        finally:
            document.close()


class personalized_papers_SyntheticLatexCompiler:
    def __init__(self, *, fail: bool = False, pages: int = 2) -> None:
        self.fail = fail
        self.pages = pages

    @property
    def available(self) -> bool:
        return True

    def compile(self, tex_source: str, output_pdf: Path, *, auxiliary_directory=None, offline=False,
                validate_layout=False, measure_only=False) -> None:
        if self.fail:
            raise LatexRenderError("synthetic latex failure")
        import re
        markers = re.findall(r"\\LayoutPosition\{(Q:question-(\d+):0:end)\}", tex_source)
        assert auxiliary_directory and offline and validate_layout and markers
        (auxiliary_directory / "paper.positions").write_text(
            "".join(f"{label}|{i}\n" for i, (label, _) in enumerate(markers, 1)), encoding="utf-8")
        document = fitz.open()
        try:
            for _, number in markers:
                page = document.new_page(width=595, height=842)
                page.insert_text(
                    fitz.Point(72, 96),
                    f"{number}. Synthetic latex question",
                    fontsize=14,
                )
            document.save(output_pdf)
        finally:
            document.close()


@pytest.fixture()
def personalized_papers_paper_workspace(
    tmp_path: Path,
) -> tuple[PersonalizedPaperModule, dict[str, object], dict[str, object], Path, Path]:
    data_root = tmp_path / "data"
    db_path = data_root / "databases" / "question_bank.db"
    initialize_database(db_path)
    _install_release_with_skills(db_path, revision=3, skill_parents=SK_PARENTS)
    _seed_recommendation_sources(db_path, data_root)
    recommendation = PersonalizedRecommendationModule(
        db_path=db_path,
        data_root=data_root,
        clock=lambda: NOW,
    )
    diagnosis = personalized_papers__diagnosis(student_ids=("SYN-S01",))
    config = PersonalizedRecommendationConfig(question_count=8, expected_minutes=120)
    draft = recommendation.create(
        request_token="1" * 32, diagnosis=diagnosis, config=config, actor_ref="teacher-1",
    )
    first = diagnosis["students"][0]
    batch_draft = recommendation.create(
        request_token="2" * 32,
        diagnosis={**diagnosis, "students": [
            {**first, "student_id": f"SYN-S{number:02d}",
             "student_code": f"S{number:02d}", "student_name": f"TEST卷{number:02d}"}
            for number in range(1, 6)
        ]},
        config=config,
        actor_ref="teacher-1",
    )
    module = PersonalizedPaperModule(
        db_path=db_path,
        data_root=data_root,
        pdf_converter=personalized_papers_SyntheticPdfConverter(),
        latex_compiler=personalized_papers_SyntheticLatexCompiler(),
        clock=lambda: NOW,
    )
    return module, draft, batch_draft, db_path, data_root


class solution_evidence_semantics_Resolver:
    def resolve(self, fine_term_id: str) -> CoreResolution:
        if fine_term_id in {"kp_alg_linear_equation", "knowledge-fine-linear"}:
            return CoreResolution(
                status="resolved",
                stable_keys=("kp_alg_linear_equation",),
                reason="test",
            )
        return CoreResolution(status="unmapped", reason="test")


def solution_evidence_semantics__evidence_payload(
    question_id: int,
    *,
    invented_term: bool = False,
) -> dict[str, Any]:
    direct_id = "invented-term" if invented_term else "kp_alg_linear_equation"
    direct_name = "模型新造词" if invented_term else "一元一次方程"
    return {
        "schema_version": "question-solution-evidence-v1",
        "question_id": question_id,
        "parts": [
            {
                "part_id": "part-1",
                "label": "第1问",
                "response_mode": "process_required",
                "canonical_answer": "",
                "accepted_forms": [],
                "full_answer": "由等式性质移项并化简，得到结论。",
                "proof_obligations": ["说明所用等式性质", "写出结论"],
                "visual_requirements": [],
                "deduction_policy": ["缺少关键变形依据时该步骤未达成"],
                "allow_alternative_methods": True,
                "evidence_points": [
                    {
                        "evidence_point_id": "step-1",
                        "target": "正确移项",
                        "observable_evidence": "写出等价变形后的方程",
                        "fine_term_links": [
                            {
                                "fine_term_id": direct_id,
                                "fine_term_name": direct_name,
                                "role": "direct",
                            },
                            {
                                "fine_term_id": "knowledge-fine-linear",
                                "fine_term_name": "移项解方程",
                                "role": "supporting_prerequisite",
                            },
                        ],
                        "equivalent_rules": ["等价变形顺序可不同"],
                        "counterexamples": ["改变等号一侧符号但另一侧不变"],
                    }
                ],
            }
        ],
        "auxiliary_rules": ["符号等价即可"],
        "rationale": "按可观察解题过程拆分。",
        "confidence": 0.92,
    }


def training_criterion_api__seed(database: Path) -> None:
    initialize_database(database)
    with connect(database) as connection:
        paper_id = connection.execute(
            """
            INSERT INTO papers (title, import_status)
            VALUES ('P4-10 API 合成试卷', 'completed')
            """
        ).lastrowid
        connection.executemany(
            """
            INSERT INTO questions (
                id, paper_id, question_number, question_type,
                question_text, answer_text
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                (1, paper_id, "1", "计算题", "解方程 x+1=2", "x=1"),
                (2, paper_id, "2", "选择题", "选择正确选项", "C"),
            ),
        )


def training_criterion_api__client(tmp_path: Path):
    data_root = tmp_path / "data"
    database = data_root / "databases" / "question_bank.db"
    training_criterion_api__seed(database)
    module = TrainingCriterionModule(database)
    manager = JobManager(JobStore(tmp_path / "jobs.db"), max_workers=1)

    def backfill_handler(context):
        ids = module.claim_backfill(context.payload["run_id"])
        for question_id in ids:
            module.finish_backfill_item(
                run_id=context.payload["run_id"],
                question_id=question_id,
                status="failed",
                error_category="synthetic",
            )
        run = module.complete_backfill(context.payload["run_id"])
        return {
            "run_id": run["run_id"],
            "status": run["status"],
            "successful_question_ids": [],
            "failed_question_ids": list(ids),
            "retryable": True,
            "question_text": "must not leak",
        }

    manager.register("criterion_backfill", backfill_handler)
    app = create_app()
    app.dependency_overrides[get_data_root] = lambda: data_root
    app.dependency_overrides[get_question_bank_db_path] = lambda: database
    app.dependency_overrides[get_training_criterion_module] = lambda: module
    app.dependency_overrides[get_job_manager] = lambda: manager
    return TestClient(app), manager, module, database


def training_criterion_api__draft_body(*, revision: int, parent: str | None):
    return {
        "expected_revision": revision,
        "parent_version_id": parent,
        "reason": "教师手工建立判定点",
        "points": [
            {
                "point_id": "p-relation",
                "target": "建立等量关系",
                "observable_evidence": "列出正确方程",
                "equivalent_rules": [],
                "counterexamples": [],
            },
            {
                "point_id": "p-answer",
                "target": "得到结论",
                "observable_evidence": "写出 x=1",
                "equivalent_rules": ["1=x"],
                "counterexamples": [],
            },
        ],
        "auxiliary_rules": ["书写清晰但不计数"],
        "rationale": "教师核对",
        "confidence": 1,
    }


def test_teacher_can_create_review_and_read_immutable_criterion_version(
    tmp_path: Path,
) -> None:
    client, _manager, _module, database = training_criterion_api__client(tmp_path)

    missing = client.get("/api/question-bank/criteria/questions/1")
    created = client.post(
        "/api/question-bank/criteria/questions/1/drafts",
        json=training_criterion_api__draft_body(revision=0, parent=None),
    )

    assert missing.status_code == 200
    assert missing.json()["state"] == "missing"
    assert created.status_code == 200, created.text
    proposed = created.json()
    assert proposed["available"] is True
    version_id = proposed["current_version"]["version_id"]
    approved = client.post(
        "/api/question-bank/criteria/questions/1/review",
        json={
            "version_id": version_id,
            "expected_revision": proposed["revision"],
            "action": "approve",
            "reason": "原题、答案和判定点已核对",
        },
    )

    assert approved.status_code == 200, approved.text
    assert approved.json()["available"] is True
    old_version = client.get(f"/api/question-bank/criteria/versions/{version_id}")
    assert old_version.status_code == 200
    assert old_version.json()["status"] == "approved"

    from question_bank.services.question_write_service import QuestionBankWriteService

    writer = QuestionBankWriteService(database, data_root=database.parent.parent)
    writer.replace_reference_answers({1: "x=2"}, expected_revisions={1: writer.get_revision(1)})
    stale = client.get("/api/question-bank/criteria/questions/1")
    assert stale.status_code == 200
    assert stale.json()["available"] is False
    assert stale.json()["state"] == "stale"
    assert stale.json()["current_version"]["status"] == "approved"
    assert (
        client.get(f"/api/question-bank/criteria/versions/{version_id}").json()[
            "criteria"
        ]
        == old_version.json()["criteria"]
    )


def test_atomic_criterion_approval_and_revision_conflict_are_public(
    tmp_path: Path, monkeypatch,
) -> None:
    client, manager, module, database = training_criterion_api__client(tmp_path)
    created = client.post(
        "/api/question-bank/criteria/questions/1/drafts",
        json={
            **training_criterion_api__draft_body(revision=0, parent=None),
            "points": [
                {
                    "point_id": "p-answer",
                    "target": "完成解答",
                    "observable_evidence": "答案正确",
                    "equivalent_rules": [],
                    "counterexamples": [],
                }
            ],
        },
    ).json()
    version_id = created["current_version"]["version_id"]

    quality = client.post(
        "/api/question-bank/criteria/questions/1/review",
        json={
            "version_id": version_id,
            "expected_revision": created["revision"],
            "action": "approve",
            "reason": "尝试批准",
        },
    )
    conflict = client.post(
        "/api/question-bank/criteria/questions/1/review",
        json={
            "version_id": version_id,
            "expected_revision": 99,
            "action": "reject",
            "reason": "过期页面",
        },
    )

    assert quality.status_code == 200
    assert quality.json()["current_version"]["status"] == "approved"
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == ("criterion_revision_conflict")

    # The process exited after saving an original version but before finishing that item.
    from question_bank.training_criteria import QuestionAnalysisInputLoader

    batch, _ = module.create_backfill_run(question_ids=[1, 2], request_token="e" * 32, mode="regenerate")
    run_id = batch["run_id"]
    job = manager.store.create_job("criterion_backfill", {"run_id": run_id})
    assert manager.store.mark_running(job.id)
    assert module.claim_backfill(run_id) == (1, 2)
    question = QuestionAnalysisInputLoader(db_path=database, data_root=module.data_root).load([1])[0]
    saved = _propose(module, question, reference=f"analysis:criterion-backfill:{run_id}:1")
    saved_version = saved["current_version"]["version_id"]
    manager.shutdown()

    restarted = JobManager(JobStore(manager.store.db_path), question_bank_db_path=database)
    client.app.dependency_overrides[get_job_manager] = lambda: restarted
    try:
        batch_path = f"/api/question-bank/criteria/backfill-runs/{run_id}"
        recovered = client.get(batch_path).json()
        assert recovered["status"] == "partial"
        assert [(item["status"], item["version_id"], item["error_category"]) for item in recovered["items"]] == [
            ("succeeded", saved_version, ""), ("failed", None, "not_sent"),
        ]
        job_response = client.get(f"/api/jobs/{job.id}").json()
        assert job_response["result"]["successful_question_ids"] == [1]
        assert job_response["result"]["failed_question_ids"] == [2]
        retry = client.post(f"{batch_path}/retry", json={"request_token": "f" * 32, "question_ids": [1]})
        assert retry.status_code == 409
        assert client.get(batch_path).json() == recovered
        current = client.get("/api/question-bank/criteria/questions/1").json()
        assert current["approved_version"]["version_id"] == version_id
        assert current["approved_version"]["criteria"] == quality.json()["current_version"]["criteria"]
    finally:
        restarted.shutdown()
        client.close()

    # An interrupted paid batch has one finalized result, one complete result to
    # adopt beside an older approval, and one omitted question to retry.
    import json
    from contextlib import ExitStack
    from types import SimpleNamespace

    import backend.api.routers.question_bank as routes
    import backend.jobs.criterion_backfill as backfill
    from question_bank.services.question_write_service import QuestionBankWriteService
    from question_bank.taxonomy.governance import TaxonomyGovernance
    from question_bank.training_criteria.repository import AnalysisResponseArchive
    from tests.current_knowledge_support import install_current_knowledge

    install_current_knowledge(database, taxonomy_revision=11)
    with connect(database, data_root=module.data_root) as conn:
        conn.executemany(
            "INSERT INTO questions(id,paper_id,question_number,question_type,question_text,answer_text) "
            "VALUES(?,1,?,'解答题',?,?)",
            [(qid, str(qid), f"TEST 解方程 x+1={qid}。", f"x={qid-1}") for qid in range(3, 12)],
        )
    governance = TaxonomyGovernance(state_path=tmp_path / "TEST-taxonomy.json", knowledge_graph_db_path=database)
    monkeypatch.setattr(routes, "get_taxonomy_governance", lambda: governance)
    loader = QuestionAnalysisInputLoader(db_path=database, data_root=module.data_root)
    inputs = {q.question_id: q for q in loader.load(range(3, 12))}
    earlier = _propose(module, inputs[4])
    earlier_id = earlier["current_version"]["version_id"]
    module.review(CriterionReviewCommand(4, earlier_id, earlier["revision"],
        "approve", "TEST-teacher", "批准后开始回填"), question=inputs[4])
    modern_approval = _propose(module, inputs[10])
    modern_approved_id = modern_approval["current_version"]["version_id"]
    module.review(CriterionReviewCommand(10, modern_approved_id, modern_approval["revision"],
        "approve", "TEST-teacher", "批准后生成解题证据"), question=inputs[10])
    later = _propose(module, inputs[6])

    archive = AnalysisResponseArchive(module.data_root)
    writer = QuestionBankWriteService(database, data_root=module.data_root)
    sent = []
    planned_returns = {
        (3, 4, 5): (3, 4), (5,): (5,), (6, 7): (6, 7), (8,): (8,), (9,): (9,), (10, 11): (10, 11),
    }
    interrupted_requests = set()

    def respond(*, operation_id, request_id, allow_retry, **kwargs):
        receipt = archive.load(operation_id, request_id)
        assert receipt["state"] == "sending"
        ids = tuple(sorted(int(qid) for qid in receipt["question_sources"]))
        assert set(receipt["criterion_revisions"]) == {str(qid) for qid in ids}
        assert receipt["criterion_revisions"] == {
            str(qid): module.read(inputs[qid])["revision"] for qid in ids
        }
        assert not allow_retry
        sent.append(ids)
        if ids == (6, 7):
            interrupted_requests.add(request_id)
            module.review(CriterionReviewCommand(6, later["current_version"]["version_id"],
                later["revision"], "approve", "TEST-teacher", "请求发出后批准"), question=inputs[6])
            writer.replace_reference_answers({7: "x=8"}, expected_revisions={7: writer.get_revision(7)})
        # A new request returns solution evidence in the provider format.
        # The application derives criterion IDs and the training draft when saving.
        results = [
            {
                "question_id": qid,
                "question_type_suggestion": {"question_type": "解答题", "reason": "", "essay_subtype": None},
                "reference_assessment": "consistent",
                "reference_assessment_reason": "与参考答案一致",
                "solution_evidence": {
                    "parts": [{
                        "label": "第1问", "response_mode": "process_required",
                        "canonical_answer": "", "accepted_forms": [],
                        "full_answer": f"等式两边同减 1，得 x={qid - 1}。",
                        "proof_obligations": [], "visual_requirements": [],
                        "deduction_policy": ["等式变形错误时该步骤未达成"],
                        "allow_alternative_methods": True,
                        "evidence_points": [{
                            "target": "正确移项并求出未知数", "answer_kind": "fixed",
                            "justification": "等式两边同减 1",
                            "answer_anchor": f"x={qid - 1}",
                            "observable_evidence": f"写出 x={qid}-1={qid - 1}",
                            "depends_on": [], "equivalent_rules": [], "counterexamples": [],
                            "fine_term_links": [],
                        }],
                    }],
                    "auxiliary_rules": [], "rationale": "核对等式变形", "confidence": 0.95,
                },
            }
            for qid in planned_returns[ids]
        ]
        raw = json.dumps({"results": results}, ensure_ascii=False)
        if ids == (8,):
            return SimpleNamespace(output_text=raw, status="incomplete",
                                   incomplete_details=SimpleNamespace(reason="max_output_tokens"))
        # A missing delimiter is still locally repairable on a completed return.
        if ids == (9,):
            raw = raw.replace('"results":', '"results"', 1)
        return SimpleNamespace(output_text=raw, status="completed")

    tagging = SimpleNamespace(model="TEST-model", _protocol_adapter=lambda: SimpleNamespace(responses=respond),
                              taxonomy_contracts=lambda contexts: {})
    original_save = backfill._save_backfill_question
    finish_request = backfill.CombinedAnalysisRepository.record_request_finished

    def interrupt_projection(repository, *, request_id, **kwargs):
        if request_id in interrupted_requests:
            raise OSError("TEST 记录原返回后中断")
        return finish_request(repository, request_id=request_id, **kwargs)

    def interrupt_save(module, run_id, question_id, item, revision, *, recovering=False):
        if question_id == 10 and not recovering:
            raise SystemExit("TEST 联合分析保存后进程退出")
        if question_id == 4 and not recovering:
            raise OSError("TEST 本地保存中断")
        return original_save(module, run_id, question_id, item, revision, recovering=recovering)

    monkeypatch.setattr(backfill.CombinedAnalysisRepository, "record_request_finished", interrupt_projection)
    monkeypatch.setattr(backfill, "_save_backfill_question", interrupt_save)

    with ExitStack() as cleanup:
        client = TestClient(client.app)
        cleanup.callback(client.close)
        runner = JobManager(JobStore(manager.store.db_path))
        cleanup.callback(runner.shutdown)
        client.app.dependency_overrides[get_job_manager] = lambda: runner
        runner.register("criterion_backfill", lambda context: backfill.run_criterion_backfill_job(
            context=context, question_bank_db_path=database, data_root=module.data_root,
            ai_service_factory=lambda: tagging,
        ))
        path = "/api/question-bank/criteria/backfill-runs"
        earlier_approval = client.get("/api/question-bank/criteria/questions/4").json()["approved_version"]

        def start(ids, token):
            started = client.post(path, json={"question_ids": ids, "request_token": token * 32, "mode": "regenerate"})
            assert started.status_code == 202, started.text
            record = started.json()
            runner.wait(record["job"]["id"], timeout=30)
            return f"{path}/{record['run']['run_id']}", record["run"]["run_id"]

        def recover(path, token):
            result = client.post(f"{path}/retry", json={"request_token": token * 32, "recover_only": True})
            assert result.status_code == 202, result.text
            return result.json()["run"]

        batch_path, original_id = start([3, 4, 5], "a")
        partial_receipt, = archive.records(f"criterion-backfill:{original_id}")
        assert partial_receipt["raw_response"] and partial_receipt["request"]
        before = client.get(batch_path).json()
        first = module.freeze([inputs[3]])[0]
        assert before["items"][0]["status"] == "succeeded"
        assert before["items"][0]["version_id"] is None
        assert first["source_reference"] == f"analysis:criterion-backfill:{original_id}:3"
        assert before["items"][1]["error_category"] == "version_save"
        resumed = recover(batch_path, "b")
        assert [row["error_category"] for row in resumed["items"]] == ["", "", "missing_result"]
        assert resumed["items"][0] == before["items"][0]
        assert module.freeze([inputs[3]])[0] == first
        assert resumed["items"][1]["status"] == "succeeded"
        current = client.get("/api/question-bank/criteria/questions/4").json()
        assert current["current_version"]["status"] == "proposed"
        assert current["current_version"]["version_id"] == resumed["items"][1]["version_id"]
        assert current["approved_version"] == earlier_approval
        assert module.freeze([inputs[4]])[0]["version_id"] == earlier_id
        assert recover(batch_path, "b") == resumed and sent == [(3, 4, 5)]
        retry = client.post(f"{batch_path}/retry", json={"request_token": "c" * 32, "question_ids": [5]})
        assert retry.status_code == 202, retry.text
        retry_result = retry.json()
        assert retry_result["run"]["question_ids"] == [5]
        assert retry_result["job"]["payload"]["retry_of_run_id"] == original_id
        runner.wait(retry_result["job"]["id"], timeout=30)
        retried = client.get(f"{path}/{retry_result['run']['run_id']}").json()
        assert retried["status"] == "succeeded"
        assert {row["question_id"] for batch in (resumed, retried)
                for row in batch["items"] if row["status"] == "succeeded"} == {3, 4, 5}
        assert client.get(batch_path).json() == resumed and sent == [(3, 4, 5), (5,)]

        changed_path, _ = start([6, 7], "d")
        changed = recover(changed_path, "e")
        assert all(row["status"] == "failed" and row["version_id"] is None for row in changed["items"])
        assert module.freeze([inputs[6]])[0]["version_id"] == later["current_version"]["version_id"]
        assert client.get("/api/question-bank/criteria/questions/7").json()["current_version"] is None

        truncated_path, truncated_id = start([8], "1")
        record, = archive.records(f"criterion-backfill:{truncated_id}")
        assert archive.state(record) == "received" and archive.incomplete(record)
        assert record["finish_reason"] == "max_output_tokens" and record["response_status"] == "incomplete"
        assert json.loads(record["raw_response"])["results"][0]["question_id"] == 8
        truncated = recover(truncated_path, "2")
        assert truncated["items"][0]["error_category"] == "incomplete_response"
        assert client.get("/api/question-bank/criteria/questions/8").json()["current_version"] is None
        complete_path, _ = start([9], "3")
        assert client.get(complete_path).json()["status"] == "succeeded"
        assert sent == [(3, 4, 5), (5,), (6, 7), (8,), (9,)]

        modern_path, modern_id = start([10, 11], "4")
        reference = f"analysis:criterion-backfill:{modern_id}"
        with connect(database, update_read_models=False) as conn:
            assert [tuple(row) for row in conn.execute(
                "SELECT question_id,criteria_status FROM question_analysis_items WHERE operation_id=? ORDER BY question_id",
                (f"criterion-backfill:{modern_id}",),
            )] == [(10, "succeeded"), (11, "succeeded")]
            assert [tuple(row) for row in conn.execute(
                "SELECT question_id,source_reference FROM question_solution_evidence_versions "
                "WHERE question_id IN (10,11) ORDER BY question_id",
            )] == [(10, f"{reference}:10"), (11, f"{reference}:11")]
        approved = client.get("/api/question-bank/criteria/questions/10").json()
        assert [row["status"] for row in approved["versions"]] == ["approved"]

        modern = recover(modern_path, "5")
        assert modern["status"] == "succeeded"
        applied, = archive.records(f"criterion-backfill:{modern_id}")
        assert applied["state"] == "applied" and "raw_response" not in applied and "request" not in applied
        assert not archive._path(applied["operation_id"], applied["request_id"]).with_suffix(".input").exists()
        from question_bank.training_criteria.analysis import AnalysisRecoveryError
        with pytest.raises(AnalysisRecoveryError, match="已入库"):
            archive.prepare_request(operation_id=applied["operation_id"], request_id=applied["request_id"],
                model_name=applied["model_name"], projection=applied["projection"],
                question_sources=applied["question_sources"], taxonomy_contracts={}, request={})
        assert [row["status"] for row in modern["items"]] == ["succeeded", "succeeded"]
        proposal = client.get("/api/question-bank/criteria/questions/10").json()
        assert [row["status"] for row in proposal["versions"]] == ["proposed", "approved"]
        assert proposal["current_version"]["version_id"] == modern["items"][0]["version_id"]
        assert proposal["current_version"]["source_reference"] == f"{reference}:10"
        assert proposal["approved_version"] == approved["approved_version"]
        frozen = module.freeze([inputs[10], inputs[11]])
        assert frozen[0]["version_id"] == modern_approved_id
        assert frozen[1]["source_reference"] == f"{reference}:11"
        assert modern["items"][1]["version_id"] is None
        assert recover(modern_path, "5") == modern
        assert sent == [(3, 4, 5), (5,), (6, 7), (8,), (9,), (10, 11)]


def test_shuffled_pages_group_by_page_identity_and_survive_restart(
    personalized_papers_paper_workspace,
    monkeypatch,
) -> None:
    import json
    import os
    import time
    import zipfile
    from backend.api.dependencies import get_personalized_paper_module
    from question_bank.stored_json import encode_stored_json, load_stored_json

    paper, draft, batch_draft, db_path, data_root = personalized_papers_paper_workspace
    download_app = create_app()
    download_app.dependency_overrides[get_personalized_paper_module] = lambda: paper
    download_client = TestClient(download_app)
    batch_instance = download_client.post(
        f"/api/training/personalized-drafts/{batch_draft['draft_id']}/paper-instances",
        json={"expected_draft_revision": batch_draft["revision"], "student_id": "SYN-S01", "direct_freeze": True},
    )
    assert batch_instance.status_code == 201, batch_instance.text
    batch_original = batch_instance.json()
    wrong_docx = download_client.get(batch_original["downloads"]["review_docx"]).content
    # Both student artifacts must preserve the same question anchors as the
    # basket. A successful fallback conversion alone does not establish this.
    from docx import Document
    from docx.oxml.ns import qn
    from question_bank.personalized_papers.rendering import question_positions

    numbers = list(range(1, batch_original["question_count"] + 1))
    anchors = [node.get(qn("w:name")) for node in Document(BytesIO(wrong_docx)).element.body.iter(qn("w:bookmarkStart"))]
    assert [name for name in anchors if name.startswith("Question_")] == [f"Question_{n}" for n in numbers]
    frozen_path, _ = paper.artifact_path(batch_original["paper_instance_id"], "frozen-pdf")
    assert list(question_positions(frozen_path, len(numbers))) == numbers
    instance = training_submissions__freeze(paper, draft, download_client, monkeypatch, wrong_docx)
    from backend.api.dependencies import get_training_assessment_module
    from backend.training_assessment import FakeTrainingAssessmentGateway, TrainingAssessmentModule
    download_app.dependency_overrides[get_training_assessment_module] = lambda: TrainingAssessmentModule(
        db_path=db_path, data_root=data_root, gateway=FakeTrainingAssessmentGateway(lambda _: {"results": []}))
    detail = download_client.get(f"/api/training/papers/{draft['draft_id']}")
    assert detail.status_code == 200, detail.text
    frozen = next(row for row in detail.json()["students"] if row["paper_instance_id"] == instance["paper_instance_id"])
    expected = next(student["estimated_minutes"] for student in draft["students"] if student["student_id"] == frozen["student_id"])
    assert frozen["estimated_minutes"] == expected
    with connect(db_path) as connection:
        assert [
            tuple(row) for row in connection.execute(
                """
                SELECT DISTINCT typeof(snapshot_json)
                FROM personalized_paper_instances
                WHERE paper_instance_id = ?
                """,
                (str(instance["paper_instance_id"]),),
            ).fetchall()
        ] == [("blob",)]
        assert [
            tuple(row) for row in connection.execute(
                """
                SELECT DISTINCT typeof(question_snapshot_json),
                       typeof(criterion_snapshot_json),
                       typeof(recommendation_snapshot_json)
                FROM personalized_paper_items
                WHERE paper_instance_id = ?
                """,
                (str(instance["paper_instance_id"]),),
            ).fetchall()
        ] == [("blob", "blob", "blob")]
    frozen_path, _ = paper.artifact_path(
        str(instance["paper_instance_id"]),
        "frozen-pdf",
    )
    paper_batch = training_submissions__cancel_paper_batch(
        paper, batch_draft, batch_original, download_client, monkeypatch,
    )
    batch_original_id = batch_original["paper_instance_id"]
    batch_frozen_path, _ = paper.artifact_path(batch_original_id, "frozen-pdf")
    paper_batch_id = str(paper_batch["batch_run_id"])
    bundle_path, _ = paper.batch_artifact_path(paper_batch_id, "bundle")
    frozen_bundle_path, _ = paper.batch_artifact_path(paper_batch_id, "frozen-bundle")
    manifest_path, _ = paper.batch_artifact_path(paper_batch_id, "manifest")
    with zipfile.ZipFile(bundle_path) as archive:
        original_bundle = {name: archive.read(name) for name in archive.namelist()}
    with zipfile.ZipFile(frozen_bundle_path) as archive:
        original_frozen_bundle = {name: archive.read(name) for name in archive.namelist()}
    original_manifest = manifest_path.read_bytes()
    original_pdf = frozen_path.read_bytes()
    reopened_paper = PersonalizedPaperModule(db_path=db_path, data_root=data_root, clock=lambda: NOW)
    download_app.dependency_overrides[get_personalized_paper_module] = lambda: reopened_paper
    cutoff = time.time() - 7 * 24 * 60 * 60
    assert paper.reclaim_expired_batch_bundles(cutoff=cutoff) == 0
    review_path, _ = paper.artifact_path(batch_original_id, "review-docx")
    held_review = review_path.with_suffix(".synthetic-held")
    review_path.replace(held_review)
    try:
        cached_download = download_client.get(paper_batch["downloads"]["bundle"])
        assert cached_download.status_code == 200
        with zipfile.ZipFile(BytesIO(cached_download.content)) as archive:
            assert {name: archive.read(name) for name in archive.namelist()} == original_bundle
        assert bundle_path.is_file()
        os.utime(bundle_path, (cutoff - 86400, cutoff - 86400))
        os.utime(frozen_bundle_path, (cutoff - 86400, cutoff - 86400))
        assert paper.reclaim_expired_batch_bundles(cutoff=cutoff) == 1
        assert bundle_path.is_file() and not frozen_bundle_path.exists()
    finally:
        held_review.replace(review_path)
    frozen_bundle_path, _ = paper.batch_artifact_path(paper_batch_id, "frozen-bundle")
    held_pdf = batch_frozen_path.with_suffix(".synthetic-held")
    batch_frozen_path.replace(held_pdf)
    try:
        assert download_client.get(paper_batch["downloads"]["frozen_bundle"]).status_code == 404
        with zipfile.ZipFile(frozen_bundle_path) as archive:
            assert {name: archive.read(name) for name in archive.namelist()} == original_frozen_bundle
        assert frozen_bundle_path.is_file()
        os.utime(frozen_bundle_path, (cutoff - 86400, cutoff - 86400))
        assert paper.reclaim_expired_batch_bundles(cutoff=cutoff) == 1
        assert not bundle_path.exists() and frozen_bundle_path.is_file()
    finally:
        held_pdf.replace(batch_frozen_path)
    assert paper.reclaim_expired_batch_bundles(cutoff=cutoff) == 1
    assert not bundle_path.exists() and not frozen_bundle_path.exists()
    assert manifest_path.read_bytes() == original_manifest
    assert frozen_path.read_bytes() == original_pdf

    downloaded = download_client.get(paper_batch["downloads"]["bundle"])
    assert downloaded.status_code == 200
    with zipfile.ZipFile(BytesIO(downloaded.content)) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == original_bundle
    assert not bundle_path.exists()
    downloaded_again = download_client.get(paper_batch["downloads"]["bundle"])
    assert downloaded_again.status_code == 200
    with zipfile.ZipFile(BytesIO(downloaded_again.content)) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == original_bundle
    frozen_download = download_client.get(paper_batch["downloads"]["frozen_bundle"])
    assert frozen_download.status_code == 200
    with zipfile.ZipFile(BytesIO(frozen_download.content)) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == original_frozen_bundle
    assert not frozen_bundle_path.exists()
    assert reopened_paper.get_batch(paper_batch_id) == paper_batch
    assert reopened_paper.get(str(instance["paper_instance_id"])) == instance
    assert manifest_path.read_bytes() == original_manifest
    assert frozen_path.read_bytes() == original_pdf
    pages = training_submissions__pdf_pages(frozen_path)
    module = TrainingSubmissionModule(db_path=db_path, data_root=data_root)
    batch = module.create_batch(
        CreateScanBatchCommand(
            operation_token="e" * 32,
            paper_instance_ids=(str(instance["paper_instance_id"]),),
            actor_ref="teacher-1",
        )
    )

    from question_bank.training_submissions import module as submissions

    decode = submissions._decode_upload
    decoded_pages = 0

    def truncated_upload(content, media_type):
        nonlocal decoded_pages
        for image in decode(content, media_type):
            decoded_pages += 1
            yield image
        raise submissions.InvalidSubmissionUpload("synthetic late page failure")

    pdf_upload = replace(
        training_submissions__upload(token="f", revision=batch["revision"]),
        filename="scan.pdf",
        media_type="application/pdf",
    )
    with monkeypatch.context() as patches:
        patches.setattr(submissions, "_decode_upload", truncated_upload)
        with pytest.raises(submissions.InvalidSubmissionUpload, match="late page failure"):
            module.ingest(batch["batch_id"], pdf_upload, BytesIO(original_pdf))
    assert decoded_pages == len(pages)
    assert module.get_batch(batch["batch_id"]) == batch
    assert not list(module.artifact_root.rglob("*.png"))

    # A proportional top/left crop keeps the A4 aspect and the entire footer QR.
    first_page = cv2.imdecode(numpy.frombuffer(pages[0], numpy.uint8), cv2.IMREAD_COLOR)
    height, width = first_page.shape[:2]
    cropped = first_page[int(height * 0.24):, int(width * 0.24):]
    scan = module._analyze_page(
        cv2.rotate(cropped, cv2.ROTATE_90_CLOCKWISE),
        batch_id=batch["batch_id"], upload_id="TEST-proportional-crop", upload_page_number=1,
    )
    assert scan["verified"]["page_number"] == 1
    assert scan["issue_code"] == "severe_crop"

    shuffled = (
        training_submissions__rotate_png(pages[1], cv2.ROTATE_90_COUNTERCLOCKWISE),
        training_submissions__rotate_png(pages[0], cv2.ROTATE_90_CLOCKWISE),
    )
    for index, content in enumerate(shuffled, start=1):
        batch = module.ingest(
            str(batch["batch_id"]),
            training_submissions__upload(
                token=f"{index + 1:x}",
                revision=int(batch["revision"]),
            ),
            BytesIO(content),
        )

    assert batch["status"] == "ready", [
        (
            page["page_number"],
            page["state"],
            page["issue_code"],
            page["rotation_degrees"],
            page["width_pixels"],
            page["height_pixels"],
        )
        for page in batch["pages"]
    ]
    assert batch["submissions"][0]["missing_pages"] == []
    assert [
        page["page_number"]
        for page in sorted(
            batch["pages"],
            key=lambda item: int(item["page_number"] or 0),
        )
    ] == [1, 2]
    assert all(page["state"] == "assigned" for page in batch["pages"])
    def check_orientations(owner, received, expected_degrees):
        # Stored angles count counterclockwise degrees from the uploaded pixels.
        assert {p["page_number"]: p["rotation_degrees"] for p in received["pages"]} == expected_degrees
        for page in received["pages"]:
            saved = owner.page_artifact_path(page["scan_page_id"]).read_bytes()
            original = pages[page["page_number"] - 1]
            assert numpy.array_equal(
                cv2.imdecode(numpy.frombuffer(saved, numpy.uint8), cv2.IMREAD_COLOR),
                cv2.imdecode(numpy.frombuffer(original, numpy.uint8), cv2.IMREAD_COLOR),
            )

    check_orientations(module, batch, {1: 90, 2: 270})
    page_id = str(batch["pages"][0]["scan_page_id"])
    page_path = module.page_artifact_path(page_id)
    old_root = Path(data_root.anchor) / "TEST-former-installation" / "user_data"
    with connect(db_path) as connection:
        connection.execute(
            "UPDATE training_submission_pages SET image_path=? WHERE scan_page_id=?",
            (str(old_root / page_path.relative_to(data_root)), page_id),
        )
        connection.commit()
    restarted = TrainingSubmissionModule(db_path=db_path, data_root=data_root)
    assert restarted.page_artifact_path(page_id) == page_path
    history = restarted.list_batches(str(batch["paper_batch_id"]))
    assert [item["batch_id"] for item in history] == [batch["batch_id"]]
    assert history[0]["submission_count"] == 1
    assert history[0]["status"] == "ready"
    assert restarted.list_batches("0" * 64) == []
    assert restarted.get_batch(str(batch["batch_id"])) == batch
    finalized = restarted.finalize_submission(
        str(batch["submissions"][0]["submission_id"])
    )
    assert finalized["submission_revision"] == 1
    assert [page["page_number"] for page in finalized["pages"]] == [1, 2]

    # Continue the actual recovered scan through assessment and publication.
    # Only the model is replaced; persistence and mastery use the real modules.
    from backend.training_assessment import (
        AssessmentActionCommand,
        EvidenceSyncCommand,
        ReviewPointCommand,
    )
    from question_bank.mastery.current import CurrentMasteryCalculator
    from question_bank.current_knowledge import CurrentKnowledgeResolver

    resolver = CurrentKnowledgeResolver.from_active_database(db_path)
    # The submission stores the draft's diagnosis (paper_workspace applies the
    # 0.8-rate fixture); reproduce it so the mastery comparison is identical.
    profile = personalized_papers__diagnosis(student_ids=("SYN-S01",))
    identity = ("SYN-S01", "sk_alg_linear_equation")
    before = CurrentMasteryCalculator(
        db_path, resolver, clock=lambda: NOW, data_root=data_root
    ).calculate(profile)[identity]
    gateway = FakeTrainingAssessmentGateway(
        lambda request: {
            "results": [
                {
                    "task_item_code": item.task_item_code,
                    "point_id": point["point_id"],
                    "state": "met",
                    "evidence": "合成答卷中的步骤和结论均已核对",
                }
                for item in request.items
                for point in item.points
            ]
        }
    )
    assessment = TrainingAssessmentModule(
        db_path=db_path, data_root=data_root, gateway=gateway, clock=lambda: NOW
    )
    submission_id = str(batch["submissions"][0]["submission_id"])
    stage = next(p for p in assessment.paper_summaries()["items"]
                 if p["draft_id"] == str(draft["draft_id"]))["stage"]
    assert stage == "to_judge"
    def interrupt_candidate_save(*_args):
        raise OSError("合成候选写入故障")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(assessment, "_store_candidates", interrupt_candidate_save)
        saved = assessment.assess(submission_id, 1)
    assert saved.workflow_status == "recoverable"
    assert saved.error_code == "response_saved"
    assert saved.request_count == 1

    reopened = TrainingAssessmentModule(
        db_path=db_path, data_root=data_root, gateway=gateway, clock=lambda: NOW
    )
    recovery = AssessmentActionCommand(
        operation_token=None,
        expected_review_revision=saved.review_revision,
        actor_ref="teacher-1",
        reason="恢复已保存的模型返回",
    )
    outcome = reopened.recover(submission_id, 1, recovery)
    assert outcome.status == "succeeded"
    assert reopened.recover(submission_id, 1, recovery) == outcome
    assert outcome.request_count == 1
    assert gateway.calls == 1
    # Candidate results do not count until the teacher confirms publication.
    assert (
        CurrentMasteryCalculator(
            db_path, resolver, clock=lambda: NOW, data_root=data_root
        ).calculate(profile)[identity]
        == before
    )
    command = EvidenceSyncCommand(
        operation_token="8" * 32,
        expected_review_revision=outcome.review_revision,
        action="publish",
        actor_ref="teacher-1",
        reason="确认归卷批改结果并更新掌握度",
    )
    papers = assessment.paper_summaries()
    paper_row = next(p for p in papers["items"] if p["draft_id"] == str(draft["draft_id"]))
    assert paper_row["stage"] in ("to_review", "to_publish")

    # A new graded exam arrived after the original paper was frozen.
    def latest_profile(student_id, original):
        from copy import deepcopy
        current_profile = deepcopy(original)
        current_profile["exam_scope"] = {"mode": "cross_exam", "session_ids": [1, 2]}
        return current_profile, [{"student_id": student_id, "activity_id": "exam:2",
                                  "session_id": "2", "occurred_at": NOW.isoformat()}]

    # Legacy training papers stored no step-matching option in their request.
    with connect(db_path) as conn:
        original = load_stored_json(conn.execute(
            "SELECT request_json FROM personalized_recommendation_drafts WHERE draft_id=?", (draft["draft_id"],),
        ).fetchone()[0])
        original["config"].pop("loss_step_matching")
        conn.execute("UPDATE personalized_recommendation_drafts SET request_json=? WHERE draft_id=?",
                     (encode_stored_json(json.dumps(original)), draft["draft_id"]))

    from types import SimpleNamespace
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    from backend.repositories.grading_database import open_grading_repositories
    from integration.semester_mastery_updates import SemesterMasteryUpdates
    from tests.api_e2e.harness import settle_semester_mastery

    grading = open_grading_repositories(db_path.with_name("grading_system.db"))
    grading.initialize()
    volume = "bnu24-math-g8-lower"
    assert grading.sessions.create_grading_session("Synthetic training scope", "", "", curriculum_volume_id=volume) == 1
    manager = JobManager(JobStore(grading.db_path), max_workers=1)
    try:
        worker = SemesterMasteryUpdates(SimpleNamespace(db_path=grading.db_path, qb_db_path=db_path), manager)
        assert settle_semester_mastery(worker)["published_semesters"] > 0
        before_revision = worker.store.publication_identity(volume)[0]
        assert worker.store.read_model_observations(volume, before_revision) == []
        assessment.next_round_profile = latest_profile
        feedback = assessment.sync_evidence(submission_id, 1, command)
        assert settle_semester_mastery(worker) == {"published_semesters": 1, "reused_fits": 0}
        revision = worker.store.publication_identity(volume)[0]
        observations = worker.store.read_model_observations(volume, revision)
        assert observations and {row["source"] for row in observations} == {"training"}
        with connect(db_path) as conn:
            conn.execute("UPDATE training_evidence_outbox SET attempt_count=attempt_count+1 WHERE submission_id=?",
                         (submission_id,))
        assert settle_semester_mastery(worker) is None
        with connect(db_path) as conn:
            conn.execute("UPDATE training_evidence_records SET source_review_revision=source_review_revision+1 "
                         "WHERE submission_id=?", (submission_id,))
        assert settle_semester_mastery(worker) is None
        with connect(db_path) as conn:
            conn.execute("UPDATE training_evidence_records SET source_review_revision=source_review_revision-1 "
                         "WHERE submission_id=?", (submission_id,))
        assert settle_semester_mastery(worker) is None
    finally:
        manager.shutdown()
    assert feedback["summary"]["published_question_count"] == len(outcome.questions)
    assert feedback["summary"]["published_question_count"] > 0
    assert assessment.sync_evidence(submission_id, 1, command) == feedback
    with connect(db_path) as conn:
        request = load_stored_json(conn.execute(
            "SELECT request_json FROM personalized_recommendation_drafts WHERE draft_id=?",
            (feedback["next_round"]["draft_id"],),
        ).fetchone()[0])
    assert request["diagnosis"]["exam_scope"]["session_ids"] == [1, 2]
    assert [a["activity_id"] for a in request["graded_activities"]] == ["exam:2"]
    assert request["config"]["loss_step_matching"] == "preferred"
    assert request["config"]["paper_mode"] == draft["config"]["paper_mode"]
    papers = assessment.paper_summaries()
    paper_row = next(p for p in papers["items"] if p["draft_id"] == str(draft["draft_id"]))
    assert paper_row["stage"] == "done"
    detail = assessment.paper_detail(str(draft["draft_id"]))
    assert detail is not None and len(detail["students"]) == 1
    assert detail["students"][0]["print"] == "printed"
    assert detail["students"][0]["returned"] in ("returned", "missing_pages")
    assert detail["students"][0]["mastery"] == "published"

    with connect(db_path) as conn:
        ghost_id = "e" * 64
        result_version, source_version = conn.execute(
            "SELECT result_version, source_version FROM personalized_recommendation_drafts WHERE draft_id = ?",
            (str(draft["draft_id"]),),
        ).fetchone()
        conn.execute(
            "INSERT INTO personalized_recommendation_drafts (draft_id, request_token, input_fingerprint,"
            " result_version, engine_version, source_version, request_json, status, revision, created_by,"
            " purpose, students_json) VALUES (?, 'ffffffffffffffffffffffffffffffff', ?, ?, '', ?, '{}', 'draft', 1, 'teacher-1',"
            " 'training', ?)",
            (ghost_id, ghost_id, result_version, source_version, '[{"student_id":"SYN-S01","student_name":"测试生","class_id":"1","item_count":1}]'),
        )
        conn.execute(
            "INSERT INTO personalized_recommendation_revisions (draft_id, revision, draft_json) VALUES (?, 1, '{}')",
            (ghost_id,),
        )
        conn.commit()
    assert any(p["draft_id"] == ghost_id for p in assessment.paper_summaries()["items"])
    assessment.dismiss_draft(ghost_id)
    assert not any(p["draft_id"] == ghost_id for p in assessment.paper_summaries()["items"])
    change = next(
        item
        for item in feedback["mastery_changes"]
        if item["stable_key"] == identity[1]
    )
    assert change["mastery_after"]["value"] > before.value
    reopened = TrainingAssessmentModule(
        db_path=db_path, data_root=data_root, gateway=gateway, clock=lambda: NOW
    )
    assert reopened.get_feedback(submission_id, 1) == feedback
    after = CurrentMasteryCalculator(
        db_path, resolver, clock=lambda: NOW, data_root=data_root
    ).calculate(profile)[identity]
    assert after.value == change["mastery_after"]["value"]
    assert after.training_evidence_count == len(outcome.questions)
    target = next(
        item
        for item in feedback["next_round"]["student"]["targets"]
        if item["stable_key"] == identity[1]
    )
    assert target["value"] == after.value
    assert paper.get(str(instance["paper_instance_id"])) == instance

    another = restarted.create_batch(
        CreateScanBatchCommand(
            operation_token="f" * 32,
            paper_instance_ids=(str(instance["paper_instance_id"]),),
            actor_ref="teacher-1",
        )
    )
    assert [
        item["batch_id"]
        for item in restarted.list_batches(str(batch["paper_batch_id"]))
    ] == [
        another["batch_id"],
        batch["batch_id"],
    ]

    # The reopened module receives the same work, with page one upside down.
    manual_pages = (pages[1], training_submissions__rotate_png(pages[0], cv2.ROTATE_180))
    for index, content in enumerate(manual_pages, start=1):
        another = restarted.ingest(
            str(another["batch_id"]),
            training_submissions__upload(
                token=f"{index + 9:x}",
                revision=int(another["revision"]),
            ),
            BytesIO(content),
        )
    assert another["status"] == "ready"
    check_orientations(restarted, another, {1: 180, 2: 0})
    manual_submission = str(another["submissions"][0]["submission_id"])
    manual = assessment.start_manual(manual_submission, 1)
    assert gateway.calls == 1
    assert manual.status == "manual_review"
    assert manual.request_count == 0
    assert all(
        point["state"] is None
        for question in manual.questions
        for point in question["review_points"]
    )
    for index, (question, point) in enumerate(
        (question, point)
        for question in manual.questions
        for point in question["review_points"]
    ):
        manual = assessment.review_point(
            manual_submission,
            1,
            ReviewPointCommand(
                operation_token=f"{index + 0x40:032x}",
                expected_review_revision=manual.review_revision,
                task_item_code=question["task_item_code"],
                point_id=point["point_id"],
                final_state="met",
                teacher_evidence="人工对照答卷判定",
                teacher_reason="教师查看原始训练答卷后判定",
                actor_ref="teacher-1",
            ),
        )
    assert all(
        question["review_status"] == "completed"
        for question in manual.questions
    )
    manual_feedback = assessment.sync_evidence(
        manual_submission,
        1,
        EvidenceSyncCommand(
            operation_token="9" * 32,
            expected_review_revision=manual.review_revision,
            action="publish",
            actor_ref="teacher-1",
            reason="人工判定完成后确认更新掌握度",
        ),
    )
    assert manual_feedback["summary"]["published_question_count"] == len(manual.questions)
    assert manual_feedback["summary"]["published_question_count"] > 0
    assert assessment.assess(manual_submission, 1).run_id == manual.run_id
    assert gateway.calls == 1
    with connect(db_path) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM training_assessment_events WHERE event_type = 'manual_start'"
        ).fetchone()[0] == 1
    _check_training_consolidation_quota(db_path, data_root, monkeypatch)


def _check_training_consolidation_quota(db_path, data_root, monkeypatch):
    from copy import deepcopy
    from types import SimpleNamespace
    from backend.api.dependencies import get_diagnosis_profile_service, get_personalized_recommendation_module
    from backend.jobs.store import JobStore

    diagnosis = personalized_papers__diagnosis(student_ids=("SYN-S01",))
    profile = diagnosis["students"][0]
    point = profile["weak_points"][0]
    for reference in point["source_question_refs"]:
        reference["score_awarded"] = reference["full_score"]
    key = point["knowledge_key"]
    stable = {**point, "stable_key": key, "tier": "stable", "value": 0.95}
    module = PersonalizedRecommendationModule(db_path=db_path, data_root=data_root, clock=lambda: NOW)
    jobs = JobStore(data_root / 'handout-jobs-test.db')
    with monkeypatch.context() as patch:
        patch.setattr(module, "_mastery_snapshot", lambda *args, **kwargs: {(profile["student_id"], key): stable})
        app = create_app()
        app.dependency_overrides[get_personalized_recommendation_module] = lambda: module
        app.dependency_overrides[get_diagnosis_profile_service] = lambda: SimpleNamespace(
            build_profiles=lambda **kwargs: deepcopy(diagnosis), graded_activities=lambda student_ids: [],
            grading_db_path=jobs.db_path)
        request = {"scope": {"mode": "all"}, "exam_scope": diagnosis["exam_scope"], "target_keys": [key]}
        with TestClient(app) as client:
            for count in (3, 13):
                invalid = client.post("/api/training/personalized-drafts", json={**request, "question_count": count})
                assert invalid.status_code == 422
            default = client.post("/api/training/personalized-drafts", json=request)
            assert default.status_code == 200, default.text
            assert default.json()["config"]["max_consolidation_questions"] == 0
            assert default.json()["students"][0]["items"] == []
            result = client.post("/api/training/personalized-drafts", json={
                **request, "question_count": 4, "max_consolidation_questions": 1})
            assert result.status_code == 200, result.text
            draft = result.json()
            assert draft["config"]["question_count"] == 4
            assert draft["config"]["max_consolidation_questions"] == 1
            assert [item["practice_purpose"] for item in draft["students"][0]["items"]] == ["consolidation"]
            saved = client.get(f"/api/training/personalized-drafts/{draft['draft_id']}").json()
            assert saved["students"][0]["items"] == draft["students"][0]["items"]
            student = saved["students"][0]
            assert student["estimated_minutes"] == sum(q["estimated_minutes"] for q in student["items"]) > 0
            assert set(student["gap_breakdown"]) == {"missing_criteria", "beyond_progress", "difficulty", "recent", "quota"}
            shared = client.post("/api/training/personalized-drafts", json={
                **request, "paper_mode": "shared", "question_count": 12, "max_consolidation_questions": 1})
            assert shared.status_code == 200, shared.text
            assert shared.json()["config"]["question_count"] == 12
            assert shared.json()["config"]["max_consolidation_questions"] == 0
            _check_recent_handout_exports(client, request, jobs)


def _check_recent_handout_exports(client, request, jobs):
    import sqlite3
    from datetime import timedelta

    params = {**request, "purpose": "handout", "question_count": 4,
              "max_consolidation_questions": 1, "recent_activity_count": 0}
    path = "/api/training/personalized-drafts"
    for invalid in (-1, 2.5, True):
        assert client.post(path, json={**params, "recent_handout_days": invalid}).status_code == 422

    handout = client.post(path, json=params)
    assert handout.status_code == 200, handout.text
    handout = handout.json()
    item, = handout["students"][0]["items"]
    qid = item["question_id"]
    payload = {"draft_id": handout["draft_id"], "expected_revision": handout["revision"], "format": "pdf"}

    def record(status, age, *, finished=True):
        job = jobs.create_job("personalized_handout_export", payload)
        when = (NOW.astimezone() - timedelta(days=age)).strftime("%Y-%m-%d %H:%M:%S")
        with sqlite3.connect(jobs.db_path) as connection:
            connection.execute("UPDATE jobs SET status=?, created_at=?, finished_at=? WHERE id=?",
                               (status, when, when if finished else None, job.id))

    def generate(**options):
        response = client.post(path, json={**params, **options})
        assert response.status_code == 200, response.text
        draft = response.json()
        student = draft["students"][0]
        return draft["config"], {item["question_id"] for item in student["items"]}, student.get("gap_breakdown", {})

    record("queued", 1)
    record("failed", 1)
    record("succeeded", 31)
    settings, selected, _ = generate()
    assert settings["recent_handout_days"] == 30 and qid in selected
    record("succeeded", 7, finished=False)
    edited = client.post(f"{path}/{handout['draft_id']}/edits", json={
        "expected_revision": handout["revision"], "action": "exclude", "student_id": handout["students"][0]["student_id"],
        "item_id": item["item_id"], "reason": "合成测试更新后续讲义草稿",
    })
    assert edited.status_code == 200 and not edited.json()["students"][0]["items"]
    _, selected, gaps = generate()
    assert qid not in selected and gaps["recent_handout"] >= 1
    _, training_items, training_gaps = generate(purpose="training")
    assert qid not in training_items and training_gaps["recent_handout"] >= 1
    for days in (0, 5):
        _, selected, gaps = generate(recent_handout_days=days)
        assert qid in selected and not gaps.get("recent_handout")




def training_submissions__cancel_paper_batch(paper, draft, original, client, monkeypatch):
    import hashlib
    import json
    import time
    import zipfile
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from backend.api.dependencies import get_personalized_paper_module

    draft_url = f"/api/training/personalized-drafts/{draft['draft_id']}"
    students = [f"SYN-S{number:02d}" for number in range(1, 6)]
    began, finish = Event(), Event()
    convert_pdf = paper.pdf_converter.convert

    def pause_pdf(source_docx, output_pdf):
        with zipfile.ZipFile(source_docx) as source:
            text = source.read("word/header1.xml").decode("utf-8")
        if "TEST卷02" in text:
            began.set()
            assert finish.wait(30), "the test did not release the document converter"
        if "TEST卷03" in text:
            raise OSError("synthetic conversion failure")
        convert_pdf(source_docx, output_pdf)

    body = {"expected_draft_revision": draft["revision"], "student_ids": students, "direct_freeze": True}
    restarted = PersonalizedPaperModule(
        db_path=paper.db_path, data_root=paper.data_root, clock=paper.clock,
        pdf_converter=paper.pdf_converter, latex_compiler=paper.latex_compiler,
    )
    reopened = TestClient(create_app())
    reopened.app.dependency_overrides[get_personalized_paper_module] = lambda: restarted
    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as requests:
        patch.setattr(paper.latex_compiler, "fail", True)
        patch.setattr(paper.pdf_converter, "convert", pause_pdf)
        creating = requests.submit(client.post, f"{draft_url}/paper-batches", json=body)
        try:
            assert began.wait(30), "the second student's conversion did not start"
            batch = reopened.get(f"{draft_url}/paper-batches").json()["items"][0]
            batch_url = f"/api/training/paper-batches/{batch['batch_run_id']}"
            deadline = time.monotonic() + 10
            while True:
                with connect(paper.db_path) as connection:
                    states = dict(connection.execute(
                        "SELECT student_id, status FROM personalized_paper_batch_items WHERE batch_run_id = ?",
                        (batch["batch_run_id"],),
                    ))
                if states[students[0]] == "succeeded" and states[students[3]] != "pending":
                    assert states[students[1]] == "running"
                    assert states[students[2]] in {"running", "failed"}
                    assert states[students[4]] == "pending"
                    break
                assert time.monotonic() < deadline, states
                time.sleep(0.02)
            cancelled = reopened.post(f"{batch_url}/cancel")
            assert cancelled.status_code == 200, cancelled.text
            current = reopened.get(batch_url).json()
            assert current["status"] == "cancelled"
            assert {failure["student_id"]: failure["error_code"] for failure in current["failures"]}.get(students[4]) == "batch_cancelled"
            assert students[1] not in [failure["student_id"] for failure in current["failures"]]
            busy = reopened.post(f"{batch_url}/retry", json={"student_ids": [students[4]]})
            assert busy.status_code == 409, busy.text
            assert busy.json()["error"]["code"] == "personalized_paper_batch_in_progress"
        finally:
            finish.set()
        response = creating.result(timeout=30)

    assert response.status_code == 201, response.text
    settled = response.json()
    assert reopened.get(batch_url).json() == settled
    assert reopened.get(f"{draft_url}/paper-batches").json()["items"] == [settled]
    assert (settled["status"], settled["requested_count"], settled["succeeded_count"], settled["failed_count"]) == ("cancelled", 5, 3, 2)
    assert [item["student_id"] for item in settled["items"]] == [students[0], students[1], students[3]]
    assert settled["failures"] == [
        {"student_id": students[2], "error_code": "PaperRenderUnavailable"},
        {"student_id": students[4], "error_code": "batch_cancelled"},
    ]
    assert settled["items"][0] == original
    with connect(paper.db_path) as connection:
        assert connection.execute(
            "SELECT count(*) FROM personalized_paper_instances WHERE student_id = ?", (students[4],),
        ).fetchone()[0] == 0

    review_manifest = reopened.get(settled["downloads"]["manifest"]).json()
    assert review_manifest["status"] == "cancelled"
    assert (review_manifest["requested_count"], review_manifest["succeeded_count"], review_manifest["failed_count"]) == (5, 3, 2)
    assert review_manifest["failures"] == settled["failures"]
    assert [item["paper_instance_id"] for item in review_manifest["items"]] == [
        item["paper_instance_id"] for item in settled["items"]
    ]
    expected_hashes = {item["student_id"]: item["frozen_pdf_sha256"] for item in settled["items"]}
    bundle = reopened.get(settled["downloads"]["frozen_bundle"])
    assert bundle.status_code == 200, bundle.text
    with zipfile.ZipFile(BytesIO(bundle.content)) as archive:
        code_to_student = {item["student_code"]: item["student_id"] for item in settled["items"]}
        assert {
            code_to_student[name.split("-")[1]]: hashlib.sha256(archive.read(name)).hexdigest()
            for name in archive.namelist() if name.endswith(".pdf")
        } == expected_hashes
        manifest = json.loads(archive.read("frozen-manifest.json"))
        assert {item["student_id"]: item["frozen_pdf_sha256"] for item in manifest["items"]} == expected_hashes

    invalid = reopened.post(f"{batch_url}/retry", json={"student_ids": [students[0]]})
    assert invalid.status_code == 422, invalid.text

    from question_bank.personalized_papers import module as paper_module

    publish_file = paper_module._atomic_publish

    def stop_zip(source, destination):
        if destination.name == "papers.zip":
            raise OSError("synthetic batch ZIP interruption")
        publish_file(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(paper_module, "_atomic_publish", stop_zip)
        interrupted = reopened.post(f"{draft_url}/paper-batches", json={**body, "student_ids": [students[0]]})
    assert interrupted.status_code == 503, interrupted.text
    interrupted_batch = next(item for item in reopened.get(f"{draft_url}/paper-batches").json()["items"]
                             if item["requested_count"] == 1)
    assert interrupted_batch["status"] == "complete"
    assert interrupted_batch["items"] == [original]
    assert interrupted_batch["downloads"] == {"bundle": None, "manifest": None, "frozen_bundle": None}
    interrupted_url = f"/api/training/paper-batches/{interrupted_batch['batch_run_id']}"
    repacked = reopened.post(f"{interrupted_url}/retry", json={"continue_batch": True})
    assert repacked.status_code == 200, repacked.text
    assert repacked.json()["items"] == [original]
    assert reopened.get(repacked.json()["downloads"]["frozen_bundle"]).status_code == 200

    finish_item = restarted._finish_batch_item
    interrupted_student = students[1]
    recorded = {student: Event() for student in (students[0], students[2], students[3])}

    def stop_after_freezing(batch_run_id, *, student_id, **result):
        if student_id == interrupted_student:
            assert result["paper_instance_id"] == settled["items"][1]["paper_instance_id"]
            # Simulate a stop after the other three results in this wave have been recorded.
            for student, finished in recorded.items():
                assert finished.wait(30), f"the batch did not record {student} before interruption"
            raise RuntimeError("synthetic driver interruption before recording the frozen result")
        finish_item(batch_run_id, student_id=student_id, **result)
        if student_id in recorded:
            recorded[student_id].set()

    with monkeypatch.context() as patch:
        patch.setattr(restarted, "_finish_batch_item", stop_after_freezing)
        patch.setattr(paper.latex_compiler, "fail", True)
        patch.setattr(paper.pdf_converter, "convert", pause_pdf)
        with pytest.raises(RuntimeError, match="synthetic driver interruption"):
            reopened.post(f"{draft_url}/paper-batches", json=body)
    stranded = next(item for item in reopened.get(f"{draft_url}/paper-batches").json()["items"]
                    if item["status"] == "creating")
    assert (stranded["succeeded_count"], stranded["failed_count"]) == (2, 1)
    stranded_url = f"/api/training/paper-batches/{stranded['batch_run_id']}"
    reading_draft, resume_retry = Event(), Event()
    load_draft = restarted._training_draft

    def read_after_cancel(*args):
        reading_draft.set()
        assert resume_retry.wait(20), "the stop request did not complete"
        return load_draft(*args)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as requests:
        patch.setattr(restarted, "_training_draft", read_after_cancel)
        continuing = requests.submit(reopened.post, f"{stranded_url}/retry", json={"continue_batch": True})
        try:
            assert reading_draft.wait(20), "continuation did not reach draft preparation"
            cancelled = client.post(f"{stranded_url}/cancel")
            assert cancelled.status_code == 200, cancelled.text
            stopped = cancelled.json()
            assert stopped["status"] == "cancelled"
            assert stopped["failures"] == settled["failures"]
        finally:
            resume_retry.set()
        continued = continuing.result(timeout=30)
    assert continued.status_code == 200, continued.text
    recovered_batch = continued.json()
    assert recovered_batch["status"] == "cancelled"
    assert recovered_batch["failures"] == stopped["failures"]
    assert recovered_batch["succeeded_count"] == 3
    assert recovered_batch["items"][1] == settled["items"][1]
    assert reopened.post(f"{stranded_url}/retry", json={"continue_batch": True, "student_ids": [students[4]]}).status_code == 422

    pending_review = client.get(f"{draft_url}/paper-instances").json()["items"]
    failed_paper = next(item for item in pending_review if item["student_id"] == students[2])
    assert failed_paper["status"] == "review_pending"
    # Recreate the persisted state left by a process stopping before recording the result.
    with connect(paper.db_path) as connection:
        connection.execute(
            """UPDATE personalized_paper_batch_items SET status='running', error_code=NULL
               WHERE batch_run_id = ? AND student_id = ?""",
            (settled["batch_run_id"], students[2]),
        )
    retried = reopened.post(f"{batch_url}/retry", json={"student_ids": [students[2]]})
    assert retried.status_code == 200, retried.text
    result = retried.json()
    assert (result["status"], result["succeeded_count"], result["failed_count"]) == ("partial", 4, 1)
    assert result["failures"] == [settled["failures"][1]]
    recovered = next(item for item in result["items"] if item["student_id"] == students[2])
    assert recovered["paper_instance_id"] == failed_paper["paper_instance_id"]
    assert recovered["items"] == failed_paper["items"]
    assert [item for item in result["items"] if item["student_id"] in expected_hashes] == settled["items"]
    for item in settled["items"]:
        pdf = reopened.get(item["downloads"]["frozen_pdf"])
        assert pdf.status_code == 200
        assert hashlib.sha256(pdf.content).hexdigest() == expected_hashes[item["student_id"]]
    with connect(paper.db_path) as connection:
        assert dict(connection.execute(
            """SELECT student_id, count(*) FROM personalized_paper_instances
               WHERE draft_id = ? GROUP BY student_id""",
            (draft["draft_id"],),
        )) == {student: 1 for student in students[:4]}
    retry_all = reopened.post(f"{stranded_url}/retry", json={})
    assert retry_all.status_code == 200, retry_all.text
    assert retry_all.json()["succeeded_count"] == 5

    from backend.api.dependencies import get_personalized_recommendation_module

    recommendation = PersonalizedRecommendationModule(db_path=paper.db_path, data_root=paper.data_root, clock=paper.clock)
    reopened.app.dependency_overrides[get_personalized_recommendation_module] = lambda: recommendation
    diagnosis = personalized_papers__diagnosis(student_ids=("SYN-S01",))
    first = diagnosis["students"][0]
    diagnosis["students"].append({**first, "student_id": "SYN-S02", "student_code": "S02", "student_name": "TEST卷02"})
    editable = recommendation.create(
        request_token="3" * 32, diagnosis=diagnosis,
        config=PersonalizedRecommendationConfig(question_count=8, expected_minutes=120), actor_ref="teacher-1",
    )
    editable_draft_url = f"/api/training/personalized-drafts/{editable['draft_id']}"
    second_paper_ready, save_second_paper = Event(), Event()
    reserve_instance = restarted._reserve_instance

    def reserve_after_edit(**kwargs):
        if kwargs["command"].student_id == students[1]:
            second_paper_ready.set()
            assert save_second_paper.wait(20), "the teacher edit did not complete"
        return reserve_instance(**kwargs)

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=1) as requests:
        patch.setattr(restarted, "_reserve_instance", reserve_after_edit)
        making = requests.submit(reopened.post, f"{editable_draft_url}/paper-batches", json={**body, "student_ids": students[:2]})
        try:
            assert second_paper_ready.wait(20), "the second student did not reach instance reservation"
            def read_batch():
                return reopened.get(f"{editable_draft_url}/paper-batches").json()["items"][0]

            before_edit = read_batch()
            deadline = time.monotonic() + 10
            while not before_edit["succeeded_count"]:
                assert time.monotonic() < deadline, before_edit
                time.sleep(0.02)
                before_edit = read_batch()
            edited = reopened.post(f"{editable_draft_url}/edits", json={
                "action": "exclude", "expected_revision": editable["revision"], "student_id": students[1],
                "item_id": editable["students"][1]["items"][0]["item_id"], "reason": "TEST 批量制作途中排除题目",
            })
            assert edited.status_code == 200, edited.text
            assert edited.json()["revision"] == 2
        finally:
            save_second_paper.set()
        finished = making.result(timeout=30)
    assert finished.status_code == 201, finished.text
    updated = finished.json()
    assert updated["status"] == "partial"
    assert updated["items"] == before_edit["items"]
    assert updated["failures"] == [{"student_id": students[1], "error_code": "PaperRevisionConflict"}]
    with connect(paper.db_path) as connection:
        assert connection.execute(
            "SELECT count(*) FROM personalized_paper_instances WHERE draft_id = ? AND student_id = ?",
            (editable["draft_id"], students[1]),
        ).fetchone()[0] == 0
    return result


def training_submissions__freeze(paper, draft, client, monkeypatch, wrong_docx):
    import hashlib
    import sqlite3
    from question_bank.personalized_papers import module as paper_module

    prefix = f"/api/training/personalized-drafts/{draft['draft_id']}/paper-instances"
    body = {"expected_draft_revision": draft["revision"], "student_id": "SYN-S01"}
    def stop_render(*args, **kwargs):
        raise OSError("synthetic layout interruption")

    # This real QR pattern decodes only in a landscape full-page attempt on OpenCV 4.13.
    fixed_instance_id = hashlib.sha256(b"severe-crop-389").hexdigest()
    original_hash = paper_module._hash_payload

    def fixture_hash(payload):
        if payload.get("kind") == "personalized-paper-instance":
            return fixed_instance_id
        return original_hash(payload)

    with monkeypatch.context() as patch:
        patch.setattr(paper_module, "_hash_payload", fixture_hash)
        patch.setattr(paper_module, "render_review_docx", stop_render)
        failed = client.post(prefix, json=body)
    assert failed.status_code == 503, failed.text
    with connect(paper.db_path) as connection:
        saved = connection.execute(
            """SELECT paper_instance_id, snapshot_json FROM personalized_paper_instances
               WHERE draft_id = ? AND student_id = 'SYN-S01' AND status = 'failed'""",
            (draft["draft_id"],),
        ).fetchall()
    assert len(saved) == 1
    original_id = saved[0]["paper_instance_id"]
    assert original_id == fixed_instance_id
    assert isinstance(saved[0]["snapshot_json"], bytes)

    reopened = PersonalizedPaperModule(
        db_path=paper.db_path, data_root=paper.data_root, clock=paper.clock,
        pdf_converter=paper.pdf_converter, latex_compiler=paper.latex_compiler,
    )
    from backend.api.dependencies import get_personalized_paper_module
    client.app.dependency_overrides[get_personalized_paper_module] = lambda: reopened
    response = client.post(prefix, json=body)
    assert response.status_code == 201, response.text
    review = response.json()
    assert review["paper_instance_id"] == original_id
    assert (review["status"], review["revision"]) == ("review_pending", 1)
    docx = client.get(review["downloads"]["review_docx"]).content

    from backend.api.dependencies import get_personalized_recommendation_module
    recommendation = PersonalizedRecommendationModule(db_path=paper.db_path, data_root=paper.data_root, clock=paper.clock)
    client.app.dependency_overrides[get_personalized_recommendation_module] = lambda: recommendation
    edited = client.post(f"/api/training/personalized-drafts/{draft['draft_id']}/edits", json={
        "action": "exclude", "expected_revision": draft["revision"], "student_id": "SYN-S01",
        "item_id": draft["students"][0]["items"][0]["item_id"], "reason": "TEST 排除旧选择",
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["revision"] == 2
    stale = client.post(prefix, json={**body, "direct_freeze": True})
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["details"]["current_revision"] == 2
    assert client.get(f"/api/training/paper-instances/{original_id}").json() == review

    freeze = f"/api/training/paper-instances/{original_id}/freeze?expected_revision=1"
    headers = {"content-type": paper_module.DOCX_MEDIA_TYPE, "x-upload-filename": "reviewed.docx"}
    rejected = client.post(freeze, content=wrong_docx, headers=headers)
    assert rejected.status_code == 422, rejected.text
    assert client.get(f"/api/training/paper-instances/{original_id}").json() == review

    with monkeypatch.context() as patch:
        patch.setattr(reopened.pdf_converter, "fail", True)
        conversion = client.post(freeze, content=docx, headers=headers)
    assert conversion.status_code == 503, conversion.text
    assert client.get(f"/api/training/paper-instances/{original_id}").json() == review

    publish = paper_module._atomic_publish

    def stop_pdf_publish(source, destination):
        if destination.suffix == ".pdf":
            raise OSError("synthetic final file interruption")
        publish(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(paper_module, "_atomic_publish", stop_pdf_publish)
        file_interrupted = client.post(freeze, content=docx, headers=headers)
    assert file_interrupted.status_code == 503, file_interrupted.text
    assert client.get(f"/api/training/paper-instances/{original_id}").json() == review
    review_path, _ = paper.artifact_path(original_id, "review-docx")
    assert [path for path in review_path.parent.iterdir() if path.is_file()] == [review_path]

    def reject_commit(connection, **event):
        if event["event_type"] == "frozen":
            raise sqlite3.OperationalError("synthetic final transaction interruption")

    with monkeypatch.context() as patch:
        patch.setattr(reopened, "_insert_event", reject_commit)
        interrupted = client.post(freeze, content=docx, headers=headers)
    assert interrupted.status_code == 503, interrupted.text
    assert client.get(f"/api/training/paper-instances/{original_id}").json() == review
    with connect(paper.db_path) as connection:
        assert connection.execute(
            "SELECT count(*) FROM personalized_paper_pages WHERE paper_instance_id = ?", (original_id,),
        ).fetchone()[0] == 0
    assert [path for path in review_path.parent.iterdir() if path.is_file()] == [review_path]
    assert review_path.read_bytes() == docx

    completed = client.post(freeze, content=docx, headers=headers)
    assert completed.status_code == 200, completed.text
    instance = completed.json()
    assert instance["paper_instance_id"] == original_id
    assert (instance["status"], instance["revision"], len(instance["pages"])) == ("frozen", 2, 2)
    assert instance["items"] == review["items"]
    assert client.post(freeze, content=docx, headers=headers).status_code == 409
    assert client.get(f"/api/training/paper-instances/{original_id}").json() == instance
    return instance


def training_submissions__pdf_pages(path: Path) -> tuple[bytes, ...]:
    result: list[bytes] = []
    with fitz.open(path) as document:
        for page in document:
            pixmap = page.get_pixmap(matrix=fitz.Matrix(3, 3), alpha=False)
            image = numpy.frombuffer(pixmap.samples, dtype=numpy.uint8).reshape(
                pixmap.height,
                pixmap.width,
                3,
            )
            success, encoded = cv2.imencode(
                ".png",
                cv2.cvtColor(image, cv2.COLOR_RGB2BGR),
            )
            assert success
            result.append(bytes(encoded))
    return tuple(result)


def training_submissions__upload(
    *,
    token: str,
    revision: int,
) -> IngestUploadCommand:
    return IngestUploadCommand(
        operation_token=token * 32,
        expected_revision=revision,
        filename="scan.png",
        media_type="image/png",
        actor_ref="teacher-1",
    )


def training_submissions__rotate_png(content: bytes, rotation: int) -> bytes:
    image = cv2.imdecode(numpy.frombuffer(content, dtype=numpy.uint8), cv2.IMREAD_COLOR)
    rotated = cv2.rotate(image, rotation)
    success, encoded = cv2.imencode(".png", rotated)
    assert success
    return bytes(encoded)


def _seed(database: Path, count: int = 8) -> None:
    initialize_database(database)
    with connect(database) as connection:
        paper_id = connection.execute(
            """
            INSERT INTO papers (title, import_status)
            VALUES ('P4-10 合成试卷', 'completed')
            """
        ).lastrowid
        (
            connection.executemany(
                """
            INSERT INTO questions (
                id, paper_id, question_number, question_type,
                question_text, answer_text
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
                (
                    (
                        index,
                        paper_id,
                        str(index),
                        "计算题",
                        f"合成题目 {index}",
                        f"合成答案 {index}",
                    )
                    for index in range(1, count + 1)
                ),
            ),
        )


def _question(
    question_id: int,
    *,
    question_type: str = "计算题",
    text: str = "解方程 x+1=2。",
    answer: str = "x=1",
    has_images: bool = False,
) -> QuestionAnalysisInput:
    return QuestionAnalysisInput(
        question_id=question_id,
        tagging_context=TaggingContext(
            question_text=text,
            answer_text=answer,
            question_type=question_type,
            question_number=str(question_id),
            has_images=has_images,
        ),
    )


def _draft(
    question: QuestionAnalysisInput,
    *,
    points: list[dict[str, object]] | None = None,
) -> TrainingCriteriaDraft:
    return TrainingCriteriaDraft.from_model_dict(
        {
            "schema_version": "training-criteria-draft-v1",
            "question_id": question.question_id,
            "points": points
            or [
                {
                    "point_id": "p-relation",
                    "target": "建立等量关系",
                    "observable_evidence": "列出正确方程",
                    "equivalent_rules": [],
                    "counterexamples": [],
                },
                {
                    "point_id": "p-answer",
                    "target": "得到结论",
                    "observable_evidence": "写出 x=1",
                    "equivalent_rules": ["1=x"],
                    "counterexamples": [],
                },
            ],
            "auxiliary_rules": ["书写清楚但不计入分母"],
            "rationale": "P4-10 合成判定点",
            "confidence": 0.9,
        },
        question=question,
    )


def _propose(
    module: TrainingCriterionModule,
    question: QuestionAnalysisInput,
    *,
    reference: str = "analysis:synthetic:1",
    expected_revision: int | None = None,
) -> dict[str, object]:
    return module.propose(
        question=question,
        draft=_draft(question),
        source_kind="backfill",
        source_reference=reference,
        actor_ref="synthetic-job",
        reason="合成回填",
        expected_revision=expected_revision,
    )


def test_content_change_blocks_freeze_without_stale_marking_on_read(
    tmp_path: Path,
) -> None:
    database = tmp_path / "question-bank.db"
    _seed(database)
    module = TrainingCriterionModule(database)
    original = _question(1)
    proposed = _propose(module, original)
    version_id = proposed["current_version"]["version_id"]
    module.review(
        CriterionReviewCommand(
            1,
            version_id,
            proposed["revision"],
            "approve",
            "local_teacher",
            "通过",
        ),
        question=original,
    )

    changed = _question(1, text="题干已经改变：解方程 x+2=3。")
    workspace = module.read(changed)

    assert workspace["available"] is True
    assert workspace["current_version"]["status"] == "approved"
    assert module.get_version(version_id)["status"] == "approved"
    confirmed = module.get_version(version_id)
    with pytest.raises(ApprovedCriterionMissing) as exc:
        module.freeze((changed,))
    assert exc.value.question_ids == (1,)

    module.propose(
        question=changed,
        draft=_draft(changed),
        source_kind="backfill",
        source_reference="analysis:synthetic:2",
        actor_ref="synthetic-job",
        reason="内容变化后重新生成",
    )
    assert module.get_version(version_id) == confirmed
    assert module.read(changed)["approved_version"] == confirmed
    assert module.freeze((changed,))[0]["version_id"] != version_id


def _current_evidence(database: Path):
    from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader
    from question_bank.solution_evidence.contracts import QuestionSolutionEvidence
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository
    from tests.test_api_training_routes import solution_evidence_semantics__evidence_payload as _evidence_payload, solution_evidence_semantics_Resolver as Resolver

    question = QuestionAnalysisInputLoader(db_path=database, data_root=database.parent).load((1,))[0]
    evidence = QuestionSolutionEvidence.from_model_dict(
        _evidence_payload(1), question_id=1,
        source_content_hash=question.criterion_source_content_hash, resolver=Resolver(),
    )
    identifier = SolutionEvidenceRepository(database).save(
        evidence, source_kind="combined_model", source_reference="TEST-current-evidence", created_by="TEST-model",
    )
    return question, evidence, identifier


def test_teacher_can_confirm_current_evidence_and_later_models_preserve_decision(tmp_path):
    from question_bank.solution_evidence.part_assessments import load_profiles
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository, load_evidence_parts_for_tagging

    database = tmp_path / "TEST-teacher.db"
    _seed(database, 1)
    question, evidence, identifier = _current_evidence(database)
    module = TrainingCriterionModule(database)
    current = module.read(question)
    frozen = module.freeze((question,))[0]
    approved = module.review(
        CriterionReviewCommand(1, identifier, current["revision"], "approve", "TEST-teacher", "TEST-confirm"),
        question=question,
    )
    assert approved["approved_version"]["version_id"] == identifier
    first = evidence.parts[0]
    changed = replace(evidence, parts=(replace(first, part_id="part-2", evidence_points=(
        replace(first.evidence_points[0], target="模型后续建议"),)),))
    SolutionEvidenceRepository(database).save(
        changed, source_kind="combined_model", source_reference="TEST-later-model", created_by="TEST-model",
    )
    displayed = load_profiles(database, [1])[1]
    assert displayed["evidence_version_id"] == identifier
    assert displayed["evidence_status"] == "approved"
    assert load_evidence_parts_for_tagging(database, [1])[1][0]["part_id"] == first.part_id
    assert module.freeze((question,))[0]["criteria"]["points"][0]["target"] == "正确移项"
    assert frozen["criteria"]["points"][0]["target"] == "正确移项"


def _next_model_evidence(evidence, label):
    from dataclasses import replace
    part = evidence.parts[0]
    return replace(evidence, parts=(replace(part, evidence_points=(replace(part.evidence_points[0], target=label),)),))


def test_unadopted_model_evidence_is_one_current_result_and_save_failure_rolls_back(tmp_path, monkeypatch):
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository
    from question_bank.solution_evidence import knowledge_links
    path = tmp_path / "TEST-one-model-evidence.db"; _seed(path, 1)
    from tests.current_knowledge_support import install_current_knowledge
    source_release = install_current_knowledge(path)
    _question_input, original, identifier = _current_evidence(path)
    # A storage-only publication source is not adoption or frozen history.
    with connect(path) as connection:
        connection.execute("INSERT INTO knowledge_graph_releases(release_id,schema_version,taxonomy_revision,content_hash,payload_json,source_reference,created_by) "
            "VALUES('kgr_TEST-shared','knowledge-graph-release-v1',3,?,'{}','TEST-share','test')", ('f' * 64,))
        connection.execute("INSERT INTO evidence_link_release_sources(evidence_version_id,question_id,graph_release_id,source_release_id,effective_only) "
            "VALUES(?,1,'kgr_TEST-shared',?,0)", (identifier, source_release))
    repository = SolutionEvidenceRepository(path, data_root=tmp_path)
    second = _next_model_evidence(original, "TEST-second-model-result")
    updated_id = repository.save(second, source_kind="combined_model", source_reference="TEST-second-model", created_by="TEST-model")
    assert updated_id == second.version_id
    assert updated_id != identifier
    with connect(path) as connection:
        before = [dict(row) for row in connection.execute("SELECT * FROM question_solution_evidence_versions")]
        assert len(before) == 1
        assert before[0]["evidence_version_id"] == updated_id
        assert connection.execute("SELECT COUNT(*) FROM evidence_link_release_sources").fetchone()[0] == 0
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    with monkeypatch.context() as failed:
        failed.setattr(knowledge_links, "project_embedded_links", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("TEST-projection-failure")))
        with pytest.raises(OSError, match="TEST-projection-failure"):
            repository.save(_next_model_evidence(original, "TEST-failed-third"), source_kind="combined_model",
                source_reference="TEST-failed-model-save", created_by="TEST-model")
    with connect(path) as connection:
        assert [dict(row) for row in connection.execute("SELECT * FROM question_solution_evidence_versions")] == before
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        # A teacher may review one point before adopting the whole model result.
        reasons = {"step-1": "TEST-只需记录中间结果"}
        knowledge_links.review_skill_requirement(connection, question_id=1, evidence_version_id=updated_id,
            point_reasons=reasons, source_reference="TEST-review")
    from question_bank.solution_evidence.repository import current_evidence_rows
    for change, expected in [(replace(second, rationale="TEST-补充说明"), reasons),
                             (_next_model_evidence(second, "TEST-不同操作"), {})]:
        latest = repository.save(change, source_kind="combined_model", source_reference=f"TEST-{change.version_id}",
                                 created_by="TEST-model")
        with connect(path) as connection:
            assert [row["evidence_version_id"] for row in current_evidence_rows(connection, [1])] == [latest]
            assert knowledge_links.reviewed_skill_points(connection, [1]).get(latest, {}) == expected
