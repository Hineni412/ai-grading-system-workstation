from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext, suppress
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from backend.api.frontend import mount_frontend
from backend.performance.metrics import PerformanceSink, request_performance_scope
from path_manager import PathManager
from path_manager import get_path_manager as get_default_path_manager

LOGGER = logging.getLogger("ai_grading.api")
PROJECT_ROOT = Path(__file__).resolve().parents[2]


class HealthResponse(BaseModel):
    status: str = "ok"
    service: str = "ai-grading-api"
    version: str
    data_root: str | None = None
    preview_instance_id: str | None = None
    preview_head: str | None = None


class ErrorPayload(BaseModel):
    code: str
    message: str
    details: dict = Field(default_factory=dict)
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorPayload


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = int(status_code)
        self.code = str(code)
        self.message = str(message)
        self.details = dict(details or {})
        self.headers = dict(headers or {})


def _validation_error_details(exc: RequestValidationError) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    for error in exc.errors():
        location = error.get("loc", ())
        if not isinstance(location, (list, tuple)):
            location = (location,)
        errors.append(
            {
                "loc": jsonable_encoder(list(location)),
                "type": str(error.get("type") or "validation_error"),
            }
        )
    return {"errors": errors}


# Job types that stage or consume question-bank import uploads; stale upload
# recycling pauses while any of them is active.
_QUESTION_IMPORT_JOB_TYPES = frozenset({"question_import", "question_bank_sync"})


def _storage_housekeeping_enabled() -> bool:
    """Default ON in the app, OFF under pytest; env var overrides."""
    value = os.getenv("AI_GRADING_STORAGE_HOUSEKEEPING", "").strip().casefold()
    if value in {"0", "false", "off", "no"}:
        return False
    if value in {"1", "true", "on", "yes"}:
        return True
    return "pytest" not in sys.modules


def _release_stale_session_scans(paths: PathManager, manager: Any) -> None:
    from backend.api.dependencies import get_scan_grading_workspace
    from backend.files.session_originals import release_stale_reviewed_session_scans
    from backend.repositories.grading_database import open_grading_repositories
    from backend.review.manual_review_service import ManualReviewService
    from backend.review.service import ReviewApplicationService

    db = open_grading_repositories(paths.db_path)
    review_service = ReviewApplicationService(db, ManualReviewService(db))
    workspace = get_scan_grading_workspace(
        db=db,
        manager=manager,
        exams_dir=paths.exams_dir,
        templates_dir=paths.templates_dir,
        data_root=paths.data_root,
        question_bank_db_path=paths.qb_db_path,
    )
    for item in release_stale_reviewed_session_scans(
        db, paths.data_root, workspace, review_service
    ):
        LOGGER.info(
            "session_scans_auto_released session_id=%s freed_bytes=%s",
            item["session_id"], item["freed_bytes"],
        )


def _recycle_stale_import_uploads(paths: PathManager, store: Any) -> None:
    from question_bank.services.question_write_service import QuestionBankWriteService

    if store.has_active_job_types(_QUESTION_IMPORT_JOB_TYPES):
        return
    service = QuestionBankWriteService(paths.qb_db_path, data_root=paths.data_root)
    for item in service.recycle_stale_import_uploads():
        LOGGER.info(
            "import_upload_recycled upload_id=%s freed_bytes=%s",
            item["upload_id"], item["freed_bytes"],
        )


def _reclaim_storage(paths: PathManager, manager: Any) -> None:
    from contextlib import closing
    import sqlite3

    from backend.files.service import JobFileService
    from question_bank.personalized_papers import PersonalizedPaperModule
    from backend.files.service import obsolete_derived_files

    store = manager.store
    cutoff = time.time() - 7 * 24 * 60 * 60
    for db_path in (paths.db_path, paths.qb_db_path):
        try:
            with closing(sqlite3.connect(str(db_path))) as connection:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except (OSError, sqlite3.Error):
            LOGGER.warning("wal_checkpoint_failed")
    try:
        obsolete_derived_files(paths.data_root, apply=True)
    except Exception:
        LOGGER.warning("obsolete_derived_cleanup_failed")
    try:
        JobFileService(paths.reports_dir).reclaim_expired_files(store, cutoff=cutoff)
    except Exception:
        LOGGER.warning("temporary_report_cleanup_failed")
    try:
        PersonalizedPaperModule(
            db_path=paths.qb_db_path, data_root=paths.data_root
        ).reclaim_expired_batch_bundles(cutoff=cutoff)
    except Exception:
        LOGGER.warning("temporary_training_bundle_cleanup_failed")
    if not _storage_housekeeping_enabled():
        return
    try:
        _release_stale_session_scans(paths, manager)
    except Exception:
        LOGGER.warning("session_scan_auto_release_failed")
    try:
        _recycle_stale_import_uploads(paths, store)
    except Exception:
        LOGGER.warning("import_upload_recycle_failed")


