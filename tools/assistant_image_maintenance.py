"""Offline migration of legacy broker prompts to the shared image store."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PureWindowsPath
from uuid import UUID
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from backend.files.data_transfer_service import ensure_controlled_path
from backend.files.storage_ledger import track_storage_paths
from backend.ops.journal import OpsOperationJournal
from backend.ops.lock import OpsOperationLock
from question_bank.atomic_files import write_byte_chunks_atomic, write_bytes_atomic


_CLOSED = {"completed", "expired", "disconnected"}
_CHUNK_BYTES = 256 * 1024


@dataclass(frozen=True)
class LegacyImage:
    name: str
    sha256: str
    size: int

    @property
    def asset_name(self) -> str:
        suffix = ".png" if self.name.lower().endswith(".png") else ".jpg"
        return self.sha256 + suffix


@dataclass(frozen=True)
class LegacyTask:
    id: str
    state_sha256: str
    prompt_sha256: str
    images: tuple[LegacyImage, ...]

    @property
    def backup_prompt(self) -> str:
        return f"prompts/{self.id}.json"


def _uuid(name: str) -> bool:
    try:
        return str(UUID(name)) == name
    except ValueError:
        return False


def _image_name(name: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9_.-]+\.(?:jpe?g|png)", name, re.IGNORECASE)) and not PureWindowsPath(name).is_reserved()


def _image_nodes(value: object) -> Iterator[dict]:
    if isinstance(value, dict):
        if isinstance(value.get("local_image"), str):
            yield value
        for child in value.values():
            yield from _image_nodes(child)
    elif isinstance(value, list):
        for child in value:
            yield from _image_nodes(child)


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _file_facts(path: Path) -> tuple[str, int, int]:
    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
        after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
    ):
        raise ValueError("图片在读取时发生变化")
    return digest, before.st_size, before.st_nlink


def _observe_prompt(folder: Path, root: Path) -> tuple[bytes, bytes, dict] | None:
    prompt_path = folder / "prompt.json"
    state_path = folder / "state.json"
    ensure_controlled_path(prompt_path, root)
    ensure_controlled_path(state_path, root)
    try:
        prompt = prompt_path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        state = state_path.read_bytes()
    except FileNotFoundError:
        state = b"{}"
    return prompt, state, json.loads(state)


def _plan(root: Path) -> list[LegacyTask]:
    if not root.is_dir():
        return []
    observed = []
    protected: set[Path] = set()
    for folder in sorted(root.iterdir()):
        if not _uuid(folder.name) or not folder.is_dir():
            continue
        snapshot = _observe_prompt(folder, root)
        if snapshot is None:
            continue
        prompt, state, metadata = snapshot
        closed = metadata.get("id") == folder.name and metadata.get("status") in _CLOSED
        local: dict[Path, str] = {}
        for node in _image_nodes(json.loads(prompt)):
            name = node["local_image"]
            target = (folder / name).resolve()
            if closed and len(node) == 1 and _image_name(name):
                ensure_controlled_path(folder / name, root)
                if target in local and local[target] != name:
                    protected.add(target)
                local[target] = name
            else:
                protected.add(target)
        if local:
            observed.append((folder.name, _sha256(state), _sha256(prompt), local))

    candidates = []
    counts: Counter[str] = Counter()
    for task_id, state_hash, prompt_hash, paths in observed:
        images = []
        for path, name in paths.items():
            if path in protected:
                continue
            digest, size, links = _file_facts(path)
            if links == 1:
                image = LegacyImage(name, digest, size)
                images.append(image)
                counts[image.asset_name] += 1
        if images:
            candidates.append(LegacyTask(task_id, state_hash, prompt_hash, tuple(images)))
    plan = []
    for task in candidates:
        images = tuple(image for image in task.images if counts[image.asset_name] > 1)
        if images:
            plan.append(replace(task, images=images))
    return plan


def _assets(tasks: list[LegacyTask]) -> dict[str, tuple[str, LegacyImage]]:
    result: dict[str, tuple[str, LegacyImage]] = {}
    for task in tasks:
        for image in task.images:
            result.setdefault(image.asset_name, (task.id, image))
    return result


def _asset_path(root: Path, image: LegacyImage) -> Path:
    path = root / "image_assets" / image.asset_name
    ensure_controlled_path(path, root)
    return path


def _match_image(path: Path, image: LegacyImage) -> bool:
    try:
        digest, size, _ = _file_facts(path)
    except FileNotFoundError:
        return False
    if (digest, size) != (image.sha256, image.size):
        raise ValueError("图片与备份校验结果不一致")
    return True


def _preview(root: Path, tasks: list[LegacyTask]) -> dict:
    assets = _assets(tasks)
    old_bytes = sum(image.size for task in tasks for image in task.images)
    asset_bytes = sum(image.size for _, image in assets.values())
    bytes_added = sum(image.size for _, image in assets.values() if not _match_image(_asset_path(root, image), image))
    return {
        "tasks": len(tasks),
        "legacy_image_files": sum(len(task.images) for task in tasks),
        "shared_images": len(assets),
        "legacy_image_bytes": old_bytes,
        "new_shared_image_bytes": bytes_added,
        "image_bytes_saved": old_bytes - bytes_added,
        "backup_image_bytes": asset_bytes,
    }


def _make_backup(root: Path, backup: Path, tasks: list[LegacyTask]) -> None:
    backup.parent.mkdir(parents=True, exist_ok=True)
    assets = _assets(tasks)
    with backup.open("xb") as stream:
        with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("plan.json", json.dumps({"version": 1, "tasks": [asdict(task) for task in tasks]}))
            for task in tasks:
                prompt = root / task.id / "prompt.json"
                ensure_controlled_path(prompt, root)
                archive.write(prompt, task.backup_prompt)
            for asset_name, (task_id, image) in assets.items():
                path = root / task_id / image.name
                ensure_controlled_path(path, root)
                archive.write(path, f"images/{asset_name}", compress_type=ZIP_STORED)
        stream.flush()
        os.fsync(stream.fileno())


def _is_sha256(value: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{64}", value))


def _validate_backup(archive: ZipFile) -> list[LegacyTask]:
    manifest = json.loads(archive.read("plan.json"))
    if manifest.get("version") != 1:
        raise ValueError("助手图片备份版本不受支持")
    tasks = []
    for record in manifest["tasks"]:
        images = tuple(LegacyImage(**image) for image in record["images"])
        task = LegacyTask(**{**record, "images": images})
        if not _uuid(task.id) or not _is_sha256(task.state_sha256) or not _is_sha256(task.prompt_sha256):
            raise ValueError("助手任务备份清单无效")
        if not images or len({os.path.normcase(image.name) for image in images}) != len(images):
            raise ValueError("助手图片备份清单无效")
        if any(not _image_name(image.name) or not _is_sha256(image.sha256) or image.size < 0 for image in images):
            raise ValueError("助手图片备份清单无效")
        tasks.append(task)
    assets = _assets(tasks)
    expected = {"plan.json", *(task.backup_prompt for task in tasks), *(f"images/{name}" for name in assets)}
    if not tasks or len({task.id for task in tasks}) != len(tasks) or Counter(archive.namelist()) != Counter(expected):
        raise ValueError("助手图片备份文件清单不一致")
    for task in tasks:
        with archive.open(task.backup_prompt) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != task.prompt_sha256:
                raise ValueError("任务提示文件与备份校验结果不一致")
        for image in task.images:
            if archive.getinfo(f"images/{image.asset_name}").file_size != image.size:
                raise ValueError("图片大小与备份校验结果不一致")
    for name, (_, image) in assets.items():
        with archive.open(f"images/{name}") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != image.sha256:
                raise ValueError("图片内容与备份校验结果不一致")
    return tasks


def _prompt_versions(root: Path, task: LegacyTask, archive: ZipFile) -> tuple[Path, bytes, bytes, bytes]:
    folder = root / task.id
    snapshot = _observe_prompt(folder, root)
    if snapshot is None:
        raise ValueError("助手任务提示文件缺失")
    current, state, metadata = snapshot
    if _sha256(state) != task.state_sha256 or metadata.get("status") not in _CLOSED:
        raise ValueError("助手任务状态发生变化")
    original = archive.read(task.backup_prompt)
    payload = json.loads(original)
    replacements = {image.name: f"../image_assets/{image.asset_name}" for image in task.images}
    rewritten = set()
    for node in _image_nodes(payload):
        name = node["local_image"]
        if len(node) == 1 and name in replacements:
            node["local_image"] = replacements[name]
            rewritten.add(name)
    compacted = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8")
    if rewritten != replacements.keys() or current not in (original, compacted):
        raise ValueError("助手任务提示文件发生变化")
    return folder / "prompt.json", current, original, compacted


def _copy_image(archive: ZipFile, image: LegacyImage, target: Path) -> int:
    if _match_image(target, image):
        return 0
    with archive.open(f"images/{image.asset_name}") as source:
        write_byte_chunks_atomic(target, iter(lambda: source.read(_CHUNK_BYTES), b""))
    if not _match_image(target, image):
        raise ValueError("图片回读校验失败")
    return image.size


def _update_task(
    root: Path, task: LegacyTask, archive: ZipFile, shared: set[str], *, restore: bool
) -> tuple[int, int]:
    prompt, current, original, compacted = _prompt_versions(root, task, archive)
    local = []
    bytes_written = 0
    for image in task.images:
        path = prompt.parent / image.name
        ensure_controlled_path(path, root)
        if restore:
            bytes_written += _copy_image(archive, image, path)
            continue
        if _match_image(path, image):
            local.append((path, image.size))
        elif current == original:
            raise ValueError("改写前缺少提示文件引用的图片")
        if image.asset_name not in shared:
            bytes_written += _copy_image(archive, image, _asset_path(root, image))
            shared.add(image.asset_name)

    # Publish only after every path in the replacement prompt can be read.
    target = original if restore else compacted
    if current != target:
        write_bytes_atomic(prompt, target)
    for path, _ in local:
        path.unlink()
    return sum(size for _, size in local), bytes_written


def maintain_assistant_images(
    data_root: Path, *, apply: bool = False, restore: bool = False, backup_name: str | None = None,
    ops_state_dir: Path | None = None,
) -> dict:
    """Preview on a running system. For writes, stop the app and broker first."""
    data_root = data_root.resolve()
    root = data_root / "assistant_tasks"
    ensure_controlled_path(root, data_root)
    if not apply:
        return {"status": "preview", **_preview(root, _plan(root))}
    if not backup_name or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*\.zip", backup_name) or PureWindowsPath(backup_name).is_reserved():
        raise ValueError("请指定 backups 目录下的 ZIP 备份文件名")
    backup = data_root / "backups" / backup_name
    ensure_controlled_path(backup, data_root)
    state_dir = ops_state_dir or data_root / "runtime_state" / "ops"
    with OpsOperationLock(state_dir).acquire():
        if OpsOperationJournal(state_dir).pending_exists():
            raise ValueError("有待执行的更新或恢复，暂缓助手图片维护")
        backup_created = not backup.exists() and not restore
        if backup_created:
            tasks = _plan(root)
            if not tasks:
                return {"status": "nothing_to_compact", **_preview(root, tasks)}
            with track_storage_paths(data_root, backup):
                _make_backup(root, backup, tasks)
        with ZipFile(backup, "r") as archive:
            tasks = _validate_backup(archive)
            for task in tasks:
                _prompt_versions(root, task, archive)
            shared: set[str] = set()
            removed = written = 0
            with track_storage_paths(data_root, root):
                for task in tasks:
                    removed_bytes, written_bytes = _update_task(root, task, archive, shared, restore=restore)
                    removed += removed_bytes
                    written += written_bytes
        return {
            "status": "restored" if restore else "compacted",
            "tasks": len(tasks),
            "image_bytes_removed": removed,
            "image_bytes_written": written,
            "image_bytes_saved": removed - written,
            "backup_created": backup_created,
            "backup_bytes": backup.stat().st_size,
        }
