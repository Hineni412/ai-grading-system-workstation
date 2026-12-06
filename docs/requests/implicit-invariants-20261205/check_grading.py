"""Grading state proofs and counterexamples using the real SQLite writers."""
from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import product
from pathlib import Path
from threading import Barrier

from backend.answer_regions.answer_region_draft_service import (
    AnswerRegionDraftService,
    DraftRevisionConflictError,
)
from backend.domain_models import GradingResult, QuestionGradingDetail
from backend.personal_reports import _student_change_times, personal_report_summary
from backend.report_results import PersonalReportStore
from backend.repositories.grading_database import open_grading_repositories
from backend.repositories.review import TeacherScoreLockRevisionConflict
from backend.repositories.students import StudentRecord
from backend.scan_grading.grading_completeness import audit_grading_details
from backend.scan_grading.grading_run_identity import CandidatePaper, classify_student_candidates
from backend.scan_grading.grading_run_store import (
    GradingRunConflictError,
    GradingRunResumeMismatchError,
    GradingRunStore,
    grading_run_outcome,
    grading_state_for_display,
)
from backend.scan_grading.workspace import ScanGradingWorkspace
from integration.evidence_scope import EvidenceScopeResolver


def check_grading(root: Path) -> None:
    verify_run_projection()
    verify_candidate_identity()
    db = open_grading_repositories(root / "data" / "databases" / "grading_system.db")
    db.initialize()
    db.students.upsert_students(
        [StudentRecord(f"SYN-{i}", f"Synthetic {i}", "Synthetic Class") for i in range(1, 5)],
    )
    students = {row["student_code"]: row["id"] for row in db.students.list_students()}
    verify_run_exclusion(db)
    verify_answer_region_revision(root)
    verify_teacher_lock(db, students["SYN-1"])
    replay_interrupted_grading(db, root, tuple(students[f"SYN-{i}"] for i in range(1, 5)))
    replay_assistant_write(db, students["SYN-1"])
    replay_report_timestamp(db, root, students["SYN-1"])
    verify_ranking_population(db, students)
    verify_result_preconditions(db, students["SYN-1"], students["SYN-2"])
    verify_compound_grading_completeness()


def verify_run_projection() -> None:
    states = (None, "running", "pause_requested", "paused", "completed", "failed")
    jobs = (None, "queued", "running", "succeeded", "failed", "cancelled", "paused")
    comparisons = 0
    for run, job, stopping, cancelled in product(states, jobs, (False, True), (False, True)):
        display = grading_state_for_display(run, job, cancel_requested=stopping, cancelled=cancelled)
        active_job = job in {"queued", "running"}
        active_run = run in {"running", "pause_requested"}
        assert (display == "interrupted") == (active_run and not active_job and not cancelled)
        assert (display == "completed") == (run == "completed" and not active_job and not cancelled)
        comparisons += 1
    flags = ("failed", "incomplete", "conflicts", "scan_issues", "unmatched", "review")
    for run, values in product(states[1:], product((0, 1), repeat=len(flags))):
        status = grading_run_outcome(run, dict(zip(flags, values)))
        assert (status == "partial") == (run == "completed" and bool(values[0] or values[1]))
        assert (status == "review_required") == (run == "completed" and not any(values[:2]) and any(values[2:]))
        comparisons += 1
    print(f"E01 FINITE: {comparisons} display/outcome combinations")


def verify_candidate_identity() -> None:
    alphabet = tuple(product((1, 2), ("digest-a", "digest-b")))
    comparisons = 0
    for length in range(6):
        for sources in product(alphabet, repeat=length):
            candidates = [
                CandidatePaper(str(index), student, digest)
                for index, (student, digest) in enumerate(sources)
            ]
            decisions = classify_student_candidates(candidates)
            assert len(decisions) == len(sources)
            for student in (1, 2):
                positions = [i for i, item in enumerate(sources) if item[0] == student]
                digests = {sources[i][1] for i in positions}
                expected = []
                if len(digests) == 1:
                    expected = ["grade", *(["skipped_duplicate"] * (len(positions) - 1))]
                elif digests:
                    expected = ["conflict"] * len(positions)
                assert [decisions[i].action for i in positions] == expected
            comparisons += 1
    print(f"E03 FINITE: {comparisons} candidate sequences")