async def _maintain_storage_housekeeping(paths: PathManager, manager: Any) -> None:
    while True:
        worker = asyncio.create_task(asyncio.to_thread(_reclaim_storage, paths, manager))
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            await worker
            raise
        await asyncio.sleep(60 * 60)


@asynccontextmanager
async def _lifespan(api: FastAPI) -> AsyncIterator[None]:
    from backend.api.dependencies import (
        create_job_manager,
        create_ops_write_service,
        get_job_manager,
        get_ops_write_service,
    )
    from backend.schema_migrations import ensure_application_schema

    manager = None
    ops_service = None
    mastery_updates = None
    housekeeping_task = None
    try:
        owns_manager = get_job_manager not in api.dependency_overrides
        owns_ops_service = get_ops_write_service not in api.dependency_overrides
        paths = api.state.path_manager
        if hasattr(paths, "db_path") and hasattr(paths, "qb_db_path"):
            import sqlite3

            ensure_application_schema(paths)
            from question_bank.current_knowledge import (
                CurrentKnowledgeResolver,
                CurrentKnowledgeUnavailable,
                ensure_checked_in_current_standard,
            )

            ensure_checked_in_current_standard(Path(paths.qb_db_path))
            from fastapi.routing import iter_route_contexts

            for _route_context in iter_route_contexts(api.router.routes):
                pass
            try:
                CurrentKnowledgeResolver.from_active_database(
                    Path(paths.qb_db_path))
            except (CurrentKnowledgeUnavailable, OSError, sqlite3.Error):
                pass
        manager = create_job_manager(paths) if owns_manager else None
        ops_service = (
            create_ops_write_service(paths) if owns_ops_service else None
        )
        if manager is not None:
            api.state.job_manager = manager
            from integration.semester_mastery_updates import start_semester_mastery_updates

            mastery_updates = start_semester_mastery_updates(paths, manager)
            housekeeping_task = asyncio.create_task(
                _maintain_storage_housekeeping(paths, manager)
            )
        if ops_service is not None:
            api.state.ops_write_service = ops_service
        yield
    finally:
        if mastery_updates is not None:
            mastery_updates.stop()
        if housekeeping_task is not None:
            housekeeping_task.cancel()
            with suppress(asyncio.CancelledError):
                await housekeeping_task
        if manager is not None:
            manager.shutdown()
            if hasattr(api.state, "job_manager"):
                del api.state.job_manager
        if ops_service is not None:
            if hasattr(api.state, "ops_write_service"):
                del api.state.ops_write_service


