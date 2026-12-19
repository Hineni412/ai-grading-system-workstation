from __future__ import annotations

import hashlib
import json
import logging
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, Query, Request, Response

from backend.api.app import ApiError, ErrorResponse
from backend.api.exam_pages import ExamPageRoute
from backend.api.dependencies import (
    get_config_mapping_output_dir,
    get_config_source_service,
    get_data_root,
    get_grading_db,
    get_job_manager,
    get_question_bank_db_path,
    get_upload_config_dir,
)
from backend.api.routers.jobs import _job_response
from backend.api.routers.score_import import require_import_config_editable
from backend.api.routers.sessions import _require_session
from backend.api.schemas.config import (
    ConfigAnalysisFailureResponse,
    ConfigEditorReadResponse,
    ConfigEditorSaveRequest,
    ConfigEditorSaveResponse,
    ScoreSuggestionRequest,
    ConfigGenerationQuestionStatesResponse,
    ConfigGenerationRetryRequest,
    ConfigScanReviewRequest,
    ConfigSourceDuplicatesResponse,
    ConfigSourceGenerationRequest,
    ConfigSourceResponse,
    ConfigWorkspaceResponse,
    SessionConfigRequest,
    SessionConfigResponse,
)
from backend.api.schemas.jobs import JobResponse
from backend.config_generation.status_projection import project_question_states
from backend.config_workspace.analysis_failure import read_config_analysis_failure
from backend.config_workspace.editor import (
    ConfigEditorEdit,
    ConfigEditorValidationError,
    project_config_editor,
    apply_config_editor_changes,
    validate_config_editor_candidate,
    ManualPartAnswerInput,
    ManualPartInput,
    ManualEvidenceInput,
    ManualEvidenceLink,
    ManualQuestionPartInput,
    ManualStepInput,
    ReplaceQuestionStructureCommand,
    ReplaceScoringUnitsCommand,
    SplitScoringUnitCommand,
    SyncEvidenceInput,
)
from backend.config_workspace.evidence_save import evidence_editor_save_status
from backend.config_workspace.locks import session_config_lock
from backend.config_workspace.publish import (
    ConfigRevisionConflict,
    ConfigSaveResult,
    LoadedEditorConfig,
    config_save_result,
    editor_response,
    load_editor_config,
    publish_generated_config,
    refresh_template_mapping_from_session,
    remove_published_config,
    save_editor_config_and_refresh_mapping,
)
from backend.config_workspace.sources import (
    AmbiguousAssetDecision,
    ConfigAssetNotFoundError,
    ConfigSourceActivationBusyError,
    ConfigSourceChangedError,
    ConfigSourceError,
    ConfigSourceInvalidError,
    ConfigSourceNotFoundError,
    ConfigSourceParseError,
    ConfigSourceService,
    ConfigSourceTooLargeError,
    ConfigSourceTypeUnsupportedError,
    QuestionDecision,
    decode_upload_filename,
)
from backend.exam_intake import session_intake_details
from backend.jobs.config_generation import (
    can_resume_exam_classification,
    can_resume_saved_intake,
    discard_config_generation_input,
    exam_classification_result,
    load_config_generation_input,
    read_config_generation_draft,
    stage_config_source_generation_input,
    stage_scoring_candidate,
)
from backend.jobs.manager import JobManager, UnsupportedJobTypeError
from backend.jobs.store import (
    ConfigRequestTokenConflictError,
    ConfigRetryAlreadySubmittedError,
    ConfigSessionBusyError,
    JobRecord,
    JobStore,
)
from backend.repositories.access import GradingRepositoryAccess
from path_manager import resolve_stored_file_path

LOGGER = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["config"], route_class=ExamPageRoute)

CONFIG_GENERATION_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Session not found"},
    503: {"model": ErrorResponse, "description": "Config generation unavailable"},
}

CONFIG_GENERATION_RETRY_ERROR_RESPONSES = {
    **CONFIG_GENERATION_ERROR_RESPONSES,
    409: {"model": ErrorResponse, "description": "Config generation retry conflict"},
}

CONFIG_EDITOR_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Session not found"},
    409: {"model": ErrorResponse, "description": "Configuration revision conflict"},
    422: {"model": ErrorResponse, "description": "Invalid editor change"},
}

CONFIG_SOURCE_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Config source not found"},
    409: {"model": ErrorResponse, "description": "Config source changed"},
    413: {"model": ErrorResponse, "description": "Config source too large"},
    415: {"model": ErrorResponse, "description": "Config source type unsupported"},
    422: {"model": ErrorResponse, "description": "Config source invalid"},
}


def _source_api_error(exc: ConfigSourceError) -> ApiError:
    if isinstance(exc, ConfigSourceParseError):
        return ApiError(
            422,
            "config_source_invalid",
            str(exc),
            details={"reason": exc.reason},
        )
    if isinstance(exc, ConfigSourceTooLargeError):
        return ApiError(413, "config_source_too_large", "Config source is too large")
    if isinstance(exc, ConfigSourceTypeUnsupportedError):
        return ApiError(
            415,
            "config_source_type_unsupported",
            "Config source type is unsupported",
        )
    if isinstance(exc, ConfigSourceChangedError):
        return ApiError(409, "config_source_changed", "Config source has changed")
    if isinstance(exc, ConfigAssetNotFoundError):
        return ApiError(404, "config_asset_not_found", "Config asset not found")
    if isinstance(exc, ConfigSourceNotFoundError):
        return ApiError(404, "config_source_not_found", "Config source not found")
    return ApiError(422, "config_source_invalid", "Config source is invalid")


