"""Stored JSON bodies: new rows are gzip BLOBs, TEXT rows stay compat input."""
from __future__ import annotations

import gzip
import json
from typing import Any


def encode_stored_json(text: str) -> bytes:
    return encode_stored_blob(text.encode("utf-8"))


def encode_stored_blob(data: bytes) -> bytes:
    return gzip.compress(data, compresslevel=6, mtime=0)


def stored_blob(value: bytes | memoryview) -> bytes:
    raw = bytes(value)
    if raw[:2] == bytes((0x1F, 0x8B)):
        return gzip.decompress(raw)
    return raw


def stored_json_text(value: str | bytes) -> str:
    if isinstance(value, str):
        return value
    try:
        return gzip.decompress(bytes(value)).decode("utf-8")
    except (OSError, EOFError, UnicodeDecodeError) as exc:
        raise json.JSONDecodeError(
            "stored JSON body is unreadable", repr(value), 0
        ) from exc


def load_stored_json(value: Any) -> Any:
    return json.loads(stored_json_text(value))
