from __future__ import annotations
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from question_bank.database.schema import connect, initialize_database


import fitz


from question_bank.personalized_papers import CreatePaperCommand, PersonalizedPaperModule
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

from question_bank.personalized_papers import FreezePaperCommand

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

    def compile(self, tex_source: str, output_pdf: Path) -> None:
        if self.fail:
            raise LatexRenderError("synthetic latex failure")
        document = fitz.open()
        try:
            for page_number in range(1, self.pages + 1):
                page = document.new_page(width=595, height=842)
                page.insert_text(
                    fitz.Point(72, 96),
                    f"Synthetic latex page {page_number}",
                    fontsize=14,
                )
            document.save(output_pdf)
        finally:
            document.close()


@pytest.fixture()
def personalized_papers_paper_workspace(
    tmp_path: Path,
) -> tuple[PersonalizedPaperModule, dict[str, object], Path, Path]:
    db_path = tmp_path / "question_bank.db"
    data_root = tmp_path / "data"
    initialize_database(db_path)
    _install_release_with_skills(db_path, revision=3, skill_parents=SK_PARENTS)
    _seed_recommendation_sources(db_path, data_root)
    recommendation = PersonalizedRecommendationModule(
        db_path=db_path,
        data_root=data_root,
        clock=lambda: NOW,
    )
    draft = recommendation.create(
        request_token="1" * 32,
        diagnosis=personalized_papers__diagnosis(student_ids=("SYN-S01",)),
        config=PersonalizedRecommendationConfig(
            question_count=8,
            expected_minutes=120,
        ),
        actor_ref="teacher-1",
    )
    module = PersonalizedPaperModule(
        db_path=db_path,
        data_root=data_root,
        pdf_converter=personalized_papers_SyntheticPdfConverter(),
        latex_compiler=personalized_papers_SyntheticLatexCompiler(),
        clock=lambda: NOW,
    )
    return module, draft, db_path, data_root


def personalized_papers__create_command(
    token_character: str,
    draft: dict[str, object],
) -> CreatePaperCommand:
    return CreatePaperCommand(
        operation_token=token_character * 32,
        expected_draft_revision=int(draft["revision"]),
        student_id="SYN-S01",
        actor_ref="teacher-1",
    )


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

    with connect(database) as connection:
        connection.execute(
            "UPDATE questions SET question_text = ? WHERE id = 1",
            ("题干变化：解方程 x+2=3",),
        )
    stale = client.get("/api/question-bank/criteria/questions/1")
    assert stale.status_code == 200
    assert stale.json()["available"] is True
    assert stale.json()["current_version"]["status"] == "approved"
    assert (
        client.get(f"/api/question-bank/criteria/versions/{version_id}").json()[
            "criteria"
        ]
        == old_version.json()["criteria"]
    )


def test_atomic_criterion_approval_and_revision_conflict_are_public(
    tmp_path: Path,
) -> None:
    client, _manager, _module, _database = training_criterion_api__client(tmp_path)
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


def test_shuffled_pages_group_by_page_identity_and_survive_restart(
    personalized_papers_paper_workspace,
    monkeypatch,
) -> None:
    paper, draft, db_path, data_root = personalized_papers_paper_workspace
    instance = training_submissions__freeze(paper, draft, token="d")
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
    import os
    import time
    import zipfile
    from backend.api.dependencies import get_personalized_paper_module

    paper_batch = paper.create_review_batch(
        str(draft["draft_id"]), operation_token="a" * 32,
        expected_draft_revision=int(draft["revision"]), actor_ref="teacher-1",
    )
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
    download_app = create_app()
    download_app.dependency_overrides[get_personalized_paper_module] = lambda: reopened_paper
    download_client = TestClient(download_app)
    cutoff = time.time() - 7 * 24 * 60 * 60
    assert paper.reclaim_expired_batch_bundles(cutoff=cutoff) == 0
    review_path, _ = paper.artifact_path(str(instance["paper_instance_id"]), "review-docx")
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
    held_pdf = frozen_path.with_suffix(".synthetic-held")
    frozen_path.replace(held_pdf)
    try:
        assert download_client.get(paper_batch["downloads"]["frozen_bundle"]).status_code == 404
        with zipfile.ZipFile(frozen_bundle_path) as archive:
            assert {name: archive.read(name) for name in archive.namelist()} == original_frozen_bundle
        assert frozen_bundle_path.is_file()
        os.utime(frozen_bundle_path, (cutoff - 86400, cutoff - 86400))
        assert paper.reclaim_expired_batch_bundles(cutoff=cutoff) == 1
        assert not bundle_path.exists() and frozen_bundle_path.is_file()
    finally:
        held_pdf.replace(frozen_path)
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

    shuffled = (pages[1], training_submissions__rotate_png(pages[0]))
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
    assert any(page["rotation_degrees"] != 0 for page in batch["pages"])
    restarted = TrainingSubmissionModule(db_path=db_path, data_root=data_root)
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
        FakeTrainingAssessmentGateway,
        ReviewPointCommand,
        TrainingAssessmentModule,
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

    feedback = assessment.sync_evidence(submission_id, 1, command)
    assert feedback["summary"]["published_question_count"] == len(outcome.questions)
    assert feedback["summary"]["published_question_count"] > 0
    assert assessment.sync_evidence(submission_id, 1, command) == feedback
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

    # Manual judging: same submission data, no model call, points locked by hand.
    for index, content in enumerate(shuffled, start=1):
        another = restarted.ingest(
            str(another["batch_id"]),
            training_submissions__upload(
                token=f"{index + 9:x}",
                revision=int(another["revision"]),
            ),
            BytesIO(content),
        )
    assert another["status"] == "ready"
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




def training_submissions__freeze(paper, draft, *, token: str):
    instance = paper.create_review_instance(
        str(draft["draft_id"]),
        replace(
            personalized_papers__create_command(token, draft),
            student_id=str(draft["students"][0]["student_id"]),
        ),
    )
    review, _ = paper.artifact_path(str(instance["paper_instance_id"]), "review-docx")
    content = review.read_bytes()
    return paper.freeze(
        str(instance["paper_instance_id"]),
        FreezePaperCommand(
            operation_token=f"{int(token, 16) + 1:x}" * 32,
            expected_revision=int(instance["revision"]),
            filename="reviewed.docx",
            actor_ref="teacher-1",
        ),
        BytesIO(content),
    )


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


def training_submissions__rotate_png(content: bytes) -> bytes:
    image = cv2.imdecode(numpy.frombuffer(content, dtype=numpy.uint8), cv2.IMREAD_COLOR)
    rotated = cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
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
    from dataclasses import replace
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository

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
    changed = replace(evidence, parts=(replace(first, evidence_points=(
        replace(first.evidence_points[0], target="模型后续建议"),)),))
    SolutionEvidenceRepository(database).save(
        changed, source_kind="combined_model", source_reference="TEST-later-model", created_by="TEST-model",
    )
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
    monkeypatch.setattr(knowledge_links, "project_embedded_links", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("TEST-projection-failure")))
    with pytest.raises(OSError, match="TEST-projection-failure"):
        repository.save(_next_model_evidence(original, "TEST-failed-third"), source_kind="combined_model",
            source_reference="TEST-failed-model-save", created_by="TEST-model")
    with connect(path) as connection:
        assert [dict(row) for row in connection.execute("SELECT * FROM question_solution_evidence_versions")] == before
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
