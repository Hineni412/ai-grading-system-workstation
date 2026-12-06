from __future__ import annotations

import os
import json
import re
import sqlite3
import tempfile
import zlib
import zipfile
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.jobs.execution_locks import keyed_execution_locks
from backend.jobs.manager import JobContext, JobManager
from backend.files.data_transfer_service import (
    ExportEntry,
    build_export_manifest,
    default_export_sources,
    ensure_controlled_path,
)
from update_tools.backup_core import preview_backup

from .archive import ArchiveReader, OpsArchivePolicy, extract_validated_zip, inspect_zip
from .database_validation import (
    DATABASE_MEMBERS,
    migration_directories,
    validate_archive_databases,
    validate_staged_databases,
)
from .journal import (
    OpsOperationBusy,
    OpsOperationJournal,
    OpsOperationManifest,
)
from .lock import OpsOperationLock
from .incremental import (
    BackupDependencyError, backup_dependents, backup_manifest, materialized_backup, open_backup_archive, prepare_page_archive_entries,
    write_complete_backup, write_incremental_backup,
)
from .models import OpsOperation
from .plan_store import OpsPlanStore
from .write_service import _RESOURCE_BOUND_OPERATIONS, OpsWriteService


class OpsPreBackupFailed(RuntimeError):
    pass


BACKUP_KEEP = 1
_BACKUP_NAME = re.compile(
    r"backup_(\d{8}_\d{6})_([a-z_]+?)(?:_[0-9a-f]{8})?\.zip"
)
_DATABASE_SNAPSHOT_NAME = re.compile(r"(?:grading(?:_system)?|question_bank)_before_[^/\\]+\.(?:db|zip)")
_BACKUP_REASONS = frozenset(
    {
        "manual",
        "before_update",
        "before_apply",
        "before_restore",
        "before_import",
        "before_exam",
        "after_exam",
    }
)


def _backup_candidates(
    backups_dir: Path,
) -> list[tuple[int, str, Path]]:
    candidates: list[tuple[int, str, Path]] = []
    for path in backups_dir.glob("backup_*.zip"):
        match = _BACKUP_NAME.fullmatch(path.name)
        if match is None or match.group(2) not in _BACKUP_REASONS:
            continue
        if path.is_symlink() or not path.is_file():
            continue
        candidates.append((path.stat().st_mtime_ns, path.name, path))
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates


def prune_backups(paths: Any) -> int:
    """Keep the newest restore point, database coverage and required owners."""
    from backend.files.storage_ledger import track_storage_paths
    with track_storage_paths(Path(paths.data_root), Path(paths.backups_dir)):
        journal = OpsOperationJournal(Path(paths.ops_state_dir))
        if journal.pending_exists():
            return 0
        candidates = _backup_candidates(Path(paths.backups_dir))
        freed = 0
        retained_databases: set[str] = set()
        for index, (_stamp, _name, path) in enumerate(candidates):
            try:
                manifest = backup_manifest(path)
                if manifest is None:
                    with zipfile.ZipFile(path) as archive:
                        members = archive.namelist()
                else:
                    members = manifest["files"]
                databases = {name for name in members if name.startswith("user_data/databases/") and name.endswith(".db")}
                # A newer backup of one database cannot replace the other database's
                # last restore point. Ordinary grading backups include both.
                if index < BACKUP_KEEP or not databases.issubset(retained_databases):
                    retained_databases.update(databases)
                    continue
                if backup_dependents(Path(paths.backups_dir), path.name):
                    retained_databases.update(databases)
                    continue
                size = path.stat().st_size
                path.unlink()
            except (OSError, BackupDependencyError, zipfile.BadZipFile):
                continue
            freed += size
        return freed


