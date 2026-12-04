from __future__ import annotations

import json

from pathlib import Path

from fastapi import APIRouter, Depends

from backend.api.app import ApiError
from backend.api.dependencies import (
    get_grading_db,
    get_job_manager,
    get_scan_grading_workspace,
    get_templates_dir,
)
from backend.api.routers.jobs import _job_response
from backend.api.routers.score_import import reject_if_import_session
from backend.api.routers.sessions import _require_session
from backend.api.schemas.grading import (
    AssistantGradingResultRequest,
    AssistantGradingTaskRequest,
    GradingPlanRequest,
    GradingPlanResponse,
    GradingRunCancelRequest,
    GradingRunRequest,
)
from backend.api.schemas.jobs import JobResponse
from backend.api.schemas.scan import GradingRunSummaryResponse
from backend.exam_intake import exam_intake_blocks_progress
from backend.scan_grading.workspace import (
    ActiveScanAnalysisError,
    GradingConfigChangedError,
    GradingJobRunMismatchError,
    LegacyGradingModeError,
    PendingScanIssuesError,
    ScanGradingBlockedError,
    ScanGradingWorkspace,
    ScanGradingWorkspaceError,
    ScanPreflightOutdatedError,
    ScanPreflightUnavailableError,
    ScanUploadActionUnavailable,
    UploadBatchRevisionError,
)

SCAN_PREFLIGHT_OUTDATED_MESSAGE = "新增了答卷文件，请先重新运行预检再开始批改或补批"

LEGACY_GRADING_MODE_MESSAGE = "旧批改方式已停用，请用 AI 批改重新开始未完成的部分"
from backend.jobs.manager import (
    ActiveJobExistsError,
    JobManager,
    UnsupportedJobTypeError,
)
from backend.repositories.access import GradingRepositoryAccess
from backend.files.session_originals import OriginalPagesCleared

router = APIRouter(prefix="/api", tags=["grading"])


def _require_exam_intake_complete(
    db: GradingRepositoryAccess,
    session_id: int,
) -> None:
    session = db.sessions.get_grading_session(int(session_id))
    if not exam_intake_blocks_progress(session):
        return
    details: dict[str, object] = {}
    if isinstance(session, dict):
        raw_details = session.get("question_bank_sync_details")
        if isinstance(raw_details, dict):
            details = dict(raw_details)
        else:
            raw = session.get("question_bank_sync_details_json")
            if isinstance(raw, str) and raw.strip():
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    parsed = {}
                if isinstance(parsed, dict):
                    details = parsed
    raise ApiError(
        409,
        "exam_intake_incomplete",
        str(details.get("intake_message") or "题库入库未完整成功，当前不能开始批改"),
        {
            "category": str(details.get("intake_category") or "exam_intake_incomplete"),
            "failed_question_ids": list(
                details.get("intake_failed_question_ids") or []
            ),
            "retryable": bool(details.get("intake_retryable", True)),
        },
    )


def _grading_input_error(exc: ScanGradingWorkspaceError) -> ApiError:
    if isinstance(exc, ScanGradingBlockedError):
        return ApiError(409, exc.blockers[0]["code"], str(exc), {"blockers": exc.blockers})
    if isinstance(exc, GradingConfigChangedError):
        return ApiError(409, "grading_preflight_stale", "评分依据或题框已变更，请重新运行预检。")
    if isinstance(exc, ScanPreflightOutdatedError):
        return ApiError(409, "scan_preflight_outdated", SCAN_PREFLIGHT_OUTDATED_MESSAGE)
    if isinstance(exc, ActiveScanAnalysisError):
        return ApiError(409, "scan_analysis_still_active", str(exc))
    if isinstance(exc, ScanUploadActionUnavailable):
        return ApiError(409, exc.code, str(exc))
    if isinstance(exc, ScanPreflightUnavailableError):
        return ApiError(409, "grading_input_not_ready", "请先运行扫描预检。")
    return ApiError(409, "grading_input_not_ready", str(exc))


