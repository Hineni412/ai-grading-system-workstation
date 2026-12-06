from __future__ import annotations

import hashlib
import json
import logging
import lzma
import sqlite3
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import nullcontext
from itertools import chain
from pathlib import Path
from typing import Any, Literal
from weakref import WeakValueDictionary

from backend.llm.usage import is_truncation_finish_reason, response_diagnostics
from question_bank.canonical_hash import canonical_hash, canonical_json, compact_json_chunks
from question_bank.database.schema import connect
from question_bank.atomic_files import write_byte_chunks_atomic, write_bytes_atomic
from question_bank.stored_json import encode_stored_json, load_stored_json, stored_json_text
from question_bank.training_criteria.analysis import (
    AnalysisConflictError,
    AnalysisProjection,
    GatewayBatchResponse,
    PlannedAnalysisBatch,
    ProjectionStatus,
    QuestionAnalysisInput,
    AnalysisRecoveryError,
)

_COMPRESS_INPUT_MIN_BYTES = 64 * 1024
_COMPRESS_INPUT_MAX_BYTES = 128 * 1024 * 1024
_INPUT_COMPRESSION_FILTERS = [{"id": lzma.FILTER_LZMA2, "dict_size": 2 * 1024 * 1024, "preset": 0}]
_XZ_HEADER = b"\xfd7zXZ\x00"
_INPUT_BINDING_FIELDS = ("operation_id", "request_id", "question_sources", "projection")


class _WritePlainInput(Exception):
    pass


def _input_digest(record: Mapping[str, Any]):
    binding = {key: record.get(key) for key in _INPUT_BINDING_FIELDS}
    return hashlib.sha256(canonical_json(binding).encode("utf-8") + b"\0")


def _packed_input_chunks(record: Mapping[str, Any]) -> Iterator[bytes]:
    chunks = compact_json_chunks(record)
    prefix = bytearray()
    for chunk in chunks:
        prefix.extend(chunk)
        if len(prefix) >= _COMPRESS_INPUT_MIN_BYTES:
            break
    else:
        yield bytes(prefix)
        return

    compressor = lzma.LZMACompressor(filters=_INPUT_COMPRESSION_FILTERS)
    raw_size = packed_size = 0
    for chunk in chain((bytes(prefix),), chunks):
        raw_size += len(chunk)
        if raw_size > _COMPRESS_INPUT_MAX_BYTES:
            raise _WritePlainInput
        packed = compressor.compress(chunk)
        packed_size += len(packed)
        if packed:
            yield packed
    tail = compressor.flush()
    if packed_size + len(tail) >= raw_size:
        raise _WritePlainInput
    yield tail