def delete_backup(paths: Any, filename: str) -> int:
    """Delete one backup zip by name; returns freed bytes."""
    from backend.files.storage_ledger import track_storage_paths
    with track_storage_paths(Path(paths.data_root), Path(paths.backups_dir)):
        name = str(filename)
        if name != Path(name).name or not (_BACKUP_NAME.fullmatch(name) or _DATABASE_SNAPSHOT_NAME.fullmatch(name)):
            raise ValueError("backup filename is invalid")
        journal = OpsOperationJournal(Path(paths.ops_state_dir))
        with OpsOperationLock(Path(paths.ops_state_dir), timeout_seconds=2).acquire():
            if journal.pending_exists():
                raise OpsOperationBusy("another ops operation is pending")
            target = Path(paths.backups_dir) / name
            if target.is_symlink() or not target.is_file():
                raise FileNotFoundError(name)
            dependents = backup_dependents(Path(paths.backups_dir), name)
            if dependents:
                raise BackupDependencyError("其他备份仍需要这份文件：" + "、".join(dependents))
            if name.endswith(".db"):
                wal = target.with_name(name + "-wal")
                if wal.exists() and wal.stat().st_size:
                    raise BackupDependencyError("数据库副本还有未合并的写入，请关闭占用后再处理。")
            size = target.stat().st_size
            target.unlink()
            if name.endswith(".db"):
                for suffix in ("-wal", "-shm"):
                    companion = target.with_name(name + suffix)
                    if companion.is_file() and not companion.is_symlink():
                        try:
                            companion_size = companion.stat().st_size
                            companion.unlink()
                            size += companion_size
                        except OSError:
                            pass
            return size


def register_ops_job_handlers(manager: JobManager, *, paths: Any) -> None:
    manager.register(
        "ops_backup",
        lambda context: run_ops_backup_job(context=context, paths=paths),
    )
    manager.register(
        "ops_transfer_export",
        lambda context: run_ops_transfer_export_job(context=context, paths=paths),
    )
    manager.register(
        "ops_restore_prepare",
        lambda context: run_ops_restore_prepare_job(context=context, paths=paths),
    )
    manager.register(
        "ops_migration_prepare",
        lambda context: run_ops_migration_prepare_job(context=context, paths=paths),
    )
    manager.register(
        "ops_transfer_import_prepare",
        lambda context: run_ops_transfer_import_prepare_job(context=context, paths=paths),
    )


def run_ops_backup_job(*, context: JobContext, paths: Any) -> dict[str, object]:
    from backend.files.storage_ledger import track_storage_paths
    with track_storage_paths(Path(paths.data_root), Path(paths.backups_dir)):
        parameters = _validate_online_payload(context, OpsOperation.BACKUP, paths)
        reason = str(parameters.get("reason") or "")
        if not reason:
            raise ValueError("backup reason is required")
        with (
            OpsOperationLock(Path(paths.ops_state_dir)).acquire(
                cancel_check=context.raise_if_cancelled
            ),
            keyed_execution_locks(["ops-write"], cancel_check=context.raise_if_cancelled),
        ):
            context.report(0.05, "ops_backup", "preparing")
            output_root = Path(paths.backups_dir)
            output_root.mkdir(parents=True, exist_ok=True)
            stem = f"backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{reason}"
            destination = output_root / f"{stem}.zip"
            if destination.exists():
                operation_id = str(context.payload["operation_id"])
                destination = output_root / f"{stem}_{operation_id[:8]}.zip"
            if destination.exists():
                raise FileExistsError("backup destination already exists")
            filename = destination.name
            from contextlib import ExitStack as _StorageExitStack
            from pathlib import Path as _StoragePath
            from backend.files.storage_ledger import track_storage_files
            with _StorageExitStack() as _storage_lifecycle_199:
                with tempfile.TemporaryDirectory(
                    dir=output_root,
                    prefix=f".job-{context.job_id}-",
                ) as staging_value:
                    _storage_lifecycle_199.enter_context(track_storage_files(_StoragePath(staging_value)))
                    staging_root = Path(staging_value)
                    archive_path = staging_root / "backup.zip"
                    scopes = list(parameters.get("scopes") or [])
                    entries = _backup_entries(paths, staging_root, scopes=scopes)
                    if parameters.get("full"):
                        write_complete_backup(entries, archive_path, backups_dir=output_root)
                        # write_complete_backup returns the destination path, not the
                        # incremental writer's stats dict — report the same keys.
                        with zipfile.ZipFile(archive_path) as written:
                            written_count = len(written.namelist())
                        storage = {"reused_files": 0, "stored_files": written_count,
                                   "file_count": written_count}
                    else:
                        storage = write_incremental_backup(entries, archive_path, filename=filename, backups_dir=output_root)
                    with open_backup_archive(archive_path, backups_dir=output_root) as backup:
                        _validate_zip(backup, paths=paths)
                    context.report(0.9, "ops_backup", "ready_to_publish")
                    context.raise_if_cancelled()
                    os.replace(archive_path, destination)
            prune_backups(paths)
            context.report(1.0, "ops_backup", "published")
            return {
                "operation_id": str(context.payload["operation_id"]),
                "operation": OpsOperation.BACKUP.value,
                "outcome": "published",
                "filename": filename,
                "file_path": str(destination),
                "file_count": len(entries),
                **storage,
            }


