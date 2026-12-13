"""Bounded result caches with isolated reads and single-flight computation.

Mutable values are pickled on store and unpickled on every hit, so callers can
never mutate a shared cached object in either direction. While one caller computes
a key, concurrent callers wait on the flight and share the result instead of
duplicating the work (used by the overview/graph/assistant caches and the
background refresher). Large compressible snapshots use compact pickle bytes.
"""

from __future__ import annotations

import pickle
import threading
import zlib
from collections import OrderedDict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any


_COMPRESS_AT_BYTES = 128 * 1024


@dataclass(frozen=True, slots=True)
class _VersionedKey:
    scope: Any
    version: Any


@dataclass(frozen=True, slots=True)
class _Payload:
    data: bytes
    raw_size: int
    metadata: bytes | None = None

    @property
    def stored_size(self) -> int:
        return len(self.data) if self.metadata is None else self.raw_size

    def load(self) -> Any:
        if self.metadata is not None:
            return self.data, pickle.loads(self.metadata)
        if len(self.data) < self.raw_size:
            return pickle.loads(zlib.decompress(self.data, bufsize=self.raw_size))
        return pickle.loads(self.data)


class _Flight:
    __slots__ = ("event", "error", "payload", "order")

    def __init__(self, order: int) -> None:
        self.event = threading.Event()
        self.error: BaseException | None = None
        self.payload: _Payload | None = None
        self.order = order


