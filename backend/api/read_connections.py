from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from backend.performance.metrics import instrument_sqlite_connection
from backend.repositories.access import GradingRepositoryAccess
from backend.repositories.grading_database import open_grading_repositories
from integration.data_generation import commit_generation
from integration.diagnosis_profile_service import (
    _GRADING_VERSION_DOMAINS,
    _QB_VERSION_DOMAINS,
    DiagnosisProfileService,
    _path_generation,
)
from question_bank.services.question_read_service import (
    QuestionBankSnapshotBusy,
    QuestionBankSnapshotUnavailable,
)

_GRADING_REQUIRED_TABLES = frozenset(
    {
        "exam_papers",
        "grading_sessions",
        "session_details",
        "session_results",
        "students",
    }
)
_QUESTION_BANK_REQUIRED_TABLES = frozenset(
    {
        "grading_question_links",
        "question_tags",
        "questions",
    }
)


class _ReadPaths(Protocol):
    db_path: Path
    qb_db_path: Path


class RequestReadContextCleanupError(RuntimeError):
    """Raised when owned request resources cannot be closed cleanly."""


@dataclass(frozen=True, slots=True)
class RequestReadContext:
    grading_candidate: Path
    question_bank_candidate: Path
    grading_connection: sqlite3.Connection
    question_bank_connection: sqlite3.Connection
    grading_db: GradingRepositoryAccess
    diagnosis_service: DiagnosisProfileService


@contextmanager
def request_read_context(paths: _ReadPaths, *, materialized_mastery: bool | None = None) -> Iterator[RequestReadContext]:
    # Bind both captured transactions to the generations observed before
    # capture. A commit during setup must not label an old snapshot as new.
    for _attempt in range(3):
        stack = ExitStack()
        primary_error: BaseException | None = None
        try:
            captured_identity = (
                *_database_generation(Path(paths.db_path)),
                *_database_generation(Path(paths.qb_db_path)),
            )
            cache_identity = (
                *_path_generation(Path(paths.db_path), _GRADING_VERSION_DOMAINS),
                *_path_generation(Path(paths.qb_db_path), _QB_VERSION_DOMAINS),
            )
            grading_connection = stack.enter_context(
                _direct_read_connection(
                    Path(paths.db_path),
                    required_tables=_GRADING_REQUIRED_TABLES,
                )
            )
            grading_candidate = _main_candidate_path(grading_connection)
            question_bank_connection = stack.enter_context(
                _direct_read_connection(
                    Path(paths.qb_db_path),
                    required_tables=_QUESTION_BANK_REQUIRED_TABLES,
                )
            )
            question_bank_candidate = _main_candidate_path(question_bank_connection)
            if captured_identity != (
                *_database_generation(Path(paths.db_path)),
                *_database_generation(Path(paths.qb_db_path)),
            ):
                continue
            grading_db = open_grading_repositories(
                Path(paths.db_path), external_connection=grading_connection,
            )
            diagnosis_service = DiagnosisProfileService(
                grading_candidate,
                question_bank_candidate,
                grading_db=grading_db,
                question_bank_connection=question_bank_connection,
                data_root=Path(paths.qb_db_path).parent.parent,
                cache_identity=cache_identity,
                materialized_mastery=(getattr(paths, "materialized_mastery", False)
                                      if materialized_mastery is None else materialized_mastery),
            )
            yield RequestReadContext(
                grading_candidate=grading_candidate,
                question_bank_candidate=question_bank_candidate,
                grading_connection=grading_connection,
                question_bank_connection=question_bank_connection,
                grading_db=grading_db,
                diagnosis_service=diagnosis_service,
            )
            return
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            try:
                stack.close()
            except BaseException as cleanup_error:
                if primary_error is None:
                    raise RequestReadContextCleanupError(
                        "Request read resources could not be closed"
                    ) from cleanup_error
    raise QuestionBankSnapshotBusy("Sources changed during capture; retry shortly")


@contextmanager
def _direct_read_connection(
    db_path: Path,
    *,
    required_tables: frozenset[str],
) -> Iterator[sqlite3.Connection]:
    """Pin a database snapshot in a read-only transaction, without a file copy.

    Mirrors ``question_read_service._open_direct_read_connection`` (mode=ro,
    query_only, one deferred transaction) plus instrumentation, a
    cross-thread connection, and required-table validation.
    """

    source = Path(db_path).resolve(strict=False)
    connection: sqlite3.Connection | None = None
    try:
        connection = instrument_sqlite_connection(
            sqlite3.connect(
                f"{source.as_uri()}?mode=ro",
                uri=True,
                timeout=5.0,
                check_same_thread=False,
            )
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN DEFERRED")
        placeholders = ", ".join("?" for _ in required_tables)
        rows = connection.execute(
            f"""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name IN ({placeholders})
            """,
            tuple(sorted(required_tables)),
        ).fetchall()
        if not required_tables.issubset({str(row[0]) for row in rows}):
            raise sqlite3.DatabaseError("Read database schema is unavailable")
        yield connection
    except (OSError, sqlite3.Error) as exc:
        text = str(exc).casefold()
        if "locked" in text or "busy" in text:
            raise QuestionBankSnapshotBusy(
                "Read database is busy; retry shortly"
            ) from exc
        raise QuestionBankSnapshotUnavailable(
            "Read database is unavailable"
        ) from exc
    finally:
        if connection is not None:
            connection.close()


def _main_candidate_path(connection: sqlite3.Connection) -> Path:
    try:
        row = next(
            row
            for row in connection.execute("PRAGMA database_list").fetchall()
            if str(row[1]) == "main"
        )
        return Path(str(row[2]))
    except (OSError, sqlite3.DatabaseError, StopIteration) as exc:
        raise QuestionBankSnapshotUnavailable(
            "Question bank snapshot is unavailable"
        ) from exc


def service_source_paths(service: DiagnosisProfileService) -> _ReadPaths:
    """Real database source paths for a standalone background compute.

    A request-bound service is bound to captured snapshot copies whose temp
    files die with the request; its ``cache_identity`` records the resolved
    source paths the compute must reopen. Services built directly from paths
    carry no identity, so their own paths are already the sources.
    """

    identity = service.cache_identity or ()
    if len(identity) == 6:
        db_path, qb_db_path = Path(identity[0]), Path(identity[3])
    else:
        db_path = Path(service.grading_db_path)
        qb_db_path = Path(service.question_bank_db_path)

    @dataclass(frozen=True, slots=True)
    class _SourcePaths:
        db_path: Path
        qb_db_path: Path
        materialized_mastery: bool

    return _SourcePaths(db_path=db_path, qb_db_path=qb_db_path,
                        materialized_mastery=service.materialized_mastery)


def _database_generation(path: Path) -> tuple[str, ...]:
    """Identity token for cache keys: resolved path, file identity, and the
    commit generation (``PRAGMA data_version`` monitor). Real commits bump
    it; read-only opens, checkpoints, and -wal mtime flaps do not."""

    source = path.resolve(strict=False)
    try:
        stat = source.stat()
        identity = f"{stat.st_dev}:{stat.st_ino}"
    except OSError:
        identity = "missing"
    return (
        str(source),
        f"identity:{identity}",
        f"commits:{commit_generation(source)}",
    )


__all__ = [
    "RequestReadContext",
    "RequestReadContextCleanupError",
    "request_read_context",
    "service_source_paths",
]