def verify_run_exclusion(db) -> None:
    sid = db.sessions.create_grading_session("SYN run exclusion", "", "")
    store = GradingRunStore(db.db_path)
    start_line = Barrier(2, timeout=5)

    def start():
        start_line.wait()
        try:
            return store.begin(sid, "v1", "ai")
        except GradingRunConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        started = [run for run in executor.map(lambda _: start(), range(2)) if run]
    assert len(started) == 1
    first = started[0]
    assert store.request_pause(sid, first.id)
    assert store.finish(first.run_token, "paused")
    assert store.resume_exact(first.id, sid, "v1", "ai").id == first.id
    assert store.finish(first.run_token, "paused")
    second = store.begin(sid, "v2", "ai")
    assert second.id != first.id
    try:
        store.resume_exact(first.id, sid, "v1", "ai")
    except GradingRunResumeMismatchError:
        pass
    else:
        raise AssertionError("An older run resumed")
    print("E05 SQL: two simultaneous starts yield one run and stale resume is rejected")


def verify_answer_region_revision(root: Path) -> None:
    store = AnswerRegionDraftService(root / "drafts")
    args = {"session_id": 1, "template_fingerprint": "synthetic", "regions": []}
    store.save(**args, revision=1, expected_revision=0)
    store.save(**args, revision=2, expected_revision=1)
    try:
        store.save(**args, revision=3, expected_revision=1)
    except DraftRevisionConflictError:
        pass
    else:
        raise AssertionError("A stale tab's answer region draft overwrote revision 2")
    assert store.load().draft["revision"] == 2
    print("E07 FILE: stale expected revision leaves the saved version intact")


def result(score=3, *, deferred=False, executor=None) -> GradingResult:
    raw = {"deferred_question_ids": ["Q2"]} if deferred else {}
    if executor:
        raw["assistant_task_id"] = executor
    return GradingResult("Synthetic", 5, score, False, [QuestionGradingDetail("Q1", score, None)], raw)


def new_paper(db, session, student, label):
    return db.papers.create_exam_paper(session, f"{label}.png", "", label, student, "matched", "grading")


def add_grading_item(store, run, paper, student, label):
    item = store.add_item(
        run.id, source_label=label, student_id=student, paper_fingerprint=label,
        config_fingerprint=run.config_fingerprint, status="pending", paper_id=paper,
    )
    store.mark_grading(item)
    return item


def verify_teacher_lock(db, student: int) -> None:
    sid = db.sessions.create_grading_session("SYN grade lock", "", "")
    paper = new_paper(db, sid, student, "SYN-locked")
    write = db.results.publish_session_result_if_current_assignment
    db.settings.set_app_setting("scan_batch:" + str(sid), json.dumps({"batch_id": "batch-lock"}))
    saved = write(sid, student, paper, result(3), scan_batch_id="batch-lock")
    assert saved
    lock = {
        "session_id": sid, "scan_batch_id": "batch-lock", "student_id": student,
        "question_id": "Q1", "max_score": 5, "deduction_reason": "synthetic confirmation",
        "source_target_type": "exam_paper", "source_target_id": paper, "expected_revision": 0,
    }
    db.reviews.confirm_teacher_score_lock(**lock, score_awarded=2)
    for candidate in range(6):
        saved = write(sid, student, paper, result(candidate), scan_batch_id="batch-lock")
        assert saved
        reread = db.results.get_student_result_for_retry(sid, student)
        row = reread["details"][0]
        assert reread["student_score"] == row["score_awarded"] == 2
        assert row["ai_score_awarded"] == candidate
    try:
        db.reviews.confirm_teacher_score_lock(**lock, score_awarded=4)
    except TeacherScoreLockRevisionConflict:
        pass
    else:
        raise AssertionError("Stale teacher review replaced a newer lock")
    print("E12 SQL: teacher 2 remains the final score over six AI candidates")


