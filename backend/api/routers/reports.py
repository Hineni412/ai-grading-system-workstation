from __future__ import annotations

from itertools import chain
from math import ceil
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse, StreamingResponse

from backend.api.app import ApiError
from backend.analysis_review_notes import load_session_notes
from backend.api.dependencies import (
    get_config_source_service,
    get_data_root,
    get_grading_db,
    get_job_file_service,
    get_job_manager,
    get_reports_dir,
    get_review_application_service,
    get_scan_grading_workspace,
)
from backend.api.routers.jobs import _job_response, _require_job
from backend.api.routers.sessions import _require_session
from backend.api.schemas.jobs import JobResponse
from backend.api.schemas.reports import (
    AnalysisPreflightResponse,
    AnalysisReviewNoteItem,
    AnalysisReviewNotesResponse,
    CausePatternEditRequest,
    CausePatternEditResponse,
    CauseThemeSetRequest,
    CauseThemeSetResponse,
    ClassAnalysisResponse,
    PaperReviewResponse,
    ClassAnalysisSettingsRequest,
    ClassAnalysisSettingsResponse,
    ReportExportContextResponse,
    ReportExportHistoryItem,
    ReportExportRequest,
    ReportFileDeleteResponse,
    ReportPipelineStatusResponse,
    ReportPipelineRequest,
    PersonalReportBundleRequest,
)
from backend.class_analysis import (
    CLASS_ANALYSIS_JOB_TYPE,
    ClassAnalysisStateStore,
    submit_class_analysis_generate,
)
from backend.config_workspace.sources import ConfigSourceService
from backend.file_access import (
    ControlledFileExpired,
    ControlledFileForbidden,
    ControlledFileTypeError,
)
from backend.files.service import JobFileNotFound, JobFileService, JobFileUnavailable
from backend.jobs.manager import JobManager, UnsupportedJobTypeError
from backend.report_exports import (
    ANALYSIS_REPORT_TYPES,
    submit_report_export,
)
from backend.repositories.access import GradingRepositoryAccess
from backend.review.manual_context import current_manual_context
from backend.review.service import ReviewApplicationService
from backend.scan_grading.workspace import ScanGradingWorkspace

router = APIRouter(prefix="/api", tags=["reports"])
from backend.api.routers.review_lessons import router as review_lessons_router

router.include_router(review_lessons_router)


def _parse_student_ids(value: str | None):
    if value is None:
        return None
    try:
        ids = {int(v) for v in value.split(",")}
        if not ids or len(ids) > 500 or min(ids) <= 0:
            raise ValueError
        return ids
    except ValueError as exc:
        raise ApiError(422, "invalid_student_ids", "学生编号必须是逗号分隔的正整数") from exc


@router.get("/sessions/{session_id}/personal-reports")
def get_personal_report_states(session_id: int, db=Depends(get_grading_db), reports_dir: Path = Depends(get_reports_dir)):
    from backend.personal_reports import personal_report_states
    _require_session(db.sessions, session_id)
    return personal_report_states(db, session_id, reports_dir)


@router.get("/sessions/{session_id}/personal-reports/{student_id}/html", response_class=HTMLResponse)
def get_personal_report_html(session_id: int, student_id: int,
        narrative: Literal["auto", "none"] = Query(default="auto"), review_links: bool = Query(default=False),
        db=Depends(get_grading_db), reports_dir: Path = Depends(get_reports_dir)):
    from backend.personal_reports import personal_report_html_parts, personal_report_states
    _require_session(db.sessions, session_id)
    try:
        parts = personal_report_html_parts(
            db, session_id, student_id, reports_dir,
            narrative_mode=narrative, review_links=review_links, streaming=True,
        )
        opening = next(parts)
    except ValueError as exc:
        if str(exc) not in {"personal_report_missing", "personal_report_unavailable", "personal_report_read_error"}:
            raise
        states = personal_report_states(db, session_id, reports_dir)["students"]
        reason = next((s["reason"] for s in states if s["student_id"] == student_id), "本场没有该生成绩")
        raise ApiError(409, str(exc), reason or "本场报告尚未生成", {"reason": reason}) from exc
    return StreamingResponse(chain((opening,), parts), media_type="text/html",
                             headers={"Cache-Control": "no-store"})


