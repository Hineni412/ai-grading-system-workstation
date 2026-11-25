"""File facts maintained by the existing write/release/cleanup lifecycles.

Only explicit offline initialization scans the whole data root. Display reads
query the ledger and stat the fixed live SQLite files, whose WAL sizes change
as part of their own commits. File bodies never enter this database.
"""
from __future__ import annotations

import os
import logging
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.files.session_originals import (
    _LOCAL_GRADING_PARTS, _QUESTION_BANK_PARTS, _overview_entries, _overview_part, _STORAGE_CATEGORIES, storage_category,
)

_SCHEMA = """
CREATE TABLE storage_state (
    id INTEGER PRIMARY KEY CHECK (id=1),
    version INTEGER NOT NULL,
    initialized_at TEXT NOT NULL
);
CREATE TABLE storage_files (
    path TEXT PRIMARY KEY,
    bytes INTEGER NOT NULL CHECK (bytes>=0),
    category TEXT NOT NULL,
    part_key TEXT NOT NULL,
    part_label TEXT NOT NULL,
    legacy INTEGER NOT NULL CHECK (legacy IN (0,1))
);
CREATE INDEX storage_files_category ON storage_files(category, part_key);
CREATE TABLE storage_sessions (
    session_id INTEGER PRIMARY KEY,
    originals_state TEXT NOT NULL,
    scan_bytes INTEGER NOT NULL,
    page_bytes INTEGER NOT NULL,
    annotation_bytes INTEGER NOT NULL,
    release_bytes INTEGER NOT NULL,
    clear_bytes INTEGER NOT NULL
);
CREATE TABLE storage_pending (
    path TEXT PRIMARY KEY,
    writers INTEGER NOT NULL CHECK (writers>0)
);
"""
_ACTIVE_SCOPES: ContextVar[tuple[tuple[Path, str, list[Path]], ...]] = ContextVar("storage_write_scopes", default=())
LOGGER = logging.getLogger(__name__)


class StorageLedgerUnavailable(RuntimeError):
    """An absent or unfinished ledger cannot describe complete storage."""


def ledger_path(data_root: Path) -> Path:
    return Path(data_root) / "runtime_state" / "storage.sqlite3"


def _unavailable_path(root: Path) -> Path:
    return ledger_path(root).with_suffix(".incomplete")


def _mark_unavailable(root: Path) -> None:
    try:
        _unavailable_path(root).touch(exist_ok=True)
    except Exception:
        LOGGER.warning("storage_ledger_unavailable_marker_failed")
    LOGGER.warning("storage_ledger_update_incomplete")


def _live_databases(root: Path) -> tuple[Path, ...]:
    return (root / "databases" / "grading_system.db",
            root / "databases" / "question_bank.db",
            root / "cache" / "question_projection.db", ledger_path(root))


def _live_paths(root: Path) -> tuple[Path, ...]:
    from path_manager import get_path_manager
    logs = get_path_manager().logs_dir.resolve()
    activity = ()
    if logs.is_relative_to(root):
        activity = tuple(logs / (name + suffix) for name in (
            "llm_diagnostics.jsonl", "llm_usage.jsonl", "llm_api_calls.jsonl",
        ) for suffix in ("", ".1", ".2", ".3")) + (logs / "backup.log",)
    return (*tuple(Path(str(database) + suffix) for database in _live_databases(root)
                   for suffix in ("", "-wal", "-shm", "-journal")), _unavailable_path(root), *activity)


def _is_live(root: Path, parts: tuple[str, ...]) -> bool:
    return root.joinpath(*parts) in _live_paths(root)


def _entry(parts: tuple[str, ...], size: int) -> tuple[Any, ...]:
    category = storage_category(parts)
    key, label = _overview_part(category, parts) if category not in {"originals", "update_copies"} else ("", "")
    legacy = ((parts[0] == "annotated" and len(parts) == 3 and parts[1].startswith("session_")
               and parts[-1].endswith("_annotated.jpg"))
              or (parts[:2] == ("cache", "annotated_pages") and len(parts) == 4
                  and parts[2].startswith("session_") and Path(parts[-1]).suffix.lower() == ".jpg"))
    return ("/".join(parts), size, category, key, label, int(legacy))


def _connection(root: Path, *, read_only: bool = False) -> sqlite3.Connection:
    path = ledger_path(root)
    mode = "ro" if read_only else "rw"
    try:
        connection = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=5)
        connection.row_factory = sqlite3.Row
        if read_only:
            connection.execute("BEGIN")
        return connection
    except sqlite3.Error as exc:
        raise StorageLedgerUnavailable("空间台账尚未初始化；请先完成离线初始化。") from exc


def _scope_names(root: Path, paths: tuple[Path, ...]) -> list[str]:
    names: list[str] = []
    for path in paths:
        if not isinstance(path, (str, os.PathLike)):
            continue
        candidate = Path(path).resolve()
        if candidate.is_relative_to(root):
            name = candidate.relative_to(root).as_posix()
            if name == ".":
                return [""]
            names.append(name)
    return [name for name in sorted(set(names))
            if not any(name.startswith(parent + "/") for parent in names if parent != name)]


def _sync_scope(connection: sqlite3.Connection, root: Path, name: str) -> int:
    scope = root / name
    prefix = name + "/"
    if not name:
        connection.execute("DELETE FROM storage_files")
    else:
        connection.execute("DELETE FROM storage_files WHERE path=? OR (path>=? AND path<?)",
                           (name, prefix, name + "0"))
    rows: list[tuple[Any, ...]] = []
    unreadable = 0
    def failed() -> None:
        nonlocal unreadable
        unreadable += 1
    if scope.is_symlink() or scope.is_junction():
        return 0
    try:
        info = scope.stat()
    except FileNotFoundError:
        return 0
    if stat.S_ISREG(info.st_mode):
        parts = Path(name).parts
        if not _is_live(root, parts):
            rows.append(_entry(parts, info.st_size))
    elif stat.S_ISDIR(info.st_mode):
        parent_parts = Path(name).parts if name else ()
        live = {path.relative_to(root).as_posix() for path in _live_paths(root)}
        for child, size in _overview_entries(str(scope), on_unreadable=failed):
            parts = (*parent_parts, *child)
            if "/".join(parts) not in live:
                rows.append(_entry(parts, size))
            if len(rows) == 512:
                connection.executemany("INSERT INTO storage_files VALUES (?,?,?,?,?,?)", rows)
                rows.clear()
    if unreadable:
        raise StorageLedgerUnavailable("部分目录暂不可读，空间台账尚未完成；请在文件写入结束后重试。")
    connection.executemany("INSERT INTO storage_files VALUES (?,?,?,?,?,?)", rows)
    return len(rows)


@contextmanager
def _grading_source(root: Path) -> Iterator[Any]:
    from backend.repositories.access import as_grading_repositories
    from backend.repositories.db_manager import DBManager
    path = root / "databases" / "grading_system.db"
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        yield as_grading_repositories(DBManager(path, external_connection=connection))


def _session_rows(root: Path, db: Any) -> list[tuple[Any, ...]]:
    from backend.files.session_cleanup import _collect_session_file_paths
    from backend.files.session_originals import measure_session_originals, originals_state
    sessions = db.sessions.list_grading_sessions(include_deleted=True)
    refs = {int(session["id"]): _collect_session_file_paths(db, int(session["id"]), root)
            for session in sessions}
    rows = []
    for session in sessions:
        sid = int(session["id"])
        shared = set().union(*(paths for owner, paths in refs.items() if owner != sid))
        size = measure_session_originals(db, root, sid, shared_refs=shared)
        state = originals_state(root, sid)
        rows.append((
            sid, state, size["scan_bytes"], size["page_bytes"], size["annotation_bytes"],
            size["release_bytes"], size["clear_bytes"],
        ))
    return rows


def _replace_sessions(connection: sqlite3.Connection, rows: list[tuple[Any, ...]]) -> None:
    connection.execute("DELETE FROM storage_sessions")
    connection.executemany("INSERT INTO storage_sessions VALUES (?,?,?,?,?,?,?)", rows)


def initialize_storage_ledger(data_root: Path, db: Any) -> dict[str, int]:
    """Explicit offline initialization; caller owns authorization and backup.

    Never called by startup, ordinary display reads or a background task.
    Rebuilding an existing ledger requires the same explicit authorization.
    """
    root = Path(data_root).resolve()
    path = ledger_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as connection:
        connection.row_factory = sqlite3.Row
        connection.executescript(_SCHEMA.replace("CREATE TABLE ", "CREATE TABLE IF NOT EXISTS ")
                                 .replace("CREATE INDEX ", "CREATE INDEX IF NOT EXISTS "))
        with connection:
            connection.execute("DELETE FROM storage_state")
        rows = _session_rows(root, db)
        with connection:
            connection.execute("DELETE FROM storage_pending")
            _sync_scope(connection, root, "")
            _replace_sessions(connection, rows)
            connection.execute("INSERT INTO storage_state VALUES (1,1,?)", (datetime.now().isoformat(),))
        _unavailable_path(root).unlink(missing_ok=True)
        return {"files": connection.execute("SELECT COUNT(*) FROM storage_files").fetchone()[0],
                "sessions": connection.execute("SELECT COUNT(*) FROM storage_sessions").fetchone()[0]}


def _needs_session_sync(names: list[str]) -> bool:
    from backend.files.session_originals import _MEDIA_SUFFIXES
    for name in names:
        parts = Path(name).parts
        if not name:
            return True
        if parts[0] in {"exams", "templates", "annotated"}:
            if len(parts) > 1 and not (parts[1].startswith("session_") and parts[1][8:].lstrip("-").isdigit()):
                continue
        elif name.startswith("cache/annotated_pages"):
            if len(parts) > 2 and not (parts[2].startswith("session_") and parts[2][8:].lstrip("-").isdigit()):
                continue
        else:
            continue
        suffix = Path(name).suffix.lower()
        if not suffix or suffix in _MEDIA_SUFFIXES or parts[-1] in {"originals_receipt.json", "source_manifest.json"}:
            return True
    return False


def _pending_original_writes(connection: sqlite3.Connection) -> bool:
    return any(row[0] == "@session-references" or _needs_session_sync([row[0]])
               for row in connection.execute("SELECT path FROM storage_pending"))


def _finish_pending(connection: sqlite3.Connection, name: str) -> None:
    row = connection.execute("SELECT writers FROM storage_pending WHERE path=?", (name,)).fetchone()
    if row and row[0] > 1:
        connection.execute("UPDATE storage_pending SET writers=writers-1 WHERE path=?", (name,))
    else:
        connection.execute("DELETE FROM storage_pending WHERE path=?", (name,))


@contextmanager
def track_storage_files(*paths: Path) -> Iterator[list[Path]]:
    """File-only helpers use the application's existing data-root setting."""
    try:
        from path_manager import get_path_manager
        root = get_path_manager().data_root
    except Exception:
        LOGGER.warning("storage_ledger_root_unavailable")
        yield []
        return
    with track_storage_paths(root, *paths) as temporary_paths:
        yield temporary_paths


@contextmanager
def track_storage_paths(data_root: Path, *paths: Path) -> Iterator[list[Path]]:
    """Wrap original file mutations, then store their actual final file facts."""
    root = Path(data_root)
    try:
        root = root.resolve()
        present = ledger_path(root).exists()
    except Exception:
        _mark_unavailable(root)
        yield []
        return
    if not present:
        yield []
        return
    try:
        names = _scope_names(root, paths)
    except Exception:
        _mark_unavailable(root)
        yield []
        return
    active = _ACTIVE_SCOPES.get()
    names = [name for name in names if not any(owner == root and (not parent or name == parent or name.startswith(parent + "/"))
                                             for owner, parent, _extra in active)]
    if not names:
        yield next((extra for owner, _parent, extra in reversed(active) if owner == root), [])
        return
    try:
        with closing(_connection(root)) as connection, connection:
            connection.executemany("INSERT INTO storage_pending VALUES (?,1) ON CONFLICT(path) DO UPDATE SET writers=writers+1",
                                   ((name,) for name in names))
    except Exception:
        _mark_unavailable(root)
    temporary_paths: list[Path] = []
    token = _ACTIVE_SCOPES.set((*active, *((root, name, temporary_paths) for name in names)))
    try:
        yield temporary_paths
    finally:
        try:
            _ACTIVE_SCOPES.reset(token)
        except ValueError:
            # A generator may be resumed through another copied task context.
            # Its persisted pending scope still has to be completed below.
            pass
        # Keep the pending marker if metadata cannot be completed. Display must
        # not claim a complete total after an interrupted file mutation.
        try:
            changed = list(dict.fromkeys([*names, *_scope_names(root, tuple(temporary_paths))]))
            changed = [name for name in changed if not any(
                name != parent and (not parent or name.startswith(parent + "/")) for parent in changed
            )]
            with closing(_connection(root)) as connection, connection:
                for name in changed:
                    _sync_scope(connection, root, name)
                for name in names:
                    _finish_pending(connection, name)
                # The final original-file writer publishes the shared totals.
                # Other writers cannot start their file mutation until this
                # short SQLite transaction commits its pending marker.
                if _needs_session_sync(changed) and not _pending_original_writes(connection):
                    with _grading_source(root) as db:
                        _replace_sessions(connection, _session_rows(root, db))
        except Exception:
            # Statistics failure must never turn a paid/teacher save into a
            # reported failure that could trigger a repeated model request.
            _mark_unavailable(root)


@contextmanager
def track_storage_reference_update(sessions: Any) -> Iterator[None]:
    """Wrap a gateway write; publish file ownership after its commit."""
    root = None
    pending = False
    try:
        with sessions.session(read_only=True) as session:
            database = next((row[2] for row in session.connection.execute("PRAGMA database_list") if row[1] == "main"), "")
        if database:
            root = Path(database).resolve().parent.parent
        covered = root is not None and any(owner == root and _needs_session_sync([name])
                                          for owner, name, _extra in _ACTIVE_SCOPES.get())
        if root is not None and ledger_path(root).exists() and not covered:
            with closing(_connection(root)) as connection, connection:
                connection.execute("INSERT INTO storage_pending VALUES ('@session-references',1) "
                                   "ON CONFLICT(path) DO UPDATE SET writers=writers+1")
            pending = True
    except Exception:
        if root is not None and ledger_path(root).exists():
            _mark_unavailable(root)
    try:
        yield
    finally:
        if pending:
            refresh_storage_session_references(root, _already_pending=True)


def refresh_storage_session_references(data_root: Path, *, _already_pending: bool = False) -> None:
    """Call after a committed change to grading DB file references."""
    root = Path(data_root)
    try:
        root = root.resolve()
        if not ledger_path(root).exists():
            return
        if not _already_pending:
            if any(owner == root and _needs_session_sync([name]) for owner, name, _extra in _ACTIVE_SCOPES.get()):
                return
            with closing(_connection(root)) as connection, connection:
                connection.execute("INSERT INTO storage_pending VALUES ('@session-references',1) "
                                   "ON CONFLICT(path) DO UPDATE SET writers=writers+1")
        with closing(_connection(root)) as connection, connection:
            _finish_pending(connection, "@session-references")
            if not _pending_original_writes(connection):
                with _grading_source(root) as db:
                    _replace_sessions(connection, _session_rows(root, db))
    except Exception:
        _mark_unavailable(root)


def _session_blocked_reason(db: Any, root: Path, workspace: Any, sid: int,
                            connection: sqlite3.Connection) -> str | None:
    with closing(db._connect()) as source:
        active_runs = source.execute("SELECT COUNT(*) FROM grading_runs WHERE session_id=? "
                                     "AND state IN ('running','pause_requested','paused')", (sid,)).fetchone()[0]
        active_jobs = source.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running','paused') "
                                     "AND json_valid(payload_json)=1 "
                                     "AND json_type(payload_json,'$.session_id') IN ('integer','text') "
                                     "AND CAST(json_extract(payload_json,'$.session_id') AS TEXT)=?", (str(sid),)).fetchone()[0]
        results = source.execute("SELECT COUNT(*) FROM session_results WHERE session_id=?", (sid,)).fetchone()[0]
        unmatched = source.execute("SELECT COUNT(*) FROM exam_papers WHERE session_id=? "
                                   "AND COALESCE(match_status,'')!='matched'", (sid,)).fetchone()[0]
    if active_runs or active_jobs:
        return "这场考试还有正在运行的任务"
    for path in (workspace._replacement_manifest_path(sid), workspace._replacement_commit_path(sid)):
        name = path.relative_to(root).as_posix()
        if connection.execute("SELECT 1 FROM storage_files WHERE path=?", (name,)).fetchone():
            return "正在替换答卷，完成后再清理"
    if not results:
        return "还没有批改结果"
    if unmatched:
        return "还有答卷没有对应到学生"
    return None


def read_storage_ledger(data_root: Path, db: Any, workspace: Any) -> dict[str, Any]:
    """Read complete stored file facts; never scan or rebuild on this path."""
    root = Path(data_root).resolve()
    if _unavailable_path(root).exists():
        raise StorageLedgerUnavailable("空间台账未完成落账，业务数据已经保留；请离线重建空间台账。")
    totals = dict.fromkeys((key for key, _label in _STORAGE_CATEGORIES), 0)
    parts: dict[str, dict[str, dict[str, Any]]] = {key: {} for key in totals}
    with closing(_connection(root, read_only=True)) as connection:
        try:
            state = connection.execute("SELECT version FROM storage_state WHERE id=1").fetchone()
            if state is None or state[0] != 1:
                raise StorageLedgerUnavailable("空间台账尚未完成初始化。")
            if connection.execute("SELECT 1 FROM storage_pending LIMIT 1").fetchone():
                raise StorageLedgerUnavailable("文件写入尚未完成落账，请完成当前操作后刷新；中断的写入需离线重建台账。")
            # Older ledgers grouped local grading files with unrelated root files.
            for category, key, label, size in connection.execute(
                """SELECT CASE WHEN category='other' AND path GLOB 'assistant_tasks/*'
                               THEN 'local_grading_tasks' ELSE category END AS display_category,
                          CASE WHEN category='other' AND path GLOB 'assistant_tasks/*'
                               THEN CASE WHEN lower(path) GLOB '*.jpg' OR lower(path) GLOB '*.jpeg'
                                         OR lower(path) GLOB '*.png' THEN 'images' ELSE 'records' END
                               ELSE part_key END AS display_key,
                          part_label, SUM(bytes) FROM storage_files
                   GROUP BY display_category, display_key, part_label"""
            ):
                totals[category] += size
                if not key:
                    continue
                if category == "local_grading_tasks":
                    label = _LOCAL_GRADING_PARTS[key]
                elif category == "question_bank":
                    label = _QUESTION_BANK_PARTS.get(key, key)
                part = parts[category].setdefault(key, {"key": key, "label": label, "bytes": 0})
                part["bytes"] += size
            legacy = connection.execute("SELECT COALESCE(SUM(bytes),0),COUNT(*) FROM storage_files WHERE legacy=1").fetchone()
            stored = {row["session_id"]: dict(row) for row in connection.execute("SELECT * FROM storage_sessions")}
            rows = []
            sessions = db.sessions.list_grading_sessions(include_deleted=True)
            if any(int(session["id"]) not in stored for session in sessions):
                raise StorageLedgerUnavailable("考试文件归属尚未登记，请完成当前写入后刷新。")
            for session in sorted(sessions, key=lambda item: (str(item.get("created_at") or ""), int(item["id"])), reverse=True):
                if session.get("is_deleted"):
                    continue
                sid = int(session["id"])
                item = stored[sid]
                reason = _session_blocked_reason(db, root, workspace, sid, connection)
                state_name = item["originals_state"]
                rows.append({"session_id": sid, "name": session["session_name"], "created_at": session.get("created_at"),
                             "status_label": {"completed": "已完成", "graded": "已完成", "grading": "批改中", "reviewing": "复核中"}.get(session.get("status"), "未开始"),
                             "originals_state": state_name, "scan_bytes": item["scan_bytes"],
                             "page_bytes": item["page_bytes"] + item["annotation_bytes"],
                             "release_bytes": item["release_bytes"], "clear_bytes": item["clear_bytes"],
                             "can_release_scans": reason is None and item["release_bytes"] > 0 and state_name not in {"clearing", "cleared"},
                             "can_clear": reason is None and state_name != "cleared", "blocked_reason": reason})
        except sqlite3.Error as exc:
            raise StorageLedgerUnavailable("空间台账结构或内容不可读，请先完成离线初始化。") from exc
    for path in _live_paths(root):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise StorageLedgerUnavailable("部分实时文件暂不可读，空间占用尚不能完整展示。") from exc
        if not stat.S_ISREG(info.st_mode):
            continue
        relative = path.relative_to(root).parts
        category = storage_category(relative)
        key, label = _overview_part(category, relative)
        totals[category] += info.st_size
        part = parts[category].setdefault(key, {"key": key, "label": label, "bytes": 0})
        part["bytes"] += info.st_size
    return {"total_bytes": sum(totals.values()), "unreadable_count": 0,
            "categories": [{"key": key, "label": label, "bytes": totals[key],
                            "parts": sorted(parts[key].values(), key=lambda part: -part["bytes"])}
                           for key, label in _STORAGE_CATEGORIES],
            "legacy_annotations": {"bytes": legacy[0], "files": legacy[1]}, "sessions": rows}
