from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Literal, TypeVar, overload
from uuid import NAMESPACE_URL, uuid4, uuid5

from backend.grading_workflow import (
    build_grading_plan, effective_preflight_papers, preflight_match_blockers, preflight_match_status,
    resolve_legacy_scan_matches,
)
from backend.scan_grading.grading_run_store import (
    ACTIVE_RUN_STATES, FINISHED_RUN_STATES, GradingRun, GradingRunStore,
    grading_run_outcome, grading_state_for_display, scan_batch_setting_key,
)
from integration.data_generation import live_results_token
from integration.result_cache import ResultCache, get_or_compute_versioned


_PREFLIGHT_VIEWS = ResultCache(16, max_bytes=16 * 1024 * 1024)
_Projection = TypeVar("_Projection")


class ScanGradingWorkspaceError(RuntimeError):
    """扫描批改工作区拒绝当前操作。"""


class FrozenUploadBatchError(ScanGradingWorkspaceError):
    """上传批次已冻结，不能再修改。"""


class UploadBatchRevisionError(ScanGradingWorkspaceError):
    """上传批次已被其他页面更新。"""


class InvalidScanUploadError(ScanGradingWorkspaceError):
    """上传文件类型、名称或摘要不符合要求。"""


class ScanUploadTooLargeError(ScanGradingWorkspaceError):
    """单个扫描文件超过允许大小。"""


class PendingScanIssuesError(ScanGradingWorkspaceError):
    """仍有异常卷，启动前尚未得到明确确认。"""


class ScanMatchConflictError(ScanGradingWorkspaceError):
    """答卷归属冲突必须先在扫描预检中解决。"""

    def __init__(self, message: str, conflicts: list[dict[str, Any]] | None = None):
        super().__init__(message)
        self.conflicts = conflicts or []


class GradingConfigChangedError(ScanGradingWorkspaceError):
    """暂停或终态运行所用的批改配置已经变化。"""


class ActiveScanAnalysisError(ScanGradingWorkspaceError):
    """当前上传批次仍有预检任务在运行。"""


class ScanPreflightOutdatedError(ScanGradingWorkspaceError):
    """新增答卷文件后预检结果已过期，必须重新预检。"""


class ScanReplacementCleanupIncompleteError(ScanGradingWorkspaceError):
    """新答卷已生效，但旧文件清理仍需安全重试。"""


class ScanReplacementCommitUncertainError(ScanGradingWorkspaceError):
    """旧回执没有记录阅卷数据库的提交结果。"""


LEGACY_REPLACEMENT_REVIEW_MESSAGE = "旧版替换在中途结束，提交结果待核对。请核对本场答卷和成绩。"


