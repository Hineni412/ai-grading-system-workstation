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
from typing import Any
from uuid import uuid4

from PIL import Image

from backend.file_access import ControlledFileForbidden, stored_file_location
from backend.files.data_transfer_service import ensure_controlled_path
from backend.files.session_cleanup import session_lifecycle_guard, _resolve_stored_candidate
from backend.repositories.access import as_grading_repositories
from contextlib import closing
from backend.files.session_originals import (
    _candidates, _session_last_activity, originals_blocked_reason, originals_state,
)
from backend.ops.incremental import backup_manifest, backup_member_infos, materialized_backup
from backend.ops.lock import OpsOperationLock
from backend.ops.journal import OpsOperationJournal


def archive_receipt_path(root: Path, session_id: int) -> Path:
    path = Path(root) / "exams" / f"session_{int(session_id)}" / "page_archive_receipt.json"
    ensure_controlled_path(path, root)
    return path


_V1_STATES = {"archiving", "archived", "restoring", "restored"}
_V2_STATES = {"prepared", "applying", "archived", "restoring", "restored"}
_ARCHIVE_SUFFIX = ".archive.jpg"
_CANDIDATE_DIR = ("cache", "page_archive")
JPEG_PAGE_OPTIONS = {"quality": 88, "subsampling": 0, "optimize": True}