def replay_interrupted_grading(db, root: Path, students: tuple[int, ...]) -> None:
    sid = db.sessions.create_grading_session("SYN interrupted grading", "", "")
    store = GradingRunStore(db.db_path)
    workspace = ScanGradingWorkspace(
        exams_root=root / "exams", templates_root=root / "templates", grading_db_path=db.db_path,
        data_root=root, config_fingerprint_resolver=lambda _sid, _mode: "synthetic-config",
    )
    run = store.begin(sid, "synthetic-config", "ai")
    committed = []
    for i, (student, deferred) in enumerate(zip(students[:2], (False, True)), 1):
        paper = new_paper(db, sid, student, f"SYN-grading-{i}")
        item = add_grading_item(store, run, paper, student, f"source-{i}")
        result_id = db.results.publish_session_result_if_current_assignment(
            sid, student, paper, result(deferred=deferred),
        )
        assert result_id
        committed.append((item, result_id))
    control_paper = new_paper(db, sid, students[2], "SYN-not-started")
    control = store.add_item(
        run.id, source_label="untouched", student_id=students[2], paper_fingerprint="untouched",
        config_fingerprint=run.config_fingerprint, status="pending", paper_id=control_paper,
    )
    unsaved_paper = new_paper(db, sid, students[3], "SYN-unsaved")
    unsaved = add_grading_item(store, run, unsaved_paper, students[3], "unsaved")
    # Simulate process exit before the separate ledger update.
    assert store.counts(run.id)["grading"] == 3
    assert workspace.prepare_resume(sid, run.id)["resume_run_id"] == run.id
    store.resume_exact(run.id, sid, run.config_fingerprint, run.grading_mode)
    counts = store.counts(run.id)
    assert (counts["graded"], counts["failed"], counts["pending"]) == (1, 1, 2)
    assert [(row["id"], row["result_id"]) for row in store.pending_items(run.id)] == [committed[1], (control, None)]
    with closing(sqlite3.connect(db.db_path)) as conn:
        assert conn.execute("SELECT status, result_id FROM grading_run_items WHERE id=?", (committed[0][0],)).fetchone() == (
            "graded", committed[0][1],
        )
        assert conn.execute("SELECT status, result_id FROM grading_run_items WHERE id=?", (unsaved,)).fetchone() == ("failed", None)
    assert [row["student_score"] for row in db.results.get_session_results(sid)] == [3.0, 3.0]
    assert db.papers.get_session_progress(sid)["graded_papers"] == 2

    sid = db.sessions.create_grading_session("SYN interrupted with no pending item", "", "")
    run = store.begin(sid, "synthetic-config", "ai")
    paper = new_paper(db, sid, students[0], "SYN-only-deferred")
    add_grading_item(store, run, paper, students[0], "only-deferred")
    saved = db.results.publish_session_result_if_current_assignment(sid, students[0], paper, result(deferred=True))
    assert saved and store.counts(run.id)["pending"] == 0
    assert workspace.prepare_resume(sid, run.id)["resume_run_id"] == run.id
    store.resume_exact(run.id, sid, run.config_fingerprint, run.grading_mode)
    assert [row["result_id"] for row in store.pending_items(run.id)] == [saved]
    print("E06 FIXED: committed complete and deferred results reconcile on resume; unsaved work stays failed")


