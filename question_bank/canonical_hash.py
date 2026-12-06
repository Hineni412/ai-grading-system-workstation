"""Canonical JSON serialization and hashing shared by question-bank subpackages."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator


_CANONICAL_ENCODER = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"))
_COMPACT_ENCODER = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
_CHUNK_CHARS = 64 * 1024


def canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def canonical_hash(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _canonical_tokens(value: object, split_depth: int) -> Iterator[str]:
    # Split the outer checkpoint objects and arrays. Each individual record
    # still uses the fast standard-library encoder, including JSON escaping.
    if split_depth and type(value) is dict and all(isinstance(key, str) for key in value):
        yield "{"
        for index, key in enumerate(sorted(value)):
            if index:
                yield ","
            yield _CANONICAL_ENCODER.encode(key) + ":"
            yield from _canonical_tokens(value[key], split_depth - 1)
        yield "}"
    elif split_depth and type(value) in {list, tuple}:
        yield "["
        for index, item in enumerate(value):
            if index:
                yield ","
            yield _CANONICAL_ENCODER.encode(item)
        yield "]"
    else:
        yield _CANONICAL_ENCODER.encode(value)


def canonical_json_chunks(value: object, *, split_depth: int = 2) -> Iterator[bytes]:
    """Emit canonical UTF-8 in chunks without joining the checkpoint records."""
    return _utf8_chunks(_canonical_tokens(value, split_depth))


def compact_json_chunks(value: object) -> Iterator[bytes]:
    """Emit compact UTF-8 JSON in insertion order without joining the document."""
    return _utf8_chunks(_COMPACT_ENCODER.iterencode(value))


def _utf8_chunks(tokens: Iterable[str]) -> Iterator[bytes]:
    pending: list[str] = []
    length = 0
    for token in tokens:
        if length + len(token) > _CHUNK_CHARS and pending:
            yield "".join(pending).encode("utf-8")
            pending.clear()
            length = 0
        if len(token) >= _CHUNK_CHARS:
            for offset in range(0, len(token), _CHUNK_CHARS):
                yield token[offset:offset + _CHUNK_CHARS].encode("utf-8")
        else:
            pending.append(token)
            length += len(token)
    if pending:
        yield "".join(pending).encode("utf-8")


def streamed_canonical_hash(value: object) -> str:
    digest = hashlib.sha256()
    for chunk in canonical_json_chunks(value):
        digest.update(chunk)
    return digest.hexdigest()
