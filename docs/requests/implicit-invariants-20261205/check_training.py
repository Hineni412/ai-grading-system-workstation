"""Replay training evidence and semester publication on a new question bank."""
from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from backend.training_assessment import FakeTrainingAssessmentGateway
from backend.training_assessment.contracts import EvidenceSyncCommand, ReviewPointCommand
from backend.training_assessment.evidence import SQLiteTrainingEvidenceSink
from backend.training_assessment.module import TrainingAssessmentModule
from integration.semester_mastery_store import SemesterMasteryStore
from integration.semester_mastery_updates import _portrait_scope
from question_bank.database.schema import connect, initialize_database
from tests.training.test_personalized_recommendation import SK_PARENTS, _install_release_with_skills

NOW = datetime(2026, 12, 5, 9, tzinfo=UTC)
SUBMISSION_ID = "1" * 64
RUN_ID = "2" * 64
TASK = "SYN-question-one"
STUDENT = "SYN-TRAINING"
SKILL = "sk_alg_linear_equation"


def check_training(root: Path) -> None:
    database = root / "databases" / "question_bank.db"
    initialize_database(database)
    _install_release_with_skills(database, revision=3, skill_parents=SK_PARENTS)
    seed_training(database)
    def reject_model(_request):
        raise AssertionError("The local evidence path asked for a model")

    gateway = FakeTrainingAssessmentGateway(reject_model)
    assessment = TrainingAssessmentModule(db_path=database, data_root=root, gateway=gateway, clock=lambda: NOW)
    verify_evidence_replay(database, assessment)
    verify_semester_publication(database)
    verify_cutoff_scope()
    assert gateway.calls == 0


def seed_training(database: Path) -> None:
    # Synthetic rows stand for a frozen and scanned one-point training paper.
    # The real module performs every transition after the seed.
    draft = "a" * 64
    paper = "b" * 64
    batch = "c" * 64
    scan = "d" * 64
    digest = "e" * 64
    with connect(database) as db:
        db.execute(
            """INSERT INTO personalized_recommendation_drafts
               (draft_id, request_token, input_fingerprint, result_version, engine_version,
                source_version, request_json, created_by, purpose)
               VALUES (?, ?, ?, ?, 'synthetic', ?, '{}', 'teacher', 'training')""",
            (draft, "a" * 32, digest, digest, digest),
        )
        db.execute("INSERT INTO personalized_recommendation_revisions (draft_id, revision, draft_json) VALUES (?, 1, '{}')",
                   (draft,))
        db.execute(
            """INSERT INTO personalized_paper_instances
               (paper_instance_id, operation_token, operation_fingerprint, draft_id,
                draft_revision, draft_result_version, paper_batch_id, series_version,
                student_id, status, layout_version, budget_version, budget_json,
                snapshot_json, signing_secret, reviewed_docx_path, reviewed_docx_sha256,
                frozen_pdf_path, frozen_pdf_sha256, page_count, created_by)
               VALUES (?, ?, ?, ?, 1, ?, ?, 1, ?, 'frozen', 'synthetic', 'synthetic', '{}',
                       '{}', ?, 'synthetic.docx', ?, 'synthetic.pdf', ?, 1, 'teacher')""",
            (paper, "b" * 32, digest, draft, digest, batch, STUDENT, digest, digest, digest),
        )
        db.execute(
            """INSERT INTO personalized_paper_items
               (paper_instance_id, task_item_code, item_order, question_content_hash,
                question_snapshot_json, criterion_version_id, criterion_hash,
                criterion_snapshot_json, recommendation_snapshot_json)
               VALUES (?, ?, 1, ?, '{}', ?, ?, ?, ?)""",
            (paper, TASK, digest, digest, digest,
             json.dumps({"criteria": {"points": [{"point_id": "p1", "text": "Synthetic step"}]}}),
             json.dumps({"matched_key": SKILL, "matched_name": "Synthetic skill", "difficulty": 5})),
        )
        db.execute(
            """INSERT INTO training_scan_batches
               (batch_id, operation_token, operation_fingerprint, paper_batch_id, status, created_by)
               VALUES (?, ?, ?, ?, 'ready', 'teacher')""", (scan, "c" * 32, digest, batch),
        )
        db.execute(
            """INSERT INTO training_submissions
               (submission_id, batch_id, paper_instance_id, student_id, status, expected_total_pages)
               VALUES (?, ?, ?, ?, 'ready', 1)""", (SUBMISSION_ID, scan, paper, STUDENT),
        )
        db.execute(
            """INSERT INTO training_assessment_runs
               (run_id, submission_id, submission_revision, status, request_count,
                expected_question_count, expected_point_count)
               VALUES (?, ?, 1, 'manual_review', 0, 1, 1)""", (RUN_ID, SUBMISSION_ID),
        )


