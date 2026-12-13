"""Original-paper storage; scores, evidence and templates remain owned by their modules."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import stat
import zipfile
from collections.abc import Callable, Container, Iterator
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from backend.answer_regions.answer_region_session_lock import get_answer_region_session_lock
from backend.repositories.access import as_grading_repositories
from backend.files.session_cleanup import _collect_other_session_references, _is_under, session_lifecycle_guard

if TYPE_CHECKING:
    from backend.files.storage_housekeeping import ReclaimPass

LOGGER = logging.getLogger(__name__)
_MEDIA_SUFFIXES = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".bmp"}
_FileListing = Callable[[Path], Iterator[tuple[Path, tuple[str, ...], int]]]
_AUTO_SCAN_RELEASE_MIN_AGE = timedelta(days=7)
# Columns recording when grading, review or scan work last touched a session,
# as (table, key column, timestamp columns). Sessions with no readable
# timestamp are never auto-released.
_SESSION_ACTIVITY_STAMPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("exam_papers", "session_id", ("created_at",)),
    ("session_results", "session_id", ("graded_at",)),
    ("teacher_score_locks", "session_id", ("updated_at",)),
    ("annotated_results", "session_id", ("updated_at",)),
    ("grading_runs", "session_id", ("updated_at", "finished_at")),
    ("answer_regions", "session_id", ("updated_at",)),
    ("session_templates", "session_id", ("updated_at",)),
    ("grading_sessions", "id", ("updated_at",)),
)


class OriginalPagesCleared(RuntimeError):
    def __init__(self) -> None:
        super().__init__("这场考试的原卷已清理，不能再查看原卷、让 AI 批改或导出批注原卷。")


class ScanSourcesReleased(RuntimeError):
    def __init__(self) -> None:
        super().__init__("这场考试的扫描文件已释放，不能再重新扫描归卷。")


def _receipt_location(data_root: Path, session_id: int) -> Path:
    return Path(data_root) / "exams" / f"session_{int(session_id)}" / "originals_receipt.json"


def receipt_path(data_root: Path, session_id: int) -> Path:
    path = _receipt_location(data_root, session_id)
    if not _is_under(path, Path(data_root)):
        raise ValueError("原卷目录不在本机数据目录内。")
    return path


def _receipt(data_root: Path, session_id: int) -> dict[str, Any]:
    path = receipt_path(data_root, session_id)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(value, dict) or value.get("version") != 1
                or value.get("session_id") != int(session_id)
                or value.get("state") not in {"scans_released", "clearing", "cleared"}
                or not isinstance(value.get("freed_bytes"), dict)
                or any(not isinstance(value["freed_bytes"].get(k), int)
                       or value["freed_bytes"][k] < 0 for k in ("scans", "pages", "annotations"))):
            raise ValueError("invalid receipt")
        # Older score imports used an empty cleanup receipt as a placeholder.
        # Read that marker compatibly; never rewrite the teacher's stored data.
        if (value["state"] == "cleared" and value.get("deleted_files") == 0
                and not any(value["freed_bytes"].values())
                and value.get("scans_released_at") == value.get("cleared_at")):
            from backend.score_import.context import is_import_session_data_root

            if is_import_session_data_root(data_root, session_id):
                value["state"] = "complete"
        return value
    except FileNotFoundError:
        state = "complete"
    except (OSError, ValueError, TypeError):
        state = "clearing"
    return {"version": 1, "session_id": int(session_id), "state": state,
            "scans_released_at": None, "cleared_at": None,
            "freed_bytes": {"scans": 0, "pages": 0, "annotations": 0},
            "deleted_files": 0, "kept_unrendered": 0}


def originals_state(data_root: Path | None, session_id: int) -> str:
    if data_root is None:
        return "complete"
    # Most exams have no receipt. Check for absence on each request, without
    # following a link or junction. Existing files and uncertain paths still
    # require the full containment and receipt checks before any read.
    path = _receipt_location(data_root, session_id)
    for part in (path.parent.parent, path.parent, path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return "complete"
        except OSError:
            break
        attributes = getattr(info, "st_file_attributes", 0)
        if not stat.S_ISDIR(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            break
    return _receipt(data_root, session_id)["state"]


def require_original_pages(data_root: Path | None, session_id: int) -> None:
    if originals_state(data_root, session_id) in {"clearing", "cleared"}:
        raise OriginalPagesCleared()


def _write_receipt(data_root: Path, session_id: int, value: dict[str, Any]) -> None:
    path = receipt_path(data_root, session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".originals-{uuid4().hex}.tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _files(directory: Path, data_root: Path, *, on_unreadable: Callable[[], None] | None = None) -> Iterator[Path]:
    for path, _info, _parts in _file_entries(directory, Path(data_root).resolve(), on_unreadable=on_unreadable):
        yield path


def _file_entries(directory: Path, resolved_root: Path, *, parts: tuple[str, ...] = (),
                  on_unreadable: Callable[[], None] | None = None) -> Iterator[tuple[Path, os.stat_result, tuple[str, ...]]]:
    """Resolve directory boundaries and reject links and Windows reparse points."""
    if directory.is_symlink() or directory.is_junction():
        return
    directory = directory.resolve()
    if not directory.is_relative_to(resolved_root):
        return
    try:
        with os.scandir(directory) as listing:
            entries = list(listing)
    except FileNotFoundError:
        return
    except OSError:
        if on_unreadable is None:
            raise
        on_unreadable()
        return
    for entry in entries:
        path = Path(entry.path)
        try:
            info = entry.stat(follow_symlinks=False)
            attributes = getattr(info, "st_file_attributes", 0)
        except FileNotFoundError:
            continue
        except OSError:
            if on_unreadable is None:
                raise
            on_unreadable()
            continue
        if entry.is_symlink() or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            continue
        child_parts = (*parts, entry.name)
        if stat.S_ISDIR(info.st_mode):
            yield from _file_entries(path, resolved_root, parts=child_parts, on_unreadable=on_unreadable)
        elif stat.S_ISREG(info.st_mode):
            # The parent was resolved and checked; regular child files cannot
            # escape it. Destructive callers re-resolve each path before unlink.
            yield path, info, child_parts


def _scan_is_rendered(path: Path, data_root: Path, list_files: _FileListing) -> bool:
    pages_dir = path.parent / "_pdf_pages" / path.stem
    manifest_path = pages_dir / "source_manifest.json"
    try:
        if manifest_path.is_symlink() or not _is_under(manifest_path, data_root):
            return False
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        count = manifest["page_count"]
        if not isinstance(count, int) or count <= 0:
            return False
        return sum(
            1 for page, parts, _size in list_files(pages_dir)
            if len(parts) == 1 and page.match("page_*.jpg")
        ) == count
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _session_original_records(
    data_root: Path,
    session_id: int,
    shared: Container[Path],
    list_files: _FileListing,
) -> Iterator[tuple[Path, str, int, bool]]:
    exam_dir = data_root / "exams" / f"session_{int(session_id)}"
    for path, relative_parts, size in list_files(exam_dir):
        if path in shared or path.suffix.lower() not in _MEDIA_SUFFIXES:
            continue
        scan_pdf = (path.suffix.lower() == ".pdf" and len(relative_parts) == 4
                    and relative_parts[0] == "scan_batches" and relative_parts[2] == "files")
        if scan_pdf:
            yield path, "scans", size, _scan_is_rendered(path, data_root, list_files)
        else:
            yield path, "pages", size, False
    template_dir = data_root / "templates" / f"session_{int(session_id)}" / "template-versions"
    for path, _parts, size in list_files(template_dir):
        if path.name == "template_source_full_class.pdf" and path not in shared:
            yield path, "scans", size, True
    for directory, legacy in ((data_root / "annotated" / f"session_{int(session_id)}", True),
                              (data_root / "cache" / "annotated_pages" / f"session_{int(session_id)}", False)):
        for path, _parts, size in list_files(directory):
            if path not in shared and (path.name.endswith("_annotated.jpg") if legacy else path.suffix.lower() == ".jpg"):
                yield path, "annotations", size, False


def _candidates(db: Any, data_root: Path, session_id: int, *, shared_refs: Container[Path] | None = None) -> tuple[dict[Path, str], set[Path], int]:
    db = as_grading_repositories(db)
    resolved_root = data_root.resolve()

    class SharedPaths:
        def __contains__(self, path: object) -> bool:
            nonlocal shared_refs
            if shared_refs is None:
                shared_refs = _collect_other_session_references(db, session_id, data_root)
            return path in shared_refs

    def list_files(directory: Path) -> Iterator[tuple[Path, tuple[str, ...], int]]:
        for path, info, parts in _file_entries(directory, resolved_root):
            yield path, parts, info.st_size

    candidates: dict[Path, str] = {}
    release: set[Path] = set()
    kept = 0
    for path, kind, _size, releasable in _session_original_records(data_root, session_id, SharedPaths(), list_files):
        candidates[path] = kind
        if releasable:
            release.add(path)
        elif kind == "scans":
            kept += 1
    return candidates, release, kept


def measure_session_originals(db: Any, data_root: Path, session_id: int, *, shared_refs: Container[Path] | None = None,
                              backup_path: Path | None = None) -> dict[str, int | bool]:
    candidates, release, kept = _candidates(db, Path(data_root), session_id, shared_refs=shared_refs)
    stats = {path: path.stat() for path in candidates}
    sizes = {path: info.st_size for path, info in stats.items()}
    scans = sum(size for path, size in sizes.items() if candidates[path] == "scans")
    pages = sum(size for path, size in sizes.items() if candidates[path] == "pages")
    annotations = sum(size for path, size in sizes.items() if candidates[path] == "annotations")
    originals = {path: info for path, info in stats.items() if candidates[path] != "annotations"}
    covered = False
    if backup_path is not None and originals:
        try:
            from backend.ops.incremental import backup_member_infos
            members = backup_member_infos(backup_path)
            resolved_root = data_root.resolve()
            covered = all(
                (member := members.get("user_data/" + path.relative_to(resolved_root).as_posix())) is not None
                and member.file_size == info.st_size
                # ZIP timestamps have two-second precision.
                and member.date_time >= tuple(datetime.fromtimestamp(info.st_mtime).timetuple()[:5]) + (int(info.st_mtime) % 60 // 2 * 2,)
                for path, info in originals.items()
            )
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            covered = False
    return {"scan_bytes": scans, "page_bytes": pages, "annotation_bytes": annotations,
            "release_bytes": sum(sizes[p] for p in release), "clear_bytes": scans + pages + annotations,
            "kept_unrendered": kept, "backup_covers_originals": covered}


def _delete_files(data_root: Path, session_id: int, receipt: dict[str, Any], candidates: dict[Path, str]) -> dict[str, int]:
    freed = count = 0
    for path, category in sorted(candidates.items(), key=lambda item: str(item[0])):
        if not _is_under(path, data_root) or path.is_symlink() or not path.is_file():
            continue
        try:
            size = path.stat().st_size
            path.unlink()
        except FileNotFoundError:
            continue
        freed += size
        count += 1
        receipt["freed_bytes"][category] += size
        receipt["deleted_files"] += 1
        # Persist progress so an interrupted clear reports cumulative recovered space.
        _write_receipt(data_root, session_id, receipt)
    return {"freed_bytes": freed, "deleted_files": count}


def release_session_scans(db: Any, data_root: Path, session_id: int) -> dict[str, Any]:
    from backend.files.storage_ledger import track_storage_paths
    with session_lifecycle_guard(session_id), track_storage_paths(
        data_root, data_root / "exams" / f"session_{session_id}",
        data_root / "templates" / f"session_{session_id}" / "template-versions",
        data_root / "annotated" / f"session_{session_id}",
        data_root / "cache" / "annotated_pages" / f"session_{session_id}",
    ):
        candidates, release, kept = _candidates(db, data_root, session_id)
        receipt = _receipt(data_root, session_id)
        if receipt["state"] == "complete" and release:
            receipt["state"] = "scans_released"
        if release:
            receipt["scans_released_at"] = datetime.now().isoformat()
        receipt["kept_unrendered"] = kept
        result = _delete_files(data_root, session_id, receipt, {p: candidates[p] for p in release})
        if release:
            _write_receipt(data_root, session_id, receipt)
        return {**result, "originals_state": receipt["state"], "kept_unrendered": kept}


def originals_blocked_reason(
    db: Any,
    data_root: Path,
    session_id: int,
    workspace: Any,
    review_service: Any,
    *,
    check_review: bool = True,
) -> tuple[dict[str, Any], str | None, str | None]:
    """Why releasing or clearing originals is currently refused, or ``None``.

    Single source for the conditions enforced by the manual Settings actions
    and the automatic scan release. Returns ``(impact, reason, latest_paper)``;
    raises ``ValueError`` when the session is missing or deleted.
    """
    from backend.review.manual_context import current_manual_context

    db = as_grading_repositories(db)
    impact = db.sessions.session_deletion_impact(session_id)
    session = impact["session"]
    if session.get("is_deleted"):
        raise ValueError(f"grading session not found: {int(session_id)}")
    with closing(db._connect()) as conn:
        unmatched = conn.execute("SELECT COUNT(*) FROM exam_papers WHERE session_id = ? AND COALESCE(match_status, '') != 'matched'", (session_id,)).fetchone()[0]
        latest_paper = conn.execute("SELECT MAX(created_at) FROM exam_papers WHERE session_id = ?", (session_id,)).fetchone()[0]
        import_pending = conn.execute("SELECT COUNT(*) FROM import_answer_diagnostics WHERE session_id=? "
            "AND state IN ('pending','running','review','stale','unknown_result','response_saved','failed')", (session_id,)).fetchone()[0]
        import_pending += conn.execute("SELECT COUNT(*) FROM import_fill_checks WHERE session_id=? AND state='review'",
                                       (session_id,)).fetchone()[0]
    reason = None
    if impact["active_jobs"] or impact["active_grading_runs"]:
        reason = "这场考试还有正在运行的任务"
    # get_workspace creates upload manifests; this read must only inspect existing state.
    elif workspace._replacement_manifest_path(session_id).exists() or workspace._replacement_commit_path(session_id).exists():
        reason = "正在替换答卷，完成后再清理"
    elif not impact["permanent_counts"]["grading_results"]:
        reason = "还没有批改结果"
    elif unmatched:
        reason = "还有答卷没有对应到学生"
    elif check_review and import_pending:
        reason = "作答诊断与填空分差复核完成后可清理"
    elif check_review:
        questions = review_service.list_questions(session_id, session, scope=None, manual_context=current_manual_context(session_id, workspace, read_only=True) if workspace._manifest_path(session_id).exists() else None)
        if any(q.needs_review_count + q.ungraded_count + q.failed_count for q in questions):
            reason = "复核完成后可清理"
    return impact, reason, latest_paper


def _session_last_activity(db: Any, session_id: int) -> datetime | None:
    """Newest recorded grading or review timestamp for the session.

    ``None`` when no timestamp exists or one cannot be parsed — callers must
    treat the session's age as unproven and keep its scans.
    """
    db = as_grading_repositories(db)
    stamps: list[datetime] = []
    with closing(db._connect()) as conn:
        for table, key_column, columns in _SESSION_ACTIVITY_STAMPS:
            names = ", ".join(columns)
            for row in conn.execute(
                f"SELECT {names} FROM {table} WHERE {key_column} = ?",
                (int(session_id),),
            ):
                for value in row:
                    if value is None:
                        continue
                    try:
                        stamp = datetime.fromisoformat(str(value))
                    except ValueError:
                        return None
                    if stamp.tzinfo is not None:
                        stamp = stamp.astimezone().replace(tzinfo=None)
                    stamps.append(stamp)
    return max(stamps) if stamps else None


def release_stale_reviewed_session_scans(
    db: Any,
    data_root: Path,
    workspace: Any,
    review_service: Any,
    *,
    now: datetime | None = None,
    session_ids: tuple[int | str, ...] | None = None,
    plan: ReclaimPass | None = None,
) -> list[dict[str, Any]]:
    """Release scan PDFs for fully-reviewed sessions idle at least 7 days.

    Applies exactly the manual release's conditions (no active work, no
    answer replacement, graded results, all papers matched, review complete)
    plus the releasable-state check; a session is additionally kept while its
    last recorded activity is less than 7 days old or cannot be determined.
    One failing session never blocks the rest.
    """
    db = as_grading_repositories(db)
    data_root = Path(data_root)
    current = now or datetime.now()
    released: list[dict[str, Any]] = []
    if session_ids is None:
        sessions = (int(session["id"]) for session in db.sessions.list_grading_sessions(include_deleted=False))
    else:
        sessions = (int(session_id) for session_id in session_ids)
    for session_id in sessions:
        try:
            with session_lifecycle_guard(session_id):
                if session_ids is not None:
                    session = db.sessions.get_grading_session(session_id)
                    if session is None or session.get("is_deleted"):
                        continue
                if originals_state(data_root, session_id) in {"clearing", "cleared"}:
                    continue
                # Only these two trees can contain releasable PDFs (see
                # _session_original_records). Imported exams often have neither.
                # Avoid resolving every other exam's references under this
                # exam's lock when there cannot be anything to release.
                directory = f"session_{session_id}"
                if not ((data_root / "exams" / directory / "scan_batches").exists()
                        or (data_root / "templates" / directory / "template-versions").exists()):
                    continue
                if measure_session_originals(db, data_root, session_id)["release_bytes"] <= 0:
                    continue
                last_activity = _session_last_activity(db, session_id)
                if last_activity is None:
                    continue
                due_at = last_activity + _AUTO_SCAN_RELEASE_MIN_AGE
                if current < due_at:
                    if plan is not None:
                        plan.revisit_at(session_id, due_at.timestamp())
                    continue
                _impact, reason, _latest_paper = originals_blocked_reason(
                    db, data_root, session_id, workspace, review_service,
                )
                if reason is not None:
                    continue
                result = release_session_scans(db, data_root, session_id)
        except Exception as exc:
            LOGGER.warning(
                "session_scan_auto_release_skipped session_id=%s",
                session_id, exc_info=True,
            )
            if plan is not None and isinstance(exc, (OSError, sqlite3.Error)):
                plan.failed.add(session_id)
            continue
        released.append({"session_id": session_id, **result})
    return released


def _remove_empty_dirs(directory: Path, data_root: Path) -> None:
    if not _is_under(directory, data_root) or directory.is_symlink() or directory.is_junction() or not directory.is_dir():
        return
    for entry in os.scandir(directory):
        if entry.is_dir(follow_symlinks=False):
            _remove_empty_dirs(Path(entry.path), data_root)
    try:
        directory.rmdir()
    except OSError:
        pass  # JSON and shared references keep their containing directory.


def clear_session_originals(db: Any, data_root: Path, session_id: int, *, clear_crop_cache: Callable[[], int]) -> dict[str, Any]:
    from backend.files.storage_ledger import track_storage_paths
    db = as_grading_repositories(db)
    with session_lifecycle_guard(session_id), track_storage_paths(
        data_root, data_root / "exams" / f"session_{session_id}",
        data_root / "templates" / f"session_{session_id}" / "template-versions",
        data_root / "annotated" / f"session_{session_id}",
        data_root / "cache" / "annotated_pages" / f"session_{session_id}",
    ):
        receipt = _receipt(data_root, session_id)
        if receipt["state"] == "cleared":
            return {"originals_state": "cleared", "freed_bytes": 0, "deleted_files": 0, "kept_unrendered": 0}
        lock_dir = data_root / "cache" / "annotated_pages" / f"session_{int(session_id)}"
        with get_answer_region_session_lock(lock_dir):
            receipt["state"] = "clearing"
            _write_receipt(data_root, session_id, receipt)
            db.reviews.clear_session_annotation_paths(session_id)
            candidates, _release, _kept = _candidates(db, data_root, session_id)
            result = _delete_files(data_root, session_id, receipt, candidates)
            _remove_empty_dirs(lock_dir, data_root)
            _remove_empty_dirs(data_root / "exams" / f"session_{int(session_id)}" / "scan_batches", data_root)
            clear_crop_cache()
            receipt["state"] = "cleared"
            receipt["cleared_at"] = datetime.now().isoformat()
            receipt["kept_unrendered"] = 0
            _write_receipt(data_root, session_id, receipt)
        return {**result, "originals_state": "cleared", "kept_unrendered": 0}


def clear_legacy_annotations(db: Any, data_root: Path) -> dict[str, int]:
    from backend.files.storage_ledger import track_storage_paths
    db = as_grading_repositories(db)
    freed = count = 0
    legacy_root = data_root / "annotated"
    cache_root = data_root / "cache" / "annotated_pages"
    session_ids = {int(session["id"]) for session in db.sessions.list_grading_sessions(include_deleted=True)}
    for root in (legacy_root, cache_root):
        if _is_under(root, data_root) and not root.is_symlink() and not root.is_junction() and root.is_dir():
            with os.scandir(root) as directories:
                for entry in directories:
                    match = re.fullmatch(r"session_([1-9][0-9]*)", entry.name)
                    if match and entry.is_dir(follow_symlinks=False) and not Path(entry.path).is_junction():
                        session_ids.add(int(match[1]))
    for sid in sorted(session_ids):
        with session_lifecycle_guard(sid), get_answer_region_session_lock(cache_root / f"session_{sid}"), track_storage_paths(
            data_root, legacy_root / f"session_{sid}", cache_root / f"session_{sid}",
        ):
            shared = _collect_other_session_references(db, sid, data_root)
            db.reviews.clear_session_annotation_paths(sid)
            for directory, matches in (
                (legacy_root / f"session_{sid}", lambda p: p.name.endswith("_annotated.jpg")),
                (cache_root / f"session_{sid}", lambda p: p.suffix.lower() == ".jpg"),
            ):
                for path in _files(directory, data_root):
                    if (path.parent == directory.resolve() and matches(path)
                            and path not in shared and _is_under(path, data_root) and not path.is_symlink()):
                        try:
                            size = path.stat().st_size
                            path.unlink()
                        except FileNotFoundError:
                            continue
                        freed += size
                        count += 1
    return {"freed_bytes": freed, "deleted_files": count}
