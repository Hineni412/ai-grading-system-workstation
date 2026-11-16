"""Capture real exam inputs with read-only SQLite connections for page measurements."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import stat
from contextlib import ExitStack, closing
from dataclasses import dataclass
from pathlib import Path

from backend.score_import.context import session_kind
from path_manager import PathManager
from tools.scale_experiment.build import (
    SECRET_PREFIXES, needles, rewrite_db_paths, rewrite_text_files, sqlite_backup,
)

INPUT_FOLDERS = ("config/uploaded", "exams", "templates", "reports", "question_bank", "annotated", "cache")
EXCLUDED_FOLDERS = {
    "analysis_responses", "classification_runs", ".paper-delete-staging",
}
REPORT_STATE_FOLDERS = {
    ".class_analysis", ".personal_reports", ".analysis_review_notes",
    ".analysis_narrative_cache", ".cache",
}
DATABASES = ("grading_system.db", "question_bank.db")
PROJECTION = Path("cache/question_projection.db")


@dataclass(frozen=True)
class ExamSnapshot:
    source_root: Path
    copied_root: Path
    source_taxonomy: Path
    copied_taxonomy: Path | None
    session_id: int
    volume_id: str | None
    counts: dict[str, int]
    input_revision: str


def readonly_connection(path: Path, *, immutable: bool = False) -> sqlite3.Connection:
    uri = path.resolve().as_uri() + "?mode=ro" + ("&immutable=1" if immutable else "")
    connection = sqlite3.connect(uri, uri=True)
    connection.execute("PRAGMA query_only=ON")
    return connection


def _stamp(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_size, info.st_mtime_ns


def _wal(path: Path) -> Path:
    return path.with_name(path.name + "-wal")


def _database_stamps(paths: tuple[Path, ...]) -> list[tuple[str, tuple[int, int]]]:
    return [(path.name, _stamp(path)) for db in paths for path in (db, _wal(db)) if path.is_file()]


def _has_link(path: Path) -> bool:
    return bool(getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or path.is_symlink())


def _input_files(root: Path):
    reports = root / "reports"
    for folder in INPUT_FOLDERS:
        start = root / folder
        if not start.is_dir() or _has_link(start):
            continue
        for directory, subdirs, filenames in os.walk(start, followlinks=False):
            base = Path(directory)
            subdirs[:] = sorted(name for name in subdirs
                                if (not name.startswith(".")
                                    or (base == reports and name in REPORT_STATE_FOLDERS))
                                and name not in EXCLUDED_FOLDERS
                                and not _has_link(base / name))
            for name in sorted(filenames):
                lower = name.casefold()
                if lower.startswith((".", *SECRET_PREFIXES)) or lower.endswith(
                    (".lock", ".log", ".key", ".pem", ".tmp", "-wal", "-shm", "-journal")
                ):
                    continue
                path = base / name
                if path != root / PROJECTION and not _has_link(path) and path.is_file():
                    yield path


def capture_real_exam(paths: PathManager, directory: Path, session_id: int) -> ExamSnapshot:
    source = paths.data_root.resolve()
    data = directory / "data"
    if data.resolve().is_relative_to(source):
        raise ValueError("测量副本目录必须在正式数据目录之外")

    # Detect a commit during copying across the two databases. SQLite backup
    # reads an internally consistent view without changing the source journal.
    projection = source / PROJECTION
    if not projection.is_file():
        raise ValueError("题库展示资料未保存，需先通过现有题库维护流程整理")
    db_paths = (paths.db_path, paths.qb_db_path, projection)
    db_stamps = _database_stamps(db_paths)
    stamps = list(db_stamps)
    with ExitStack() as stack:
        immutable = {db: not _wal(db).is_file() or _wal(db).stat().st_size == 0 for db in db_paths}
        databases = [stack.enter_context(closing(readonly_connection(db, immutable=immutable[db]))) for db in db_paths]
        grading = databases[0]
        versions = tuple(conn.execute("PRAGMA data_version").fetchone()[0] for conn in databases)
        exam = grading.execute(
            "SELECT curriculum_volume_id FROM grading_sessions WHERE id=? AND is_deleted=0", (session_id,),
        ).fetchone()
        if exam is None or session_kind(paths.templates_dir, session_id) != "scan":
            raise ValueError("请选择已有成绩的扫描考试")
        if grading.execute("SELECT 1 FROM jobs WHERE status IN ('running','queued') LIMIT 1").fetchone():
            raise RuntimeError("有任务正在运行或排队，请等任务结束后再采集真实考试")
        students = grading.execute(
            "SELECT COUNT(DISTINCT student_id) FROM session_results WHERE session_id=?", (session_id,),
        ).fetchone()[0]
        items, details = grading.execute(
            "SELECT COUNT(DISTINCT d.question_id), COUNT(*) FROM session_details d "
            "JOIN session_results r ON r.id=d.result_id WHERE r.session_id=?", (session_id,),
        ).fetchone()
        if not students or not details:
            raise ValueError("所选考试还没有可测量的成绩")
        counts = {
            "grading_sessions": grading.execute("SELECT COUNT(*) FROM grading_sessions WHERE is_deleted=0").fetchone()[0],
            "students": students,
            "exam_papers": grading.execute("SELECT COUNT(*) FROM exam_papers WHERE session_id=?", (session_id,)).fetchone()[0],
            "scoring_items": items,
            "session_details": details,
        }
        for path in _input_files(source):
            relative = path.relative_to(source)
            before = _stamp(path)
            target = data / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
            if _stamp(path) != before:
                raise RuntimeError("采集期间资料发生变化，请重新测量")
            stamps.append((relative.as_posix(), before))
        for db in db_paths:
            target = data / db.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            sqlite_backup(db, target, immutable=immutable[db])
        if db_stamps != _database_stamps(db_paths) or versions != tuple(
            conn.execute("PRAGMA data_version").fetchone()[0] for conn in databases
        ):
            raise RuntimeError("采集期间数据库发生变化，请重新测量")

    taxonomy = paths.taxonomy_state_path
    copied_taxonomy = None
    if taxonomy.is_file():
        copied_taxonomy = directory / "taxonomy-state.json"
        stamps.append(("taxonomy", _stamp(taxonomy)))
        shutil.copy2(taxonomy, copied_taxonomy)
        if _stamp(taxonomy) != stamps[-1][1]:
            raise RuntimeError("采集期间分类状态发生变化，请重新测量")
    revision = hashlib.sha256(json.dumps([session_id, sorted(stamps)], ensure_ascii=False).encode()).hexdigest()
    return ExamSnapshot(source, data, taxonomy, copied_taxonomy, session_id, exam[0], counts, revision)


def relocate_real_exam(snapshot: ExamSnapshot, taxonomy_path: Path) -> None:
    data = snapshot.copied_root
    pairs = needles(snapshot.source_root, data)
    if snapshot.copied_taxonomy is not None:
        taxonomy_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(snapshot.copied_taxonomy, taxonomy_path)
        pairs += needles(snapshot.source_taxonomy, taxonomy_path)
    for name in DATABASES:
        rewrite_db_paths(data / "databases" / name, pairs, preserve_versions=True)
    rewrite_text_files(data, pairs)
    if snapshot.copied_taxonomy is not None:
        rewrite_text_files(taxonomy_path.parent, pairs)
