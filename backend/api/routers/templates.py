from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from backend.answer_regions.answer_region_commit_service import (
    AnswerRegionCommitResult,
    AnswerRegionCommitService,
)
from backend.answer_regions.answer_region_draft_service import (
    AnswerRegionDraftService,
    DraftLoadResult,
    DraftPageSwapPendingError,
    DraftRevisionConflictError,
    DraftTemplateMismatchError,
)
from backend.answer_regions.answer_region_models import (
    QuestionBindingCatalog,
    RegionSnapshotPendingError,
    canonicalize_region_bindings,
    load_question_binding_catalog,
    normalize_regions,
    validate_regions,
)
from backend.answer_regions.answer_region_session_lock import get_answer_region_session_lock
from backend.api.app import ApiError
from backend.api.dependencies import (
    get_grading_db,
    get_template_upload_service,
    get_templates_dir,
)
from backend.api.routers.sessions import _require_session, _template_response
from backend.api.schemas.sessions import SessionTemplateResponse
from backend.api.schemas.templates import (
    RegionAutoProposalResponse,
    RegionCommitRequest,
    RegionCommitResponse,
    RegionDraftRequest,
    RegionDraftResponse,
    RegionIssueResponse,
    RegionReadinessResponse,
    RegionSnapshotRetryRequest,
    RegionWorkspaceResponse,
    TemplatePageAssignmentRequest,
    TemplatePageAssignmentResponse,
    TemplateUpdateRequest,
    TemplateUploadResponse,
)
from backend.config_workspace.publish import load_editor_config
from backend.exam_intake import exam_intake_blocks_progress
from backend.repositories.access import GradingRepositoryAccess
from path_manager import resolve_stored_file_path
from backend.exam_intake.template_upload_service import (
    TemplatePageAssignmentConflictError,
    TemplatePageAssignmentDraftConflictError,
    TemplatePageAssignmentUnsupportedError,
    TemplateUploadError,
    TemplateUploadInProgressError,
    TemplateUploadPageRole,
    TemplateUploadPageRoleRequiredError,
    TemplateUploadService,
    TemplateUploadTooLargeError,
)

router = APIRouter(prefix="/api", tags=["templates"])
LOGGER = logging.getLogger("ai_grading.api.templates")


def _scoring_configured(
    db: GradingRepositoryAccess,
    session_id: int,
) -> bool:
    try:
        loaded = load_editor_config(db, int(session_id))
    except (KeyError, OSError, ValueError):
        return False
    if exam_intake_blocks_progress(loaded.session):
        return False
    return bool(loaded.configured)


def _region_lock_timeout_error(session_id: int) -> ApiError:
    return ApiError(
        503,
        "answer_region_lock_timeout",
        "Answer region work is temporarily busy; retry shortly",
        {"session_id": int(session_id)},
        headers={"Retry-After": "1"},
    )


def _snapshot_pending_error() -> ApiError:
    return ApiError(409, "region_snapshot_pending", "正式题框已写入，请先补写确认快照。")


def _upload_response(result: Any) -> TemplateUploadResponse:
    return TemplateUploadResponse(
        session_id=result.session_id,
        template_id=result.template_id,
        template_fingerprint=result.template_fingerprint,
        first_page_role=result.first_page_role,
        pages={
            page: {
                "url": f"/api/sessions/{result.session_id}/template/pages/{page}",
                "width": getattr(result, page).width,
                "height": getattr(result, page).height,
            }
            for page in ("front", "back")
        },
        is_confirmed=result.is_confirmed,
        regions_snapshot_pending=result.regions_snapshot_pending,
    )


