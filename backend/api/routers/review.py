from __future__ import annotations

import logging
import threading
from dataclasses import asdict
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query

from backend.api.app import ApiError
from backend.api.dependencies import (
    get_grading_db,
    get_job_manager,
    get_reports_dir,
    get_review_application_service,
    get_scan_grading_workspace,
    get_data_root, get_templates_dir, get_upload_config_dir,
)
from backend.api.routers.sessions import _require_session
from backend.api.schemas.media import ReviewMediaLinksResponse
from backend.api.schemas.review import (
    ReviewConfirmRequest,
    ReviewConfirmResponse,
    ReviewItemListResponse,
    ReviewItemResponse,
    ReviewQuestionListResponse,
    ReviewQuestionSummary,
)
from backend.api.schemas.review_rubric import ReviewRubricSectionResponse
from backend.name_pinyin import student_name_initials, student_name_pinyin
from backend.repositories.access import GradingRepositoryAccess
from backend.review.manual_context import current_manual_context
from backend.review.rubric import (
    ReviewRubricConfigError,
    ReviewRubricQuestionConflictError,
    load_review_rubric_section,
)
from backend.review.service import (
    ReviewApplicationService,
    ReviewConfirmationInput,
    ReviewDetailNotFoundError,
    ReviewRevisionConflictError,
    ReviewValidationError,
)
from backend.scan_grading.workspace import ScanGradingWorkspace
from backend.files.session_originals import originals_state

router = APIRouter(prefix="/api", tags=["review"])


from backend.api.schemas.score_import import ImportDiagnosisConfirmation


@router.post('/sessions/{session_id}/review/diagnoses/confirm')
def confirm_import_answer_diagnoses(session_id: int, request: ImportDiagnosisConfirmation,
        db=Depends(get_grading_db), templates_dir=Depends(get_templates_dir),
        data_root=Depends(get_data_root), upload_config_dir=Depends(get_upload_config_dir)):
    from backend.api.routers.score_import import _require_import_session
    from backend.score_import.diagnosis_repository import ImportDiagnosisRepository, DiagnosisConflict
    from backend.score_import.diagnosis import load_exam, validate_solution, CHOICE_TYPES, FILL_TYPES
    _require_import_session(db, templates_dir, session_id)
    repository = ImportDiagnosisRepository(db.db_path)
    rubric, _, _ = load_exam(db, session_id, data_root, upload_config_dir)
    questions = {q['question_id']: q for q in rubric.get('questions', [])}
    try:
        if request.items and request.checks:
            raise ValueError('请先保存作答判定，再确认更新后的题组差异')
        validated = []
        for item in request.items:
            sid, qid = int(item['student_id']), str(item['question_id'])
            row = next((r for r in repository.list(session_id, student_id=sid, limit=200)['items'] if r['question_id'] == qid), None)
            if row is None:
                raise ValueError('诊断记录不存在')
            value = dict(item['diagnosis'])
            if row['question_type'] in CHOICE_TYPES | FILL_TYPES:
                correct = value.get('is_correct')
                if correct is not None and not isinstance(correct, bool):
                    raise ValueError('作答判定必须为正确、错误或未知')
                value = {'recognized_answer': str(value.get('recognized_answer', '')),
                    'answer_state': value.get('answer_state', 'clear'), 'is_correct': correct,
                    'is_wrong': correct is False, 'needs_review': False, 'points': [],
                    'evidence': str(value.get('evidence', '教师核对原卷'))}
                if row['question_type'] in FILL_TYPES:
                    value['check_score'] = None if correct is None else float(questions[qid].get('max_score') or 3) if correct else 0.0
            else:
                value = validate_solution(value, {'criteria': row['criteria'], 'sources': row['source']})
                value['needs_review'] = False
            validated.append({**item, 'student_id': sid, 'question_id': qid, 'diagnosis': value})
        if validated:
            repository.confirm(session_id, validated)
            repository.recheck(session_id, rubric, student_ids=list({v['student_id'] for v in validated}),
                               question_ids=list({v['question_id'] for v in validated}))
        if request.checks:
            repository.acknowledge_checks(session_id, request.checks)
    except DiagnosisConflict as exc:
        raise ApiError(409, 'diagnosis_stale', str(exc)) from exc
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError(422, 'invalid_diagnosis', str(exc)) from exc
    if validated or request.checks:
        from backend.files.storage_housekeeping import schedule_storage_reclaim

        schedule_storage_reclaim(db.db_path, "session_scans", session_id)
    # This branch intentionally has no report trigger and no score confirmation.
    return {'status': 'confirmed'}

LOGGER = logging.getLogger(__name__)


