"""In-process deadlines for the existing automatic storage reclaim operations."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar

if TYPE_CHECKING:
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobRecord, JobStore
    from path_manager import PathManager


LOGGER = logging.getLogger("ai_grading.api")
DOWNLOAD_RETENTION_SECONDS = 7 * 24 * 60 * 60
_RETRY_DELAYS = (60, 5 * 60)
_IMPORT_JOB_TYPES = frozenset({"question_import", "question_bank_sync"})
_PAPER_ASSET_JOBS = _IMPORT_JOB_TYPES | {"config_generation"}
_Category = Literal["downloads", "training_bundles", "session_scans", "import_uploads", "paper_deletes"]
_Key = int | str
_Notice = tuple[_Category, _Key, float] | None  # None: an import job settled.
_Result = TypeVar("_Result")


@dataclass
class ReclaimPass:
    deadlines: dict[_Key, float] = field(default_factory=dict)
    failed: set[_Key | None] = field(default_factory=set)
    blocked: set[_Key] = field(default_factory=set)

    def revisit_at(self, key: _Key, deadline: float) -> None:
        self.deadlines[key] = min(deadline, self.deadlines.get(key, deadline))


_RecycleUploads = Callable[..., list[dict[str, Any]]]
_FinishPaperDeletes = Callable[..., bool]


# Services and jobs construct their own instances. Route writes to the running
# app for their data root (files) or grading database (sessions and jobs).
_active: dict[Path, _Housekeeping] = {}


def schedule_storage_reclaim(
    owner_path: Path, category: _Category, key: _Key, deadline: float | None = None,
) -> None:
    owner = _active.get(owner_path.absolute())
    if owner is not None:
        owner.notify((category, key, time.time() if deadline is None else deadline))


def notify_storage_job_finished(
    db_path: Path, job: JobRecord, saved_result: dict[str, Any] | None = None,
) -> None:
    owner = _active.get(db_path.absolute())
    if owner is None:
        return
    if owner.recycle_import_uploads is not None:
        if job.job_type in _IMPORT_JOB_TYPES:
            owner.notify(None)
        raw_session_id = job.payload.get("session_id")
        if isinstance(raw_session_id, (int, str)):
            try:
                session_id = int(raw_session_id)
            except ValueError:
                pass
            else:
                if session_id > 0:
                    owner.notify(("session_scans", session_id, time.time()))

    if saved_result and saved_result.get("file_path"):
        from backend.files.service import JobFileService

        if JobFileService.should_consume(job):
            # Check the saved completion time and file mtime together in the reclaimer.
            owner.notify(("downloads", job.id, time.time() + DOWNLOAD_RETENTION_SECONDS))


def notify_storage_job_cancelled(store: JobStore, job_id: int) -> None:
    # Queued/paused work can reach its terminal state before its worker runs.
    owner = _active.get(store.db_path.absolute())
    if owner is None or owner.recycle_import_uploads is None:
        return
    try:
        job = store.get_job(job_id)
    except (OSError, sqlite3.Error):
        LOGGER.warning("storage_job_cancel_schedule_failed job_id=%s", job_id)
        return
    if job is not None and job.status == "cancelled":
        notify_storage_job_finished(store.db_path, job)


def _maintain_startup_files(paths: PathManager) -> None:
    from backend.files.service import obsolete_derived_files

    for db_path in (paths.db_path, paths.qb_db_path):
        try:
            wal = db_path.with_name(db_path.name + "-wal")
            if wal.stat().st_size:
                with closing(sqlite3.connect(db_path)) as connection:
                    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except FileNotFoundError:
            pass
        except (OSError, sqlite3.Error):
            LOGGER.warning("wal_checkpoint_failed")
    try:
        obsolete_derived_files(paths.data_root, apply=True)
    except Exception:
        LOGGER.warning("obsolete_derived_cleanup_failed")


async def _finish_worker(function: Callable[[], _Result]) -> _Result:
    worker = asyncio.create_task(asyncio.to_thread(function))
    try:
        return await asyncio.shield(worker)
    except asyncio.CancelledError:
        await worker
        raise


class _Housekeeping:
    def __init__(
        self, paths: PathManager, manager: JobManager, recycle_import_uploads: _RecycleUploads | None,
        finish_paper_deletes: _FinishPaperDeletes | None = None,
    ) -> None:
        self.paths = paths
        self.manager = manager
        self.recycle_import_uploads = recycle_import_uploads
        self.finish_paper_deletes = finish_paper_deletes
        self.loop = asyncio.get_running_loop()
        self.notices: asyncio.Queue[_Notice] = asyncio.Queue()
        self.pending: dict[tuple[_Category, _Key | None], tuple[float, int]] = {}
        self.blocked_uploads: set[_Key] = set()

    def notify(self, notice: _Notice) -> None:
        with suppress(RuntimeError):
            self.loop.call_soon_threadsafe(self.notices.put_nowait, notice)

    def _receive(self, notice: _Notice) -> None:
        if notice is None:
            for key in self.blocked_uploads:
                self.pending["import_uploads", key] = (time.time(), 0)
            self.blocked_uploads.clear()
            return
        category, key, deadline = notice
        if category in ("session_scans", "import_uploads") and self.recycle_import_uploads is None:
            return
        entry = (category, key)
        if category == "session_scans":
            # Activity can extend the current retention deadline. The release
            # check reads it again then. A session with no date is checked now.
            self.pending.setdefault(entry, (deadline, 0))
        else:
            previous, _ = self.pending.get(entry, (deadline, 0))
            self.pending[entry] = (min(previous, deadline), 0)

    def _reclaim(self, category: _Category, keys: tuple[_Key, ...] | None, plan: ReclaimPass) -> None:
        paths = self.paths
        cutoff = time.time() - DOWNLOAD_RETENTION_SECONDS
        if category == "downloads":
            from backend.files.service import JobFileService

            JobFileService(paths.reports_dir).reclaim_expired_files(
                self.manager.store, cutoff=cutoff, job_ids=keys, plan=plan,
            )
        elif category == "training_bundles":
            from question_bank.personalized_papers import PersonalizedPaperModule

            PersonalizedPaperModule(db_path=paths.qb_db_path, data_root=paths.data_root).reclaim_expired_batch_bundles(
                cutoff=cutoff, batch_ids=keys, plan=plan,
            )
        elif category == "session_scans":
            from backend.api.dependencies import get_scan_grading_workspace
            from backend.files.session_originals import release_stale_reviewed_session_scans
            from backend.repositories.grading_database import open_grading_repositories
            from backend.review.manual_review_service import ManualReviewService
            from backend.review.service import ReviewApplicationService

            db = open_grading_repositories(paths.db_path)
            workspace = get_scan_grading_workspace(
                db=db, manager=self.manager, exams_dir=paths.exams_dir,
                templates_dir=paths.templates_dir, data_root=paths.data_root,
                question_bank_db_path=paths.qb_db_path,
            )
            review_service = ReviewApplicationService(db, ManualReviewService(db))
            for item in release_stale_reviewed_session_scans(
                db, paths.data_root, workspace, review_service, session_ids=keys, plan=plan,
            ):
                LOGGER.info("session_scans_auto_released session_id=%s freed_bytes=%s",
                            item["session_id"], item["freed_bytes"])
        elif category == "import_uploads" and self.recycle_import_uploads is not None:
            for item in self.recycle_import_uploads(
                upload_ids=keys, plan=plan,
                imports_active=lambda: self.manager.store.has_active_job_types(_IMPORT_JOB_TYPES),
            ):
                LOGGER.info("import_upload_recycled upload_id=%s freed_bytes=%s",
                            item["upload_id"], item["freed_bytes"])
        elif category == "paper_deletes" and self.finish_paper_deletes is not None:
            if self.finish_paper_deletes(
                request_tokens=keys, plan=plan,
                asset_gate=lambda: self.manager.guard_asset_reclaim(_PAPER_ASSET_JOBS),
            ):
                self.manager.store.updates.publish(("question-bank", "paper-delete"))

    def _run_due(self, due: dict[_Category, dict[_Key | None, int]]) -> dict[_Category, ReclaimPass]:
        plans = {}
        for category, requests in due.items():
            plan = plans[category] = ReclaimPass()
            keys = None if None in requests else tuple(requests)
            try:
                self._reclaim(category, keys, plan)
            except Exception:
                LOGGER.warning("storage_reclaim_failed category=%s", category)
                plan.failed.update(requests)
        return plans

    async def run(self) -> None:
        now = time.time()
        categories: tuple[_Category, ...] = ("downloads", "training_bundles")
        if self.recycle_import_uploads is not None:
            categories += ("session_scans", "import_uploads")
        if self.finish_paper_deletes is not None:
            categories += ("paper_deletes",)
        self.pending.update({(category, None): (now, 0) for category in categories})
        await _finish_worker(lambda: _maintain_startup_files(self.paths))
        while True:
            while not self.notices.empty():
                self._receive(self.notices.get_nowait())
            next_date = min((when for when, _ in self.pending.values()), default=None)
            now = time.time()
            if next_date is None or next_date > now:
                timeout = None if next_date is None else next_date - now
                try:
                    self._receive(await asyncio.wait_for(self.notices.get(), timeout))
                except TimeoutError:
                    pass
                continue

            due: dict[_Category, dict[_Key | None, int]] = {}
            for entry, (when, attempts) in list(self.pending.items()):
                if when <= now:
                    category, key = entry
                    due.setdefault(category, {})[key] = attempts
                    del self.pending[entry]
            plans = await _finish_worker(lambda: self._run_due(due))
            # Apply the outcomes before reading notices that arrived during the pass.
            for category, plan in plans.items():
                self.blocked_uploads.update(plan.blocked)
                for key, deadline in plan.deadlines.items():
                    self._receive((category, key, deadline))
                for key in plan.failed:
                    attempts = due[category].get(key, 0)
                    if attempts < len(_RETRY_DELAYS):
                        retry_at = time.time() + _RETRY_DELAYS[attempts]
                        entry = (category, key)
                        scheduled, _ = self.pending.get(entry, (retry_at, 0))
                        self.pending[entry] = (min(scheduled, retry_at), attempts + 1)
                    else:
                        LOGGER.warning("storage_reclaim_retries_exhausted category=%s candidate=%s", category, key)


async def maintain_storage_housekeeping(
    paths: PathManager, manager: JobManager, *, recycle_import_uploads: _RecycleUploads | None,
    finish_paper_deletes: _FinishPaperDeletes | None = None,
) -> None:
    owner = _Housekeeping(paths, manager, recycle_import_uploads, finish_paper_deletes)
    keys = (paths.data_root.absolute(), paths.db_path.absolute())
    for key in keys:
        _active[key] = owner
    try:
        await owner.run()
    finally:
        for key in keys:
            if _active.get(key) is owner:
                del _active[key]
