"""Read and publish repair metadata kept alongside a stable facet catalog."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal


_OFFSET_FIELD = 'catalog_offset'
_HEADER = b'{"catalog_offset":"'
_OFFSET_DIGITS = 10
_CATALOG_KEY = b'"facet_catalog":'
_EMPTY_CATALOG = b'null}}'
_BLOCK_BYTES = 4096
_PADDING = b' ' * 16


def _decode(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw)
    except ValueError:
        return {'basis': raw.decode('utf-8', errors='replace')}
    if not isinstance(value, dict):
        return {}
    value.pop(_OFFSET_FIELD, None)
    return value


def _stored_prefix(row: sqlite3.Blob) -> bytes | None:
    header = row.read(len(_HEADER) + _OFFSET_DIGITS + 2)
    digits = header[len(_HEADER):len(_HEADER) + _OFFSET_DIGITS]
    if not header.startswith(_HEADER) or not digits.isdigit() or not header.endswith(b'",'):
        return None
    end = int(digits)
    if not len(header) <= end < len(row) - 2:
        return None
    row.seek(0)
    prefix = row.read(end)
    # A legacy JSON update removes this padding. Read that row as ordinary JSON.
    if prefix.endswith(_PADDING) and prefix.rstrip().endswith(_CATALOG_KEY):
        row.seek(len(row) - 2)
        if row.read(2) == b'}}':
            return prefix
    return None


def _without_catalog(metadata: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    previews = metadata.get('previews')
    return metadata, previews.pop('facet_catalog', None) if isinstance(previews, dict) else None


def read_repair_row_basis(store: sqlite3.Connection, *,
                          database: Literal['main', 'proj'] = 'main') -> tuple[dict[str, Any], bool]:
    """Read metadata without materializing the catalog on the usual path."""
    table = 'proj.repair_row_basis' if database == 'proj' else 'repair_row_basis'
    if store.execute(f'SELECT 1 FROM {table} WHERE id=1').fetchone() is None:
        return {}, False
    with store.blobopen('repair_row_basis', 'basis', 1, readonly=True, name=database) as row:
        prefix = _stored_prefix(row)
        if prefix is not None:
            metadata, _ = _without_catalog(_decode(prefix + _EMPTY_CATALOG))
            return metadata, True
        row.seek(0)
        metadata, catalog = _without_catalog(_decode(row.read()))
        return metadata, catalog is not None


def _prefix(metadata: dict[str, Any], *, offset: int) -> bytes:
    fields = {_OFFSET_FIELD: f'{offset:0{_OFFSET_DIGITS}d}', **metadata}
    fields['previews'] = {**fields.pop('previews', {}), 'facet_catalog': None}
    return json.dumps(fields, ensure_ascii=False, separators=(',', ':')).encode()[:-len(_EMPTY_CATALOG)]


def write_repair_row_basis(store: sqlite3.Connection, metadata: dict[str, Any], *,
                           facet_catalog: dict[str, Any] | None = None) -> None:
    """Publish metadata, retaining the existing catalog when none is supplied."""
    if not store.in_transaction:
        store.execute('BEGIN IMMEDIATE')
    catalog = (json.dumps(facet_catalog, ensure_ascii=False, separators=(',', ':')).encode()
               if facet_catalog is not None else None)
    if catalog is None and store.execute('SELECT 1 FROM repair_row_basis WHERE id=1').fetchone() is not None:
        with store.blobopen('repair_row_basis', 'basis', 1) as row:
            previous = _stored_prefix(row)
            if previous is not None:
                # Keep the original TEXT value and catalog bytes. JSON readers can
                # still open the whole document, including older releases.
                prefix = _prefix(metadata, offset=len(previous))
                if len(prefix) + len(_PADDING) <= len(previous):
                    padded = prefix.ljust(len(previous))
                    for start in range(0, len(previous), _BLOCK_BYTES):
                        block = padded[start:start + _BLOCK_BYTES]
                        if block != previous[start:start + _BLOCK_BYTES]:
                            row.seek(start)
                            row.write(block)
                    return
                row.seek(len(previous))
                catalog = row.read()[:-2]
            else:
                row.seek(0)
                _, legacy_catalog = _without_catalog(_decode(row.read()))
                if legacy_catalog is not None:
                    catalog = json.dumps(legacy_catalog, ensure_ascii=False, separators=(',', ':')).encode()
    if catalog is None:
        text = json.dumps(metadata, ensure_ascii=False)
    else:
        size = len(_prefix(metadata, offset=0)) + len(_PADDING)
        offset = ((size + _BLOCK_BYTES - 1) // _BLOCK_BYTES) * _BLOCK_BYTES
        text = (_prefix(metadata, offset=offset).ljust(offset) + catalog + b'}}').decode()
    store.execute('INSERT OR REPLACE INTO repair_row_basis VALUES (1, ?)', (text,))
