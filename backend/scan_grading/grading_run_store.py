"""批改运行账本的 SQLite 访问：开始/恢复/暂停/记录明细/收尾的原子操作。

与阅卷主库同库；``initialize`` 只通过统一 migration 版本门确认 Schema。
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

from backend.schema_migrations import ensure_schema_current
from integration.data_generation import connect_source_writer, read_live_row

ITEM_STATUSES = (
    "pending",
    "grading",
    "graded",
    "failed",
    "skipped_existing",
    "skipped_duplicate",
    "conflict",
)
ACTIVE_RUN_STATES = ("running", "pause_requested")
FINISHED_RUN_STATES = ("completed", "failed")
RunEnd = Literal["paused", "completed", "failed", "cancelled"]

_COMMITTED_RUN_ITEMS = """
    SELECT i.id AS item_id, sr.id AS saved_result_id,
           CASE WHEN json_array_length(sr.raw_json, '$.deferred_question_ids') > 0
                THEN 'pending' ELSE 'graded' END AS saved_status
    FROM grading_run_items i
    JOIN grading_runs r ON r.id = i.run_id
    JOIN exam_papers p ON p.id = i.paper_id AND p.session_id = r.session_id
        AND p.student_id = i.student_id AND p.match_status = 'matched'
        AND p.processing_status = 'graded'
    JOIN session_results sr ON sr.id = (
        SELECT MAX(candidate.id) FROM session_results candidate
        WHERE candidate.paper_id = p.id AND candidate.session_id = p.session_id
            AND candidate.student_id = p.student_id
    )
    WHERE i.run_id = ? AND i.status = 'grading' AND json_valid(sr.raw_json)
