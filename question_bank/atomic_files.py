"""Atomic file replacement for question-bank state and published assets."""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def replace_with_retry(source: Path, destination: Path) -> None:
    """Replace atomically, retrying temporary Windows file scanner locks.

    Only permission errors are retried. After 12 attempts (3 seconds of total
    waiting), the original error is raised; callers own temporary-file cleanup.
    """
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(source, destination):
        for attempt in range(12):
            try:
                os.replace(source, destination)
                return
            except PermissionError:
                if attempt == 11:
                    raise
                time.sleep(min(0.05 * (attempt + 1), 0.4))


def write_bytes_atomic(path: Path, data: bytes) -> None:
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(path) as storage_temporary:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
        )
        temporary = Path(temporary_name)
        storage_temporary.append(temporary)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            replace_with_retry(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(path) as storage_temporary:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=str(path.parent),
        )
        temporary = Path(temporary_name)
        storage_temporary.append(temporary)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            replace_with_retry(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
