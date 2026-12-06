from __future__ import annotations

import gzip
import hashlib
import json
import re
import uuid
import zipfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.config_workspace.secure_fs import (
    SecureFilesystemError,
    SecureRootFilesystem,
)
from question_bank.canonical_hash import canonical_json, canonical_json_chunks
from question_bank.solution_evidence.contracts import FineTermResolver
from question_bank.training_criteria.combined_analysis import (
    DeferredCombinedAnalysisBundle,
)

_ARTIFACT_ID = re.compile(r"^[0-9a-f]{32}$")
_SOURCE_ID = re.compile(r"^[0-9a-f]{32}$")
_REVISION = re.compile(r"^[0-9a-f]{64}$")
_CONTENT_HASH = re.compile(r"^[0-9a-f]{64}$")
MAX_DEFERRED_ANALYSIS_BYTES = 64 * 1024 * 1024
_READ_CHUNK_BYTES = 256 * 1024
_GZIP_MAGIC = b"\x1f\x8b"
_ZIP_MAGIC = b"PK\x03\x04"
_HASH_FIELD_BYTES = len(b',"content_hash":"') + 64 + len(b'"')
_ARCHIVE_MAX_BYTES = 2 * MAX_DEFERRED_ANALYSIS_BYTES


@dataclass(frozen=True, slots=True)
class DeferredAnalysisArtifact:
    artifact_id: str
    session_id: int
    source_id: str
    source_revision: str
    curriculum_volume_id: str
    bundle: DeferredCombinedAnalysisBundle
    content_hash: str


@dataclass(frozen=True, slots=True)
class _ArchiveIndex:
    archive: zipfile.ZipFile
    failure_refs: list[str]
    request_ids: list[str]
    return_positions: list[int]

    def failure(self, index: int) -> Mapping[str, Any]:
        return self._row(f"failures/{index}.json", "source_question_ref", self.failure_refs[index])

    def request(self, index: int) -> Mapping[str, Any]:
        return self._row(f"requests/{index}.json", "request_id", self.request_ids[index])

    def _row(self, name: str, field: str, expected: str) -> Mapping[str, Any]:
        value = _read_member(self.archive, name)
        if not isinstance(value, dict) or value.get(field) != expected:
            raise ValueError("deferred analysis archive row does not match its index")
        return value