@router.get("/sessions/{session_id}/personal-reports/{student_id}/shots/{shot_key}")
def get_personal_report_shot(session_id: int, student_id: int, shot_key: str,
        db=Depends(get_grading_db)):
    from fastapi.responses import Response
    from backend.reporting.analysis_report_exporter import lost_question_shot_specs
    from backend.personal_reports import personal_render_context, crop_personal_report_shot
    from backend.session_analysis import infer_data_root
    from backend.file_access import resolve_controlled_file, ControlledFileExpired
    from backend.files.session_originals import originals_state
    _require_session(db.sessions, session_id)
    root = infer_data_root(db.db_path)
    if originals_state(root, session_id) in {"clearing", "cleared"}:
        raise ApiError(410, "session_originals_unavailable", "原卷已释放，无法显示作答图；分数与批语不受影响")
    context = personal_render_context(db, session_id)
    student = next((s for s in context["data"].students if s.student_id == student_id), None)
    if student is None:
        raise ApiError(404, "personal_report_shot_not_found", "没有这张作答图")
    specs = lost_question_shot_specs(db, context["data"], student,
        regions=context["regions"], data_root=root, include_full=True,
        only_parent=shot_key.split(":", 1)[0])
    spec = next((s for s in specs if s["key"] == shot_key), None)
    if spec is None:
        raise ApiError(404, "personal_report_shot_not_found", "没有这张作答图")
    try:
        from backend.files.page_archive import resolve_archived_page_path
        file = resolve_controlled_file(
            resolve_archived_page_path(root, spec["image_path"]), root=root, data_root=root,
            allowed_suffixes={".jpg", ".jpeg", ".png", ".webp", ".bmp"})
    except ControlledFileForbidden as exc:
        raise ApiError(403, "personal_report_shot_forbidden", "无法读取这张作答图") from exc
    except (ControlledFileExpired, ControlledFileTypeError) as exc:
        raise ApiError(404, "personal_report_shot_not_found", "作答图暂不可用") from exc
    try:
        payload = crop_personal_report_shot(file.path, spec["region"])
    except (OSError, ValueError) as exc:
        raise ApiError(404, "personal_report_shot_not_found", "作答图暂不可用") from exc
    if payload is None:
        raise ApiError(404, "personal_report_shot_not_found", "作答图暂不可用")
    # 清理可能发生在读取期间，读取完成后再核对一次。
    if originals_state(root, session_id) in {"clearing", "cleared"}:
        raise ApiError(410, "session_originals_unavailable", "原卷已释放")
    return Response(payload, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.get("/students/{student_id}/personal-reports")
def get_student_personal_reports(student_id: int, curriculum_volume_id: str | None = Query(default=None),
        db=Depends(get_grading_db), reports_dir: Path = Depends(get_reports_dir)):
    from backend.personal_reports import student_personal_report_exams
    return student_personal_report_exams(db, student_id, reports_dir, curriculum_volume_id)


@router.post("/personal-reports/bundles", response_model=JobResponse, status_code=202)
def submit_personal_report_bundle(request: PersonalReportBundleRequest,
        db=Depends(get_grading_db), manager=Depends(get_job_manager)):
    from backend.report_exports import _submit_lock
    for sid in request.session_ids:
        _require_session(db.sessions, sid)
    payload = request.model_dump()
    with _submit_lock:
        jobs, _ = manager.list(job_types=("personal_report_bundle",), statuses=("queued", "running"), limit=100)
        job = next((j for j in jobs if j.payload == payload), None)
        if job is None:
            job = manager.submit("personal_report_bundle", payload)
    return _job_response(job)


@router.post(
    "/sessions/{session_id}/reports/export",
    response_model=JobResponse,
    status_code=202,
)
def export_session_report(
    session_id: int,
    request: ReportExportRequest | None = None,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    file_service: JobFileService = Depends(get_job_file_service),
    reports_dir: Path = Depends(get_reports_dir),
) -> JobResponse:
    _require_session(db.sessions, session_id)
    has_results = bool(db.results.get_session_results(int(session_id)))
    has_teacher_locks = bool(
        db.reviews.list_teacher_score_locks(int(session_id))
    )
    has_saved_reports = False
    if request is not None and request.report_type in ANALYSIS_REPORT_TYPES:
        from backend.report_results import PersonalReportStore
        entries = PersonalReportStore(reports_dir).list(session_id)
        has_saved_reports = any(isinstance(entry.get('narrative'), dict) for entry in entries.values())
    if request is not None and not has_results and not has_teacher_locks and not has_saved_reports:
        raise ApiError(
            409,
            "report_results_missing",
            "The exam has no grading results to export",
        )
    try:
        if request is None:
            job = manager.submit("report_export", {"session_id": int(session_id)})
        else:
            job = submit_report_export(
                manager=manager,
                file_service=file_service,
                session_id=session_id,
                report_type=request.report_type,
                force_regenerate=request.force_regenerate,
                student_ids=request.student_ids,
                publish=request.publish,
                score_excel_options=(
                    request.excel_options.model_dump()
                    if request.excel_options is not None
                    else None
                ),
            )
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            404,
            "job_type_not_supported",
            "Job type is not supported",
            {"job_type": "report_export"},
        ) from exc
    return _job_response(job)