def _load(root: Path, session_id: int) -> dict | None:
    path = archive_receipt_path(root, session_id)
    if not path.exists():
        return None
    value = json.loads(path.read_text(encoding="utf-8"))
    states = {1: _V1_STATES, 2: _V2_STATES}.get(value.get("version"))
    if (states is None or value.get("session_id") != int(session_id)
            or value.get("state") not in states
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
    from backend.files.storage_ledger import track_storage_paths
    if not apply:
        with session_lifecycle_guard(session_id):
            return preview_page_archive(db, root, session_id, workspace, review_service,
                                        backup_path=backup_path, now=now)
    with session_lifecycle_guard(session_id), OpsOperationLock(ops_state_dir).acquire(), track_storage_paths(
        root, root / "exams" / f"session_{session_id}", root / "cache" / "page_archive" / f"session_{session_id}",
    ):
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
    from backend.files.storage_ledger import track_storage_paths
    with session_lifecycle_guard(session_id):
        receipt = _load(root, session_id)
        if receipt is None or receipt["state"] == "restored":
            return 0
        with track_storage_paths(
            root, root / 'exams' / f'session_{session_id}', root / 'cache' / 'page_archive' / f'session_{session_id}',
        ):
            if receipt.get("version") == 2:
                return _restore_v2_pages(root.resolve(), session_id, receipt)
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


# --- Reviewed color compression (receipt version 2) ---------------------------
#
# ``path`` in each item keeps naming the logical PNG the databases and backups
# already know. ``archive_path`` is the physical JPEG the business directory
# keeps after apply. Stored database values never change; readers resolve the
# logical path to whichever representation currently exists.


def _page_parts(path_value: object, resolved_root: Path) -> tuple[Path | None, str | None]:
    """Map a stored path value to its intended location inside ``resolved_root``.

    Pure normalization via the existing controlled-path rules: no existence
    or filename fallback. ``user_data/``/``data/`` prefixed input normalizes
    against the data root; plain relative input may only resolve beneath it.
    """
    text = str(path_value or "").strip()
    if not text:
        return None, None
    for root in (resolved_root.parent, resolved_root):
        try:
            resolved = stored_file_location(
                text, root=root, data_root=resolved_root,
            ).resolve(strict=False)
            return resolved, resolved.relative_to(resolved_root).as_posix()
        except (OSError, ValueError, ControlledFileForbidden):
            continue
    return None, None


def _receipt_session_id(relative: str) -> int | None:
    parts = relative.split("/")
    if len(parts) < 3 or parts[0] != "exams" or not parts[1].startswith("session_"):
        return None
    try:
        return int(parts[1][len("session_"):])
    except ValueError:
        return None


def _v2_archive_target(resolved_root: Path, relative: str | None, *,
                       physical_only: bool = False) -> Path | None:
    if not relative:
        return None
    session_id = _receipt_session_id(relative)
    if session_id is None:
        return None
    receipt = _load(resolved_root, session_id)
    if receipt is None or receipt.get("version") != 2 or receipt["state"] == "restored":
        return None
    for item in receipt["files"]:
        archive_rel = item.get("archive_path")
        matches = item.get("archive_path") == relative if physical_only else item.get("path") == relative
        if not matches or not archive_rel:
            continue
        archive = resolved_root / archive_rel
        ensure_controlled_path(archive, resolved_root)
        if physical_only or item.get("applied") or archive.is_file():
            return archive
        return None
    return None


def resolve_original_page_path(data_root: Path, path_value: object) -> Path:
    """Resolve the stored location of the original without reading an archive alias."""
    logical, _relative = _page_parts(path_value, Path(data_root).resolve())
    return logical if logical is not None else Path(str(path_value or ""))


def resolve_archived_page_path(data_root: Path, path_value: object) -> Path:
    """Resolve a stored page path to the bytes currently kept for it.

    The original file always wins; only when it is absent does the V2
    receipt map the logical path to its compressed archive image.
    """
    resolved_root = Path(data_root).resolve()
    logical, relative = _page_parts(path_value, resolved_root)
    if logical is not None and logical.is_file():
        return logical
    alias = _v2_archive_target(resolved_root, relative)
    if alias is not None:
        return alias
    if logical is not None:
        return logical
    return Path(str(path_value or ""))


def archived_page_path(data_root: Path, path_value: object) -> Path | None:
    """The compressed JPEG this logical path now reads as, or ``None``.

    An already-physical archive path still resolves through receipt metadata,
    so readers never depend on the ``.archive.jpg`` naming convention.
    """
    resolved_root = Path(data_root).resolve()
    logical, relative = _page_parts(path_value, resolved_root)
    if logical is not None and logical.is_file():
        return _v2_archive_target(resolved_root, relative, physical_only=True)
    return _v2_archive_target(resolved_root, relative)


def _archive_source_revision(db: Any, session_id: int, *,
                             data_root: Path) -> str:
    return page_archive_inventory(db, session_id, data_root=data_root)[0]


def page_archive_inventory(db: Any, session_id: int, *, data_root: Path) -> tuple[str, int]:
    """Deterministic version over the page-image inputs only.

    Score edits do not alter page files, so they never stale a prepared or
    partially applied archive. The version covers the authoritative page
    identity, binding, import-page revision and original file metadata;
    once an item is applied its saved original metadata keeps it stable.
    """
    resolved_root = Path(data_root).resolve()
    refs = _authoritative_pages(db, resolved_root, session_id)
    receipt = _load(resolved_root, session_id)
    applied = {
        item.get("path"): item
        for item in (receipt or {}).get("files", [])
        if receipt and receipt.get("version") == 2 and item.get("applied")
    }
    rows = []
    png_bytes = 0
    for ref in refs:
        path = ref["path"]
        if path.is_file() and path.suffix.lower() == ".png":
            info = path.stat()
            png_bytes += info.st_size
            meta = (info.st_size, info.st_mtime_ns)
        elif ref["rel"] in applied:
            saved = applied[ref["rel"]]
            meta = (saved.get("original_bytes"), saved.get("original_mtime_ns"))
        else:
            meta = (None, None)
        rows.append((
            ref["page_source"], ref["page_id"], ref["student_id"], ref["side"],
            ref["rel"], ref.get("import_revision", 0), *meta,
        ))
    revision = hashlib.sha256(json.dumps(
        rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
    return revision, png_bytes


def _authoritative_pages(db: Any, resolved_root: Path, session_id: int) -> list[dict]:
    """Bound front/back page references from both authoritative page stores."""
    db = as_grading_repositories(db)
    refs: list[dict] = []
    with closing(db._connect()) as conn:
        papers = conn.execute(
            "SELECT id,student_id,front_image,back_image FROM exam_papers"
            " WHERE session_id=? ORDER BY id",
            (int(session_id),),
        ).fetchall()
        import_pages = conn.execute(
            "SELECT id,student_id,image_path,width,height,revision"
            " FROM import_answer_pages WHERE session_id=? ORDER BY id",
            (int(session_id),),
        ).fetchall()
    for paper_id, student_id, front, back in papers:
        if student_id is None:
            continue
        for side, value in (("front", front), ("back", back)):
            logical, relative = _page_parts(value, resolved_root)
            if logical is None or relative is None:
                continue
            refs.append({
                "page_source": "exam_papers", "page_id": int(paper_id),
                "student_id": int(student_id) if student_id is not None else None,
                "side": side, "rel": relative, "path": logical,
            })
    for page_id, student_id, image_path, _width, _height, _revision in import_pages:
        if student_id is None:
            continue
        logical, relative = _page_parts(image_path, resolved_root)
        if logical is None or relative is None:
            continue
        refs.append({
            "page_source": "import_answer_pages", "page_id": int(page_id),
            "student_id": int(student_id), "side": None,
            "rel": relative, "path": logical, "import_revision": int(_revision or 0),
        })
    return refs


def _candidate_dir(resolved_root: Path, session_id: int) -> Path:
    directory = resolved_root.joinpath(*_CANDIDATE_DIR, f"session_{int(session_id)}")
    ensure_controlled_path(directory, resolved_root)
    return directory


def _compressed_color(path: Path) -> bytes:
    """Color JPEG 88 4:4:4 at original pixel size; ICC/DPI tags carried over."""
    with Image.open(path) as image:
        image.load()
        rgb = image if image.mode == "RGB" else image.convert("RGB")
        output = io.BytesIO()
        options: dict[str, Any] = dict(JPEG_PAGE_OPTIONS)
        for key in ("icc_profile", "dpi"):
            if image.info.get(key):
                options[key] = image.info[key]
        try:
            rgb.save(output, "JPEG", **options)
        finally:
            if rgb is not image:
                rgb.close()
        result = output.getvalue()
        with Image.open(io.BytesIO(result)) as check:
            check.load()
            if check.size != image.size or check.mode != "RGB":
                raise ValueError("存档图尺寸或色彩模式变化")
        return result


def _archive_target_name(item: dict, resolved_root: Path) -> str:
    """``<stem>.archive.jpg`` beside the logical page; never claims a foreign file."""
    base = item["rel"].rsplit(".", 1)[0]
    for index in range(1, 100):
        name = base + (_ARCHIVE_SUFFIX if index == 1 else f".archive-{index}.jpg")
        if not (resolved_root / name).exists():
            return name
    raise ValueError("无法为存档图找到安全文件名")


def _write_candidate(resolved_root: Path, session_id: int,
                     archive_sha256: str, payload: bytes) -> str:
    directory = _candidate_dir(resolved_root, session_id)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{archive_sha256[:16]}.jpg"
    if not path.is_file():
        temporary = path.with_name(f".{uuid4().hex}.tmp")
        try:
            temporary.write_bytes(payload)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return path.relative_to(resolved_root).as_posix()


def _prepare_items(db: Any, resolved_root: Path, session_id: int, *,
                   backup_path: Path) -> list[dict]:
    """Unique bound PNG pages verified and staged against the chosen backup."""
    seen: dict[str, dict] = {}
    ordered: list[dict] = []
    for ref in _authoritative_pages(db, resolved_root, session_id):
        path = ref["path"]
        if not path.is_file() or path.suffix.lower() != ".png":
            continue
        if ref["rel"] in seen:
            continue
        seen[ref["rel"]] = ref
        ordered.append(ref)
    if not ordered:
        return []
    manifest = backup_manifest(backup_path)
    members = backup_member_infos(backup_path)
    encoded: dict[str, dict] = {}
    items: list[dict] = []
    with materialized_backup(backup_path, backups_dir=resolved_root / "backups") as complete:
        with zipfile.ZipFile(complete) as archive:
            for ref in ordered:
                rel = ref["rel"]
                path = ref["path"]
                size = path.stat().st_size
                sha = _hash(path)
                reuse = encoded.get(sha)
                if reuse is None:
                    name = "user_data/" + rel
                    member = members.get(name)
                    if member is None or member.file_size != size:
                        raise ValueError(f"备份未覆盖当前原图：{name}")
                    with archive.open(name) as source:
                        if _digest_stream(source) != sha:
                            raise ValueError(f"备份原图内容不一致：{rel}")
                    compressed = _compressed_color(path)
                    if len(compressed) >= size:
                        encoded[sha] = {"skipped": True}
                        continue
                    archive_sha = hashlib.sha256(compressed).hexdigest()
                    reuse = {
                        "skipped": False,
                        "archive_sha256": archive_sha,
                        "archive_bytes": len(compressed),
                        "candidate": _write_candidate(
                            resolved_root, session_id, archive_sha, compressed),
                        "backup": manifest["files"][name]["owner"] if manifest else backup_path.name,
                        "backup_member": manifest["files"][name].get("member", name) if manifest else name,
                        "archive_path": _archive_target_name(ref, resolved_root),
                    }
                    encoded[sha] = reuse
                if reuse["skipped"]:
                    continue
                items.append({
                    "path": rel, "archive_path": reuse["archive_path"],
                    "page_source": ref["page_source"], "page_id": ref["page_id"],
                    "student_id": ref["student_id"], "side": ref["side"],
                    "original_sha256": sha, "original_bytes": size,
                    "original_mtime_ns": path.stat().st_mtime_ns,
                    "archive_sha256": reuse["archive_sha256"],
                    "archive_bytes": reuse["archive_bytes"],
                    "candidate": reuse["candidate"],
                    "backup": reuse["backup"], "backup_member": reuse["backup_member"],
                    "shared_key": sha, "applied": False, "released": False,
                })
    return items


def _digest_stream(source) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _drop_candidates(resolved_root: Path, receipt: dict, session_id: int) -> None:
    directory = _candidate_dir(resolved_root, session_id)
    for item in receipt["files"]:
        candidate = item.get("candidate")
        if not candidate:
            continue
        path = resolved_root / candidate
        try:
            ensure_controlled_path(path, resolved_root)
            if path.is_file() and path.parent == directory.resolve():
                path.unlink()
        except OSError:
            continue
    try:
        directory.rmdir()
    except OSError:
        pass


def _preview_result(resolved_root: Path, session_id: int, receipt: dict) -> dict:
    files = []
    for index, item in enumerate(receipt["files"]):
        files.append({
            "index": index, "page_source": item["page_source"],
            "page_id": item["page_id"], "side": item["side"],
            "original_bytes": item["original_bytes"],
            "archive_bytes": item["archive_bytes"],
            "original_url": f"/api/sessions/{int(session_id)}/originals/archive/preview/{index}?original=true",
            "preview_url": f"/api/sessions/{int(session_id)}/originals/archive/preview/{index}?original=false",
        })
    source_bytes = sum(item["original_bytes"] for item in receipt["files"])
    archive_bytes = sum(
        {item["archive_path"]: item["archive_bytes"] for item in receipt["files"]}.values())
    return {"state": receipt["state"], "revision": receipt["source_revision"],
            "session_id": int(session_id), "backup": receipt.get("backup"),
            "page_count": len(files), "source_bytes": source_bytes,
            "archive_bytes": archive_bytes, "saved_bytes": source_bytes - archive_bytes,
            "files": files}


def prepare_reviewed_page_archive(db: Any, root: Path, session_id: int,
                                  workspace: Any, review_service: Any, *,
                                  backup_path: Path) -> dict:
    """Encode color candidates once; nothing touches live pages or databases."""
    resolved_root = Path(root).resolve()
    from backend.files.storage_ledger import track_storage_paths
    with session_lifecycle_guard(session_id), track_storage_paths(
        resolved_root, resolved_root / "exams" / f"session_{session_id}", resolved_root / "cache" / "page_archive" / f"session_{session_id}",
    ):
        _impact, blocked, _latest = originals_blocked_reason(
            db, resolved_root, session_id, workspace, review_service)
        if originals_state(resolved_root, session_id) in {"clearing", "cleared"}:
            blocked = "原卷已清除或正在清除"
        revision = _archive_source_revision(db, session_id, data_root=resolved_root)
        prior = _load(resolved_root, session_id)
        if prior is not None and prior["state"] != "restored":
            if prior.get("version") == 2 and prior["state"] == "prepared":
                if prior.get("source_revision") == revision and all(
                        item.get("candidate")
                        and (resolved_root / item["candidate"]).is_file()
                        for item in prior["files"]):
                    return _preview_result(resolved_root, session_id, prior)
            else:
                blocked = blocked or "已有页面存档，请先完成恢复或继续该次存档"
        if blocked:
            return {"state": "blocked", "blocked_reason": blocked,
                    "revision": revision, "session_id": int(session_id),
                    "backup": None, "page_count": 0, "source_bytes": 0,
                    "archive_bytes": 0, "saved_bytes": 0, "files": []}
        ensure_controlled_path(backup_path, resolved_root / "backups")
        items = _prepare_items(db, resolved_root, session_id, backup_path=backup_path)
        if not items:
            return {"state": "blocked", "blocked_reason": "本场没有可压缩的学生答卷PNG页面",
                    "revision": revision, "session_id": int(session_id),
                    "backup": None, "page_count": 0, "source_bytes": 0,
                    "archive_bytes": 0, "saved_bytes": 0, "files": []}
        # A stale prepared batch is replaced; candidates reused by the new
        # batch are never dropped. Old private files go only after the new
        # receipt is saved.
        stale_candidates: list[dict] = []
        if prior is not None and prior.get("version") == 2:
            keep = {item["candidate"] for item in items}
            stale_candidates = [
                item for item in prior["files"]
                if item.get("candidate") and item["candidate"] not in keep
            ]
        receipt = {"version": 2, "session_id": int(session_id), "state": "prepared",
                   "source_revision": revision, "backup": backup_path.name,
                   "created_at": datetime.now().isoformat(), "files": items}
        _save(resolved_root, session_id, receipt)
        if stale_candidates:
            _drop_candidates(
                resolved_root, {"files": stale_candidates}, session_id)
        return _preview_result(resolved_root, session_id, receipt)


def _publish_archive_page(resolved_root: Path, item: dict) -> None:
    """Atomically publish the prepared candidate at its archive location."""
    archive = resolved_root / item["archive_path"]
    ensure_controlled_path(archive, resolved_root)
    if archive.is_file():
        return
    candidate = resolved_root / item["candidate"]
    ensure_controlled_path(candidate, resolved_root)
    if not candidate.is_file():
        raise ValueError(f"压缩候选已失效，请重新生成预览：{item['path']}")
    temporary = archive.with_name(f".{uuid4().hex}.tmp")
    try:
        with candidate.open("rb") as source, temporary.open("wb") as target:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                target.write(chunk)
        os.replace(temporary, archive)
    finally:
        temporary.unlink(missing_ok=True)


def apply_reviewed_page_archive(db: Any, root: Path, session_id: int,
                                workspace: Any, review_service: Any, *,
                                expected_revision: str) -> dict:
    """Publish prepared JPEGs page by page, then release each original PNG."""
    resolved_root = Path(root).resolve()
    from backend.files.storage_ledger import track_storage_paths
    with session_lifecycle_guard(session_id), track_storage_paths(
        resolved_root, resolved_root / "exams" / f"session_{session_id}", resolved_root / "cache" / "page_archive" / f"session_{session_id}",
    ):
        receipt = _load(resolved_root, session_id)
        if receipt is None or receipt.get("version") != 2:
            raise ValueError("没有已准备的页面压缩预览，请先生成压缩预览")
        if receipt["state"] == "archived":
            return {"state": "archived", "processed_pages": 0, "remaining_pages": 0,
                    "session_id": int(session_id), "saved_bytes": 0}
        if receipt["state"] == "restored":
            raise ValueError("存档已恢复，请重新生成压缩预览")
        if receipt["state"] == "restoring":
            raise ValueError("存档正在恢复原图，请等待完成后刷新")
        revision = _archive_source_revision(db, session_id, data_root=resolved_root)
        if str(expected_revision) != revision or receipt["source_revision"] != revision:
            raise ValueError("考试数据已变化，请重新生成压缩预览")
        _impact, blocked, _latest = originals_blocked_reason(
            db, resolved_root, session_id, workspace, review_service)
        if originals_state(resolved_root, session_id) in {"clearing", "cleared"}:
            blocked = "原卷已清除或正在清除"
        if blocked:
            raise ValueError(blocked)
        fallback = resolved_root / "archives" / "answer_page_originals"
        for item in receipt["files"]:
            if item.get("released"):
                continue
            archive = resolved_root / "backups" / item["backup"]
            ensure_controlled_path(archive, resolved_root / "backups")
            ensure_controlled_path(fallback / item["path"], resolved_root)
            if not archive.is_file() and not (fallback / item["path"]).is_file():
                raise ValueError(f"原图备份缺失，已停止压缩：{item['backup']}")
        receipt["state"] = "applying"
        _save(resolved_root, session_id, receipt)
        processed = remaining = 0
        for item in receipt["files"]:
            logical = resolved_root / item["path"]
            ensure_controlled_path(logical, resolved_root)
            if not item.get("released"):
                if not item.get("applied"):
                    _publish_archive_page(resolved_root, item)
                    item["applied"] = True
                    _save(resolved_root, session_id, receipt)
                    processed += 1
                if logical.is_file():
                    try:
                        logical.unlink()
                    except OSError:
                        remaining += 1
                        continue
                item["released"] = True
                _save(resolved_root, session_id, receipt)
        if all(item.get("released") for item in receipt["files"]):
            _drop_candidates(resolved_root, receipt, session_id)
            receipt["state"] = "archived"
            _save(resolved_root, session_id, receipt)
            saved = _session_saved_bytes(receipt)
        else:
            saved = 0
        return {"state": receipt["state"], "processed_pages": processed,
                "remaining_pages": remaining, "session_id": int(session_id),
                "saved_bytes": saved}


def _session_saved_bytes(receipt: dict) -> int:
    """Page-directory bytes freed: source PNGs minus unique archive JPEGs."""
    source = sum(item["original_bytes"] for item in receipt["files"])
    archive = sum(
        {item["archive_path"]: item["archive_bytes"]
         for item in receipt["files"]}.values())
    return source - archive


def _restore_v2_pages(resolved_root: Path, session_id: int, receipt: dict) -> int:
    if receipt["state"] == "prepared":
        _drop_candidates(resolved_root, receipt, session_id)
        receipt["state"] = "restored"
        _save(resolved_root, session_id, receipt)
        return 0
    # Stage every verified original to its own registered temporary file
    # before the first logical page changes; each backup byte is read once.
    staged: list[tuple[dict, Path, Path]] = []
    try:
        for item in receipt["files"]:
            logical = resolved_root / item["path"]
            ensure_controlled_path(logical, resolved_root)
            if logical.is_file():
                if _hash(logical) != item["original_sha256"]:
                    raise ValueError("页面已被替换，停止存档恢复")
            else:
                temporary = logical.with_name(f".{uuid4().hex}.tmp")
                staged.append((item, temporary, logical))
                _verify_original(resolved_root, item, temporary)
        receipt["state"] = "restoring"
        _save(resolved_root, session_id, receipt)
        restored = 0
        for item, temporary, logical in staged:
            os.replace(temporary, logical)
            restored += 1
    finally:
        for _item, temporary, _logical in staged:
            temporary.unlink(missing_ok=True)
    # mtimes are written once, after the staged publishes settled.
    for item in receipt["files"]:
        logical = resolved_root / item["path"]
        if logical.is_file() and item.get("original_mtime_ns") is not None:
            os.utime(logical, ns=(item["original_mtime_ns"], item["original_mtime_ns"]))
    # Originals are back before any shared compressed image is removed.
    for archive_rel in {item["archive_path"] for item in receipt["files"]}:
        archive = resolved_root / archive_rel
        try:
            ensure_controlled_path(archive, resolved_root)
            archive.unlink(missing_ok=True)
        except OSError:
            continue
    _drop_candidates(resolved_root, receipt, session_id)
    receipt["state"] = "restored"
    _save(resolved_root, session_id, receipt)
    return restored


def page_archive_revision(db: Any, session_id: int, *,
                          data_root: Path) -> str:
    return _archive_source_revision(db, session_id, data_root=data_root)


def archivable_png_bytes(db: Any, data_root: Path, session_id: int) -> int:
    resolved_root = Path(data_root).resolve()
    return sum(
        ref["path"].stat().st_size
        for ref in _authoritative_pages(db, resolved_root, session_id)
        if ref["path"].is_file() and ref["path"].suffix.lower() == ".png"
    )


def prepared_page_file(data_root: Path, session_id: int, index: int, *,
                       original: bool) -> Path | None:
    """Preview source for one prepared item: original PNG or staged candidate."""
    resolved_root = Path(data_root).resolve()
    receipt = _load(resolved_root, session_id)
    if (receipt is None or receipt.get("version") != 2
            or receipt["state"] not in {"prepared", "applying"}
            or not 0 <= int(index) < len(receipt["files"])):
        return None
    item = receipt["files"][int(index)]
    relative = item["path"] if original else item.get("candidate")
    if not relative:
        return None
    path = resolved_root / relative
    ensure_controlled_path(path, resolved_root)
    return path if path.is_file() else None


def page_archive_status(data_root: Path, session_id: int) -> dict:
    """Current archive state for the originals snapshot; never prepares work."""
    resolved_root = Path(data_root).resolve()
    try:
        receipt = _load(resolved_root, session_id)
    except (OSError, ValueError, json.JSONDecodeError):
        return {"state": "unreadable", "can_restore": False}
    if receipt is None:
        return {"state": "none", "can_restore": False}
    state = receipt["state"]
    result = {"state": state, "version": receipt.get("version"),
              "can_restore": state in {"prepared", "applying", "archived", "restoring"},
              "backup": receipt.get("backup"),
              "source_revision": receipt.get("source_revision")}
    if state == "prepared" and receipt.get("version") == 2:
        result.update(_preview_result(resolved_root, session_id, receipt))
        result["state"] = state
        result["version"] = 2
        result["can_restore"] = True
    elif state == "applying" and receipt.get("version") == 2:
        result["page_count"] = len(receipt["files"])
        result["processed_pages"] = sum(
            1 for item in receipt["files"] if item.get("released"))
        result["backup"] = receipt.get("backup")
    elif state == "restoring" and receipt.get("version") == 2:
        result["page_count"] = len(receipt["files"])
        result["processed_pages"] = sum(
            1 for item in receipt["files"]
            if (resolved_root / item["path"]).is_file())
        result["backup"] = receipt.get("backup")
    elif state == "archived" and receipt.get("version") == 2:
        result["page_count"] = len(receipt["files"])
        result["saved_bytes"] = _session_saved_bytes(receipt)
    return result
