"""Publish validated, read-only exam representations after committed writes."""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from threading import Lock
from typing import Any

from fastapi import Response
from starlette.concurrency import run_in_threadpool

from backend.api.exam_pages import ExamPageStore
from backend.api.routers.config import get_config_workspace
from backend.api.routers.workbench import initial_workbench
from backend.api.schemas.config import ConfigWorkspaceResponse
from backend.repositories.grading_database import open_grading_repositories
from backend.review.service import ReviewApplicationService
from backend.scan_grading.workspace import ScanGradingWorkspace
from backend.workbench.service import WorkbenchService
from integration.data_generation import has_version_coverage, read_live_row
from question_bank.services.question_read_service import QuestionBankReadService

_LOG = logging.getLogger("ai_grading.api")
_TERMINAL = frozenset({"succeeded", "failed", "cancelled"})


class ExamPagePublisher:
    def __init__(self, store: ExamPageStore, manager: Any):
        self.store = store
        self.paths = store.paths
        self.manager = manager
        self.lock = Lock()
        self.pending_lock = Lock()
        self.pending: set[int] = set()
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="exam-publication")

    async def after_write(self, request) -> None:
        route = getattr(request.scope.get("route"), "path", "")
        prefix = "/api/sessions/{session_id}"
        if not route.startswith(prefix):
            return
        action = route[len(prefix):]
        if action not in {
            "", "/restore", "/permanent", "/config", "/config/editor", "/config/sources",
            "/template", "/template/page-assignment", "/regions/commit", "/regions/snapshot/retry",
            "/review/questions/{question_id}/confirm", "/review/diagnoses/confirm",
            "/scan/preflight/decisions", "/scan-uploads/replacement/commit", "/scan-uploads/replacement/cancel",
            "/papers/{paper_id}/assignment/{action}", "/grading/runs/{run_id}/agent/{task_id}/reply",
        } and not action.startswith("/config/sources/"):
            return
        await run_in_threadpool(self.publish, int(request.path_params["session_id"]))

    def task_update(self, event) -> None:
        # The notification runs under the job store's lock. Never read or write there.
        if event and event[0] == "job" and isinstance(event[1], int):
            with self.pending_lock:
                if event[1] not in self.pending:
                    self.pending.add(event[1])
                    self.worker.submit(self._after_task, event[1])

    def _after_task(self, job_id: int) -> None:
        with self.pending_lock:
            self.pending.discard(job_id)
        try:
            job = read_live_row(self.paths.db_path, """
                SELECT json_extract(payload_json, '$.session_id') AS session_id
                FROM jobs WHERE id = ? AND status IN ('succeeded','failed','cancelled')
                AND json_valid(payload_json)
            """, (job_id,))
            if job and job["session_id"]:
                self.publish(int(job["session_id"]))
        except Exception:
            _LOG.warning("Could not refresh saved exam pages after a task")

    def publish(self, session_id: int) -> None:
        """A failed derived write must not turn a successful save into a retry."""
        with self.lock:
            try:
                db = open_grading_repositories(self.paths.db_path)
                session = db.sessions.get_grading_session(session_id)
                if not session or session.get("is_deleted"):
                    self._discard(session_id)
                    return
            except Exception:
                _LOG.warning("Could not resolve saved exam page scope")
                return
            try:
                self._config(db, session_id)
            except Exception:
                _LOG.warning("Could not publish exam configuration")
            try:
                self._home(db, session_id, session.get("curriculum_volume_id"))
            except Exception:
                _LOG.warning("Could not publish workbench")

    def _discard(self, session_id: int) -> None:
        folder = self.store.folder
        files = [folder / name for name in (f"config-{session_id}.page", "home.page", "scoped.page", "sessions.page")]
        self.store.files.unlink_many([path for path in files if path.is_file()])

    def _config(self, db, session_id: int) -> None:
        from backend.config_workspace.sources import ConfigSourceService

        paths = self.paths
        key = ("config", session_id, "")
        inputs = self.store.inputs(session_id, config=True)
        version = self.store.revision(key, inputs)
        payload = get_config_workspace(
            session_id, Response(), db, ConfigSourceService(paths.upload_config_dir), self.manager,
            paths.upload_config_dir, paths.qb_db_path,
        )
        job = payload["latest_job"]
        if job is not None and (job.status not in _TERMINAL or job.result.get("classification_running")):
            return
        body = ConfigWorkspaceResponse.model_validate(payload).model_dump_json(exclude_unset=True).encode()
        if inputs == self.store.inputs(session_id, config=True) and version == self.store.revision(key, inputs):
            self.store.write(key, inputs, version, body)

    def _home(self, db, session_id: int, volume: str | None) -> None:
        paths = self.paths
        inputs = self.store.inputs(session_id, config=False)
        key = ("home", session_id, "")
        version = self.store.revision(key, inputs)
        workspace = ScanGradingWorkspace(exams_root=paths.exams_dir, templates_root=paths.templates_dir,
                                         grading_db_path=paths.db_path, data_root=paths.data_root)
        service = WorkbenchService(db, ReviewApplicationService(db), self.manager)
        bank = QuestionBankReadService(paths.qb_db_path, data_root=paths.data_root)
        for scope in ("", volume) if volume else ("",):
            page = initial_workbench(
                session_id, scope or None, db, service, workspace, paths.reports_dir,
                paths.templates_dir, bank, None, None, landing=True,
            )
            home = json.loads(page.body)["home"]
            if (inputs != self.store.inputs(session_id, config=False)
                    or version != self.store.revision(key, inputs)):
                return
            self.store.write(("home", session_id, scope), inputs, version, page.body)
            if not scope:
                body = json.dumps(home["sessions"], ensure_ascii=False, separators=(",", ":")).encode()
                self.store.write(("sessions", 0, ""), inputs, version, body)


def _publisher(paths, manager):
    # No creation or regeneration of page data during startup.
    try:
        if (manager is None or manager.store.db_path != paths.db_path
                or not paths.data_root.is_dir() or not paths.qb_db_path.is_file()
                or not has_version_coverage(paths.db_path) or not has_version_coverage(paths.qb_db_path)):
            return None
        return ExamPagePublisher(ExamPageStore(paths), manager)
    except Exception:
        _LOG.warning("Could not enable saved exam pages")
        return None


@asynccontextmanager
async def publish_exam_pages(api, paths, manager):
    publisher = await run_in_threadpool(_publisher, paths, manager)
    if publisher is None:
        yield
        return

    api.state.exam_pages = publisher.store
    api.state.exam_publisher = publisher
    try:
        with api.state.task_updates.listen(publisher.task_update):
            yield
    finally:
        api.state.exam_pages = None
        api.state.exam_publisher = None
        await run_in_threadpool(publisher.worker.shutdown)