def run_ops_transfer_export_job(
    *,
    context: JobContext,
    paths: Any,
) -> dict[str, object]:
    from backend.files.storage_ledger import track_storage_paths
    with track_storage_paths(Path(paths.data_root), Path(paths.ops_outputs_dir)):
        parameters = _validate_online_payload(
            context,
            OpsOperation.TRANSFER_EXPORT,
            paths,
        )
        scope = str(parameters.get("scope") or "")
        if scope not in {"lean", "full"}:
            raise ValueError("export scope is invalid")
        with (
            OpsOperationLock(Path(paths.ops_state_dir)).acquire(
                cancel_check=context.raise_if_cancelled
            ),
            keyed_execution_locks(["ops-write"], cancel_check=context.raise_if_cancelled),
        ):
            context.report(0.05, "ops_transfer_export", "preparing")
            output_root = Path(paths.outputs_dir) / "ops"
            output_root.mkdir(parents=True, exist_ok=True)
            filename = (
                f"data_export_{scope}_{datetime.now().strftime('%Y%m%d_%H%M%S')}_"
                f"{context.job_id}.zip"
            )
            destination = output_root / filename
            from contextlib import ExitStack as _StorageExitStack
            from pathlib import Path as _StoragePath
            from backend.files.storage_ledger import track_storage_files
            with _StorageExitStack() as _storage_lifecycle_264:
                with tempfile.TemporaryDirectory(
                    dir=output_root,
                    prefix=f".job-{context.job_id}-",
                ) as staging_value:
                    _storage_lifecycle_264.enter_context(track_storage_files(_StoragePath(staging_value)))
                    staging_root = Path(staging_value)
                    archive_path = staging_root / "export.zip"
                    entries = _transfer_export_entries(
                        paths,
                        staging_root,
                        scope=scope,
                    )
                    write_complete_backup(entries, archive_path, backups_dir=Path(paths.backups_dir))
                    _validate_zip(archive_path, paths=paths)
                    context.report(0.9, "ops_transfer_export", "ready_to_publish")
                    context.raise_if_cancelled()
                    os.replace(archive_path, destination)
            context.report(1.0, "ops_transfer_export", "published")
            return {
                "operation_id": str(context.payload["operation_id"]),
                "operation": OpsOperation.TRANSFER_EXPORT.value,
                "outcome": "published",
                "filename": filename,
                "file_path": str(destination),
                "file_count": len(entries),
            }


