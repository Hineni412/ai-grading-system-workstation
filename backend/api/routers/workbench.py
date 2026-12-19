from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import JSONResponse

from backend.api.app import ApiError
from backend.api.exam_pages import ExamPageRoute
from backend.api.dependencies import (
    get_grading_db,
    get_question_bank_read_service,
    get_reports_dir,
    get_results_center_service,
    get_scan_grading_workspace,
    get_templates_dir,
    get_training_assessment_module,
    get_workbench_service,
)
from backend.api.routers.results_center import get_results_center
from backend.api.routers.sessions import (
    _require_active_session, _require_session, _session_index, session_question_bank_status,
)
from backend.api.routers.templates import get_region_readiness
from backend.api.routers.training import training_paper_list
from backend.api.schemas.workbench import (
    SessionAnomalyListResponse,
    SessionAnomalyResponse,
    WorkbenchOverviewResponse,
)
from backend.repositories.access import GradingRepositoryAccess
from backend.results_center.service import ResultsCenterService
from backend.scan_grading.workspace import ScanGradingWorkspace
from backend.training_assessment import TrainingAssessmentModule
from backend.workbench.service import WorkbenchService
from question_bank.services.question_read_service import QuestionBankReadService

router = APIRouter(prefix="/api", tags=["workbench"], route_class=ExamPageRoute)


@router.get("/workbench/initial")
def initial_workbench(
    session_id: int = Query(gt=0),
    curriculum_volume_id: str | None = Query(None),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    service: WorkbenchService = Depends(get_workbench_service),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
    reports_dir: Path = Depends(get_reports_dir),
    templates_dir: Path = Depends(get_templates_dir),
    bank: QuestionBankReadService = Depends(get_question_bank_read_service),
    training: TrainingAssessmentModule = Depends(get_training_assessment_module),
    results: ResultsCenterService = Depends(get_results_center_service),
    landing: bool = False,
) -> Response:
    """首屏复用本次概览已核对的考试进度。各读模型仍按自身版本和教师最终分规则生成。"""
    with db.reuse_reads():
        return _initial_workbench(session_id, curriculum_volume_id, db, service, workspace, reports_dir,
                                  templates_dir, bank, training, results, landing)


def _initial_workbench(
    session_id: int, curriculum_volume_id: str | None, db: GradingRepositoryAccess,
    service: WorkbenchService, workspace: ScanGradingWorkspace, reports_dir: Path, templates_dir: Path,
    bank: QuestionBankReadService, training: TrainingAssessmentModule, results: ResultsCenterService, landing: bool,
) -> Response:
    _require_active_session(db.sessions, session_id)
    # 首屏任务栏单独订阅活动任务，不需要再次展开这场考试的历史任务。
    home = WorkbenchOverviewResponse(**service.overview(
        session_id, 5, workspace=workspace, curriculum_volume_id=curriculum_volume_id,
        reports_dir=reports_dir, include_recent_jobs=not landing,
    ))
    exam = home.current_session
    if exam is None or exam.is_deleted or (curriculum_volume_id and exam.curriculum_volume_id != curriculum_volume_id):
        raise ApiError(409, "workbench_scope_changed", "所选考试或学期已变化。")
    checked = {row.session.id: row.session for row in home.recent_sessions}
    checked[exam.id] = exam
    sessions = _session_index(False, db.sessions, templates_dir, db, service.review_service, workspace, checked)
    if exam not in sessions.items:
        raise ApiError(409, "workbench_session_changed", "所选考试已变化。")
    body = {
        "sessions": sessions.model_dump(mode="json"),
        "overview": home.model_dump(mode="json"),
        "analysis": session_question_bank_status(session_id, db.sessions, bank, False).model_dump(
            mode="json", exclude_none=True,
        ),
    }
    body["readiness"] = get_region_readiness(session_id, db).model_dump(mode="json")
    # 训练待办由独立面板读取，不能让历史卷的文件扫描拖住当前考试或阻断看成绩。
    if not landing:
        body["training"] = training_paper_list(0, training).model_dump(mode="json")
    # 首页先显示考试和待办。逐题成绩和讲评由各自的面板读取，任一失败也能进入工作台。
    scores = None
    if (not landing and exam.has_results is not False and home.review and not home.review.item_count
            and (exam.kind == "zhixue_import" or exam.grading_state in ("completed", "finished"))):
        scores = get_results_center(session_id, db=db, results_service=results, workspace=workspace)
        if exam.kind == "scan":
            body["findings"] = get_workbench_findings(session_id, Response(), False, db, reports_dir)
    # 两部分都是已校验并序列化的 JSON。直接封装，避免大班逐题明细解码后再编码。
    home_json = JSONResponse(body).body
    content = b''.join((b'{"home":', home_json, b',"results":', scores.body if scores else b'null', b'}'))
    headers = {"Cache-Control": "no-store"}
    if scores and "etag" in scores.headers:
        headers["X-Results-ETag"] = scores.headers["etag"]
    return Response(content, media_type="application/json", headers=headers)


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
    landing: bool = False,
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
                           curriculum_volume_id=curriculum_volume_id, reports_dir=reports_dir,
                           include_recent_jobs=not landing)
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
