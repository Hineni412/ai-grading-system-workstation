from __future__ import annotations

import argparse
import os
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.storage_audit import find_retention_candidates, file_sha256, scan_file_records, duplicate_groups


MIN_HARDLINK_SIZE_BYTES = 128 * 1024
SECONDS_PER_DAY = 24 * 60 * 60
ALLOWED_HARDLINK_SUFFIXES = {".jpg", ".jpeg", ".png", ".pdf"}
ALLOWED_HARDLINK_TOP_DIRS = {"annotated", "templates", "reports", "exams"}


@dataclass(frozen=True)
class DedupeAction:
    canonical: Path
    duplicate: Path
    bytes_saved: int


@dataclass(frozen=True)
class ArchiveAction:
    source: Path
    archive_path: Path
    reason: str
    bytes_archived: int


def _top_dir(path: Path, data_root: Path) -> str:
    try:
        relative = path.relative_to(data_root)
    except ValueError:
        return ""
    return relative.parts[0] if relative.parts else ""


def _age_seconds(path: Path, now_timestamp: float) -> float:
    return max(0.0, now_timestamp - path.stat().st_mtime)


def is_hardlink_eligible(path: Path, data_root: Path, *, now_timestamp: float | None = None) -> bool:
    now = now_timestamp if now_timestamp is not None else __import__("datetime").datetime.now().timestamp()
    if not path.exists() or not path.is_file():
        return False
    if _top_dir(path, data_root) not in ALLOWED_HARDLINK_TOP_DIRS:
        return False
    if path.suffix.lower() not in ALLOWED_HARDLINK_SUFFIXES:
        return False
    if path.stat().st_size < MIN_HARDLINK_SIZE_BYTES:
        return False
    if _age_seconds(path, now) < SECONDS_PER_DAY:
        return False
    try:
        parts = set(path.relative_to(data_root).parts)
    except ValueError:
        return False
    if "databases" in parts or "config" in parts:
        return False
    return True


def _same_drive(left: Path, right: Path) -> bool:
    return left.resolve().drive.lower() == right.resolve().drive.lower()


def build_dedupe_actions(data_root: Path, *, now_timestamp: float | None = None) -> list[DedupeAction]:
    records = scan_file_records(data_root)
    groups = duplicate_groups(records)
    actions: list[DedupeAction] = []
    for group in groups:
        paths = [Path(path) for path in group.paths]
        eligible = [path for path in paths if is_hardlink_eligible(path, data_root, now_timestamp=now_timestamp)]
        if len(eligible) < 2:
            continue
        canonical = eligible[0]
        for duplicate in eligible[1:]:
            if not _same_drive(canonical, duplicate):
                continue
            if file_sha256(canonical) != file_sha256(duplicate):
                continue
            actions.append(DedupeAction(canonical=canonical, duplicate=duplicate, bytes_saved=duplicate.stat().st_size))
    return actions


def _safe_archive_name(source: Path) -> str:
    return "".join(ch if ch.isalnum() or ch in {"-", "_", "."} else "_" for ch in source.name) or "archive"


def build_archive_actions(data_root: Path, *, now_timestamp: float | None = None) -> list[ArchiveAction]:
    candidates = find_retention_candidates(data_root, now_timestamp=now_timestamp)
    actions: list[ArchiveAction] = []
    for candidate in candidates:
        source = Path(candidate.path)
        if not source.exists():
            continue
        archive_dir = data_root / "archives" / candidate.reason
        archive_path = archive_dir / f"{_safe_archive_name(source)}.zip"
        actions.append(
            ArchiveAction(
                source=source,
                archive_path=archive_path,
                reason=candidate.reason,
                bytes_archived=candidate.size,
            )
        )
    return actions


def apply_hardlink(action: DedupeAction, *, data_root: Path | None = None) -> None:
    from backend.files.storage_ledger import track_storage_files, track_storage_paths
    temp_path = action.duplicate.with_suffix(action.duplicate.suffix + ".dedupe_tmp")
    changes = (track_storage_paths(data_root, action.duplicate, temp_path) if data_root is not None
               else track_storage_files(action.duplicate, temp_path))
    with changes:
        if temp_path.exists():
            temp_path.unlink()
        action.duplicate.rename(temp_path)
        try:
            os.link(action.canonical, action.duplicate)
        except Exception:
            temp_path.rename(action.duplicate)
            raise
        temp_path.unlink()