def create_safety_backup(
    *,
    paths: Any,
    reason: str,
    operation_id: str,
    archive_names: Iterable[str],
) -> Path:
    from backend.files.storage_ledger import track_storage_paths
    with track_storage_paths(Path(paths.data_root), Path(paths.backups_dir)):
        output_root = Path(paths.backups_dir)
        output_root.mkdir(parents=True, exist_ok=True)
        filename = f"backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{reason}.zip"
        destination = output_root / filename
        if destination.exists():
            filename = (
                f"backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{reason}_"
                f"{operation_id[:8]}.zip"
            )
            destination = output_root / filename
        try:
            from contextlib import ExitStack as _StorageExitStack
            from pathlib import Path as _StoragePath
            from backend.files.storage_ledger import track_storage_files
            with _StorageExitStack() as _storage_lifecycle_311:
                with tempfile.TemporaryDirectory(
                    dir=output_root,
                    prefix=f".safety-{operation_id}-",
                ) as staging_value:
                    _storage_lifecycle_311.enter_context(track_storage_files(_StoragePath(staging_value)))
                    staging_root = Path(staging_value)
                    archive_path = staging_root / "safety.zip"
                    entries = _safety_backup_entries(
                        paths,
                        staging_root,
                        archive_names=archive_names,
                    )
                    if entries:
                        reused = _reusable_automatic_backup(output_root, entries)
                        if reused is not None:
                            return reused
                    write_complete_backup(entries, archive_path, backups_dir=output_root)
                    _validate_zip(
                        archive_path,
                        paths=paths,
                        required_members={str(entry.arc_name) for entry in entries},
                    )
                    os.replace(archive_path, destination)
        except Exception as exc:
            destination.unlink(missing_ok=True)
            raise OpsPreBackupFailed("preparation safety backup failed") from exc
        return destination


def _reusable_automatic_backup(
    backups_dir: Path,
    entries: list[ExportEntry],
) -> Path | None:
    """Return the newest automatic backup when it already covers ``entries``.

    Byte-identical member content means the new zip would only duplicate an
    existing restore point, so the existing file is reused instead.  Any read
    failure falls back to writing a fresh backup.
    """
    try:
        candidates = _backup_candidates(backups_dir)
        if not candidates:
            return None
        candidate = candidates[0][2]
        return candidate if _automatic_backup_matches(candidate, entries) else None
    except Exception:
        return None


def _automatic_backup_matches(candidate: Path, entries: list[ExportEntry]) -> bool:
    sources = {str(entry.arc_name): Path(entry.source_path) for entry in entries}
    originals = set()
    for name, source in sources.items():
        if name.endswith("/page_archive_receipt.json"):
            receipt = json.loads(source.read_text(encoding="utf-8"))
            if receipt.get("state") != "restored":
                originals.update("user_data/archives/answer_page_originals/" + item["path"] for item in receipt["files"])
    with zipfile.ZipFile(candidate, "r") as archive:
        infos = archive.infolist()
        if {info.filename for info in infos} != set(sources) | originals:
            return False
        by_name = {name: archive.getinfo(name) for name in sources}
        for arc_name, info in by_name.items():
            if int(info.file_size) != sources[arc_name].stat().st_size:
                return False
        for arc_name, info in by_name.items():
            if _source_crc32(sources[arc_name]) != int(info.CRC):
                return False
        for arc_name, info in by_name.items():
            if not _member_bytes_equal(archive, info, sources[arc_name]):
                return False
    with materialized_backup(candidate) as complete:
        if complete != candidate:
            return False
    return True


def _source_crc32(source: Path) -> int:
    checksum = 0
    with source.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum = zlib.crc32(chunk, checksum)
    return checksum


def _member_bytes_equal(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    source: Path,
) -> bool:
    with archive.open(info, "r") as member, source.open("rb") as stream:
        while True:
            member_chunk = member.read(1024 * 1024)
            source_chunk = stream.read(1024 * 1024)
            if member_chunk != source_chunk:
                return False
            if not member_chunk:
                return True


def run_ops_restore_prepare_job(
    *,
    context: JobContext,
    paths: Any,
) -> dict[str, object]:
    return _run_offline_prepare(
        context=context,
        paths=paths,
        operation=OpsOperation.RESTORE,
        backup_reason="before_restore",
    )


def run_ops_transfer_import_prepare_job(
    *,
    context: JobContext,
    paths: Any,
) -> dict[str, object]:
    return _run_offline_prepare(
        context=context,
        paths=paths,
        operation=OpsOperation.TRANSFER_IMPORT,
        backup_reason="before_import",
    )


def run_ops_migration_prepare_job(
    *,
    context: JobContext,
    paths: Any,
) -> dict[str, object]:
    return _run_offline_prepare(
        context=context,
        paths=paths,
        operation=OpsOperation.MIGRATION,
        backup_reason="before_update",
    )


