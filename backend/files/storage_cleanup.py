"""Whole-category cleanup for the storage panel; business deletion stays in its owner."""
from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from backend.files.session_originals import _file_entries, _is_under, storage_category
from backend.ops.journal import OpsJournalError, OpsOperationJournal

CLEANABLE = frozenset({"cache", "reports", "update_copies"})
_ROOTS = {
    "cache": ("cache", "temp", "reports/.training_diagnosis"),
    "reports": ("reports", "outputs"),
    "update_copies": ("runtime_state/ops/operations",),
}
_EXPORT_SUFFIXES = frozenset({".pdf", ".docx", ".xlsx", ".xls", ".csv"})


def _operation_states(paths: Any) -> tuple[dict[str, str], str | None]:
    journal = OpsOperationJournal(Path(paths.ops_state_dir))
    states: dict[str, str] = {}
    finished: list[tuple[int, str]] = []
    for operation in journal.operations_root.glob("*"):
        if operation.is_symlink() or operation.is_junction() or not operation.is_dir():
            continue
        try:
            status = str(journal.load_public(operation.name)["status"])
            states[operation.name] = status
            if status in {"applied", "rolled_back", "cancelled"}:
                finished.append(((operation / "status.json").stat().st_mtime_ns, operation.name))
        except (OSError, OpsJournalError, KeyError):
            continue
    return states, max(finished)[1] if finished else None


def _reason(path: Path, parts: tuple[str, ...], *,
            states: dict[str, str], kept_operation: str | None) -> str:
    category = storage_category(parts)
    if category == "cache":
        if path.suffix.lower() == ".lock":
            return "用于协调读写的运行文件，保留。"
        if parts[0] == "temp":
            return "处理中间文件可能用于重试，保留。"
        if parts[:2] == ("cache", "annotated_pages"):
            return "旧批注图请使用本页的“旧批注图清理”。"
        return ""
    if category == "reports":
        if any(part.startswith(".") or part in {"backup", "backups"} for part in parts[1:-1]):
            return "报告正文或历史恢复资料，保留。"
        if path.suffix.lower() in _EXPORT_SUFFIXES:
            return ""
        if len(parts) > 2 and parts[1] in {"personal_report_bundles", "training_handouts", "wrong_question_books"} and path.suffix.lower() == ".zip":
            return ""
        if len(parts) > 2 and parts[1] == "personal_report_bundles" and path.suffix.lower() == ".html":
            return ""
        return "已保存正文或尚未确认用途的文件，保留。"
    if category == "update_copies":
        operation_id = parts[3]
        if states.get(operation_id) not in {"applied", "rolled_back", "cancelled"}:
            return "操作未结束、失败或状态不明，保留恢复资料。"
        if operation_id == kept_operation:
            return "最近一次已结束操作的副本，默认保留。"
        return ""
    return "使用对应的业务管理入口处理。"


def _entries(paths: Any, category: str) -> Iterator[tuple[Path, os.stat_result, tuple[str, ...]]]:
    root = Path(paths.data_root).resolve()
    for prefix in _ROOTS[category]:
        for path, info, parts in _file_entries(root / prefix, root, parts=tuple(Path(prefix).parts)):
            if storage_category(parts) == category:
                yield path, info, parts


def summarize_cleanup(paths: Any, category: str) -> dict:
    if category not in CLEANABLE:
        raise ValueError("这一分类不提供整类清理。")
    if Path(paths.data_root).is_symlink() or Path(paths.data_root).is_junction():
        raise ValueError("数据目录包含链接，暂不能管理。")
    states, kept_operation = _operation_states(paths) if category == "update_copies" else ({}, None)
    deletable_count = deletable_bytes = 0
    kept: dict[str, list[int]] = {}
    for path, info, parts in _entries(paths, category):
        reason = _reason(path, parts, states=states, kept_operation=kept_operation)
        if reason:
            bucket = kept.setdefault(reason, [0, 0])
            bucket[0] += 1
            bucket[1] += info.st_size
        else:
            deletable_count += 1
            deletable_bytes += info.st_size
    return {"category": category, "deletable_count": deletable_count,
            "deletable_bytes": deletable_bytes,
            "kept": [{"reason": reason, "count": count, "bytes": size}
                     for reason, (count, size) in
                     sorted(kept.items(), key=lambda item: -item[1][1])]}


def clear_category(paths: Any, category: str, *, manager: Any) -> dict:
    from backend.ops.lock import OpsOperationLock
    from backend.files.storage_ledger import track_storage_paths
    if category not in CLEANABLE:
        raise ValueError("这一分类不提供整类清理。")
    if Path(paths.data_root).is_symlink() or Path(paths.data_root).is_junction():
        raise ValueError("数据目录包含链接，暂不能清理。")
    root = Path(paths.data_root).resolve()
    removed = freed = 0
    skipped = []
    with OpsOperationLock(Path(paths.ops_state_dir), timeout_seconds=2).acquire():
        if OpsOperationJournal(Path(paths.ops_state_dir)).pending_exists():
            raise RuntimeError("有待执行的更新或恢复，完成后再清理。")
        _jobs, active = manager.list(statuses=("queued", "running", "paused"), limit=1)
        if active:
            raise RuntimeError("有尚未结束的任务，请在任务中心处理后再清理。")
        states, kept_operation = _operation_states(paths) if category == "update_copies" else ({}, None)
        with track_storage_paths(root, *(root / prefix for prefix in _ROOTS[category])):
            for path, info, parts in _entries(paths, category):
                name = path.relative_to(root).as_posix()
                try:
                    if path.is_symlink() or not path.is_file() or not _is_under(path, root):
                        continue
                    if _reason(path, parts, states=states, kept_operation=kept_operation):
                        continue
                    path.unlink()
                    freed += info.st_size
                    removed += 1
                except PermissionError:
                    skipped.append({"path": name, "reason": "文件正在使用或暂不可写，已保留；请关闭相关任务后重试。"})
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    skipped.append({"path": name, "reason": str(exc)})
    return {"deleted_files": removed, "freed_bytes": freed, "skipped": skipped}