def create_app(
    *,
    performance_sink: PerformanceSink | None = None,
    path_manager: PathManager | None = None,
) -> FastAPI:
    from backend.api import dependencies

    paths = path_manager or dependencies.get_path_manager()
    app_version = getattr(paths, "version", None)
    if app_version is None:
        app_version = get_default_path_manager().version
    preview_instance_id = os.getenv("AI_GRADING_PREVIEW_INSTANCE_ID") or None
    preview_head = os.getenv("AI_GRADING_PREVIEW_HEAD") or None
    api = FastAPI(
        lifespan=_lifespan,
        title="AI 阅卷系统 API",
        version=app_version,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        responses={
            422: {
                "model": ErrorResponse,
                "description": "Invalid request",
            }
        },
    )
    api.state.path_manager = paths
    project_root = getattr(paths, "project_root", None)
    if project_root is None:
        project_root = PROJECT_ROOT
    mount_frontend(api, project_root / "frontend" / "dist")

    @api.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        status_code = 500
        performance_scope = (
            request_performance_scope(request_id)
            if performance_sink is not None
            else nullcontext(None)
        )
        with performance_scope as recorder:
            try:
                response = await call_next(request)
                status_code = response.status_code
            finally:
                elapsed_ms = (time.perf_counter() - started) * 1000
                LOGGER.info(
                    "api_request method=%s path=%s request_id=%s elapsed_ms=%.1f",
                    request.method,
                    request.url.path,
                    request_id,
                    elapsed_ms,
                )
                if recorder is not None:
                    try:
                        route = request.scope.get("route")
                        route_template = getattr(route, "path", None)
                        if not isinstance(route_template, str):
                            route_template = "<unmatched>"
                        record = recorder.finish(
                            method=request.method,
                            route_template=route_template,
                            status_code=status_code,
                            elapsed_ms=elapsed_ms,
                        )
                        performance_sink.record(record)
                    except Exception:
                        LOGGER.warning("api_performance_record_failed")
        response.headers["x-request-id"] = request_id
        return response

    @api.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "") or uuid4().hex
        if exc.status_code >= 500:
            LOGGER.warning(
                "api_error status=%s code=%s request_id=%s",
                exc.status_code,
                exc.code,
                request_id,
            )
        headers = dict(exc.headers)
        headers["x-request-id"] = request_id
        return JSONResponse(
            status_code=exc.status_code,
            headers=headers,
            content=ErrorResponse(
                error=ErrorPayload(
                    code=exc.code,
                    message=exc.message,
                    details=exc.details,
                    request_id=request_id,
                )
            ).model_dump(),
        )

    from backend.repositories.results import RubricUnreadableError

    @api.exception_handler(RubricUnreadableError)
    async def rubric_unreadable_handler(
        request: Request, exc: RubricUnreadableError
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "") or uuid4().hex
        return JSONResponse(
            status_code=409,
            headers={"x-request-id": request_id},
            content=ErrorResponse(
                error=ErrorPayload(
                    code="rubric_unreadable",
                    message=str(exc) or "评分依据文件无法读取",
                    request_id=request_id,
                )
            ).model_dump(),
        )

    @api.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        request_id = getattr(request.state, "request_id", "") or uuid4().hex
        return JSONResponse(
            status_code=422,
            headers={"x-request-id": request_id},
            content=ErrorResponse(
                error=ErrorPayload(
                    code="validation_error",
                    message="Invalid request",
                    details=_validation_error_details(exc),
                    request_id=request_id,
                )
            ).model_dump(),
        )

    @api.get(
        "/healthz",
        response_model=HealthResponse,
        response_model_exclude_none=True,
    )
    @api.get(
        "/api/healthz",
        response_model=HealthResponse,
        response_model_exclude_none=True,
    )
    def healthz() -> HealthResponse:
        return HealthResponse(
            version=app_version,
            data_root=str(paths.data_root),
            preview_instance_id=preview_instance_id,
            preview_head=preview_head,
        )

    from backend.api.routers import (
        ai_diagnostics_router,
        analytics_router,
        assembly_router,
        config_router,
        files_router,
        grading_router,
        graph_router,
        jobs_router,
        media_router,
        model_profiles_router,
        ops_router,
        question_bank_router,
        reports_router,
        results_center_router,
        review_router,
        scan_router,
        score_import_router,
        sessions_router,
        students_router,
        templates_router,
        training_router,
        workbench_router,
    )

    api.include_router(ai_diagnostics_router)
    api.include_router(analytics_router)
    api.include_router(assembly_router)
    api.include_router(config_router)
    api.include_router(files_router)
    api.include_router(grading_router)
    api.include_router(graph_router)
    api.include_router(jobs_router)
    api.include_router(media_router)
    api.include_router(model_profiles_router)
    api.include_router(ops_router)
    api.include_router(question_bank_router)
    api.include_router(reports_router)
    api.include_router(results_center_router)
    api.include_router(review_router)
    api.include_router(scan_router)
    api.include_router(score_import_router)
    api.include_router(sessions_router)
    api.include_router(students_router)
    api.include_router(templates_router)
    api.include_router(training_router)
    api.include_router(workbench_router)

    return api


app = create_app()