def replay_assistant_write(db, student: int) -> None:
    sid = db.sessions.create_grading_session("SYN assistant continuation", "", "")
    store = GradingRunStore(db.db_path)
    run = store.begin(sid, "v1", "ai")
    paper = new_paper(db, sid, student, "SYN-incomplete")
    item = add_grading_item(store, run, paper, student, "incomplete")
    write = db.results.publish_session_result_if_current_assignment
    prior = write(sid, student, paper, result(deferred=True))
    assert prior
    store.set_item_status(item, "pending", result_id=prior)
    assert store.finish(run.run_token, "completed")
    rubric = {"questions": [{"question_id": "Q1", "max_score": 3}, {"question_id": "Q2", "max_score": 2}]}
    assert [row["result_id"] for row in db.results.list_incomplete_results(sid, rubric=rubric)] == [prior]
    batch = "batch-assistant"
    db.settings.set_app_setting(f"scan_batch:{sid}", json.dumps({"batch_id": batch}))
    db.reviews.confirm_teacher_score_lock(
        session_id=sid, scan_batch_id=batch, student_id=student, question_id="Q1", max_score=3,
        deduction_reason="Synthetic teacher score", source_target_type="exam_paper", source_target_id=paper,
        expected_revision=0, score_awarded=2,
    )
    complete = result(executor="SYN-task")
    complete.grading_details.append(QuestionGradingDetail("Q2", 1, None))
    complete.student_score = 4
    assert audit_grading_details(rubric, complete.grading_details)["status"] == "complete"
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("""CREATE TRIGGER synthetic_detail_failure BEFORE INSERT ON session_details
                        WHEN NEW.question_id = 'Q2' BEGIN SELECT RAISE(ABORT, 'synthetic detail failure'); END""")
        try:
            write(sid, student, paper, complete, scan_batch_id=batch, expected_result_id=prior)
        except sqlite3.IntegrityError as error:
            assert str(error) == "synthetic detail failure"
        else:
            raise AssertionError("Expected the synthetic detail failure")
        finally:
            conn.execute("DROP TRIGGER synthetic_detail_failure")
        assert conn.execute("SELECT result_id FROM grading_run_items WHERE id=?", (item,)).fetchone() == (prior,)
    assert db.results.get_student_result_for_retry(sid, student)["result_id"] == prior
    replacement = write(sid, student, paper, complete, scan_batch_id=batch, expected_result_id=prior)
    assert replacement and replacement != prior
    reread = db.results.get_student_result_for_retry(sid, student)
    assert reread["result_id"] == replacement and reread["student_score"] == 3
    assert [(detail["score_awarded"], detail["ai_score_awarded"]) for detail in reread["details"]] == [(2, 3), (1, 1)]
    assert db.results.list_incomplete_results(sid, rubric=rubric) == []
    assert write(sid, student, paper, complete, scan_batch_id=batch, expected_result_id=prior) is None
    with closing(sqlite3.connect(db.db_path)) as conn:
        assert conn.execute("SELECT result_id FROM grading_run_items WHERE id=?", (item,)).fetchone() == (replacement,)
        assert conn.execute("SELECT id FROM session_results WHERE id=?", (prior,)).fetchone() is None
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    print("E17 FIXED: assistant replacement preserves ledger linkage, teacher score and stale-write guard")


def replay_report_timestamp(db, root: Path, student: int) -> None:
    reports_dir = root / "reports"
    store = PersonalReportStore(reports_dir)
    rubric = {"total_score": 5, "questions": [{"question_id": "Q1", "max_score": 5}]}
    rubric_path = root / "data" / "synthetic-report-rubric.json"
    rubric_path.write_text(json.dumps(rubric), encoding="utf-8")
    sid = db.sessions.create_grading_session("SYN same-second report", str(rubric_path), "")
    paper = new_paper(db, sid, student, "SYN-report")
    graded = result()
    graded.raw_json["grading_completeness"] = audit_grading_details(rubric, graded.grading_details)
    result_id = db.results.publish_session_result_if_current_assignment(sid, student, paper, graded)
    assert result_id
    detail_id = db.results.get_result_details(result_id)[0]["detail_id"]
    same_second = "2026-12-05T09:00:00"
    changed_at = same_second.replace("T", " ")
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("UPDATE session_results SET graded_at=? WHERE session_id=?", (changed_at, sid))
    score_revision = db.reports.score_revisions(sid)[student]
    # The snapshot is taken at 09:00:00.100 and a teacher changes the score
    # at 09:00:00.700. Both production write paths persist whole seconds.
    older_report = {"sampled_question_score": 3}
    store.save(sid, student, narrative=older_report, generated_at=same_second, score_revision=score_revision)
    assert personal_report_summary(db, sid, reports_dir)["current"] == 1
    batch = "batch-report"
    db.settings.set_app_setting(f"scan_batch:{sid}", json.dumps({"batch_id": batch}))
    db.reviews.confirm_teacher_score_lock(
        session_id=sid, scan_batch_id=batch, student_id=student, question_id="Q1", max_score=5,
        deduction_reason="Synthetic same-second correction", source_target_type="session_detail", source_target_id=detail_id,
        expected_revision=0, score_awarded=2,
    )
    assert db.reports.score_revisions(sid)[student] > score_revision
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("UPDATE teacher_score_locks SET updated_at=? WHERE session_id=?", (changed_at, sid))
        conn.execute("UPDATE session_results SET graded_at=? WHERE session_id=?", (changed_at, sid))
    assert db.results.get_session_results(sid)[0]["student_score"] == 2
    assert _student_change_times(db, sid)[student] == changed_at
    assert personal_report_summary(db, sid, reports_dir)["stale"] == 1
    assert store.load(sid, student)["narrative"] == older_report
    store.save(sid, student, narrative=older_report, generated_at=same_second)
    assert personal_report_summary(db, sid, reports_dir)["stale"] == 1
    store.save(sid, student, narrative={"sampled_question_score": 2}, generated_at=same_second,
               score_revision=db.reports.score_revisions(sid)[student])
    assert personal_report_summary(db, sid, reports_dir)["current"] == 1
    print("R02 FIXED: a same-second teacher correction invalidates the older readable report")