@router.get(
    "/sessions/{session_id}/review/questions",
    response_model=ReviewQuestionListResponse,
)
def list_review_questions(
    session_id: int,
    scope: Literal[
        "teacher_pending",
        "ungraded",
        "ai_review",
        "teacher_final",
        "all",
    ]
    | None = None,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    review_service: ReviewApplicationService = Depends(get_review_application_service),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> ReviewQuestionListResponse:
    session = _require_session(db.sessions, session_id)
    manual_context = current_manual_context(session_id, workspace)
    questions = review_service.list_questions(
        session_id,
        session,
        scope=scope,
        manual_context=manual_context,
    )
    items = [
        ReviewQuestionSummary.model_validate(item, from_attributes=True)
        for item in questions
    ]
    return ReviewQuestionListResponse(items=items, total=len(items))


@router.get(
    "/sessions/{session_id}/review/questions/{question_id}/items",
    response_model=ReviewItemListResponse,
)
def list_review_question_items(
    session_id: int,
    question_id: str,
    needs_review_only: bool = True,
    scope: Literal[
        "teacher_pending",
        "ungraded",
        "ai_review",
        "teacher_final",
        "all",
    ]
    | None = None,
    student_id: int | None = Query(default=None, gt=0),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    review_service: ReviewApplicationService = Depends(get_review_application_service),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> ReviewItemListResponse:
    session = _require_session(db.sessions, session_id)
    manual_context = current_manual_context(session_id, workspace, read_only=student_id is not None)
    review_items = review_service.list_items(
        session_id,
        session,
        requested_question_id=question_id,
        requested_student_id=student_id,
        needs_review_only=needs_review_only,
        scope=scope,
        manual_context=manual_context,
    )
    items = [
        _review_item_response(
            item,
            data_root=workspace.data_root or workspace.exams_root.parent,
        )
        for item in review_items
    ]
    return ReviewItemListResponse(items=items, total=len(items))


@router.get(
    "/sessions/{session_id}/review/questions/{question_id}/rubric",
    response_model=ReviewRubricSectionResponse | None,
)
def get_review_question_rubric(
    session_id: int,
    question_id: str,
    db: GradingRepositoryAccess = Depends(get_grading_db),
) -> ReviewRubricSectionResponse | None:
    _require_session(db.sessions, session_id)
    try:
        section = load_review_rubric_section(
            db,
            session_id,
            question_id,
        )
    except ReviewRubricQuestionConflictError as exc:
        raise ApiError(
            409,
            "review_rubric_question_conflict",
            "The scoring configuration contains ambiguous question identifiers",
            {"session_id": int(session_id), "question_id": question_id},
        ) from exc
    except ReviewRubricConfigError as exc:
        raise ApiError(
            500,
            "review_rubric_unavailable",
            "The scoring standard is unavailable",
            {"session_id": int(session_id), "question_id": question_id},
        ) from exc
    if section is None:
        return None
    return ReviewRubricSectionResponse.model_validate(
        asdict(section),
    )


@router.post(
    "/sessions/{session_id}/review/questions/{question_id}/confirm",
    response_model=ReviewConfirmResponse,
    response_model_exclude_none=True,
)
def confirm_review_question_items(
    session_id: int,
    question_id: str,
    request: ReviewConfirmRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager=Depends(get_job_manager),
    reports_dir: Path = Depends(get_reports_dir),
    review_service: ReviewApplicationService = Depends(get_review_application_service),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> ReviewConfirmResponse:
    session = _require_session(db.sessions, session_id)
    manual_context = current_manual_context(session_id, workspace)
    # 只对真正清掉待复核条目的确认触发自动整理；对已是最终分的重复确认不产生调用。
    had_pending = bool(
        review_service.list_items(
            session_id,
            session,
            requested_question_id=question_id,
            scope="teacher_pending",
            manual_context=manual_context,
            include_evidence=False,
        )
    )
    try:
        result = review_service.confirm(
            session_id,
            session,
            question_id,
            [
                ReviewConfirmationInput(
                    result_id=item.result_id,
                    detail_id=item.detail_id,
                    score_awarded=item.score_awarded,
                    review_item_id=item.review_item_id,
                    expected_revision=item.expected_revision,
                    student_id=item.student_id,
                    deduction_reason=item.deduction_reason,
                    error_category=item.error_category,
                    error_summary=item.error_summary,
                    step_scores=([step.model_dump(exclude_unset=True) for step in item.step_scores] if item.step_scores is not None else None),
                )
                for item in request.items
            ],
            manual_context=manual_context,
        )
    except ReviewDetailNotFoundError as exc:
        raise ApiError(
            404,
            "review_detail_not_found",
            "Review detail not found",
            {
                "session_id": exc.session_id,
                "question_id": exc.question_id,
                "result_id": exc.result_id,
                "detail_id": exc.detail_id,
            },
        ) from exc
    except ReviewValidationError as exc:
        raise ApiError(
            422,
            "review_validation_error",
            "Invalid review confirmation",
            {"session_id": int(session_id), "question_id": question_id},
        ) from exc
    except ReviewRevisionConflictError as exc:
        raise ApiError(
            409,
            "review_revision_changed",
            "Review item changed in another window; refresh before saving",
            {"session_id": int(session_id), "question_id": question_id},
        ) from exc
    if had_pending:
        # 同一题还有待复核条目时整场必然未清空，直接跳过；否则把触发判定
        # 放到后台线程里做，不占确认请求的响应时间。
        still_pending = bool(
            review_service.list_items(
                session_id,
                session,
                requested_question_id=question_id,
                scope="teacher_pending",
                manual_context=manual_context,
                include_evidence=False,
            )
        )
        if not still_pending:
            _launch_report_pipeline_trigger(
                manager=manager,
                db_path=Path(db.db_path),
                session_id=int(session_id),
                reports_dir=Path(reports_dir),
                workspace=workspace,
            )
    return ReviewConfirmResponse.model_validate(result, from_attributes=True)


def _report_pipeline_trigger_runner(
    *,
    manager,
    db_path: Path,
    session_id: int,
    reports_dir: Path,
    workspace: ScanGradingWorkspace,
) -> None:
    """后台线程里用独立仓库连接做触发判定；异常只记日志。"""
    try:
        from backend.repositories.grading_database import (
            open_grading_repositories,
        )
        from backend.report_pipeline import maybe_auto_generate_report_pipeline

        maybe_auto_generate_report_pipeline(
            manager=manager,
            db=open_grading_repositories(Path(db_path)),
            session_id=int(session_id),
            reports_dir=Path(reports_dir),
            workspace=workspace,
        )
    except Exception:
        LOGGER.warning(
            "report pipeline auto trigger failed for session %s",
            session_id,
            exc_info=True,
        )


def _launch_report_pipeline_trigger(**kwargs) -> threading.Thread:
    """启动后台触发线程并返回句柄；测试可替换为同步执行。"""
    thread = threading.Thread(
        target=_report_pipeline_trigger_runner,
        kwargs=kwargs,
        daemon=True,
        name=f"report-pipeline-trigger-{kwargs.get('session_id')}",
    )
    thread.start()
    return thread


def _has_step_evidence_boxes(metadata: object) -> bool:
    if not isinstance(metadata, dict):
        return False
    steps = metadata.get("step_assessments")
    if not isinstance(steps, list):
        return False
    return any(
        isinstance(step, dict) and isinstance(step.get("evidence_box"), dict)
        for step in steps
    )


def _review_item_response(
    item: object,
    *,
    data_root: Path | None = None,
) -> ReviewItemResponse:
    values = asdict(item)
    values["pinyin_initials"] = student_name_initials(values["student_name"])
    values["pinyin_full"] = student_name_pinyin(values["student_name"])
    session_id = int(values["session_id"])
    if originals_state(data_root, session_id) in {"clearing", "cleared"}:
        values["media"] = ReviewMediaLinksResponse(originals_available=False)
        return ReviewItemResponse.model_validate(values)
    metadata = values.get("metadata")
    if (
        isinstance(metadata, dict)
        and metadata.get("preflight_target_type")
        and metadata.get("preflight_target_id")
    ):
        target_type = quote(
            str(metadata["preflight_target_type"]),
            safe="",
        )
        target_id = quote(
            str(metadata["preflight_target_id"]),
            safe="",
        )
        question_id = quote(str(values["question_id"]), safe="")
        result_id = values.get("result_id")
        result_root = (
            f"/api/sessions/{session_id}/results/{int(result_id)}"
            if result_id is not None
            else None
        )
        try:
            source_region_id = int(metadata.get("source_region_id") or 0)
        except (TypeError, ValueError):
            source_region_id = 0
        crop_url = (
            f"/api/sessions/{session_id}/review/preflight/"
            f"{target_type}/{target_id}/{question_id}/crop"
        )
        crop_layout_url = None
        if _has_step_evidence_boxes(metadata):
            crop_layout_url = (
                f"/api/sessions/{session_id}/review/preflight/"
                f"{target_type}/{target_id}/{question_id}/crop-layout"
            )
        if source_region_id > 0:
            crop_url = (
                f"{crop_url}?source_region_id={source_region_id}"
            )
            if crop_layout_url is not None:
                crop_layout_url = (
                    f"{crop_layout_url}?source_region_id={source_region_id}"
                )
        values["media"] = ReviewMediaLinksResponse(
            crop_url=crop_url,
            original_front_url=str(
                metadata.get("preflight_front_media_url") or ""
            ),
            original_back_url=metadata.get(
                "preflight_back_media_url"
            ),
            crop_layout_url=crop_layout_url,
        )
    else:
        result_id = int(values["result_id"])
        result_root = f"/api/sessions/{session_id}/results/{result_id}"
        detail_id = values["detail_id"]
        detail_root = f"{result_root}/details/{detail_id}" if detail_id is not None else None
        values["media"] = ReviewMediaLinksResponse(
            crop_url=f"{detail_root}/crop" if detail_root else None,
            original_front_url=f"{result_root}/pages/front",
            original_back_url=f"{result_root}/pages/back",
            crop_layout_url=(
                f"{detail_root}/crop-layout"
                if detail_root and _has_step_evidence_boxes(metadata)
                else None
            ),
        )
    return ReviewItemResponse.model_validate(values)