class ResultCache:
    def __init__(self, limit: int, *, max_bytes: int | None = None) -> None:
        self._limit = max(1, int(limit))
        self._max_bytes = None if max_bytes is None else max(0, int(max_bytes))
        self._bytes = 0
        self._entries: OrderedDict[Any, _Payload] = OrderedDict()
        self._versions: dict[Any, tuple[_VersionedKey, int]] = {}
        self._flight_order = 0
        self._flights: dict[Any, _Flight] = {}
        self._lock = threading.Lock()

    def get_or_compute(self, key: Any, compute: Callable[[], Any]) -> Any:
        with self._lock:
            cached = self._entries.get(key)
            if cached is not None:
                self._entries.move_to_end(key)
            else:
                flight = self._flights.get(key)
                owner = flight is None
                if owner:
                    self._flight_order += 1
                    flight = _Flight(self._flight_order)
                    self._flights[key] = flight
        if cached is not None:
            return cached.load()
        if not owner:
            flight.event.wait()
            if flight.error is not None:
                raise flight.error
            # Callers already waiting for this flight can also read an oversized value.
            return flight.payload.load()

        try:
            result = compute()
            # The versioned read helper returns a missing stamp if its source changed.
            retain = not isinstance(key, _VersionedKey) or result[1] is not None
            payload = self._encode(result, allow_compression=retain)
            with self._lock:
                if retain:
                    self._store(key, payload, flight.order)
                if self._flights.get(key) is flight:
                    del self._flights[key]
                    flight.payload = payload
                    flight.event.set()
            return result
        except BaseException as exc:
            with self._lock:
                if self._flights.get(key) is flight:
                    del self._flights[key]
                    flight.error = exc
                    flight.event.set()
            raise

    def put(self, key: Any, value: Any) -> None:
        payload = self._encode(value)
        with self._lock:
            self._store(key, payload)

    def _encode(self, value: Any, *, allow_compression: bool = True) -> _Payload:
        # A validated JSON body is already immutable. In byte-bounded caches
        # keep it directly when it fits in a quarter of the budget. Its version
        # or freshness marker is still isolated for each reader.
        if (self._max_bytes is not None and type(value) is tuple and len(value) == 2
                and type(value[0]) is bytes and len(value[0]) <= self._max_bytes // 4):
            body, marker = value
            metadata = pickle.dumps(marker, pickle.HIGHEST_PROTOCOL)
            return _Payload(body, len(body) + len(metadata), metadata)
        raw = pickle.dumps(value, pickle.HIGHEST_PROTOCOL)
        size = len(raw)
        if (allow_compression and size >= _COMPRESS_AT_BYTES
                and (self._max_bytes is None or size <= self._max_bytes)):
            packed = zlib.compress(raw, level=1)
            if len(packed) <= size // 2:
                return _Payload(packed, size)
        return _Payload(raw, size)

    def _drop(self, key: Any) -> None:
        previous = self._entries.pop(key, None)
        if previous is not None:
            self._bytes -= previous.stored_size
            if isinstance(key, _VersionedKey):
                self._versions.pop(key.scope, None)

    def _store(self, key: Any, payload: _Payload, order: int = 0) -> None:
        """Called under the lock. The budget covers retained bytes and caps each raw value."""
        if isinstance(key, _VersionedKey):
            previous = self._versions.get(key.scope)
            if previous is not None:
                previous_key, previous_order = previous
                if previous_order > order:
                    return
                self._drop(previous_key)
        else:
            self._drop(key)
        if self._max_bytes is not None and payload.raw_size > self._max_bytes:
            return
        self._entries[key] = payload
        if isinstance(key, _VersionedKey):
            self._versions[key.scope] = key, order
        self._bytes += payload.stored_size
        while (len(self._entries) > self._limit
               or self._max_bytes is not None and self._bytes > self._max_bytes):
            self._drop(next(iter(self._entries)))

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._versions.clear()
            self._bytes = 0


def get_or_compute_versioned(
    cache: ResultCache,
    key: Any,
    token: Callable[[], Any],
    compute: Callable[[], Any],
) -> Any:
    """Versioned read cache on top of ``ResultCache.get_or_compute``.

    ``token`` is read before the lookup and after computing. The lookup token
    belongs to this flight key, so another check before computing is redundant.
    The value is only reused when the final reading agrees and the caller matches
    the token under which it was stored.  A ``None`` token (or any token
    failure) bypasses the cache entirely. A validated replacement releases the
    previous cached version for the same key.
    """
    try:
        current = token()
    except Exception:
        return compute()
    if current is None:
        return compute()
    entry_key = _VersionedKey(key, current)
    try:
        hash(entry_key)
    except Exception:
        return compute()

    def run() -> tuple:
        value = compute()
        try:
            after = token()
        except Exception:
            return value, None
        return value, after if after == current else None

    value, stored = cache.get_or_compute(entry_key, run)
    if stored != current:
        return compute()
    return value


def cache_values(value: object, *, _memo: dict | None = None) -> tuple | object:
    """Build an in-memory key from the requested values, without hashing content.

    The supplied memo holds only this outer object. Child reuse is call-local.
    """
    if _memo is not None and id(value) in _memo and _memo[id(value)][0] is value:
        return _memo[id(value)][1]
    children: dict[int, tuple[object, tuple]] = {}
    reuse_children = True

    def sort_repr(item: object) -> str:
        nonlocal reuse_children
        item_type = type(item)
        if not (item_type is str or item_type is int or item_type is float
                or item_type is bool or item_type is bytes or item_type is complex
                or item is None):
            # Custom repr or iteration can mutate an already converted child.
            reuse_children = False
            children.clear()
        return repr(item)

    def convert(item: object) -> tuple | object:
        nonlocal reuse_children
        item_type = type(item)
        if (item_type is str or item_type is int or item_type is float
                or item_type is bool or item_type is bytes or item_type is complex
                or item is None):
            return item
        if not (item_type is dict or item_type is list or item_type is tuple
                or item_type is set or item_type is frozenset):
            reuse_children = False
            children.clear()
            if isinstance(item, Mapping):
                item_type = dict
            elif isinstance(item, (list, tuple)):
                item_type = list
            elif isinstance(item, (set, frozenset)):
                item_type = set
            else:
                return item
        if reuse_children:
            cached = children.get(id(item))
            if cached is not None and cached[0] is item:
                return cached[1]
        if item_type is dict:
            result = tuple((key, convert(child)) for key, child in sorted(
                item.items(), key=lambda pair: sort_repr(pair[0])))
        elif item_type is list or item_type is tuple:
            result = tuple(convert(child) for child in item)
        else:
            result = tuple(sorted(item, key=sort_repr))
        if reuse_children:
            children[id(item)] = (item, result)
        return result

    result = convert(value)
    if _memo is not None:
        _memo[id(value)] = (value, result)
    return result