class ScanUploadActionUnavailable(ScanGradingWorkspaceError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class AppendRequiresFrozenError(ScanUploadActionUnavailable):
    def __init__(self):
        super().__init__("scan_append_requires_frozen_batch", "只有已冻结的答卷批次才能追加文件。")


class ScanGradingBlockedError(ScanGradingWorkspaceError):
    def __init__(self, blockers: list[dict[str, str]]):
        super().__init__(blockers[0]["message"])
        self.blockers = blockers


class ScanPreflightUnavailableError(ScanGradingWorkspaceError):
    """当前批次尚无可读取的预检记录。"""


class LegacyGradingModeError(ScanGradingWorkspaceError):
    """旧批改方式的历史运行只能查看，不能继续执行。"""


class GradingJobRunMismatchError(ScanGradingWorkspaceError):
    """The requested Job is no longer the one executing the current run."""


LEGACY_GRADING_MODE_MESSAGE = "旧批改方式已停用，请用 AI 批改重新开始未完成的部分"


class ScanGradingWorkspace:
    """隐藏上传文件、manifest 与后续扫描状态的会话级模块。"""

    _allowed_uploads = {
        ".pdf": "application/pdf",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
    }
    _upload_signatures = {
        ".pdf": b"%PDF-",
        ".jpg": b"\xff\xd8\xff",
        ".jpeg": b"\xff\xd8\xff",
        ".png": b"\x89PNG\r\n\x1a\n",
    }

    def __init__(
        self,
        *,
        exams_root: Path,
        templates_root: Path,
        grading_db_path: Path | None = None,
        job_manager: Any | None = None,
        data_root: Path | None = None,
        replacement_storage_paths: Callable[[int], list[str]] | None = None,
        replacement_check: Callable[[int], None] | None = None,
        replacement_reset: Callable[[int, str], object] | None = None,
        replacement_clear_links: Callable[[int], object] | None = None,
        config_fingerprint_resolver: Callable[[int, str], str] | None = None,
        incomplete_result_counter: Callable[[int], int] | None = None,
        incomplete_item_counter: Callable[[int], int] | None = None,
        max_file_bytes: int = 100 * 1024 * 1024,
    ) -> None:
        self.exams_root = Path(exams_root)
        self.templates_root = Path(templates_root)
        self.grading_db_path = Path(grading_db_path) if grading_db_path is not None else None
        self.job_manager = job_manager
        self.data_root = Path(data_root).resolve() if data_root is not None else None
        self.replacement_storage_paths = replacement_storage_paths
        self.replacement_check = replacement_check
        self.replacement_reset = replacement_reset
        self.replacement_clear_links = replacement_clear_links
        self.config_fingerprint_resolver = config_fingerprint_resolver
        self.incomplete_result_counter = incomplete_result_counter
        self.incomplete_item_counter = incomplete_item_counter
        self.max_file_bytes = int(max_file_bytes)

    def get_workspace(self, session_id: int) -> dict[str, Any]:
        with self._lock(session_id):
            replacement_recovery = None
            try:
                self._recover_replacement_commit(session_id)
            except ScanReplacementCleanupIncompleteError:
                replacement_recovery = "cleanup_pending"
            except ScanReplacementCommitUncertainError:
                replacement_recovery = "needs_review"
            manifest = (
                self._read_replacement_commit(session_id)["candidate"]
                if replacement_recovery == "cleanup_pending" else self._load_or_create_manifest(session_id)
            )
            scan_batch_id = str(manifest["batch_id"])
            grading_job = None if replacement_recovery else self._grading_job(session_id, scan_batch_id)
            run = None if replacement_recovery else self.get_grading_run(session_id, manifest=manifest, latest_job=grading_job)
            scan_job = None if replacement_recovery else self._scan_analysis_job(session_id, scan_batch_id)
            if manifest.get("enhance_images") is None and scan_job and scan_job.error != "job scheduling failed":
                manifest["enhance_images"] = bool(scan_job.payload.get("enhance_images", False))
            candidate = (
                self._load_replacement_manifest(session_id)
                if replacement_recovery is None and self._replacement_manifest_path(session_id).exists()
                else None
            )
            return {
                "session_id": int(session_id),
                "upload_batch": self._public_batch(manifest),
                "replacement_batch": self._public_batch(candidate) if candidate else None,
                "grading_run": run,
                "grading_job": self._grading_job_summary(grading_job, scan_batch_id),
                "scan_analysis_job": self._scan_analysis_job_summary(scan_job, scan_batch_id),
                "upload_actions": self._upload_actions(
                    session_id, manifest, candidate, run=run, scan_active=bool(
                        scan_job and scan_job.status in {"queued", "running"}),
                    grading_active=bool(grading_job and grading_job.status in {"queued", "running"}),
                    replacement_recovery=replacement_recovery,
                ),
                "replacement_recovery": replacement_recovery,
            }

    def get_grading_run(
        self, session_id: int, *, manifest: dict[str, Any] | None = None, latest_job=None,
    ) -> dict[str, Any] | None:
        if self.grading_db_path is None:
            return None
        store = GradingRunStore(self.grading_db_path)
        run = store.latest(int(session_id))
        if run is None:
            return None
        if manifest is None:
            manifest = self._load_or_create_manifest(session_id)
            latest_job = self._grading_job(session_id, str(manifest["batch_id"]))
        if not self._run_in_batch(run, manifest):
            return None
        raw = store.counts(run.id)
        counts = {key: raw[key] for key in ("graded", "grading", "pending", "skipped", "failed", "conflict", "total")}
        active_job = self._active_grading_job(session_id, latest_job)
        projected_state = self._run_state(run, active_job, latest_job=latest_job)
        incomplete = self._incomplete_result_summary(session_id) if projected_state in FINISHED_RUN_STATES else {
            "incomplete_result_count": 0, "incomplete_item_count": 0,
        }
        actions = self._run_actions(projected_state, counts, incomplete["incomplete_result_count"])
        if str(run.grading_mode) != "ai":
            actions = [action for action in actions if action == "cancel"]
        result: dict[str, Any] = {
            "run_id": run.id,
            "mode": run.grading_mode,
            "state": projected_state,
            "outcome": self._job_grading_outcome(latest_job) if projected_state == "completed" else None,
            "counts": counts,
            "allowed_actions": actions,
            **incomplete,
        }
        progress_job = active_job or latest_job
        phase_progress = progress_job.result.get("phase_progress") if progress_job else None
        if isinstance(phase_progress, dict) and phase_progress.get("run_id") == run.id:
            result["phase_progress"] = {
                "objective": phase_progress.get("objective"),
                "subjective": phase_progress.get("subjective"),
            }
        if active_job is not None:
            job = active_job
            result.update(
                {
                    "job_id": job.id,
                    "job_status": job.status,
                    "started_at": job.started_at,
                    "updated_at": job.updated_at,
                }
            )
        if counts["total"]:
            result["progress"] = (counts["total"] - counts["pending"] - counts["grading"]) / counts["total"]
        return result

    @staticmethod
    def _run_in_batch(run: GradingRun, manifest: dict[str, Any]) -> bool:
        return run.id > int(manifest.get("run_floor_id") or 0)

    def _run_state(self, run: GradingRun, active_job, *, latest_job) -> str:
        return grading_state_for_display(
            run.state, active_job.status if active_job else None,
            cancel_requested=bool(active_job and active_job.cancel_requested),
            cancelled=active_job is None and self._run_was_cancelled(run.session_id, run.id, latest_job),
        ) or run.state

    @staticmethod
    def _job_grading_outcome(job) -> str | None:
        if job and job.status == "succeeded" and job.result.get("state") == "completed":
            outcome = job.result.get("outcome")
            if outcome == "complete":
                return None
            return outcome or grading_run_outcome("completed", job.result.get("summary") or {})
        return None

    @staticmethod
    def _run_actions(state: str, counts: dict[str, int], incomplete_count: int) -> list[str]:
        if state in FINISHED_RUN_STATES:
            actions = ["retry_failed"] if counts["failed"] or incomplete_count else []
            return [*actions, "supplement_new_matches"]
        if state in {"paused", "interrupted"}:
            has_work = any(counts[status] for status in ("pending", "grading", "graded"))
            return ["resume", "cancel"] if has_work else ["cancel"]
        return {"running": ["pause", "cancel"], "pause_requested": ["cancel"]}.get(state, [])

    def _grading_control_job(self, control: dict[str, Any]):
        if self.job_manager is None:
            return None
        try:
            job_id = int(control.get("job_id") or 0)
        except (TypeError, ValueError):
            return None
        return self.job_manager.get(job_id) if job_id > 0 else None

    def _active_grading_job(self, session_id: int, latest_job=None):
        if latest_job is not None and latest_job.status in {"queued", "running"}:
            return latest_job
        if self.job_manager is None:
            return None
        jobs, _total = self.job_manager.list(
            session_id=int(session_id),
            job_types=("grading_run",),
            statuses=("queued", "running"),
            limit=1,
        )
        return jobs[0] if jobs else None

    def _grading_job(self, session_id: int, batch_id: str):
        if self.job_manager is None:
            return None
        jobs, _total = self.job_manager.list(
            session_id=int(session_id),
            job_types=("grading_run",),
            limit=100,
        )
        return next(
            (
                job
                for job in jobs
                if str(job.payload.get("scan_batch_id") or "") == batch_id
            ),
            None,
        )

    @staticmethod
    def _grading_job_summary(job, batch_id: str) -> dict[str, Any] | None:
        if job is None:
            return None
        return {
            "id": job.id,
            "status": job.status,
            "progress": job.progress,
            "updated_at": job.updated_at,
            "cancel_requested": job.cancel_requested,
            "scan_batch_id": str(batch_id),
            "run_state": (
                ScanGradingWorkspace._job_grading_outcome(job) or job.result.get("state")
                if job.status == "succeeded" else None
            ),
        }

    def _scan_analysis_job(self, session_id: int, batch_id: str, *, active_only: bool = False):
        if self.job_manager is None:
            return None
        statuses = ("queued", "running") if active_only else ()
        jobs, _total = self.job_manager.list(
            session_id=int(session_id),
            job_types=("scan_analysis",),
            statuses=statuses,
            limit=100,
        )
        return next(
            (
                job
                for job in jobs
                if str(job.payload.get("scan_batch_id") or "") == str(batch_id)
            ),
            None,
        )

    def _active_scan_analysis_job(
        self,
        session_id: int,
        batch_id: str | None = None,
    ):
        if batch_id is not None:
            return self._scan_analysis_job(session_id, batch_id, active_only=True)
        if self.job_manager is None:
            return None
        jobs, _total = self.job_manager.list(
            session_id=int(session_id),
            job_types=("scan_analysis",),
            statuses=("queued", "running"),
            limit=1,
        )
        return jobs[0] if jobs else None

    @staticmethod
    def _scan_analysis_job_summary(job, batch_id: str) -> dict[str, Any] | None:
        if job is None:
            return None
        return {
            "id": job.id,
            "status": job.status,
            "progress": job.progress,
            "updated_at": job.updated_at,
            "cancel_requested": job.cancel_requested,
            "scan_batch_id": str(batch_id),
        }

    def submit_scan_analysis(
        self,
        session_id: int,
        payload: dict[str, Any],
        *,
        expected_batch_id: str | None = None,
    ) -> Any:
        """Bind preflight submission to the current upload batch atomically."""
        if self.job_manager is None:
            raise ScanGradingWorkspaceError("scan analysis job manager is unavailable")
        with self._lock(session_id):
            self._require_no_replacement(session_id)
            self._require_no_active_scan_work(session_id)
            self._require_scan_sources(session_id)
            clean_payload = dict(payload)
            clean_payload["session_id"] = int(session_id)
            has_upload_batch = self.upload_batch_exists(session_id)
            if expected_batch_id is not None and not has_upload_batch:
                raise UploadBatchRevisionError("upload batch changed")
            if has_upload_batch:
                manifest = self._load_or_create_manifest(session_id)
                self._require_batch_id(manifest, expected_batch_id)
                if manifest["state"] != "frozen" or not manifest["files"]:
                    raise ScanGradingWorkspaceError("请先上传并冻结本批答卷。")
                clean_payload["exams_dir"] = str(self._batch_dir(session_id, manifest["batch_id"]) / "files")
                clean_payload["scan_batch_id"] = str(manifest["batch_id"])
                clean_payload["scan_upload_revision"] = int(manifest["revision"])
                chosen = self.batch_enhance_images(session_id, manifest)
                requested = bool(clean_payload.get("enhance_images", False))
                if chosen is not None and chosen != requested:
                    raise ScanGradingWorkspaceError("本批已固定图像处理方式，请沿用当前选择；新批次可重新选择。")
            job = self.job_manager.submit_unique_active("scan_analysis", clean_payload)
            if has_upload_batch and manifest.get("enhance_images") is None:
                manifest["enhance_images"] = requested
                self._write_manifest(session_id, manifest)
            return job

    def batch_enhance_images(self, session_id: int, manifest: dict[str, Any] | None = None) -> bool | None:
        manifest = manifest if manifest is not None else self._load_or_create_manifest(session_id)
        if isinstance(manifest.get("enhance_images"), bool):
            return manifest["enhance_images"]
        # Compatibility input: old batches stored this choice only in preflight.
        try:
            analysis = json.loads((self._session_dir(session_id) / "scan_analysis_latest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            analysis = None
        if not isinstance(analysis, dict) or str(analysis.get("scan_batch_id") or "") != str(manifest["batch_id"]):
            job = self._scan_analysis_job(session_id, str(manifest["batch_id"]))
            if job and job.error != "job scheduling failed":
                return bool(job.payload.get("enhance_images", False))
            return None
        return bool(analysis.get("enhance_images", False))

    def pause_grading_run(self, session_id: int, run_id: int) -> dict[str, Any]:
        if self.grading_db_path is None:
            raise ScanGradingWorkspaceError("grading run store is unavailable")

        with self._lock(session_id):
            manifest = self._load_or_create_manifest(session_id)
            job = self._active_grading_job(session_id)
            if run_id <= int(manifest.get("run_floor_id") or 0) or job is None or job.cancel_requested:
                raise ScanGradingWorkspaceError("grading run cannot be paused")
            store = GradingRunStore(self.grading_db_path)
            if not store.request_pause(int(session_id), int(run_id)):
                raise ScanGradingWorkspaceError("grading run cannot be paused")
            return self.get_grading_run(session_id)

    def cancel_grading_run(
        self,
        session_id: int,
        run_id: int,
        job_id: int | None,
    ) -> dict[str, Any]:
        with self._lock(session_id):
            run, _ = self._require_run(session_id, run_id)
            active_job = self._active_grading_job(session_id)
            batch_id = str(self._load_or_create_manifest(session_id)["batch_id"])
            latest_job = self._grading_job(session_id, batch_id)
            state = self._run_state(run, active_job, latest_job=latest_job)
            if state in (*ACTIVE_RUN_STATES, "cancel_requested"):
                if active_job.id != job_id:
                    raise GradingJobRunMismatchError("grading job does not belong to this run")
                self.job_manager.cancel(active_job.id)
            elif state in {"paused", "interrupted"}:
                store = GradingRunStore(self.grading_db_path)
                if state == "interrupted":
                    store.recover_interrupted(run, cancelled=True)
                receipt_job_id = latest_job.id if latest_job is not None else None
                if receipt_job_id is not None:
                    store.finish(run.run_token, "cancelled", job_id=receipt_job_id)
                else:
                    store.finish(run.run_token, "cancelled")
                    self._atomic_write_json(self._grading_control_path(session_id), {
                        "run_id": run.id, "job_id": None, "cancel_requested": True,
                        "cancel_confirmed": True, "updated_at": self._now(),
                    })
                from backend.files.storage_housekeeping import schedule_storage_reclaim

                schedule_storage_reclaim(self.grading_db_path, "session_scans", session_id)
            elif state != "cancelled":
                raise ScanGradingWorkspaceError("grading run cannot be cancelled")
            return self.get_grading_run(session_id)

    def prepare_resume(self, session_id: int, run_id: int) -> dict[str, Any]:
        self._require_original_pages(session_id)
        run, counts = self._require_run(session_id, run_id)
        if str(run.grading_mode) != "ai":
            raise LegacyGradingModeError(LEGACY_GRADING_MODE_MESSAGE)
        batch_id = str(self._load_or_create_manifest(session_id)["batch_id"])
        state = self._run_state(run, self._active_grading_job(session_id),
                                latest_job=self._grading_job(session_id, batch_id))
        if "resume" not in self._run_actions(state, counts, 0):
            raise ScanGradingWorkspaceError("grading run cannot resume")
        self._require_current_config(session_id, run)
        if state == "interrupted":
            store = GradingRunStore(self.grading_db_path)
            store.recover_interrupted(run)
            store.finish(run.run_token, "paused")
        payload = {
            "session_id": int(session_id),
            "grading_mode": run.grading_mode,
            "failed_only": False,
            "enhance_images": bool(self.batch_enhance_images(session_id)),
            "resume_run_id": run.id,
        }
        return payload

    def _require_current_config(self, session_id: int, run: Any) -> None:
        if self.config_fingerprint_resolver is None:
            raise GradingConfigChangedError("grading configuration cannot be verified")
        try:
            current = self.config_fingerprint_resolver(
                int(session_id),
                str(run.grading_mode),
            )
        except Exception as exc:
            raise GradingConfigChangedError(
                "grading configuration cannot be verified"
            ) from exc
        if str(current) != str(run.config_fingerprint):
            raise GradingConfigChangedError("grading configuration changed")

    def _has_retryable_incomplete_results(self, session_id: int) -> bool:
        return self._incomplete_result_summary(session_id)["incomplete_result_count"] > 0

    def _incomplete_result_summary(self, session_id: int) -> dict[str, int]:
        summary = {"incomplete_result_count": 0, "incomplete_item_count": 0}
        if self.incomplete_result_counter is not None:
            try:
                summary["incomplete_result_count"] = int(
                    self.incomplete_result_counter(int(session_id))
                )
            except Exception:
                summary["incomplete_result_count"] = 0
        if self.incomplete_item_counter is not None:
            try:
                summary["incomplete_item_count"] = int(
                    self.incomplete_item_counter(int(session_id))
                )
            except Exception:
                summary["incomplete_item_count"] = 0
        return summary

    def prepare_failed_retry(self, session_id: int, run_id: int) -> dict[str, Any]:
        self._require_original_pages(session_id)
        run, counts = self._require_run(session_id, run_id)
        if str(run.grading_mode) != "ai":
            raise LegacyGradingModeError(LEGACY_GRADING_MODE_MESSAGE)
        batch_id = str(self._load_or_create_manifest(session_id)["batch_id"])
        state = self._run_state(run, self._active_grading_job(session_id),
                                latest_job=self._grading_job(session_id, batch_id))
        incomplete_count = int(
            state in FINISHED_RUN_STATES and not counts["failed"] and self._has_retryable_incomplete_results(session_id)
        )
        if "retry_failed" not in self._run_actions(state, counts, incomplete_count):
            raise ScanGradingWorkspaceError("grading run has no retryable failures")
        payload = {
            "session_id": int(session_id),
            "grading_mode": run.grading_mode,
            "failed_only": True,
            "enhance_images": bool(self.batch_enhance_images(session_id)),
            "source_run_id": run.id,
        }
        return payload

    def prepare_supplement(self, session_id: int, run_id: int) -> dict[str, Any]:
        self._require_original_pages(session_id)
        run, counts = self._require_run(session_id, run_id)
        if str(run.grading_mode) != "ai":
            raise LegacyGradingModeError(LEGACY_GRADING_MODE_MESSAGE)
        manifest = self._load_or_create_manifest(session_id)
        state = self._run_state(run, self._active_grading_job(session_id),
                                latest_job=self._grading_job(session_id, str(manifest["batch_id"])))
        if "supplement_new_matches" not in self._run_actions(state, counts, 0):
            raise ScanGradingWorkspaceError("grading run cannot be supplemented")
        self._require_current_config(session_id, run)
        if manifest.get("state") != "frozen":
            raise ScanGradingWorkspaceError("scan upload batch is not frozen")
        if self._active_scan_analysis_job(session_id, str(manifest["batch_id"])) is not None:
            raise ActiveScanAnalysisError("预检正在运行，请等待结束。")
        preflight = self.get_preflight(session_id)
        if preflight.get("input_changed"):
            raise ScanPreflightOutdatedError(
                "scan input changed after the latest preflight"
            )
        if preflight["grading_blockers"]:
            raise ScanGradingBlockedError(preflight["grading_blockers"])
        payload = {
            "session_id": int(session_id),
            "grading_mode": run.grading_mode,
            "failed_only": False,
            "supplement_only": True,
            "supplement_run_id": run.id,
            "enhance_images": bool(self.batch_enhance_images(session_id)),
        }
        return payload

    def submit_resume(self, session_id: int, run_id: int) -> Any:
        if self.job_manager is None:
            raise ScanGradingWorkspaceError("grading job manager is unavailable")
        with self._lock(session_id):
            self._require_no_replacement(session_id)
            payload = self.prepare_resume(session_id, run_id)
            manifest = self._load_or_create_manifest(session_id)
            payload["scan_batch_id"] = str(manifest["batch_id"])
            if manifest.get("state") == "frozen":
                payload["exams_dir"] = str(self.frozen_scan_dir(session_id))
            job = self.job_manager.submit_unique_active("grading_run", payload)
            self._clear_grading_control(session_id, run_id)
            return job

    def submit_failed_retry(self, session_id: int, run_id: int) -> Any:
        if self.job_manager is None:
            raise ScanGradingWorkspaceError("grading job manager is unavailable")
        with self._lock(session_id):
            self._require_no_replacement(session_id)
            payload = self.prepare_failed_retry(session_id, run_id)
            manifest = self._load_or_create_manifest(session_id)
            payload["scan_batch_id"] = str(manifest["batch_id"])
            return self.job_manager.submit_unique_active("grading_run", payload)

    def submit_supplement(self, session_id: int, run_id: int) -> Any:
        if self.job_manager is None:
            raise ScanGradingWorkspaceError("grading job manager is unavailable")
        with self._lock(session_id):
            self._require_no_replacement(session_id)
            payload = self.prepare_supplement(session_id, run_id)
            manifest = self._load_or_create_manifest(session_id)
            payload["scan_batch_id"] = str(manifest["batch_id"])
            payload["exams_dir"] = str(self.frozen_scan_dir(session_id))
            return self.job_manager.submit_unique_active("grading_run", payload)

    def prepare_start(
        self,
        session_id: int,
        *,
        grading_mode: Literal["ai"],
        upload_revision: int,
        decision_revision: int,
        confirm_pending_issues: bool,
        max_workers: int | None,
        requests_per_minute: int | None,
        expected_batch_id: str | None = None,
    ) -> dict[str, Any]:
        manifest = self._load_or_create_manifest(session_id)
        self._require_batch_id(manifest, expected_batch_id)
        self._require_revision(manifest, upload_revision)
        plan, binding, snapshot = self._start_plan(session_id, grading_mode, manifest, restore_legacy=True)
        if decision_revision != plan["decision_revision"]:
            raise UploadBatchRevisionError("preflight decision revision changed")
        if plan["blockers"]:
            raise ScanGradingBlockedError(plan["blockers"])
        if plan["counts"]["skipped_papers"] > 0 and not confirm_pending_issues:
            raise PendingScanIssuesError("pending scan issues require confirmation")
        # The worker reads the persisted decisions for this analysis identity.
        self._read_decision_state(session_id, *snapshot)
        payload: dict[str, Any] = {
            "session_id": int(session_id),
            "grading_mode": "ai",
            "failed_only": False,
            **binding,
            "scan_batch_id": manifest["batch_id"],
            "exams_dir": str(self._batch_dir(session_id, manifest["batch_id"]) / "files"),
        }
        if max_workers is not None:
            payload["max_workers"] = int(max_workers)
        if requests_per_minute is not None:
            payload["requests_per_minute"] = int(requests_per_minute)
        return payload

    @contextmanager
    def assistant_grading_inputs(self, session_id: int, *, confirm_pending_issues: bool):
        """Use the current frozen preflight without opening a model job."""
        from backend.answer_regions.answer_region_session_lock import get_answer_region_session_lock
        from backend.config_workspace.locks import session_config_lock

        config_dir = (self.data_root or self.exams_root.parent) / "config" / "uploaded"
        with (self._lock(session_id), get_answer_region_session_lock(self._session_dir(session_id)),
              session_config_lock(config_dir, session_id)):
            manifest = self._load_or_create_manifest(session_id)
            job = self._grading_job(session_id, str(manifest["batch_id"]))
            run = GradingRunStore(self.grading_db_path).latest(int(session_id)) if self.grading_db_path else None
            active = self._active_grading_job(session_id, job)
            if active or (run and self._run_in_batch(run, manifest) and
                          self._run_state(run, None, latest_job=job) not in (*FINISHED_RUN_STATES, "cancelled")):
                raise ScanGradingWorkspaceError("本场已有批改运行，请先结束该运行。")
            plan, binding, snapshot = self._start_plan(
                session_id, "ai", manifest, allow_existing_run=True,
            )
            if plan["blockers"]:
                raise ScanGradingBlockedError(plan["blockers"])
            if plan["counts"]["skipped_papers"] and not confirm_pending_issues:
                raise PendingScanIssuesError("仍有异常答卷，请先处理或确认跳过。")
            analysis, identity = snapshot
            decisions = self._read_decision_state(session_id, analysis, identity, persist=False)
            yield {
                **binding,
                "scan_batch_id": str(manifest["batch_id"]),
                "upload_revision": int(manifest["revision"]),
                "analysis_identity": identity,
                "decision_revision": int(decisions["revision"]),
            }, analysis, decisions["internal_decisions"]

    def preview_plan(self, session_id: int, mode: Literal["ai", "manual"]) -> dict[str, Any]:
        with self._lock(session_id):
            manifest = self._load_or_create_manifest(session_id)
            plan, _binding, _snapshot = self._start_plan(session_id, mode, manifest)
            return plan

    def _start_plan(
        self, session_id: int, mode: Literal["ai", "manual"], manifest: dict[str, Any],
        *, restore_legacy: bool = False, allow_existing_run: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any], tuple[dict[str, Any], str]]:
        from backend.config_workspace.publish import load_editor_config
        from backend.question_id_contract import canonicalize_grading_config_payload
        from backend.repositories.grading_database import open_grading_repositories
        from backend.scan_grading.paper_assignment import graded_paper_assignments

        self._require_no_replacement(session_id)
        batch_id = str(manifest["batch_id"])
        if mode == "ai" and not allow_existing_run:
            job = self._grading_job(session_id, batch_id)
            if (self.get_grading_run(session_id, manifest=manifest, latest_job=job) is not None
                    or (job and job.status in {"queued", "running", "paused", "succeeded"})):
                raise ScanGradingWorkspaceError("本批答卷已有 AI 批改任务，请查看当前批改进度。")
        if manifest["state"] != "frozen":
            raise ScanGradingWorkspaceError("请先上传答卷并运行预检。")
        if self._active_scan_analysis_job(session_id, batch_id) is not None:
            raise ActiveScanAnalysisError("预检正在运行，请等待结束。")
        self._require_original_pages(session_id, restore_legacy=restore_legacy)
        snapshot = self._read_analysis(session_id, manifest=manifest)
        analysis, _identity = snapshot
        if self._preflight_input_changed(manifest, analysis):
            raise ScanPreflightOutdatedError("scan input changed after the latest preflight")
        if self.grading_db_path is None:
            raise GradingConfigChangedError("grading configuration binding cannot be verified")
        db = open_grading_repositories(self.grading_db_path)
        try:
            config = load_editor_config(db, session_id)
            rubric = canonicalize_grading_config_payload(config.payload)["rubric"]
        except (KeyError, OSError, TypeError, ValueError) as exc:
            raise GradingConfigChangedError("grading configuration binding cannot be verified") from exc
        saved_revision = analysis.get("config_revision")
        if saved_revision != config.revision and not _legacy_preflight_config_matches(
            saved_revision, config.session, config.payload,
        ):
            raise GradingConfigChangedError("scan preflight grading configuration changed")
        current_template = self._require_current_preflight_template(session_id, analysis=analysis, db=db)
        stored_template = db.templates.get_session_template(session_id)
        if stored_template is None or stored_template["id"] != current_template.template_id:
            raise GradingConfigChangedError("grading template binding cannot be verified")
        preflight, match_status = self._preflight_payload(session_id, manifest, snapshot, read_only=True)
        blockers = list(preflight["grading_blockers"])
        if mode == "ai" and any(row["student_id"] is None for row in graded_paper_assignments(db, session_id)):
            blockers.append({"code": "unclaimed_graded_papers",
                             "message": "本场有待认领或已弃用答卷，原批改资料需保留。可补批其他答卷。"})
        plan = build_grading_plan(
            session_id=session_id, mode=mode, scan_batch_id=batch_id, upload_revision=manifest["revision"],
            preflight=preflight, match_status=match_status, rubric=rubric,
            teacher_locks=db.reviews.list_teacher_score_locks(session_id, batch_id),
            objective_regions=db.templates.list_answer_regions(session_id), blockers=blockers,
        )
        return plan, {
            "enhance_images": bool(analysis.get("enhance_images", False)),
            "config_revision": config.revision,
            "expected_rubric_path": str(config.session["rubric_path"]),
            "expected_answer_key_path": str(config.session["answer_key_path"]),
            "expected_template_id": current_template.template_id,
            "expected_front_template_path": str(stored_template["front_template_path"]),
            "expected_back_template_path": str(stored_template["back_template_path"]),
        }, snapshot

    def submit_start(
        self,
        session_id: int,
        *,
        grading_mode: Literal["ai"],
        upload_revision: int,
        decision_revision: int,
        confirm_pending_issues: bool,
        max_workers: int | None,
        requests_per_minute: int | None,
        expected_batch_id: str | None = None,
    ) -> Any:
        """Validate the current batch and create its only active job atomically."""
        if self.job_manager is None:
            raise ScanGradingWorkspaceError("grading job manager is unavailable")
        from backend.answer_regions.answer_region_session_lock import get_answer_region_session_lock

        with self._lock(session_id):
            with get_answer_region_session_lock(self._session_dir(session_id)):
                payload = self.prepare_start(
                    session_id,
                    grading_mode=grading_mode,
                    upload_revision=upload_revision,
                    decision_revision=decision_revision,
                    confirm_pending_issues=confirm_pending_issues,
                    max_workers=max_workers,
                    requests_per_minute=requests_per_minute,
                    expected_batch_id=expected_batch_id,
                )
                from backend.jobs.store import GradingSubmissionChangedError

                try:
                    job, created = self.job_manager.submit_idempotent_scan_start(
                        payload
                    )
                except GradingSubmissionChangedError as exc:
                    raise GradingConfigChangedError(
                        "grading configuration or template changed"
                    ) from exc
                if not created:
                    raise ScanGradingWorkspaceError(
                        "grading submission was already accepted"
                    )
                return job

    def start_new_upload_batch(self, session_id: int) -> dict[str, Any]:
        from backend.files.storage_ledger import track_storage_paths
        with track_storage_paths(self.data_root or self.exams_root.parent, self._session_dir(session_id)):
            with self._lock(session_id):
                self._require_no_replacement(session_id)
                self._require_no_active_scan_work(session_id)
                self._require_scan_sources(session_id)
                previous_manifest = self._load_or_create_manifest(session_id)
                if not self._manifest_path(session_id).exists():
                    self._write_manifest(session_id, previous_manifest)
                run_floor_id = int(previous_manifest.get("run_floor_id") or 0)
                if self.grading_db_path is not None:
                    latest_run = GradingRunStore(self.grading_db_path).latest(int(session_id))
                    if latest_run is not None:
                        run_floor_id = max(run_floor_id, latest_run.id)
                manifest = {
                    "batch_id": uuid4().hex,
                    "revision": 0,
                    "state": "draft",
                    "files": [],
                    "frozen_at": None,
                    "run_floor_id": run_floor_id,
                }
                history_dir = (
                    self._session_dir(session_id)
                    / "scan_history"
                    / str(previous_manifest["batch_id"])
                )
                archive_pairs = []
                for name in (
                    "scan_analysis_latest.json",
                    "scan_decisions_state.json",
                    "scan_manual_decisions_latest.json",
                ):
                    source = self._session_dir(session_id) / name
                    if source.exists():
                        archive_pairs.append((source, history_dir / name))
                if any(target.exists() for _source, target in archive_pairs):
                    raise ScanGradingWorkspaceError("scan batch archive already exists")
                transition = {
                    "version": 2,
                    "previous_batch_id": str(previous_manifest["batch_id"]),
                    "previous_manifest": previous_manifest,
                    "next_manifest": manifest,
                    "archive_files": [source.name for source, _target in archive_pairs],
                }
                self._atomic_write_json(self._transition_path(session_id), transition)
                try:
                    if archive_pairs:
                        history_dir.mkdir(parents=True, exist_ok=True)
                    for source, target in archive_pairs:
                        os.replace(source, target)
                    self._write_manifest(session_id, manifest)
                    self._record_batch_boundary(session_id, manifest)
                    self._transition_path(session_id).unlink()
                except Exception as exc:
                    try:
                        committed = self._recover_batch_transition(session_id)
                    except ScanGradingWorkspaceError:
                        raise
                    if committed:
                        return self._public_batch(manifest)
                    raise ScanGradingWorkspaceError("scan batch archive failed") from exc
                return self._public_batch(manifest)

    def _require_run(self, session_id: int, run_id: int):
        if self.grading_db_path is None:
            raise ScanGradingWorkspaceError("grading run store is unavailable")
        from backend.scan_grading.grading_run_store import GradingRunStore

        store = GradingRunStore(self.grading_db_path)
        run = store.get_run(int(run_id))
        if run is None or run.session_id != int(session_id):
            raise ScanGradingWorkspaceError("grading run was not found")
        manifest = self._load_or_create_manifest(session_id)
        latest = store.latest(int(session_id))
        if (
            run.id <= int(manifest.get("run_floor_id") or 0)
            or latest is None
            or latest.id != run.id
        ):
            raise ScanGradingWorkspaceError("grading run does not belong to the current batch")
        return run, store.counts(run.id)

    def upload_batch_exists(self, session_id: int) -> bool:
        return self._manifest_path(session_id).is_file()

    def add_upload(
        self,
        session_id: int,
        *,
        filename: str,
        media_type: str,
        source: BinaryIO,
        expected_batch_id: str | None = None,
        replacement: bool = False,
        append: bool = False,
    ) -> dict[str, Any]:
        from backend.files.storage_ledger import track_storage_paths
        with track_storage_paths(self.data_root or self.exams_root.parent, self._session_dir(session_id), self.exams_root / f"session_{session_id}"):
            if replacement and append:
                raise ScanGradingWorkspaceError("conflicting upload modes")
            with self._lock(session_id):
                manifest = self._upload_target(session_id, replacement=replacement,
                                               create=replacement and expected_batch_id is None)
                self._require_batch_id(manifest, expected_batch_id)
                if append:
                    self._require_appendable(session_id, manifest)
                else:
                    self._require_draft(manifest)
                safe_name = Path(str(filename or "")).name
                suffix = Path(safe_name).suffix.lower()
                if self._allowed_uploads.get(suffix) != str(media_type or "").lower():
                    raise InvalidScanUploadError("scan upload metadata is invalid")

                batch_dir = self._batch_dir(session_id, manifest["batch_id"])
                files_dir = batch_dir / "files"
                files_dir.mkdir(parents=True, exist_ok=True)
                temporary_path: Path | None = None
                calculated = hashlib.sha256()
                header = bytearray()
                size = 0
                try:
                    with tempfile.NamedTemporaryFile(
                        mode="wb",
                        dir=files_dir,
                        prefix=".upload-",
                        suffix=".tmp",
                        delete=False,
                    ) as temporary:
                        temporary_path = Path(temporary.name)
                        while True:
                            chunk = source.read(1024 * 1024)
                            if not chunk:
                                break
                            if len(header) < 8:
                                header.extend(chunk[: 8 - len(header)])
                            calculated.update(chunk)
                            size += len(chunk)
                            if size > self.max_file_bytes:
                                raise ScanUploadTooLargeError("scan upload is too large")
                            temporary.write(chunk)
                        temporary.flush()
                        os.fsync(temporary.fileno())
                    if not bytes(header).startswith(self._upload_signatures[suffix]):
                        raise InvalidScanUploadError(
                            "scan upload content does not match its declared type"
                        )
                    digest = calculated.hexdigest()
                    duplicate = next(
                        (item for item in manifest["files"] if item["sha256"] == digest),
                        None,
                    )
                    if duplicate is not None:
                        return {"duplicate": True, "file": self._public_file(duplicate)}
                    storage_name = f"{digest}{suffix}"
                    os.replace(temporary_path, files_dir / storage_name)
                    temporary_path = None
                finally:
                    if temporary_path is not None:
                        temporary_path.unlink(missing_ok=True)

                item = {
                    "id": uuid4().hex,
                    "name": safe_name,
                    "media_type": str(media_type or "application/octet-stream"),
                    "size_bytes": size,
                    "sha256": digest,
                    "storage_name": storage_name,
                    "added_at": self._now(),
                }
                if append:
                    item["appended"] = True
                    item["added_revision"] = manifest["revision"] + 1
                manifest["files"].append(item)
                manifest["revision"] += 1
                self._write_target_manifest(session_id, manifest, replacement=replacement)
                return {"duplicate": False, "file": self._public_file(item)}

    def freeze_uploads(
        self, session_id: int, *, expected_revision: int, expected_batch_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock(session_id):
            manifest = self._upload_target(session_id, replacement=False)
            self._require_batch_id(manifest, expected_batch_id)
            if manifest["state"] == "frozen" and manifest.get("frozen_from_revision") == expected_revision:
                return self._public_batch(manifest)
            self._require_draft(manifest)
            self._require_revision(manifest, expected_revision)
            if not manifest["files"]:
                raise ScanGradingWorkspaceError("upload batch is empty")
            manifest["state"] = "frozen"
            manifest["frozen_at"] = self._now()
            manifest["frozen_from_revision"] = expected_revision
            manifest["revision"] += 1
            self._write_manifest(session_id, manifest)
            return self._public_batch(manifest)

    def remove_upload(
        self,
        session_id: int,
        upload_id: str,
        *,
        expected_revision: int,
        expected_batch_id: str | None = None,
        replacement: bool = False,
        append: bool = False,
    ) -> dict[str, Any]:
        from backend.files.storage_ledger import track_storage_paths
        with track_storage_paths(self.data_root or self.exams_root.parent, self._session_dir(session_id), self.exams_root / f"session_{session_id}"):
            with self._lock(session_id):
                manifest = self._upload_target(session_id, replacement=replacement)
                if append:
                    self._require_appendable(session_id, manifest)
                else:
                    self._require_draft(manifest)
                self._require_batch_id(manifest, expected_batch_id)
                self._require_revision(manifest, expected_revision)
                removed = next(
                    (item for item in manifest["files"] if item["id"] == str(upload_id)),
                    None,
                )
                if removed is None:
                    raise ScanGradingWorkspaceError("upload file was not found")
                if append and upload_id not in self._removable_appended_ids(session_id, manifest):
                    raise FrozenUploadBatchError(
                        "只有尚未纳入预检的新增文件可以移除。"
                    )
                manifest["files"] = [
                    item for item in manifest["files"] if item["id"] != str(upload_id)
                ]
                manifest["revision"] += 1
                self._write_target_manifest(session_id, manifest, replacement=replacement)
                self._stored_file(session_id, manifest, removed).unlink(missing_ok=True)
                return self._public_batch(manifest)

    def clear_uploads(
        self,
        session_id: int,
        *,
        expected_revision: int,
        expected_batch_id: str | None = None,
        replacement: bool = False,
    ) -> dict[str, Any]:
        from backend.files.storage_ledger import track_storage_paths
        with track_storage_paths(self.data_root or self.exams_root.parent, self._session_dir(session_id), self.exams_root / f"session_{session_id}"):
            with self._lock(session_id):
                manifest = self._upload_target(session_id, replacement=replacement)
                self._require_draft(manifest)
                self._require_batch_id(manifest, expected_batch_id)
                self._require_revision(manifest, expected_revision)
                removed = list(manifest["files"])
                manifest["files"] = []
                manifest["revision"] += 1
                self._write_target_manifest(session_id, manifest, replacement=replacement)
                for item in removed:
                    self._stored_file(session_id, manifest, item).unlink(missing_ok=True)
                return self._public_batch(manifest)

    def begin_replacement_upload(self, session_id: int) -> dict[str, Any]:
        with self._lock(session_id):
            return self._public_batch(self._upload_target(session_id, replacement=True, create=True))

    def cancel_replacement_upload(self, session_id: int, *, expected_batch_id: str | None = None) -> None:
        from backend.files.storage_ledger import track_storage_paths
        with track_storage_paths(self.data_root or self.exams_root.parent, self._session_dir(session_id), self.exams_root / f"session_{session_id}"):
            with self._lock(session_id):
                if self._replacement_commit_path(session_id).exists():
                    journal = self._read_replacement_commit(session_id)
                    if self._replacement_committed(session_id, journal):
                        raise ScanUploadActionUnavailable(
                            "scan_replacement_recovery_required", "已确认的答卷替换仍在收尾，请刷新工作区。"
                        )
                    self._discard_replacement_commit(session_id, journal)
                path = self._replacement_manifest_path(session_id)
                if not path.exists():
                    return
                manifest = self._load_replacement_manifest(session_id)
                self._require_batch_id(manifest, expected_batch_id)
                shutil.rmtree(
                    self._batch_dir(session_id, str(manifest["batch_id"])),
                    ignore_errors=True,
                )
                path.unlink(missing_ok=True)
                if self.grading_db_path is not None:
                    from backend.files.storage_housekeeping import schedule_storage_reclaim

                    schedule_storage_reclaim(self.grading_db_path, "session_scans", session_id)

    def _upload_target(self, session_id: int, *, replacement: bool, create: bool = False) -> dict[str, Any]:
        if not replacement:
            self._require_no_replacement(session_id)
            manifest = self._load_or_create_manifest(session_id)
            if manifest["state"] == "draft":
                self._require_no_active_scan_work(session_id)
                self._require_scan_sources(session_id)
            return manifest
        if self._replacement_commit_path(session_id).exists():
            raise ScanUploadActionUnavailable(
                "scan_replacement_recovery_required", "已确认的答卷替换仍在收尾，请刷新工作区。"
            )
        self._require_no_active_scan_work(session_id)
        if create:
            return self._load_or_create_replacement_manifest(session_id)
        return self._load_replacement_manifest(session_id)

    def commit_replacement_upload(
        self,
        session_id: int,
        *,
        expected_revision: int,
        expected_batch_id: str | None = None,
        enhance_images: bool | None = None,
    ) -> dict[str, Any]:
        from backend.files.session_cleanup import SessionDerivedTrainingDataExists
        from backend.repositories.sessions import SessionDeletionActiveWork

        with self._lock(session_id):
            if self._replacement_commit_path(session_id).exists():
                journal = self._read_replacement_commit(session_id)
                candidate = journal["candidate"]
                self._require_batch_id(candidate, expected_batch_id)
                if candidate["revision"] != expected_revision + 1:
                    raise UploadBatchRevisionError("replacement batch changed")
                if self._replacement_committed(session_id, journal):
                    return self._finish_replacement_commit(session_id, journal)
                self._discard_replacement_commit(session_id, journal)
            self._require_no_active_scan_work(session_id)
            candidate = self._load_replacement_manifest(session_id)
            self._require_draft(candidate)
            self._require_batch_id(candidate, expected_batch_id)
            self._require_revision(candidate, expected_revision)
            if not candidate["files"]:
                raise ScanGradingWorkspaceError("replacement upload batch is empty")
            if self.replacement_reset is None:
                raise ScanGradingWorkspaceError("replacement reset is unavailable")
            if self.replacement_check is not None:
                self.replacement_check(session_id)
            old = self._load_or_create_manifest(session_id)
            pending_storage_paths = (
                self._normalize_cleanup_paths(
                    self.replacement_storage_paths(session_id)
                )
                if self.replacement_storage_paths is not None
                else []
            )
            candidate = {
                **candidate,
                "state": "frozen",
                "frozen_at": self._now(),
                "revision": int(candidate["revision"]) + 1,
            }
            if enhance_images is not None:
                candidate["enhance_images"] = enhance_images
            journal = {
                "version": 2,
                "old_batch_id": str(old["batch_id"]),
                "candidate": candidate,
                "pending_storage_paths": pending_storage_paths,
            }
            self._atomic_write_json(self._replacement_commit_path(session_id), journal)
            try:
                self.replacement_reset(session_id, str(candidate["batch_id"]))
            except (SessionDeletionActiveWork, SessionDerivedTrainingDataExists):
                self._discard_replacement_commit(session_id, journal)
                raise
            except Exception as exc:
                if self._replacement_committed(session_id, journal):
                    raise ScanReplacementCleanupIncompleteError("replacement cleanup is incomplete") from exc
                self._discard_replacement_commit(session_id, journal)
                raise
            return self._finish_replacement_commit(session_id, journal)

    def _require_appendable(
        self,
        session_id: int,
        manifest: dict[str, Any],
    ) -> None:
        if manifest.get("state") != "frozen":
            raise AppendRequiresFrozenError()
        self._require_no_active_scan_work(session_id)
        self._require_scan_sources(session_id)

    def _require_no_replacement(self, session_id: int) -> None:
        if self._replacement_commit_path(session_id).exists():
            raise ScanUploadActionUnavailable(
                "scan_replacement_recovery_required", "请先刷新工作区，接续已确认的答卷替换。"
            )
        if self._replacement_manifest_path(session_id).exists():
            raise ScanUploadActionUnavailable(
                "scan_replacement_in_progress", "请先确认或取消正在准备的整批替换。"
            )

    def _require_scan_sources(self, session_id: int) -> None:
        from backend.files.session_originals import ScanSourcesReleased, originals_state

        if originals_state(self.data_root or self.exams_root.parent, session_id) != "complete":
            raise ScanSourcesReleased()

    @staticmethod
    def _scan_work_blocker(run, *, scan_active: bool, grading_active: bool) -> tuple[str, str] | None:
        if scan_active:
            return "scan_analysis_still_active", "预检正在运行，请等待结束。"
        if grading_active or (run and run["state"] in {
            "running", "pause_requested", "paused", "interrupted", "cancel_requested",
        }):
            return "grading_run_still_active", "请先完成、继续或取消当前批改。"
        return None

    def _require_no_active_scan_work(self, session_id: int) -> None:
        blocker = self._scan_work_blocker(
            self.get_grading_run(session_id),
            scan_active=self._active_scan_analysis_job(session_id) is not None,
            grading_active=self._active_grading_job(session_id) is not None,
        )
        if blocker and blocker[0] == "scan_analysis_still_active":
            raise ActiveScanAnalysisError(blocker[1])
        if blocker:
            raise ScanUploadActionUnavailable(*blocker)

    def _upload_actions(
        self, session_id: int, manifest: dict[str, Any], candidate: dict[str, Any] | None,
        *, run, scan_active: bool, grading_active: bool, replacement_recovery: str | None,
    ) -> dict[str, Any]:
        from backend.files.session_originals import ScanSourcesReleased

        if replacement_recovery:
            return {
                "allowed": [], "removable_appended_ids": [],
                "message": LEGACY_REPLACEMENT_REVIEW_MESSAGE if replacement_recovery == "needs_review"
                else "新答卷已生效，旧资料仍待清理。刷新工作区可继续清理。",
            }
        blocker = self._scan_work_blocker(run, scan_active=scan_active, grading_active=grading_active)
        if blocker:
            return {
                "allowed": ["cancel_replacement"] if candidate else [],
                "removable_appended_ids": [], "message": blocker[1],
            }
        if candidate:
            return {
                "allowed": [
                    "upload_replacement", "cancel_replacement",
                    *(["commit_replacement"] if candidate["files"] else []),
                ],
                "removable_appended_ids": [], "message": None,
            }
        try:
            self._require_scan_sources(session_id)
        except ScanSourcesReleased as exc:
            return {
                "allowed": ["begin_replacement"] if manifest["state"] == "frozen" else [],
                "removable_appended_ids": [], "message": str(exc),
            }
        if manifest["state"] == "draft":
            return {
                "allowed": ["upload_draft", *(["freeze", "preflight"] if manifest["files"] else [])],
                "removable_appended_ids": [], "message": None,
            }
        return {
            "allowed": ["append", "begin_replacement", *(["preflight"] if manifest["files"] else [])],
            "removable_appended_ids": self._removable_appended_ids(session_id, manifest),
            "message": None,
        }

    def _removable_appended_ids(self, session_id: int, manifest: dict[str, Any]) -> list[str]:
        appended = [item for item in manifest["files"] if item.get("appended")]
        if not appended:
            return []
        try:
            analysis, _ = self._read_analysis(session_id, manifest=manifest, include_identity=False)
        except ScanPreflightUnavailableError:
            return [item["id"] for item in appended]
        except (ScanGradingWorkspaceError, OSError, ValueError):
            return []
        included_revision = analysis.get("scan_upload_revision")
        if type(included_revision) is not int:
            return [item["id"] for item in appended if type(item.get("added_revision")) is int]
        return [
            item["id"] for item in appended
            if type(item.get("added_revision")) is int and item["added_revision"] > included_revision
        ]

    def _recover_replacement_commit(self, session_id: int) -> None:
        if not self._replacement_commit_path(session_id).exists():
            return
        journal = self._read_replacement_commit(session_id)
        if self._replacement_committed(session_id, journal):
            self._finish_replacement_commit(session_id, journal)
        else:
            self._discard_replacement_commit(session_id, journal)

    def _read_replacement_commit(self, session_id: int) -> dict[str, Any]:
        payload = json.loads(self._replacement_commit_path(session_id).read_text(encoding="utf-8"))
        candidate = payload.get("candidate") if isinstance(payload, dict) else None
        if (not isinstance(candidate, dict) or payload.get("version") not in {1, 2}
                or not re.fullmatch(r"[0-9a-f]{32}", str(candidate.get("batch_id") or ""))
                or candidate.get("state") != "frozen"
                or not isinstance(candidate.get("revision"), int)):
            raise ScanGradingWorkspaceError("replacement commit recovery failed")
        return payload

    def _replacement_committed(self, session_id: int, journal: dict[str, Any]) -> bool:
        batch_id = journal["candidate"]["batch_id"]
        if self._read_manifest(session_id).get("batch_id") == batch_id:
            return True
        if self.grading_db_path is None:
            return False
        from backend.repositories.grading_database import open_grading_repositories
        db = open_grading_repositories(self.grading_db_path)
        boundary = db.settings.get_app_setting(scan_batch_setting_key(session_id))
        return bool(boundary and json.loads(boundary)["batch_id"] == batch_id)

    def _discard_replacement_commit(self, session_id: int, journal: dict[str, Any]) -> None:
        if journal["version"] == 1:
            raise ScanReplacementCommitUncertainError(LEGACY_REPLACEMENT_REVIEW_MESSAGE)
        self._replacement_commit_path(session_id).unlink(missing_ok=True)

    def _finish_replacement_commit(
        self,
        session_id: int,
        journal: dict[str, Any],
    ) -> dict[str, Any]:
        from backend.files.page_archive import archive_receipt_path
        from backend.files.session_originals import receipt_path
        from backend.files.storage_ledger import track_storage_paths
        root = self.data_root or self.exams_root.parent
        session_dir = self._session_dir(session_id)
        candidate = journal["candidate"]
        stored_paths = self._normalize_cleanup_paths(journal.get("pending_storage_paths", []))
        with track_storage_paths(root, session_dir):
            try:
                if self._read_manifest(session_id).get("batch_id") != candidate["batch_id"]:
                    self._write_manifest(session_id, candidate)
                if journal["version"] == 2 and not journal.get("links_cleared"):
                    if self.replacement_clear_links is not None:
                        self.replacement_clear_links(session_id)
                    self._atomic_write_json(
                        self._replacement_commit_path(session_id), {**journal, "links_cleared": True},
                    )
                self._replacement_manifest_path(session_id).unlink(missing_ok=True)
                for name in (
                    "scan_analysis_latest.json",
                    "scan_decisions_state.json",
                    "scan_manual_decisions_latest.json",
                    "grading_control_state.json",
                ):
                    (session_dir / name).unlink(missing_ok=True)
                self._remove_tree(session_dir / "scan_history")
                old_batch_id = str(journal.get("old_batch_id") or "")
                if re.fullmatch(r"[0-9a-f]{32}", old_batch_id):
                    self._remove_tree(self._batch_dir(session_id, old_batch_id))
                for raw_path in stored_paths:
                    self._unlink_owned_data_file(raw_path)
                receipt_path(root, session_id).unlink(missing_ok=True)
                archive_receipt_path(root, session_id).unlink(missing_ok=True)
                self._replacement_commit_path(session_id).unlink()
            except Exception as exc:
                raise ScanReplacementCleanupIncompleteError("replacement cleanup is incomplete") from exc
            return self._public_batch(candidate)

    @staticmethod
    def _normalize_cleanup_paths(paths: object) -> list[str]:
        if not isinstance(paths, list):
            raise ScanGradingWorkspaceError(
                "replacement cleanup plan is invalid"
            )
        return [str(path) for path in paths if str(path)]

    @staticmethod
    def _remove_tree(path: Path) -> None:
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(path):
            try:
                shutil.rmtree(path)
            except FileNotFoundError:
                return

    def _unlink_owned_data_file(self, raw_path: str) -> None:
        if self.data_root is None or not raw_path:
            return
        path = Path(str(raw_path))
        candidates = [path] if path.is_absolute() else [self.data_root.parent / path, self.data_root / path]
        delete_error: OSError | None = None
        for candidate in candidates:
            try:
                resolved = candidate.resolve()
            except OSError as exc:
                delete_error = exc
                continue
            if not resolved.is_relative_to(self.data_root):
                continue
            try:
                if not resolved.exists():
                    continue
                if not resolved.is_file():
                    raise OSError("replacement cleanup target is not a file")
                from backend.files.storage_ledger import track_storage_files
                with track_storage_files(resolved):
                    resolved.unlink()
                return
            except OSError as exc:
                delete_error = exc
        if delete_error is not None:
            raise delete_error

    def frozen_scan_dir(self, session_id: int) -> Path:
        with self._lock(session_id):
            manifest = self._load_or_create_manifest(session_id)
            if manifest.get("state") != "frozen":
                raise ScanGradingWorkspaceError("scan upload batch is not frozen")
            return self._batch_dir(session_id, manifest["batch_id"]) / "files"

    def frozen_scan_input(self, session_id: int) -> tuple[Path, str]:
        with self._lock(session_id):
            manifest = self._load_or_create_manifest(session_id)
            if manifest.get("state") != "frozen":
                raise ScanGradingWorkspaceError("scan upload batch is not frozen")
            return (
                self._batch_dir(session_id, manifest["batch_id"]) / "files",
                str(manifest["batch_id"]),
            )

    def _require_current_preflight_template(
        self,
        session_id: int,
        *,
        analysis: dict[str, Any],
        db,
    ) -> Any:
        expected_fingerprint = str(
            analysis.get("template_fingerprint") or ""
        ).strip()
        expected_role = str(
            analysis.get("template_first_page_role") or ""
        ).strip()
        try:
            expected_template_id = int(analysis.get("template_id"))
        except (TypeError, ValueError) as exc:
            raise GradingConfigChangedError(
                "scan preflight template binding is unavailable"
            ) from exc
        if (
            not expected_fingerprint
            or expected_role not in {"front", "back"}
        ):
            raise GradingConfigChangedError(
                "scan preflight template binding is unavailable"
            )

        from backend.exam_intake.template_upload_service import TemplateUploadError, TemplateUploadService

        try:
            current = TemplateUploadService(self.templates_root).load_current(
                db=db,
                session_id=int(session_id),
            )
        except (FileNotFoundError, OSError, TemplateUploadError) as exc:
            raise GradingConfigChangedError(
                "session template binding cannot be verified"
            ) from exc
        if (
            not current.is_confirmed
            or current.regions_snapshot_pending
            or current.template_id != expected_template_id
            or not _preflight_template_fingerprint_matches(
                current, expected_fingerprint
            )
            or current.first_page_role != expected_role
        ):
            raise GradingConfigChangedError(
                "scan preflight template changed"
            )
        return current

    @overload
    def get_preflight(
        self, session_id: int, *, read_only: bool = False, project: None = None,
    ) -> dict[str, Any]: ...

    @overload
    def get_preflight(
        self, session_id: int, *, read_only: bool = False, project: Callable[[dict[str, Any]], _Projection],
    ) -> _Projection: ...

    def get_preflight(
        self, session_id: int, *, read_only: bool = False,
        project: Callable[[dict[str, Any]], _Projection] | None = None,
    ) -> dict[str, Any] | _Projection:
        """Load the active batch, optionally retaining just a pure view of its payload."""
        with self._lock(session_id):
            manifest = self._preflight_manifest(session_id, read_only=read_only)
            raw = self._analysis_bytes(session_id)
            identity = hashlib.sha256(raw).hexdigest()
            analysis = None

            def load_analysis() -> dict[str, Any]:
                nonlocal analysis
                if analysis is None:
                    analysis = self._parse_analysis(session_id, raw, str(manifest["batch_id"]))
                return analysis

            state = self._read_decision_state(session_id, load_analysis, identity, persist=not read_only)

            def assemble():
                payload, _status = self._assemble_preflight(session_id, manifest, load_analysis(), state)
                return project(payload) if project is not None else payload

            if self.grading_db_path is None:
                return assemble()
            # Reuse only an analysis already validated against this exact
            # manifest. Recovery and decision migration still run on every read.
            inputs = json.dumps(
                (manifest, state["revision"], state.get("public_decisions", [])),
                separators=(",", ":"),
            ).encode("utf-8")
            fingerprint = hashlib.sha256(inputs).digest()

            def token():
                grading = live_results_token(self.grading_db_path)
                return (grading, identity, fingerprint) if grading is not None else None

            return get_or_compute_versioned(
                _PREFLIGHT_VIEWS,
                (str(self.grading_db_path), str(self.data_root or self.exams_root.parent),
                 str(self.templates_root), int(session_id), project),
                token, assemble,
            )

    def _preflight_manifest(self, session_id: int, *, read_only: bool) -> dict[str, Any]:
        if self._replacement_commit_path(session_id).exists():
            raise ScanPreflightUnavailableError("答卷替换待收尾或核对。")
        if read_only:
            try:
                manifest = json.loads(self._manifest_path(session_id).read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise ScanGradingWorkspaceError("scan upload batch is unavailable") from exc
            if not isinstance(manifest, dict):
                raise ScanGradingWorkspaceError("scan upload batch is invalid")
        else:
            # Still recover an interrupted switch. A missing manifest would
            # only create an in-memory draft, which cannot pass preflight.
            self._recover_batch_transition(session_id)
            manifest = self._read_manifest(session_id)
        if manifest.get("state") != "frozen":
            raise ScanGradingWorkspaceError("scan upload batch is not frozen")
        return manifest

    @contextmanager
    def grading_progress_inputs(self, session_id: int):
        """Keep the frozen batch and its matched original pages stable during a status read."""
        with self._lock(session_id):
            self._require_no_replacement(session_id)
            if self._transition_path(session_id).exists():
                raise ScanPreflightUnavailableError("答卷批次正在切换。")
            try:
                manifest = self._preflight_manifest(session_id, read_only=True)
                snapshot = self._read_analysis(session_id, manifest=manifest)
                preflight, status = self._preflight_payload(session_id, manifest, snapshot, read_only=True)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ScanPreflightUnavailableError("无法读取当前批次的预检。") from exc
            analysis, _identity = snapshot
            originals = {
                ("group", self._group_id(group)): group
                for group in analysis.get("groups", []) if isinstance(group, dict)
            }
            originals.update({
                ("issue", str(issue.get("issue_id") or "")): issue
                for issue in analysis.get("issues", []) if isinstance(issue, dict)
            })
            papers = []
            for paper in status["papers"]:
                original = originals[(paper["target_type"], paper["target_id"])]
                papers.append({**paper, "front_image": original.get("front_image"),
                               "back_image": original.get("back_image")})
            yield preflight, papers

    def _preflight_payload(
        self, session_id: int, manifest: dict[str, Any], snapshot: tuple[dict[str, Any], str], *, read_only: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        analysis, identity = snapshot
        state = self._read_decision_state(session_id, analysis, identity, persist=not read_only)
        return self._assemble_preflight(session_id, manifest, analysis, state)

    def _assemble_preflight(
        self, session_id: int, manifest: dict[str, Any], analysis: dict[str, Any], state: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        groups = [self._public_group(session_id, item) for item in analysis.get("groups", [])
                  if isinstance(item, dict)]
        issues = [self._public_issue(session_id, item) for item in analysis.get("issues", [])
                  if isinstance(item, dict)]
        front_page_parity = str(analysis.get("front_page_parity") or "odd")
        if front_page_parity not in {"odd", "even"}:
            front_page_parity = "odd"
        first_page_role = str(analysis.get("template_first_page_role") or "")
        if first_page_role not in {"front", "back"}:
            first_page_role = "front" if front_page_parity == "odd" else "back"
        payload = {
            "scan_batch_id": str(manifest["batch_id"]),
            "revision": int(state["revision"]),
            "enhance_images": bool(analysis.get("enhance_images", False)),
            "input_changed": self._preflight_input_changed(manifest, analysis),
            "appended_file_count": sum(bool(item.get("appended")) for item in manifest["files"]),
            "summary": {
                "total_pages": int(analysis.get("total_pages") or 0),
            },
            "page_assignment": {
                "first_page_role": first_page_role,
                "front_page_parity": front_page_parity,
            },
            "groups": groups,
            "issues": issues,
            "warnings": ["扫描预检有需要注意的信息" for _ in analysis.get("warnings", [])],
            "decisions": list(state.get("public_decisions", [])),
        }
        recognition = analysis.get("identity")
        if isinstance(recognition, dict):
            payload["identity"] = {
                "method": str(recognition.get("method") or ""),
                "auto": int(recognition.get("auto") or 0),
                "needs_confirmation": int(recognition.get("needs_confirmation") or 0),
                "model_requests": int(recognition.get("model_requests") or 0),
            }
        students = analysis.get("students")
        if self.grading_db_path is not None:
            from backend.repositories.grading_database import open_grading_repositories
            students = open_grading_repositories(self.grading_db_path).students.list_students()
        from backend.scan_grading.paper_assignment import overlay_graded_assignments
        if students is not None:
            resolve_legacy_scan_matches(payload, students)
        auto_matched = sum(group.get("student_id") is not None for group in groups)
        payload["summary"].update(auto_matched=auto_matched, issues=len(issues) + len(groups) - auto_matched)
        overlay_graded_assignments(self, session_id, analysis, payload)
        status = preflight_match_status(payload, students)
        absent = status["absent_students"] if students is not None else analysis.get("absent_students", [])
        payload["absent_students"] = [
            {key: student.get(key) for key in ("id", "name", "student_code", "class_name")}
            for student in absent if isinstance(student, dict)
        ]
        payload["summary"].update(status["summary"], absent_candidates=len(payload["absent_students"]))
        payload["match_conflicts"] = status["conflicts"]
        payload["pending_issue_count"] = status["pending_issue_count"]
        payload["grading_blockers"] = preflight_match_blockers(status)
        return payload, status

    def save_decisions(
        self,
        session_id: int,
        *,
        expected_revision: int,
        valid_student_ids: set[int],
        decisions: list[dict[str, Any]],
        allow_partial_matches: bool = False,
        expected_batch_id: str | None = None,
    ) -> dict[str, Any]:
        with self._lock(session_id):
            self._require_no_replacement(session_id)
            manifest = self._load_or_create_manifest(session_id)
            self._require_batch_id(manifest, expected_batch_id)
            if self._active_scan_analysis_job(session_id, str(manifest["batch_id"])) is not None:
                raise ActiveScanAnalysisError("预检正在运行，请等待结束。")
            if self._active_grading_job(session_id) is not None:
                raise ScanUploadActionUnavailable("grading_run_still_active", "请等当前批改结束后再修改归属。")
            analysis, identity = self._read_analysis(session_id, manifest=manifest)
            state = self._read_decision_state(session_id, analysis, identity)
            if int(expected_revision) != int(state["revision"]):
                raise UploadBatchRevisionError("preflight decision revision changed")
            group_by_id = {
                self._group_id(item): item
                for item in analysis.get("groups", [])
                if isinstance(item, dict)
            }
            issue_by_id = {
                str(item.get("issue_id") or ""): item
                for item in analysis.get("issues", [])
                if isinstance(item, dict)
            }
            issue_ids = set(issue_by_id)
            frozen = self.get_preflight(session_id, read_only=True)
            locked = {(kind, row["id"]) for kind, rows in (("group", frozen["groups"]), ("issue", frozen["issues"]))
                      for row in rows if row.get("assignment_locked")}
            frozen_decisions = {(d["target_type"], d["target_id"]): d for d in frozen["decisions"]}
            requested = {(d.get("target_type"), d.get("target_id")): d for d in decisions}
            if any(requested.get(key, {}).get(field) != frozen_decisions[key].get(field)
                   for key in locked for field in ("action", "student_id")):
                raise ScanGradingWorkspaceError("已批改答卷请到成绩中心解除关联或认领，不能仅修改预检对应。")
            public_decisions: list[dict[str, Any]] = []
            internal_decisions: list[dict[str, Any]] = []
            seen: set[tuple[str, str]] = set()
            for raw in decisions:
                target_type = str(raw.get("target_type") or "")
                target_id = str(raw.get("target_id") or "")
                action = str(raw.get("action") or "")
                key = (target_type, target_id)
                if key in seen:
                    raise ScanGradingWorkspaceError("preflight decision target is duplicated")
                seen.add(key)
                student_id = raw.get("student_id")
                if action == "match":
                    try:
                        student_id = int(student_id)
                    except (TypeError, ValueError) as exc:
                        raise ScanGradingWorkspaceError("matching decision requires a student") from exc
                    if student_id not in valid_student_ids:
                        raise ScanGradingWorkspaceError("matching student is not available")
                elif student_id is not None:
                    raise ScanGradingWorkspaceError("non-matching decision cannot include a student")

                if target_type == "group" and target_id in group_by_id and action in {"match", "invalid", "pending"}:
                    internal = {
                        "group_source_label": str(group_by_id[target_id].get("source_label") or ""),
                        "group_front_image": str(group_by_id[target_id].get("front_image") or ""),
                        "action": action,
                    }
                    if action == "match":
                        internal["student_id"] = student_id
                elif target_type == "issue" and target_id in issue_ids and action in {"pending", "invalid", "match"}:
                    issue = issue_by_id[target_id]
                    if action == "match" and not issue.get("back_image"):
                        raise ScanGradingWorkspaceError("答卷缺少页面，请补齐后重新预检。")
                    internal = {
                        "issue_id": target_id,
                        "issue_source_label": str(issue.get("source_label") or ""),
                        "issue_front_image": str(issue.get("front_image") or ""),
                        "action": action,
                    }
                    if action == "match":
                        internal["student_id"] = student_id
                else:
                    raise ScanGradingWorkspaceError("preflight decision target or action is invalid")
                public = {
                    "target_type": target_type,
                    "target_id": target_id,
                    "action": action,
                }
                if action == "match":
                    public["student_id"] = student_id
                public_decisions.append(public)
                internal_decisions.append(internal)

            # The request is the complete decision set. Validate it together with
            # existing automatic assignments before either decision file is saved.
            snapshot = {
                "groups": frozen["groups"],
                "issues": frozen["issues"],
                "decisions": frozen["decisions"],
            }
            old_conflicts = {
                c["student_id"]: {(t["target_type"], t["target_id"]) for t in c["targets"]}
                for c in preflight_match_status(snapshot)["conflicts"]
                if c["code"] == "scan_student_multiple_papers"
            }
            old_assignments = {(p["target_type"], p["target_id"]): p["student_id"]
                               for p in effective_preflight_papers(snapshot)}
            previous_decisions = {(d["target_type"], d["target_id"]): d for d in state.get("public_decisions", [])}
            candidates = {(d["target_type"], d["target_id"]): d for d in public_decisions}
            snapshot["decisions"] = public_decisions
            rejected_conflicts = []
            while True:
                conflicts = [c for c in preflight_match_status(snapshot)["conflicts"]
                             if not {(t["target_type"], t["target_id"]) for t in c["targets"]}
                             <= old_conflicts.get(c["student_id"], set())]
                if not conflicts:
                    break
                if not allow_partial_matches:
                    raise ScanMatchConflictError("同一学生被分配了多份答卷，本次匹配未保存。请核对已选学生；重复扫描可标为无效。", conflicts)
                rejected = set()
                for conflict in conflicts:
                    for target in conflict["targets"]:
                        key = (target["target_type"], target["target_id"])
                        decision = candidates.get(key)
                        if decision and decision["action"] == "match" and old_assignments.get(key) != decision["student_id"]:
                            rejected.add(key)
                if not rejected:
                    raise ScanMatchConflictError("答卷归属存在冲突，请核对相关答卷。", conflicts)
                rejected_conflicts.extend(c for c in conflicts if c not in rejected_conflicts)
                for key in rejected:
                    if key in previous_decisions:
                        candidates[key] = previous_decisions[key]
                    else:
                        candidates.pop(key)
                # Restoring a rejected change can expose another conflict in a
                # chain of reassignments; settle the entire set before saving.
                snapshot["decisions"] = list(candidates.values())
            if rejected_conflicts:
                if candidates == previous_decisions:
                    result = self.get_preflight(session_id)
                    result["ready_to_grade"] = result["summary"]["ready_to_grade"]
                else:
                    result = self.save_decisions(session_id, expected_revision=expected_revision,
                                                 valid_student_ids=valid_student_ids, decisions=list(candidates.values()),
                                                 expected_batch_id=expected_batch_id)
                result["rejected_conflicts"] = rejected_conflicts
                return result

            next_state = {
                "analysis_identity": identity,
                "revision": int(state["revision"]) + 1,
                "public_decisions": public_decisions,
                "internal_decisions": internal_decisions,
                "updated_at": self._now(),
            }
            self._atomic_write_json(self._decision_state_path(session_id), next_state)
            self._atomic_write_json(
                self._session_dir(session_id) / "scan_manual_decisions_latest.json",
                internal_decisions,
            )
            preflight = self.get_preflight(session_id)
            return {
                "revision": next_state["revision"],
                "decisions": public_decisions,
                "pending_issue_count": preflight["pending_issue_count"],
                "ready_to_grade": preflight["summary"]["ready_to_grade"],
                "summary": preflight["summary"],
                "absent_students": preflight["absent_students"],
                "match_conflicts": preflight["match_conflicts"],
                "grading_blockers": preflight["grading_blockers"],
            }

    def resolve_preflight_media(self, session_id: int, media_ref: str) -> Path:
        from backend.files.session_originals import originals_state

        parts = str(media_ref or "").split(":")
        if len(parts) != 3 or parts[2] not in {"front", "back"}:
            raise ScanGradingWorkspaceError("preflight media reference is invalid")
        with self._lock(session_id):
            # A saved preview URL can outlive its listing. A shared page can
            # still exist on disk after this exam's originals were cleared.
            if originals_state(self.data_root or self.exams_root.parent, session_id) in {"clearing", "cleared"}:
                raise ScanGradingWorkspaceError("preflight media was not found")
            item, root = self._preflight_media_target(session_id, parts[0], parts[1])
            return self._preflight_media_path(item.get(parts[2]), root)

    def resolve_preflight_pages(
        self, session_id: int, target_type: str, target_id: str,
    ) -> tuple[Path, Path | None]:
        """Read both sides of a review crop under the same batch lock."""
        with self._lock(session_id):
            item, root = self._preflight_media_target(session_id, target_type, target_id)
            front = self._preflight_media_path(item.get("front"), root)
            try:
                back = self._preflight_media_path(item.get("back"), root)
            except ScanGradingWorkspaceError:
                back = None
            return front, back

    def _preflight_media_target(
        self, session_id: int, target_type: str, target_id: str,
    ) -> tuple[dict[str, Any], Path]:
        if target_type not in {"group", "issue"} or ":" in target_id:
            raise ScanGradingWorkspaceError("preflight media reference is invalid")
        directory, batch_id = self.frozen_scan_input(session_id)
        raw = self._analysis_bytes(session_id)

        def build_index():
            analysis = self._parse_analysis(session_id, raw, batch_id)
            index = {}
            for item in analysis.get("groups" if target_type == "group" else "issues", []):
                if not isinstance(item, dict):
                    continue
                key = self._group_id(item) if target_type == "group" else str(item.get("issue_id") or "")
                index.setdefault(key, {
                    side: item.get(f"enhanced_{side}_image") or item.get(f"{side}_image")
                    for side in ("front", "back")
                })
            return index

        # Reuse only the filenames from this exact analysis. Always resolve
        # archive replacements, file existence and the batch boundary below.
        index = _PREFLIGHT_VIEWS.get_or_compute(
            ("media", str(self.templates_root), int(session_id), batch_id,
             target_type, hashlib.sha256(raw).digest()),
            build_index,
        )
        if target_id not in index:
            raise ScanGradingWorkspaceError("preflight media was not found")
        return index[target_id], directory.parent.resolve()

    def _preflight_media_path(self, raw_path: object, allowed_root: Path) -> Path:
        if not raw_path:
            raise ScanGradingWorkspaceError("preflight media was not found")
        path = Path(str(raw_path))
        if self.data_root is not None:
            from backend.files.page_archive import resolve_archived_page_path
            path = resolve_archived_page_path(self.data_root, raw_path)
        path = path.resolve()
        if not path.is_file() or not path.is_relative_to(allowed_root):
            raise ScanGradingWorkspaceError("preflight media is outside the frozen batch")
        return path

    def _load_or_create_manifest(self, session_id: int) -> dict[str, Any]:
        self._recover_batch_transition(session_id)
        manifest = self._read_manifest(session_id)
        if manifest:
            return manifest
        batch_id = uuid5(NAMESPACE_URL, self._manifest_path(session_id).resolve().as_uri()).hex
        return self._new_manifest(batch_id)

    def _read_manifest(self, session_id: int) -> dict[str, Any]:
        path = self._manifest_path(session_id)
        if path.exists():
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                return payload
        return {}

    def _new_manifest(self, batch_id: str | None = None) -> dict[str, Any]:
        return {
            "batch_id": batch_id or uuid4().hex,
            "revision": 0,
            "state": "draft",
            "files": [],
            "frozen_at": None,
            "run_floor_id": 0,
        }

    def _load_or_create_replacement_manifest(self, session_id: int) -> dict[str, Any]:
        path = self._replacement_manifest_path(session_id)
        if path.exists():
            return self._load_replacement_manifest(session_id)
        manifest = self._new_manifest()
        self._write_target_manifest(session_id, manifest, replacement=True)
        return manifest

    def _load_replacement_manifest(self, session_id: int) -> dict[str, Any]:
        path = self._replacement_manifest_path(session_id)
        if not path.exists():
            raise ScanGradingWorkspaceError("replacement upload batch was not found")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ScanGradingWorkspaceError("replacement upload batch is invalid")
        return payload

    def _write_target_manifest(
        self,
        session_id: int,
        manifest: dict[str, Any],
        *,
        replacement: bool,
    ) -> None:
        path = (
            self._replacement_manifest_path(session_id)
            if replacement
            else self._manifest_path(session_id)
        )
        self._atomic_write_json(path, manifest)

    def _write_manifest(self, session_id: int, manifest: dict[str, Any]) -> None:
        self._atomic_write_json(self._manifest_path(session_id), manifest)

    def _record_batch_boundary(self, session_id: int, manifest: dict[str, Any]) -> None:
        if self.grading_db_path is not None:
            from backend.repositories.grading_database import open_grading_repositories
            db = open_grading_repositories(self.grading_db_path)
            db.settings.set_app_setting(scan_batch_setting_key(session_id), json.dumps({
                "batch_id": manifest["batch_id"], "run_floor_id": int(manifest.get("run_floor_id") or 0),
            }))

    def _atomic_write_json(self, path: Path, payload: Any) -> None:
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(path) as storage_temporary:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path: Path | None = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    dir=path.parent,
                    prefix=".scan-upload-batch-",
                    suffix=".tmp",
                    delete=False,
                ) as temporary:
                    temporary_path = Path(temporary.name)
                    storage_temporary.append(temporary_path)
                    json.dump(payload, temporary, ensure_ascii=False, indent=2)
                    temporary.write("\n")
                    temporary.flush()
                    os.fsync(temporary.fileno())
                os.replace(temporary_path, path)
                temporary_path = None
            finally:
                if temporary_path is not None:
                    temporary_path.unlink(missing_ok=True)

    def _manifest_path(self, session_id: int) -> Path:
        return self._session_dir(session_id) / "scan_upload_batch.json"

    def _replacement_manifest_path(self, session_id: int) -> Path:
        return self._session_dir(session_id) / "scan_upload_replacement.json"

    def _replacement_commit_path(self, session_id: int) -> Path:
        return self._session_dir(session_id) / "scan_upload_replacement_commit.json"

    def _transition_path(self, session_id: int) -> Path:
        return self._session_dir(session_id) / "scan_batch_transition.json"

    def _recover_batch_transition(self, session_id: int) -> bool | None:
        transition_path = self._transition_path(session_id)
        if not transition_path.exists():
            return None
        try:
            transition = json.loads(transition_path.read_text(encoding="utf-8"))
            if not isinstance(transition, dict) or transition.get("version") != 2:
                raise ValueError("invalid transition")
            previous_batch_id = str(transition["previous_batch_id"])
            previous_manifest = transition["previous_manifest"]
            next_manifest = transition["next_manifest"]
            archive_files = transition["archive_files"]
            if (
                not re.fullmatch(r"[0-9a-f]{32}", previous_batch_id)
                or not isinstance(previous_manifest, dict)
                or str(previous_manifest.get("batch_id") or "")
                != previous_batch_id
                or not isinstance(next_manifest, dict)
                or not re.fullmatch(
                    r"[0-9a-f]{32}",
                    str(next_manifest.get("batch_id") or ""),
                )
                or str(next_manifest.get("batch_id")) == previous_batch_id
                or not isinstance(archive_files, list)
            ):
                raise ValueError("invalid transition")
            allowed_names = {
                "scan_analysis_latest.json",
                "scan_decisions_state.json",
                "scan_manual_decisions_latest.json",
            }
            names = [str(name) for name in archive_files]
            if len(names) != len(set(names)) or any(
                name not in allowed_names for name in names
            ):
                raise ValueError("invalid transition")
            manifest_path = self._manifest_path(session_id)
            if not manifest_path.exists():
                raise ValueError("missing manifest")
            current_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(current_manifest, dict):
                raise ValueError("invalid manifest")
            if current_manifest == next_manifest:
                committed = True
            elif current_manifest == previous_manifest:
                committed = False
            else:
                raise ValueError("transition manifest conflict")
            history_dir = (
                self._session_dir(session_id)
                / "scan_history"
                / previous_batch_id
            )
            pairs = [
                (self._session_dir(session_id) / name, history_dir / name)
                for name in names
            ]
            if any(
                source.exists() == target.exists()
                for source, target in pairs
            ):
                raise ValueError("transition file locations are inconsistent")
            ordered_pairs = pairs if committed else list(reversed(pairs))
            for source, target in ordered_pairs:
                move_from, move_to = (
                    (source, target) if committed else (target, source)
                )
                if move_from.exists():
                    if move_to.exists():
                        raise ValueError("transition paths conflict")
                    move_to.parent.mkdir(parents=True, exist_ok=True)
                    from backend.files.storage_ledger import track_storage_files
                    with track_storage_files(move_from, move_to):
                        os.replace(move_from, move_to)
            from backend.files.storage_ledger import track_storage_files
            if committed:
                self._record_batch_boundary(session_id, next_manifest)
            with track_storage_files(transition_path):
                transition_path.unlink()
            return committed
        except (KeyError, OSError, ValueError, TypeError) as exc:
            raise ScanGradingWorkspaceError(
                "scan batch transition recovery failed"
            ) from exc

    def _session_dir(self, session_id: int) -> Path:
        return self.templates_root / f"session_{int(session_id)}"

    def _decision_state_path(self, session_id: int) -> Path:
        return self._session_dir(session_id) / "scan_decisions_state.json"

    def _grading_control_path(self, session_id: int) -> Path:
        return self._session_dir(session_id) / "grading_control_state.json"

    def _read_grading_control(self, session_id: int) -> dict[str, Any]:
        path = self._grading_control_path(session_id)
        if not path.exists():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _run_was_cancelled(self, session_id: int, run_id: int, job) -> bool:
        if job is not None and job.result.get("cancelled_run_id") == run_id:
            return True
        control = self._read_grading_control(session_id)
        if int(control.get("run_id") or 0) == run_id and control.get("cancel_requested"):
            if control.get("cancel_confirmed"):
                return True
            control_job = self._grading_control_job(control)
            if control_job is not None and control_job.status == "cancelled":
                return True
        last_event = job.result.get("last_event") if job and job.status == "cancelled" else None
        return isinstance(last_event, dict) and last_event.get("run_id") == run_id

    def _clear_grading_control(self, session_id: int, run_id: int) -> None:
        path = self._grading_control_path(session_id)
        control = self._read_grading_control(session_id)
        if int(control.get("run_id") or 0) != int(run_id):
            return
        try:
            from backend.files.storage_ledger import track_storage_files
            with track_storage_files(path):
                path.unlink(missing_ok=True)
        except OSError:
            pass

    def _batch_dir(self, session_id: int, batch_id: str) -> Path:
        return self.exams_root / f"session_{int(session_id)}" / "scan_batches" / str(batch_id)

    def _stored_file(
        self,
        session_id: int,
        manifest: dict[str, Any],
        item: dict[str, Any],
    ) -> Path:
        return self._batch_dir(session_id, manifest["batch_id"]) / "files" / item["storage_name"]

    def _analysis_bytes(self, session_id: int) -> bytes:
        path = self._session_dir(session_id) / "scan_analysis_latest.json"
        if not path.exists():
            raise ScanPreflightUnavailableError("scan preflight is not available")
        return path.read_bytes()

    def _parse_analysis(self, session_id: int, raw: bytes, batch_id: str | None) -> dict[str, Any]:
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ScanGradingWorkspaceError("scan preflight is invalid")
        if batch_id is None:
            batch_id = str(self._load_or_create_manifest(session_id)["batch_id"])
        if str(payload.get("scan_batch_id") or "") != batch_id:
            raise ScanPreflightUnavailableError("scan preflight belongs to another batch")
        return payload

    def _read_analysis(
        self, session_id: int, *, manifest: dict[str, Any] | None = None,
        include_identity: bool = True,
    ) -> tuple[dict[str, Any], str]:
        raw = self._analysis_bytes(session_id)
        batch_id = str(manifest["batch_id"]) if manifest is not None else None
        payload = self._parse_analysis(session_id, raw, batch_id)
        return payload, hashlib.sha256(raw).hexdigest() if include_identity else ""

    def _read_decision_state(
        self,
        session_id: int,
        analysis: dict[str, Any] | Callable[[], dict[str, Any]],
        identity: str,
        *, persist: bool = True,
    ) -> dict[str, Any]:
        path = self._decision_state_path(session_id)
        if path.exists():
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                payload = None
            if isinstance(payload, dict):
                if payload.get("analysis_identity") == identity:
                    return payload
                if callable(analysis):
                    analysis = analysis()
                return self._migrate_decision_state(
                    session_id, payload, analysis, identity, persist=persist
                )
        return {
            "analysis_identity": identity,
            "revision": 0,
            "public_decisions": [],
            "internal_decisions": [],
        }

    # A re-run preflight produces a new analysis snapshot. Decisions are carried
    # over only when their target still identifies the same physical paper:
    # group ids hash source label and front image path, issue decisions record
    # the same source identity. Index-derived issue ids (image_pair_*, …) can
    # point at a different paper after files are appended, so a legacy issue
    # decision without a recorded source is kept only for name-derived ids.
    def _migrate_decision_state(
        self,
        session_id: int,
        state: dict[str, Any],
        analysis: dict[str, Any],
        identity: str,
        *, persist: bool = True,
    ) -> dict[str, Any]:
        public_decisions = state.get("public_decisions")
        internal_decisions = state.get("internal_decisions")
        if (
            not isinstance(public_decisions, list)
            or not isinstance(internal_decisions, list)
        ):
            return {
                "analysis_identity": identity,
                "revision": 0,
                "public_decisions": [],
                "internal_decisions": [],
            }
        group_ids = {
            self._group_id(item)
            for item in analysis.get("groups", [])
            if isinstance(item, dict)
        }
        issues = [
            item
            for item in analysis.get("issues", [])
            if isinstance(item, dict)
        ]
        carried_public: list[dict[str, Any]] = []
        carried_internal: list[dict[str, Any]] = []
        for public, internal in zip(public_decisions, internal_decisions):
            if not isinstance(public, dict) or not isinstance(internal, dict):
                continue
            target_type = str(public.get("target_type") or "")
            if target_type == "group":
                if str(public.get("target_id") or "") not in group_ids:
                    continue
                carried_public.append(dict(public))
                carried_internal.append(dict(internal))
                continue
            if target_type != "issue":
                continue
            migrated_issue_id = self._migrated_issue_id(internal, issues)
            if migrated_issue_id is None:
                continue
            carried_public.append({**public, "target_id": migrated_issue_id})
            carried_internal.append({**internal, "issue_id": migrated_issue_id})
        migrated = {
            "analysis_identity": identity,
            "revision": int(state.get("revision") or 0) + 1,
            "public_decisions": carried_public,
            "internal_decisions": carried_internal,
            "updated_at": self._now(),
        }
        if persist:
            self._atomic_write_json(self._decision_state_path(session_id), migrated)
            self._atomic_write_json(
                self._session_dir(session_id) / "scan_manual_decisions_latest.json",
                carried_internal,
            )
        return migrated

    _INDEXED_ISSUE_ID = re.compile(r"^(image_orphan_|image_pair_|reduced_match_)")

    @classmethod
    def _migrated_issue_id(
        cls,
        internal: dict[str, Any],
        issues: list[dict[str, Any]],
    ) -> str | None:
        source_label = internal.get("issue_source_label")
        front_image = internal.get("issue_front_image")
        if source_label is not None or front_image is not None:
            matches = [
                item
                for item in issues
                if str(item.get("source_label") or "") == str(source_label or "")
                and str(item.get("front_image") or "") == str(front_image or "")
            ]
            if len(matches) == 1:
                return str(matches[0].get("issue_id") or "") or None
            return None
        issue_id = str(internal.get("issue_id") or "")
        if cls._INDEXED_ISSUE_ID.match(issue_id):
            return None
        if any(str(item.get("issue_id") or "") == issue_id for item in issues):
            return issue_id
        return None

    @staticmethod
    def _preflight_input_changed(
        manifest: dict[str, Any],
        analysis: dict[str, Any],
    ) -> bool:
        try:
            analysis_revision = int(analysis.get("scan_upload_revision"))
        except (TypeError, ValueError):
            analysis_revision = None
        if analysis_revision is not None:
            revision = int(manifest["revision"])
            if analysis_revision == revision:
                return False
            return analysis_revision > revision or any(
                item.get("appended") and (
                    type(item.get("added_revision")) is not int or item["added_revision"] > analysis_revision
                )
                for item in manifest["files"]
            )
        return any(
            isinstance(item, dict) and item.get("appended")
            for item in manifest.get("files", [])
        )

    @staticmethod
    def _group_id(group: dict[str, Any]) -> str:
        source = f"{group.get('source_label') or ''}\0{group.get('front_image') or ''}"
        return f"group-{hashlib.sha256(source.encode('utf-8')).hexdigest()[:16]}"

    def _public_group(self, session_id: int, group: dict[str, Any]) -> dict[str, Any]:
        group_id = self._group_id(group)
        return {
            "id": group_id,
            "source_label": str(group.get("source_label") or ""),
            "detected_name": str(group.get("detected_name") or ""),
            "detected_class_name": str(group.get("detected_class_name") or ""),
            "student_id": group.get("student_id"),
            "student_name": str(group.get("student_name") or ""),
            "match_method": str(group.get("match_method") or ""),
            "match_score": float(group.get("match_score") or 0),
            "front_media_url": self._media_url(session_id, "group", group_id, "front"),
            "back_media_url": self._media_url(session_id, "group", group_id, "back"),
        }

    def _public_issue(self, session_id: int, issue: dict[str, Any]) -> dict[str, Any]:
        issue_id = str(issue.get("issue_id") or "")
        result = {
            "id": issue_id,
            "issue_type": str(issue.get("issue_type") or "unknown"),
            "message": str(issue.get("message") or "扫描文件需要人工处理"),
            "source_label": str(issue.get("source_label") or ""),
            "detected_name": str(issue.get("detected_name") or ""),
            "detected_class_name": str(issue.get("detected_class_name") or ""),
            "suggested_student_id": issue.get("suggested_student_id"),
            "suggested_student_name": str(issue.get("suggested_student_name") or ""),
            "suggested_match_score": issue.get("suggested_match_score"),
            "suggested_students": [
                {
                    "student_id": int(item["student_id"]),
                    "student_name": str(item.get("student_name") or ""),
                    "class_name": str(item.get("class_name") or ""),
                    "score": float(item.get("score") or 0),
                }
                for item in issue.get("suggested_students") or []
                if isinstance(item, dict) and item.get("student_id") is not None
            ],
            "front_media_url": self._media_url(session_id, "issue", issue_id, "front"),
            "back_media_url": None,
        }
        if issue.get("back_image"):
            result["back_media_url"] = self._media_url(session_id, "issue", issue_id, "back")
        return result

    @staticmethod
    def _media_url(session_id: int, target_type: str, target_id: str, side: str) -> str:
        return f"/api/sessions/{int(session_id)}/scan/preflight/media/{target_type}:{target_id}:{side}"

    def _require_original_pages(self, session_id: int, *, restore_legacy: bool = True) -> None:
        from backend.files.session_originals import require_original_pages
        require_original_pages(self.data_root or self.exams_root.parent, session_id)
        from backend.files.page_archive import archive_receipt_path, restore_archived_pages
        try:
            receipt_file = archive_receipt_path(
                self.data_root or self.exams_root.parent, session_id)
            if receipt_file.is_file():
                receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
                if receipt.get("version") == 2:
                    if receipt.get("state") in {"applying", "archived", "restoring"}:
                        raise ScanGradingWorkspaceError(
                            "这场考试的答卷已压缩归档，请先在「设置 › 数据管理」恢复原图，再开始 AI 批改。")
                    return
                if restore_legacy:
                    restore_archived_pages(self.data_root or self.exams_root.parent, session_id)
        except ScanGradingWorkspaceError:
            raise
        except Exception as exc:
            raise ScanGradingWorkspaceError(f"答卷原图恢复失败，尚未开始 AI 批改：{exc}") from exc

    @contextmanager
    def _lock(self, session_id: int):
        from backend.files.session_cleanup import session_lifecycle_guard

        # This reentrant guard already serializes every workspace for this
        # exam, including nested calls during recovery, archive and restore.
        with session_lifecycle_guard(session_id):
            yield

    @staticmethod
    def _require_draft(manifest: dict[str, Any]) -> None:
        if manifest.get("state") != "draft":
            raise FrozenUploadBatchError("upload batch is frozen")

    @staticmethod
    def _require_revision(manifest: dict[str, Any], expected_revision: int) -> None:
        if int(expected_revision) != int(manifest["revision"]):
            raise UploadBatchRevisionError("upload batch revision changed")

    @staticmethod
    def _require_batch_id(manifest: dict[str, Any], expected_batch_id: str | None) -> None:
        if expected_batch_id is not None and manifest["batch_id"] != expected_batch_id:
            raise UploadBatchRevisionError("upload batch changed")

    @staticmethod
    def _public_file(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": item["id"],
            "name": item["name"],
            "media_type": item["media_type"],
            "size_bytes": int(item["size_bytes"]),
            "sha256_prefix": str(item["sha256"])[:12],
            "added_at": item["added_at"],
            "appended": bool(item.get("appended")),
        }

    def _public_batch(self, manifest: dict[str, Any]) -> dict[str, Any]:
        files = [self._public_file(item) for item in manifest.get("files", [])]
        return {
            "batch_id": manifest["batch_id"],
            "revision": int(manifest["revision"]),
            "state": manifest["state"],
            "files": files,
            "file_count": len(files),
            "total_bytes": sum(int(item["size_bytes"]) for item in files),
            "frozen_at": manifest.get("frozen_at"),
            "enhance_images": manifest.get("enhance_images"),
        }

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _legacy_preflight_config_matches(
    revision: object, session: dict[str, Any], payload: dict[str, Any],
) -> bool:
    if not isinstance(revision, str) or re.fullmatch(r"[a-f0-9]{64}", revision) is None:
        return False
    # Older preflights recorded the content digest of the loaded configuration.
    canonical = json.dumps(
        {
            "session_id": int(session["id"]),
            "rubric": payload["rubric"],
            "answer_key": payload["answer_key"],
            "source_sha256": str(session.get("source_paper_sha256") or ""),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest() == revision


def _preflight_template_fingerprint_matches(current: Any, expected: str) -> bool:
    if current.template_fingerprint == expected:
        return True
    # Only already-paid legacy preflights need their historical binding format.
    from backend.answer_regions.answer_region_draft_service import (
        legacy_template_content_hash,
        legacy_template_path_hash,
    )

    try:
        return (
            legacy_template_path_hash(current.template_fingerprint) == expected
            or legacy_template_content_hash(current.front.path, current.back.path) == expected
        )
    except (OSError, TypeError, ValueError):
        return False