def review(assessment, revision: int, state: str):
    return assessment.review_point(
        SUBMISSION_ID, 1,
        ReviewPointCommand(
            operation_token=f"{revision:032x}", expected_review_revision=revision, task_item_code=TASK,
            point_id="p1", final_state=state, teacher_evidence="Synthetic teacher judgment",
            teacher_reason="Synthetic audit", actor_ref="teacher",
        ),
    )


def sync(assessment, token: int, revision: int, action: str):
    return assessment.sync_evidence(
        SUBMISSION_ID, 1,
        EvidenceSyncCommand(f"{token:032x}", revision, action, "teacher", "Synthetic audit"),
    )


def read_evidence(database: Path) -> tuple:
    with connect(database) as db:
        return tuple(
            tuple(row) for row in db.execute(
                """SELECT source_review_revision, status, achieved_points
                   FROM training_evidence_records WHERE submission_id=? ORDER BY evidence_id""",
                (SUBMISSION_ID,),
            )
        )


def queued_payload(database: Path, revision: int, action: str) -> dict:
    with connect(database) as db:
        row = db.execute(
            """SELECT payload_json FROM training_evidence_outbox
               WHERE submission_id=? AND source_review_revision=? AND action=?""",
            (SUBMISSION_ID, revision, action),
        ).fetchone()
    assert row is not None
    return json.loads(row["payload_json"])


def verify_evidence_replay(database: Path, assessment) -> None:
    first = review(assessment, 1, "met")
    assert first.review_revision == 2 and first.questions[0]["met_count"] == 1
    with patch.object(SQLiteTrainingEvidenceSink, "deliver", side_effect=OSError("Synthetic sink interruption")):
        pending = sync(assessment, 10, 2, "publish")
    assert pending["status"] == "publication_pending"
    assert read_evidence(database) == ()

    revised = review(assessment, 2, "not_met")
    assert revised.review_revision == 3 and revised.questions[0]["met_count"] == 0
    replayed = assessment.replay_evidence_outbox()
    assert len(replayed["feedbacks"]) == 1
    feedback = replayed["feedbacks"][0]
    assert (feedback["source_review_revision"], feedback["status"]) == (3, "partial")
    assert assessment.get_feedback(SUBMISSION_ID, 1) == feedback
    assert read_evidence(database) == ((2, "active", 1),)
    assert feedback["questions"][0]["publication_status"] == "ready"
    assert feedback["summary"]["published_question_count"] == 0
    assert feedback["next_round"]["status"] == "waiting_for_evidence"
    # Simulate complete feedback left by the old application, with either snapshot revision.
    for cached_revision in (2, 3):
        legacy_feedback = {**feedback, "status": "complete", "source_review_revision": cached_revision}
        with connect(database) as db:
            db.execute(
                """UPDATE training_feedback_snapshots SET status='complete', source_review_revision=?, feedback_json=?
                   WHERE submission_id=?""",
                (cached_revision, json.dumps(legacy_feedback), SUBMISSION_ID),
            )
        assert assessment.get_feedback(SUBMISSION_ID, 1) is None
        assert assessment.paper_summaries()["items"][0]["counts"]["published"] == 0
        assert assessment.paper_detail("a" * 64)["students"][0]["mastery"] == "to_publish"

    published = sync(assessment, 11, 3, "publish")
    assert published["status"] == "complete" and read_evidence(database) == ((3, "active", 0),)
    assert assessment.paper_detail("a" * 64)["students"][0]["mastery"] == "published"
    print("T10 FIXED: replay of review 2 cannot mark review 3 published; review 3 requires its own confirmation")
    assert sync(assessment, 11, 3, "publish") == published
    assert assessment.replay_evidence_outbox()["delivered_count"] == 0

    old_publish = queued_payload(database, 3, "publish")
    assert sync(assessment, 12, 3, "withdraw")["status"] == "withdrawn"
    old_withdraw = queued_payload(database, 3, "withdraw")
    sink = SQLiteTrainingEvidenceSink(database)
    sink.deliver(old_publish)
    assert read_evidence(database) == ((3, "withdrawn", None),)
    again = sync(assessment, 13, 3, "publish")
    assert again["status"] == "complete" and read_evidence(database) == ((3, "active", 0),)
    assert again["summary"]["pending_outbox_count"] == 0
    sink.deliver(old_withdraw)
    sink.deliver({key: value for key, value in old_withdraw.items() if key != "sync_event_id"})
    assert read_evidence(database) == ((3, "active", 0),)
    assert sync(assessment, 12, 3, "withdraw") == sync(assessment, 13, 3, "publish") == again

    assert sync(assessment, 14, 3, "withdraw")["status"] == "withdrawn"
    assert review(assessment, 3, "met").review_revision == 4
    with patch.object(SQLiteTrainingEvidenceSink, "deliver", side_effect=OSError("Synthetic sink interruption")):
        assert sync(assessment, 15, 4, "publish")["status"] == "publication_pending"
    assert sync(assessment, 16, 4, "withdraw")["status"] == "withdrawn"
    sink.deliver(queued_payload(database, 4, "publish"))
    assert read_evidence(database) == ((3, "withdrawn", None),)
    print("T09 FIXED: publish-withdraw-republish reactivates one row and delayed older receipts cannot change it")