@router.get(
    "/sessions/{session_id}/reports/analysis-preflight",
    response_model=AnalysisPreflightResponse,
)
def get_analysis_report_preflight(
    session_id: int,
    report_type: Literal["personal_analysis_html"] = Query(...),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    reports_dir: Path = Depends(get_reports_dir),
    student_ids: str | None = Query(default=None, max_length=4000),
) -> AnalysisPreflightResponse:
    """生成前预估：目标服务/模型、实际调用次数与 token 粗估（费用取决于服务商定价）。"""
    from backend.reporting.analysis_report_exporter import build_analysis_preflight

    _require_session(db.sessions, session_id)
    payload = build_analysis_preflight(
        db,
        session_id,
        report_type,
        reports_dir=Path(reports_dir),
        student_ids=_parse_student_ids(student_ids),
    )
    return AnalysisPreflightResponse(**payload)


@router.get(
    "/sessions/{session_id}/reports/context",
    response_model=ReportExportContextResponse,
)
def get_session_report_context(
    session_id: int,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=100),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    file_service: JobFileService = Depends(get_job_file_service),
    data_root: Path = Depends(get_data_root),
) -> ReportExportContextResponse:
    from backend.files.session_originals import originals_state

    _require_session(db.sessions, session_id)
    # 生成叙述的任务没有文件。先筛选，再分页，保证数量与历史列表一致。
    jobs = []
    offset = 0
    while True:
        batch, total = manager.list(
            session_id=int(session_id), job_types=("report_export", "review_lesson_export"), limit=100, offset=offset,
        )
        jobs.extend(job for job in batch if job.payload.get("publish", True))
        offset += len(batch)
        if not batch or offset >= total:
            break
    total = len(jobs)
    jobs = jobs[(page - 1) * page_size:page * page_size]
    return ReportExportContextResponse(
        has_results=db.results.has_exportable_results(session_id),
        originals_available=originals_state(data_root, session_id) not in {"clearing", "cleared"},
        jobs=[
            ReportExportHistoryItem(
                **_job_response(job).model_dump(),
                file_status=_file_status(job, file_service),
            )
            for job in jobs
        ],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=max(1, ceil(total / page_size)),
    )


def _file_status(job, file_service: JobFileService) -> str:
    if job.status in {"queued", "running", "paused"}:
        return "pending"
    if job.status == "failed":
        return "failed"
    if job.status == "cancelled":
        return "cancelled"
    try:
        file_service.resolve(job)
    except ControlledFileExpired:
        return "expired"
    except (
        ControlledFileForbidden,
        ControlledFileTypeError,
        JobFileNotFound,
        JobFileUnavailable,
    ):
        return "unavailable"
    return "available"


