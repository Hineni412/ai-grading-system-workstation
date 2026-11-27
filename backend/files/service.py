from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from backend.file_access import (
    ControlledFileError,
    ControlledFileExpired,
    ResolvedFile,
    resolve_controlled_file,
    stored_file_location,
)
from backend.files.data_transfer_service import ensure_controlled_path
from backend.files import storage_housekeeping
from backend.jobs.store import JobRecord, JobStore


class JobFileUnavailable(RuntimeError):
    """Raised when a job has not completed successfully."""


class JobFileNotFound(LookupError):
    """Raised when a job type does not publish a downloadable file."""


@dataclass(frozen=True, slots=True)
class JobFileRule:
    result_field: str
    allowed_suffixes: frozenset[str]
    root_name: str
    data_root_depth: int
    consume_after_download: bool = False


# 个人学情报告按场次留存在本机：下载后不删除，用户可在报表记录里手动删除。
# 其余 report_export 类型（成绩 Excel、批注原卷 PDF）维持下载后即删。
RETAINED_REPORT_TYPES = frozenset({"personal_analysis_html"})


JOB_FILE_RULES = {
    "review_lesson_export": JobFileRule(
        result_field="file_path", allowed_suffixes=frozenset({".html"}),
        root_name="reports_dir", data_root_depth=1, consume_after_download=True,
    ),
    "personal_report_bundle": JobFileRule(
        result_field="file_path", allowed_suffixes=frozenset({".html", ".zip"}),
        root_name="reports_dir", data_root_depth=1, consume_after_download=True,
    ),
    "wrong_question_export": JobFileRule(
        result_field="file_path", allowed_suffixes=frozenset({".pdf", ".docx", ".zip"}),
        root_name="reports_dir", data_root_depth=1, consume_after_download=True,
    ),
    "personalized_handout_export": JobFileRule(
        result_field="file_path", allowed_suffixes=frozenset({".pdf", ".docx", ".zip"}),
        root_name="reports_dir", data_root_depth=1, consume_after_download=True,
    ),
    "report_export": JobFileRule(
        result_field="file_path",
        allowed_suffixes=frozenset({".pdf", ".xlsx", ".html", ".zip"}),
        root_name="reports_dir",
        data_root_depth=1,
        consume_after_download=True,
    ),
    "assembly_export": JobFileRule(
        result_field="file_path",
        allowed_suffixes=frozenset({".docx", ".md", ".pdf"}),
        root_name="assembly_outputs_dir",
        data_root_depth=2,
    ),
    "ops_backup": JobFileRule(
        result_field="file_path",
        allowed_suffixes=frozenset({".zip"}),
        root_name="backups_dir",
        data_root_depth=1,
    ),
    "ops_transfer_export": JobFileRule(
        result_field="file_path",
        allowed_suffixes=frozenset({".zip"}),
        root_name="ops_outputs_dir",
        data_root_depth=2,
    ),
}


