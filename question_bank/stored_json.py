"""Stored JSON bodies: new rows are gzip BLOBs, TEXT rows stay compat input."""
from __future__ import annotations

import gzip
import json
from typing import Any


def encode_stored_json(text: str) -> bytes:
    return gzip.compress(text.encode("utf-8"), compresslevel=6, mtime=0)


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