def apply_archive(action: ArchiveAction, *, data_root: Path | None = None) -> None:
    from backend.files.storage_ledger import track_storage_files, track_storage_paths
    changes = (track_storage_paths(data_root, action.archive_path) if data_root is not None
               else track_storage_files(action.archive_path))
    with changes:
        action.archive_path.parent.mkdir(parents=True, exist_ok=True)
        if action.archive_path.exists():
            raise FileExistsError(f"Archive already exists: {action.archive_path}")
        with zipfile.ZipFile(action.archive_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            if action.source.is_file():
                archive.write(action.source, action.source.name)
            else:
                for item in sorted(action.source.rglob("*")):
                    if item.is_file():
                        archive.write(item, item.relative_to(action.source.parent).as_posix())


def _print_actions(dedupe_actions: list[DedupeAction], archive_actions: list[ArchiveAction]) -> None:
    print(f"Planned hardlink actions: {len(dedupe_actions)}")
    print(f"Estimated hardlink saved MB: {sum(action.bytes_saved for action in dedupe_actions) / 1024 / 1024:.2f}")
    for action in dedupe_actions[:50]:
        print(f"hardlink: {action.duplicate} -> {action.canonical}")

    print(f"Planned archive actions: {len(archive_actions)}")
    print(f"Estimated archived MB: {sum(action.bytes_archived for action in archive_actions) / 1024 / 1024:.2f}")
    for action in archive_actions[:50]:
        print(f"archive: {action.source} -> {action.archive_path}")


def obsolete_derived_files(data_root: Path, *, apply: bool = False) -> dict:
    from backend.files.service import obsolete_derived_files as _impl
    return _impl(data_root, apply=apply)


def finalize_archived_pages(data_root: Path, session_id: int, *, ops_state_dir: Path, apply: bool = False) -> dict:
    """Point a compressed session's page records at the archive JPEG files and
    retire the receipt; originals are no longer referenced anywhere."""
    import hashlib
    import json
    import shutil
    import sqlite3
    from contextlib import closing

    receipt_path = data_root / "exams" / f"session_{session_id}" / "page_archive_receipt.json"
    if not receipt_path.is_file():
        raise ValueError(f"session {session_id} 没有页面压缩回执")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if receipt.get("state") != "archived":
        raise ValueError("只有已完成压缩（archived）的回执可以固定")
    items = receipt.get("files") or []
    for item in items:
        archive_file = data_root / str(item["archive_path"]).replace("\\", "/")
        if not archive_file.is_file():
            raise ValueError(f"存档文件缺失: {item['archive_path']}")
        expected = str(item.get("archive_sha256") or "")
        if expected and hashlib.sha256(archive_file.read_bytes()).hexdigest() != expected:
            raise ValueError(f"存档文件内容已变化: {item['archive_path']}")
    if not apply:
        return {
            "preview": "把本场页面记录指向存档 JPEG 并退役回执；原图不再被引用。添加 --apply 执行",
            "session_id": session_id,
            "pages": len(items),
            "sources": sorted({str(item.get("page_source")) for item in items}),
        }

    from datetime import datetime
    from backend.ops.journal import OpsOperationJournal
    from backend.ops.lock import OpsOperationLock
    if OpsOperationJournal(ops_state_dir).pending_exists():
        raise ValueError("存在待执行的更新或恢复，暂不执行固定")

    def _stored_variants(rel: str) -> list[str]:
        return [rel.replace("/", "\\"), rel]

    def _rewritten(stored: str, archive_rel: str) -> str:
        if Path(stored.replace("/", "\\")).is_absolute() or ":" in stored[:3]:
            return str((data_root / archive_rel.replace("\\", "/")).resolve())
        return archive_rel.replace("/", "\\") if "\\" in stored else archive_rel

    def _rel(item: dict) -> str:
        return str(item["path"])

    updated = 0
    db_path = data_root / "databases" / "grading_system.db"
    from backend.files.storage_ledger import track_storage_paths
    with OpsOperationLock(ops_state_dir).acquire(), track_storage_paths(
        data_root, receipt_path.parent, data_root / "cache" / "page_archive" / f"session_{session_id}",
    ):
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            for item in items:
                source = str(item.get("page_source"))
                archive_rel = str(item["archive_path"]).replace("/", "\\")
                if source == "import_answer_pages":
                    rows = []
                    for variant in _stored_variants(_rel(item)):
                        rows = conn.execute(
                            "SELECT rowid, image_path FROM import_answer_pages WHERE session_id=? AND image_path=?",
                            (session_id, variant)).fetchall()
                        if rows:
                            break
                    if len(rows) != 1:
                        conn.rollback()
                        raise ValueError(f"页面记录不唯一或缺失: {item['path']} -> {len(rows)}")
                    cur = conn.execute(
                        "UPDATE import_answer_pages SET image_path=? WHERE rowid=?",
                        (_rewritten(rows[0][1], archive_rel), rows[0][0]))
                    updated += cur.rowcount
                elif source == "exam_papers":
                    found = 0
                    for column in ("front_image", "back_image"):
                        for variant in _stored_variants(_rel(item)):
                            cur = conn.execute(
                                f"UPDATE exam_papers SET {column}=? WHERE session_id=? AND {column}=?",
                                (_rewritten(variant, archive_rel), session_id, variant))
                            found += cur.rowcount
                            if cur.rowcount:
                                break
                    updated += found
                    if found != 1:
                        conn.rollback()
                        raise ValueError(f"页面记录不唯一或缺失: {item['path']} -> {found}")
                else:
                    conn.rollback()
                    raise ValueError(f"未知页面来源: {source}")
            conn.commit()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        receipt_path.rename(receipt_path.with_name(f"page_archive_receipt.finalized-{stamp}.json"))
        leftovers = data_root / "cache" / "page_archive" / f"session_{session_id}"
        if leftovers.is_dir():
            shutil.rmtree(leftovers)
    return {"session_id": session_id, "finalized_pages": updated,
            "receipt": f"page_archive_receipt.finalized-{stamp}.json"}


def _pages_command(args, data_root: Path) -> dict:
    import sqlite3
    from contextlib import closing
    from backend.files.page_archive import archive_session_pages, restore_archived_pages
    if args.restore_pages:
        if not args.apply_pages:
            return {"preview": "恢复该场存档页的完整原图字节；添加 --apply-pages 执行", "session_id": args.pages_session}
        return {"restored_pages": restore_archived_pages(data_root, args.pages_session)}
    if not args.backup:
        raise ValueError("页面压缩必须指定 --backup 备份文件名，原图保留在该备份中")
    from backend.repositories.grading_database import open_grading_repositories
    from backend.review.manual_review_service import ManualReviewService
    from backend.review.service import ReviewApplicationService
    from backend.api.dependencies import get_scan_grading_workspace
    bank = data_root / "databases" / "grading_system.db"
    with closing(sqlite3.connect(bank.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        db = open_grading_repositories(bank, external_connection=conn)
        review = ReviewApplicationService(db, ManualReviewService(db))
        workspace = get_scan_grading_workspace(db=db, manager=None, exams_dir=data_root / "exams",
            templates_dir=data_root / "templates", data_root=data_root,
            question_bank_db_path=data_root / "databases" / "question_bank.db")
        return archive_session_pages(db, data_root, args.pages_session, workspace, review,
            backup_path=data_root / "backups" / args.backup,
            ops_state_dir=args.ops_state_dir or data_root / "runtime_state" / "ops", apply=args.apply_pages)


def initialize_file_statistics(data_root: Path, *, apply: bool = False) -> dict:
    """Explicit offline initialization; never part of startup or page reads."""
    import sqlite3
    from contextlib import closing
    from datetime import datetime
    from backend.files.storage_ledger import initialize_storage_ledger, ledger_path
    from backend.files.storage_ledger import iter_storage_entries
    from backend.repositories.access import as_grading_repositories
    from backend.repositories.db_manager import DBManager

    root = Path(data_root).resolve()
    target = ledger_path(root)
    count = total = path_bytes = unreadable = 0
    def failed() -> None:
        nonlocal unreadable
        unreadable += 1
    for parts, size in iter_storage_entries(str(root), on_unreadable=failed):
        count += 1
        total += size
        path_bytes += len("/".join(parts).encode("utf-8"))
    result = {"operation": "initialize_storage_ledger", "target": str(target),
              "apply": apply, "requires_application_stopped": True,
              "source_files": count, "source_bytes": total, "unreadable_count": unreadable,
              "estimated_index_bytes": max(32768, 3 * path_bytes + count * 256),
              "existing_ledger": target.exists(), "backup": None,
              "original_files_and_core_databases": "read_only"}
    if not apply:
        return {**result, "status": "preview", "next_step": "关闭应用并确认全部写入钩子接通后，添加 --apply 初始化。"}
    if unreadable:
        raise ValueError("存在不可读目录，不能把空间台账初始化为完整状态。")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.with_suffix(".incomplete").touch(exist_ok=True)
    if target.exists():
        backup = root / "backups" / f"storage-ledger_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}" / "storage.before.sqlite3"
        backup.parent.mkdir(parents=True, exist_ok=False)
        with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(backup)) as destination:
                source.backup(destination)
        result["backup"] = str(backup)
    path = root / "databases" / "grading_system.db"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        db = as_grading_repositories(DBManager(path, external_connection=connection))
        try:
            count = initialize_storage_ledger(root, db)
        except Exception as exc:
            return {**result, "status": "failed", "error_type": type(exc).__name__,
                    "original_files_and_core_databases": "unchanged",
                    "recovery": "保留备份和未完成台账；修复原因后重试初始化。回退只涉及本台账，原业务数据未改写。"}
    return {**result, "status": "initialized", **count}


def main() -> int:
    parser = argparse.ArgumentParser(description="Dry-run-first storage maintenance.")
    parser.add_argument("--root", default=".", help="Project root")
    parser.add_argument("--apply-hardlinks", action="store_true", help="Apply safe hardlink dedupe actions")
    parser.add_argument("--apply-archives", action="store_true", help="Create zip archives for retention candidates")
    parser.add_argument("--obsolete-derived", action="store_true", help="Preview retired derived files only")
    parser.add_argument("--apply-obsolete", action="store_true")
    parser.add_argument("--pages-session", type=int)
    parser.add_argument("--backup", help="ZIP backup filename under the data root's backups directory")
    parser.add_argument("--apply-pages", action="store_true")
    parser.add_argument("--restore-pages", action="store_true")
    parser.add_argument("--finalize-pages-session", type=int)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--ops-state-dir", type=Path)
    parser.add_argument("--storage-ledger", action="store_true", help="Preview offline file-statistics initialization")
    assistant = parser.add_mutually_exclusive_group()
    assistant.add_argument("--assistant-images", action="store_true",
                           help="Preview shared storage for closed assistant tasks. Stop the app and broker before --apply.")
    assistant.add_argument("--restore-assistant-images", action="store_true",
                           help="Restore original assistant prompts and images offline from a verified backup")
    parser.add_argument("--data-root", type=Path, help="Explicit data root for this maintenance operation")
    args = parser.parse_args()

    project_root = Path(args.root).resolve()
    data_root = args.data_root.resolve() if args.data_root else project_root / "user_data"
    if args.assistant_images or args.restore_assistant_images:
        import json
        from contextlib import nullcontext
        from zipfile import BadZipFile
        from backend.ops.lock import OpsOperationLock
        from path_manager import PathManager
        from tools.assistant_image_maintenance import maintain_assistant_images
        from update_tools.application_build import PROGRAM_STATE_DIR
        if (args.storage_ledger or args.obsolete_derived or args.apply_obsolete or args.apply_hardlinks
                or args.apply_archives or args.apply_pages or args.restore_pages
                or args.pages_session is not None or args.finalize_pages_session is not None):
            parser.error("assistant image maintenance must be run separately")
        if (args.restore_assistant_images and not args.apply) or (args.apply and not args.backup):
            parser.error("offline assistant image writes need --apply and --backup NAME.zip")
        try:
            paths = PathManager(project_root=project_root)
            data_root = args.data_root.resolve() if args.data_root else paths.data_root.resolve()
            ops_state_dir = args.ops_state_dir
            write_lock = nullcontext()
            if data_root == paths.data_root.resolve():
                ops_state_dir = ops_state_dir or paths.ops_state_dir
                if args.apply:
                    write_lock = OpsOperationLock(project_root / PROGRAM_STATE_DIR, timeout_seconds=0).acquire()
            with write_lock:
                result = maintain_assistant_images(data_root, apply=args.apply, restore=args.restore_assistant_images,
                                                   backup_name=args.backup, ops_state_dir=ops_state_dir)
        except (OSError, ValueError, RuntimeError, BadZipFile, KeyError, TypeError) as exc:
            result = {"status": "failed", "error_type": type(exc).__name__,
                      "recovery": "保留备份，核对原因后使用同一份有效 ZIP 重试或恢复。"}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] != "failed" else 1
    if args.storage_ledger:
        import json
        try:
            result = initialize_file_statistics(data_root, apply=args.apply)
        except Exception as exc:
            result = {"status": "failed", "error_type": type(exc).__name__,
                      "original_files_and_core_databases": "unchanged",
                      "recovery": "保留台账备份与未完成标记；修复原因后重新预演或初始化。"}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] != "failed" else 1
    if args.finalize_pages_session is not None:
        import json
        result = finalize_archived_pages(
            data_root, args.finalize_pages_session,
            ops_state_dir=args.ops_state_dir or data_root / "runtime_state" / "ops",
            apply=args.apply)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.obsolete_derived or args.pages_session is not None:
        import json
        result = (obsolete_derived_files(data_root, apply=args.apply_obsolete) if args.obsolete_derived
                  else _pages_command(args, data_root))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    dedupe_actions = build_dedupe_actions(data_root)
    archive_actions = build_archive_actions(data_root)
    _print_actions(dedupe_actions, archive_actions)

    if not args.apply_hardlinks and not args.apply_archives:
        print("Dry run only. Re-run with --apply-hardlinks or --apply-archives to make changes.")
        return 0

    if args.apply_hardlinks:
        for action in dedupe_actions:
            apply_hardlink(action, data_root=data_root)
        print(f"Applied hardlink actions: {len(dedupe_actions)}")

    if args.apply_archives:
        for action in archive_actions:
            apply_archive(action, data_root=data_root)
        print(f"Created archives: {len(archive_actions)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