def _run_offline_prepare(
    *,
    context: JobContext,
    paths: Any,
    operation: OpsOperation,
    backup_reason: str,
) -> dict[str, object]:
    from backend.files.storage_ledger import track_storage_paths
    with track_storage_paths(Path(paths.data_root), Path(paths.ops_state_dir) / "operations" / str(context.payload.get("operation_id", ""))):
        parameters = _validate_online_payload(context, operation, paths)
        operation_id = str(context.payload.get("operation_id") or "")
        journal = OpsOperationJournal(Path(paths.ops_state_dir))
        with (
            OpsOperationLock(Path(paths.ops_state_dir)).acquire(
                cancel_check=context.raise_if_cancelled
            ),
            keyed_execution_locks(["ops-write"], cancel_check=context.raise_if_cancelled),
        ):
            if journal.pending_exists():
                from .journal import OpsOperationBusy

                raise OpsOperationBusy("another ops operation is pending")
            operation_root = Path(paths.ops_state_dir) / "operations" / operation_id
            staging_root = operation_root / "staging"
            try:
                if operation is OpsOperation.RESTORE:
                    source = Path(paths.backups_dir) / str(parameters["backup_filename"])
                    with open_backup_archive(source) as backup:
                        extract_validated_zip(
                            backup, staging_root,
                            policy=OpsWriteService(paths, plan_store=OpsPlanStore()).archive_policy,
                            allowed_roots={"user_data", "config", "logs"},
                        )
                    validate_staged_databases(
                        staging_root,
                        migration_dirs=migration_directories(paths),
                    )
                elif operation is OpsOperation.TRANSFER_IMPORT:
                    source = (
                        Path(paths.ops_state_dir)
                        / "uploads"
                        / f"{parameters['upload_id']}.zip"
                    )
                    with open_backup_archive(source, backups_dir=Path(paths.backups_dir)) as backup:
                        extract_validated_zip(
                            backup, staging_root,
                            policy=OpsWriteService(paths, plan_store=OpsPlanStore()).archive_policy,
                            allowed_roots={"user_data", "config"},
                        )
                    validate_staged_databases(
                        staging_root,
                        migration_dirs=migration_directories(paths),
                    )
                else:
                    staging_root.mkdir(parents=True, exist_ok=True)
                    OpsWriteService(paths, plan_store=OpsPlanStore()).migration_previews(
                        str(parameters["target"])
                    )
                context.raise_if_cancelled()
                context.report(
                    0.1,
                    f"ops_{operation.value}_prepare",
                    "creating_safety_backup",
                )
                replacement_names = _prepared_replacement_names(
                    operation=operation,
                    parameters=parameters,
                    staging_root=staging_root,
                )
                preparation_backup = create_safety_backup(
                    paths=paths,
                    reason=backup_reason,
                    operation_id=operation_id,
                    archive_names=replacement_names,
                )
                context.raise_if_cancelled()
                created_at = datetime.now().astimezone().isoformat(timespec="seconds")
                manifest = OpsOperationManifest(
                    operation_id=operation_id,
                    operation=operation.value,
                    parameters=parameters,
                    resource_fingerprint=(
                        OpsWriteService(
                            paths,
                            plan_store=OpsPlanStore(),
                        ).migration_files_fingerprint(str(parameters["target"]))
                        if operation is OpsOperation.MIGRATION
                        else str(context.payload["resource_fingerprint"])
                    ),
                    staging_root=str(staging_root),
                    preparation_backup=str(preparation_backup),
                    created_at=created_at,
                )
                journal.prepare(manifest)
            except Exception:
                if operation_root.exists():
                    import shutil

                    shutil.rmtree(operation_root, ignore_errors=True)
                raise
            context.report(1.0, f"ops_{operation.value}_prepare", "restart_required")
            result = {
                "operation_id": operation_id,
                "operation": operation.value,
                "outcome": "prepared_restart_required",
                "backup_filename": preparation_backup.name,
            }
            if operation is OpsOperation.MIGRATION:
                result["target"] = str(parameters["target"])
            return result