@router.post("/sessions/{session_id}/grading/assistant-task")
def issue_assistant_grading_task(
    session_id: int,
    request: AssistantGradingTaskRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
    templates_dir: Path = Depends(get_templates_dir),
) -> dict:
    from backend.scan_grading.assistant_grading import prepare_assistant_grading

    _require_session(db.sessions, session_id)
    reject_if_import_session(templates_dir, session_id)
    _require_exam_intake_complete(db, session_id)
    try:
        return prepare_assistant_grading(db, workspace, session_id, **request.model_dump())
    except ScanGradingWorkspaceError as exc:
        raise _grading_input_error(exc) from exc
    except OriginalPagesCleared as exc:
        raise ApiError(409, "original_pages_cleared", str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise ApiError(422, "assistant_grading_task_unavailable", str(exc)) from exc


@router.post("/sessions/{session_id}/grading/assistant-task/{task_id}/submit")
def accept_assistant_grading_result(
    session_id: int,
    task_id: str,
    request: AssistantGradingResultRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
    templates_dir: Path = Depends(get_templates_dir),
) -> dict:
    from backend.scan_grading.assistant_grading import submit_assistant_grading

    _require_session(db.sessions, session_id)
    reject_if_import_session(templates_dir, session_id)
    _require_exam_intake_complete(db, session_id)
    try:
        return submit_assistant_grading(db, workspace, session_id, task_id, request.result_json, request.model)
    except ScanGradingWorkspaceError as exc:
        raise _grading_input_error(exc) from exc
    except OriginalPagesCleared as exc:
        raise ApiError(409, "original_pages_cleared", str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise ApiError(422, "assistant_grading_result_rejected", str(exc)) from exc


@router.post(
    "/sessions/{session_id}/grading/plan",
    response_model=GradingPlanResponse,
)
def preview_session_grading(
    session_id: int,
    request: GradingPlanRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
    templates_dir: Path = Depends(get_templates_dir),
) -> GradingPlanResponse:
    _require_session(db.sessions, session_id)
    reject_if_import_session(templates_dir, session_id)
    _require_exam_intake_complete(db, session_id)
    try:
        return GradingPlanResponse.model_validate(workspace.preview_plan(session_id, request.grading_mode))
    except OriginalPagesCleared as exc:
        raise ApiError(409, "original_pages_cleared", str(exc)) from exc
    except ScanGradingWorkspaceError as exc:
        raise _grading_input_error(exc) from exc


@router.post(
    "/sessions/{session_id}/grading/runs/{run_id}/pause",
    response_model=GradingRunSummaryResponse,
)
def pause_session_grading(
    session_id: int,
    run_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> GradingRunSummaryResponse:
    _require_session(db.sessions, session_id)
    try:
        result = workspace.pause_grading_run(session_id, run_id)
    except OriginalPagesCleared as exc:
        raise ApiError(409, "original_pages_cleared", "这场考试的原卷已清理，不能再让 AI 批改。") from exc
    except ScanGradingWorkspaceError as exc:
        raise ApiError(409, "grading_run_not_pausable", "Grading run cannot be paused") from exc
    return GradingRunSummaryResponse.model_validate(result)


def _submit_controlled_grading_job(
    payload: dict[str, object],
    manager: JobManager,
    workspace: ScanGradingWorkspace,
) -> JobResponse:
    session_id = int(payload["session_id"])
    if workspace.upload_batch_exists(session_id):
        payload["enhance_images"] = bool(workspace.batch_enhance_images(session_id))
        if not bool(payload.get("failed_only")):
            payload["exams_dir"] = str(workspace.frozen_scan_dir(session_id))
    try:
        job = manager.submit_unique_active("grading_run", payload)
    except ActiveJobExistsError as exc:
        raise ApiError(
            409,
            "grading_job_already_active",
            "A grading job is already active for this session",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            404,
            "job_type_not_supported",
            "Job type is not supported",
            {"job_type": "grading_run"},
        ) from exc
    return _job_response(job)


@router.post(
    "/sessions/{session_id}/grading/runs/{run_id}/resume",
    response_model=JobResponse,
    status_code=202,
)
def resume_session_grading(
    session_id: int,
    run_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> JobResponse:
    _require_session(db.sessions, session_id)
    try:
        job = workspace.submit_resume(session_id, run_id)
        return _job_response(job)
    except LegacyGradingModeError as exc:
        raise ApiError(
            409,
            "legacy_grading_mode_disabled",
            LEGACY_GRADING_MODE_MESSAGE,
        ) from exc
    except ActiveJobExistsError as exc:
        raise ApiError(
            409,
            "grading_job_already_active",
            "A grading job is already active",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            404,
            "job_type_not_supported",
            "Job type is not supported",
        ) from exc
    except GradingConfigChangedError as exc:
        raise ApiError(
            409,
            "grading_config_changed",
            "Grading configuration changed; this run cannot be resumed",
        ) from exc
    except OriginalPagesCleared as exc:
        raise ApiError(409, "original_pages_cleared", "这场考试的原卷已清理，不能再让 AI 批改。") from exc
    except ScanUploadActionUnavailable as exc:
        raise _grading_input_error(exc) from exc
    except ScanGradingWorkspaceError as exc:
        raise ApiError(409, "grading_run_not_resumable", "Grading run cannot be resumed") from exc


@router.post(
    "/sessions/{session_id}/grading/runs/{run_id}/retry-failed",
    response_model=JobResponse,
    status_code=202,
)
def retry_failed_session_grading(
    session_id: int,
    run_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> JobResponse:
    _require_session(db.sessions, session_id)
    try:
        job = workspace.submit_failed_retry(session_id, run_id)
        return _job_response(job)
    except LegacyGradingModeError as exc:
        raise ApiError(
            409,
            "legacy_grading_mode_disabled",
            LEGACY_GRADING_MODE_MESSAGE,
        ) from exc
    except ActiveJobExistsError as exc:
        raise ApiError(
            409,
            "grading_job_already_active",
            "A grading job is already active",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            404,
            "job_type_not_supported",
            "Job type is not supported",
        ) from exc
    except OriginalPagesCleared as exc:
        raise ApiError(409, "original_pages_cleared", "这场考试的原卷已清理，不能再让 AI 批改。") from exc
    except ScanUploadActionUnavailable as exc:
        raise _grading_input_error(exc) from exc
    except ScanGradingWorkspaceError as exc:
        raise ApiError(409, "grading_run_not_retryable", "Grading run has no retryable failures") from exc


@router.post(
    "/sessions/{session_id}/grading/runs/{run_id}/supplement-new-matches",
    response_model=JobResponse,
    status_code=202,
)
def supplement_session_grading(
    session_id: int,
    run_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> JobResponse:
    _require_session(db.sessions, session_id)
    try:
        job = workspace.submit_supplement(session_id, run_id)
        return _job_response(job)
    except LegacyGradingModeError as exc:
        raise ApiError(
            409,
            "legacy_grading_mode_disabled",
            LEGACY_GRADING_MODE_MESSAGE,
        ) from exc
    except ActiveJobExistsError as exc:
        raise ApiError(
            409,
            "grading_job_already_active",
            "A grading job is already active",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            404,
            "job_type_not_supported",
            "Job type is not supported",
        ) from exc
    except GradingConfigChangedError as exc:
        raise ApiError(
            409,
            "grading_config_changed",
            "Grading configuration changed; newly matched scans cannot be supplemented",
        ) from exc
    except (ScanGradingBlockedError, ScanPreflightOutdatedError, ScanUploadActionUnavailable, ActiveScanAnalysisError) as exc:
        raise _grading_input_error(exc) from exc
    except OriginalPagesCleared as exc:
        raise ApiError(409, "original_pages_cleared", "这场考试的原卷已清理，不能再让 AI 批改。") from exc
    except ScanGradingWorkspaceError as exc:
        raise ApiError(
            409,
            "grading_run_not_supplementable",
            "Grading run cannot supplement newly matched scans",
        ) from exc


@router.post(
    "/sessions/{session_id}/grading/runs/{run_id}/cancel",
    response_model=GradingRunSummaryResponse,
)
def cancel_session_grading(
    session_id: int,
    run_id: int,
    request: GradingRunCancelRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
) -> GradingRunSummaryResponse:
    _require_session(db.sessions, session_id)
    try:
        summary = workspace.cancel_grading_run(session_id, run_id, request.job_id)
    except GradingJobRunMismatchError as exc:
        raise ApiError(409, "grading_job_run_mismatch", "Grading job does not belong to this run") from exc
    except OriginalPagesCleared as exc:
        raise ApiError(409, "original_pages_cleared", "这场考试的原卷已清理，不能再让 AI 批改。") from exc
    except ScanGradingWorkspaceError as exc:
        raise ApiError(409, "grading_run_not_cancellable", "Grading run cannot be cancelled") from exc
    return GradingRunSummaryResponse.model_validate(summary)


@router.post(
    "/sessions/{session_id}/grading/run",
    response_model=JobResponse,
    status_code=202,
)
def run_session_grading(
    session_id: int,
    request: GradingRunRequest | None = None,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    workspace: ScanGradingWorkspace = Depends(get_scan_grading_workspace),
    templates_dir: Path = Depends(get_templates_dir),
) -> JobResponse:
    _require_session(db.sessions, session_id)
    reject_if_import_session(templates_dir, session_id)
    request = request or GradingRunRequest()
    _require_exam_intake_complete(db, session_id)
    if workspace.upload_batch_exists(session_id):
        if request.failed_only or request.resume_run_id is not None:
            raise ApiError(
                422,
                "dedicated_grading_control_required",
                "Use the run-specific resume or retry endpoint",
            )
        if request.upload_revision is None or request.decision_revision is None:
            raise ApiError(
                422,
                "grading_confirmation_required",
                "Current upload and preflight revisions are required",
            )
        try:
            job = workspace.submit_start(
                session_id,
                grading_mode=request.grading_mode,
                upload_revision=request.upload_revision,
                decision_revision=request.decision_revision,
                confirm_pending_issues=request.confirm_pending_issues,
                max_workers=request.max_workers,
                requests_per_minute=request.requests_per_minute,
                expected_batch_id=request.expected_batch_id,
            )
        except PendingScanIssuesError as exc:
            raise ApiError(
                409,
                "pending_scan_issues_not_confirmed",
                "请先确认本轮跳过待处理的异常答卷。",
            ) from exc
        except UploadBatchRevisionError as exc:
            raise ApiError(409, "grading_input_changed", "Grading input changed") from exc
        except LegacyGradingModeError as exc:
            raise ApiError(
                409,
                "legacy_grading_mode_disabled",
                LEGACY_GRADING_MODE_MESSAGE,
            ) from exc
        except OriginalPagesCleared as exc:
            raise ApiError(409, "original_pages_cleared", "这场考试的原卷已清理，不能再让 AI 批改。") from exc
        except ScanGradingWorkspaceError as exc:
            raise _grading_input_error(exc) from exc
        except ActiveJobExistsError as exc:
            raise ApiError(
                409,
                "grading_job_already_active",
                "A grading job is already active for this session",
            ) from exc
        except UnsupportedJobTypeError as exc:
            raise ApiError(
                404,
                "job_type_not_supported",
                "Job type is not supported",
                {"job_type": "grading_run"},
            ) from exc
        return _job_response(job)

    if request.resume_run_id is not None:
        from backend.scan_grading.grading_run_store import GradingRunStore

        stored_run = GradingRunStore(db.db_path).get_run(int(request.resume_run_id))
        if stored_run is not None and str(stored_run.grading_mode) != "ai":
            raise ApiError(
                409,
                "legacy_grading_mode_disabled",
                LEGACY_GRADING_MODE_MESSAGE,
            )
    payload: dict[str, object] = {
        "session_id": int(session_id),
        "grading_mode": request.grading_mode,
        "failed_only": request.failed_only,
        "enhance_images": request.enhance_images,
    }
    if request.max_workers is not None:
        payload["max_workers"] = request.max_workers
    if request.requests_per_minute is not None:
        payload["requests_per_minute"] = request.requests_per_minute
    if request.resume_run_id is not None:
        payload["resume_run_id"] = request.resume_run_id
    return _submit_controlled_grading_job(payload, manager, workspace)
