from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from question_bank.services.skill_candidates import SkillCandidateService

from .manager import JobContext
from .suggestion_progress import progress_detail, report_progress, suggestion_run_id, suggestion_summary

_JOB_STAGE = "整理技能候选"
# Bounded worker pool for chapter batches; only the model call overlaps,
# state writes stay serialized inside the service.
_BATCH_CONCURRENCY = 3


def run_skill_candidate_job(
    *,
    context: JobContext,
    candidate_state_path: Path,
    question_bank_db_path: Path,
    read_service: Any,
    ai_service_factory: Callable[[], Any],
    concurrency: int = _BATCH_CONCURRENCY,
) -> dict[str, object]:
    run_id = suggestion_run_id(context.payload)
    operation = str(context.payload.get("operation") or "").strip()
    if operation not in {"process", "retry"}:
        raise ValueError("skill candidate operation is invalid")

    context.raise_if_cancelled()
    context.report(0.02, _JOB_STAGE, "正在准备技能缺口判定点。")
    service = SkillCandidateService(
        state_path=Path(candidate_state_path),
        db_path=Path(question_bank_db_path),
        read_service=read_service,
    )
    gateway = _LazyCandidateGateway(ai_service_factory)
    execute = (
        service.process_run
        if operation == "process"
        else service.retry_failed
    )
    result = execute(
        run_id,
        gateway,
        concurrency=concurrency,
        progress_callback=lambda snapshot: report_progress(context, _JOB_STAGE, snapshot),
        cancel_requested=context.is_cancel_requested,
    )
    summary = suggestion_summary(result, operation, "skill candidate")
    summary["curriculum_volume_id"] = str(result.get("curriculum_volume_id") or "")
    if context.is_cancel_requested():
        context.raise_if_cancelled()
    context.report(
        1.0,
        _JOB_STAGE,
        progress_detail(summary["progress"]),
    )
    return summary


class _LazyCandidateGateway:
    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._service: Any | None = None
        self._lock = threading.Lock()

    def suggest_skill_candidates(
        self, payload: Mapping[str, Any]
    ) -> Mapping[str, Any]:
        service = self._service
        if service is None:
            with self._lock:
                if self._service is None:
                    self._service = self._factory()
                service = self._service
        suggest = getattr(service, "suggest_skill_candidates", None)
        if not callable(suggest):
            raise RuntimeError(
                "skill candidate model service is unavailable"
            )
        return suggest(payload)
