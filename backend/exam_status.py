from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.files.page_archive import resolve_original_page_path
from backend.repositories.access import GradingRepositoryAccess
from backend.repositories.results import RubricUnreadableError
from backend.review.manual_context import current_manual_context
from backend.review.rubric import ReviewRubricConfigError
from backend.review.service import ReviewApplicationService
from backend.scan_grading.grading_run_store import exam_grading_states
from backend.scan_grading.workspace import ScanGradingWorkspace, ScanGradingWorkspaceError
from backend.session_analysis import infer_data_root
from integration.data_generation import commit_generation, data_version_token
from integration.diagnosis_profile_service import _session_error_file_state
from integration.result_cache import ResultCache
from path_manager import resolve_stored_file_path


FINISHED_GRADING_STATES = frozenset({"completed", "finished", "partial", "review_required"})
_REVIEW_SUMMARIES = ResultCache(20, max_bytes=256 * 1024)


@dataclass(frozen=True)
class ExamProgress:
    grading_state: str | None
    progress: dict[str, int | float]
    review: dict[str, int]


def read_exam_grading_state(
    db: GradingRepositoryAccess,
    session: dict[str, Any],
    grading_state: str | None,
    *,
    review_service: ReviewApplicationService,
    workspace: ScanGradingWorkspace,
) -> str | None:
    if grading_state in FINISHED_GRADING_STATES:
        return read_exam_progress(db, session, grading_state, review_service=review_service,
                                  workspace=workspace).grading_state
    if grading_state in (None, "created") and session.get("has_results", True):
        assistant = _read_assistant_exam_progress(db, session, review_service, workspace)
        if assistant is not None:
            return assistant.grading_state
    return grading_state


def read_exam_progress(
    db: GradingRepositoryAccess,
    session: dict[str, Any],
    grading_state: str | None,
    *,
    review_service: ReviewApplicationService,
    workspace: ScanGradingWorkspace | None,
) -> ExamProgress:
    session_id = int(session["id"])
    if workspace is not None and grading_state in (None, "created") and session.get("has_results", True):
        assistant = _read_assistant_exam_progress(db, session, review_service, workspace)
        if assistant is not None:
            return assistant
    progress = db.papers.get_workbench_progress(session_id)
    context = current_manual_context(session_id, workspace, read_only=True) if workspace is not None else None
    review = _read_review_summary(db, session, review_service, context)
    if grading_state not in FINISHED_GRADING_STATES:
        return ExamProgress(grading_state, progress, review)

    # The job keeps its original outcome after a teacher fills in missing scores.
    if grading_state == "partial":
        try:
            incomplete_papers = {
                row["paper_id"] for row in db.results.list_incomplete_results(session_id)
                if row["processing_status"] != "failed"
            }
        except RubricUnreadableError:
            return ExamProgress(grading_state, progress, review)
        if incomplete_papers:
            progress["incomplete_papers"] = len(incomplete_papers)

    if progress["failed_papers"] or progress.get("incomplete_papers"):
        grading_state = "partial"
    elif progress["unmatched_papers"] or progress["scan_issue_students"] or review["item_count"]:
        grading_state = "review_required"
    elif progress["matched_papers"] > progress["graded_papers"] or progress["grading_papers"]:
        grading_state = "partial"
    elif progress["matched_papers"] > 0:
        grading_state = "completed"
    else:
        grading_state = "created"
    return ExamProgress(grading_state, progress, review)


def _read_assistant_exam_progress(
    db: GradingRepositoryAccess,
    session: dict[str, Any],
    review_service: ReviewApplicationService,
    workspace: ScanGradingWorkspace,
) -> ExamProgress | None:
    session_id = int(session["id"])
    assignments = db.results.get_scan_result_assignments(session_id)
    if not any(row["assistant_task_id"] for row in assignments):
        return None
    try:
        with workspace.grading_progress_inputs(session_id) as (preflight, papers):
            # An ordinary run may have started since the list read its run states.
            current_state = exam_grading_states(db.db_path, [session_id]).get(session_id)
            if current_state not in (None, "created"):
                return read_exam_progress(db, session, current_state, review_service=review_service, workspace=workspace)
            return _read_assistant_progress(
                db, session, db.papers.get_workbench_progress(session_id), review_service, preflight, papers, assignments,
                data_root=workspace.data_root or workspace.exams_root.parent,
            )
    except ScanGradingWorkspaceError:
        return ExamProgress("created", db.papers.get_workbench_progress(session_id),
                            {"question_count": 0, "item_count": 0})