@router.get(
    "/sessions/{session_id}/reports/analysis-review-notes",
    response_model=AnalysisReviewNotesResponse,
)
def get_analysis_review_notes(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    review_service: ReviewApplicationService = Depends(
        get_review_application_service
    ),
    reports_dir: Path = Depends(get_reports_dir),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> AnalysisReviewNotesResponse:
    """个人报告"建议核对"清单：教师复核（最终分锁修订号上升）后标为已核对。"""
    session = _require_session(db.sessions, session_id)
    payload = load_session_notes(Path(reports_dir), int(session_id))
    if payload is None or not payload["items"]:
        return AnalysisReviewNotesResponse(
            session_id=int(session_id),
            generated_at=payload["generated_at"] if payload is not None else None,
            items=[],
        )
    lock_revisions: dict[tuple[int, str], int] = {}
    for lock in db.reviews.list_teacher_score_locks(int(session_id)):
        key = (
            int(lock.get("student_id") or 0),
            str(lock.get("question_id") or ""),
        )
        lock_revisions[key] = max(
            lock_revisions.get(key, 0), int(lock.get("revision") or 0)
        )
    # 复核页按统一复核条目标识定位；此处回查真实条目，供"去核对"直接跳转。
    review_item_ids: dict[tuple[int, str], str] = {}
    for item in review_service.list_items(
        int(session_id),
        session,
        scope="all",
        manual_context=current_manual_context(int(session_id), workspace),
    ):
        review_item_ids.setdefault(
            (int(item.student_id), str(item.question_id)),
            item.review_item_id,
        )
    items = []
    for item in payload["items"]:
        student_id = int(item.get("student_id") or 0)
        question_id = str(item.get("question_id") or "")
        stored_revision = max(0, int(item.get("lock_revision") or 0))
        current_revision = lock_revisions.get((student_id, question_id), 0)
        items.append(
            AnalysisReviewNoteItem(
                student_id=student_id,
                student_code=item.get("student_code") or None,
                student_name=str(item.get("student_name") or ""),
                class_name=item.get("class_name") or None,
                question_id=question_id,
                display_label=str(
                    item.get("display_label") or question_id
                ),
                note=str(item.get("note") or ""),
                lock_revision=stored_revision,
                status=(
                    "confirmed"
                    if current_revision > stored_revision
                    else "pending"
                ),
                review_item_id=review_item_ids.get(
                    (student_id, question_id)
                ),
            )
        )
    return AnalysisReviewNotesResponse(
        session_id=int(session_id),
        generated_at=payload["generated_at"],
        items=items,
    )


# ---------------------------------------------------------------------------
# 班级分析内嵌页（教师版）：状态读取 / 自动生成开关 / 手动重新生成
# ---------------------------------------------------------------------------




@router.get(
    "/sessions/{session_id}/class-analysis",
    response_model=ClassAnalysisResponse,
)
def get_class_analysis(
    session_id: int,
    class_name: str | None = Query(default=None),
    view: Literal["full", "summary", "overview", "results_overview"] = Query(default="full"),
    question_id: str | None = Query(default=None),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    reports_dir: Path = Depends(get_reports_dir),
    include_step_overview: bool = True,
) -> ClassAnalysisResponse:
    from backend.reporting.analysis_report_exporter import build_class_page_data
    from backend.class_analysis import (
        apply_answer_distribution,
        apply_cause_results,
        display_cause_inputs,
    )
    from backend.session_analysis import (
        assemble_session_analysis, session_analysis_class_names, split_session_analysis_by_class,
    )

    _require_session(db.sessions, session_id)
    store = ClassAnalysisStateStore(reports_dir)
    state = store.load(session_id)
    results_overview = view == "results_overview"
    overview = view == "overview" or results_overview
    evidence_question_ids = (question_id,) if question_id is not None else None
    if view == "overview":
        saved_questions = ((state or {}).get("cause_analysis") or {}).get("questions") or {}
        # 已存成员直接按编号展示；旧输入仍补读本题及前问的作答证据。
        evidence_question_ids = tuple(sorted(
            qid for qid, saved in saved_questions.items()
            if (question_id is None or qid == question_id)
            and isinstance((saved or {}).get("result"), dict)
            and (
                not isinstance(source := (saved or {}).get("input"), dict)
                or not source.get("evidence")
                or not isinstance(source.get("evidence_students"), dict)
            )
        )) or None
    # 页面数据按当前成绩实时装配；无成绩数据时整体降级为 no_data。
    data = assemble_session_analysis(
        db, int(session_id), page_only=True,
        include_answer_evidence=not overview or (not results_overview and bool(evidence_question_ids)),
        evidence_question_ids=None if results_overview else evidence_question_ids,
    )
    from backend.session_analysis import question_bank_db_path

    cause_inputs = [] if results_overview else display_cause_inputs(
        data, state, question_ids={question_id} if question_id is not None else None,
    )
    class_names = session_analysis_class_names(data)
    # 空字符串明确表示全场合并；省略参数仍兼容原来的首班读取。
    selected_class = None if class_name == "" else (
        class_name if class_name in class_names else next(iter(class_names), None)
    )
    if selected_class is not None:
        data = split_session_analysis_by_class(data, class_names=[selected_class])[selected_class]
    has_data = bool(data.students)
    active_jobs, _total = manager.list(
        session_id=int(session_id),
        job_types=(CLASS_ANALYSIS_JOB_TYPE,),
        statuses=("queued", "running"),
        limit=1,
    )
    active_job_id = active_jobs[0].id if active_jobs else None
    if question_id is not None:
        from dataclasses import replace
        if not any(info.question_id == question_id for info in data.questions):
            raise ApiError(404, "question_not_found", "Question not found")
        data = replace(data, questions=[info for info in data.questions if info.question_id == question_id])
    page_data = build_class_page_data(
        data, compact=view != "full", include_records=not overview, include_causes=not results_overview,
    ) if has_data else None
    from backend.score_import.context import is_import_session_data_root
    from backend.session_analysis import infer_data_root

    cause_analysis = None if results_overview else apply_cause_results(
        page_data, data, cause_inputs, state,
        session_id=int(session_id),
        question_bank_path=question_bank_db_path(Path(db.db_path)),
        option_only=is_import_session_data_root(
            infer_data_root(Path(db.db_path)), int(session_id)),
        include_evidence_details=not overview,
    )
    if not overview:
        apply_answer_distribution(page_data, data, state)
    bank_path = question_bank_db_path(Path(db.db_path))
    if page_data is not None:
        from backend.error_patterns import session_primary_types
        from backend.session_analysis import parent_question_id

        primary_types = session_primary_types(bank_path, int(session_id))
        for question in page_data.get("questions") or []:
            if not isinstance(question, dict):
                continue
            question["primary_type"] = (
                None
                if question.get("question_type") == "combined"
                else primary_types.get(
                    parent_question_id(str(question.get("question_id") or ""))
                )
            )
    needs_step_overview = (include_step_overview or view != "summary" or question_id is None
                           or data.session_kind == "zhixue_import")
    if page_data is not None and bank_path is not None and not results_overview and needs_step_overview:
        from backend.step_diagnosis import build_session_step_diagnosis, apply_step_diagnosis
        step_diagnosis = build_session_step_diagnosis(
            db, int(session_id), student_ids=[student.student_id for student in data.students],
            include_patterns=True, question_bank_path=bank_path,
            use_saved_step_history=data.session_kind != "zhixue_import",
        )
        apply_step_diagnosis(
            page_data, step_diagnosis,
            student_names={student.student_id: student.student_name for student in data.students},
        )
        if data.session_kind == "zhixue_import" and question_id is not None:
            from backend.step_diagnosis import restore_imported_step_labels

            restore_imported_step_labels(
                page_data, data.rubric,
                session_id=session_id, bank_path=bank_path, question_id=question_id,
            )
    return ClassAnalysisResponse(
        status=(
            "generating"
            if active_job_id is not None
            else ("ready" if has_data else "no_data")
        ),
        auto_generate=bool(state.get("auto_generate", True)) if state else True,
        small_sample=data.small_sample if has_data else False,
        data=page_data,
        cause_analysis=cause_analysis,
        generated_at=(str(state.get('generated_at') or '') or None) if state else None,
        read_error=(state or {}).get("read_error"),
        active_job_id=active_job_id,
        class_names=class_names,
        selected_class=selected_class,
    )


@router.post(
    "/sessions/{session_id}/class-analysis/causes/edit",
    response_model=CausePatternEditResponse,
)
def edit_cause_pattern(
    session_id: int,
    request: CausePatternEditRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    reports_dir: Path = Depends(get_reports_dir),
) -> CausePatternEditResponse:
    """教师可选修改错法名称/大类：已关联题库时同步改写题库行，未关联只改本场。"""
    from backend.class_analysis import (
        CausePatternEditError,
    )
    from backend.class_analysis import (
        edit_cause_pattern as apply_cause_edit,
    )
    from backend.error_patterns import session_bank_context
    from backend.session_analysis import question_bank_db_path

    _require_session(db.sessions, session_id)
    question_bank_path = question_bank_db_path(Path(db.db_path))
    try:
        apply_cause_edit(
            ClassAnalysisStateStore(reports_dir), session_id,
            question_id=str(request.question_id), kind=str(request.kind),
            reason=str(request.reason), new_reason=str(request.new_reason),
            category=request.category,
            question_bank_path=question_bank_path,
            bank_context=session_bank_context(question_bank_path, int(session_id)),
        )
    except CausePatternEditError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc
    return CausePatternEditResponse(ok=True)


@router.get("/sessions/{session_id}/class-analysis/cause-overview")
def get_cause_overview(
    session_id: int,
    class_name: str | None = Query(default=None),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    reports_dir: Path = Depends(get_reports_dir),
) -> dict[str, object]:
    """错因分析页数据：主题分层与反复统计；只读、不调用模型。"""
    from backend.cause_themes import build_cause_overview
    from backend.session_analysis import infer_data_root

    _require_session(db.sessions, session_id)
    return build_cause_overview(
        db, int(session_id), Path(reports_dir),
        class_name if class_name else None,
        data_root=infer_data_root(Path(db.db_path)),
    )


@router.put(
    "/sessions/{session_id}/class-analysis/themes",
    response_model=CauseThemeSetResponse,
)
def put_cause_theme(
    session_id: int,
    request: CauseThemeSetRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    reports_dir: Path = Depends(get_reports_dir),
) -> CauseThemeSetResponse:
    """教师把一条错法改到指定主题；只改本场归类，不动题库。"""
    from backend.cause_themes import set_cause_theme
    from backend.class_analysis import CausePatternEditError

    _require_session(db.sessions, session_id)
    try:
        set_cause_theme(
            ClassAnalysisStateStore(reports_dir), int(session_id),
            str(request.reason), str(request.theme),
        )
    except CausePatternEditError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc
    return CauseThemeSetResponse(ok=True)


@router.get("/sessions/{session_id}/class-analysis/questions/{question_id}/preview")
def get_class_question_preview(
    session_id: int,
    question_id: str,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> dict[str, object]:
    from backend.class_analysis import class_question_preview

    _require_session(db.sessions, session_id)
    return class_question_preview(db, session_id, question_id, source_service=source_service)


@router.put(
    "/sessions/{session_id}/class-analysis/settings",
    response_model=ClassAnalysisSettingsResponse,
)
def put_class_analysis_settings(
    session_id: int,
    request: ClassAnalysisSettingsRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    reports_dir: Path = Depends(get_reports_dir),
) -> ClassAnalysisSettingsResponse:
    _require_session(db.sessions, session_id)
    store = ClassAnalysisStateStore(reports_dir)
    state = store.set_auto_generate(session_id, request.auto_generate)
    return ClassAnalysisSettingsResponse(auto_generate=bool(state["auto_generate"]))


@router.get(
    "/sessions/{session_id}/report-pipeline",
    response_model=ReportPipelineStatusResponse,
)
def get_report_pipeline_status(
    session_id: int,
    regenerate_existing: bool = Query(default=False),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    reports_dir: Path = Depends(get_reports_dir),
    review_service: ReviewApplicationService = Depends(
        get_review_application_service
    ),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> ReportPipelineStatusResponse:
    """「AI 整理」状态：配置、复核待办与错因/个人报告待补数量（手动口径预估）。"""
    from backend.report_pipeline import (
        build_report_pipeline_status,
        pending_review_count,
    )

    session = _require_session(db.sessions, session_id)
    active_jobs, _total = manager.list(
        session_id=int(session_id),
        job_types=(CLASS_ANALYSIS_JOB_TYPE,),
        statuses=("queued", "running"),
        limit=1,
    )
    return ReportPipelineStatusResponse(
        **build_report_pipeline_status(
            db=db,
            session_id=int(session_id),
            reports_dir=Path(reports_dir),
            review_pending=pending_review_count(
                db,
                int(session_id),
                session,
                workspace,
                review_service=review_service,
            ),
            active_job_id=active_jobs[0].id if active_jobs else None,
            regenerate_existing=regenerate_existing,
        )
    )


@router.post(
    "/sessions/{session_id}/report-pipeline",
    response_model=JobResponse,
    status_code=202,
)
def submit_report_pipeline(
    session_id: int,
    request: ReportPipelineRequest | None = None,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    reports_dir: Path = Depends(get_reports_dir),
) -> JobResponse:
    """手动触发「AI 整理」：补齐缺失、失败或显式需要更新的内容；复用进行中任务。"""
    _require_session(db.sessions, session_id)
    has_results = bool(db.results.get_session_results(int(session_id))) or bool(
        db.reviews.list_teacher_score_locks(int(session_id))
    )
    if not has_results:
        raise ApiError(
            409,
            "report_results_missing",
            "The exam has no grading results to organize",
        )
    # 兜底校验：未配置内容生成模型时不得静默改用阅卷模型或空跑计费。
    from backend.model_profiles.content_generation import (
        resolve_content_generation_settings,
    )

    regenerate_existing = bool(request and request.regenerate_existing)
    if resolve_content_generation_settings() is None:
        # 成绩导入考试的整理在题库错法齐全时不需要模型，可照常提交。
        from backend.reporting.analysis_report_exporter import plan_cause_calls
        from backend.score_import.context import is_import_session_data_root
        from backend.session_analysis import infer_data_root

        free_run = (
            is_import_session_data_root(
                infer_data_root(Path(db.db_path)), int(session_id))
            and plan_cause_calls(
                db, int(session_id), reports_dir=Path(reports_dir),
                retry_failed=True,
                regenerate_existing=regenerate_existing,
            )["call_count"] == 0
        )
        if not free_run:
            raise ApiError(
                422,
                "content_generation_model_not_configured",
                "Content generation model is not configured",
            )
    job = submit_class_analysis_generate(
        manager=manager,
        session_id=int(session_id),
        mode="manual",
        regenerate_existing=regenerate_existing,
    )
    return _job_response(job)


@router.delete(
    "/sessions/{session_id}/reports/{job_id}/file",
    response_model=ReportFileDeleteResponse,
)
def delete_retained_report_file(
    session_id: int,
    job_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    file_service: JobFileService = Depends(get_job_file_service),
) -> ReportFileDeleteResponse:
    """删除一份留存在本机的个人学情报告文件；幂等，重复删除返回 deleted=false。"""
    _require_session(db.sessions, session_id)
    job = _require_job(manager, job_id)
    if int(job.payload.get("session_id") or 0) != int(session_id):
        raise ApiError(
            404,
            "job_not_found",
            "Job not found",
            {"job_id": int(job_id)},
        )
    if not file_service.is_retained_report(job):
        raise ApiError(
            422,
            "report_file_not_retained",
            "Only retained personal analysis reports can be deleted",
            {"job_id": int(job_id)},
        )
    try:
        freed = file_service.delete_retained_file(job, manager.store)
    except JobFileUnavailable as exc:
        raise ApiError(
            409,
            "job_file_unavailable",
            "Job file is not available",
            {"job_id": int(job_id)},
        ) from exc
    except ControlledFileForbidden as exc:
        raise ApiError(
            403,
            "job_file_forbidden",
            "Job file is outside the allowed storage boundary",
            {"job_id": int(job_id)},
        ) from exc
    except ControlledFileTypeError as exc:
        raise ApiError(
            415,
            "job_file_type_not_supported",
            "Job file type is not supported",
            {"job_id": int(job_id)},
        ) from exc
    return ReportFileDeleteResponse(
        job_id=int(job_id),
        deleted=freed is not None,
        freed_bytes=freed or 0,
    )

@router.get("/sessions/{session_id}/paper-review", response_model=PaperReviewResponse)
def get_paper_review(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    reports_dir: Path = Depends(get_reports_dir),
) -> PaperReviewResponse:
    from backend.reporting.paper_review import build_paper_review

    _require_session(db.sessions, session_id)
    return PaperReviewResponse(**build_paper_review(db, session_id, reports_dir))
