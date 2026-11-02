"""File-level incremental restore points used by the existing Ops workflow.

Databases remain complete SQLite snapshots. A manifest points unchanged files
directly at their owning ZIP, so restoration never depends on a recursive chain.
Safety/rollback ZIPs and older full ZIPs remain self-contained.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from datetime import datetime
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath

from backend.files.data_transfer_service import ExportEntry, ensure_controlled_path, write_export_zip

MANIFEST = "backup_manifest.json"
_NAME = re.compile(r"backup_\d{8}_\d{6}_[a-z_]+(?:_[0-9a-f]{8})?\.zip")


class BackupDependencyError(ValueError):
    pass


def backup_manifest(path: Path) -> dict | None:
    with zipfile.ZipFile(path) as archive:
        if MANIFEST not in archive.namelist():
            return None
        if archive.getinfo(MANIFEST).file_size > 16 * 1024 * 1024:
            raise BackupDependencyError("备份清单过大")
        value = json.loads(archive.read(MANIFEST))
    if not isinstance(value, dict) or value.get("version") != 1 or not isinstance(value.get("files"), dict):
        raise BackupDependencyError("备份清单格式不受支持")
    for name, entry in value["files"].items():
        parts = PurePosixPath(name).parts
        if (not parts or parts[0] not in {"user_data", "config", "logs"}
                or ".." in parts or "\\" in name or ":" in name
                or not isinstance(entry, dict)
                or _NAME.fullmatch(str(entry.get("owner", ""))) is None
                or not isinstance(entry.get("size"), int) or entry["size"] < 0
                or re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", ""))) is None):
            raise BackupDependencyError("备份清单含无效成员")
    return value


def _digest(stream) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def _original_dependency(item: dict, backups_dir: Path):
    name = "user_data/archives/answer_page_originals/" + item["path"]
    fallback = Path(backups_dir).parent / "archives" / "answer_page_originals" / item["path"]
    ensure_controlled_path(fallback, Path(backups_dir).parent)
    if fallback.is_file():
        with fallback.open("rb") as source:
            if _digest(source) == item["original_sha256"]:
                return name, {"size": fallback.stat().st_size, "sha256": item["original_sha256"]}, fallback
    owner = str(item["backup"])
    if _NAME.fullmatch(owner) is None:
        raise BackupDependencyError("答卷原图备份名称无效")
    path = Path(backups_dir) / owner
    ensure_controlled_path(path, backups_dir)
    member = item.get("backup_member", "user_data/" + item["path"])
    with zipfile.ZipFile(path) as archive:
        info = archive.getinfo(member)
    if item.get("original_bytes", info.file_size) != info.file_size:
        raise BackupDependencyError("答卷原图备份大小不一致")
    return name, {"owner": owner, "member": member, "size": info.file_size,
                  "sha256": item["original_sha256"]}, None


def _archive_receipts(archive):
    for name in archive.namelist():
        if re.fullmatch(r"user_data/exams/session_\d+/page_archive_receipt.json", name):
            receipt = json.loads(archive.read(name))
            if receipt.get("state") != "restored":
                yield name, receipt["files"]


def _receipt_page_names(item: dict) -> set[str]:
    """Physical members this receipt entry can appear as in an export."""
    names = {"user_data/" + item["path"]}
    if item.get("archive_path"):
        names.add("user_data/" + item["archive_path"])
    return names


def prepare_page_archive_entries(entries, staging_root: Path):
    """Keep receipts only for pages actually included in this export."""
    names = {entry.arc_name for entry in entries}
    result = []
    for entry in entries:
        if Path(entry.source_path).name == "page_archive_receipt.json":
            receipt = json.loads(Path(entry.source_path).read_text(encoding="utf-8"))
            selected = [item for item in receipt["files"] if _receipt_page_names(item) & names]
            if not selected:
                continue
            if selected != receipt["files"]:
                receipt["files"] = selected
                source = Path(staging_root) / entry.arc_name
                source.parent.mkdir(parents=True, exist_ok=True)
                from backend.files.storage_ledger import track_storage_files
                with track_storage_files(source):
                    source.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
                entry = ExportEntry(source, entry.arc_name, source.stat().st_size, staging_root)
        result.append(entry)
    return result


def write_complete_backup(entries, destination: Path, *, backups_dir: Path) -> Path:
    """Use the same original dependency expansion for safety and transfer ZIPs."""
    from contextlib import ExitStack as _StorageExitStack
    from pathlib import Path as _StoragePath
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(destination), _StorageExitStack() as _storage_lifecycle_118:
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".complete-") as raw:
            _storage_lifecycle_118.enter_context(track_storage_files(_StoragePath(raw)))
            source = Path(raw) / "source.zip"
            write_export_zip(entries, source)
            with materialized_backup(source, backups_dir=backups_dir) as complete:
                shutil.copyfile(complete, destination)
    return destination


def write_incremental_backup(entries, destination: Path, *, filename: str, backups_dir: Path) -> dict:
    previous = None
    for candidate in sorted(Path(backups_dir).glob("backup_*.zip"), reverse=True):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        try:
            previous = backup_manifest(candidate)
            if previous is not None:
                # Missing owners must not be propagated to another restore point.
                for owner in {item["owner"] for item in previous["files"].values()}:
                    ensure_controlled_path(Path(backups_dir) / owner, Path(backups_dir))
                    if not (Path(backups_dir) / owner).is_file():
                        raise BackupDependencyError(f"缺少备份依赖：{owner}")
                break
        except (OSError, ValueError, zipfile.BadZipFile):
            previous = None
    old = (previous or {}).get("files", {})
    contents = {(item["size"], item["sha256"]): (item["owner"], item.get("member", name))
                for name, item in old.items()}
    files = {}
    reused = 0
    stored_count = 0
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(destination), zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for entry in entries:
            source = Path(entry.source_path)
            ensure_controlled_path(source, entry.source_root or source.parent)
            before = source.stat()
            prior = old.get(entry.arc_name)
            if prior and (prior["size"], prior.get("mtime_ns")) == (before.st_size, before.st_mtime_ns):
                digest = prior["sha256"]
            else:
                with source.open("rb") as stream:
                    digest = _digest(stream)
            existing = contents.get((before.st_size, digest))
            if existing:
                owner, member = existing
                reused += 1
            else:
                owner, member = filename, entry.arc_name
                archive.write(source, entry.arc_name)
                stored_count += 1
                contents[(before.st_size, digest)] = (owner, member)
            after = source.stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise BackupDependencyError(f"备份期间文件变化：{entry.arc_name}")
            files[entry.arc_name] = {"owner": owner, "size": before.st_size,
                                     "sha256": digest, "mtime_ns": before.st_mtime_ns}
            if member != entry.arc_name:
                files[entry.arc_name]["member"] = member
        # Archived pages need their original bytes even when the restored
        # machine has none of the original local backup filenames.
        for entry in entries:
            if Path(entry.source_path).name != "page_archive_receipt.json":
                continue
            receipt = json.loads(Path(entry.source_path).read_text(encoding="utf-8"))
            if receipt.get("state") == "restored":
                continue
            for item in receipt["files"]:
                name, original, fallback = _original_dependency(item, backups_dir)
                if fallback is not None:
                    digest, size = original["sha256"], original["size"]
                    existing = contents.get((size, digest))
                    if existing:
                        owner, member = existing
                        reused += 1
                    else:
                        owner, member = filename, name
                        archive.write(fallback, name)
                        stored_count += 1
                        contents[(size, digest)] = (owner, member)
                    files[name] = {**original, "owner": owner, "member": member}
                else:
                    files[name] = original
                    reused += 1
        manifest = {"version": 1, "filename": filename, "files": files}
        archive.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, separators=(",", ":")))
    return {"reused_files": reused, "stored_files": stored_count,
            "file_count": len(files)}


def _full_backup_manifest(path: Path, root: Path, working: Path):
    with zipfile.ZipFile(path) as archive:
        receipts = list(_archive_receipts(archive))
        if not receipts:
            return None
        needs_expansion = False
        files = {info.filename: {"owner": path.name, "size": info.file_size, "sha256": None}
                 for info in archive.infolist() if not info.is_dir()}
        if any("user_data/archives/answer_page_originals/" + item["path"] not in files
               for _receipt, items in receipts for item in items):
            from .archive import OpsArchivePolicy, inspect_zip
            inspect_zip(path, policy=OpsArchivePolicy(), allowed_roots={"user_data", "config", "logs"})
        for _receipt, items in receipts:
            for item in items:
                if not (_receipt_page_names(item) & set(files)):
                    raise BackupDependencyError("存档回执缺少对应答卷页面")
                name = "user_data/archives/answer_page_originals/" + item["path"]
                if name in files:
                    files[name]["sha256"] = item["original_sha256"]
                    continue
                needs_expansion = True
                embedded = "user_data/backups/" + item["backup"]
                if embedded in files:
                    # Older full transfers may carry the owning ZIP inside them.
                    saved = working / "embedded.zip"
                    with archive.open(embedded) as source, saved.open("wb") as target:
                        shutil.copyfileobj(source, target)
                    source_path = working / f"original-{len(files)}"
                    member = item.get("backup_member", "user_data/" + item["path"])
                    with zipfile.ZipFile(saved) as nested:
                        from .archive import OpsArchivePolicy
                        if nested.getinfo(member).file_size > OpsArchivePolicy().max_member_bytes:
                            raise BackupDependencyError("答卷原图超过现有恢复上限")
                        with nested.open(member) as source, source_path.open("wb") as target:
                            shutil.copyfileobj(source, target)
                    size = source_path.stat().st_size
                    if item.get("original_bytes", size) != size:
                        raise BackupDependencyError("答卷原图备份大小不一致")
                    files[name] = {"size": size, "sha256": item["original_sha256"], "file_source": source_path}
                else:
                    name, original, fallback = _original_dependency(item, root)
                    files[name] = {**original, "file_source": fallback} if fallback else original
        if needs_expansion:
            return {"filename": path.name, "files": files}
        for name, item in files.items():
            if item["sha256"] is not None:
                with archive.open(name) as original:
                    if _digest(original) != item["sha256"]:
                        raise BackupDependencyError("备份的答卷原图内容不一致")
    return None


@contextmanager
def materialized_backup(path: Path, *, backups_dir: Path | None = None):
    """Verify all owners, then present an ordinary ZIP to existing validators."""
    path = Path(path)
    manifest = backup_manifest(path)
    root = Path(backups_dir or path.parent)
    from .archive import OpsArchivePolicy
    policy = OpsArchivePolicy()
    from contextlib import ExitStack as _StorageExitStack
    from pathlib import Path as _StoragePath
    from backend.files.storage_ledger import track_storage_files
    with _StorageExitStack() as _storage_lifecycle_266:
        with tempfile.TemporaryDirectory(prefix="TEST-backup-materialize-") as raw, ExitStack() as stack:
            _storage_lifecycle_266.enter_context(track_storage_files(_StoragePath(raw)))
            if manifest is None:
                manifest = _full_backup_manifest(path, root, Path(raw))
                if manifest is None:
                    yield path
                    return
            items = manifest["files"].values()
            if (len(manifest["files"]) > policy.max_members
                    or sum(item["size"] for item in items) > policy.max_expanded_bytes
                    or any(item["size"] > policy.max_member_bytes for item in items)):
                raise BackupDependencyError("备份展开大小超过现有恢复上限")
            output = Path(raw) / "full.zip"
            owners = {}
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as full:
                for name, item in manifest["files"].items():
                    if item.get("file_source") is not None:
                        with Path(item["file_source"]).open("rb") as source:
                            if _digest(source) != item["sha256"]:
                                raise BackupDependencyError("答卷原图恢复资料已变化")
                        full.write(item["file_source"], name)
                        continue
                    owner = item["owner"]
                    if owner not in owners:
                        source = path if owner == manifest.get("filename", path.name) else root / owner
                        if source != path:
                            ensure_controlled_path(source, root)
                        if not source.is_file() or source.is_symlink():
                            raise BackupDependencyError(f"缺少备份依赖：{owner}")
                        owners[owner] = stack.enter_context(zipfile.ZipFile(source))
                    archive = owners[owner]
                    try:
                        info = archive.getinfo(item.get("member", name))
                    except KeyError as exc:
                        raise BackupDependencyError(f"备份依赖缺少成员：{owner}/{name}") from exc
                    if info.file_size != item["size"]:
                        raise BackupDependencyError(f"备份成员大小不一致：{name}")
                    digest = hashlib.sha256()
                    stored = copy.copy(info)
                    stored.filename = name
                    if item.get("mtime_ns") is not None:
                        stored.date_time = tuple(datetime.fromtimestamp(item["mtime_ns"] / 1e9).timetuple()[:6])
                    with archive.open(info) as source, full.open(stored, "w") as target:
                        for chunk in iter(lambda: source.read(1024 * 1024), b""):
                            digest.update(chunk)
                            target.write(chunk)
                    if item["sha256"] is not None and digest.hexdigest() != item["sha256"]:
                        raise BackupDependencyError(f"备份成员内容不一致：{name}")
            yield output


def backup_dependents(directory: Path, filename: str) -> list[str]:
    result = []
    for path in Path(directory).glob("backup_*.zip"):
        if path.name == filename:
            continue
        try:
            manifest = backup_manifest(path)
            if manifest is None:
                with zipfile.ZipFile(path) as archive:
                    for _receipt, items in _archive_receipts(archive):
                        for item in items:
                            if item["backup"] != filename:
                                continue
                            original = "user_data/archives/answer_page_originals/" + item["path"]
                            if original not in archive.namelist():
                                result.append(path.name)
                            else:
                                with archive.open(original) as source:
                                    if _digest(source) != item["original_sha256"]:
                                        raise BackupDependencyError("历史备份的答卷原图内容不一致")
        except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile) as exc:
            # Unknown manifests cannot prove that deletion is safe.
            raise BackupDependencyError(f"无法核对备份依赖：{path.name}") from exc
        if manifest and any(item["owner"] == filename for item in manifest["files"].values()):
            result.append(path.name)
    for path in (Path(directory).parent / "exams").glob("session_*/page_archive_receipt.json"):
        ensure_controlled_path(path, Path(directory).parent)
        try:
            receipt = json.loads(path.read_text(encoding="utf-8"))
            if receipt.get("state") != "restored" and any(item["backup"] == filename for item in receipt["files"]):
                result.append(path.parent.name + "/page_archive_receipt.json")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise BackupDependencyError("无法核对答卷原图恢复依赖") from exc
    return sorted(set(result))


def backup_member_infos(path: Path) -> dict[str, zipfile.ZipInfo]:
    """Logical members for the existing original-page coverage preview."""
    manifest = backup_manifest(path)
    if manifest is None:
        with materialized_backup(path) as complete, zipfile.ZipFile(complete) as archive:
            return {info.filename: info for info in archive.infolist() if not info.is_dir()}
    infos = {}
    with ExitStack() as stack:
        owners = {}
        for name, item in manifest["files"].items():
            owner = item["owner"]
            if owner not in owners:
                source = path.parent / owner
                ensure_controlled_path(source, path.parent)
                owners[owner] = stack.enter_context(zipfile.ZipFile(source))
            info = owners[owner].getinfo(item.get("member", name))
            if info.file_size != item["size"]:
                raise BackupDependencyError("备份成员大小不一致")
            logical = copy.copy(info)
            logical.filename = name
            if item.get("mtime_ns") is not None:
                logical.date_time = tuple(datetime.fromtimestamp(item["mtime_ns"] / 1e9).timetuple()[:6])
            infos[name] = logical
    return infos
