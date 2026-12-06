"""Atomic file replacement for question-bank state and published assets."""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any, Literal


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


@contextmanager
def _atomic_writer(path: Path, mode: Literal["w", "wb"]) -> Iterator[IO[Any]]:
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
            encoding = "utf-8" if mode == "w" else None
            with os.fdopen(descriptor, mode, encoding=encoding) as handle:
                yield handle
                handle.flush()
                os.fsync(handle.fileno())
            replace_with_retry(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def write_bytes_atomic(path: Path, data: bytes) -> None:
    write_byte_chunks_atomic(path, (data,))


def write_byte_chunks_atomic(path: Path, chunks: Iterable[bytes]) -> None:
    with _atomic_writer(path, "wb") as handle:
        for chunk in chunks:
            handle.write(chunk)


def write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    with _atomic_writer(path, "w") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
