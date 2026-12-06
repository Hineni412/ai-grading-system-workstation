from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import time
import zipfile
from contextlib import closing
from itertools import zip_longest
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from path_manager import get_path_manager
from update_tools.migrate_db import run_migrations

from .archive import OpsArchivePolicy, extract_validated_zip, inspect_zip
from .database_validation import (
    DATABASE_MEMBERS,
    migration_directories,
    validate_archive_databases,
    validate_live_databases,
    validate_staged_databases,
)
from .jobs import (
    create_safety_backup,
    prune_backups,
    run_ops_migration_prepare_job,
)
from .journal import (
    OpsJournalError,
    OpsJournalInvalid,
    OpsOperationJournal,
    OpsOperationManifest,
)
from .lock import OpsLockBusy, OpsOperationLock
from .incremental import materialized_backup, open_backup_archive
from .plan_store import OpsPlanStore
from .write_service import OpsWriteService, _file_revision


LOGGER = logging.getLogger(__name__)


class _QuietLogger:
    def info(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    def error(self, *_args: Any, **_kwargs: Any) -> None:
        return None


def apply_confirmed_migrations(*, paths: Any, target: str = 'all',
                               cleanup_finished: bool = True) -> dict[str, object]:
    """Apply an explicitly requested offline update through protected maintenance."""
    journal = OpsOperationJournal(Path(paths.ops_state_dir))
    if journal.pending_exists():
        raise OpsLockBusy("another protected operation is pending")
    service = OpsWriteService(paths, plan_store=OpsPlanStore())
    preflight = service.preflight(SimpleNamespace(operation="migration", target=target))
    pending = int(preflight["summary"]["pending_migrations"])
    if pending == 0:
        return {"status": "current", "migrations_applied": 0}
    plan = service.consume_plan(str(preflight["confirmation_token"]))
    payload = service.build_job_payload(plan)
    context = SimpleNamespace(
        payload=payload,
        raise_if_cancelled=lambda: None,
        report=lambda *_args: None,
    )
    run_ops_migration_prepare_job(context=context, paths=paths)
    apply_pending_operation(paths=paths, cleanup_finished=cleanup_finished)
    record = journal.load_public(str(payload["operation_id"]))
    return {
        "status": record["status"],
        "result_code": record["result_code"],
        "operation_id": payload["operation_id"],
        "backup_path": str(Path(paths.backups_dir) / str(record["recovery"]["backup_filename"])),
        "migrations_applied": pending if record["status"] == "applied" else 0,
    }


def apply_pending_operation(*, paths: Any, cleanup_finished: bool = True) -> int:
    journal = OpsOperationJournal(Path(paths.ops_state_dir))
    try:
        record = journal.pending_record()
    except OpsJournalInvalid:
        return 2
    if record is None:
        return 0
    try:
        with OpsOperationLock(Path(paths.ops_state_dir)).acquire():
            return _apply_pending_locked(
                paths=paths, journal=journal, cleanup_finished=cleanup_finished)
    except OpsLockBusy:
        return 2


def _apply_pending_locked(*, paths: Any, journal: OpsOperationJournal,
                          cleanup_finished: bool = True) -> int:
    try:
        record = journal.pending_record()
    except OpsJournalInvalid:
        return 2
    if record is None:
        return 0
    from backend.files.storage_ledger import track_storage_paths
    with track_storage_paths(Path(paths.data_root), Path(paths.data_root)):
        operation_id = record.manifest.operation_id
        if record.status == "applying":
            try:
                state = journal.load_apply_state(operation_id)
            except OpsJournalInvalid:
                journal.mark_rolled_back(operation_id, result_code="crash_before_changes")
                return 0
            try:
                _rollback(paths=paths, state=state)
                validate_live_databases(
                    paths,
                    database_members=_state_existing_database_members(state),
                    migration_dirs=migration_directories(paths),
                    require_no_companions=_state_touches_databases(state),
                )
            except Exception:
                journal.mark_failed(operation_id, result_code="rollback_failed")
                return 2
            journal.mark_rolled_back(operation_id, result_code="crash_recovered")
            return 0
        if record.status != "restart_required":
            journal.mark_failed(operation_id, result_code="invalid_pending_state")
            return 2
        manifest = journal.claim_pending()
        if manifest is None:
            return 0
        apply_started = False
        database_members: tuple[str, ...] = ()
        try:
            _revalidate_and_stage(paths=paths, manifest=manifest)
            replacement_names = _manifest_replacement_names(manifest)
            database_members = tuple(
                name for name in replacement_names if name in DATABASE_MEMBERS
            )
            _validate_safety_backup(
                Path(manifest.preparation_backup),
                paths=paths,
            )
            apply_backup = create_safety_backup(
                paths=paths,
                reason="before_apply",
                operation_id=operation_id,
                archive_names=replacement_names,
            )
            rollback_members = _existing_replacement_names(
                paths,
                replacement_names,
            )
            _validate_safety_backup(
                apply_backup,
                paths=paths,
                required_members=rollback_members,
            )
            journal.start_apply(operation_id, apply_backup)
            apply_started = True
            if manifest.operation == "migration":
                _apply_migrations(paths=paths, manifest=manifest, journal=journal)
            else:
                _apply_overlay(paths=paths, manifest=manifest, journal=journal)
            validate_live_databases(
                paths,
                database_members=database_members,
                migration_dirs=migration_directories(paths),
                require_no_companions=bool(database_members),
            )
        except Exception:
            if apply_started:
                try:
                    state = journal.load_apply_state(operation_id)
                    _rollback(paths=paths, state=state)
                    validate_live_databases(
                        paths,
                        database_members=_state_existing_database_members(state),
                        migration_dirs=migration_directories(paths),
                        require_no_companions=bool(database_members),
                    )
                except Exception:
                    journal.mark_failed(operation_id, result_code="rollback_failed")
                    return 2
            journal.mark_rolled_back(operation_id, result_code="apply_failed_rolled_back")
            return 0
        journal.mark_applied(operation_id)
        if cleanup_finished:
            with contextlib.suppress(OSError, OpsJournalError):
                prune_backups(paths)
                journal.prune_finished_staging(keep_operation_id=operation_id)
        return 0


def _revalidate_and_stage(*, paths: Any, manifest: OpsOperationManifest) -> None:
    service = OpsWriteService(paths, plan_store=OpsPlanStore())
    staging = Path(manifest.staging_root)
    operation_root = Path(paths.ops_state_dir) / "operations" / manifest.operation_id
    _require_within(staging, operation_root)
    if staging.exists():
        _reject_link(staging)
    if manifest.operation == "migration":
        target = str(manifest.parameters["target"])
        if service.migration_files_fingerprint(target) != manifest.resource_fingerprint:
            raise ValueError("migration files changed after preparation")
        service.migration_previews(target)
        return
    if manifest.operation == "restore":
        source = Path(paths.backups_dir) / str(manifest.parameters["backup_filename"])
        allowed_roots = {"user_data", "config", "logs"}
        open_source = open_backup_archive
    elif manifest.operation == "transfer_import":
        source = Path(paths.ops_state_dir) / "uploads" / f"{manifest.parameters['upload_id']}.zip"
        allowed_roots = {"user_data", "config"}
        open_source = materialized_backup
    else:
        raise ValueError("unsupported offline operation")
    if not source.is_file() or source.is_symlink():
        raise FileNotFoundError("prepared source is missing")
    if _file_revision(source) != manifest.resource_fingerprint:
        raise ValueError("prepared source changed")
    if staging.exists():
        shutil.rmtree(staging)
    with open_source(source, backups_dir=Path(paths.backups_dir)) as archive:
        extract_validated_zip(
            archive, staging, policy=OpsArchivePolicy(), allowed_roots=allowed_roots
        )
    validate_staged_databases(
        staging,
        migration_dirs=migration_directories(paths),
    )


def _validate_safety_backup(
    path: Path,
    *,
    paths: Any,
    required_members: tuple[str, ...] = (),
) -> None:
    with materialized_backup(path, backups_dir=Path(paths.backups_dir)) as complete:
        inspection = inspect_zip(
            complete, policy=OpsArchivePolicy(), allowed_roots={"user_data", "config", "logs"},
        )
        validate_archive_databases(
            complete, inspection, required_members=required_members,
            migration_dirs=migration_directories(paths),
        )


def _apply_overlay(*, paths: Any, manifest: OpsOperationManifest, journal: OpsOperationJournal) -> None:
    staging = Path(manifest.staging_root)
    for source in sorted(path for path in staging.rglob("*") if path.is_file()):
        _reject_link_chain(source, staging)
        archive_name = source.relative_to(staging).as_posix()
        target = _target_for_archive_name(paths, archive_name)
        journal.record_replacement(
            manifest.operation_id,
            target=target,
            archive_name=archive_name,
            existed=target.is_file(),
        )
        if archive_name in DATABASE_MEMBERS:
            _prepare_database_target(
                target=target,
                archive_name=archive_name,
                operation_id=manifest.operation_id,
                journal=journal,
                checkpoint=False,
            )
            _replace_database_file(source, target)
        else:
            _replace_staged_file(source, target)


def _apply_migrations(*, paths: Any, manifest: OpsOperationManifest, journal: OpsOperationJournal) -> None:
    requested = str(manifest.parameters["target"])
    targets = ("grading", "question_bank") if requested == "all" else (requested,)
    for target_name in targets:
        db_path = Path(paths.db_path if target_name == "grading" else paths.qb_db_path)
        archive_name = (
            "user_data/databases/grading_system.db"
            if target_name == "grading"
            else "user_data/databases/question_bank.db"
        )
        journal.record_replacement(
            manifest.operation_id,
            target=db_path,
            archive_name=archive_name,
            existed=db_path.is_file(),
        )
        _prepare_database_target(
            target=db_path,
            archive_name=archive_name,
            operation_id=manifest.operation_id,
            journal=journal,
            checkpoint=True,
        )
        previous_display_source = None
        if target_name == "question_bank":
            from question_bank.services.question_projection import display_source, projection_path

            if projection_path(db_path, Path(paths.data_root)).is_file():
                with contextlib.suppress(OSError, sqlite3.Error):
                    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as bank:
                        bank.execute("BEGIN")
                        previous_display_source = display_source(bank)
        report = run_migrations(
            target_name,
            db_path=db_path,
            migrations_dir=Path(paths.project_root) / "migrations" / target_name,
            logger_override=_QuietLogger(),
            create_backup=False,
        )
        if report.error:
            raise RuntimeError("migration apply failed")
        applied = [item.name for item in report.results if item.status == "applied"]
        if "067_compact_evidence_link_groups" in applied:
            _compact_evidence_link_database(db_path)
        if "065_paper_review_sources" in applied:
            from question_bank.mastery.current import backfill_training_scopes
            from question_bank.services.question_projection import backfill_review_sections

            with closing(sqlite3.connect(db_path)) as bank, bank:
                backfill_training_scopes(bank)
            # The display database is derived. A damaged or missing projection
            # can be regenerated via its existing maintenance entry.
            with contextlib.suppress(OSError, sqlite3.Error, ValueError):
                with closing(sqlite3.connect(db_path)) as bank:
                    backfill_review_sections(bank, db_path, Path(paths.data_root))
        _checkpoint_database(db_path)
        _remove_database_companions(db_path)
        storage_migrations = {"067_compact_evidence_link_groups", "068_paper_delete_cleanup"}
        if previous_display_source is not None and applied and storage_migrations.issuperset(applied):
            from question_bank.services.question_projection import rebase_display_after_storage_migration

            try:
                rebase_display_after_storage_migration(db_path, Path(paths.data_root), previous_display_source)
            except (OSError, sqlite3.Error, ValueError):
                LOGGER.warning("Question-bank display metadata could not be updated after storage migration.")


def _prepare_database_target(
    *,
    target: Path,
    archive_name: str,
    operation_id: str,
    journal: OpsOperationJournal,
    checkpoint: bool,
) -> None:
    if checkpoint:
        _checkpoint_database(target)
    for suffix in ("-wal", "-shm", "-journal"):
        companion = Path(f"{target}{suffix}")
        journal.record_replacement(
            operation_id,
            target=companion,
            archive_name=f"{archive_name}{suffix}",
            existed=False,
        )
    _remove_database_companions(target)


def _checkpoint_database(target: Path) -> None:
    with closing(sqlite3.connect(target)) as connection:
        row = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if row and int(row[0]) != 0:
        raise RuntimeError("database checkpoint is busy")


def _remove_database_companions(target: Path) -> None:
    for suffix in ("-wal", "-shm", "-journal"):
        companion = Path(f"{target}{suffix}")
        if companion.exists() or companion.is_symlink():
            _reject_link(companion)
            if not companion.is_file():
                raise ValueError("database companion is not a regular file")
            companion.unlink()


def _manifest_replacement_names(
    manifest: OpsOperationManifest,
) -> tuple[str, ...]:
    if manifest.operation == "migration":
        requested = str(manifest.parameters["target"])
        targets = (
            ("grading", "question_bank")
            if requested == "all"
            else (requested,)
        )
        by_target = {target: member for member, target in DATABASE_MEMBERS.items()}
        return tuple(by_target[target] for target in targets)
    staging = Path(manifest.staging_root)
    return tuple(
        path.relative_to(staging).as_posix()
        for path in sorted(staging.rglob("*"))
        if path.is_file()
    )


def _existing_replacement_names(
    paths: Any,
    archive_names: tuple[str, ...],
) -> tuple[str, ...]:
    return tuple(
        name
        for name in archive_names
        if _target_for_archive_name(paths, name).is_file()
    )


def _state_touches_databases(state: dict[str, Any]) -> bool:
    replacements = state.get("replacements")
    if not isinstance(replacements, list):
        return False
    canonical = set(DATABASE_MEMBERS)
    return any(
        isinstance(item, dict)
        and str(item.get("archive_name") or "") in canonical
        for item in replacements
    )


def _state_existing_database_members(state: dict[str, Any]) -> tuple[str, ...]:
    replacements = state.get("replacements")
    if not isinstance(replacements, list):
        return ()
    return tuple(
        str(item["archive_name"])
        for item in replacements
        if isinstance(item, dict)
        and bool(item.get("existed"))
        and str(item.get("archive_name") or "") in DATABASE_MEMBERS
    )


def _replace_staged_file(source: Path, target: Path) -> None:
    _reject_link_chain(target, target.parent)
    target.parent.mkdir(parents=True, exist_ok=True)
    _reject_link_chain(target.parent, target.parent)
    fd, temporary_value = tempfile.mkstemp(
        dir=target.parent, prefix=f".{target.name}.", suffix=".ops-tmp"
    )
    os.close(fd)
    temporary = Path(temporary_value)
    try:
        shutil.copyfile(source, temporary)
        with temporary.open("r+b") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        _replace_with_retry(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _replace_database_file(source: Path, target: Path) -> None:
    with closing(sqlite3.connect(source)) as source_connection:
        with closing(sqlite3.connect(target)) as target_connection:
            source_connection.backup(target_connection)
    _checkpoint_database(target)
    _remove_database_companions(target)


def _compact_evidence_link_database(target: Path) -> None:
    """Release pages on disk inside the protected migration's rollback boundary."""
    _checkpoint_database(target)
    with tempfile.TemporaryDirectory(
        dir=target.parent, prefix=".ops-link-compact-", ignore_cleanup_errors=True,
    ) as raw:
        compact = Path(raw) / target.name
        with closing(sqlite3.connect(target.resolve().as_uri() + "?mode=ro", uri=True)) as source:
            with closing(source.execute("VACUUM INTO ?", (str(compact),))):
                pass
            if compact.stat().st_size >= target.stat().st_size:
                return
            with closing(sqlite3.connect(compact.as_uri() + "?mode=ro&immutable=1", uri=True)) as candidate:
                if not _compacted_database_matches(source, candidate):
                    LOGGER.warning("Evidence link migration skipped compaction because the candidate did not preserve the database.")
                    return
        _replace_database_file(compact, target)


def _compacted_database_matches(source: sqlite3.Connection, candidate: sqlite3.Connection) -> bool:
    schema_sql = "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
    if source.execute(schema_sql).fetchall() != candidate.execute(schema_sql).fetchall():
        return False
    for pragma in ("application_id", "user_version"):
        if source.execute(f"PRAGMA {pragma}").fetchone() != candidate.execute(f"PRAGMA {pragma}").fetchone():
            return False

    tables = source.execute(
        "SELECT name, wr FROM pragma_table_list WHERE schema='main' AND type IN ('table','shadow') "
        "AND name != 'sqlite_schema'"
    ).fetchall()
    for name, without_rowid in tables:
        table = '"' + name.replace('"', '""') + '"'
        if without_rowid:
            key_columns = source.execute(
                "SELECT name FROM pragma_table_info(?) WHERE pk > 0 ORDER BY pk", (name,),
            )
            order = ', '.join('"' + column[0].replace('"', '""') + '"' for column in key_columns)
            statement = f"SELECT * FROM {table} ORDER BY {order}"
        else:
            statement = f"SELECT _rowid_, * FROM {table} ORDER BY _rowid_"
        with closing(source.execute(statement)) as expected, closing(candidate.execute(statement)) as rebuilt:
            if any(left != right for left, right in zip_longest(expected, rebuilt)):
                return False
    return (
        candidate.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        and candidate.execute("PRAGMA foreign_key_check").fetchone() is None
    )


def _rollback(*, paths: Any, state: dict[str, Any]) -> None:
    backup = Path(str(state["backup_path"]))
    if not backup.is_file() or backup.is_symlink():
        raise FileNotFoundError("apply backup is missing")
    replacements = state.get("replacements")
    if not isinstance(replacements, list):
        raise ValueError("replacement journal is invalid")
    with materialized_backup(backup, backups_dir=Path(paths.backups_dir)) as complete, zipfile.ZipFile(complete, "r") as archive:
        for item in reversed(replacements):
            if not isinstance(item, dict):
                raise ValueError("replacement journal is invalid")
            target = Path(str(item["target"]))
            expected = _target_for_archive_name(paths, str(item["archive_name"]))
            if target.resolve(strict=False) != expected.resolve(strict=False):
                raise ValueError("replacement target is outside controlled roots")
            if bool(item["existed"]):
                archive_name = str(item["archive_name"])
                if str(item["archive_name"]) in DATABASE_MEMBERS:
                    _restore_database_member(archive, archive_name, target)
                    continue
                with archive.open(archive_name, "r") as source:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    fd, temporary_value = tempfile.mkstemp(
                        dir=target.parent, prefix=f".{target.name}.", suffix=".rollback-tmp"
                    )
                    temporary = Path(temporary_value)
                    try:
                        with os.fdopen(fd, "wb") as output:
                            shutil.copyfileobj(source, output)
                            output.flush()
                            os.fsync(output.fileno())
                        _replace_with_retry(temporary, target)
                    finally:
                        temporary.unlink(missing_ok=True)
            elif target.exists():
                _reject_link(target)
                target.unlink()


def _restore_database_member(
    archive: zipfile.ZipFile,
    archive_name: str,
    target: Path,
) -> None:
    from contextlib import ExitStack as _StorageExitStack
    from pathlib import Path as _StoragePath
    from backend.files.storage_ledger import track_storage_files
    with _StorageExitStack() as _storage_lifecycle_477:
        with tempfile.TemporaryDirectory(prefix="ops-db-rollback-") as temp_value:
            _storage_lifecycle_477.enter_context(track_storage_files(_StoragePath(temp_value)))
            candidate = Path(temp_value) / target.name
            with archive.open(archive_name, "r") as source, candidate.open("wb") as output:
                shutil.copyfileobj(source, output)
                output.flush()
                os.fsync(output.fileno())
            with closing(sqlite3.connect(candidate)) as source_connection:
                with closing(sqlite3.connect(target)) as target_connection:
                    source_connection.backup(target_connection)
            _checkpoint_database(target)
            _remove_database_companions(target)


def _target_for_archive_name(paths: Any, archive_name: str) -> Path:
    from update_tools.backup_core import taxonomy_backup_target
    if target := taxonomy_backup_target(paths, archive_name):
        _reject_link_chain(target, target.parent)
        return target
    pure = Path(archive_name)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ValueError("archive target is invalid")
    if pure.parts[0] == "user_data":
        root = Path(paths.data_root)
        target = root.joinpath(*pure.parts[1:])
    elif pure.parts[0] == "config":
        root = Path(paths.project_root) / "config"
        target = root.joinpath(*pure.parts[1:])
    elif pure.parts[0] == "logs":
        root = Path(paths.logs_dir)
        target = root.joinpath(*pure.parts[1:])
    else:
        raise ValueError("archive target is invalid")
    _require_within(target, root)
    _reject_link_chain(target, root)
    return target


def _require_within(path: Path, root: Path) -> None:
    try:
        path.resolve(strict=False).relative_to(root.resolve(strict=False))
    except ValueError as exc:
        raise ValueError("path is outside controlled root") from exc


def _reject_link_chain(path: Path, root: Path) -> None:
    current = Path(path)
    boundary = Path(root).resolve(strict=False)
    while True:
        if current.exists() or current.is_symlink():
            _reject_link(current)
        if current.resolve(strict=False) == boundary or current.parent == current:
            break
        current = current.parent


def _reject_link(path: Path) -> None:
    if path.is_symlink():
        raise ValueError("symbolic links are not allowed")
    try:
        attributes = path.lstat().st_file_attributes
    except (AttributeError, OSError):
        return
    if attributes & 0x400:
        raise ValueError("reparse points are not allowed")


def _replace_with_retry(source: Path, target: Path) -> None:
    deadline = time.monotonic() + 2.0
    while True:
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise OSError(f"replace failed for {target.name}") from exc
            time.sleep(0.05)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Apply a prepared protected operation")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--apply-pending", action="store_true")
    action.add_argument("--apply-confirmed-migrations", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.apply_confirmed_migrations:
            result = apply_confirmed_migrations(paths=get_path_manager())
            print(json.dumps(result, ensure_ascii=True))
            return 0 if result["status"] in {"current", "applied"} else 2
        return apply_pending_operation(paths=get_path_manager())
    except Exception:
        return 2


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["apply_confirmed_migrations", "apply_pending_operation", "main"]
