from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path, PurePosixPath, PureWindowsPath

from backend.file_access import ControlledFileForbidden, resolve_controlled_path
from question_bank.database.paths import project_data_root
from question_bank.services.file_cache import (
    cached_asset_resolution,
    is_within,
    memoized_resolve,
    resolve_existing_file,
)

DEFAULT_SEARCH_SUBDIRS = (
    "question_bank/raw_papers",
    "question_bank/extracted_images",
    "question_bank/previews",
)


class AmbiguousQuestionBankAssetPathError(ValueError):
    pass


class UncontrolledQuestionBankAssetPathError(ValueError):
    pass


def resolve_question_bank_asset_path(
    path_value: object,
    *,
    data_root: str | Path | None = None,
    search_subdirs: Iterable[str] | None = None,
) -> Path:
    root = (
        memoized_resolve(Path(data_root))
        if data_root is not None
        else memoized_resolve(project_data_root())
    )
    subdirs = tuple(search_subdirs or DEFAULT_SEARCH_SUBDIRS)
    text = str(path_value or "").strip()
    return cached_asset_resolution(
        saved_path=text,
        data_root=root,
        search_subdirs=subdirs,
        resolve=lambda: _resolve_asset_path(text, root=root, subdirs=subdirs),
        check_candidates=lambda cs: _unique_existing_files(cs, root=root),
    )


def _resolve_asset_path(
    text: str, *, root: Path, subdirs: tuple[str, ...]
) -> tuple[Path, str, tuple[Path, ...]]:
    stored = Path(text)
    if ".." in stored.parts:
        raise UncontrolledQuestionBankAssetPathError(
            "question-bank asset path cannot traverse outside the data root"
        )
    try:
        candidate = resolve_controlled_path(text, root=root, data_root=root) if text else root
    except ControlledFileForbidden:
        candidate = None
    exact = _resolve_existing_file(candidate) if candidate is not None else None
    if exact is not None and is_within(exact, root):
        return exact, "direct", (candidate,)
    absolute_reference = PureWindowsPath(text).is_absolute() or PurePosixPath(text).is_absolute()
    if (absolute_reference and candidate is not None) or (
        stored.is_absolute() and _resolve_existing_file(stored) is not None
    ):
        raise UncontrolledQuestionBankAssetPathError(
            "question-bank asset has no exact file in the data root"
        )

    filename = stored.name
    fallback: list[Path] = []
    if filename:
        for subdir in subdirs:
            search_root = (root / subdir).resolve(strict=False)
            if not is_within(search_root, root):
                raise UncontrolledQuestionBankAssetPathError(
                    "question-bank search root is outside the data root"
                )
            if search_root.exists():
                fallback.extend(search_root.rglob(filename))
    matches = _unique_existing_files(fallback, root=root)
    if len(matches) == 1:
        return matches[0], "fallback", (candidate,) if candidate is not None else ()
    if len(matches) > 1:
        raise AmbiguousQuestionBankAssetPathError(text)
    if absolute_reference or candidate is None:
        raise UncontrolledQuestionBankAssetPathError(
            "question-bank asset path could not be remapped inside the data root"
        )
    return candidate, "none", (candidate,)


def _resolve_existing_file(value: Path) -> Path | None:
    return resolve_existing_file(value)


def _unique_existing_files(values: Iterable[Path], *, root: Path) -> list[Path]:
    unique: set[Path] = set()
    for value in values:
        resolved = _resolve_existing_file(value)
        if resolved is not None and is_within(resolved, root):
            unique.add(resolved)
    return sorted(unique, key=lambda item: str(item).lower())


__all__ = [
    "AmbiguousQuestionBankAssetPathError",
    "UncontrolledQuestionBankAssetPathError",
    "resolve_question_bank_asset_path",
]
