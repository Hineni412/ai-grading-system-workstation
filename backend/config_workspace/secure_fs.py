from __future__ import annotations

import contextlib
import ctypes
import json
import os
import stat
import uuid
from collections.abc import Iterable, Iterator, Mapping
from io import BufferedReader
from pathlib import Path
from typing import Any

_WINDOWS_PLATFORM = os.name == "nt"


class SecureFilesystemError(RuntimeError):
    pass


class SecureFilesystemUnsupportedError(SecureFilesystemError):
    def __init__(self) -> None:
        super().__init__("secure filesystem is unsupported on this platform")


def _require_windows() -> None:
    if not _WINDOWS_PLATFORM:
        raise SecureFilesystemUnsupportedError()


def is_reparse_path(path: Path) -> bool:
    """Inspect a configuration path; propagate inspection errors except missing files."""
    try:
        metadata = os.lstat(path)
    except FileNotFoundError:
        return False
    return _is_reparse(metadata)


def _is_reparse(metadata: os.stat_result) -> bool:
    if stat.S_ISLNK(metadata.st_mode):
        return True
    attributes = int(getattr(metadata, "st_file_attributes", 0))
    flag = int(getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    return bool(flag and attributes & flag)


def _root_components(path: Path) -> tuple[Path, ...]:
    anchor = Path(path.anchor)
    if not path.is_absolute() or not path.anchor:
        raise SecureFilesystemError("trusted root must be absolute")
    components = [anchor]
    current = anchor
    for part in path.parts[1:]:
        current = current / part
        components.append(current)
    return tuple(components)


class _WindowsWriter:
    def __init__(self, handle: int) -> None:
        self._handle = handle

    def write(self, content: bytes) -> int:
        payload = bytes(content)
        _win_write_all(self._handle, payload)
        return len(payload)

    def flush(self) -> None:
        if not _FlushFileBuffers(self._handle):
            _raise_last_windows_error()


class SecureRootFilesystem:
    """Handle-anchored file operations below one trusted, physical root."""

    def __init__(self, root: Path) -> None:
        _require_windows()
        raw = str(root)
        if raw.startswith("\\\\?\\UNC\\"):
            raw = "\\\\" + raw[8:]
        elif raw.startswith("\\\\?\\"):
            raw = raw[4:]
        self.root = Path(os.path.abspath(raw))
        initial_state = self._inspect_root_components()
        self._before_handle_use("root_initialize", self.root)
        self._initialize_trusted_root(initial_state)

    def _before_handle_use(self, operation: str, path: Path) -> None:
        """Internal checkpoint used by race regression tests."""

    def _inspect_root_components(self) -> dict[Path, int | None]:
        state: dict[Path, int | None] = {}
        missing_started = False
        for component in _root_components(self.root):
            if missing_started:
                state[component] = None
                continue
            try:
                metadata = os.lstat(component)
            except FileNotFoundError:
                missing_started = True
                state[component] = None
                continue
            except OSError:
                raise SecureFilesystemError("trusted root inspection failed") from None
            if _is_reparse(metadata):
                raise SecureFilesystemError(
                    "trusted root contains a reparse point"
                )
            if not stat.S_ISDIR(metadata.st_mode):
                raise SecureFilesystemError(
                    "trusted root component is not a directory"
                )
            state[component] = int(metadata.st_ino)
        return state

    def _initialize_trusted_root(
        self,
        initial_state: Mapping[Path, int | None],
    ) -> None:
        components = _root_components(self.root)
        handles: list[int] = []
        final_path = ""
        final_identity = 0
        try:
            for component in components:
                first_identity = initial_state.get(component)
                if first_identity is not None:
                    try:
                        metadata = os.lstat(component)
                    except OSError:
                        raise SecureFilesystemError(
                            "trusted root ancestry changed"
                        ) from None
                    if _is_reparse(metadata):
                        raise SecureFilesystemError(
                            "trusted root contains a reparse point"
                        )
                    if not stat.S_ISDIR(metadata.st_mode):
                        raise SecureFilesystemError(
                            "trusted root component is not a directory"
                        )
                    expected_identity = first_identity
                    if int(metadata.st_ino) != expected_identity:
                        raise SecureFilesystemError(
                            "trusted root component identity changed"
                        )
                else:
                    try:
                        os.lstat(component)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        raise SecureFilesystemError(
                            "trusted root inspection failed"
                        ) from None
                    else:
                        raise SecureFilesystemError(
                            "trusted root component appeared before secure creation"
                        )
                    self._before_handle_use("root_mkdir", component)
                    try:
                        os.lstat(component)
                    except FileNotFoundError:
                        pass
                    except OSError:
                        raise SecureFilesystemError(
                            "trusted root inspection failed"
                        ) from None
                    else:
                        raise SecureFilesystemError(
                            "trusted root component appeared before secure creation"
                        )
                    if not _CreateDirectoryW(str(component), None):
                        raise SecureFilesystemError(
                            "secure trusted root creation failed"
                        )
                    try:
                        created = os.lstat(component)
                    except OSError:
                        raise SecureFilesystemError(
                            "trusted root creation could not be verified"
                        ) from None
                    if _is_reparse(created):
                        raise SecureFilesystemError(
                            "trusted root creation produced a reparse point"
                        )
                    if not stat.S_ISDIR(created.st_mode):
                        raise SecureFilesystemError(
                            "trusted root creation produced a non-directory"
                        )
                    expected_identity = int(created.st_ino)
                handle = _win_create_file(
                    component,
                    _FILE_READ_ATTRIBUTES,
                    _FILE_SHARE_READ | _FILE_SHARE_WRITE,
                    _OPEN_EXISTING,
                    _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
                )
                try:
                    information = _win_information(handle)
                    if information.dwFileAttributes & _FILE_ATTRIBUTE_REPARSE_POINT:
                        raise SecureFilesystemError(
                            "trusted root handle is a reparse point"
                        )
                    if not information.dwFileAttributes & _FILE_ATTRIBUTE_DIRECTORY:
                        raise SecureFilesystemError(
                            "trusted root handle is not a directory"
                        )
                    handle_identity = (
                        int(information.nFileIndexHigh) << 32
                    ) | int(information.nFileIndexLow)
                    handle_final = _win_final_path(handle)
                    expected_final = os.path.normcase(
                        os.path.normpath(os.path.abspath(str(component)))
                    )
                    if (
                        handle_identity != expected_identity
                        or handle_final != expected_final
                    ):
                        raise SecureFilesystemError(
                            "trusted root component identity changed"
                        )
                except Exception:
                    _CloseHandle(handle)
                    raise
                handles.append(handle)
                final_path = handle_final
                final_identity = handle_identity
            if not final_path or final_identity <= 0:
                raise SecureFilesystemError("trusted root could not be established")
            self._root_final = final_path
            self._root_identity = final_identity
        finally:
            for handle in reversed(handles):
                _CloseHandle(handle)

    def ensure_directory(self, path: Path) -> None:
        _require_windows()
        clean = self._clean_path(path)
        relative = self._relative(clean)
        current = self.root
        for part in relative.parts:
            child = current / part
            if child.exists() or is_reparse_path(child):
                self._validate_static_component(child, directory=True)
                current = child
                continue
            snapshot = self._snapshot(current, include_leaf=True)
            self._before_handle_use("mkdir", child)
            with self._windows_parent_guards(child, snapshot):
                if not _CreateDirectoryW(str(child), None):
                    error = ctypes.get_last_error()
                    if error != _ERROR_ALREADY_EXISTS:
                        raise SecureFilesystemError("secure directory creation failed")
            self._validate_static_component(child, directory=True)
            current = child

    @contextlib.contextmanager
    def create_exclusive(self, path: Path, *, readable: bool = False) -> Iterator[Any]:
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(path):
            _require_windows()
            clean = self._clean_path(path)
            snapshot = self._snapshot(clean, include_leaf=False)
            self._before_handle_use("create", clean)
            with self._windows_parent_guards(clean, snapshot) as guards:
                handle = _win_create_file(
                    clean,
                    _GENERIC_WRITE | _FILE_READ_ATTRIBUTES | (_GENERIC_READ if readable else 0),
                    _FILE_SHARE_READ if readable else _FILE_SHARE_READ | _FILE_SHARE_WRITE,
                    _CREATE_NEW,
                    _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT,
                )
                try:
                    self._validate_windows_handle(
                        handle,
                        clean,
                        guards.root_final,
                        expected_identity=None,
                        directory=False,
                    )
                except BaseException:
                    _CloseHandle(handle)
                    raise
                if readable:
                    with _buffered_handle(handle, "r+b") as stream:
                        yield stream
                        stream.flush()
                        os.fsync(stream.fileno())
                else:
                    try:
                        writer = _WindowsWriter(handle)
                        yield writer
                        writer.flush()
                    finally:
                        _CloseHandle(handle)

    def read_bytes(self, path: Path, *, max_bytes: int | None = None) -> bytes:
        try:
            with self.open_read(path, max_bytes=max_bytes) as stream:
                return stream.read()
        except OSError as exc:
            raise SecureFilesystemError("secure file read failed") from exc

    @contextlib.contextmanager
    def open_read(
        self, path: Path, *, max_bytes: int | None = None, stable: bool = False,
    ) -> Iterator[BufferedReader]:
        """Read from the verified file handle while its parent guards are held."""
        _require_windows()
        clean = self._clean_path(path)
        snapshot = self._snapshot(clean, include_leaf=True)
        self._before_handle_use("read", clean)
        with self._windows_parent_guards(clean, snapshot) as guards:
            with self._open_guarded_file(
                clean, guards, snapshot[self._key(clean)], max_bytes, stable=stable,
            ) as stream:
                yield stream

    def read_sibling_files(self, paths: Iterable[Path]) -> Iterator[bytes]:
        try:
            with contextlib.closing(self.open_sibling_files(paths)) as streams:
                for stream in streams:
                    yield stream.read()
        except OSError as exc:
            raise SecureFilesystemError("secure file read failed") from exc

    def require_sibling_files(self, directory: Path, names: Iterable[str]) -> None:
        """Check the inventory in one guarded listing. File reads still validate each handle."""
        _require_windows()
        remaining = set(names)
        if not remaining:
            return
        parent = self._clean_path(directory)
        snapshot = self._snapshot(parent, include_leaf=True)
        # Only match actual directory entries. Never follow a supplied name or a reparse point.
        with self._windows_parent_guards(parent / "*", snapshot), os.scandir(parent) as entries:
            for entry in entries:
                if entry.name not in remaining:
                    continue
                info = entry.stat(follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or _is_reparse(info):
                    raise SecureFilesystemError("controlled file is not a regular file")
                remaining.remove(entry.name)
                if not remaining:
                    return
        raise SecureFilesystemError("controlled file is missing")

    def open_sibling_files(self, paths: Iterable[Path]) -> Iterator[BufferedReader]:
        """Keep one set of parent handles open while reading files from one directory."""
        _require_windows()
        clean_paths = [self._clean_path(path) for path in paths]
        if not clean_paths:
            return
        first = clean_paths[0]
        if any(path.parent != first.parent for path in clean_paths):
            raise SecureFilesystemError("files do not share a controlled directory")
        snapshot = self._snapshot(first, include_leaf=False)
        with self._windows_parent_guards(first, snapshot) as guards:
            for path in clean_paths:
                try:
                    identity = int(os.lstat(path).st_ino)
                except OSError:
                    raise SecureFilesystemError("controlled path component is missing") from None
                self._before_handle_use("read", path)
                # Open without traversing a reparse leaf and validate its identity and type.
                with self._open_guarded_file(path, guards, identity) as stream:
                    yield stream

    @contextlib.contextmanager
    def _open_guarded_file(
        self, path: Path, guards: _WindowsGuards, identity: int,
        max_bytes: int | None = None, *, stable: bool = False,
    ) -> Iterator[BufferedReader]:
        share = _FILE_SHARE_READ
        if not stable:
            share |= _FILE_SHARE_WRITE | _FILE_SHARE_DELETE
        handle = _win_create_file(
            path,
            _GENERIC_READ | _FILE_READ_ATTRIBUTES,
            share,
            _OPEN_EXISTING,
            _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT,
        )
        try:
            self._validate_windows_handle(
                handle, path, guards.root_final, expected_identity=identity, directory=False,
            )
            if max_bytes is not None:
                clean_limit = int(max_bytes)
                if clean_limit <= 0:
                    raise ValueError("max_bytes must be positive")
                information = _win_information(handle)
                file_size = (
                    int(information.nFileSizeHigh) << 32
                ) | int(information.nFileSizeLow)
                if file_size > clean_limit:
                    raise SecureFilesystemError("secure file exceeds size limit")
        except BaseException:
            _CloseHandle(handle)
            raise
        with _buffered_handle(handle, "rb") as stream:
            yield stream

    def read_text(
        self,
        path: Path,
        *,
        encoding: str = "utf-8",
        max_bytes: int | None = None,
    ) -> str:
        try:
            return self.read_bytes(path, max_bytes=max_bytes).decode(encoding)
        except UnicodeError:
            raise SecureFilesystemError("secure text decode failed") from None

    def atomic_write_bytes(self, path: Path, content: bytes) -> None:
        self.atomic_write_chunks(path, (bytes(content),))

    def atomic_write_chunks(self, path: Path, chunks: Iterable[bytes]) -> None:
        with self.atomic_writer(path) as writer:
            for chunk in chunks:
                writer.write(chunk)

    @contextlib.contextmanager
    def atomic_writer(self, path: Path) -> Iterator[_WindowsWriter]:
        """Publish the streamed file only after the writer finishes successfully."""
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(path) as storage_temporary:
            _require_windows()
            clean = self._clean_path(path)
            snapshot = self._snapshot(clean, include_leaf=True, allow_missing_leaf=True)
            self._before_handle_use("atomic_write", clean)
            with self._windows_parent_guards(clean, snapshot) as guards:
                self._reject_windows_reparse_leaf(clean, guards.root_final)
                temporary = clean.parent / f".{clean.name}.{uuid.uuid4().hex}.tmp"
                storage_temporary.append(temporary)
                handle = _win_create_file(
                    temporary,
                    _GENERIC_WRITE | _DELETE | _FILE_READ_ATTRIBUTES,
                    _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
                    _CREATE_NEW,
                    _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT,
                )
                renamed = False
                primary_error: BaseException | None = None
                try:
                    self._validate_windows_handle(
                        handle,
                        temporary,
                        guards.root_final,
                        expected_identity=None,
                        directory=False,
                    )
                    yield _WindowsWriter(handle)
                    if not _FlushFileBuffers(handle):
                        _raise_last_windows_error()
                    _win_rename_handle(handle, clean)
                    renamed = True
                except BaseException as error:
                    primary_error = error
                    raise
                finally:
                    cleanup_error: BaseException | None = None
                    if not renamed:
                        try:
                            _win_delete_handle(handle)
                        except BaseException as error:
                            cleanup_error = error
                    try:
                        _CloseHandle(handle)
                    except BaseException as error:
                        if cleanup_error is None:
                            cleanup_error = error
                    if primary_error is None and cleanup_error is not None:
                        raise cleanup_error

    def write_json_atomic(self, path: Path, payload: Mapping[str, Any]) -> None:
        serialized = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        self.atomic_write_bytes(path, serialized.encode("utf-8"))

    def replace(self, source: Path, destination: Path) -> None:
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(source, destination):
            _require_windows()
            clean_source = self._clean_path(source)
            clean_destination = self._clean_path(destination)
            source_snapshot = self._snapshot(clean_source, include_leaf=True)
            destination_snapshot = self._snapshot(
                clean_destination,
                include_leaf=True,
                allow_missing_leaf=True,
            )
            self._before_handle_use("replace", clean_source)
            with contextlib.ExitStack() as stack:
                source_guards = stack.enter_context(
                    self._windows_parent_guards(clean_source, source_snapshot)
                )
                destination_guards = stack.enter_context(
                    self._windows_parent_guards(clean_destination, destination_snapshot)
                )
                if source_guards.root_final != destination_guards.root_final:
                    raise SecureFilesystemError("replace roots differ")
                self._reject_windows_reparse_leaf(
                    clean_destination,
                    destination_guards.root_final,
                )
                handle = _win_create_file(
                    clean_source,
                    _DELETE | _FILE_READ_ATTRIBUTES,
                    _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
                    _OPEN_EXISTING,
                    _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT,
                )
                try:
                    self._validate_windows_handle(
                        handle,
                        clean_source,
                        source_guards.root_final,
                        expected_identity=source_snapshot.get(self._key(clean_source)),
                        directory=False,
                    )
                    _win_rename_handle(handle, clean_destination)
                finally:
                    _CloseHandle(handle)

    def unlink_many(self, paths: Iterable[Path]) -> None:
        from backend.files.storage_ledger import track_storage_files
        paths = tuple(paths)
        with track_storage_files(*paths):
            _require_windows()
            clean_paths = tuple(dict.fromkeys(self._clean_path(path) for path in paths))
            if not clean_paths:
                return
            snapshots = {
                path: self._snapshot(path, include_leaf=True, allow_missing_leaf=True)
                for path in clean_paths
            }
            self._before_handle_use("unlink_many", clean_paths[0])
            opened: list[int] = []
            with contextlib.ExitStack() as stack:
                root_final: str | None = None
                try:
                    for path in clean_paths:
                        guards = stack.enter_context(
                            self._windows_parent_guards(path, snapshots[path])
                        )
                        if root_final is None:
                            root_final = guards.root_final
                        elif guards.root_final != root_final:
                            raise SecureFilesystemError("unlink roots differ")
                        handle = _win_try_open_delete(path)
                        if handle is None:
                            continue
                        try:
                            self._validate_windows_handle(
                                handle,
                                path,
                                guards.root_final,
                                expected_identity=snapshots[path].get(self._key(path)),
                                directory=False,
                            )
                        except Exception:
                            _CloseHandle(handle)
                            raise
                        opened.append(handle)
                    for handle in opened:
                        _win_delete_handle(handle)
                finally:
                    for handle in opened:
                        _CloseHandle(handle)

    def _clean_path(self, path: Path) -> Path:
        raw = str(path)
        if os.name == "nt" and raw.startswith("\\\\?\\UNC\\"):
            raw = "\\\\" + raw[8:]
        elif os.name == "nt" and raw.startswith("\\\\?\\"):
            raw = raw[4:]
        candidate = Path(os.path.abspath(raw))
        self._relative(candidate)
        return candidate

    def _relative(self, path: Path) -> Path:
        try:
            return path.relative_to(self.root)
        except ValueError:
            raise SecureFilesystemError("path escapes trusted root") from None

    def _key(self, path: Path) -> str:
        return os.path.normcase(os.path.abspath(str(path)))

    def _snapshot(
        self,
        path: Path,
        *,
        include_leaf: bool,
        allow_missing_leaf: bool = False,
    ) -> dict[str, int]:
        relative = self._relative(path)
        parts = relative.parts if include_leaf else relative.parts[:-1]
        current = self.root
        snapshot = {self._key(self.root): self._root_identity}
        for index, part in enumerate(parts):
            current = current / part
            try:
                metadata = os.lstat(current)
            except FileNotFoundError:
                if allow_missing_leaf and index == len(parts) - 1:
                    break
                raise SecureFilesystemError("controlled path component is missing") from None
            if _is_reparse(metadata):
                raise SecureFilesystemError("controlled path contains a reparse point")
            if index < len(parts) - 1 and not stat.S_ISDIR(metadata.st_mode):
                raise SecureFilesystemError("controlled ancestor is not a directory")
            snapshot[self._key(current)] = int(metadata.st_ino)
        return snapshot

    def _validate_static_component(self, path: Path, *, directory: bool) -> None:
        self._relative(Path(os.path.abspath(str(path))))
        if is_reparse_path(path):
            raise SecureFilesystemError("controlled path contains a reparse point")
        if directory and not path.is_dir():
            raise SecureFilesystemError("controlled component is not a directory")

    @contextlib.contextmanager
    def _windows_parent_guards(
        self,
        path: Path,
        snapshot: dict[str, int],
    ) -> Iterator[_WindowsGuards]:
        handles: list[int] = []
        root_final = self._root_final
        current = self.root
        directories = [self.root]
        for part in self._relative(path).parts[:-1]:
            current = current / part
            directories.append(current)
        try:
            for directory in directories:
                handle = _win_create_file(
                    directory,
                    _FILE_READ_ATTRIBUTES,
                    _FILE_SHARE_READ | _FILE_SHARE_WRITE,
                    _OPEN_EXISTING,
                    _FILE_FLAG_BACKUP_SEMANTICS | _FILE_FLAG_OPEN_REPARSE_POINT,
                )
                handles.append(handle)
                self._validate_windows_handle(
                    handle,
                    directory,
                    root_final,
                    expected_identity=snapshot.get(self._key(directory)),
                    directory=True,
                )
            yield _WindowsGuards(handles=handles, root_final=root_final)
        finally:
            for handle in reversed(handles):
                _CloseHandle(handle)

    def _validate_windows_handle(
        self,
        handle: int,
        path: Path,
        root_final: str,
        *,
        expected_identity: int | None,
        directory: bool,
    ) -> None:
        information = _win_information(handle)
        if information.dwFileAttributes & _FILE_ATTRIBUTE_REPARSE_POINT:
            raise SecureFilesystemError("reparse handle rejected")
        is_directory = bool(information.dwFileAttributes & _FILE_ATTRIBUTE_DIRECTORY)
        if is_directory != directory:
            raise SecureFilesystemError("handle type changed")
        identity = (int(information.nFileIndexHigh) << 32) | int(
            information.nFileIndexLow
        )
        if expected_identity is not None and identity != expected_identity:
            raise SecureFilesystemError("handle identity changed")
        final = _win_final_path(handle)
        if not _windows_is_relative_to(final, root_final):
            raise SecureFilesystemError("handle escaped trusted root")

    def _reject_windows_reparse_leaf(self, path: Path, root_final: str) -> None:
        handle = _win_try_open_attributes(path)
        if handle is None:
            return
        try:
            self._validate_windows_handle(
                handle,
                path,
                root_final,
                expected_identity=None,
                directory=False,
            )
        finally:
            _CloseHandle(handle)

class _WindowsGuards:
    def __init__(self, *, handles: list[int], root_final: str) -> None:
        self.handles = handles
        self.root_final = root_final


if os.name == "nt":
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _CreateFileW = _kernel32.CreateFileW
    _CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _CreateFileW.restype = wintypes.HANDLE
    _CreateDirectoryW = _kernel32.CreateDirectoryW
    _CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
    _CreateDirectoryW.restype = wintypes.BOOL
    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    _CloseHandle.restype = wintypes.BOOL
    _WriteFile = _kernel32.WriteFile
    _WriteFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    _WriteFile.restype = wintypes.BOOL
    _FlushFileBuffers = _kernel32.FlushFileBuffers
    _FlushFileBuffers.argtypes = [wintypes.HANDLE]
    _FlushFileBuffers.restype = wintypes.BOOL
    _GetFinalPathNameByHandleW = _kernel32.GetFinalPathNameByHandleW
    _GetFinalPathNameByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    _GetFinalPathNameByHandleW.restype = wintypes.DWORD
    _GetFileInformationByHandle = _kernel32.GetFileInformationByHandle
    _SetFileInformationByHandle = _kernel32.SetFileInformationByHandle

    class _ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTimeLow", wintypes.DWORD),
            ("ftCreationTimeHigh", wintypes.DWORD),
            ("ftLastAccessTimeLow", wintypes.DWORD),
            ("ftLastAccessTimeHigh", wintypes.DWORD),
            ("ftLastWriteTimeLow", wintypes.DWORD),
            ("ftLastWriteTimeHigh", wintypes.DWORD),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    class _FileRenameInfoHeader(ctypes.Structure):
        _fields_ = [
            ("ReplaceIfExists", wintypes.BOOLEAN),
            ("RootDirectory", wintypes.HANDLE),
            ("FileNameLength", wintypes.DWORD),
            ("FileName", wintypes.WCHAR * 1),
        ]

    _GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_ByHandleFileInformation),
    ]
    _GetFileInformationByHandle.restype = wintypes.BOOL
    _SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _SetFileInformationByHandle.restype = wintypes.BOOL

    _INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
    _GENERIC_READ = 0x80000000
    _GENERIC_WRITE = 0x40000000
    _DELETE = 0x00010000
    _FILE_READ_ATTRIBUTES = 0x00000080
    _FILE_SHARE_READ = 0x00000001
    _FILE_SHARE_WRITE = 0x00000002
    _FILE_SHARE_DELETE = 0x00000004
    _CREATE_NEW = 1
    _OPEN_EXISTING = 3
    _FILE_ATTRIBUTE_DIRECTORY = 0x00000010
    _FILE_ATTRIBUTE_NORMAL = 0x00000080
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x00000400
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _ERROR_FILE_NOT_FOUND = 2
    _ERROR_PATH_NOT_FOUND = 3
    _ERROR_ALREADY_EXISTS = 183
    _FILE_RENAME_INFO_CLASS = 3
    _FILE_DISPOSITION_INFO_CLASS = 4