class DeferredAnalysisArtifactStore:
    """Controlled hand-off between config analysis and question-bank import."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.filesystem = SecureRootFilesystem(self.root)

    @staticmethod
    def new_artifact_id() -> str:
        return uuid.uuid4().hex

    def save(
        self,
        *,
        artifact_id: str,
        session_id: int,
        source_id: str,
        source_revision: str,
        curriculum_volume_id: str,
        bundle: DeferredCombinedAnalysisBundle,
    ) -> DeferredAnalysisArtifact:
        identity = _normalized_identity(
            artifact_id=artifact_id,
            session_id=session_id,
            source_id=source_id,
            source_revision=source_revision,
            curriculum_volume_id=curriculum_volume_id,
        )
        if bundle.curriculum_volume_id != identity[4]:
            raise ValueError("deferred analysis curriculum volume changed")
        body: dict[str, Any] = {
            "schema_version": "deferred-analysis-artifact-v1",
            "artifact_id": identity[0],
            "session_id": identity[1],
            "source_id": identity[2],
            "source_revision": identity[3],
            "curriculum_volume_id": identity[4],
            "bundle": bundle.to_checkpoint_dict(),
        }
        with self.filesystem.atomic_writer(self._path(identity[0])) as writer:
            content_hash = _write_archive(writer, body)
        return DeferredAnalysisArtifact(
            artifact_id=identity[0],
            session_id=identity[1],
            source_id=identity[2],
            source_revision=identity[3],
            curriculum_volume_id=identity[4],
            bundle=bundle,
            content_hash=content_hash,
        )

    def load(
        self,
        artifact_id: str,
        *,
        session_id: int,
        source_id: str,
        source_revision: str,
        curriculum_volume_id: str,
        expected_content_hash: str | None = None,
        resolver: FineTermResolver | None = None,
    ) -> DeferredAnalysisArtifact:
        identity = _normalized_identity(
            artifact_id=artifact_id,
            session_id=session_id,
            source_id=source_id,
            source_revision=source_revision,
            curriculum_volume_id=curriculum_volume_id,
        )
        raw_bundle, submitted_hash = self._read_checkpoint(identity, expected_content_hash)
        bundle = DeferredCombinedAnalysisBundle.from_checkpoint_dict(
            raw_bundle,
            resolver=resolver,
        )
        if bundle.curriculum_volume_id != identity[4]:
            raise ValueError("deferred analysis bundle identity changed")
        return DeferredAnalysisArtifact(
            artifact_id=identity[0],
            session_id=identity[1],
            source_id=identity[2],
            source_revision=identity[3],
            curriculum_volume_id=identity[4],
            bundle=bundle,
            content_hash=submitted_hash,
        )

    def read_checkpoint(
        self,
        artifact_id: str,
        *,
        session_id: int,
        source_id: str,
        source_revision: str,
        curriculum_volume_id: str,
        expected_content_hash: str | None = None,
    ) -> Mapping[str, Any]:
        """Read the checkpoint without reconstructing other questions' results."""
        identity = _normalized_identity(
            artifact_id=artifact_id,
            session_id=session_id,
            source_id=source_id,
            source_revision=source_revision,
            curriculum_volume_id=curriculum_volume_id,
        )
        bundle, _ = self._read_checkpoint(identity, expected_content_hash)
        if bundle.get("curriculum_volume_id") != identity[4]:
            raise ValueError("deferred analysis bundle identity changed")
        return bundle

    def read_failure_checkpoint(
        self,
        artifact_id: str,
        question_id: str,
        *,
        session_id: int,
        source_id: str,
        source_revision: str,
        curriculum_volume_id: str,
        expected_content_hash: str | None = None,
    ) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        """Read one failure and the requests that can supply its saved return."""
        identity = _normalized_identity(
            artifact_id=artifact_id,
            session_id=session_id,
            source_id=source_id,
            source_revision=source_revision,
            curriculum_volume_id=curriculum_volume_id,
        )
        with self._open_checkpoint(identity, expected_content_hash) as (bundle, _, index):
            if bundle.get("curriculum_volume_id") != identity[4]:
                raise ValueError("deferred analysis bundle identity changed")
            if index is None:
                failures = bundle.get("failures")
                failure = next((
                    row for row in failures
                    if isinstance(row, Mapping) and row.get("source_question_ref") == question_id
                ), {}) if isinstance(failures, list) else {}
                return failure, bundle
            try:
                failure_index = index.failure_refs.index(question_id)
            except ValueError:
                return {}, {}
            failure = index.failure(failure_index)
            requests = _indexed_failure_requests(index, failure)
            return failure, {"operation_id": bundle.get("operation_id"), "requests": requests}

    def _read_checkpoint(
        self, identity: tuple[str, int, str, str, str], expected_content_hash: str | None,
    ) -> tuple[Mapping[str, Any], str]:
        with self._open_checkpoint(identity, expected_content_hash) as (bundle, submitted_hash, index):
            if index is None:
                return bundle, submitted_hash
            items = _read_member(index.archive, "items.json")
            return {
                **bundle,
                "items": items,
                "failures": [index.failure(i) for i in range(len(index.failure_refs))],
                "requests": [index.request(i) for i in range(len(index.request_ids))],
            }, submitted_hash

    @contextmanager
    def _open_checkpoint(
        self, identity: tuple[str, int, str, str, str], expected_content_hash: str | None,
    ) -> Iterator[tuple[Mapping[str, Any], str, _ArchiveIndex | None]]:
        with self.filesystem.open_read(
            self._path(identity[0]),
            max_bytes=_ARCHIVE_MAX_BYTES,
        ) as stream:
            prefix = stream.peek(len(_ZIP_MAGIC))
            if prefix.startswith(_ZIP_MAGIC):
                try:
                    with zipfile.ZipFile(stream) as archive:
                        envelope, index = _read_archive_index(archive)
                        bundle, submitted_hash = self._validate_envelope(envelope, identity, expected_content_hash)
                        if {"items", "failures", "requests"}.intersection(bundle):
                            raise ValueError("deferred analysis archive bundle fields are invalid")
                        yield bundle, submitted_hash, index
                except (zipfile.BadZipFile, EOFError, NotImplementedError, zlib.error) as exc:
                    raise ValueError("deferred analysis artifact compression is invalid") from exc
                return
            if prefix.startswith(_GZIP_MAGIC):
                try:
                    with gzip.GzipFile(fileobj=stream, mode="rb") as compressed:
                        payload = json.loads(_read_checkpoint_text(compressed))
                except (OSError, EOFError, zlib.error) as exc:
                    raise ValueError("deferred analysis artifact compression is invalid") from exc
            else:
                payload = json.loads(_read_checkpoint_text(stream))
        bundle, submitted_hash = self._validate_envelope(payload, identity, expected_content_hash)
        yield bundle, submitted_hash, None

    @staticmethod
    def _validate_envelope(
        payload: object, identity: tuple[str, int, str, str, str], expected_content_hash: str | None,
    ) -> tuple[Mapping[str, Any], str]:
        if not isinstance(payload, Mapping):
            raise ValueError("deferred analysis artifact must be an object")
        expected_keys = {
            "schema_version",
            "artifact_id",
            "session_id",
            "source_id",
            "source_revision",
            "curriculum_volume_id",
            "bundle",
            "content_hash",
        }
        if set(payload) != expected_keys:
            raise ValueError("deferred analysis artifact fields are invalid")
        if payload.get("schema_version") != "deferred-analysis-artifact-v1":
            raise ValueError("deferred analysis artifact version is invalid")
        actual_identity = _normalized_identity(
            artifact_id=str(payload.get("artifact_id") or ""),
            session_id=int(payload.get("session_id")),
            source_id=str(payload.get("source_id") or ""),
            source_revision=str(payload.get("source_revision") or ""),
            curriculum_volume_id=str(payload.get("curriculum_volume_id") or ""),
        )
        if actual_identity != identity:
            raise ValueError("deferred analysis artifact identity changed")
        submitted_hash = str(payload.get("content_hash") or "").strip().lower()
        if not _CONTENT_HASH.fullmatch(submitted_hash):
            raise ValueError("deferred analysis artifact hash is invalid")
        if expected_content_hash is not None:
            expected_hash = str(expected_content_hash or "").strip().lower()
            if not _CONTENT_HASH.fullmatch(expected_hash) or expected_hash != submitted_hash:
                raise ValueError("deferred analysis artifact is not the requested revision")
        raw_bundle = payload.get("bundle")
        if not isinstance(raw_bundle, Mapping):
            raise ValueError("deferred analysis bundle is invalid")
        return raw_bundle, submitted_hash

    def discard(self, artifact_id: str) -> None:
        clean_id = _artifact_id(artifact_id)
        try:
            self.filesystem.unlink_many((self._path(clean_id),))
        except SecureFilesystemError:
            pass

    def exists(self, artifact_id: str) -> bool:
        """Check only the exact controlled artifact path.

        The subsequent load remains bound to the saved artifact identity; this
        helper is only used to choose between a first run and a resume.
        """

        return self._path(_artifact_id(artifact_id)).is_file()

    def _path(self, artifact_id: str) -> Path:
        return self.root / f"deferred_question_analysis_{_artifact_id(artifact_id)}.json"


