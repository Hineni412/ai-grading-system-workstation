"""Job attachment exports are loaded when a caller asks for them."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .service import JobFileNotFound, JobFileService, JobFileUnavailable

__all__ = [
    "JobFileNotFound",
    "JobFileService",
    "JobFileUnavailable",
]


def __getattr__(name: str):
    if name in __all__:
        from . import service
        return getattr(service, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
