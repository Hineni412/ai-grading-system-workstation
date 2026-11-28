from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories
from backend.scan_grading.grading_service import GradingService
from backend.scan_grading.grading_run_store import grading_run_outcome
from path_manager import resolve_stored_file_path


class GradingServiceFactory(Protocol):
    def __call__(
        self,
        db_manager: GradingRepositoryAccess,
        llm_client: Any,
        question_bank_db_path: Path | None = None,
    ) -> GradingService:
        ...


class GradingProgressReporter(Protocol):
    def __call__(
        self, progress: float, stage: str, detail: str, /, *,
        result: dict[str, Any] | None = None,
    ) -> None:
        ...


def run_grading_job(
    *,
    db: GradingRepositoryAccess,
    session_id: int,
    exams_dir: Path,
    session_work_dir: Path,
    data_root: Path,
    question_bank_db_path: Path | None,
    llm_client_factory: Callable[[], Any],
    service_factory: GradingServiceFactory = GradingService,
    report: GradingProgressReporter | None = None,
    grading_mode: str = "ai",
    scan_batch_id: str | None = None,
    failed_only: bool = False,
    enhance_images: bool = False,
    max_workers: int | None = None,
    requests_per_minute: int | None = None,
    resume_run_id: int | None = None,
    supplement_only: bool = False,
    supplement_run_id: int | None = None,
    raise_if_cancelled: Callable[[], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, object]:
    db = as_grading_repositories(db)
    session_id = int(session_id)
    _check_cancelled(raise_if_cancelled)
    session = db.sessions.get_grading_session(session_id)
    if session is None:
        raise ValueError(f"session not found: {session_id}")

    session_work_dir = Path(session_work_dir)
    analysis_path = session_work_dir / "scan_analysis_latest.json"
    needs_preflight = not failed_only and resume_run_id is None
    scan_analysis = _read_required_json(analysis_path) if needs_preflight else None
    manual_decisions = _read_current_manual_decisions(session_work_dir, analysis_path) if needs_preflight else None

    service = service_factory(db, llm_client_factory(), question_bank_db_path=question_bank_db_path)
    summary = {
        "graded": 0,
        "failed": 0,
        "skipped": 0,
        "conflicts": 0,
        "scan_issues": 0,
        "unmatched": 0,
        "review": 0,
    }
    state = "running"
    last_event: dict[str, Any] = {}
    phase_progress: dict[str, Any] | None = None
    _report(report, 0.03, "grading_starting", "正在建立本次批改队列")

    for event in service.run_session_grading(
        session_id=session_id,
        exams_dir=Path(exams_dir),
        rubric_path=resolve_stored_file_path(session.get("rubric_path"), data_root=Path(data_root)),
        answer_key_path=resolve_stored_file_path(session.get("answer_key_path"), data_root=Path(data_root)),
        ocr_model=_model_for_client(service, "ocr_model"),
        grading_model=_model_for_client(service, "grading_model"),
        scan_analysis=scan_analysis,
        manual_decisions=manual_decisions,
        enhance_images=bool(enhance_images),
        max_workers=max_workers,
        requests_per_minute=requests_per_minute,
        grading_mode=_normalize_grading_mode(grading_mode),
        scan_batch_id=(
            str(scan_batch_id).strip()
            if scan_batch_id is not None and str(scan_batch_id).strip()
            else None
        ),
        failed_only=bool(failed_only),
        resume_run_id=resume_run_id,
        supplement_only=bool(supplement_only),
        supplement_run_id=supplement_run_id,
        should_cancel=should_cancel,
        data_root=Path(data_root),
    ):
        event_type = str(event.get("event") or "")
        last_event = dict(event)
        if event_type == "graded":
            summary["graded"] += 1
            summary["review"] += bool(event.get("needs_human_review"))
            _report_saving_progress(report, event)
        elif event_type == "grading_failed":
            summary["failed"] += 1
            _report_saving_progress(report, event)
        elif event_type == "grading_progress":
            if phase_progress is None:
                phase_progress = {"run_id": event["run_id"]}
            phase_progress[event["phase"]] = {"processed": event["processed"], "total": event["total"]}
            if report is not None:
                report(
                    event["progress"], event["stage"], event["message"],
                    result={"phase_progress": phase_progress},
                )
        elif event_type == "paper_skipped":
            summary["skipped"] += 1
        elif event_type == "paper_conflict":
            summary["conflicts"] += 1
        elif event_type == "scan_issue":
            summary["scan_issues"] += 1
        elif event_type == "paper_unmatched":
            summary["unmatched"] += 1
        elif event_type == "session_paused":
            state = "paused"
            _report(report, 1.0, "grading_paused", "本次批改已安全暂停")
        elif event_type == "session_completed":
            state = "completed"
            _report(report, 1.0, "grading_completed", "本次批改处理已结束")
        elif event_type == "session_cancelled":
            state = "cancelled"
            _report(report, 1.0, "grading_cancelled", "本次批改已取消")
        elif event_type == "batch_grading_config":
            total = int(event.get("total") or 0)
            _report(
                report,
                0.08,
                "grading_queue_ready",
                f"批改队列已建立，共 {total} 份答卷",
            )

    if state == "running":
        state = "finished"
        _report(report, 1.0, "grading_finished", "本次批改处理已结束")

    counts = last_event.get("run_counts")
    progress = last_event.get("progress") or {}
    if isinstance(counts, dict):
        summary["pending"] = int(counts["pending"])
    summary["incomplete"] = int(last_event.get("incomplete_result_count") or 0)
    remaining = {
        "failed": max(
            summary["failed"],
            int(progress.get("failed_papers") or 0),
            int(counts["failed"]) if isinstance(counts, dict) else 0,
        ),
        "conflicts": max(summary["conflicts"], int(counts["conflict"]) if isinstance(counts, dict) else 0),
        "scan_issues": max(summary["scan_issues"], int(progress.get("scan_issue_students") or 0)),
        "unmatched": max(summary["unmatched"], int(progress.get("unmatched_papers") or 0)),
        "review": int(progress.get("needs_human_review") or 0),
        "incomplete": summary["incomplete"],
    }

    return {
        "session_id": session_id,
        "state": state,
        "outcome": grading_run_outcome(state, remaining) or ("complete" if state == "completed" else None),
        "summary": summary,
        "remaining": remaining,
        "last_event": last_event,
        "phase_progress": phase_progress,
        # 账本（附加层）写入失败不影响成绩；这里把警告透传给任务结果。
        "run_record_write_failed": bool(
            last_event.get("run_record_write_failed")
        ),
    }


def _read_required_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise ValueError(f"{path.name} is required before grading")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return payload


def _read_optional_json_list(path: Path) -> list[dict[str, Any]] | None:
    if not path.exists():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"{path.name} must contain a JSON list")
    return [dict(item) for item in payload if isinstance(item, dict)]