class AnalysisResponseArchive:
    """Durable paid inputs/returns; reading a receipt never sends a request."""

    _locks: WeakValueDictionary = WeakValueDictionary()
    _locks_guard = threading.Lock()

    @classmethod
    def _request_lock(cls, path: Path):
        # Multiple jobs may resolve to the same paid request in the local API process.
        with cls._locks_guard:
            return cls._locks.setdefault(path, threading.Lock())

    @staticmethod
    def state(record: Mapping[str, Any]) -> Literal["not_sent", "received", "outcome_unknown", "applied"]:
        state = record.get("state")
        if state == "applied":
            return "applied"
        if state == "received":
            return "received"
        if state == "not_sent" and record.get("attempt") == 0:
            return "not_sent"
        # Old writers counted at different boundaries. In particular, an old
        # sending/0 record cannot reliably establish that nothing was sent.
        return "outcome_unknown"

    @staticmethod
    def incomplete(record: Mapping[str, Any]) -> bool:
        return bool(record.get("output_incomplete") or record.get("output_truncated") or record.get("strict_output_error"))

    def __init__(self, data_root: Path) -> None:
        self.root = Path(data_root) / "question_bank" / "analysis_responses"

    def _directory(self, operation_id: str) -> Path:
        return self.root / hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:24]

    def _path(self, operation_id: str, request_id: str) -> Path:
        return self._directory(operation_id) / (hashlib.sha256(request_id.encode("utf-8")).hexdigest()[:24] + ".json")

    @staticmethod
    def _link_job_operation(job_id: int) -> str:
        return f"knowledge-link-job:{int(job_id)}"

    def associate_link_request(self, job_id: int, request_id: str,
                               question_sources: Mapping[str, str], *,
                               reused: bool = False) -> None:
        path = self._path(self._link_job_operation(job_id), request_id)
        if not path.is_file():
            self._write_json(path, {"request_id": request_id, "question_sources": dict(question_sources),
                                   "reused": reused})

    def _read_link_reference(self, operation: str, path: Path) -> dict[str, Any]:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            request_id, sources = row["request_id"], row["question_sources"]
            if self._path(operation, request_id) != path or not isinstance(sources, dict):
                raise ValueError("paid request reference differs")
            return row
        except (OSError, TypeError, KeyError, ValueError, AttributeError) as exc:
            raise AnalysisRecoveryError("原任务的关联回执索引无法读取；本地恢复不会请求模型。") from exc

    def load_link_reference(self, job_id: int, request_id: str) -> dict[str, Any] | None:
        operation = self._link_job_operation(job_id)
        path = self._path(operation, request_id)
        return self._read_link_reference(operation, path) if path.is_file() else None

    def link_requests(self, job_id: int) -> dict[str, dict[str, Any]]:
        operation = self._link_job_operation(job_id)
        references = {}
        for path in sorted(self._directory(operation).glob("*.json")):
            row = self._read_link_reference(operation, path)
            references[row["request_id"]] = row
        return references

    def load_link_return(self, job_id: int, reference: Mapping[str, Any]) -> dict[str, Any]:
        request_id = reference["request_id"]
        record = self.load(request_id, request_id)
        if record is None:
            return {"request_id": request_id}
        if (reference.get("reused") is True or record.get("job_id") == job_id):
            return record
        if record.get("job_id") is None and self.state(record) == "outcome_unknown":
            return {"request_id": request_id, "state": "outcome_unknown"}
        # This task prepared the input but never sent it. A later task may
        # have since sent the same deterministic request under its own ID.
        return {"request_id": request_id, "state": "not_sent", "attempt": 0}

    def load(self, operation_id: str, request_id: str) -> dict[str, Any] | None:
        path = self._path(operation_id, request_id)
        with self._request_lock(path):
            return self._read_receipt(path, operation_id, request_id)

    def load_return(self, operation_id: str, request_id: str) -> dict[str, Any] | None:
        """Read the verified return, using the encoded input checksum when available."""
        path = self._path(operation_id, request_id)
        with self._request_lock(path):
            return self._read_receipt(path, operation_id, request_id, include_input=False)

    def release_applied(self, operation_id: str, request_id: str, members: Sequence[int | str]) -> None:
        """After business commit, release bodies only once every original member is saved."""
        from backend.files.storage_ledger import track_storage_files
        if not members:
            return
        path = self._path(operation_id, request_id)
        input_path = path.with_suffix(".input")
        try:
            with self._request_lock(path):
                if not path.is_file():
                    return
                record = self._read_part(path, operation_id, request_id)
                if record.get("state") != "applied":
                    if record.get("receipt_state", record.get("state")) != "received" or self.incomplete(record):
                        return
                    expected = set(record.get("question_sources", {}))
                    if record.get("projection") == "taxonomy_suggestion":
                        original = self._join_input(path, record.copy())
                        expected = {str(row["proposal_id"]) for row in original["request"]["suggestions"]}
                    prior = set(record.get("applied_members", ()))
                    applied = prior | expected.intersection(map(str, members))
                    if not expected or applied == prior:
                        return
                    if applied != expected:
                        record["applied_members"] = sorted(applied)
                        self._write_json(path, self._store_input(path, record))
                        return
                    # Old readers treat this terminal state as already sent. Publish it
                    # first so an interrupted unlink can never make a paid request fresh.
                    summary = {key: record[key] for key in (
                        "operation_id", "request_id", "created_at_ns", "projection", "question_sources",
                        "job_id", "call_id", "attempt", "model_name", "usage", "latency_ms",
                    ) if key in record}
                    if record.get("projection") == "knowledge_links":
                        original = self._join_input(path, record.copy())
                        retry_job = original["request"].get("confirmed_retry_job_id")
                        if retry_job:
                            summary["confirmed_retry_job_id"] = retry_job
                    self._write_json(path, {**summary, "state": "applied"})
                if input_path.exists():
                    with track_storage_files(input_path):
                        input_path.unlink(missing_ok=True)
        except (OSError, AnalysisRecoveryError, KeyError, ValueError, TypeError):
            logging.getLogger(__name__).warning("已入库分析的原始材料未完成回收")

    def _read_part(self, path: Path, operation_id: str, request_id: str | None, *,
                   input_status: Mapping[str, Any] | None = None) -> dict[str, Any]:
        try:
            data = path.read_bytes()
            if input_status is not None and (checksum := input_status.get("input_checksum")) is not None:
                digest = _input_digest(input_status)
                digest.update(data)
                if digest.hexdigest() != checksum:
                    raise ValueError("paid input checksum differs")
            if path.suffix == ".input" and data.startswith(_XZ_HEADER):
                decoder = lzma.LZMADecompressor(format=lzma.FORMAT_XZ, memlimit=8 * 1024 * 1024)
                data = decoder.decompress(data, max_length=_COMPRESS_INPUT_MAX_BYTES + 1)
                if not decoder.eof or decoder.unused_data or len(data) > _COMPRESS_INPUT_MAX_BYTES:
                    raise ValueError("archived input has an invalid compressed body")
            record = json.loads(data)
            saved_id = record["request_id"]
            matches_request = (saved_id == request_id if request_id is not None
                               else self._path(operation_id, saved_id).stem == path.stem)
            if record["operation_id"] != operation_id or not matches_request:
                raise ValueError("paid response identity differs")
            return record
        except FileNotFoundError as exc:
            raise AnalysisRecoveryError("付费请求的回执文件缺失，本次不会重新请求模型。", category="response_archive") from exc
        except (OSError, lzma.LZMAError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise AnalysisRecoveryError("已保存的分析回执无法读取；本次不会重新请求模型。") from exc

    def _read_receipt(self, path: Path, operation_id: str, request_id: str | None, *,
                      question_ids: Collection[str] | None = None, include_input: bool = True) -> dict[str, Any] | None:
        input_path = path.with_suffix(".input")
        if path.is_file():
            status = self._read_part(path, operation_id, request_id)
        else:
            if not input_path.is_file():
                return None
            # A lone input cannot distinguish interrupted preparation from a lost status.
            status = self._read_part(input_path, operation_id, request_id)
            status["state"] = "outcome_unknown"
        sources = status.get("question_sources")
        if (question_ids is not None and isinstance(sources, dict)
                and sources.keys().isdisjoint(question_ids)):
            return None
        return self._verified_receipt(path, status, include_input=include_input)

    def _verified_receipt(self, path: Path, status: dict[str, Any], *, include_input: bool) -> dict[str, Any]:
        if include_input or "receipt_state" not in status or "input_checksum" not in status:
            return self._join_input(path, status)
        try:
            with path.with_suffix(".input").open("rb") as original:
                digest = hashlib.file_digest(original, lambda: _input_digest(status)).hexdigest()
            if status.get("state") != "outcome_unknown" or digest != status["input_checksum"]:
                raise ValueError("paid input checksum differs")
        except FileNotFoundError as exc:
            raise AnalysisRecoveryError("付费请求的回执文件缺失，本次不会重新请求模型。", category="response_archive") from exc
        except (OSError, ValueError) as exc:
            raise AnalysisRecoveryError("付费回执与原输入不完整或不对应，本次不会重新请求模型。") from exc
        status.pop("input_checksum")
        status["state"] = status.pop("receipt_state")
        return status

    def _join_input(self, path: Path, status: dict[str, Any]) -> dict[str, Any]:
        if "receipt_state" not in status:
            return status  # Original, self-contained receipt.
        original = self._read_part(path.with_suffix(".input"), status["operation_id"], status["request_id"],
                                   input_status=status)
        if (status.get("state") != "outcome_unknown" or original.get("question_sources") != status.get("question_sources")
                or original.get("projection") != status.get("projection")
                or not isinstance(original.get("request"), dict) or not isinstance(original.get("taxonomy_contracts"), dict)):
            raise AnalysisRecoveryError("付费回执与原输入不完整或不对应，本次不会重新请求模型。")
        status["state"] = status.pop("receipt_state")
        status.pop("input_checksum", None)
        return {**original, **status}

    def records(self, operation_id: str, *, question_ids: Collection[int] | None = None) -> list[dict[str, Any]]:
        """Read saved results for local recovery, optionally scoped to selected questions."""
        selected = None if question_ids is None else frozenset(map(str, question_ids))
        if selected is not None and not selected:
            return []
        directory = self._directory(operation_id)
        if not directory.is_dir():
            return []
        paths = dict.fromkeys(part.with_suffix(".json") for part in directory.iterdir()
                              if part.suffix in {".json", ".input"})
        records = []
        for path in paths:
            with self._request_lock(path):
                record = self._read_receipt(path, operation_id, None, question_ids=selected)
            if record is not None:
                records.append(record)
        return sorted(records, key=lambda row: int(row.get("created_at_ns", 0)))

    def prepare(self, *, operation_id: str, request_id: str, model_name: str,
                batch: PlannedAnalysisBatch, projection: str,
                request: Mapping[str, Any], type_only_question_ids: Sequence[int] = (),
                criterion_revisions: Mapping[str, int] | None = None) -> dict[str, Any] | None:
        return self.prepare_request(operation_id=operation_id, request_id=request_id,
            model_name=model_name, projection=projection, request=request,
            question_sources={str(q.question_id): q.source_content_hash for q in batch.questions},
            taxonomy_contracts={str(q.question_id): q.taxonomy_snapshot.to_dict() for q in batch.questions},
            type_only_question_ids=sorted(set(type_only_question_ids) & set(batch.question_ids)),
            criterion_revisions=criterion_revisions)

    def prepare_request(self, *, operation_id: str, request_id: str, model_name: str,
                        projection: str, request: Mapping[str, Any],
                        question_sources: Mapping[str, str], taxonomy_contracts: Mapping[str, Any],
                        type_only_question_ids: Sequence[int] = (),
                        normalize_saved_input: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None,
                        criterion_revisions: Mapping[str, int] | None = None,
                        ) -> dict[str, Any] | None:
        path = self._path(operation_id, request_id)
        sources = dict(question_sources)
        with self._request_lock(path):
            existing = self._read_receipt(path, operation_id, request_id)
            if existing is None:
                record = {
                    "operation_id": operation_id, "request_id": request_id, "created_at_ns": time.time_ns(),
                    "state": "not_sent", "attempt": 0, "model_name": model_name, "requested_model_name": model_name,
                    "question_sources": sources, "projection": projection,
                    "request": dict(request), "taxonomy_contracts": dict(taxonomy_contracts),
                    "type_only_question_ids": list(type_only_question_ids),
                }
                if criterion_revisions is not None:
                    record["criterion_revisions"] = dict(criterion_revisions)
                self._write_json(path, self._store_input(path, record))
                return None
        if existing.get("state") == "applied":
            raise AnalysisRecoveryError("本批结果已入库，原始材料已回收，同一请求不会重发。")
        if existing.get("question_sources") != sources or existing.get("projection") != projection:
            raise AnalysisRecoveryError("原请求的题目版本或分析范围不同，不能采用旧返回。")
        state = self.state(existing)
        if state == "received":
            return existing
        if state != "not_sent":
            raise AnalysisRecoveryError("原请求已发送但结果未知；本次不会自动重发。")
        saved_input = existing.get("request") or {}
        if normalize_saved_input is not None:
            saved_input = normalize_saved_input(saved_input)
        if (existing.get("taxonomy_contracts") != dict(taxonomy_contracts)
                or existing.get("requested_model_name") != model_name
                or ("criterion_revisions" in existing and existing["criterion_revisions"] != criterion_revisions)
                or saved_input != dict(request)):
            raise AnalysisRecoveryError("原请求输入已变化，请重新确认。", category="local_storage")
        return None

    def _store_input(self, path: Path, record: dict[str, Any]) -> dict[str, Any]:
        # Old standalone receipts are split only when their next state actually needs saving.
        if "request" in record and "taxonomy_contracts" in record:
            original = {key: record[key] for key in
                        ("operation_id", "request_id", "question_sources", "projection", "created_at_ns") if key in record}
            for key in ("request", "taxonomy_contracts", "requested_model_name", "type_only_question_ids", "criterion_revisions"):
                if key in record:
                    original[key] = record.pop(key)
            checksum = self._write_input(path.with_suffix(".input"), original)
            if isinstance(original["request"], dict) and isinstance(original["taxonomy_contracts"], dict):
                record["input_checksum"] = checksum
            # Single-file readers must find this request and decline to send on every new state.
            record["receipt_state"] = record.get("state", "outcome_unknown")
            record["state"] = "outcome_unknown"
        return record

    def record_attempt(self, operation_id: str, request_id: str, attempt: int, *,
                       job_id: int | None = None) -> Callable[[], None]:
        path = self._path(operation_id, request_id)
        with self._request_lock(path):
            record = self._read_part(path, operation_id, request_id)
            key = "receipt_state" if "receipt_state" in record else "state"
            previous = record.get("attempt", 0)
            # A fresh gateway starts at attempt 1. Only the same gateway can advance an allowed transport retry.
            if not ((record.get(key) == "not_sent" and previous == 0 and attempt == 1)
                    or (record.get(key) == "sending" and attempt > 1 and previous == attempt - 1)):
                raise AnalysisRecoveryError("这次请求已经登记过发送，本次不会重复发送。")
            if key == "receipt_state" and not path.with_suffix(".input").is_file():
                raise AnalysisRecoveryError("待发送请求的原输入缺失，本次不会请求模型。")
            record = self._store_input(path, record)
            key = "receipt_state" if "receipt_state" in record else "state"
            started = {**record, key: "sending", "attempt": attempt,
                       "call_id": hashlib.sha256(f'{request_id}\0{attempt}'.encode('utf-8')).hexdigest()[:24]}
            if job_id is not None:
                started["job_id"] = job_id
            self._write_json(path, started)

        def restore() -> None:
            with self._request_lock(path):
                current = self._read_part(path, operation_id, request_id)
                if current.get(key) == "sending" and current.get("call_id") == started["call_id"]:
                    self._write_json(path, record)
        return restore

    def receive(self, operation_id: str, request_id: str, *, raw_text: str,
                model_name: str, usage: Mapping[str, Any], latency_ms: int,
                provider_response: object | None = None, include_input: bool = True) -> dict[str, Any]:
        returned = dict(raw_response=raw_text, model_name=model_name, usage=dict(usage), latency_ms=latency_ms)
        if provider_response is not None:
            from backend.llm.structured_output import response_contract_error
            if error := response_contract_error(provider_response):
                returned["strict_output_error"] = error
            reason = str(response_diagnostics(provider_response)["finish_reason"])
            status = (provider_response.get("status") if isinstance(provider_response, Mapping)
                      else getattr(provider_response, "status", None))
            if reason:
                returned["finish_reason"] = reason
            incomplete_status = status in ("incomplete", "failed", "cancelled")
            if incomplete_status:
                returned["response_status"] = status
            if is_truncation_finish_reason(reason):
                returned["output_truncated"] = True
            if incomplete_status or reason == "content_filter" or returned.get("output_truncated"):
                returned["output_incomplete"] = True
        path = self._path(operation_id, request_id)
        with self._request_lock(path):
            record = self._read_part(path, operation_id, request_id)
            if record.get("state") == "applied":
                raise AnalysisRecoveryError("本批结果已入库，不重复接收返回。")
            record = self._store_input(path, record)
            record.update(returned)
            record["receipt_state" if "receipt_state" in record else "state"] = "received"
            if not record.get("attempt"):
                record["attempt"] = 1
            if not record.get("call_id"):
                record["call_id"] = hashlib.sha256(f"{request_id}\0{record['attempt']}".encode("utf-8")).hexdigest()[:24]
            self._write_json(path, record)
            return self._verified_receipt(path, record, include_input=include_input)

    def mark_unknown(self, operation_id: str, request_id: str) -> None:
        path = self._path(operation_id, request_id)
        with self._request_lock(path):
            if path.is_file():
                record = self._read_part(path, operation_id, request_id)
                key = "receipt_state" if "receipt_state" in record else "state"
                if record.get(key) == "sending":
                    record[key] = "outcome_unknown"
                    self._write_json(path, self._store_input(path, record))

    @staticmethod
    def _write_input(path: Path, record: Mapping[str, Any]) -> str:
        def write(chunks: Iterator[bytes]) -> str:
            digest = _input_digest(record)

            def hashed_chunks():
                for chunk in chunks:
                    digest.update(chunk)
                    yield chunk

            write_byte_chunks_atomic(path, hashed_chunks())
            return digest.hexdigest()

        try:
            try:
                return write(_packed_input_chunks(record))
            except _WritePlainInput:
                return write(compact_json_chunks(record))
        except (OSError, lzma.LZMAError) as exc:
            raise AnalysisRecoveryError("模型输入或返回存档失败，已停止后续发送；请保留原任务。", category="response_archive") from exc

    @staticmethod
    def _write_json(path: Path, record: Mapping[str, Any]) -> None:
        try:
            data = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            write_bytes_atomic(path, data)
        except OSError as exc:
            raise AnalysisRecoveryError("模型输入或返回存档失败，已停止后续发送；请保留原任务。", category="response_archive") from exc


class CombinedAnalysisRepository:
    """Persist projection state without storing question or image bodies."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    def operation_ids(self, root_operation: str) -> list[str]:
        with connect(self.db_path) as connection:
            return [str(row[0]) for row in connection.execute(
                "SELECT operation_id FROM question_analysis_operations "
                "WHERE operation_id IN (?,?,?) OR operation_id GLOB ? OR operation_id GLOB ? ORDER BY created_at,operation_id",
                (root_operation, root_operation + ":tag", root_operation + ":evidence",
                 root_operation + ":volume:*", root_operation + ":first_batch*"))]

    def request_question_ids(self, operation_id: str) -> set[int]:
        with connect(self.db_path) as connection:
            return {int(row[0]) for row in connection.execute(
                "SELECT DISTINCT question.value FROM question_analysis_requests, "
                "json_each(question_ids_json) AS question WHERE operation_id=?",
                (operation_id,),
            )}

    def release_saved_batches(self, archive: AnalysisResponseArchive, operation_id: str, *,
                              committed_ids: set[int] | None = None) -> None:
        """Use committed projection rows, including members saved by an earlier attempt."""
        selected = None if committed_ids is None else json.dumps(sorted(committed_ids))
        try:
            with connect(self.db_path) as connection:
                rows = connection.execute("""
                    SELECT r.request_id, i.question_id
                    FROM question_analysis_requests r JOIN json_each(r.question_ids_json) member
                    JOIN question_analysis_items i ON i.operation_id=r.operation_id AND i.question_id=member.value
                    WHERE r.operation_id=? AND (? IS NULL OR i.question_id IN (SELECT value FROM json_each(?)))
                      AND (r.projection='training_criteria' OR i.tag_status='succeeded')
                      AND (r.projection='tag' OR i.criteria_status='succeeded')
                """, (operation_id, selected, selected)).fetchall()
        except sqlite3.Error:
            logging.getLogger(__name__).warning("暂时无法核对整批入库状态，保留分析材料")
            return
        batches: dict[str, list[int]] = {}
        for request_id, qid in rows:
            batches.setdefault(request_id, []).append(qid)
        for request_id, members in batches.items():
            archive.release_applied(operation_id, request_id, members)

    def reconcile_request_return(self, record: Mapping[str, Any], *, error_category: str) -> None:
        usage = record.get("usage") or {}
        with connect(self.db_path) as connection:
            connection.execute(
                "UPDATE question_analysis_requests SET status=?,model_name=?,prompt_tokens=?,completion_tokens=?,"
                "total_tokens=?,latency_ms=?,error_category=?,finished_at=datetime('now','localtime') "
                "WHERE request_id=? AND operation_id=?",
                ("failed" if error_category else "succeeded", str(record.get("model_name") or ""),
                 int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0),
                 int(usage.get("total_tokens") or 0), int(record.get("latency_ms") or 0),
                 error_category, record["request_id"], record["operation_id"]))

    def begin_operation(
        self,
        *,
        operation_id: str,
        fingerprint: str,
        questions: Sequence[QuestionAnalysisInput],
        requested_projection: AnalysisProjection,
        connection: sqlite3.Connection | None = None,
    ) -> bool:
        owns_connection = connection is None
        with (connect(self.db_path) if owns_connection else nullcontext(connection)) as connection:
            if owns_connection:
                connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT input_fingerprint, requested_projection
                FROM question_analysis_operations
                WHERE operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
            if row is not None:
                if (
                    str(row["input_fingerprint"]) != fingerprint
                    or str(row["requested_projection"])
                    != requested_projection
                ):
                    raise AnalysisConflictError(
                        "operation_id already belongs to different input"
                    )
                return False
            connection.execute(
                """
                INSERT INTO question_analysis_operations (
                    operation_id,
                    input_fingerprint,
                    contract_version,
                    requested_projection
                ) VALUES (?, ?, 'combined-v2', ?)
                """,
                (operation_id, fingerprint, requested_projection),
            )
            tag_status = (
                "pending"
                if requested_projection in {"both", "tag"}
                else "not_requested"
            )
            criteria_status = (
                "pending"
                if requested_projection in {"both", "training_criteria"}
                else "not_requested"
            )
            connection.executemany(
                """
                INSERT INTO question_analysis_items (
                    operation_id,
                    question_id,
                    source_content_hash,
                    tag_status,
                    criteria_status
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    (
                        operation_id,
                        item.question_id,
                        item.source_content_hash,
                        tag_status,
                        criteria_status,
                    )
                    for item in questions
                ),
            )
        return True

    def projection_status(
        self,
        operation_id: str,
        question_id: int,
        projection: str,
    ) -> ProjectionStatus:
        column = _status_column(projection)
        with connect(self.db_path) as connection:
            row = connection.execute(
                f"""
                SELECT {column} AS projection_status
                FROM question_analysis_items
                WHERE operation_id = ? AND question_id = ?
                """,
                (operation_id, int(question_id)),
            ).fetchone()
        if row is None:
            raise KeyError((operation_id, question_id))
        return str(row["projection_status"])  # type: ignore[return-value]

    def record_request_started(
        self,
        *,
        operation_id: str,
        request_id: str,
        projection: AnalysisProjection,
        batch: PlannedAnalysisBatch,
    ) -> None:
        with connect(self.db_path) as connection:
            connection.execute(
                """
                INSERT INTO question_analysis_requests (
                    request_id,
                    operation_id,
                    projection,
                    batch_hash,
                    question_ids_json,
                    status
                ) VALUES (?, ?, ?, ?, ?, 'running')
                """,
                (
                    request_id,
                    operation_id,
                    projection,
                    batch.batch_hash,
                    json.dumps(batch.question_ids),
                ),
            )

    def record_request_finished(
        self,
        *,
        request_id: str,
        status: Literal["succeeded", "failed"],
        response: GatewayBatchResponse | None = None,
        error_category: str = "",
    ) -> None:
        usage = response.usage if response is not None else None
        with connect(self.db_path) as connection:
            cursor = connection.execute(
                """
                UPDATE question_analysis_requests
                SET status = ?,
                    model_name = ?,
                    prompt_tokens = ?,
                    completion_tokens = ?,
                    total_tokens = ?,
                    latency_ms = ?,
                    error_category = ?,
                    finished_at = datetime('now','localtime')
                WHERE request_id = ? AND status = 'running'
                """,
                (
                    status,
                    str(response.model_name if response else ""),
                    int(usage.prompt_tokens if usage else 0),
                    int(usage.completion_tokens if usage else 0),
                    int(usage.total_tokens if usage else 0),
                    int(response.latency_ms if response else 0),
                    str(error_category or ""),
                    request_id,
                ),
            )
            if cursor.rowcount != 1:
                raise AnalysisConflictError(
                    "analysis request is no longer running"
                )

    def record_type_correction(
        self, connection: sqlite3.Connection, operation_id: str, question: QuestionAnalysisInput,
        correction: Mapping[str, Any],
    ) -> None:
        """Keep the existing operation recoverable across its own type correction."""
        source_hash = question.source_content_hash
        target_hash = question.with_question_type(str(correction["suggested_type"])).source_content_hash
        evidence = encode_stored_json(json.dumps({"question_type_suggestion": dict(correction)}, ensure_ascii=False))
        connection.execute(
            """
            UPDATE question_analysis_items SET source_content_hash=?, criteria_payload_json=?
            WHERE operation_id=? AND question_id=? AND source_content_hash=?
              AND criteria_status IN ('pending','failed')
            """,
            (target_hash, evidence, operation_id, question.question_id, source_hash),
        )

    def save_projection(
        self,
        *,
        operation_id: str,
        question_id: int,
        projection: Literal["tag", "training_criteria"],
        status: Literal["succeeded", "failed", "cancelled"],
        payload: Mapping[str, Any] | None = None,
        error_category: str = "",
        connection: sqlite3.Connection | None = None,
    ) -> None:
        status_column = _status_column(projection)
        payload_column = (
            "tag_payload_hash"
            if projection == "tag"
            else "criteria_payload_json"
        )
        error_column = (
            "tag_error_category"
            if projection == "tag"
            else "criteria_error_category"
        )
        stored_payload = None
        if payload is not None:
            stored_payload = canonical_hash(payload) if projection == "tag" else canonical_json(payload)
        owns_connection = connection is None
        with (connect(self.db_path) if owns_connection else nullcontext(connection)) as connection:
            if owns_connection:
                connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                f"""
                SELECT {status_column} AS projection_status,
                       {payload_column} AS projection_payload
                FROM question_analysis_items
                WHERE operation_id = ? AND question_id = ?
                """,
                (operation_id, int(question_id)),
            ).fetchone()
            if row is None:
                raise KeyError((operation_id, question_id))
            current = str(row["projection_status"])
            if current == "succeeded":
                current_payload = row["projection_payload"]
                if projection != "tag" and current_payload is not None:
                    current_payload = stored_json_text(current_payload)
                if (
                    status == "succeeded"
                    and current_payload == stored_payload
                ):
                    return
                raise AnalysisConflictError(
                    "successful projection is immutable"
                )
            if projection == "training_criteria" and row["projection_payload"] is not None:
                previous = load_stored_json(row["projection_payload"])
                correction = previous.get("question_type_suggestion") if isinstance(previous, Mapping) else None
                if isinstance(correction, Mapping) and correction.get("action") == "applied":
                    stored_payload = canonical_json({**(payload or {}), "question_type_suggestion": correction})
            connection.execute(
                f"""
                UPDATE question_analysis_items
                SET {status_column} = ?,
                    {payload_column} = ?,
                    {error_column} = ?,
                    revision = revision + 1,
                    updated_at = datetime('now','localtime')
                WHERE operation_id = ? AND question_id = ?
                """,
                (
                    status,
                    encode_stored_json(stored_payload)
                    if payload_column == "criteria_payload_json"
                    and stored_payload is not None
                    else stored_payload,
                    str(error_category or ""),
                    operation_id,
                    int(question_id),
                ),
            )
            self._refresh_operation_status(connection, operation_id)

    def recover_interrupted(self, operation_id: str) -> None:
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            operation = connection.execute(
                """
                SELECT status
                FROM question_analysis_operations
                WHERE operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
            if operation is None:
                raise KeyError(operation_id)
            connection.execute(
                """
                UPDATE question_analysis_requests
                SET status = 'failed',
                    error_category = 'interrupted',
                    finished_at = datetime('now','localtime')
                WHERE operation_id = ? AND status = 'running'
                """,
                (operation_id,),
            )
            connection.execute(
                """
                UPDATE question_analysis_items
                SET tag_status = CASE
                        WHEN tag_status = 'pending' THEN 'failed'
                        ELSE tag_status
                    END,
                    tag_error_category = CASE
                        WHEN tag_status = 'pending' THEN 'interrupted'
                        ELSE tag_error_category
                    END,
                    criteria_status = CASE
                        WHEN criteria_status = 'pending' THEN 'failed'
                        ELSE criteria_status
                    END,
                    criteria_error_category = CASE
                        WHEN criteria_status = 'pending' THEN 'interrupted'
                        ELSE criteria_error_category
                    END,
                    revision = revision + CASE
                        WHEN tag_status = 'pending'
                          OR criteria_status = 'pending'
                        THEN 1 ELSE 0
                    END,
                    updated_at = datetime('now','localtime')
                WHERE operation_id = ?
                """,
                (operation_id,),
            )
            self._refresh_operation_status(connection, operation_id)

    def operation_summary(self, operation_id: str) -> Mapping[str, Any]:
        with connect(self.db_path) as connection:
            operation = connection.execute(
                """
                SELECT *
                FROM question_analysis_operations
                WHERE operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
            if operation is None:
                raise KeyError(operation_id)
            items = connection.execute(
                """
                SELECT question_id, source_content_hash,
                       tag_status, criteria_status,
                       tag_error_category, criteria_error_category,
                       criteria_payload_json, revision
                FROM question_analysis_items
                WHERE operation_id = ?
                ORDER BY question_id
                """,
                (operation_id,),
            ).fetchall()
            request = connection.execute(
                """
                SELECT
                    COUNT(*) AS request_count,
                    SUM(prompt_tokens) AS prompt_tokens,
                    SUM(completion_tokens) AS completion_tokens,
                    SUM(total_tokens) AS total_tokens
                FROM question_analysis_requests
                WHERE operation_id = ?
                """,
                (operation_id,),
            ).fetchone()
        return {
            "operation_id": str(operation["operation_id"]),
            "input_fingerprint": str(operation["input_fingerprint"]),
            "contract_version": str(operation["contract_version"]),
            "requested_projection": str(
                operation["requested_projection"]
            ),
            "status": str(operation["status"]),
            "request_count": int(request["request_count"] or 0),
            "usage": {
                "prompt_tokens": int(request["prompt_tokens"] or 0),
                "completion_tokens": int(
                    request["completion_tokens"] or 0
                ),
                "total_tokens": int(request["total_tokens"] or 0),
            },
            "items": [
                {
                    "question_id": int(row["question_id"]),
                    "source_content_hash": str(
                        row["source_content_hash"]
                    ),
                    "tag_status": str(row["tag_status"]),
                    "criteria_status": str(row["criteria_status"]),
                    "tag_error_category": str(
                        row["tag_error_category"] or ""
                    ),
                    "criteria_error_category": str(
                        row["criteria_error_category"] or ""
                    ),
                    "training_criteria": (
                        None
                        if row["criteria_payload_json"] is None
                        else load_stored_json(row["criteria_payload_json"])
                    ),
                    "revision": int(row["revision"]),
                }
                for row in items
            ],
        }

    @staticmethod
    def _refresh_operation_status(
        connection: sqlite3.Connection,
        operation_id: str,
    ) -> None:
        rows = connection.execute(
            """
            SELECT tag_status, criteria_status
            FROM question_analysis_items
            WHERE operation_id = ?
            """,
            (operation_id,),
        ).fetchall()
        active = [
            str(value)
            for row in rows
            for value in (row["tag_status"], row["criteria_status"])
            if str(value) != "not_requested"
        ]
        if any(value == "pending" for value in active):
            status = "running"
        elif active and all(value == "succeeded" for value in active):
            status = "succeeded"
        elif any(value == "succeeded" for value in active):
            status = "partial"
        elif active and all(value == "cancelled" for value in active):
            status = "cancelled"
        else:
            status = "failed"
        connection.execute(
            """
            UPDATE question_analysis_operations
            SET status = ?, updated_at = datetime('now','localtime')
            WHERE operation_id = ?
            """,
            (status, operation_id),
        )


def _status_column(projection: str) -> str:
    if projection == "tag":
        return "tag_status"
    if projection == "training_criteria":
        return "criteria_status"
    raise ValueError("projection is invalid")


__all__ = ["CombinedAnalysisRepository"]