def _normalized_identity(
    *,
    artifact_id: str,
    session_id: int,
    source_id: str,
    source_revision: str,
    curriculum_volume_id: str,
) -> tuple[str, int, str, str, str]:
    clean_artifact_id = _artifact_id(artifact_id)
    if isinstance(session_id, bool) or int(session_id) <= 0:
        raise ValueError("deferred analysis session id is invalid")
    clean_source_id = str(source_id or "").strip().lower()
    clean_revision = str(source_revision or "").strip().lower()
    clean_volume_id = str(curriculum_volume_id or "").strip()
    if not _SOURCE_ID.fullmatch(clean_source_id):
        raise ValueError("deferred analysis source id is invalid")
    if not _REVISION.fullmatch(clean_revision):
        raise ValueError("deferred analysis source revision is invalid")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", clean_volume_id):
        raise ValueError("deferred analysis curriculum volume is invalid")
    return (
        clean_artifact_id,
        int(session_id),
        clean_source_id,
        clean_revision,
        clean_volume_id,
    )


def _artifact_id(value: object) -> str:
    clean = str(value or "").strip().lower()
    if not _ARTIFACT_ID.fullmatch(clean):
        raise ValueError("deferred analysis artifact id is invalid")
    return clean


def _write_archive(writer, body: dict[str, Any]) -> str:
    # Hash the logical JSON in canonical order while writing the separate members.
    digest = hashlib.sha256()
    size = _HASH_FIELD_BYTES

    def hash_chunk(block: bytes) -> None:
        nonlocal size
        size += len(block)
        if size > MAX_DEFERRED_ANALYSIS_BYTES:
            raise ValueError("deferred analysis artifact exceeds size limit")
        digest.update(block)

    bundle = body["bundle"]
    bundle_metadata = {key: value for key, value in bundle.items() if key not in {"items", "failures", "requests"}}
    with zipfile.ZipFile(writer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        hash_chunk(b"{")
        for position, key in enumerate(sorted(body)):
            hash_chunk(_json_key(position, key))
            if key == "bundle":
                _write_bundle(archive, bundle, hash_chunk)
            else:
                hash_chunk(canonical_json(body[key]).encode("utf-8"))
        hash_chunk(b"}")
        content_hash = digest.hexdigest()
        _write_member(archive, "index.json", {
            "envelope": {**body, "content_hash": content_hash, "bundle": bundle_metadata},
            "failure_refs": [row["source_question_ref"] for row in bundle["failures"]],
            "request_ids": [row["request_id"] for row in bundle["requests"]],
            "return_positions": [
                index for index, row in enumerate(bundle["requests"]) if _may_contain_return(row["raw_payload"])
            ],
        })
    return content_hash


def _json_key(position: int, key: str) -> bytes:
    prefix = "," if position else ""
    return (prefix + canonical_json(key) + ":").encode("utf-8")


def _write_bundle(archive: zipfile.ZipFile, bundle: dict[str, Any], hash_chunk: Callable[[bytes], None]) -> None:
    hash_chunk(b"{")
    for position, key in enumerate(sorted(bundle)):
        hash_chunk(_json_key(position, key))
        value = bundle[key]
        if key in {"failures", "requests"}:
            hash_chunk(b"[")
            for index, row in enumerate(value):
                if index:
                    hash_chunk(b",")
                _write_member(archive, f"{key}/{index}.json", row, hash_chunk)
            hash_chunk(b"]")
        elif key == "items":
            _write_member(archive, "items.json", value, hash_chunk)
        else:
            for chunk in canonical_json_chunks(value):
                hash_chunk(chunk)
    hash_chunk(b"}")


def _write_member(
    archive: zipfile.ZipFile, name: str, value: object, hash_chunk: Callable[[bytes], None] | None = None,
) -> None:
    with archive.open(name, "w") as member:
        for chunk in canonical_json_chunks(value):
            if hash_chunk is not None:
                hash_chunk(chunk)
            member.write(chunk)


def _may_contain_return(payload: object) -> bool:
    return isinstance(payload, Mapping) and ("question_id" in payload or isinstance(payload.get("results"), list))


def _indexed_failure_requests(index: _ArchiveIndex, failure: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    if isinstance(failure.get("rejected_result"), Mapping):
        return []
    request_id = failure.get("request_id")
    if not isinstance(request_id, str) or not (request_id := request_id.strip()):
        return []
    return [index.request(i) for i in index.return_positions if index.request_ids[i] == request_id]


def _read_archive_index(archive: zipfile.ZipFile) -> tuple[object, _ArchiveIndex]:
    members = archive.infolist()
    data_bytes = sum(member.file_size for member in members if member.filename != "index.json")
    if data_bytes > MAX_DEFERRED_ANALYSIS_BYTES:
        raise ValueError("deferred analysis archive exceeds size limit")
    payload = _read_member(archive, "index.json")
    if not isinstance(payload, dict) or set(payload) != {"envelope", "failure_refs", "request_ids", "return_positions"}:
        raise ValueError("deferred analysis archive index is invalid")
    failure_refs = payload["failure_refs"]
    request_ids = payload["request_ids"]
    if not all(isinstance(values, list) and all(isinstance(value, str) for value in values)
               for values in (failure_refs, request_ids)):
        raise ValueError("deferred analysis archive index rows are invalid")
    return_positions = payload["return_positions"]
    if (
        not isinstance(return_positions, list)
        or not all(type(index) is int and 0 <= index < len(request_ids) for index in return_positions)
        or return_positions != sorted(set(return_positions))
    ):
        raise ValueError("deferred analysis archive return index is invalid")
    if (
        len(members) != 2 + len(failure_refs) + len(request_ids)
        or len({member.filename for member in members}) != len(members)
    ):
        raise ValueError("deferred analysis archive entries do not match its index")
    return payload["envelope"], _ArchiveIndex(archive, failure_refs, request_ids, return_positions)


def _read_member(archive: zipfile.ZipFile, name: str) -> Any:
    try:
        info = archive.getinfo(name)
    except KeyError as exc:
        raise ValueError("deferred analysis archive entry is missing") from exc
    if info.compress_type != zipfile.ZIP_DEFLATED or info.flag_bits & 0x1:
        raise ValueError("deferred analysis archive entry compression is invalid")
    if info.file_size > MAX_DEFERRED_ANALYSIS_BYTES:
        raise ValueError("deferred analysis artifact exceeds size limit")
    with archive.open(info) as member:
        return json.loads(_read_checkpoint_text(member))


def _read_checkpoint_text(stream) -> str:
    data = bytearray()
    while block := stream.read1(min(_READ_CHUNK_BYTES, MAX_DEFERRED_ANALYSIS_BYTES - len(data) + 1)):
        data.extend(block)
        if len(data) > MAX_DEFERRED_ANALYSIS_BYTES:
            raise ValueError("deferred analysis artifact exceeds size limit")
    try:
        return data.decode("utf-8")
    except UnicodeError:
        raise SecureFilesystemError("secure text decode failed") from None


__all__ = [
    "DeferredAnalysisArtifact",
    "DeferredAnalysisArtifactStore",
    "MAX_DEFERRED_ANALYSIS_BYTES",
]