def verify_semester_publication(database: Path) -> None:
    store = SemesterMasteryStore(database)
    volume = "SYN-semester"
    old = {"scope": {"scope_revision": "scope-A"}, "students": []}
    new = {"scope": {"scope_revision": "scope-B"}, "students": []}
    store.request([volume], "source-A", NOW)
    assert store.publish(volume, "source-A", NOW, {}, profile=old, overview=old, assembly_data=({}, {}))
    identity = store.publication_identity(volume)
    store.request([volume], "source-B", NOW)
    assert not store.publish(volume, "source-A", NOW, {}, profile=old, overview=old, assembly_data=({}, {}))

    class InterruptedAssembly(dict):
        def items(self):
            raise OSError("Synthetic assembly projection interruption")

    try:
        store.publish(volume, "source-B", NOW, {}, profile=new, overview=new,
                      assembly_data=(InterruptedAssembly(), {}))
    except OSError:
        pass
    else:
        raise AssertionError("The staged semester failure was not reached")
    assert volume in store.pending() and store.publication_identity(volume) == identity
    assert store.publish(volume, "source-B", NOW, {}, profile=new, overview=new, assembly_data=({}, {}))
    assert store.publication_identity(volume)[0] == "source-B"
    with sqlite3.connect(database) as db:
        saved = db.execute("SELECT scope_revision FROM semester_mastery_publications WHERE volume_id=?",
                           (volume,)).fetchone()
    assert saved == ("scope-B",)
    print("T11 SQL: stale work is rejected, fault rolls back, and current work commits")


def verify_cutoff_scope() -> None:
    observations = [
        {"occurred_at": NOW - timedelta(seconds=1), "links": {"before": 1}},
        {"occurred_at": NOW, "links": {"equal": 1}},
        {"occurred_at": NOW + timedelta(seconds=1), "links": {"after": 1}},
        {"occurred_at": None, "links": {"legacy": 1}},
    ]
    assert set(_portrait_scope((None,) * 4 + (observations, (), ()), NOW)) == {"before", "equal", "legacy"}
    print("C07 CUT-OFF: future dated observations are excluded, equal and undated legacy observations stay")