def _normalize_grading_mode(value: str) -> str:
    normalized = str(value or "").strip()
    if normalized in {"hybrid_batch", "full_paper"}:
        raise ValueError(
            "旧批改方式已停用，请用 AI 批改重新开始未完成的部分"
        )
    return "ai"


def _model_for_client(service: Any, attr_name: str) -> str | None:
    llm_client = getattr(service, "llm_client", None)
    settings = getattr(llm_client, "settings", None)
    value = getattr(settings, attr_name, None)
    return str(value) if value else None


def _report(
    report: Callable[[float, str, str], None] | None,
    progress: float,
    stage: str,
    detail: str,
) -> None:
    if report is not None:
        report(progress, stage, detail)


def _report_from_event(
    report: Callable[[float, str, str], None] | None,
    event: dict[str, Any],
    stage: str,
    detail: str,
) -> None:
    current = int(event.get("current") or 0)
    total = int(event.get("total") or 0)
    if total > 0:
        progress = max(0.08, min(0.98, current / total))
    else:
        progress = 0.5
    _report(report, progress, stage, detail)


def _report_saving_progress(
    report: Callable[[float, str, str], None] | None,
    event: dict[str, Any],
) -> None:
    current = int(event.get("current") or 0)
    total = int(event.get("total") or 0)
    ratio = current / total if total > 0 else 0.5
    progress = min(0.99, 0.88 + 0.11 * max(0.0, min(1.0, ratio)))
    _report(
        report,
        progress,
        "grading_saving",
        (
            f"正在保存成绩，已处理 {current}/{total} 份答卷"
            if total > 0
            else "正在保存批改成绩"
        ),
    )


def _check_cancelled(callback: Callable[[], None] | None) -> None:
    if callback is not None:
        callback()


def _read_current_manual_decisions(session_work_dir: Path, analysis_path: Path) -> list[dict[str, Any]] | None:
    state_path = session_work_dir / "scan_decisions_state.json"
    if state_path.exists():
        if not analysis_path.exists():
            return None
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            identity = hashlib.sha256(analysis_path.read_bytes()).hexdigest()
            decisions = state.get("internal_decisions") if isinstance(state, dict) else None
            if (
                isinstance(state, dict)
                and state.get("analysis_identity") == identity
                and isinstance(decisions, list)
            ):
                return [dict(item) for item in decisions if isinstance(item, dict)]
        except (OSError, ValueError):
            return None
        return None
    return _read_optional_json_list(session_work_dir / "scan_manual_decisions_latest.json")
