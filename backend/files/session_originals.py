"""Original-paper storage; scores, evidence and templates remain owned by their modules."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import stat
import zipfile
from collections.abc import Callable, Iterator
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


def receipt_path(data_root: Path, session_id: int) -> Path:
    path = Path(data_root) / "exams" / f"session_{int(session_id)}" / "originals_receipt.json"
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
    return _receipt(data_root, session_id)["state"] if data_root is not None else "complete"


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


def _candidates(db: Any, data_root: Path, session_id: int, *, shared_refs: set[Path] | None = None) -> tuple[dict[Path, str], set[Path], int]:
    db = as_grading_repositories(db)
    shared = shared_refs if shared_refs is not None else _collect_other_session_references(db, session_id, data_root)
    exam_dir = data_root / "exams" / f"session_{int(session_id)}"
    candidates: dict[Path, str] = {}
    release: set[Path] = set()
    kept = 0
    resolved_root = data_root.resolve()
    for path, _info, relative_parts in _file_entries(exam_dir, resolved_root):
        if path in shared or path.suffix.lower() not in _MEDIA_SUFFIXES:
            continue
        scan_pdf = (path.suffix.lower() == ".pdf" and len(relative_parts) == 4
                    and relative_parts[0] == "scan_batches" and relative_parts[2] == "files")
        candidates[path] = "scans" if scan_pdf else "pages"
        if scan_pdf:
            pages_dir = path.parent / "_pdf_pages" / path.stem
            try:
                manifest_path = pages_dir / "source_manifest.json"
                if manifest_path.is_symlink() or not _is_under(manifest_path, data_root):
                    raise ValueError("external manifest")
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                count = manifest["page_count"]
                pages = [p for p in _files(pages_dir, data_root)
                         if p.parent == pages_dir.resolve() and p.match("page_*.jpg")]
                rendered = isinstance(count, int) and count > 0 and len(pages) == count
            except (OSError, ValueError, KeyError, TypeError):
                rendered = False
            if rendered:
                release.add(path)
            else:
                kept += 1
    template_dir = data_root / "templates" / f"session_{int(session_id)}" / "template-versions"
    for path in _files(template_dir, data_root):
        if path.name == "template_source_full_class.pdf" and path not in shared:
            candidates[path] = "scans"
            release.add(path)
    for directory, legacy in ((data_root / "annotated" / f"session_{int(session_id)}", True),
                              (data_root / "cache" / "annotated_pages" / f"session_{int(session_id)}", False)):
        for path in _files(directory, data_root):
            if path not in shared and (path.name.endswith("_annotated.jpg") if legacy else path.suffix.lower() == ".jpg"):
                candidates[path] = "annotations"
    return candidates, release, kept


def measure_session_originals(db: Any, data_root: Path, session_id: int, *, shared_refs: set[Path] | None = None,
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
            covered = all(
                (member := members.get("user_data/" + path.relative_to(data_root.resolve()).as_posix())) is not None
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


def _overview_entries(resolved_root: str, *, on_unreadable: Callable[[], None]) -> Iterator[tuple[tuple[str, ...], int]]:
    """Walk resolved_root on plain string paths; skip links and reparse points.

    Same acceptance rules as ``_file_entries`` but without resolving each
    directory, which is what storage_overview needs. Destructive paths keep
    using ``_file_entries``.
    """
    stack: list[tuple[str, tuple[str, ...]]] = [(resolved_root, ())]
    while stack:
        directory, parts = stack.pop()
        try:
            with os.scandir(directory) as listing:
                entries = list(listing)
        except FileNotFoundError:
            continue
        except OSError:
            on_unreadable()
            continue
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                on_unreadable()
                continue
            attributes = getattr(info, "st_file_attributes", 0)
            if entry.is_symlink() or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                continue
            child_parts = (*parts, entry.name)
            if stat.S_ISDIR(info.st_mode):
                stack.append((entry.path, child_parts))
            elif stat.S_ISREG(info.st_mode):
                yield child_parts, info.st_size


def storage_category(parts: tuple[str, ...]) -> str:
    head, name = parts[0], parts[-1]
    if head == "exams" or (head == "templates" and name == "template_source_full_class.pdf"):
        return "originals"
    if head in {"cache", "temp"} or parts[:2] == ("reports", ".training_diagnosis"):
        return "cache"
    if head in {"reports", "outputs"}:
        return "reports"
    if head in {"backups", "archives"}:
        return "backups"
    if head == "assistant_tasks":
        return "local_grading_tasks"
    if (parts[:2] == ("runtime_state", "ops") and len(parts) >= 5
            and parts[2] == "operations" and parts[4] == "staging"):
        return "update_copies"
    if head == "databases":
        if name.startswith("question_bank.db"):
            return "bank_database"
        if name.startswith("grading_system.db"):
            return "grading_database"
        return "other"
    return head if head == "question_bank" else "other"


_STORAGE_CATEGORIES = (
    ("originals", "学生原卷"), ("grading_database", "阅卷数据库"), ("reports", "报告与导出"),
    ("question_bank", "题库文件"), ("bank_database", "题库数据库"), ("cache", "缓存"),
    ("backups", "备份"), ("update_copies", "更新前副本"),
    ("local_grading_tasks", "本地代批改与打标"), ("other", "配置与运行文件"),
)
_QUESTION_BANK_PARTS = {
    "raw_papers": "题库原卷（Word）", "extracted_images": "题目图片",
    "personalized_papers": "个性化训练卷", "knowledge_releases": "知识标准发布文件",
    "rich_content": "题目排版正文", "import_staging": "导入暂存",
    "entrance_trends": "中考趋势报告",
    "analysis_responses": "AI 分析请求与入库记录", "classification_runs": "题目分类任务记录",
    "other": "题库根目录文件",
}
_OTHER_PARTS = {
    "templates": "样卷模板", "config": "配置", "runtime_state": "运行状态",
    "logs": "运行日志", "previews": "预览图", "annotated": "旧批注图",
    "databases": "旧数据库文件",
}
_LOCAL_GRADING_PARTS = {"images": "题目与答卷图片", "records": "批改与打标要求、返回结果和任务状态"}


def _overview_part(category: str, parts: tuple[str, ...]) -> tuple[str, str]:
    """Sub-area (key, label) for one file inside its storage category."""
    head, name = parts[0], parts[-1]
    second = parts[1] if len(parts) > 1 else ""
    if category == "question_bank":
        key = second if len(parts) > 2 else "other"
        return key, _QUESTION_BANK_PARTS.get(key, key)
    if category == "local_grading_tasks":
        key = "images" if name.lower().endswith((".jpg", ".jpeg", ".png")) else "records"
        return key, _LOCAL_GRADING_PARTS[key]
    if category in {"bank_database", "grading_database"}:
        if name.endswith((".db-wal", ".db-shm")):
            return "wal", "未合并的写入（自动合并）"
        return "data", "数据文件"
    if category == "cache":
        if head == "temp":
            return "temp", "处理中间文件"
        if head == "reports":
            return "training_diagnosis", "学情计算结果"
        if second.startswith("question_projection.db"):
            return "question_projection", "题库读取库"
        if second == "review_crops":
            return "review_crops", "复核裁剪图"
        if second.startswith("question_identity.cache"):
            return "question_identity", "题目身份摘要"
        if second == "paper_reviews":
            return "paper_reviews", "试卷评价结果"
        return "other", "其他缓存"
    if category == "reports":
        if head == "outputs":
            return "outputs", "工具输出"
        if second == ".personal_reports":
            return "personal_reports", "个人报告正文"
        if second == ".class_analysis":
            return "class_analysis", "班级分析"
        if second.startswith("."):
            return "dot_dirs", "其他报告正文"
        return "exports", "导出文件"
    if category == "backups":
        return ("archives", "原图恢复资料") if head == "archives" else ("backups", "恢复点与数据库快照")
    key = head if head in _OTHER_PARTS else "other"
    return key, _OTHER_PARTS.get(key, "其他")


def storage_overview(data_root: Path) -> dict[str, Any]:
    totals = dict.fromkeys((key for key, _ in _STORAGE_CATEGORIES), 0)
    part_totals: dict[str, dict[str, list[Any]]] = {key: {} for key, _ in _STORAGE_CATEGORIES}
    legacy_bytes = legacy_files = 0
    unreadable = 0
    def count_unreadable():
        nonlocal unreadable
        unreadable += 1
    root = Path(data_root)
    if not root.is_symlink() and not root.is_junction():
        for parts, size in _overview_entries(str(root.resolve()), on_unreadable=count_unreadable):
            name = parts[-1]
            suffix = os.path.splitext(name)[1].lower()
            head = parts[0]
            key = storage_category(parts)
            totals[key] += size
            if key not in {"originals", "update_copies"}:
                part_key, part_label = _overview_part(key, parts)
                part = part_totals[key].setdefault(part_key, [part_key, part_label, 0])
                part[2] += size
            if (
                (head == "annotated" and len(parts) == 3 and parts[1].startswith("session_")
                 and name.endswith("_annotated.jpg"))
                or (parts[:2] == ("cache", "annotated_pages") and len(parts) == 4
                    and parts[2].startswith("session_") and suffix == ".jpg")
            ):
                legacy_bytes += size
                legacy_files += 1
    return {"total_bytes": sum(totals.values()), "unreadable_count": unreadable,
            "categories": [{"key": k, "label": label, "bytes": totals[k],
                            "parts": [{"key": p[0], "label": p[1], "bytes": p[2]}
                                      for p in sorted(part_totals[k].values(), key=lambda p: -p[2])]}
                           for k, label in _STORAGE_CATEGORIES],
            "legacy_annotations": {"bytes": legacy_bytes, "files": legacy_files}}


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