class JobFileService:
    def __init__(
        self,
        reports_dir: Path,
        *,
        assembly_outputs_dir: Path | None = None,
        backups_dir: Path | None = None,
        ops_outputs_dir: Path | None = None,
    ) -> None:
        self.reports_dir = Path(reports_dir)
        self.assembly_outputs_dir = (
            Path(assembly_outputs_dir) if assembly_outputs_dir is not None else None
        )
        self.backups_dir = Path(backups_dir) if backups_dir is not None else None
        self.ops_outputs_dir = (
            Path(ops_outputs_dir) if ops_outputs_dir is not None else None
        )

    def resolve(self, job: JobRecord) -> ResolvedFile:
        if job.status != "succeeded":
            raise JobFileUnavailable("Job file is not available.")
        rule = JOB_FILE_RULES.get(job.job_type)
        if rule is None:
            raise JobFileNotFound("Job does not publish a downloadable file.")
        path_value = job.result.get(rule.result_field)
        if path_value is None or not str(path_value).strip():
            raise ControlledFileExpired("Stored file is no longer available.")
        root = getattr(self, rule.root_name, None)
        if root is None:
            raise JobFileNotFound("Job does not publish a downloadable file.")
        data_root = root.parents[rule.data_root_depth - 1]
        return resolve_controlled_file(
            path_value,
            root=root,
            data_root=data_root,
            allowed_suffixes=rule.allowed_suffixes,
        )

    @staticmethod
    def should_consume(job: JobRecord) -> bool:
        rule = JOB_FILE_RULES.get(job.job_type)
        if not (rule and rule.consume_after_download):
            return False
        if (
            job.job_type == "report_export"
            and str(job.payload.get("report_type") or "") in RETAINED_REPORT_TYPES
        ):
            return False
        return True

    def is_retained_report(self, job: JobRecord) -> bool:
        return (
            job.job_type == "report_export"
            and str(job.payload.get("report_type") or "") in RETAINED_REPORT_TYPES
        )

    def delete_retained_file(self, job: JobRecord, store: JobStore) -> int | None:
        """删除一份留存的报告文件并清掉 job 的下载引用，返回释放字节数。

        已清空/已过期（文件引用不在）时幂等返回 None。顺序固定为先删文件再清
        记录：清记录失败时 resolve 会因文件缺失按过期处理，不留孤儿文件。
        """
        if not self.is_retained_report(job):
            raise JobFileNotFound("Job does not publish a retained report file.")
        try:
            resolved = self.resolve(job)
        except ControlledFileExpired:
            return None
        try:
            freed = resolved.path.stat().st_size
        except OSError:
            freed = 0
        if not self._unlink_file(job, resolved.path):
            return None
        store.clear_downloadable_file(job.id)
        return freed

    def consume_after_send(
        self,
        job: JobRecord,
        resolved: ResolvedFile,
        store: JobStore,
        modified_ns: int | None = None,
    ) -> None:
        if not self.should_consume(job):
            return
        if self._unlink_file(job, resolved.path, modified_ns=modified_ns):
            store.clear_downloadable_file(job.id)

    def reclaim_expired_files(
        self, store: JobStore, *, cutoff: float,
        job_ids: tuple[int | str, ...] | None = None,
        plan: storage_housekeeping.ReclaimPass | None = None,
    ) -> int:
        finished_before = datetime.fromtimestamp(cutoff).isoformat(sep=" ")
        if job_ids is None:
            jobs = store.downloadable_jobs(
                job_types=tuple(name for name, rule in JOB_FILE_RULES.items() if rule.consume_after_download),
                finished_before=finished_before if plan is None else None,
            )
        else:
            jobs = store.get_jobs([int(job_id) for job_id in job_ids]).values()
        removed = 0
        for job in jobs:
            if (job.status != "succeeded" or not self.should_consume(job)
                    or not job.finished_at or not job.result.get("file_path")):
                continue
            if plan is not None or job_ids is not None:
                try:
                    finished = datetime.fromisoformat(job.finished_at).timestamp()
                except (OverflowError, OSError, ValueError):
                    continue
                if finished > cutoff:
                    if plan is not None:
                        plan.revisit_at(job.id, finished + storage_housekeeping.DOWNLOAD_RETENTION_SECONDS)
                    continue
            try:
                try:
                    resolved = self.resolve(job)
                    modified = resolved.path.stat()
                except (ControlledFileExpired, FileNotFoundError):
                    pass  # Clear a stale saved download reference below.
                else:
                    if modified.st_mtime > cutoff:
                        if plan is not None:
                            plan.revisit_at(job.id, modified.st_mtime + storage_housekeeping.DOWNLOAD_RETENTION_SECONDS)
                        continue
                    if not self._unlink_file(job, resolved.path, modified_ns=modified.st_mtime_ns,
                                             raise_io_errors=plan is not None):
                        continue
                    removed += 1
                store.clear_downloadable_file(job.id)
            except ControlledFileError:
                continue
            except (OSError, sqlite3.Error):
                if plan is None:
                    continue
                plan.failed.add(job.id)
        return removed

    def _unlink_file(
        self, job: JobRecord, path: Path, *, modified_ns: int | None = None,
        raise_io_errors: bool = False,
    ) -> bool:
        try:
            root = self.reports_dir.absolute()
            candidate = stored_file_location(job.result["file_path"], root=root, data_root=root.parent)
            ensure_controlled_path(candidate, root.parent)
            if candidate.resolve() != path:
                return False
            if modified_ns is not None and path.stat().st_mtime_ns != modified_ns:
                return False
            from backend.files.storage_ledger import track_storage_paths
            with track_storage_paths(self.reports_dir.parent, path):
                path.unlink(missing_ok=True)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if raise_io_errors:
                raise
            return False
        except (ControlledFileError, ValueError):
            return False


def obsolete_derived_files(data_root: Path, *, apply: bool = False) -> dict:
    """Only retired formats with no remaining reader; never sweep cache/."""
    from backend.files.data_transfer_service import ensure_controlled_path
    root = Path(data_root)
    paths = [root / "cache" / "question_bank_skills.cache",
             root / "cache" / "chapter_exam_profiles.cache",
             root / "reports" / ".training_diagnosis" / "profiles.cache",
             root / "reports" / ".training_diagnosis" / "recent_requests.json"]
    pool = root / "cache" / "recommendation_pools"
    ensure_controlled_path(pool, root)
    if pool.is_dir():
        paths.extend(pool.glob("*.entry"))
    for retired in (root / "reports" / ".training_diagnosis" / "entries",
                    root / "reports" / ".training_diagnosis" / "last_display"):
        ensure_controlled_path(retired, root)
        if retired.is_dir():
            paths.extend(retired.glob("*.entry"))
    result = {"files": [], "bytes": 0, "applied": apply}
    for path in paths:
        ensure_controlled_path(path, root)
        if not path.is_file():
            continue
        result["files"].append(path.relative_to(root).as_posix())
        result["bytes"] += path.stat().st_size
        if apply:
            from backend.files.storage_ledger import track_storage_paths
            with track_storage_paths(root, path):
                path.unlink()
    return result

