"""File-level incremental restore points used by the existing Ops workflow.

Databases remain complete SQLite snapshots. A manifest points unchanged files
directly at their owning ZIP, so restoration never depends on a recursive chain.
Safety/rollback ZIPs and older full ZIPs remain self-contained.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from collections.abc import Iterator
from datetime import datetime
from contextlib import ExitStack, contextmanager
from pathlib import Path, PurePosixPath
from typing import BinaryIO

from backend.files.data_transfer_service import ExportEntry, ensure_controlled_path, write_export_zip
from .archive import ArchiveReader, OpsArchivePolicy

MANIFEST = "backup_manifest.json"
_NAME = re.compile(r"backup_\d{8}_\d{6}_[a-z_]+(?:_[0-9a-f]{8})?\.zip")


class BackupDependencyError(ValueError):
    pass


def backup_manifest(path: Path) -> dict | None:
    with zipfile.ZipFile(path) as archive:
        return _read_manifest(archive)


def _read_manifest(archive: zipfile.ZipFile) -> dict | None:
    try:
        info = archive.getinfo(MANIFEST)
    except KeyError:
        return None
    if info.file_size > 16 * 1024 * 1024:
        raise BackupDependencyError("备份清单过大")
    value = json.loads(archive.read(info))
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


def _original_dependency(item: dict, backups_dir: Path, sources: _BackupSources):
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
    member = item.get("backup_member", "user_data/" + item["path"])
    info = sources.archive(path).getinfo(member)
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
            if backup_manifest(source) is None:
                complete_staged_backup(source, backups_dir=Path(backups_dir), working=Path(raw))
                os.replace(source, destination)
            else:
                with materialized_backup(source, backups_dir=backups_dir) as complete:
                    staged = Path(raw) / "complete.zip"
                    shutil.copyfile(complete, staged)
                    os.replace(staged, destination)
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
    with (
        track_storage_files(destination),
        zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive,
        ExitStack() as stack,
    ):
        sources = _BackupSources(destination, Path(backups_dir), filename, stack, reuse_last_owner=True)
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
                name, original, fallback = _original_dependency(item, backups_dir, sources)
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


def _full_backup_manifest(path: Path, root: Path, working: Path, sources: _BackupSources):
    archive = sources.archive(path)
    with ExitStack() as nested_stack:
        receipts = list(_archive_receipts(archive))
        if not receipts:
            return None
        needs_expansion = False
        files = {info.filename: {"owner": path.name, "size": info.file_size, "sha256": None}
                 for info in archive.infolist() if not info.is_dir()}
        if any("user_data/archives/answer_page_originals/" + item["path"] not in files
               for _receipt, items in receipts for item in items):
            from .archive import inspect_zip
            inspect_zip(archive, policy=OpsArchivePolicy(), allowed_roots={"user_data", "config", "logs"})
        embedded_name = None
        embedded_archive = None
        for _receipt, items in receipts:
            for item in items:
                if files.keys().isdisjoint(_receipt_page_names(item)):
                    raise BackupDependencyError("存档回执缺少对应答卷页面")
                name = "user_data/archives/answer_page_originals/" + item["path"]
                if name in files:
                    files[name]["sha256"] = item["original_sha256"]
                    continue
                needs_expansion = True
                embedded = "user_data/backups/" + item["backup"]
                if embedded in files:
                    # Older full transfers may carry the owning ZIP inside them.
                    if embedded_archive is None or embedded_name != embedded:
                        nested_stack.close()
                        saved = working / "embedded.zip"
                        with archive.open(embedded) as source, saved.open("wb") as target:
                            shutil.copyfileobj(source, target, length=1024 * 1024)
                        embedded_archive = nested_stack.enter_context(zipfile.ZipFile(saved))
                        embedded_name = embedded
                    source_path = working / f"original-{len(files)}"
                    member = item.get("backup_member", "user_data/" + item["path"])
                    if embedded_archive.getinfo(member).file_size > OpsArchivePolicy().max_member_bytes:
                        raise BackupDependencyError("答卷原图超过现有恢复上限")
                    with embedded_archive.open(member) as source, source_path.open("wb") as target:
                        shutil.copyfileobj(source, target, length=1024 * 1024)
                    size = source_path.stat().st_size
                    if item.get("original_bytes", size) != size:
                        raise BackupDependencyError("答卷原图备份大小不一致")
                    files[name] = {"size": size, "sha256": item["original_sha256"], "file_source": source_path}
                else:
                    name, original, fallback = _original_dependency(item, root, sources)
                    files[name] = {**original, "file_source": fallback} if fallback else original
        if needs_expansion:
            return {"filename": path.name, "files": files}
        for name, item in files.items():
            if item["sha256"] is not None:
                with archive.open(name) as original:
                    if _digest(original) != item["sha256"]:
                        raise BackupDependencyError("备份的答卷原图内容不一致")
    return None


def _check_expansion_limits(files: dict) -> None:
    policy = OpsArchivePolicy()
    if (len(files) > policy.max_members
            or sum(item["size"] for item in files.values()) > policy.max_expanded_bytes
            or any(item["size"] > policy.max_member_bytes for item in files.values())):
        raise BackupDependencyError("备份展开大小超过现有恢复上限")


class _BackupSources:
    def __init__(
        self, path: Path, root: Path, own_name: str, stack: ExitStack, *, reuse_last_owner: bool = False,
    ) -> None:
        self.path = path
        self.root = root
        self.own_name = own_name
        self.stack = stack
        self.reuse_last_owner = reuse_last_owner
        self.archives: dict[Path, zipfile.ZipFile] = {}

    def archive(self, source: Path) -> zipfile.ZipFile:
        if source not in self.archives:
            if source != self.path:
                ensure_controlled_path(source, self.root)
            if source.is_symlink() or not source.is_file():
                raise FileNotFoundError(source.name)
            if self.reuse_last_owner:
                self.stack.close()
                self.archives.clear()
            self.archives[source] = self.stack.enter_context(zipfile.ZipFile(source))
        return self.archives[source]

    def member(self, name: str, item: dict) -> tuple[zipfile.ZipFile, zipfile.ZipInfo]:
        owner = item["owner"]
        source = self.path if owner == self.own_name else self.root / owner
        try:
            archive = self.archive(source)
        except (FileNotFoundError, IsADirectoryError) as exc:
            raise BackupDependencyError(f"缺少备份依赖：{owner}") from exc
        try:
            info = archive.getinfo(item.get("member", name))
        except KeyError as exc:
            raise BackupDependencyError(f"备份依赖缺少成员：{owner}/{name}") from exc
        if info.file_size != item["size"]:
            raise BackupDependencyError(f"备份成员大小不一致：{name}")
        return archive, info


def _logical_info(name: str, info: zipfile.ZipInfo, item: dict) -> zipfile.ZipInfo:
    logical = copy.copy(info)
    logical.filename = name
    if item.get("mtime_ns") is not None:
        logical.date_time = tuple(datetime.fromtimestamp(item["mtime_ns"] / 1e9).timetuple()[:6])
    return logical


def _write_expanded_member(
    output: zipfile.ZipFile, name: str, item: dict, sources: _BackupSources,
) -> None:
    with ExitStack() as stack:
        if item.get("file_source") is not None:
            path = Path(item["file_source"])
            info = zipfile.ZipInfo.from_file(path, arcname=name)
            if info.file_size != item["size"]:
                raise BackupDependencyError("答卷原图恢复资料已变化")
            info.compress_type = output.compression
            source = stack.enter_context(path.open("rb"))
        else:
            archive, stored = sources.member(name, item)
            info = _logical_info(name, stored, item)
            source = stack.enter_context(archive.open(stored))
        expected = item["sha256"]
        digest = hashlib.sha256() if expected is not None else None
        remaining = item["size"]
        with output.open(info, "w") as target:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                remaining -= len(chunk)
                if remaining < 0:
                    raise BackupDependencyError(f"备份成员大小不一致：{name}")
                if digest is not None:
                    digest.update(chunk)
                target.write(chunk)
        if remaining:
            raise BackupDependencyError(f"备份成员大小不一致：{name}")
        if digest is not None and digest.hexdigest() != expected:
            raise BackupDependencyError(f"备份成员内容不一致：{name}")


def complete_staged_backup(path: Path, *, backups_dir: Path, working: Path) -> None:
    """Complete a newly written staging ZIP before it can be published."""
    from .archive import _normalized_member

    allowed_roots = {"user_data", "config", "logs"}
    with ExitStack() as stack:
        sources = _BackupSources(path, backups_dir, path.name, stack)
        manifest = _full_backup_manifest(path, backups_dir, working, sources)
        if manifest is None:
            return
        files = manifest["files"]
        _check_expansion_limits(files)
        with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            present = set(archive.namelist())
            targets = {"/".join(_normalized_member(name, allowed_roots)).casefold() for name in present}
            for name, item in files.items():
                if name in present:
                    if item["sha256"] is not None:
                        with archive.open(name) as original:
                            if _digest(original) != item["sha256"]:
                                raise BackupDependencyError("备份的答卷原图内容不一致")
                    continue
                target = "/".join(_normalized_member(name, allowed_roots)).casefold()
                if target in targets:
                    raise BackupDependencyError(f"备份成员路径重复：{name}")
                targets.add(target)
                _write_expanded_member(archive, name, item, sources)


class _HashedMember:
    def __init__(self, stream: BinaryIO) -> None:
        self.stream = stream
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(size)
        self.digest.update(data)
        return data


class _BackupReader:
    def __init__(self, files: dict, sources: _BackupSources) -> None:
        self._infos: list[zipfile.ZipInfo] = []
        self._members: dict[str, tuple[zipfile.ZipFile | Path, zipfile.ZipInfo, str | None]] = {}
        for name, item in files.items():
            owner: zipfile.ZipFile | Path
            if item.get("file_source") is not None:
                owner = Path(item["file_source"])
                info = zipfile.ZipInfo.from_file(owner, arcname=name, strict_timestamps=False)
                if info.file_size != item["size"]:
                    raise BackupDependencyError("答卷原图恢复资料已变化")
                info.compress_size = info.file_size
            else:
                owner, info = sources.member(name, item)
            self._infos.append(_logical_info(name, info, item))
            self._members[name] = (owner, info, item["sha256"])

    def infolist(self) -> list[zipfile.ZipInfo]:
        return self._infos

    @contextmanager
    def open(self, name: str, mode: str = "r") -> Iterator[BinaryIO | _HashedMember]:
        owner, info, expected = self._members[name]
        with (owner.open("rb") if isinstance(owner, Path) else owner.open(info, mode)) as stream:
            if expected is None:
                yield stream
                return
            checked = _HashedMember(stream)
            yield checked
        if checked.digest.hexdigest() != expected:
            raise BackupDependencyError(f"备份成员内容不一致：{name}")

    def testzip(self) -> str | None:
        verified = set()
        for name, (owner, info, expected) in self._members.items():
            identity = (owner, info, expected)
            if identity in verified:
                continue
            try:
                with self.open(name) as stream:
                    while stream.read(1024 * 1024):
                        pass
            except zipfile.BadZipFile:
                return name
            verified.add(identity)
        return None


@contextmanager
def open_backup_archive(path: Path, *, backups_dir: Path | None = None) -> Iterator[ArchiveReader]:
    """Read logical backup members from their sources without rewriting a ZIP."""
    from backend.files.storage_ledger import track_storage_files

    path = Path(path)
    root = Path(backups_dir or path.parent)
    with ExitStack() as stack:
        archive = stack.enter_context(zipfile.ZipFile(path))
        manifest = _read_manifest(archive)
        own_name = manifest.get("filename", path.name) if manifest is not None else path.name
        sources = _BackupSources(path, root, own_name, stack)
        sources.archives[path] = archive
        if manifest is None:
            working = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="backup-originals-")))
            stack.enter_context(track_storage_files(working))
            manifest = _full_backup_manifest(path, root, working, sources)
        if manifest is None:
            yield archive
            return
        files = manifest["files"]
        _check_expansion_limits(files)
        yield _BackupReader(files, sources)


@contextmanager
def materialized_backup(path: Path, *, backups_dir: Path | None = None):
    """Verify all owners, then present an ordinary ZIP to existing validators."""
    path = Path(path)
    manifest = backup_manifest(path)
    root = Path(backups_dir or path.parent)
    from contextlib import ExitStack as _StorageExitStack
    from pathlib import Path as _StoragePath
    from backend.files.storage_ledger import track_storage_files
    with _StorageExitStack() as _storage_lifecycle_266:
        with tempfile.TemporaryDirectory(prefix="TEST-backup-materialize-") as raw, ExitStack() as stack:
            _storage_lifecycle_266.enter_context(track_storage_files(_StoragePath(raw)))
            own_name = manifest.get("filename", path.name) if manifest is not None else path.name
            sources = _BackupSources(path, root, own_name, stack)
            if manifest is None:
                manifest = _full_backup_manifest(path, root, Path(raw), sources)
                if manifest is None:
                    yield path
                    return
            _check_expansion_limits(manifest["files"])
            output = Path(raw) / "full.zip"
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as full:
                for name, item in manifest["files"].items():
                    _write_expanded_member(full, name, item, sources)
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
