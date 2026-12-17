from __future__ import annotations

import hashlib

from fastapi import APIRouter, Depends, Header, Response
from pydantic import TypeAdapter

from backend.api.dependencies import (
    get_grading_db,
    get_results_center_service,
    get_scan_grading_workspace,
)
from backend.api.routers.sessions import _require_session
from backend.api.schemas.results_center import ResultsCenterResponse
from backend.repositories.access import GradingRepositoryAccess
from backend.results_center.service import ResultsCenterService
from backend.review.manual_context import current_manual_snapshot
from backend.scan_grading.workspace import ScanGradingWorkspace

router = APIRouter(prefix="/api", tags=["results-center"])
_RESULTS_JSON = TypeAdapter(ResultsCenterResponse)


@router.get(
    "/sessions/{session_id}/results-center",
    response_model=ResultsCenterResponse,
)
def get_results_center(
    session_id: int,
    include_items: bool = True,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    results_service: ResultsCenterService = Depends(
        get_results_center_service
    ),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
    if_none_match: str | None = Header(None),
) -> Response:
    session = _require_session(db.sessions, session_id)
    manual_context = current_manual_snapshot(session_id, workspace)

    def render() -> bytes:
        snapshot = results_service.get_snapshot(
            session_id, session, manual_context=manual_context, include_items=include_items, cache_full=False,
        )
        validated = ResultsCenterResponse.model_validate(snapshot, from_attributes=True)
        return _RESULTS_JSON.dump_json(validated)

    content = results_service.review_service.cached_view(
        session_id, session, manual_context=manual_context,
        view=("results-center", include_items), compute=render,
    )
    # 仍走原有的版本、人工终分和文件校验。只在实际响应字节完全相同时复用浏览器内存中的对象。
    tag = '"' + hashlib.sha256(content).hexdigest() + '"'
    headers = {"Cache-Control": "private, no-store", "ETag": tag}
    if if_none_match == tag:
        return Response(status_code=304, headers=headers)
    return Response(content, media_type="application/json", headers=headers)