@router.post(
    "/sessions/{session_id}/config/sources",
    response_model=ConfigSourceResponse,
    status_code=201,
    responses=CONFIG_SOURCE_ERROR_RESPONSES,
)
async def upload_config_source(
    session_id: int,
    request: Request,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
    manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    _require_active_session(db, session_id)
    try:
        manager.store.assert_config_session_idle(session_id)
    except ConfigSessionBusyError as exc:
        raise _config_busy_error(session_id) from exc
    try:
        raw_length = request.headers.get("content-length")
        content_length = int(raw_length) if raw_length is not None else None
        if content_length is not None and content_length < 0:
            raise ValueError("negative content length")
        if (
            content_length is not None
            and content_length > source_service.max_upload_bytes
        ):
            raise ConfigSourceTooLargeError()
        filename = decode_upload_filename(request.headers.get("x-upload-filename"))
        read_token = request.headers.get("x-source-read-token")
        receive_read = request.headers.get("x-source-read-receive-only") == "1"
        raw_read_count = request.headers.get("x-source-read-question-count")
        read_question_count = int(raw_read_count) if raw_read_count is not None else None
        if read_question_count is not None and not 1 <= read_question_count <= 500:
            raise ValueError("invalid source question count")
        answer_filename = None
        answer_size = None
        if request.headers.get("x-answer-filename") is not None:
            answer_filename = decode_upload_filename(
                request.headers.get("x-answer-filename")
            )
            raw_answer_size = request.headers.get("x-answer-size")
            answer_size = (
                int(str(raw_answer_size)) if raw_answer_size is not None else None
            )
    except (TypeError, ValueError):
        raise _source_api_error(ConfigSourceInvalidError()) from None
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None

    try:
        source_service.cleanup_inactive(
            session_id=session_id,
            referenced_source_ids=JobStore(db.db_path).referenced_config_source_ids(
                session_id
            ),
        )
        return await source_service.stage_and_parse(
            session_id=session_id,
            filename=filename,
            chunks=request.stream(),
            answer_filename=answer_filename,
            answer_size=answer_size,
            activation_guard=lambda: _source_activation_guard(manager, session_id),
            public_only=True,
            **({
                "source_read_token": read_token,
                "receive_read_only": receive_read,
                "read_question_count": read_question_count,
            } if read_token is not None else {}),
        )
    except BaseException as exc:
        if isinstance(exc, (TypeError, ValueError)):
            raise _source_api_error(ConfigSourceInvalidError()) from None
        if isinstance(exc, ConfigSourceActivationBusyError):
            raise _config_busy_error(session_id) from exc
        if isinstance(exc, ConfigSourceError):
            raise _source_api_error(exc) from None
        raise


@router.get(
    "/sessions/{session_id}/config/sources/active",
    response_model=ConfigSourceResponse,
    responses=CONFIG_SOURCE_ERROR_RESPONSES,
)
def get_active_config_source(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> dict[str, Any]:
    _require_session(db.sessions, session_id)
    try:
        return source_service.load_active_public(session_id=session_id)
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None


@router.get(
    "/sessions/{session_id}/config/sources/active/duplicates",
    response_model=ConfigSourceDuplicatesResponse,
    responses={
        **CONFIG_SOURCE_ERROR_RESPONSES,
        503: {"model": ErrorResponse, "description": "Duplicate check unavailable"},
    },
)
def get_active_config_source_duplicates(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
    data_root: Path = Depends(get_data_root),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
) -> dict[str, Any]:
    from backend.config_workspace.duplicates import source_duplicate_preview

    session = _require_session(db.sessions, session_id)
    from backend.exam_intake import session_intake_details
    try:
        return source_duplicate_preview(
            service=source_service,
            session_id=int(session_id),
            session_name=str(session.get("name") or ""),
            question_bank_db_path=Path(question_bank_db_path),
            data_root=Path(data_root),
            same_session_bank_ids=(
                session_intake_details(session).get("intake_question_ids") or ()
            ),
        )
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None
    except ValueError as exc:
        raise ApiError(422, "config_source_invalid", str(exc)) from None
    except Exception:
        LOGGER.exception("config source duplicate check failed")
        raise ApiError(
            503,
            "config_duplicates_unavailable",
            "题库查重暂不可用，不影响试卷配置，可以稍后刷新重试。",
        ) from None


@router.get(
    "/sessions/{session_id}/config/sources/{source_id}",
    response_model=ConfigSourceResponse,
    responses=CONFIG_SOURCE_ERROR_RESPONSES,
)
def get_config_source(
    session_id: int,
    source_id: str,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> dict[str, Any]:
    _require_session(db.sessions, session_id)
    try:
        return source_service.load_public(
            session_id=session_id,
            source_id=source_id,
        )
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None


@router.put("/sessions/{session_id}/config/sources/{source_id}/questions/{question_id}/scan-review",
            response_model=ConfigSourceResponse, responses=CONFIG_SOURCE_ERROR_RESPONSES)
def save_config_scan_review(
    session_id: int, source_id: str, question_id: str, request: ConfigScanReviewRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> dict[str, Any]:
    _require_active_session(db, session_id)
    _require_ungraded_for_generation(db, session_id)
    try:
        return source_service.save_scan_question(
            session_id=session_id, source_id=source_id, source_revision=request.source_revision,
            question_id=question_id, draft=request.draft,
            activation_guard=lambda: _source_activation_guard(manager, session_id),
        )
    except ConfigSourceActivationBusyError as exc:
        raise _config_busy_error(session_id) from exc
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None


@router.get("/sessions/{session_id}/config/sources/{source_id}/word-material-comparison",
            responses=CONFIG_SOURCE_ERROR_RESPONSES)
def compare_config_source_word_material(
    session_id: int, source_id: str,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> dict[str, Any]:
    _require_session(db.sessions, session_id)
    try:
        return source_service.compare_word_material(session_id=session_id, source_id=source_id)
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None


@router.get(
    "/sessions/{session_id}/config/sources/{source_id}/questions/{question_id}/assets/{asset_kind}",
    responses=CONFIG_SOURCE_ERROR_RESPONSES,
)
def get_config_source_asset(
    session_id: int,
    source_id: str,
    question_id: str,
    asset_kind: str,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> Response:
    _require_session(db.sessions, session_id)
    if asset_kind not in {"question", "answer"}:
        raise ApiError(404, "config_asset_not_found", "Config asset not found")
    try:
        content, media_type = source_service.read_asset(
            session_id=session_id,
            source_id=source_id,
            question_id=question_id,
            asset_kind=asset_kind,
        )
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None
    return Response(
        content,
        media_type=media_type,
        headers={"Cache-Control": "private, no-store"},
    )


@router.get(
    "/sessions/{session_id}/config/sources/{source_id}/questions/{question_id}/assets/{asset_kind}/{asset_index}",
    responses=CONFIG_SOURCE_ERROR_RESPONSES,
)
def get_indexed_config_source_asset(
    session_id: int,
    source_id: str,
    question_id: str,
    asset_kind: str,
    asset_index: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> Response:
    _require_session(db.sessions, session_id)
    if asset_kind not in {"question", "answer"} or asset_index < 0:
        raise ApiError(404, "config_asset_not_found", "Config asset not found")
    try:
        content, media_type = source_service.read_asset(
            session_id=session_id,
            source_id=source_id,
            question_id=question_id,
            asset_kind=asset_kind,
            asset_index=asset_index,
        )
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None
    return Response(
        content,
        media_type=media_type,
        headers={"Cache-Control": "private, no-store"},
    )


@router.get(
    "/sessions/{session_id}/config/sources/{source_id}/ambiguous-assets/{candidate_id}",
    responses=CONFIG_SOURCE_ERROR_RESPONSES,
)
def get_config_source_ambiguous_asset(
    session_id: int,
    source_id: str,
    candidate_id: str,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> Response:
    _require_session(db.sessions, session_id)
    try:
        content, media_type = source_service.read_ambiguous_asset(
            session_id=session_id,
            source_id=source_id,
            candidate_id=candidate_id,
        )
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None
    return Response(
        content,
        media_type=media_type,
        headers={"Cache-Control": "private, no-store"},
    )


def _read_json_config(path_value: Any, *, field_name: str) -> dict[str, Any]:
    raw_path = str(path_value or "").strip()
    if not raw_path:
        raise ApiError(
            404,
            "config_file_not_found",
            "Config file not found",
            {"field": field_name},
        )
    path = resolve_stored_file_path(raw_path)
    if not path.exists():
        raise ApiError(
            404,
            "config_file_not_found",
            "Config file not found",
            {"field": field_name},
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ApiError(
            500,
            "stored_config_invalid",
            "Stored config file is not valid JSON",
            {"field": field_name},
        ) from exc
    if not isinstance(payload, dict):
        raise ApiError(
            500,
            "stored_config_invalid",
            "Stored config file must contain a JSON object",
            {"field": field_name},
        )
    return payload


def _config_response(session: dict[str, Any]) -> SessionConfigResponse:
    return SessionConfigResponse(
        session_id=int(session["id"]),
        rubric_path=str(session.get("rubric_path") or ""),
        answer_key_path=str(session.get("answer_key_path") or ""),
        template_config_path=session.get("template_config_path"),
        source_paper_path=session.get("source_paper_path"),
        source_paper_sha256=session.get("source_paper_sha256"),
        rubric=_read_json_config(session.get("rubric_path"), field_name="rubric_path"),
        answer_key=_read_json_config(session.get("answer_key_path"), field_name="answer_key_path"),
    )


@router.get("/sessions/{session_id}/config", response_model=SessionConfigResponse)
def get_session_config(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
) -> SessionConfigResponse:
    return _config_response(_require_session(db.sessions, session_id))


@router.put("/sessions/{session_id}/config", response_model=SessionConfigResponse)
def save_session_config(
    session_id: int,
    request: SessionConfigRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    upload_config_dir: Path = Depends(get_upload_config_dir),
    templates_dir: Path = Depends(get_config_mapping_output_dir),
) -> SessionConfigResponse:
    _require_active_session(db, session_id)
    require_import_config_editable(db, templates_dir, session_id)
    payload = request.model_dump()
    try:
        manager.store.assert_config_session_idle(session_id)
        with session_config_lock(upload_config_dir, session_id):
            publication = publish_generated_config(
                upload_config_dir, payload, token=uuid4().hex,
                preserve_scores=True,
            )
            try:
                updated = manager.store.update_session_config_if_idle(
                    session_id,
                    rubric_path=str(publication.rubric_path),
                    answer_key_path=str(publication.answer_key_path),
                )
            except BaseException:
                remove_published_config(
                    upload_config_dir,
                    publication.created_paths,
                )
                raise
            if not updated:
                remove_published_config(
                    upload_config_dir,
                    publication.created_paths,
                )
                raise ApiError(404, "session_not_found", "Session not found")
    except ConfigSessionBusyError as exc:
        raise _config_busy_error(session_id) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "invalid_config",
            "Config payload is invalid",
            {"session_id": int(session_id)},
        ) from exc
    return _config_response(_require_session(db.sessions, session_id))


def _editor_commands(values: list[Any]) -> tuple[Any, ...]:
    commands: list[Any] = []
    for value in values:
        if value.kind == "split":
            commands.append(SplitScoringUnitCommand(**value.model_dump()))
        elif value.kind == "replace_parts":
            commands.append(
                ReplaceScoringUnitsCommand(
                    kind="replace_parts",
                    question_id=value.question_id,
                    parts=tuple(ManualPartInput(**part.model_dump()) for part in value.parts),
                )
            )
        else:
            commands.append(
                ReplaceQuestionStructureCommand(
                    kind="replace_question_structure",
                    question_id=value.question_id,
                    sync_evidence=SyncEvidenceInput(**value.sync_evidence.model_dump())
                    if value.sync_evidence is not None else None,
                    parts=tuple(
                        ManualQuestionPartInput(
                            part_id=part.part_id,
                            answer_update=ManualPartAnswerInput(
                                canonical_answer=part.answer_update.canonical_answer,
                                accepted_forms=tuple(part.answer_update.accepted_forms),
                                full_answer=part.answer_update.full_answer,
                                deduction_policy=tuple(part.answer_update.deduction_policy)
                                if part.answer_update.deduction_policy is not None else None,
                            ) if part.answer_update is not None else None,
                            steps=tuple(
                                ManualStepInput(
                                    step_id=step.step_id, score=step.score, core_goal=step.core_goal,
                                    source_step_ids=tuple(step.source_step_ids)
                                    if step.source_step_ids is not None else None,
                                    evidence=ManualEvidenceInput(
                                        **{key: tuple(item) if isinstance(item, list) else item
                                           for key, item in step.evidence.model_dump(exclude={"links"}).items()},
                                        links=tuple(ManualEvidenceLink(**link.model_dump())
                                                    for link in step.evidence.links),
                                    ) if step.evidence is not None else None,
                                )
                                for step in part.steps
                            ),
                        )
                        for part in value.parts
                    ),
                )
            )
    return tuple(commands)


def _editor_edits(values: list[Any]) -> tuple[ConfigEditorEdit, ...]:
    return tuple(
        ConfigEditorEdit(
            **{
                key: (
                    tuple(value)
                    if key in {
                        "accepted_answers",
                        "required_elements",
                        "deduction_rules",
                        "part_deduction_rules",
                        "equivalent_rules",
                    }
                    and value is not None
                    else value
                )
                for key, value in item.model_dump().items()
            },
            answer_only_max_score_provided=item.answer_only_max_score_provided,
        )
        for item in values
    )


def _editor_api_error(exc: Exception) -> ApiError:
    if isinstance(exc, ConfigRevisionConflict):
        return ApiError(409, "config_revision_conflict", "Configuration has changed")
    if isinstance(exc, ConfigEditorValidationError):
        return ApiError(
            422,
            "invalid_config_editor",
            "Configuration editor changes are invalid",
            {"issues": [dict(issue) for issue in exc.issues]},
        )
    raise exc


def _load_scoring_draft(
    session: dict[str, Any], job_id: int, manager: JobManager, upload_config_dir: Path,
) -> tuple[JobRecord, LoadedEditorConfig]:
    job = manager.get(job_id)
    if (job is None or job.job_type != "config_generation" or job.payload.get("session_id") != session["id"]
            or not job.result.get("scoring_draft_available")):
        raise ConfigRevisionConflict("评分草稿已变化")
    draft = read_config_generation_draft(upload_config_dir, job_id)
    if not draft or not draft.get("meta", {}).get("scoring_draft"):
        raise ConfigRevisionConflict("评分草稿已更新")
    inputs = load_config_generation_input(upload_config_dir, job.payload["input_id"])
    if any(str(session.get(field) or "") != str(inputs.get(f"expected_{field}") or "")
           for field in ("rubric_path", "answer_key_path")):
        raise ConfigRevisionConflict("本场评分依据已保存或更新")
    return job, LoadedEditorConfig(session, draft, f"scoring-draft:{job_id}", True, False)


@router.get(
    "/sessions/{session_id}/config/editor",
    response_model=ConfigEditorReadResponse,
    response_model_exclude_unset=True,
    responses=CONFIG_EDITOR_ERROR_RESPONSES,
)
def get_config_editor(
    session_id: int,
    evidence_operation_id: str | None = Query(default=None, pattern=r"^[A-Za-z0-9_-]{1,100}$"),
    draft_job_id: int | None = Query(default=None, gt=0),
    manager: JobManager = Depends(get_job_manager),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    upload_config_dir: Path = Depends(get_upload_config_dir),
    bank_db_path: Path = Depends(get_question_bank_db_path),
) -> dict[str, Any]:
    session = _require_active_session(db, session_id)
    try:
        if draft_job_id is not None:
            _, draft = _load_scoring_draft(session, draft_job_id, manager, upload_config_dir)
            return editor_response(draft)
        current = load_editor_config(db, session_id, session=session)
        body = editor_response(current, upload_config_dir=upload_config_dir, bank_db_path=bank_db_path)
        if evidence_operation_id is not None:
            body["evidence_save"] = evidence_editor_save_status(
                upload_config_dir, current.session, evidence_operation_id, bank_db_path,
            )
        return body
    except ConfigRevisionConflict as exc:
        raise _editor_api_error(exc) from None
    except (OSError, ValueError, json.JSONDecodeError):
        raise ApiError(
            500,
            "stored_config_invalid",
            "Stored configuration is invalid",
        ) from None


@router.post("/sessions/{session_id}/config/editor/suggestions", responses=CONFIG_EDITOR_ERROR_RESPONSES)
def suggest_config_edits(
    session_id: int,
    request: ScoreSuggestionRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    from backend.config_workspace.score_assist import InvalidScope, suggest
    from question_bank.services.ai_tagging_service import AITaggingService

    _require_active_session(db, session_id)
    if not request.confirmed:
        raise ApiError(422, "score_request_not_confirmed", "请先确认一次模型请求的费用。")
    try:
        manager.store.assert_config_session_idle(session_id, allow_saved_classification=True)
        current = load_editor_config(db, session_id)
        if not current.configured or current.revision != request.revision:
            raise ConfigRevisionConflict("请重新读取本场赋分。")
        if current.payload["rubric"].get("import_score_version"):
            raise ApiError(422, "score_import_readonly", "原卷分值不支持 AI 调整。")
        items = suggest(project_config_editor(current.payload), request.notes, AITaggingService)
        if load_editor_config(db, session_id).revision != current.revision:
            raise ConfigRevisionConflict("生成期间评分依据已变化。")
        return {"revision": current.revision, "items": items}
    except ApiError:
        raise
    except InvalidScope:
        raise ApiError(422, "invalid_score_scope", "批注存在重复、未授权的手改项或不适合发送的内容。") from None
    except ConfigSessionBusyError:
        raise _config_busy_error(session_id) from None
    except ConfigRevisionConflict as exc:
        raise _editor_api_error(exc) from None
    except Exception:
        raise ApiError(502, "score_suggestion_failed", "未取得可用的修改建议，未改动评分依据。") from None


def _publish_scoring_draft(
    request: ConfigEditorSaveRequest, session: dict[str, Any], manager: JobManager, upload_config_dir: Path,
) -> ConfigSaveResult:
    session_id = session["id"]
    job_id = request.revision.removeprefix("scoring-draft:")
    if not job_id.isdigit():
        raise ConfigRevisionConflict("评分草稿版本无效")
    source, draft = _load_scoring_draft(session, int(job_id), manager, upload_config_dir)
    if request.commands:
        raise ConfigEditorValidationError(({"code": "draft_structure", "severity": "error",
            "row_id": None, "field": "commands", "message": "请先保存本场赋分，再调整题库判定点结构。"},))
    candidate = apply_config_editor_changes(draft.payload, edits=_editor_edits(request.edits), commands=())
    meta = candidate["meta"]
    prepared = meta.pop("scoring_draft")
    meta["config_publication"] = prepared
    prepared["teacher_confirmed"] = True
    summary = prepared["summary"]
    summary.update(outcome="complete", scoring_draft_available=False, score_allocation_pending=False,
                   score_allocation_failed=False, score_allocation_error="", score_allocation_failure_category="",
                   retryable=False)
    meta.update(score_allocation_pending=False, score_allocation_failed=False)
    validate_config_editor_candidate(candidate)
    if any(q["max_score"] <= 0 for q in candidate["rubric"]["questions"]):
        raise ConfigEditorValidationError(({"code": "missing_score", "severity": "error", "row_id": None,
            "field": "score", "message": "请给每道题填写满分后保存。"},))
    candidate_id = stage_scoring_candidate(upload_config_dir, candidate, source.id)
    try:
        worker = manager.submit_config_retry({
            "session_id": session_id, "mode": "retry", "generation_mode": "batched",
            "source_job_id": source.id, "input_id": source.payload["input_id"],
            "source_id": source.payload["source_id"], "source_revision": source.payload["source_revision"],
            "local_only": True, "sync_to_question_bank": True, "scoring_candidate_id": candidate_id,
        })
    except Exception:
        discard_config_generation_input(upload_config_dir, candidate_id)
        raise
    manager.wait(worker.id)
    saved = manager.get(worker.id)
    if saved is None or not saved.result.get("config_saved"):
        discard_config_generation_input(upload_config_dir, candidate_id)
        raise ApiError(409, "draft_publication_failed", (saved.error if saved else "") or "未能发布评分草稿。")
    return config_save_result(saved.result.get("mapping_status") or "not_present")


@router.put(
    "/sessions/{session_id}/config/editor",
    response_model=ConfigEditorSaveResponse,
    responses=CONFIG_EDITOR_ERROR_RESPONSES,
)
def save_config_editor(
    session_id: int,
    request: ConfigEditorSaveRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    upload_config_dir: Path = Depends(get_upload_config_dir),
    templates_dir: Path = Depends(get_config_mapping_output_dir),
    bank_db_path: Path = Depends(get_question_bank_db_path),
) -> dict[str, Any]:
    session = _require_active_session(db, session_id)
    require_import_config_editable(db, templates_dir, session_id)
    try:
        if request.revision.startswith("scoring-draft:"):
            _require_ungraded_for_generation(db, session_id)
            save_result = _publish_scoring_draft(request, session, manager, upload_config_dir)
            current = load_editor_config(db, session_id)
        else:
            current, save_result = save_editor_config_and_refresh_mapping(
                db,
                upload_config_dir,
                session_id=session_id,
                expected_revision=request.revision,
                edits=_editor_edits(request.edits),
                commands=_editor_commands(request.commands),
                job_store=manager.store,
                mapping_output_dir=templates_dir,
                bank_db_path=bank_db_path,
                mapping_refresher=lambda: refresh_template_mapping_from_session(
                    db, session_id, output_root=templates_dir
                ),
            )
    except ApiError:
        raise
    except ConfigRetryAlreadySubmittedError:
        raise _editor_api_error(ConfigRevisionConflict("评分草稿已接续处理")) from None
    except ConfigSessionBusyError as exc:
        raise _config_busy_error(session_id) from exc
    except (ConfigRevisionConflict, ConfigEditorValidationError) as exc:
        raise _editor_api_error(exc) from None
    except Exception:
        raise ApiError(
            500,
            "config_save_failed",
            "Configuration could not be saved",
        ) from None
    body = editor_response(current, upload_config_dir=upload_config_dir, bank_db_path=bank_db_path)
    body["save_result"] = asdict(save_result)
    return body


def _require_active_session(
    db: GradingRepositoryAccess,
    session_id: int,
) -> dict[str, Any]:
    session = _require_session(db.sessions, session_id)
    if bool(int(session.get("is_deleted") or 0)):
        raise ApiError(
            404,
            "session_not_found",
            "Session not found",
            {"session_id": int(session_id)},
        )
    return session


def _require_ungraded_for_generation(db: GradingRepositoryAccess, session_id: int) -> None:
    from backend.repositories.base import SQLiteConnectionFactory

    with SQLiteConnectionFactory(Path(db.db_path)).session(read_only=True) as session:
        has_scores = session.connection.execute(
            "SELECT EXISTS(SELECT 1 FROM session_results WHERE session_id=?) "
            "OR EXISTS(SELECT 1 FROM teacher_score_locks WHERE session_id=?)",
            (session_id, session_id),
        ).fetchone()[0]
    if has_scores:
        raise ApiError(409, "config_generation_has_results", "本场已有成绩，继续使用本场保存的评分依据。")


def _config_busy_error(session_id: int) -> ApiError:
    return ApiError(
        409,
        "config_generation_in_progress",
        "Configuration work is already active for this session",
        {"session_id": int(session_id)},
    )


@contextmanager
def _source_activation_guard(manager: JobManager, session_id: int):
    try:
        with manager.store.config_session_mutation_guard(session_id):
            yield
    except ConfigSessionBusyError as exc:
        raise ConfigSourceActivationBusyError() from exc


def _submit_config_generation(
    manager: JobManager,
    payload: dict[str, object],
) -> tuple[JobResponse, bool]:
    try:
        if payload.get("client_request_token"):
            job, created = manager.submit_idempotent_config(payload)
            return _job_response(job), created
        return _job_response(manager.submit("config_generation", payload)), True
    except ConfigRequestTokenConflictError as exc:
        raise ApiError(
            409,
            "config_request_token_conflict",
            "Config request token was already used for another request",
        ) from exc
    except ConfigSessionBusyError as exc:
        raise ApiError(
            409,
            "config_generation_in_progress",
            "Configuration work is already active for this session",
            {"session_id": int(payload.get("session_id") or 0)},
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            503,
            "job_type_not_supported",
            "Config generation is temporarily unavailable",
            {"job_type": "config_generation"},
        ) from exc


def _request_identity(request: Any) -> dict[str, str]:
    token = str(getattr(request, "client_request_token", None) or "").strip()
    if not token:
        return {}
    payload = request.model_dump(exclude={"client_request_token"})
    if payload.get("reanalyze_duplicate_ids") is None:
        payload.pop("reanalyze_duplicate_ids", None)  # Keep earlier request tokens valid.
    if payload.get("example_review_request_limit") == 0:
        payload.pop("example_review_request_limit")
    if payload.get("retry_analysis_timeouts") is False:
        payload.pop("retry_analysis_timeouts")  # Preserve request identities created before timeout retries.
    if payload.get("retry_analysis_transient_errors") is False:
        payload.pop("retry_analysis_transient_errors")
    canonical = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return {
        "client_request_token": token,
        "client_request_fingerprint": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }


def _replay_config_request(
    manager: JobManager,
    session_id: int,
    request: Any,
) -> JobResponse | None:
    identity = _request_identity(request)
    token = identity.get("client_request_token")
    if token is None:
        return None
    existing = manager.store.find_config_job_by_request_token(
        session_id=int(session_id),
        request_token=token,
    )
    if existing is None:
        return None
    if existing.payload.get("client_request_fingerprint") != identity.get(
        "client_request_fingerprint"
    ):
        raise ApiError(
            409,
            "config_request_token_conflict",
            "Config request token was already used for another request",
        )
    return _job_response(existing)


@router.get(
    "/sessions/{session_id}/config/generation-jobs/latest",
    response_model=JobResponse,
    responses={404: {"model": ErrorResponse, "description": "Job not found"}},
)
def get_latest_config_generation_job(
    session_id: int,
    source_id: str,
    source_revision: str,
    generation_mode: str,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    _require_active_session(db, session_id)
    job = _latest_config_job(session_id, source_id, source_revision, generation_mode, manager)
    if job is None:
        raise ApiError(
            404,
            "config_generation_job_not_found",
            "Config generation job not found",
        )
    return job


def _latest_config_job(
    session_id: int, source_id: str, source_revision: str, generation_mode: str, manager: JobManager,
) -> JobResponse | None:
    job = manager.store.find_latest_config_generation_job(
        session_id=session_id,
        source_id=source_id,
        source_revision=source_revision,
        generation_mode=generation_mode,
        modes=frozenset({"generate", "retry", "regenerate_questions"}),
    )
    if job is None:
        return None
    response = _job_response(job)
    response.result = exam_classification_result(job, manager.store)
    return response


@router.get("/sessions/{session_id}/config/workspace", response_model=ConfigWorkspaceResponse,
            response_model_exclude_unset=True)
def get_config_workspace(
    session_id: int,
    response: Response,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
    manager: JobManager = Depends(get_job_manager),
    upload_config_dir: Path = Depends(get_upload_config_dir),
    bank_db_path: Path = Depends(get_question_bank_db_path),
) -> dict[str, Any]:
    """一次取得当前原卷、对应的生成任务及其发布后的评分依据。"""
    response.headers["Cache-Control"] = "no-store"
    _require_active_session(db, session_id)
    try:
        source = source_service.load_active_public(session_id=session_id)
    except (ConfigSourceChangedError, ConfigSourceNotFoundError):
        # 新建和旧版手工配置的考试可以没有当前原卷。
        source = None
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None
    latest = None
    if source:
        # 原卷接口会补齐预览默认字段，编辑器则保留未设置与空值的区别。
        source = ConfigSourceResponse.model_validate(source).model_dump()
        latest = _latest_config_job(session_id, source["source_id"], source["source_revision"], "batched", manager)
    # 必须后读配置，避免把任务完成前的版本标为已发布。保存结果待核对时仍走独立接口。
    editor = get_config_editor(
        session_id, evidence_operation_id=None, draft_job_id=None, manager=manager,
        db=db, upload_config_dir=upload_config_dir, bank_db_path=bank_db_path,
    )
    return {"source": source, "latest_job": latest, "editor": editor}


def _config_generation_draft_has_questions(draft: Any) -> bool:
    if not isinstance(draft, dict):
        return False
    meta = draft.get("meta") if isinstance(draft.get("meta"), dict) else {}
    if isinstance(meta.get("question_states"), list) and meta["question_states"]:
        return True
    rubric = draft.get("rubric") if isinstance(draft.get("rubric"), dict) else {}
    questions = rubric.get("questions")
    return isinstance(questions, list) and bool(questions)


def _ancestor_config_generation_draft(
    upload_config_dir: Path,
    manager: JobManager,
    job: Any,
    session_id: int,
) -> dict[str, Any] | None:
    """Nearest ancestor generation draft for a retry/resume job with none yet."""
    seen = {int(job.id)}
    parent = job
    for _ in range(10):
        try:
            source_job_id = int((parent.payload or {}).get("source_job_id"))
        except (TypeError, ValueError):
            return None
        if source_job_id in seen:
            return None
        seen.add(source_job_id)
        parent = manager.store.get_job(source_job_id)
        if (
            parent is None
            or parent.job_type != "config_generation"
            or int(parent.payload.get("session_id") or 0) != int(session_id)
            or parent.payload.get("source_id") != job.payload.get("source_id")
            or parent.payload.get("source_revision") != job.payload.get("source_revision")
        ):
            return None
        draft = read_config_generation_draft(upload_config_dir, parent.id)
        if _config_generation_draft_has_questions(draft):
            return draft
    return None


@router.get(
    "/sessions/{session_id}/config/generation-jobs/{job_id}/question-states",
    response_model=ConfigGenerationQuestionStatesResponse,
    responses={404: {"model": ErrorResponse, "description": "Job not found"}},
)
def get_config_generation_question_states(
    session_id: int,
    job_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    upload_config_dir: Path = Depends(get_upload_config_dir),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> ConfigGenerationQuestionStatesResponse:
    session = _require_active_session(db, session_id)
    job = manager.store.get_job(job_id)
    if (
        job is None
        or job.job_type != "config_generation"
        or int(job.payload.get("session_id") or 0) != int(session_id)
    ):
        raise ApiError(404, "config_generation_job_not_found", "Config generation job not found")
    result = exam_classification_result(job, manager.store)
    result_questions = result.get("questions") or []
    draft = None
    if not result_questions or not all(isinstance(row, dict) and "question_type" in row for row in result_questions):
        # A new completed job already carries this projection. Read the
        # checkpoint for active work and for compatible older results.
        with session_config_lock(upload_config_dir, session_id):
            draft = read_config_generation_draft(upload_config_dir, job.id)
            if not _config_generation_draft_has_questions(draft):
                published_job_id = session_intake_details(session).get("job_id")
                if str(published_job_id) == str(job.id):
                    try:
                        loaded = load_editor_config(db, session_id)
                    except (OSError, KeyError, ValueError):
                        pass
                    else:
                        if loaded.configured and session_intake_details(loaded.session).get("job_id") == published_job_id:
                            draft = loaded.payload
                if not _config_generation_draft_has_questions(draft) and not result_questions:
                    draft = _ancestor_config_generation_draft(upload_config_dir, manager, job, session_id)
                    if draft is not None:
                        # The continuation has not saved its own per-question
                        # result. Keep the inherited states together.
                        result = {}
    payload = draft or {}
    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    rubric = payload.get("rubric") if isinstance(payload.get("rubric"), dict) else {}
    question_ids = list(dict.fromkeys(
        ref
        for rows in (result_questions, meta.get("question_states") or [], rubric.get("questions") or [])
        for row in rows
        if isinstance(row, dict) and (ref := str(row.get("question_id") or "").strip())
    ))
    input_id = str(job.payload.get("input_id") or "").strip()
    if not question_ids and input_id:
        try:
            staged = load_config_generation_input(upload_config_dir, input_id)
            blocks = staged.get("confirmed_blocks")
            if isinstance(blocks, list):
                question_ids = [
                    str(item.get("question_id") or "").strip()
                    for item in blocks
                    if isinstance(item, dict) and str(item.get("question_id") or "").strip()
                ]
            if not question_ids and str(staged.get("source_id") or ""):
                source = source_service.load_for_generation(
                    session_id=session_id,
                    source_id=str(staged.get("source_id") or ""),
                    source_revision=str(staged.get("source_revision") or ""),
                )
                excluded = {
                    str(item.get("question_id") or "")
                    for item in staged.get("decisions") or []
                    if isinstance(item, dict) and item.get("excluded") is True
                }
                question_ids = [
                    item.question_id for item in source.questions
                    if item.question_id not in excluded
                ]
        except Exception:
            question_ids = []
    return ConfigGenerationQuestionStatesResponse(
        job_id=job.id,
        questions=project_question_states(
            question_ids,
            payload,
            job_status=job.status,
            result=result,
        ),
    )


@router.get(
    "/sessions/{session_id}/config/generation-jobs/{job_id}/failure-detail",
    response_model=ConfigAnalysisFailureResponse,
    responses={404: {"model": ErrorResponse, "description": "Question failure not found"}},
)
def get_config_generation_failure_detail(
    session_id: int,
    job_id: int,
    question_id: str = Query(pattern=r"^[A-Za-z0-9_-]{1,100}$"),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    upload_config_dir: Path = Depends(get_upload_config_dir),
    data_root: Path = Depends(get_data_root),
) -> ConfigAnalysisFailureResponse:
    _require_active_session(db, session_id)
    job = manager.store.get_job(job_id)
    if (
        job is None
        or job.job_type != "config_generation"
        or job.payload.get("session_id") not in (session_id, str(session_id))
    ):
        raise ApiError(404, "config_generation_job_not_found", "未找到这场考试的分析任务。")
    detail = read_config_analysis_failure(
        job, question_id, upload_config_dir=upload_config_dir, data_root=data_root,
    )
    if detail is None:
        raise ApiError(404, "config_analysis_failure_not_found", "该任务没有保存这道题的失败记录。")
    return ConfigAnalysisFailureResponse.model_validate(detail)


@router.get(
    "/sessions/{session_id}/config/generation-jobs/requests/{request_token}",
    response_model=JobResponse,
    responses={404: {"model": ErrorResponse, "description": "Job not found"}},
)
def get_config_generation_job_by_request_token(
    session_id: int,
    request_token: str,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    _require_active_session(db, session_id)
    try:
        job = manager.store.find_config_job_by_request_token(
            session_id=session_id,
            request_token=request_token,
        )
    except ValueError:
        job = None
    if job is None or job.payload.get("abandoned") is True:
        raise ApiError(
            404,
            "config_generation_job_not_found",
            "Config generation job not found",
        )
    return _job_response(job)


@router.post(
    "/sessions/{session_id}/config/generation-jobs/requests/{request_token}/abandon",
    responses={409: {"model": ErrorResponse, "description": "Request already exists"}},
)
def abandon_config_generation_request(
    session_id: int,
    request_token: str,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    upload_config_dir: Path = Depends(get_upload_config_dir),
) -> dict[str, str]:
    _require_active_session(db, session_id)
    try:
        with session_config_lock(upload_config_dir, session_id):
            manager.store.abandon_config_request(
                session_id=session_id,
                request_token=request_token,
            )
    except ConfigRequestTokenConflictError as exc:
        raise ApiError(
            409,
            "config_request_token_conflict",
            "Config request token already has a job",
        ) from exc
    return {"status": "abandoned"}


def _prepare_analysis_request(request, record, source_service):
    from backend.jobs.config_generation import config_analysis_source_questions
    from question_bank.training_criteria.adapters import model_question_material
    if not request.curriculum_volume_id:
        raise ApiError(422, "config_curriculum_volume_required", "请先选择所属教学学期，再预估费用或开始分析并入库。")
    record.require_analysis_layout()
    record.require_question_count(request.expected_question_count)
    requested_ids = request.regenerate_question_ids
    excluded = {item.question_id for item in request.decisions if item.excluded}
    required = [q.question_id for q in record.questions if q.question_id not in excluded
                and (requested_ids is None or q.question_id in requested_ids)]
    prepared = source_service.prepare_generation_input(
        record, [QuestionDecision(**item.model_dump(exclude_defaults=True)) for item in request.decisions],
        request.generation_mode,
        [AmbiguousAssetDecision(**item.model_dump(exclude_defaults=True)) for item in request.asset_decisions],
        required_question_ids=required,
    )
    selected = tuple(b for b in prepared.confirmed_blocks
                     if requested_ids is None or b["question_id"] in requested_ids)
    missing = []
    for block in selected:
        qid = block["question_id"]
        if prepared.question_images.get(qid, {}).get("question"):
            continue
        for reference in block.get("word_material_refs", ()):
            missing.append(f"{qid} 的题面引用了配图，当前缺题图。" if reference == "figure"
                           else f"{qid} 的题面引用了表格，当前缺表格。")
    if missing:
        raise ConfigSourceParseError("material_unconfirmed", " ".join(missing))
    try:
        sources, _ = config_analysis_source_questions(selected, prepared.question_images,
            curriculum_volume_id=str(request.curriculum_volume_id or ""), volume={})
    except ValueError as exc:
        raise ConfigSourceParseError("material_unconfirmed", str(exc)) from exc
    for source in sources:
        qid, q = source.source_question_ref, source.question
        try:
            material = model_question_material(q)
        except ValueError as exc:
            raise ConfigSourceParseError("material_unconfirmed", f"{qid} 资料待核对。{exc}") from exc
        roles = {image.role for image in q.images}
        if not q.has_required_images or ("question" not in roles
                and any(word in material["question_text"] for word in ("如图", "见下图", "下图所示"))):
            raise ConfigSourceParseError("material_unconfirmed", f"{qid} 的题面引用了配图，当前缺题图。")
        if record.answer_safe_filename and not material["answer_text"].strip() and "answer" not in roles:
            raise ConfigSourceParseError("material_unconfirmed", f"{qid} 未配到所传答案中的内容。")
    return prepared


def _config_type_plan(*, request, session_id, source_service, db_path, data_root, prepared=None):
    from backend.config_generation.example_review import review_candidates
    from backend.score_import.context import is_import_session_data_root
    from backend.jobs.config_generation import preview_config_duplicate_reanalysis
    from question_bank.services.chapter_type_service import preview_chapter_type_plan
    if prepared is None:
        record = source_service.load_for_generation(session_id=session_id,
            source_id=request.source_id, source_revision=request.source_revision)
        prepared = _prepare_analysis_request(request, record, source_service)
    count = len(prepared.confirmed_blocks)
    duplicate_ids = preview_config_duplicate_reanalysis(
        prepared, [QuestionDecision(**item.model_dump(exclude_defaults=True)) for item in request.decisions],
        bank_path=db_path, data_root=data_root, volume_id=str(request.curriculum_volume_id or ""),
        question_ids=request.regenerate_question_ids,
    )
    plan = preview_chapter_type_plan(db_path=db_path, data_root=data_root,
        volume_id=str(request.curriculum_volume_id or ''), pending_question_count=count)
    from question_bank.services.repair_preview import intake_link_plan
    review_limit = 0
    if not is_import_session_data_root(data_root, session_id):
        eligible = review_candidates(prepared.confirmed_blocks, prepared.question_images)
        if request.regenerate_question_ids:
            eligible.intersection_update(request.regenerate_question_ids)
        review_limit = len(eligible)
    return {**plan, 'link_plan': intake_link_plan(count),
            'example_review_request_limit': review_limit,
            'duplicate_reanalysis_question_ids': duplicate_ids,
            'analysis_request_estimate': count,
            'source_id': request.source_id, 'source_revision': request.source_revision}


@router.post('/sessions/{session_id}/config/generation-preview')
def preview_session_config_generation(session_id: int, request: ConfigSourceGenerationRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    source_service: ConfigSourceService = Depends(get_config_source_service),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
    data_root: Path = Depends(get_data_root)) -> dict[str, Any]:
    _require_active_session(db, session_id)
    try:
        return _config_type_plan(request=request, session_id=session_id,
            source_service=source_service, db_path=question_bank_db_path, data_root=data_root)
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None
    except (TypeError, ValueError) as exc:
        raise ApiError(422, 'config_generation_preview_invalid', '无法估算本次分析请求，请核对来源和教材册别') from exc


@router.post(
    "/sessions/{session_id}/config/generate-from-source",
    response_model=JobResponse,
    status_code=202,
    responses={**CONFIG_GENERATION_ERROR_RESPONSES, **CONFIG_SOURCE_ERROR_RESPONSES},
)
def generate_session_config_from_source(
    session_id: int,
    request: ConfigSourceGenerationRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    upload_config_dir: Path = Depends(get_upload_config_dir),
    source_service: ConfigSourceService = Depends(get_config_source_service),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
    data_root: Path = Depends(get_data_root),
    templates_dir: Path = Depends(get_config_mapping_output_dir),
) -> JobResponse:
    session = _require_active_session(db, session_id)
    require_import_config_editable(db, templates_dir, session_id)
    if request.generation_mode != "batched" or not request.sync_to_question_bank:
        raise ApiError(
            409,
            "config_generation_mode_disabled",
            "旧的评分依据生成方式已停用，请用“分析并入库”重新生成。",
        )
    replay = _replay_config_request(manager, session_id, request)
    if replay is not None:
        return replay
    _require_ungraded_for_generation(db, session_id)
    try:
        record = source_service.load_for_generation(
            session_id=session_id,
            source_id=request.source_id,
            source_revision=request.source_revision,
        )
        prepared = _prepare_analysis_request(request, record, source_service)
    except ConfigSourceError as exc:
        raise _source_api_error(exc) from None
    except (TypeError, ValueError):
        raise ApiError(
            422,
            "invalid_config_generation_request",
            "Config generation request is invalid",
        ) from None

    if request.chapter_type_authorization is not None or request.reanalyze_duplicate_ids is not None:
        try:
            plan = _config_type_plan(request=request, session_id=session_id, source_service=source_service,
                db_path=question_bank_db_path, data_root=data_root, prepared=prepared)
        except ConfigSourceError as exc:
            raise _source_api_error(exc) from None
        except (TypeError, ValueError) as exc:
            raise ApiError(409, "duplicate_preview_changed", str(exc)) from None
        duplicate_ids = plan.pop("duplicate_reanalysis_question_ids")
        plan.pop("example_review_request_limit")
        if request.reanalyze_duplicate_ids is not None and set(request.reanalyze_duplicate_ids) != set(duplicate_ids):
            raise ApiError(409, "duplicate_preview_changed", "待重新分析的同题范围已变化，请重新确认费用。")
        expected = {**plan, 'confirmed': True, 'request_limit': int(plan['planned_requests'])}
        if request.chapter_type_authorization is not None and request.chapter_type_authorization != expected:
            raise ApiError(409, 'chapter_type_preview_changed', '整理题型的预计范围已变化，请重新确认费用')
    if request.link_authorization is not None:
        from question_bank.services.repair_preview import intake_link_plan
        expected = {**intake_link_plan(len(prepared.confirmed_blocks)), 'confirmed': True}
        if request.link_authorization.get('retry_timeouts_twice') is True:
            expected['retry_timeouts_twice'] = True
        elif request.link_authorization.get('retry_uncertain_once') is True:
            expected['retry_uncertain_once'] = True
        if request.link_authorization != expected:
            raise ApiError(409, 'link_preview_changed', '补关联预估已变化，请重新确认费用')

    loaded_regeneration = None
    if request.regenerate_question_ids is not None:
        loaded_regeneration = load_editor_config(db, session_id)
        if (
            not loaded_regeneration.configured
            or loaded_regeneration.revision != request.base_revision
        ):
            raise ApiError(
                409,
                "config_revision_conflict",
                "Configuration changed before regeneration started",
            )
        published_ids = {
            str(question.get("question_id") or "").strip()
            for question in (
                ((loaded_regeneration.payload or {}).get("rubric") or {}).get("questions")
                or []
            )
            if str(question.get("question_id") or "").strip()
        }
        requested_ids = set(request.regenerate_question_ids)
        available_ids = {
            str(block.get("question_id") or "").strip()
            for block in prepared.confirmed_blocks
        }
        if (
            not requested_ids
            or not requested_ids.issubset(published_ids)
            or not requested_ids.issubset(available_ids)
        ):
            raise ApiError(
                409,
                "config_question_regeneration_not_available",
                "Requested questions are not in the current rubric",
            )

    input_id = stage_config_source_generation_input(
        upload_config_dir,
        session_id=int(session_id),
        expected_rubric_path=str(session.get("rubric_path") or ""),
        expected_answer_key_path=str(session.get("answer_key_path") or ""),
        generation_mode=request.generation_mode,
        source_id=record.source_id,
        source_revision=record.source_revision,
        expected_question_count=request.expected_question_count,
        use_printed_scores=request.use_printed_scores,
        score_allocation_request_limit=request.score_allocation_request_limit,
        example_review_request_limit=request.example_review_request_limit,
        decisions=[
            decision.model_dump(exclude_defaults=True)
            for decision in request.decisions
        ],
        asset_decisions=[
            decision.model_dump(exclude_defaults=True)
            for decision in request.asset_decisions
        ],
        sync_to_question_bank=bool(request.sync_to_question_bank),
        curriculum_volume_id=request.curriculum_volume_id,
        existing_payload=(
            loaded_regeneration.payload
            if loaded_regeneration is not None
            else None
        ),
        regenerate_question_ids=request.regenerate_question_ids,
        expected_revision=request.base_revision,
    )
    try:
        response, created = _submit_config_generation(
            manager,
            {
                "session_id": int(session_id),
                "mode": (
                    "regenerate_questions"
                    if request.regenerate_question_ids is not None
                    else "generate"
                ),
                "generation_mode": request.generation_mode,
                "input_id": input_id,
                "chapter_type_authorization": request.chapter_type_authorization,
                **({"retry_analysis_timeouts": True} if request.retry_analysis_timeouts else {}),
                **({"retry_analysis_transient_errors": True} if request.retry_analysis_transient_errors else {}),
                "link_authorization": request.link_authorization,
                **({"reanalyze_duplicate_ids": request.reanalyze_duplicate_ids} if request.reanalyze_duplicate_ids else {}),
                "source_id": record.source_id,
                "source_revision": record.source_revision,
                "sync_to_question_bank": bool(
                    request.sync_to_question_bank
                ),
                **_request_identity(request),
            },
        )
        if not created:
            discard_config_generation_input(upload_config_dir, input_id)
        return response
    except Exception:
        discard_config_generation_input(upload_config_dir, input_id)
        raise


@router.post(
    "/sessions/{session_id}/config/generate/retry",
    response_model=JobResponse,
    status_code=202,
    responses=CONFIG_GENERATION_RETRY_ERROR_RESPONSES,
)
def retry_session_config_generation(
    session_id: int,
    request: ConfigGenerationRetryRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    templates_dir: Path = Depends(get_config_mapping_output_dir),
    source_service: ConfigSourceService = Depends(get_config_source_service),
) -> JobResponse:
    _require_active_session(db, session_id)
    replay = _replay_config_request(manager, session_id, request)
    if replay is not None:
        return replay
    source = manager.get(request.source_job_id)
    if source is None:
        raise ApiError(
            404,
            "config_generation_job_not_found",
            "Config generation job not found",
            {"source_job_id": int(request.source_job_id)},
        )
    source_result = exam_classification_result(source, manager.store)
    source_failed_batches = source.result.get("failed_batches")
    retry_failed_batches = (
        source.result.get("outcome") == "partial"
        and isinstance(source_failed_batches, list)
        and bool(source_failed_batches)
    )
    raw_uncertain_ids = source.result.get("uncertain_question_ids")
    uncertain_ids = [
        str(item).strip()
        for item in raw_uncertain_ids
        if str(item).strip()
    ] if isinstance(raw_uncertain_ids, list) else []
    retry_uncertain_results = (
        source.result.get("outcome") == "partial"
        and bool(uncertain_ids)
        and request.confirm_uncertain_retry
        and request.retry_question_ids is not None
    )
    reconcile_uncertain = bool(uncertain_ids) and request.local_only and request.retry_question_ids is None
    if request.confirm_uncertain_retry and (
        request.retry_question_ids is None
        or set(request.retry_question_ids) != set(uncertain_ids)
    ):
        raise ApiError(
            409,
            "config_generation_retry_not_available",
            "All uncertain questions must be retried together after confirmation",
            {"source_job_id": int(request.source_job_id)},
        )
    retry_score_allocation = (
        source.result.get("outcome") == "partial"
        and bool(source.result.get("score_allocation_pending"))
        and not bool(source_failed_batches)
        and request.retry_question_ids is None
    )
    resume_saved_intake = (
        can_resume_saved_intake(source.result)
        and request.local_only
        and request.retry_question_ids is None
        and not request.confirm_uncertain_retry
    )
    resume_complete_draft = (
        source.result.get("outcome") == "complete"
        and source.status in {"failed", "cancelled"}
        and request.retry_question_ids is None
    )
    mapping_only = resume_complete_draft and source.stage == "config_mapping"
    classification_only = (not mapping_only and can_resume_exam_classification(source_result) and request.local_only
                           and request.retry_question_ids is None and not request.confirm_uncertain_retry)
    if not mapping_only and not classification_only:
        require_import_config_editable(db, templates_dir, session_id)
        _require_ungraded_for_generation(db, session_id)
    targeted = (
        source.payload.get("mode") == "regenerate_questions"
        or source.payload.get("resume_regenerate_questions") is True
    )
    if (
        source.job_type == "config_generation"
        and str(source.payload.get("generation_mode") or "")
        not in {"batched", "per_question"}
    ):
        raise ApiError(
            409,
            "config_generation_retry_not_available",
            "旧的评分依据生成方式已停用，请用“分析并入库”重新生成。",
            {"source_job_id": int(request.source_job_id)},
        )
    if (
        source.job_type != "config_generation"
        or (targeted and not (resume_complete_draft or resume_saved_intake))
        or source.status not in {"succeeded", "failed", "cancelled"}
        or not (
            retry_failed_batches
            or retry_uncertain_results
            or reconcile_uncertain
            or retry_score_allocation
            or resume_complete_draft
            or resume_saved_intake
            or classification_only
        )
        or int(source.payload.get("session_id") or 0) != int(session_id)
    ):
        raise ApiError(
            409,
            "config_generation_retry_not_available",
            "Config generation job is not available for retry",
            {"source_job_id": int(request.source_job_id)},
        )
    failed_ids = [str(item) for item in source.result.get("failed_question_ids") or []]
    unsent = set(source.result.get("not_sent_question_ids") or [])
    blockers = set(source.result.get("first_batch_pending_ids") or [])
    if request.continue_unsent and (not unsent or request.local_only or request.confirm_uncertain_retry
                                    or not request.retry_question_ids):
        raise ApiError(409, "config_generation_retry_not_available", "没有可按本次确认续发的首批后续题目。")
    if request.retry_question_ids is not None:
        selected = set(request.retry_question_ids)
        if (
            not request.confirm_uncertain_retry
            and (selected - set(failed_ids) - unsent or (blockers and selected & unsent))
        ):
            raise ApiError(
                409,
                "config_generation_retry_not_available",
                "Requested questions are not currently failed",
                {"source_job_id": int(request.source_job_id)},
            )
        if not request.confirm_uncertain_retry:
            raw_batches = source_failed_batches
            failed_batches = [item for item in raw_batches or [] if isinstance(item, dict)]
            complete_selection = {
                str(qid)
                for item in failed_batches
                if {
                    str(value)
                    for value in item.get("question_ids") or []
                    if str(value).strip()
                }.issubset(selected)
                for qid in item.get("question_ids") or []
            }
            if failed_batches and selected != complete_selection and not selected.issubset(blockers | unsent):
                raise ApiError(
                    409,
                    "config_generation_retry_not_available",
                    "Requested questions must contain complete failed batches",
                    {"source_job_id": int(request.source_job_id)},
                )
    payload: dict[str, object] = {
        "session_id": int(session_id),
        "mode": "retry",
        "generation_mode": "batched",
        "source_job_id": int(request.source_job_id),
        "input_id": str(source.payload.get("input_id") or ""),
        "local_only": request.local_only or resume_complete_draft or retry_score_allocation,
        "sync_to_question_bank": bool(
            source.payload.get("sync_to_question_bank")
        ),
        **_request_identity(request),
    }
    if targeted:
        payload["resume_regenerate_questions"] = True
    if classification_only:
        payload["classification_only"] = True
    source_id = str(source.payload.get("source_id") or "").strip()
    source_revision = str(source.payload.get("source_revision") or "").strip()
    if source_id and source_revision:
        if not payload["local_only"]:
            try:
                record = source_service.load_for_generation(
                    session_id=session_id, source_id=source_id, source_revision=source_revision)
                stored = load_config_generation_input(source_service.upload_config_dir, str(payload["input_id"]))
                original = ConfigSourceGenerationRequest(source_id=source_id, source_revision=source_revision,
                    expected_question_count=stored.get("expected_question_count"), decisions=stored.get("decisions", []),
                    asset_decisions=stored.get("asset_decisions", []), curriculum_volume_id=stored.get("curriculum_volume_id"))
                _prepare_analysis_request(original, record, source_service)
            except ConfigSourceError as exc:
                raise _source_api_error(exc) from None
            except (OSError, ValueError):
                raise ApiError(422, "config_generation_preview_invalid", "无法读取上次确认的材料，请回到拆题预览核对。") from None
        payload["source_id"] = source_id
        payload["source_revision"] = source_revision
    if request.retry_question_ids is not None:
        payload["retry_question_ids"] = request.retry_question_ids
    if request.reanalyze_duplicate_ids:
        missing = {ref for batch in source_failed_batches or [] if batch.get("category") == "duplicate_analysis_missing"
                   for ref in batch.get("question_ids", [])}
        if (payload["local_only"] or request.confirm_uncertain_retry
                or not set(request.reanalyze_duplicate_ids) <= missing.intersection(request.retry_question_ids or [])):
            raise ApiError(409, "config_generation_retry_not_available", "请重新核对要按本卷材料分析的旧题。")
        payload["reanalyze_duplicate_ids"] = request.reanalyze_duplicate_ids
    if request.continue_unsent:
        payload["continue_unsent"] = True
    if request.confirm_uncertain_retry:
        payload["confirm_uncertain_retry"] = True
    if resume_saved_intake or classification_only:
        if request.link_authorization is not None:
            from question_bank.services.repair_preview import intake_link_plan
            uncertain = request.link_authorization.get("uncertain_question_ids")
            if uncertain is not None and (not uncertain or uncertain != source_result.get("intake_uncertain_link_question_ids")):
                raise ApiError(409, "link_preview_changed", "结果未知的题目已变化，请重新核对题号")
            pending_ids = source_result.get("intake_link_question_ids") or []
            together = request.link_authorization.get("include_pending_links") is True
            if together and not (uncertain and pending_ids and source_result.get("intake_link_plan")):
                raise ApiError(409, "link_preview_changed", "续办范围已变化，请重新核对题号")
            link_ids = uncertain or pending_ids
            plan_key = "intake_uncertain_link_plan" if uncertain else "intake_link_plan"
            if (
                not isinstance(source_result.get(plan_key), dict)
                or not isinstance(link_ids, list)
                or not link_ids
                or request.link_authorization
                != {**intake_link_plan(len(link_ids), pending_count=len(pending_ids) if together else 0), "confirmed": True,
                    **({"retry_timeouts_twice": True} if not uncertain and request.link_authorization.get("retry_timeouts_twice") is True else {}),
                    **({"include_pending_links": True} if together else {}),
                    **({"uncertain_question_ids": uncertain} if uncertain else {})}
            ):
                raise ApiError(
                    409, "link_preview_changed", "补关联预估已变化，请重新确认费用"
                )
            payload["link_authorization"] = dict(request.link_authorization)
    elif not payload["local_only"] and source.payload.get("link_authorization") is not None:
        payload["link_authorization"] = dict(source.payload["link_authorization"])
    try:
        if request.client_request_token:
            job, _created = manager.submit_idempotent_config_retry(payload)
            return _job_response(job)
        return _job_response(manager.submit_config_retry(payload))
    except ConfigRequestTokenConflictError as exc:
        raise ApiError(
            409,
            "config_request_token_conflict",
            "Config request token was already used for another request",
        ) from exc
    except ConfigSessionBusyError as exc:
        raise ApiError(
            409,
            "config_generation_in_progress",
            "Configuration work is already active for this session",
            {"session_id": int(session_id)},
        ) from exc
    except ConfigRetryAlreadySubmittedError as exc:
        raise ApiError(
            409,
            "config_generation_retry_not_available",
            "A retry has already been submitted for this config generation job",
            {"source_job_id": int(request.source_job_id)},
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            503,
            "job_type_not_supported",
            "Config generation is temporarily unavailable",
            {"job_type": "config_generation"},
        ) from exc