def _validate_online_payload(
    context: JobContext,
    operation: OpsOperation,
    paths: Any,
) -> dict[str, object]:
    if str(context.payload.get("operation") or "") != operation.value:
        raise ValueError("ops job operation is invalid")
    parameters = context.payload.get("parameters")
    if not isinstance(parameters, dict):
        raise ValueError("ops job parameters are invalid")
    if operation in _RESOURCE_BOUND_OPERATIONS:
        expected = str(context.payload.get("resource_fingerprint") or "")
        service = OpsWriteService(paths, plan_store=OpsPlanStore())
        current = service.resource_fingerprint(operation, parameters)
        if not expected or current != expected:
            raise ValueError("preflight resource changed")
    return dict(parameters)


def _backup_entries(
    paths: Any,
    staging_root: Path,
    *,
    scopes: list[object],
) -> list[ExportEntry]:
    preview = preview_backup(path_manager=paths, scopes=[str(item) for item in scopes])
    entries: list[ExportEntry] = []
    snapshots = {
        "user_data/databases/grading_system.db": (
            Path(paths.db_path),
            staging_root / "grading_system.db",
        ),
        "user_data/databases/question_bank.db": (
            Path(paths.qb_db_path),
            staging_root / "question_bank.db",
        ),
    }
    for arc_name in preview["files"]:
        name = str(arc_name)
        if name.endswith((".db-wal", ".db-shm")):
            continue
        if name in snapshots:
            source, snapshot = snapshots[name]
            _sqlite_snapshot(source, snapshot)
            entries.append(
                ExportEntry(snapshot, name, snapshot.stat().st_size, staging_root)
            )
            continue
        source = _backup_source_path(paths, name)
        try:
            size_bytes = source.stat().st_size
        except OSError:
            continue
        entries.append(
            ExportEntry(source, name, size_bytes, _backup_source_root(paths, name))
        )
    return entries


def _safety_backup_entries(
    paths: Any,
    staging_root: Path,
    *,
    archive_names: Iterable[str],
) -> list[ExportEntry]:
    entries: list[ExportEntry] = []
    seen: set[str] = set()
    for index, raw_name in enumerate(sorted(str(item) for item in archive_names)):
        name = Path(raw_name.replace("\\", "/")).as_posix()
        pure = Path(name)
        if (
            not pure.parts
            or pure.is_absolute()
            or ".." in pure.parts
            or pure.parts[0] not in {"user_data", "config", "logs"}
            or name in seen
        ):
            raise ValueError("safety backup member is invalid")
        seen.add(name)
        source = _backup_source_path(paths, name)
        if not source.exists() and not source.is_symlink():
            continue
        if not source.is_file() or source.is_symlink():
            raise ValueError("safety backup source is not a regular file")
        if name in DATABASE_MEMBERS:
            snapshot = staging_root / "database-snapshots" / f"{index}.db"
            snapshot.parent.mkdir(parents=True, exist_ok=True)
            _sqlite_snapshot(source, snapshot)
            entries.append(
                ExportEntry(snapshot, name, snapshot.stat().st_size, staging_root)
            )
            continue
        entries.append(
            ExportEntry(
                source,
                name,
                source.stat().st_size,
                _backup_source_root(paths, name),
            )
        )
    # A partial replacement may name a page without naming its live receipt.
    # Save the associated page group so this safety ZIP is independently usable.
    sessions = {tuple(Path(entry.arc_name).parts[:3]) for entry in entries
                if Path(entry.arc_name).parts[:2] == ("user_data", "exams")}
    for parts in sorted(sessions):
        receipt_name = "/".join(parts) + "/page_archive_receipt.json"
        receipt_path = _backup_source_path(paths, receipt_name)
        if not receipt_path.is_file():
            continue
        ensure_root = Path(paths.data_root)
        ensure_controlled_path(receipt_path, ensure_root)
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        names = []
        for item in receipt["files"]:
            current = item.get("archive_path") if receipt.get("version") == 2 else item["path"]
            if current and (ensure_root / current).is_file():
                names.append("user_data/" + current)
            elif (ensure_root / item["path"]).is_file():
                names.append("user_data/" + item["path"])
        if receipt_name not in seen and not seen.intersection(names):
            continue
        for name in [receipt_name, *names]:
            if name not in seen:
                source = _backup_source_path(paths, name)
                ensure_controlled_path(source, ensure_root)
                if not source.is_file():
                    continue
                entries.append(ExportEntry(source, name, source.stat().st_size, ensure_root))
                seen.add(name)
    return entries