def _read_assistant_progress(
    db: GradingRepositoryAccess,
    session: dict[str, Any],
    progress: dict[str, int | float],
    review_service: ReviewApplicationService,
    preflight: dict[str, Any],
    papers: list[dict[str, Any]],
    assignments: list[dict[str, Any]],
    *,
    data_root: Path,
) -> ExamProgress:
    session_id = int(session["id"])
    batch_id = preflight["scan_batch_id"]
    expected = {paper["student_id"]: paper for paper in papers}
    # Older assistant results have only a task ID. Bind them using both original pages and their student.
    current = [
        row for row in assignments
        if row["student_id"] in expected and row["front_image"]
        and row["assistant_scan_batch_id"] in (None, batch_id)
        and _same_original_pages(data_root, row, expected[row["student_id"]])
    ]
    if not any(row["assistant_task_id"] for row in current):
        return ExamProgress("created", progress, {"question_count": 0, "item_count": 0})

    result_counts = Counter(row["student_id"] for row in current)
    scored = {row["result_id"] for row in current if row["has_scores"] and result_counts[row["student_id"]] == 1}
    unresolved = preflight["pending_issue_count"] + preflight["summary"]["conflicting_papers"]
    progress.update(total_papers=preflight["summary"]["scanned_papers"], matched_papers=len(expected),
                    graded_papers=len(scored), unmatched_papers=max(unresolved, progress["unmatched_papers"]),
                    progress_percent=round(100 * len(scored) / len(expected), 2))
    context = {"scan_batch_id": batch_id, "revision": preflight["revision"], "papers": papers}
    try:
        incomplete = sum(row["result_id"] in scored for row in db.results.list_incomplete_results(session_id))
        review = dict(_read_review_summary(db, session, review_service, context,
                                           check_unscored=len(scored) == len(expected) and not incomplete))
        incomplete += review.pop("unscored_papers", 0)
    except (RubricUnreadableError, ReviewRubricConfigError):
        return ExamProgress("partial", progress, {"question_count": 0, "item_count": 0})

    if incomplete:
        progress["incomplete_papers"] = incomplete
    if (len(scored) != len(expected) or incomplete or preflight["input_changed"]
            or progress["failed_papers"] or progress["grading_papers"]):
        state = "partial"
    elif progress["unmatched_papers"] or progress["scan_issue_students"] or review["item_count"]:
        state = "review_required"
    else:
        state = "completed"
    return ExamProgress(state, progress, review)


def _same_original_pages(root: Path, saved: dict[str, Any], current: dict[str, Any]) -> bool:
    # 这里只比较原页身份。相同定位无需重复访问磁盘，旧版绝对路径仍按原规则解析。
    for field in ("front_image", "back_image"):
        left, right = saved.get(field), current.get(field)
        if left == right or (not left and not right):
            continue
        if not left or not right or resolve_original_page_path(root, left) != resolve_original_page_path(root, right):
            return False
    return True


def _read_review_summary(
    db: GradingRepositoryAccess,
    session: dict[str, Any],
    review_service: ReviewApplicationService,
    context: dict[str, Any] | None,
    *,
    check_unscored: bool = False,
) -> dict[str, int]:
    session_id = int(session["id"])
    rubric_path = resolve_stored_file_path(session.get("rubric_path"), data_root=infer_data_root(db.db_path))
    key = (str(db.db_path), session_id,
           data_version_token(db.db_path, "results") or commit_generation(db.db_path),
           _session_error_file_state(rubric_path),
           (context["scan_batch_id"], context["revision"],
            tuple(sorted(paper["student_id"] for paper in context["papers"]))) if context else None,
           check_unscored)

    def compute() -> dict[str, int]:
        if check_unscored:
            pending = review_service.list_items(session_id, session, scope="teacher_pending",
                                                manual_context=context, include_evidence=False)
            ai_review = [item for item in pending if item.score_status == "ai_review"]
            return {"question_count": len({item.question_id for item in ai_review}), "item_count": len(ai_review),
                    "unscored_papers": len({item.student_id for item in pending
                                           if item.score_status in {"ungraded", "failed"}})}
        return review_service.ai_review_summary(session_id, session, manual_context=context)

    return _REVIEW_SUMMARIES.get_or_compute(key, compute)
