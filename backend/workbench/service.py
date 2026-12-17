from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Any

from backend.exam_status import read_exam_progress
from backend.jobs.manager import JobManager
from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories
from backend.review.service import ReviewApplicationService
from backend.scan_grading.workspace import ScanGradingWorkspace
from backend.scan_grading.grading_run_store import exam_grading_states
from backend.session_analysis import infer_data_root


class WorkbenchService:
    def __init__(
        self,
        db: GradingRepositoryAccess,
        review_service: ReviewApplicationService,
        job_manager: JobManager,
    ) -> None:
        self.db = as_grading_repositories(db)
        self.review_service = review_service
        self.job_manager = job_manager

    def overview(
        self,
        session_id: int | None,
        recent_limit: int,
        *,
        workspace: ScanGradingWorkspace | None = None,
        curriculum_volume_id: str | None = None,
        reports_dir: Path | None = None,
        include_recent_jobs: bool = True,
    ) -> dict[str, Any]:
        """Aggregate existing read models without internal HTTP calls."""
        recent_sessions = []
        data_root = infer_data_root(self.db.db_path)
        sessions = self.db.sessions.list_grading_sessions()
        if curriculum_volume_id:
            sessions = [session for session in sessions
                        if session.get("curriculum_volume_id") == curriculum_volume_id
                        or session["id"] == session_id]
        recent = sessions[: int(recent_limit)]
        relevant_ids = {int(session["id"]) for session in recent}
        if session_id is not None:
            relevant_ids.add(int(session_id))
        grading_states = exam_grading_states(self.db.db_path, list(relevant_ids))
        for session in recent:
            state = grading_states.get(session["id"])
            recent_sessions.append(self._exam_summary(session, data_root, state, workspace))

        current_session = None
        progress = None
        review = None
        anomalies = None
        personal_reports = None
        recent_jobs: list[dict[str, Any]] = []
        if session_id is not None:
            session = next((row for row in sessions if row["id"] == session_id), None)
            if session is None:
                session = self.db.sessions.get_grading_session(int(session_id))
            if session is not None:
                current = next((row for row in recent_sessions
                                if row["session"]["id"] == session_id), None)
                if current is None:
                    current = self._exam_summary(session, data_root, grading_states.get(session_id), workspace)
                current_session = current["session"]
                progress = current["progress"]
                review = current["review"]
                anomalies = {
                    "unmatched_papers": progress["unmatched_papers"],
                    "scan_issue_students": progress["scan_issue_students"],
                    "failed_papers": len(self.db.papers.list_failed_papers(int(session_id))),
                }
                if include_recent_jobs:
                    jobs, _total = self.job_manager.list(
                        session_id=int(session_id),
                        limit=5,
                    )
                    recent_jobs = [_job_summary(job) for job in jobs]
                if reports_dir is not None:
                    from backend.personal_reports import personal_report_summary
                    try:
                        personal_reports = personal_report_summary(self.db, int(session_id), reports_dir)
                    except (OSError, sqlite3.Error, ValueError, TypeError, KeyError):
                        # An unavailable report source must not hide exam progress.
                        personal_reports = None

        return {
            "current_session": current_session,
            "progress": progress,
            "review": review,
            "anomalies": anomalies,
            "personal_reports": personal_reports,
            "recent_jobs": recent_jobs,
            "recent_sessions": recent_sessions,
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }

    def _exam_summary(
        self, session: dict[str, Any], data_root: Path, grading_state: str | None,
        workspace: ScanGradingWorkspace | None,
    ) -> dict[str, Any]:
        summary = _session_summary(session, data_root, grading_state)
        exam = read_exam_progress(
            self.db, session, summary["grading_state"],
            review_service=self.review_service, workspace=workspace if summary["kind"] == "scan" else None,
        )
        summary["grading_state"] = exam.grading_state
        return {
            "session": summary,
            "progress": exam.progress,
            "review": exam.review,
        }

    def list_anomalies(self, session_id: int) -> list[dict[str, Any]]:
        """Return stable anomaly rows."""
        items: list[dict[str, Any]] = []
        for row in self.db.papers.list_session_anomalies(int(session_id)):
            items.append(dict(row))
        return items


def _session_summary(
    row: dict[str, Any], data_root: Path | None = None, grading_state: str | None = None,
) -> dict[str, Any]:
    kind = "scan"
    exam_date = None
    if data_root is not None:
        from backend.score_import.context import read_import_context

        context = read_import_context(Path(data_root) / "templates", int(row["id"]))
        if context is not None:
            kind = str(context.get("kind") or "zhixue_import")
            exam_date = str(context.get("exam_date") or "").strip() or None
    return {
        "id": int(row["id"]),
        "name": str(row["session_name"]),
        "status": str(row["status"]),
        "has_results": bool(row["has_results"]) if "has_results" in row else None,
        "grading_state": grading_state if kind == "scan" else None,
        "curriculum_volume_id": row.get("curriculum_volume_id"),
        "is_deleted": bool(int(row.get("is_deleted") or 0)),
        "deleted_at": row.get("deleted_at"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "kind": kind,
        "exam_date": exam_date,
    }


def _job_summary(job: Any) -> dict[str, Any]:
    detail = str(job.detail or "")
    return {
        "id": int(job.id),
        "job_type": str(job.job_type),
        "status": str(job.status),
        "progress": float(job.progress),
        "stage": str(job.stage),
        "detail": str(detail),
        "created_at": str(job.created_at),
        "started_at": job.started_at,
        "updated_at": str(job.updated_at),
        "finished_at": job.finished_at,
    }
