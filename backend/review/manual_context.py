from __future__ import annotations

import json
from typing import Any

from backend.grading_workflow import preflight_match_status
from backend.scan_grading.workspace import (
    ScanGradingWorkspace,
    ScanGradingWorkspaceError,
)


def current_manual_context(
    session_id: int,
    workspace: ScanGradingWorkspace,
    *,
    read_only: bool = False,
) -> dict[str, Any] | None:
    """Return the frozen scan batch context shared by all review surfaces.

    Every review-style read (review queue, workbench overview) must use the
    same context so teacher score locks and batch scoping are honored
    consistently.
    """
    snapshot = current_manual_snapshot(session_id, workspace, read_only=read_only)
    return json.loads(snapshot) if snapshot is not None else None


def current_manual_snapshot(
    session_id: int, workspace: ScanGradingWorkspace, *, read_only: bool = False,
) -> bytes | None:
    """Keep the validated roster immutable until a read actually needs its papers."""
    try:
        # Preflight already checks that the current batch is frozen and that
        # its analysis belongs to that batch. Avoid loading grading jobs/runs.
        return workspace.get_preflight(session_id, read_only=read_only, project=_review_context)
    except ScanGradingWorkspaceError:
        return None


def _review_context(preflight: dict[str, Any]) -> bytes:
    context = {
        "scan_batch_id": str(preflight["scan_batch_id"]),
        "revision": int(preflight["revision"]),
        "papers": preflight_match_status(preflight)["papers"],
    }
    return json.dumps(context, separators=(",", ":")).encode("utf-8")