def verify_ranking_population(db, students: dict[str, int]) -> None:
    sid = db.sessions.create_grading_session("SYN ranking population", "", "")
    ranks = [1, 1, 3, None]
    for i, score in enumerate((4, 4, 1), 1):
        student_id = students[f"SYN-{i}"]
        paper_id = new_paper(db, sid, student_id, f"SYN-ranked-{i}")
        assert db.results.publish_session_result_if_current_assignment(sid, student_id, paper_id, result(score))
    db.sessions.replace_session_attendance(sid, [
        {"student_id": students["SYN-4"], "attendance_status": "absent"},
    ])
    scope = EvidenceScopeResolver(db)
    session = db.sessions.get_grading_session(sid)
    for student in db.students.list_students():
        _, _, positions = scope._score_profiles(
            students=[student], selected_sessions=[session], all_sessions=[session], use_historical_fallback=False,
        )
        row = positions[str(student["id"])][0]
        expected = ranks[int(student["student_code"].split("-")[1]) - 1]
        assert row["rank"] == expected
        if expected is None:
            assert row["status"] == "absent" and row["score"] is None
        else:
            assert row["participant_count"] == 3
    print("C06 SQL: each isolated student lookup keeps the whole exam ranks (1, 1, 3, absent)")


def verify_result_preconditions(db, student: int, different_student: int) -> None:
    sid = db.sessions.create_grading_session("SYN late result preconditions", "", "")
    paper = new_paper(db, sid, student, "SYN-current-owner")
    write = db.results.publish_session_result_if_current_assignment
    current = write(sid, student, paper, result(3), expected_result_id=0)
    assert current
    assert write(sid, student, paper, result(1), expected_result_id=0) is None
    assert write(sid, different_student, paper, result(1), expected_result_id=0) is None
    assert db.results.get_student_result_for_retry(sid, student)["student_score"] == 3
    assert db.results.get_student_result_for_retry(sid, different_student) is None
    print("C08 SQL: stale previous result and mismatched student both leave existing grades intact")


def verify_compound_grading_completeness() -> None:
    rubric = {"questions": [{"question_id": "Q1", "max_score": 5}, {"question_id": "Q2", "max_score": 5}]}
    first = {"question_id": "Q1", "score_awarded": 3}
    second = {"question_id": "Q2", "score_awarded": 2}
    assert audit_grading_details(rubric, [first, second])["status"] == "complete"
    assert audit_grading_details(rubric, [first])["missing_question_ids"] == ["Q2"]
    assert audit_grading_details(rubric, [first, first, second])["duplicate_question_ids"] == ["Q1"]
    assert audit_grading_details(rubric, [first, {**second, "score_awarded": 6}])["status"] == "invalid"
    print("C09 GRADING: missing, duplicate and excessive marks do not pass completeness")
