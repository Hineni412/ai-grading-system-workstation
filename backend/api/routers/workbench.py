from __future__ import annotations

from typing import Literal
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Response

from backend.api.dependencies import (
    get_grading_db,
    get_reports_dir,
    get_scan_grading_workspace,
    get_workbench_service,
)
from backend.api.routers.sessions import _require_active_session, _require_session
from backend.api.schemas.workbench import (
    SessionAnomalyListResponse,
    SessionAnomalyResponse,
    WorkbenchOverviewResponse,
)
from backend.repositories.access import GradingRepositoryAccess
from backend.scan_grading.workspace import ScanGradingWorkspace
from backend.workbench.service import WorkbenchService

router = APIRouter(prefix="/api", tags=["workbench"])


@router.get("/sessions/{session_id}/workbench-findings")
def get_workbench_findings(
    session_id: int,
    response: Response,
    follow_up: bool = False,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    reports_dir: Path = Depends(get_reports_dir),
) -> dict[str, object]:
    """首页仅取这一场已保存的失分证据，不逐场展开历史。"""
    from backend.overview_findings import session_findings
    from backend.session_analysis import infer_data_root, question_bank_db_path
    from backend.workbench.follow_up import training_follow_up

    response.headers["Cache-Control"] = "no-store"
    exam = _require_active_session(db.sessions, session_id)
    path = Path(db.db_path)
    result, resolver = session_findings(db, session_id, reports_dir, None, data_root=infer_data_root(path))
    follow = training_follow_up(exam, result["facts"], question_bank_db_path(path), resolver) if follow_up else []
    return {**result, "history": [], "follow_up": follow}


@router.get("/workbench/overview", response_model=WorkbenchOverviewResponse)
def get_workbench_overview(
    session_id: int | None = Query(None, gt=0),
    recent_limit: int = Query(5, ge=1, le=20),
    curriculum_volume_id: str | None = Query(None),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    service: WorkbenchService = Depends(get_workbench_service),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
    reports_dir: Path = Depends(get_reports_dir),
) -> WorkbenchOverviewResponse:
    if session_id is not None:
        _require_session(db.sessions, session_id)
    return WorkbenchOverviewResponse(
        **service.overview(session_id, recent_limit, workspace=workspace,
                           curriculum_volume_id=curriculum_volume_id, reports_dir=reports_dir)
    )


@router.get(
    "/sessions/{session_id}/anomalies",
    response_model=SessionAnomalyListResponse,
)
def list_session_anomalies(
    session_id: int,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    anomaly_type: Literal[
        "unmatched_paper",
        "scan_issue",
        "grading_failed",
    ]
    | None = None,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    service: WorkbenchService = Depends(get_workbench_service),
) -> SessionAnomalyListResponse:
    _require_session(db.sessions, session_id)
    rows = service.list_anomalies(session_id)
    if anomaly_type is not None:
        rows = [row for row in rows if row["anomaly_type"] == anomaly_type]
    total = len(rows)
    offset = (page - 1) * page_size
    items = [
        SessionAnomalyResponse(**row)
        for row in rows[offset : offset + page_size]
    ]
    return SessionAnomalyListResponse(
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )
