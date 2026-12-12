from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from backend.config_workspace.secure_fs import SecureRootFilesystem
from integration.data_generation import suspend_generation_connections


def write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    destination = Path(path)
    SecureRootFilesystem(destination.parent).write_json_atomic(destination, payload)


def remove_exact_files(paths: Iterable[Path]) -> None:
    by_root: dict[Path, list[Path]] = {}
    for raw_path in paths:
        path = Path(raw_path)
        by_root.setdefault(path.parent, []).append(path)
    for root, owned_paths in by_root.items():
        SecureRootFilesystem(root).unlink_many(owned_paths)


@contextmanager
def evidence_database_transaction(bank_path: Path, grading_path: Path) -> Iterator[sqlite3.Connection]:
    bank_uri = Path(bank_path).resolve().as_uri() + "?mode=rw"
    grading_uri = Path(grading_path).resolve().as_uri() + "?mode=rw"
    with (
        suspend_generation_connections(bank_path, grading_path),
        closing(sqlite3.connect(bank_uri, uri=True, isolation_level=None, timeout=5)) as conn,
    ):
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("ATTACH DATABASE ? AS grading", (grading_uri,))
        original_modes: dict[str, str] = {}
        try:
            for schema in ("main", "grading"):
                # SQLite needs rollback journals on both databases for a crash-atomic commit.
                original = conn.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0]
                conn.execute(f"PRAGMA {schema}.locking_mode = EXCLUSIVE")
                mode = conn.execute(f"PRAGMA {schema}.journal_mode = DELETE").fetchone()[0]
                if mode != "delete":
                    raise sqlite3.OperationalError("could not acquire rollback journal mode")
                original_modes[schema] = original
                conn.execute(f"PRAGMA {schema}.synchronous = FULL")
            conn.execute("BEGIN EXCLUSIVE")
            yield conn
        finally:
            if conn.in_transaction:
                conn.rollback()
            for schema, mode in reversed(tuple(original_modes.items())):
                if mode == "wal":
                    conn.execute(f"PRAGMA {schema}.journal_mode = WAL").fetchone()
