from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.repositories.access import GradingRepositoryAccess
from backend.repositories.results import RubricUnreadableError
from backend.review.manual_context import current_manual_context
from backend.review.service import ReviewApplicationService
from backend.scan_grading.workspace import ScanGradingWorkspace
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


def read_exam_progress(
    db: GradingRepositoryAccess,
    session: dict[str, Any],
    grading_state: str | None,
    *,
    review_service: ReviewApplicationService,
    workspace: ScanGradingWorkspace | None,
) -> ExamProgress:
    session_id = int(session["id"])
    progress = db.papers.get_workbench_progress(session_id)
    review = _read_review_summary(db, session, review_service, workspace)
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


def _read_review_summary(
    db: GradingRepositoryAccess,
    session: dict[str, Any],
    review_service: ReviewApplicationService,
    workspace: ScanGradingWorkspace | None,
) -> dict[str, int]:
    session_id = int(session["id"])
    context = current_manual_context(session_id, workspace, read_only=True) if workspace is not None else None
    rubric_path = resolve_stored_file_path(session.get("rubric_path"), data_root=infer_data_root(db.db_path))
    key = (str(db.db_path), session_id,
           data_version_token(db.db_path, "results") or commit_generation(db.db_path),
           _session_error_file_state(rubric_path),
           (context.get("scan_batch_id"), context.get("revision")) if context else None)

    def compute() -> dict[str, int]:
        return review_service.ai_review_summary(session_id, session, manual_context=context)

    return _REVIEW_SUMMARIES.get_or_compute(key, compute)
