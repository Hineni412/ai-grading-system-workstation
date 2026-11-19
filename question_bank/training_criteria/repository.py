from __future__ import annotations

import hashlib
import json
from question_bank.stored_json import encode_stored_json, load_stored_json, stored_json_text
import sqlite3
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal

from backend.llm.usage import is_truncation_finish_reason, response_diagnostics
from question_bank.database.schema import connect
from question_bank.atomic_files import write_json_atomic
from question_bank.training_criteria.analysis import (
    AnalysisConflictError,
    AnalysisProjection,
    GatewayBatchResponse,
    PlannedAnalysisBatch,
    ProjectionStatus,
    QuestionAnalysisInput,
    AnalysisRecoveryError,
)


class AnalysisResponseArchive:
    """Durable paid inputs/returns; reading a receipt never sends a request."""

    @staticmethod
    def state(record: Mapping[str, Any]) -> Literal["not_sent", "received", "outcome_unknown"]:
        state = record.get("state")
        if state == "received":
            return "received"
        if state == "not_sent" and record.get("attempt") == 0:
            return "not_sent"
        # Old writers counted at different boundaries. In particular, an old
        # sending/0 record cannot reliably establish that nothing was sent.
        return "outcome_unknown"

    @staticmethod
    def incomplete(record: Mapping[str, Any]) -> bool:
        return bool(record.get("output_incomplete") or record.get("output_truncated"))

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
        # This task prepared the input but never sent it. A later task may
        # have since sent the same deterministic request under its own ID.
        return {"request_id": request_id, "state": "not_sent", "attempt": 0}

    def load(self, operation_id: str, request_id: str) -> dict[str, Any] | None:
        path = self._path(operation_id, request_id)
        if not path.is_file():
            return None
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["operation_id"] != operation_id or record["request_id"] != request_id:
                raise ValueError("paid response identity differs")
            return record
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise AnalysisRecoveryError("已保存的分析回执无法读取；本次不会重新请求模型。") from exc

    def records(self, operation_id: str) -> list[dict[str, Any]]:
        directory = self._directory(operation_id)
        if not directory.is_dir():
            return []
        records = []
        for path in directory.glob("*.json"):
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
                request_id = str(row["request_id"])
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise AnalysisRecoveryError("分析回执损坏；请保留原任务，本次不会重新请求模型。") from exc
            record = self.load(operation_id, request_id)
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
        existing = self.load(operation_id, request_id)
        sources = dict(question_sources)
        if existing is not None:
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
        record = {
            "operation_id": operation_id, "request_id": request_id,
            "created_at_ns": time.time_ns(), "state": "not_sent",
            "model_name": model_name, "projection": projection,
            "requested_model_name": model_name,
            "question_sources": sources,
            "taxonomy_contracts": dict(taxonomy_contracts),
            "request": dict(request), "attempt": 0,
            "type_only_question_ids": list(type_only_question_ids),
        }
        if criterion_revisions is not None:
            record["criterion_revisions"] = dict(criterion_revisions)
        self._write(record)
        return None

    def record_attempt(self, operation_id: str, request_id: str, attempt: int, *,
                       job_id: int | None = None) -> Callable[[], None]:
        record = self.load(operation_id, request_id)
        if record is None:
            raise AnalysisRecoveryError("请求回执缺失，本次不再发送。")
        started = {**record, "state": "sending", "attempt": attempt,
                   "call_id": hashlib.sha256(f'{request_id}\0{attempt}'.encode('utf-8')).hexdigest()[:24]}
        if job_id is not None:
            started["job_id"] = job_id
        self._write(started)
        return lambda: self._write(record)

    def receive(self, operation_id: str, request_id: str, *, raw_text: str,
                model_name: str, usage: Mapping[str, Any], latency_ms: int,
                provider_response: object | None = None) -> dict[str, Any]:
        record = self.load(operation_id, request_id)
        if record is None:
            raise AnalysisRecoveryError("请求回执缺失，已收到的返回尚未可靠保存。", category="response_archive")
        record.update(state="received", raw_response=raw_text, model_name=model_name,
                      usage=dict(usage), latency_ms=latency_ms)
        if provider_response is not None:
            reason = str(response_diagnostics(provider_response)["finish_reason"])
            status = (provider_response.get("status") if isinstance(provider_response, Mapping)
                      else getattr(provider_response, "status", None))
            if reason:
                record["finish_reason"] = reason
            incomplete_status = status in ("incomplete", "failed", "cancelled")
            if incomplete_status:
                record["response_status"] = status
            if is_truncation_finish_reason(reason):
                record["output_truncated"] = True
            if incomplete_status or reason == "content_filter" or record.get("output_truncated"):
                record["output_incomplete"] = True
        if not record.get("attempt"):
            record["attempt"] = 1
        record['call_id'] = hashlib.sha256(f"{request_id}\0{record['attempt']}".encode('utf-8')).hexdigest()[:24]
        self._write(record)
        return record

    def mark_unknown(self, operation_id: str, request_id: str) -> None:
        record = self.load(operation_id, request_id)
        if record is not None and record.get("state") == "sending":
            record["state"] = "outcome_unknown"
            self._write(record)

    def _write(self, record: Mapping[str, Any]) -> None:
        self._write_json(self._path(str(record["operation_id"]), str(record["request_id"])), record)

    @staticmethod
    def _write_json(path: Path, record: Mapping[str, Any]) -> None:
        try:
            write_json_atomic(path, record)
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
        serialized = (
            None
            if payload is None
            else json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        )
        stored_payload = (
            None
            if serialized is None
            else (
                hashlib.sha256(serialized.encode("utf-8")).hexdigest()
                if projection == "tag"
                else serialized
            )
        )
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
                    stored_payload = json.dumps({**(payload or {}), "question_type_suggestion": correction},
                                                ensure_ascii=False, sort_keys=True, separators=(",", ":"))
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