"""


def _reconcile_committed_run_items(connection: sqlite3.Connection, run_id: int) -> None:
    # Score publication commits the result and the paper's graded status together.
    connection.execute(
        f"""
        UPDATE grading_run_items
        SET status = saved.saved_status, result_id = saved.saved_result_id,
            disposition_reason = NULL, updated_at = datetime('now','localtime')
        FROM ({_COMMITTED_RUN_ITEMS}) AS saved
        WHERE grading_run_items.id = saved.item_id
        """,
        (run_id,),
    )


def scan_batch_setting_key(session_id: int) -> str:
    return f"scan_batch:{int(session_id)}"


def grading_run_outcome(state: str, summary: dict) -> str | None:
    if state != "completed":
        return None
    if summary.get("failed") or summary.get("incomplete"):
        return "partial"
    if any(summary.get(key) for key in ("conflicts", "scan_issues", "unmatched", "review")):
        return "review_required"
    return None


def grading_state_for_display(
    run_state: str | None, job_status: str | None, *,
    cancel_requested: bool = False, cancelled: bool = False, job_state: str | None = None,
) -> str | None:
    if job_status in {"queued", "running"}:
        if cancel_requested:
            return "cancel_requested"
        return run_state if run_state in ACTIVE_RUN_STATES else "starting"
    if cancelled:
        return "cancelled"
    if run_state in ACTIVE_RUN_STATES:
        return "interrupted"
    if run_state:
        return run_state
    if job_status == "succeeded":
        return job_state or "finished"
    return job_status if job_status in {"failed", "cancelled"} else None


def exam_grading_states(db_path: Path, session_ids: list[int]) -> dict[int, str]:
    """Read latest run and job scalar facts together, without loading job bodies."""
    if not session_ids:
        return {}
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        # Materialize the IDs once so SQLite can index the job join instead
        # of parsing every grading payload once per requested exam. Join the
        # grouped result back on that same ID to keep both columns compatible.
        rows = conn.execute(
            """
            WITH requested AS MATERIALIZED (SELECT value AS id FROM json_each(?)),
            current_batches AS (
                SELECT q.id, a.setting_value AS batch
                FROM requested q JOIN app_settings a ON a.setting_key = 'scan_batch:' || q.id
            ),
            latest_jobs AS (
                SELECT q.id AS session_id, MAX(j.id) AS id
                FROM requested q
                JOIN jobs j ON j.job_type = 'grading_run'
                  AND CASE WHEN json_valid(j.payload_json) THEN json_extract(j.payload_json, '$.session_id') END = q.id
                LEFT JOIN current_batches b ON b.id = q.id
                WHERE b.batch IS NULL
                   OR json_extract(j.payload_json, '$.scan_batch_id') = json_extract(b.batch, '$.batch_id')
                GROUP BY q.id
            )
            SELECT s.id, s.status AS session_status, b.batch IS NOT NULL AS current_batch,
                   r.id AS run_id, r.state AS run_state,
                   j.status AS job_status, j.cancel_requested,
                   json_extract(j.result_json, '$.state') AS job_state,
                   json_extract(j.result_json, '$.outcome') AS outcome,
                   json_extract(j.result_json, '$.last_event.run_id') AS job_run_id,
                   json_extract(j.result_json, '$.summary.failed') AS failed,
                   json_extract(j.result_json, '$.summary.incomplete') AS incomplete,
                   json_extract(j.result_json, '$.summary.conflicts') AS conflicts,
                   json_extract(j.result_json, '$.summary.scan_issues') AS scan_issues,
                   json_extract(j.result_json, '$.summary.unmatched') AS unmatched,
                   json_extract(j.result_json, '$.summary.review') AS review,
                   json_extract(j.result_json, '$.cancelled_run_id') AS cancelled_run_id
            FROM requested q JOIN grading_sessions s ON s.id = q.id
            LEFT JOIN current_batches b ON b.id = q.id
            LEFT JOIN grading_runs r ON r.id = (
                SELECT MAX(id) FROM grading_runs WHERE session_id = s.id
                    AND id > COALESCE(json_extract(b.batch, '$.run_floor_id'), 0)
            )
            LEFT JOIN latest_jobs l ON l.session_id = q.id
            LEFT JOIN jobs j ON j.id = l.id
            WHERE r.id IS NOT NULL OR j.id IS NOT NULL OR b.batch IS NOT NULL OR s.status = 'running'
            """,
            (json.dumps(session_ids),),
        )
        states = {}
        for row in rows:
            state = grading_state_for_display(
                row["run_state"], row["job_status"], cancel_requested=bool(row["cancel_requested"]),
                cancelled=row["run_id"] is not None and (
                    row["cancelled_run_id"] == row["run_id"]
                    or (row["job_status"] == "cancelled" and row["job_run_id"] == row["run_id"])
                ),
                job_state=row["job_state"],
            )
            if state in {"completed", "finished"} and row["job_status"] == "succeeded":
                if row["outcome"] != "complete":
                    state = row["outcome"] or grading_run_outcome(row["job_state"], dict(row)) or state
            if state is None:
                if row["current_batch"]:
                    state = "created"
                elif row["session_status"] == "running":
                    state = "interrupted"
            if state is not None:
                states[row["id"]] = state
        return states


class GradingRunConflictError(RuntimeError):
    """已存在活动运行时再次 begin 抛出。"""


class GradingRunResumeMismatchError(RuntimeError):
    """指定运行、状态、模式或配置与恢复/补充请求不完全一致。"""


@dataclass(frozen=True, slots=True)
class GradingRun:
    id: int
    run_token: str
    session_id: int
    config_fingerprint: str
    grading_mode: str
    state: str

    @property
    def executor(self) -> str:
        from .grading_run_identity import AGENT_FINGERPRINT_PREFIX

        return "external_agent" if self.config_fingerprint.startswith(AGENT_FINGERPRINT_PREFIX) else "configured"


class GradingRunStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.initialize()

    def _connect(self) -> sqlite3.Connection:
        # autocommit 模式，便于显式 BEGIN IMMEDIATE 做并发保护。
        conn = connect_source_writer(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn

    def initialize(self) -> None:
        ensure_schema_current(
            "grading",
            self.db_path,
            allow_existing_migrations=False,
        )

    # ---------- 运行生命周期 ----------
    def begin(self, session_id: int, config_fingerprint: str, grading_mode: str) -> GradingRun:
        run_token = uuid4().hex
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                active = conn.execute(
                    "SELECT id FROM grading_runs "
                    "WHERE session_id = ? AND state IN ('running','pause_requested') LIMIT 1",
                    (session_id,),
                ).fetchone()
                if active is not None:
                    conn.execute("ROLLBACK")
                    raise GradingRunConflictError(
                        f"会话 {session_id} 已有进行中的批改运行，请先暂停或等待其结束"
                    )
                cursor = conn.execute(
                    "INSERT INTO grading_runs (run_token, session_id, config_fingerprint, grading_mode, state) "
                    "VALUES (?, ?, ?, ?, 'running')",
                    (run_token, session_id, config_fingerprint, str(grading_mode)),
                )
                run_id = int(cursor.lastrowid)
                conn.execute("COMMIT")
            except GradingRunConflictError:
                raise
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return GradingRun(run_id, run_token, session_id, config_fingerprint, str(grading_mode), "running")

    def control_state(self, run_token: str) -> str | None:
        row = read_live_row(self.db_path, "SELECT state FROM grading_runs WHERE run_token = ?", (run_token,))
        return row["state"] if row is not None else None

    def request_pause(self, session_id: int, run_id: int | None = None) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE grading_runs SET state = 'pause_requested', "
                "updated_at = datetime('now','localtime') "
                "WHERE session_id = ? AND state = 'running' "
                "AND id = (SELECT MAX(id) FROM grading_runs WHERE session_id = ?) "
                "AND (? IS NULL OR id = ?)",
                (session_id, session_id, run_id, run_id),
            )
            return cursor.rowcount > 0

    def finish(self, run_token: str, outcome: RunEnd, *, job_id: int | None = None) -> bool:
        # The schema stores cancelled runs as failed. A waiting run can record
        # the cancellation against its last Job in the same transaction.
        state = "failed" if outcome == "cancelled" else outcome
        sources = (*ACTIVE_RUN_STATES, "paused") if outcome == "cancelled" else ACTIVE_RUN_STATES
        placeholders = ", ".join("?" for _ in sources)
        with closing(self._connect()) as conn, conn:
            if job_id is not None:
                conn.execute("BEGIN IMMEDIATE")
            cursor = conn.execute(
                "UPDATE grading_runs SET state = ?, "
                "finished_at = datetime('now','localtime'), "
                "updated_at = datetime('now','localtime') "
                f"WHERE run_token = ? AND state IN ({placeholders})",
                (state, run_token, *sources),
            )
            if cursor.rowcount == 1 and job_id is not None:
                conn.execute(
                    "UPDATE jobs SET result_json = json_set(result_json, '$.cancelled_run_id', "
                    "(SELECT id FROM grading_runs WHERE run_token = ?)), "
                    "updated_at = datetime('now','localtime') WHERE id = ?",
                    (run_token, job_id),
                )
            return cursor.rowcount == 1

    def recover_interrupted(self, run: GradingRun, *, cancelled: bool = False) -> None:
        """Release the abandoned session. Unknown work requires explicit retry."""
        # For a paid request the delivery outcome is unknown. A durable external
        # exchange can safely look up the same receipt by run and exact input.
        reusable = cancelled or run.executor == "external_agent"
        status = "pending" if reusable else "failed"
        reason = None if reusable else "批改中途被异常中断，请核对后重试"
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                _reconcile_committed_run_items(conn, run.id)
                conn.execute(
                    """
                    UPDATE exam_papers
                    SET processing_status = CASE
                            WHEN EXISTS(SELECT 1 FROM session_results r WHERE r.paper_id = exam_papers.id)
                            THEN 'graded' ELSE ? END,
                        error_message = ?
                    WHERE session_id = ? AND processing_status = 'grading' AND match_status = 'matched'
                      AND id IN (SELECT paper_id FROM grading_run_items WHERE run_id = ? AND status = 'grading')
                    """,
                    (status, reason, run.session_id, run.id),
                )
                conn.execute(
                    """
                    UPDATE grading_run_items SET status = ?, disposition_reason = ?,
                        updated_at = datetime('now','localtime')
                    WHERE run_id = ? AND status = 'grading'
                    """,
                    (status, reason, run.id),
                )
                conn.execute(
                    "UPDATE grading_sessions SET status = ?, updated_at = datetime('now','localtime') "
                    "WHERE id = ? AND status = 'running'",
                    ("completed" if cancelled else "failed", run.session_id),
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def resume_exact(
        self,
        run_id: int,
        session_id: int,
        config_fingerprint: str,
        grading_mode: str,
    ) -> GradingRun:
        return self._activate_exact(
            run_id=run_id,
            session_id=session_id,
            config_fingerprint=config_fingerprint,
            grading_mode=grading_mode,
            allowed_states=("paused",),
        )

    def reopen_for_supplement(
        self,
        run_id: int,
        session_id: int,
        config_fingerprint: str,
        grading_mode: str,
    ) -> GradingRun:
        return self._activate_exact(
            run_id=run_id,
            session_id=session_id,
            config_fingerprint=config_fingerprint,
            grading_mode=grading_mode,
            allowed_states=FINISHED_RUN_STATES,
        )

    def _activate_exact(
        self,
        *,
        run_id: int,
        session_id: int,
        config_fingerprint: str,
        grading_mode: str,
        allowed_states: tuple[str, ...],
    ) -> GradingRun:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT * FROM grading_runs WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                    (int(session_id),),
                ).fetchone()
                if (
                    row is None
                    or int(row["id"]) != int(run_id)
                    or str(row["state"]) not in allowed_states
                    or str(row["config_fingerprint"]) != str(config_fingerprint)
                    or str(row["grading_mode"]) != str(grading_mode)
                ):
                    raise GradingRunResumeMismatchError(
                        "grading run configuration or state does not match"
                    )
                if allowed_states == ("paused",):
                    _reconcile_committed_run_items(conn, int(run_id))
                active = conn.execute(
                    "SELECT id FROM grading_runs WHERE session_id = ? "
                    "AND state IN ('running','pause_requested') AND id <> ? LIMIT 1",
                    (int(session_id), int(run_id)),
                ).fetchone()
                if active is not None:
                    raise GradingRunResumeMismatchError(
                        "another grading run is already active"
                    )
                conn.execute(
                    "UPDATE grading_runs SET state = 'running', finished_at = NULL, "
                    "updated_at = datetime('now','localtime') WHERE id = ?",
                    (int(run_id),),
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return GradingRun(
            int(row["id"]),
            str(row["run_token"]),
            int(row["session_id"]),
            str(row["config_fingerprint"]),
            str(row["grading_mode"]),
            "running",
        )

    def latest(self, session_id: int) -> GradingRun | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM grading_runs WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return GradingRun(
            int(row["id"]),
            row["run_token"],
            int(row["session_id"]),
            row["config_fingerprint"],
            row["grading_mode"],
            row["state"],
        )

    def get_run(self, run_id: int) -> GradingRun | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM grading_runs WHERE id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        return GradingRun(
            int(row["id"]),
            row["run_token"],
            int(row["session_id"]),
            row["config_fingerprint"],
            row["grading_mode"],
            row["state"],
        )

    # ---------- 明细项 ----------
    def add_item(
        self,
        run_id: int,
        *,
        source_label: str,
        student_id: int,
        paper_fingerprint: str,
        config_fingerprint: str,
        status: str,
        paper_id: int | None = None,
        disposition_reason: str | None = None,
        result_id: int | None = None,
    ) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT INTO grading_run_items "
                "(run_id, paper_id, student_id, source_label, paper_fingerprint, "
                " config_fingerprint, status, disposition_reason, result_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    paper_id,
                    student_id,
                    source_label,
                    paper_fingerprint,
                    config_fingerprint,
                    status,
                    disposition_reason,
                    result_id,
                ),
            )
            return int(cursor.lastrowid)

    def mark_grading(self, run_item_id: int) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE grading_run_items SET status = 'grading', "
                "attempt_count = attempt_count + 1, "
                "updated_at = datetime('now','localtime') WHERE id = ? AND status = 'pending'",
                (run_item_id,),
            )

    def set_item_status(
        self,
        run_item_id: int,
        status: str,
        *,
        result_id: int | None = None,
        disposition_reason: str | None = None,
    ) -> None:
        # The grade may be saved even if the optional start update failed.
        with self._connect() as conn:
            conn.execute(
                "UPDATE grading_run_items SET status = ?, "
                "result_id = COALESCE(?, result_id), disposition_reason = ?, "
                "updated_at = datetime('now','localtime') WHERE id = ? AND status IN ('pending', 'grading')",
                (status, result_id, disposition_reason, run_item_id),
            )

    def counts(self, run_id: int) -> dict[str, int]:
        result = {status: 0 for status in ITEM_STATUSES}
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT COALESCE(saved.saved_status, i.status) AS item_status, COUNT(*) AS c
                FROM grading_run_items i JOIN grading_runs r ON r.id = i.run_id
                LEFT JOIN ({_COMMITTED_RUN_ITEMS}) AS saved
                  ON saved.item_id = i.id AND r.state = 'paused'
                WHERE i.run_id = ? GROUP BY item_status
                """,
                (run_id, run_id),
            ).fetchall()
        for row in rows:
            result[row["item_status"]] = int(row["c"])
        result["skipped"] = result["skipped_existing"] + result["skipped_duplicate"]
        result["total"] = sum(result[status] for status in ITEM_STATUSES)
        return result

    def pending_items(self, run_id: int) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT i.*, p.front_image, p.back_image, p.ocr_name, p.processing_status, p.error_message,
                       COALESCE(s.name, p.ocr_name, i.source_label) AS student_name
                FROM grading_run_items i
                LEFT JOIN exam_papers p ON p.id = i.paper_id
                LEFT JOIN students s ON s.id = i.student_id
                WHERE i.run_id = ? AND i.status = 'pending'
                ORDER BY i.id ASC
                """,
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]