def _raise_last_windows_error() -> None:
    raise SecureFilesystemError(f"secure Windows operation failed ({ctypes.get_last_error()})")


def _win_create_file(
    path: Path,
    access: int,
    sharing: int,
    creation: int,
    flags: int,
) -> int:
    handle = _CreateFileW(str(path), access, sharing, None, creation, flags, None)
    if handle == _INVALID_HANDLE_VALUE:
        _raise_last_windows_error()
    return int(handle)


def _win_try_open_attributes(path: Path) -> int | None:
    handle = _CreateFileW(
        str(path),
        _FILE_READ_ATTRIBUTES,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE | _FILE_SHARE_DELETE,
        None,
        _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE:
        if ctypes.get_last_error() in {_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND}:
            return None
        _raise_last_windows_error()
    return int(handle)


def _win_try_open_delete(path: Path) -> int | None:
    handle = _CreateFileW(
        str(path),
        _DELETE | _FILE_READ_ATTRIBUTES,
        _FILE_SHARE_READ | _FILE_SHARE_WRITE,
        None,
        _OPEN_EXISTING,
        _FILE_ATTRIBUTE_NORMAL | _FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle == _INVALID_HANDLE_VALUE:
        if ctypes.get_last_error() in {_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND}:
            return None
        _raise_last_windows_error()
    return int(handle)


def _win_information(handle: int) -> Any:
    information = _ByHandleFileInformation()
    if not _GetFileInformationByHandle(handle, ctypes.byref(information)):
        _raise_last_windows_error()
    return information


def _win_final_path(handle: int) -> str:
    size = _GetFinalPathNameByHandleW(handle, None, 0, 0)
    if not size:
        _raise_last_windows_error()
    buffer = ctypes.create_unicode_buffer(size + 1)
    if not _GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0):
        _raise_last_windows_error()
    value = buffer.value
    if value.startswith("\\\\?\\UNC\\"):
        value = "\\\\" + value[8:]
    elif value.startswith("\\\\?\\"):
        value = value[4:]
    return os.path.normcase(os.path.normpath(value))


def _windows_is_relative_to(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


@contextlib.contextmanager
def _buffered_handle(handle: int, mode: str) -> Iterator[Any]:
    import msvcrt

    try:
        access = os.O_RDWR if mode == "r+b" else os.O_RDONLY
        descriptor = msvcrt.open_osfhandle(handle, access | os.O_BINARY)
    except BaseException:
        _CloseHandle(handle)
        raise
    try:
        with os.fdopen(descriptor, mode, closefd=False) as stream:
            yield stream
    finally:
        os.close(descriptor)


def _win_write_all(handle: int, content: bytes) -> None:
    view = memoryview(content)
    while view:
        chunk = bytes(view[: 1024 * 1024])
        buffer = ctypes.create_string_buffer(chunk)
        written = wintypes.DWORD()
        if not _WriteFile(handle, buffer, len(chunk), ctypes.byref(written), None):
            _raise_last_windows_error()
        if written.value <= 0:
            raise SecureFilesystemError("secure Windows write made no progress")
        view = view[written.value :]


def _win_rename_handle(handle: int, destination: Path) -> None:
    encoded = str(destination).encode("utf-16-le")
    pointer_size = ctypes.sizeof(ctypes.c_void_p)
    filename_offset = pointer_size * 2 + ctypes.sizeof(ctypes.c_uint32)
    size = ctypes.sizeof(_FileRenameInfoHeader) + len(encoded)
    buffer = ctypes.create_string_buffer(size)
    ctypes.c_ubyte.from_buffer(buffer, 0).value = 1
    ctypes.c_void_p.from_buffer(buffer, pointer_size).value = None
    ctypes.c_uint32.from_buffer(buffer, pointer_size * 2).value = len(encoded)
    ctypes.memmove(ctypes.addressof(buffer) + filename_offset, encoded, len(encoded))
    if not _SetFileInformationByHandle(
        handle,
        _FILE_RENAME_INFO_CLASS,
        buffer,
        size,
    ):
        _raise_last_windows_error()


def _win_delete_handle(handle: int) -> None:
    delete = ctypes.c_ubyte(1)
    if not _SetFileInformationByHandle(
        handle,
        _FILE_DISPOSITION_INFO_CLASS,
        ctypes.byref(delete),
        ctypes.sizeof(delete),
    ):
        _raise_last_windows_error()


__all__ = ["SecureFilesystemError", "SecureRootFilesystem"]
