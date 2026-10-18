"""Explicit 60-day answer-page maintenance; originals stay recoverable in backup.

No background archive job is enabled. The maintenance tool previews by default.
Grading preparation restores the exact original bytes before any model request.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

from PIL import Image

from backend.files.data_transfer_service import ensure_controlled_path
from backend.files.session_cleanup import session_lifecycle_guard, _resolve_stored_candidate
from backend.repositories.access import as_grading_repositories
from contextlib import closing
from backend.files.session_originals import (
    _candidates, _session_last_activity, originals_blocked_reason, originals_state,
)
from backend.ops.incremental import backup_manifest, backup_member_infos
from backend.ops.lock import OpsOperationLock
from backend.ops.journal import OpsOperationJournal


def archive_receipt_path(root: Path, session_id: int) -> Path:
    path = Path(root) / "exams" / f"session_{int(session_id)}" / "page_archive_receipt.json"
    ensure_controlled_path(path, root)
    return path


def _load(root: Path, session_id: int) -> dict | None:
    path = archive_receipt_path(root, session_id)
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    if (value.get("version") != 1 or value.get("session_id") != int(session_id)
            or value.get("state") not in {"archiving", "archived", "restoring", "restored"}
            or not isinstance(value.get("files"), list)):
        raise ValueError("答卷页面存档回执损坏，请先恢复原图")
    return value


def _save(root: Path, session_id: int, value: dict) -> None:
    path = archive_receipt_path(root, session_id)
    temporary = path.with_name(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _compressed(path: Path) -> bytes:
    with Image.open(path) as image:
        output = io.BytesIO()
        gray = image.convert("L")
        try:
            gray.save(output, "JPEG", quality=75, optimize=True)
        finally:
            gray.close()
        result = output.getvalue()
        with Image.open(io.BytesIO(result)) as check:
            check.load()
            if check.size != image.size:
                raise ValueError("存档图尺寸变化")
        return result


def _restore_source(root: Path, item: dict) -> tuple[Path, str]:
    archive = Path(root) / "backups" / item["backup"]
    ensure_controlled_path(archive, Path(root) / "backups")
    return archive, item.get("backup_member", "user_data/" + item["path"])


def _verify_original(root: Path, item: dict, output: Path | None = None) -> None:
    fallback = Path(root) / "archives" / "answer_page_originals" / item["path"]
    ensure_controlled_path(fallback, root)
    if fallback.is_file() and _hash(fallback) == item["original_sha256"]:
        if output is not None:
            import shutil
            shutil.copyfile(fallback, output)
        return
    archive, name = _restore_source(root, item)
    digest = hashlib.sha256()
    with zipfile.ZipFile(archive) as saved, saved.open(name) as source:
        destination = output.open("wb") if output is not None else None
        try:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
                if destination is not None:
                    destination.write(chunk)
        finally:
            if destination is not None:
                destination.close()
    if digest.hexdigest() != item["original_sha256"]:
        raise ValueError(f"备份原图内容不一致：{item['path']}")


def preview_page_archive(db, root: Path, session_id: int, workspace, review_service, *,
                         backup_path: Path, now: datetime | None = None) -> dict:
    root = Path(root)
    _impact, blocked, _latest = originals_blocked_reason(db, root, session_id, workspace, review_service)
    last = _session_last_activity(db, session_id)
    if originals_state(root, session_id) in {"clearing", "cleared"}:
        blocked = "原卷已清除或正在清除"
    if last is None or (now or datetime.now()) - last < timedelta(days=60):
        blocked = blocked or "末次批改、复核或扫描相关活动未满 60 天，或时间无法核实"
    prior = _load(root, session_id)
    if prior and prior["state"] != "restored":
        blocked = blocked or "已有页面存档，请先完成恢复或继续该次存档"
    result = {"session_id": int(session_id), "blocked_reason": blocked,
              "time_basis": "last_recorded_session_activity", "last_activity": last.isoformat() if last else None,
              "files": [], "before_bytes": 0, "after_bytes": 0, "backup_bytes": 0}
    if blocked:
        return result
    ensure_controlled_path(backup_path, root / "backups")
    manifest = backup_manifest(backup_path)
    members = backup_member_infos(backup_path)
    candidates, _release, _kept = _candidates(db, root, session_id)
    db = as_grading_repositories(db)
    with closing(db._connect()) as conn:
        referenced = {_resolve_stored_candidate(value, root)
                      for row in conn.execute("SELECT front_image,back_image FROM exam_papers WHERE session_id=?", (int(session_id),))
                      for value in row if value}
    for path, kind in candidates.items():
        if kind != "pages" or path.suffix.lower() not in {".jpg", ".jpeg"}:
            continue
        manifest_path = path.parent / "source_manifest.json"
        standard_page = (path.parent.parent.name == "_pdf_pages" and path.match("page_*.jpg")
                         and not manifest_path.is_symlink() and manifest_path.is_file())
        if path not in referenced and not standard_page:
            continue
        name = "user_data/" + path.relative_to(root.resolve()).as_posix()
        size = path.stat().st_size
        if name not in members or members[name].file_size != size:
            raise ValueError(f"备份未覆盖当前原图：{name}")
        compressed = _compressed(path)
        if len(compressed) >= size:
            continue
        owner = manifest["files"][name]["owner"] if manifest else backup_path.name
        item = {"path": path.relative_to(root.resolve()).as_posix(), "backup": owner,
                "backup_member": manifest["files"][name].get("member", name) if manifest else name,
                "original_sha256": _hash(path), "original_bytes": size,
                "original_mtime_ns": path.stat().st_mtime_ns,
                "archive_sha256": hashlib.sha256(compressed).hexdigest(), "archive_bytes": len(compressed)}
        _verify_original(root, item)
        result["files"].append(item)
        result["before_bytes"] += size
        result["after_bytes"] += len(compressed)
    result["backup_bytes"] = sum((root / "backups" / name).stat().st_size
                                 for name in {item["backup"] for item in result["files"]})
    result["page_bytes_saved"] = result["before_bytes"] - result["after_bytes"]
    return result


def archive_session_pages(db, root: Path, session_id: int, workspace, review_service, *,
                          backup_path: Path, ops_state_dir: Path, apply: bool = False,
                          now: datetime | None = None) -> dict:
    root = Path(root)
    if not apply:
        with session_lifecycle_guard(session_id):
            return preview_page_archive(db, root, session_id, workspace, review_service,
                                        backup_path=backup_path, now=now)
    with session_lifecycle_guard(session_id), OpsOperationLock(ops_state_dir).acquire():
        if OpsOperationJournal(ops_state_dir).pending_exists():
            raise ValueError("有待执行的恢复或更新，暂时不能压缩页面")
        plan = preview_page_archive(db, root, session_id, workspace, review_service,
                                    backup_path=backup_path, now=now)
        if not apply or plan["blocked_reason"]:
            return plan
        receipt = {"version": 1, "session_id": int(session_id), "state": "archiving",
                   "time_basis": plan["time_basis"], "last_activity": plan["last_activity"],
                   "created_at": datetime.now().isoformat(), "files": plan["files"]}
        _save(root, session_id, receipt)
        for item in receipt["files"]:
            path = root / item["path"]
            ensure_controlled_path(path, root)
            temporary = path.with_name(f".{uuid4().hex}.tmp")
            try:
                compressed = _compressed(path)
                if hashlib.sha256(compressed).hexdigest() != item["archive_sha256"] or _hash(path) != item["original_sha256"]:
                    raise ValueError("页面在预览后发生变化，保留存档回执与原图备份")
                temporary.write_bytes(compressed)
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        receipt["state"] = "archived"
        _save(root, session_id, receipt)
        return {**plan, "state": "archived"}


def restore_archived_pages(root: Path, session_id: int) -> int:
    """Restore exact bytes, including after an interrupted archive or restore."""
    root = Path(root)
    with session_lifecycle_guard(session_id):
        receipt = _load(root, session_id)
        if receipt is None or receipt["state"] == "restored":
            return 0
        # Verify every original before changing the first page.
        for item in receipt["files"]:
            path = root / item["path"]
            ensure_controlled_path(path, root)
            if _hash(path) not in {item["original_sha256"], item["archive_sha256"]}:
                raise ValueError("页面已被替换，停止存档恢复")
            _verify_original(root, item)
        receipt["state"] = "restoring"
        _save(root, session_id, receipt)
        restored = 0
        for item in receipt["files"]:
            path = root / item["path"]
            if _hash(path) == item["original_sha256"]:
                if item.get("original_mtime_ns") is not None:
                    os.utime(path, ns=(item["original_mtime_ns"], item["original_mtime_ns"]))
                continue
            temporary = path.with_name(f".{uuid4().hex}.tmp")
            try:
                _verify_original(root, item, temporary)
                os.replace(temporary, path)
                if item.get("original_mtime_ns") is not None:
                    os.utime(path, ns=(item["original_mtime_ns"], item["original_mtime_ns"]))
                restored += 1
            finally:
                temporary.unlink(missing_ok=True)
        receipt["state"] = "restored"
        _save(root, session_id, receipt)
        return restored
