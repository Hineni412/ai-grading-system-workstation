"""In-process notifications for committed task changes."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from threading import Lock

TaskUpdate = tuple[str, int | str] | tuple[str, str, int | str]
_Listener = Callable[[TaskUpdate | None], None]


class TaskUpdates:
    def __init__(self) -> None:
        self._lock = Lock()
        self._listeners: set[_Listener] = set()
        self._closed = False

    @contextmanager
    def listen(self, listener: _Listener) -> Iterator[None]:
        with self._lock:
            if self._closed:
                listener(None)
            else:
                self._listeners.add(listener)
        try:
            yield
        finally:
            with self._lock:
                self._listeners.discard(listener)

    def publish(self, update: TaskUpdate) -> None:
        with self._lock:
            for listener in self._listeners:
                listener(update)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for listener in self._listeners:
                listener(None)
            self._listeners.clear()