def _public_regions(regions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = (
        "region_uuid",
        "page",
        "region_order",
        "x",
        "y",
        "w",
        "h",
        "mapped_question_id",
        "mapping_status",
        "is_confirmed",
        "multi_region_confirmed",
    )
    return [
        {**{key: region.get(key) for key in keys},
         **{key: region[key] for key in ("detected_question_id", "confidence") if key in region}}
        for region in normalize_regions(regions)
    ]


@router.post(
    "/sessions/{session_id}/template",
    response_model=TemplateUploadResponse,
    status_code=201,
    openapi_extra={
        "parameters": [
            {
                "name": "X-Upload-Filename",
                "in": "header",
                "required": True,
                "schema": {"type": "string", "minLength": 5},
            },
        ],
        "requestBody": {
            "required": True,
            "content": {
                "application/pdf": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        },
    },
)
async def upload_session_template(
    session_id: int,
    request: Request,
    first_page_role: TemplateUploadPageRole = "auto",
    db: GradingRepositoryAccess = Depends(get_grading_db),
    service: TemplateUploadService = Depends(get_template_upload_service),
) -> TemplateUploadResponse:
    _require_session(db.sessions, session_id)
    if not _scoring_configured(db, session_id):
        raise ApiError(
            409,
            "scoring_config_required",
            "Scoring configuration must be saved before uploading a template",
        )
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/pdf":
        raise ApiError(415, "template_upload_type_invalid", "Template upload must be a PDF")
    filename = str(request.headers.get("x-upload-filename") or "").strip().lower()
    if not filename.endswith(".pdf"):
        raise ApiError(422, "template_upload_invalid", "Template upload is invalid")
    raw_length = request.headers.get("content-length")
    try:
        content_length = int(raw_length) if raw_length is not None else None
    except ValueError:
        raise ApiError(422, "template_upload_invalid", "Template upload is invalid") from None
    if content_length is not None and content_length > service.max_upload_bytes:
        raise ApiError(413, "template_upload_too_large", "Template upload is too large")
    try:
        chunks: list[bytes] = []
        size = 0
        async for chunk in request.stream():
            size += len(chunk)
            if size > service.max_upload_bytes:
                raise TemplateUploadTooLargeError("template upload is too large")
            chunks.append(chunk)
        pdf_bytes = b"".join(chunks)
        result = await run_in_threadpool(
            service.upload,
            db=db,
            session_id=session_id,
            pdf_bytes=pdf_bytes,
            first_page_role=first_page_role,
        )
        return _upload_response(result)
    except TemplateUploadTooLargeError:
        raise ApiError(413, "template_upload_too_large", "Template upload is too large") from None
    except TemplateUploadInProgressError:
        raise ApiError(
            409,
            "template_upload_in_progress",
            "Another template upload is already active for this session",
        ) from None
    except TemplateUploadPageRoleRequiredError:
        raise ApiError(422, "template_page_role_required", "请核对 PDF 第 1 页并选择正反面。") from None
    except TimeoutError:
        raise _region_lock_timeout_error(session_id) from None
    except TemplateUploadError:
        raise ApiError(422, "template_upload_invalid", "Template upload is invalid") from None
    except Exception:
        raise ApiError(500, "template_upload_failed", "Template upload failed") from None


@router.put(
    "/sessions/{session_id}/template/page-assignment",
    response_model=TemplatePageAssignmentResponse,
)
def assign_template_page_role(
    session_id: int,
    request: TemplatePageAssignmentRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    service: TemplateUploadService = Depends(get_template_upload_service),
) -> TemplatePageAssignmentResponse:
    _require_session(db.sessions, session_id)
    try:
        result = service.assign_first_page_role(
            db=db,
            session_id=int(session_id),
            first_page_role=request.first_page_role,
            expected_template_fingerprint=request.expected_template_fingerprint,
        )
    except RegionSnapshotPendingError:
        raise _snapshot_pending_error() from None
    except FileNotFoundError:
        raise ApiError(
            404,
            "template_not_found",
            "Session template not found",
        ) from None
    except TemplatePageAssignmentUnsupportedError:
        raise ApiError(
            409,
            "template_page_assignment_unsupported",
            "Replace the sample PDF before changing its page assignment",
        ) from None
    except TemplatePageAssignmentDraftConflictError:
        raise ApiError(
            409,
            "template_page_assignment_draft_conflict",
            "Continue or resolve the saved draft before changing page assignment",
        ) from None
    except TemplatePageAssignmentConflictError:
        raise ApiError(
            409,
            "template_page_assignment_changed",
            "Session template changed before page reassignment",
        ) from None
    except TimeoutError:
        raise _region_lock_timeout_error(session_id) from None
    except TemplateUploadError:
        raise ApiError(
            404,
            "template_file_not_found",
            "Template file not found",
        ) from None
    return TemplatePageAssignmentResponse(
        changed=result.changed,
        draft_sync_pending=result.draft_sync_pending,
        template=_upload_response(result.template),
    )


@router.get(
    "/sessions/{session_id}/regions/readiness",
    response_model=RegionReadinessResponse,
)
def get_region_readiness(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
) -> RegionReadinessResponse:
    _require_session(db.sessions, session_id)
    return RegionReadinessResponse(
        session_id=int(session_id),
        scoring_configured=_scoring_configured(db, session_id),
        template_present=db.templates.get_session_template(int(session_id)) is not None,
        template_ready=db.templates.is_template_ready(int(session_id)),
    )


@router.get(
    "/sessions/{session_id}/regions/workspace",
    response_model=RegionWorkspaceResponse,
)
def get_region_workspace(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
    upload_service: TemplateUploadService = Depends(get_template_upload_service),
) -> RegionWorkspaceResponse:
    session_dir = _session_dir(templates_dir, session_id)
    draft_service = AnswerRegionDraftService(session_dir)
    try:
        with get_answer_region_session_lock(session_dir):
            session = _require_session(db.sessions, session_id)
            template_result = upload_service.load_current(db=db, session_id=session_id)
            draft_result = draft_service.load(
                expected_session_id=int(session_id),
                expected_template_fingerprint=template_result.template_fingerprint,
            )
            formal_regions = _public_regions(db.templates.list_answer_regions(int(session_id)))
            template_ready = db.templates.is_template_ready(int(session_id))
    except FileNotFoundError:
        raise ApiError(404, "template_not_found", "Session template not found") from None
    except TemplateUploadError:
        raise ApiError(404, "template_file_not_found", "Template file not found") from None
    except TimeoutError:
        raise _region_lock_timeout_error(session_id) from None
    draft_payload = draft_result.draft if draft_result.status == "compatible" else None
    draft_regions = _public_regions(
        list(draft_payload.get("regions", [])) if isinstance(draft_payload, dict) else []
    )
    revision = (
        int(draft_payload.get("revision", 0)) if isinstance(draft_payload, dict) else 0
    )
    catalog = _question_binding_catalog(session, session_dir, db)
    use_draft = draft_payload is not None and not template_result.regions_snapshot_pending
    validation = validate_regions(
        draft_regions if use_draft else formal_regions,
        question_catalog=catalog,
        image_sizes={
            "front": (template_result.front.width, template_result.front.height),
            "back": (template_result.back.width, template_result.back.height),
        },
        template_matches=draft_result.status != "incompatible",
    )
    return RegionWorkspaceResponse(
        session_id=int(session_id),
        template=_upload_response(template_result),
        formal_regions=formal_regions,
        draft={
            "status": draft_result.status,
            "revision": revision,
            "regions": draft_regions,
            "reason": draft_result.reason,
            "needs_template_check": draft_result.needs_template_check,
        },
        automatic_candidates=list(catalog.automatic_candidates),
        manual_question_options=[
            {"value": option.value, "label": option.label}
            for option in catalog.manual_options
        ],
        issues=[
            {
                "code": issue.code,
                "message": issue.message,
                "region_uuid": issue.region_uuid,
                "question_id": issue.question_id,
            }
            for issue in validation.issues
        ],
        template_ready=template_ready,
    )


@router.get("/sessions/{session_id}/regions/auto-proposal", response_model=RegionAutoProposalResponse)
def get_answer_region_auto_proposal(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
) -> RegionAutoProposalResponse:
    session = _require_session(db.sessions, session_id)
    if not _scoring_configured(db, session_id):
        raise ApiError(409, "scoring_config_required", "Scoring configuration must be saved first")
    template = _require_template(db, session_id)
    # Do not use workspace loading here: draft recovery can quarantine files.
    # This proposal has no filesystem/database writes, including lock files.
    session_dir = Path(templates_dir) / f"session_{int(session_id)}"
    front, back = _template_paths(template, session_dir)
    draft_service = AnswerRegionDraftService(session_dir)
    fingerprint = draft_service.template_revision(
        *_stored_template_paths(template)
    )
    try:
        from backend.answer_regions.answer_region_auto_proposal import propose_answer_regions

        proposal = propose_answer_regions(
            {"front": front, "back": back}, _question_binding_catalog(session, session_dir, db),
        )
    except Exception:
        raise ApiError(503, "answer_region_auto_unavailable", "未能自动框题，请手动框选") from None
    current = _require_template(db, session_id)
    _template_paths(current, session_dir)
    if (current["id"] != template["id"] or
            draft_service.template_revision(
                *_stored_template_paths(current)
            ) != fingerprint):
        raise ApiError(409, "region_draft_template_changed", "Session template changed during recognition")
    return RegionAutoProposalResponse(**proposal, template_fingerprint=fingerprint)


@router.get("/sessions/{session_id}/template/pages/{page}")
def get_session_template_page(
    session_id: int,
    page: Literal["front", "back"],
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
) -> FileResponse:
    template = _require_template(db, session_id)
    front_path, back_path = _template_paths(
        template, _session_dir(templates_dir, session_id)
    )
    path = front_path if page == "front" else back_path
    return FileResponse(path, media_type="image/jpeg", filename=f"template-{page}.jpg")


def _session_dir(templates_dir: Path, session_id: int) -> Path:
    path = Path(templates_dir) / f"session_{int(session_id)}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _require_template(
    db: GradingRepositoryAccess,
    session_id: int,
) -> dict[str, Any]:
    _require_session(db.sessions, session_id)
    template = db.templates.get_session_template(int(session_id))
    if template is None:
        raise ApiError(
            404,
            "template_not_found",
            "Session template not found",
            {"session_id": int(session_id)},
        )
    return template


def _template_paths(template: dict[str, Any], session_dir: Path) -> tuple[Path, Path]:
    paths = []
    for field_name in ("front_template_path", "back_template_path"):
        raw_path = str(template.get(field_name) or "").strip()
        path = resolve_stored_file_path(
            raw_path,
            search_roots=[session_dir, session_dir.parent],
        )
        if not path.is_file():
            raise ApiError(
                404,
                "template_file_not_found",
                "Template file not found",
                {"field": field_name},
            )
        paths.append(path)
    return paths[0], paths[1]


def _draft_service(templates_dir: Path, session_id: int) -> AnswerRegionDraftService:
    return AnswerRegionDraftService(_session_dir(templates_dir, session_id))


def _stored_template_paths(template: dict[str, Any]) -> tuple[str, str]:
    return (
        str(template.get("front_template_path") or "").strip(),
        str(template.get("back_template_path") or "").strip(),
    )


def _template_fingerprint(
    template: dict[str, Any],
    draft_service: AnswerRegionDraftService,
) -> str:
    # The ordered stored paths identify the template without opening its images.
    _template_paths(
        template,
        Path(draft_service.draft_path).parent,
    )
    return draft_service.template_revision(
        *_stored_template_paths(template)
    )


def _question_binding_catalog(
    session: dict[str, Any], session_dir: Path, db: GradingRepositoryAccess
) -> QuestionBindingCatalog:
    return load_question_binding_catalog(resolve_stored_file_path(
        session.get("rubric_path"),
        search_roots=[session_dir, session_dir.parent, Path(db.db_path).parent],
    ))


def _draft_response(
    *,
    session_id: int,
    template: dict[str, Any],
    load_result: DraftLoadResult,
    template_fingerprint: str,
    session_dir: Path,
    db: GradingRepositoryAccess,
) -> RegionDraftResponse:
    public_draft = None
    issues = ()
    if load_result.status == "compatible" and load_result.draft is not None:
        regions = _public_regions(list(load_result.draft.get("regions", [])))
        session = _require_session(db.sessions, session_id)
        issues = canonicalize_region_bindings(
            regions, _question_binding_catalog(session, session_dir, db)
        )
        public_draft = {
            "revision": int(load_result.draft.get("revision", 0)),
            "regions": regions,
        }
    return RegionDraftResponse(
        status=load_result.status,
        session_id=int(session_id),
        template_id=int(template["id"]),
        template_fingerprint=template_fingerprint,
        draft=public_draft,
        reason=load_result.reason,
        issues=[RegionIssueResponse.model_validate(issue, from_attributes=True) for issue in issues],
    )


def _commit_response(result: AnswerRegionCommitResult, region_count: int) -> RegionCommitResponse:
    return RegionCommitResponse(
        committed=result.committed,
        snapshot_pending=result.snapshot_pending,
        error=result.error,
        issues=[
            RegionIssueResponse(
                code=issue.code,
                message=issue.message,
                region_uuid=issue.region_uuid,
                question_id=issue.question_id,
            )
            for issue in result.validation.issues
        ],
        region_count=region_count,
    )


@router.put("/sessions/{session_id}/template", response_model=SessionTemplateResponse)
def update_session_template(
    session_id: int,
    request: TemplateUpdateRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
) -> SessionTemplateResponse:
    _require_session(db.sessions, session_id)
    db.templates.upsert_session_template(
        int(session_id),
        request.front_template_path,
        request.back_template_path,
    )
    if (
        request.ai_analysis_path is not None
        or request.template_config_path is not None
        or request.regions_path is not None
    ):
        db.templates.update_session_template_analysis(
            int(session_id),
            ai_analysis_path=request.ai_analysis_path,
            template_config_path=request.template_config_path,
            regions_path=request.regions_path,
        )
    return _template_response(_require_template(db, session_id))


@router.get("/sessions/{session_id}/regions/draft", response_model=RegionDraftResponse)
def get_answer_region_draft(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
) -> RegionDraftResponse:
    session_dir = _session_dir(templates_dir, session_id)
    draft_service = AnswerRegionDraftService(session_dir)
    try:
        with get_answer_region_session_lock(session_dir):
            template = _require_template(db, session_id)
            fingerprint = _template_fingerprint(template, draft_service)
            load_result = draft_service.load(
                expected_session_id=int(session_id), expected_template_fingerprint=fingerprint
            )
    except TimeoutError:
        raise _region_lock_timeout_error(session_id) from None
    return _draft_response(
        session_id=session_id,
        template=template,
        load_result=load_result,
        template_fingerprint=fingerprint,
        session_dir=session_dir,
        db=db,
    )


@router.put("/sessions/{session_id}/regions/draft", response_model=RegionDraftResponse)
def save_answer_region_draft(
    session_id: int,
    request: RegionDraftRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
) -> RegionDraftResponse:
    session_dir = _session_dir(templates_dir, session_id)
    draft_service = AnswerRegionDraftService(session_dir)
    try:
        with get_answer_region_session_lock(session_dir):
            template = _require_template(db, session_id)
            if template["regions_snapshot_pending"]:
                raise _snapshot_pending_error()
            fingerprint = _template_fingerprint(template, draft_service)
            if (
                request.expected_template_fingerprint is not None
                and request.expected_template_fingerprint != fingerprint
            ):
                raise DraftTemplateMismatchError("session template changed")
            draft_service.save(
                session_id=int(session_id),
                template_fingerprint=fingerprint,
                expected_revision=request.expected_revision,
                revision=request.revision,
                regions=request.regions,
            )
    except DraftPageSwapPendingError:
        raise ApiError(409, "region_draft_page_swap_pending", "样卷正反面已交换，请继续同步草稿。") from None
    except DraftRevisionConflictError:
        raise ApiError(
            409,
            "region_draft_revision_conflict",
            "Answer region draft changed before it was saved",
        ) from None
    except DraftTemplateMismatchError:
        raise ApiError(
            409,
            "region_draft_template_changed",
            "Session template changed before the draft was saved",
        ) from None
    except ValueError:
        raise ApiError(422, "region_draft_unreadable", "Saved draft cannot be replaced automatically") from None
    except TimeoutError:
        raise _region_lock_timeout_error(session_id) from None
    return _draft_response(
        session_id=session_id,
        template=template,
        load_result=DraftLoadResult(
            status="compatible", draft={"revision": request.revision, "regions": request.regions}
        ),
        template_fingerprint=fingerprint,
        session_dir=session_dir,
        db=db,
    )


@router.delete("/sessions/{session_id}/regions/draft")
def discard_answer_region_draft(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
) -> dict[str, str]:
    session_dir = _session_dir(templates_dir, session_id)
    try:
        with get_answer_region_session_lock(session_dir):
            template = _require_template(db, session_id)
            if template["regions_snapshot_pending"]:
                raise _snapshot_pending_error()
            AnswerRegionDraftService(session_dir).discard()
    except TimeoutError:
        raise _region_lock_timeout_error(session_id) from None
    return {"status": "discarded"}


@router.post("/sessions/{session_id}/regions/commit", response_model=RegionCommitResponse)
def commit_answer_regions(
    session_id: int,
    request: RegionCommitRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
) -> RegionCommitResponse:
    template = _require_template(db, session_id)
    draft_service = _draft_service(templates_dir, session_id)
    _template_fingerprint(template, draft_service)
    service = AnswerRegionCommitService(
        db,
        Path(draft_service.draft_path).parent,
        draft_service,
    )
    try:
        result = service.commit(
            session_id=int(session_id),
            template_id=int(template["id"]),
            regions=request.regions,
            image_sizes=request.image_sizes,
            template_matches=request.template_matches,
            expected_template_fingerprint=request.expected_template_fingerprint,
            expected_draft_revision=request.expected_draft_revision,
        )
    except RegionSnapshotPendingError:
        raise _snapshot_pending_error() from None
    except DraftRevisionConflictError:
        raise ApiError(
            409,
            "region_draft_revision_conflict",
            "Answer region draft changed before confirmation",
        ) from None
    except ValueError as exc:
        raise ApiError(
            400,
            "answer_region_status_invalid",
            str(exc),
        ) from None
    except TimeoutError:
        raise _region_lock_timeout_error(session_id) from None
    region_count = len(db.templates.list_answer_regions(int(session_id))) if result.committed else 0
    return _commit_response(result, region_count)


@router.post(
    "/sessions/{session_id}/regions/snapshot/retry",
    response_model=RegionCommitResponse,
)
def retry_answer_region_snapshot(
    session_id: int,
    request: RegionSnapshotRetryRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
) -> RegionCommitResponse:
    _require_template(db, session_id)
    draft_service = _draft_service(templates_dir, session_id)
    service = AnswerRegionCommitService(
        db,
        Path(draft_service.draft_path).parent,
        draft_service,
    )
    try:
        result = service.retry_pending_snapshot(
            session_id=int(session_id),
            expected_template_fingerprint=request.expected_template_fingerprint,
        )
    except TimeoutError:
        raise _region_lock_timeout_error(session_id) from None
    if result.error == "snapshot_template_changed":
        raise ApiError(
            409,
            "region_snapshot_template_changed",
            "Session template changed before the snapshot was retried",
        )
    region_count = len(db.templates.list_answer_regions(int(session_id))) if result.committed else 0
    return _commit_response(result, region_count)
