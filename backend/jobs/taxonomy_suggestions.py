from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from question_bank.services.taxonomy_review_suggestions import (
    TaxonomySuggestionService,
)

from .manager import JobCancellationRequested, JobContext
from .suggestion_progress import progress_detail, report_progress, suggestion_run_id, suggestion_summary

_JOB_STAGE = "生成归并建议"
# Bounded worker pool for suggestion batches; only the model call overlaps,
# state writes stay serialized inside the service.
_SUGGESTION_BATCH_CONCURRENCY = 3


def run_taxonomy_suggestion_job(
    *,
    context: JobContext,
    suggestion_state_path: Path,
    taxonomy_governance: Any,
    question_loader: Callable[
        [Sequence[int]],
        Sequence[Mapping[str, Any]],
    ],
    ai_service_factory: Callable[[], Any],
    data_root: Path,
    batch_size: int = 8,
    concurrency: int = _SUGGESTION_BATCH_CONCURRENCY,
) -> dict[str, object]:
    run_id = suggestion_run_id(context.payload)
    operation = str(context.payload.get("operation") or "").strip()
    if operation not in {"process", "retry"}:
        raise ValueError("taxonomy suggestion operation is invalid")

    context.report(0.02, _JOB_STAGE, "正在准备待审词和相关题目。")
    service = TaxonomySuggestionService(
        state_path=Path(suggestion_state_path),
        governance=taxonomy_governance,
        question_loader=question_loader,
        data_root=data_root,
    )
    gateway = _LazySuggestionGateway(ai_service_factory, service.archive)
    options = dict(
        batch_size=batch_size,
        concurrency=concurrency,
        progress_callback=lambda snapshot: report_progress(context, _JOB_STAGE, snapshot),
        cancel_requested=context.is_cancel_requested,
    )
    if operation == "retry":
        result = service.retry_failed(run_id, gateway, proposal_ids=context.payload.get("proposal_ids"), **options)
    else:
        result = service.process_run(run_id, gateway, **options)
    summary = suggestion_summary(result, operation, "taxonomy suggestion")
    try:
        summary["taxonomy_revision"] = max(0, int(result.get("taxonomy_revision") or 0))
    except (TypeError, ValueError):
        summary["taxonomy_revision"] = 0
    if context.is_cancel_requested():
        raise JobCancellationRequested(f"job {context.job_id} cancellation requested", result=summary)
    context.report(
        1.0,
        _JOB_STAGE,
        progress_detail(summary["progress"]),
    )
    return summary


class _LazySuggestionGateway:
    def __init__(self, factory: Callable[[], Any], archive) -> None:
        self._factory = factory
        self._service: Any | None = None
        self._lock = threading.Lock()
        self._archive = archive

    def suggest_taxonomy_reviews(
        self,
        batch: Sequence[Mapping[str, Any]],
        *,
        operation_id: str,
        request_id: str,
        should_stop: Callable[[], bool],
        before_send: Callable[[], None],
    ) -> Sequence[Mapping[str, Any]]:
        service = self._service
        if service is None:
            with self._lock:
                if self._service is None:
                    self._service = self._factory()
                service = self._service
        suggest = getattr(service, "suggest_taxonomy_reviews", None)
        if not callable(suggest):
            raise RuntimeError(
                "taxonomy suggestion model service is unavailable"
            )
        return suggest(batch, archive=self._archive, operation_id=operation_id,
                       request_id=request_id, should_stop=should_stop, before_send=before_send)
