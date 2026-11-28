"""Progress and result fields exposed by question-bank suggestion jobs."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from .manager import JobContext


_RUN_ID = re.compile(r"^[0-9a-f]{32}$")
_TERMINAL_RUN_STATUSES = frozenset({"completed", "partial", "failed", "cancelled", "stale"})


def suggestion_run_id(payload: Mapping[str, Any]) -> str:
    run_id = str(payload.get("run_id") or "").strip().casefold()
    if _RUN_ID.fullmatch(run_id) is None:
        raise ValueError("run_id must contain 32 hexadecimal characters")
    return run_id


def _counts(snapshot: Mapping[str, Any]) -> dict[str, int]:
    raw = snapshot.get("progress")
    progress = raw if isinstance(raw, Mapping) else {}

    def count(key: str) -> int:
        try:
            return max(0, int(progress.get(key) or 0))
        except (TypeError, ValueError):
            return 0

    total = count("total")
    pending = count("pending")
    return {
        "total": total,
        "processed": count("processed") if "processed" in progress else max(0, total - pending),
        "completed": count("completed"),
        "failed": count("failed"),
        "pending": pending,
        "cancelled": count("cancelled"),
    }


def progress_detail(counts: Mapping[str, int]) -> str:
    return (
        f"已处理 {counts['processed']}，已生成建议 {counts['completed']}，"
        f"失败 {counts['failed']}，待处理 {counts['pending']}，已取消 {counts['cancelled']}。"
    )


def report_progress(context: JobContext, stage: str, snapshot: Mapping[str, Any]) -> None:
    counts = _counts(snapshot)
    fraction = 0.05 + (0.9 * counts["processed"] / max(1, counts["total"]))
    context.report(min(0.95, fraction), stage, progress_detail(counts))


def suggestion_summary(result: Mapping[str, Any], operation: str, job_name: str) -> dict[str, Any]:
    run_id = str(result.get("run_id") or "").strip().casefold()
    status = str(result.get("status") or "").strip()
    if _RUN_ID.fullmatch(run_id) is None:
        raise RuntimeError(f"{job_name} result has an invalid run id")
    if status not in _TERMINAL_RUN_STATUSES:
        raise RuntimeError(f"{job_name} run did not reach a terminal state")
    counts = _counts(result)
    return {
        "run_id": run_id,
        "operation": operation,
        "outcome": status,
        "status": status,
        "progress": counts,
        "stale": bool(result.get("stale")),
        **{f"{key}_count": value for key, value in counts.items()},
        "retryable": bool(result.get("retryable")),
    }