def _prepared_replacement_names(
    *,
    operation: OpsOperation,
    parameters: dict[str, object],
    staging_root: Path,
) -> tuple[str, ...]:
    if operation is OpsOperation.MIGRATION:
        requested = str(parameters["target"])
        targets = (
            ("grading", "question_bank")
            if requested == "all"
            else (requested,)
        )
        by_target = {target: member for member, target in DATABASE_MEMBERS.items()}
        return tuple(by_target[target] for target in targets)
    return tuple(
        path.relative_to(staging_root).as_posix()
        for path in sorted(staging_root.rglob("*"))
        if path.is_file()
    )


def _transfer_export_entries(
    paths: Any,
    staging_root: Path,
    *,
    scope: str,
) -> list[ExportEntry]:
    entries = build_export_manifest(
        default_export_sources(Path(paths.project_root), Path(paths.data_root)),
        scope=scope,
    )
    snapshot_root = staging_root / "database-snapshots"
    snapshots = {
        Path(paths.db_path).resolve(strict=False): snapshot_root
        / "grading_system.db",
        Path(paths.qb_db_path).resolve(strict=False): snapshot_root
        / "question_bank.db",
    }
    prepared: list[ExportEntry] = []
    for entry in entries:
        snapshot = snapshots.get(Path(entry.source_path).resolve(strict=False))
        if snapshot is None:
            prepared.append(entry)
            continue
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        _sqlite_snapshot(Path(entry.source_path), snapshot)
        prepared.append(
            ExportEntry(
                snapshot,
                str(entry.arc_name),
                snapshot.stat().st_size,
                staging_root,
            )
        )
    return prepare_page_archive_entries(prepared, staging_root)


def _backup_source_path(paths: Any, arc_name: str) -> Path:
    from update_tools.backup_core import taxonomy_backup_target
    if target := taxonomy_backup_target(paths, arc_name):
        return target
    parts = Path(arc_name).parts
    if parts[0] == "user_data":
        return Path(paths.data_root).joinpath(*parts[1:])
    if parts[0] == "config":
        return Path(paths.project_root).joinpath(*parts)
    if parts[0] == "logs":
        return Path(paths.logs_dir).joinpath(*parts[1:])
    raise ValueError("backup source is invalid")


def _backup_source_root(paths: Any, arc_name: str) -> Path:
    from update_tools.backup_core import taxonomy_backup_target
    if target := taxonomy_backup_target(paths, arc_name):
        return target.parent
    parts = Path(arc_name).parts
    if parts[0] == "user_data":
        return Path(paths.data_root)
    if parts[0] == "config":
        return Path(paths.project_root) / "config"
    if parts[0] == "logs":
        return Path(paths.logs_dir)
    raise ValueError("backup source is invalid")


def _sqlite_snapshot(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError("database source is missing")
    with closing(sqlite3.connect(source)) as source_connection:
        with closing(sqlite3.connect(destination)) as destination_connection:
            source_connection.backup(destination_connection)


def _validate_zip(
    path: Path | ArchiveReader,
    *,
    paths: Any,
    required_members: Iterable[str] = (),
) -> None:
    inspection = inspect_zip(
        path,
        policy=OpsArchivePolicy(),
        allowed_roots={"user_data", "config", "logs"},
    )
    validate_archive_databases(
        path,
        inspection,
        required_members=required_members,
        migration_dirs=migration_directories(paths),
    )


__all__ = [
    "OpsPreBackupFailed",
    "create_safety_backup",
    "register_ops_job_handlers",
    "run_ops_backup_job",
    "run_ops_migration_prepare_job",
    "run_ops_restore_prepare_job",
    "run_ops_transfer_import_prepare_job",
    "run_ops_transfer_export_job",
]
