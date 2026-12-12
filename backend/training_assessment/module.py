from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import CancelledError as FutureCancelledError
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from backend.file_access import ControlledFileForbidden, resolve_controlled_path
from backend.llm.diagnostics import JsonlDiagnosticJournal, _call_id
from backend.llm.errors import LLMErrorCategory, LLMRequestDeferred, classify_transport_error
from backend.llm.json_repair import parse_json_object_locally
from backend.llm.usage import is_truncation_finish_reason
from backend.training_assessment.adapters import AssessmentContextExceeded
from backend.training_assessment.contracts import (
    POINT_STATES,
    AssessmentActionCommand,
    AssessmentGatewayResponse,
    AssessmentItem,
    AssessmentPage,
    AssessmentRawResponse,
    AssessmentUsage,
    EvidenceSyncCommand,
    ModelPointResult,
    ReviewPointCommand,
    TrainingAssessmentGateway,
    TrainingAssessmentRequest,
    TrainingEvidenceSink,
    TrainingPaperOutcome,
    stable_hash,
)
from backend.training_assessment.evidence import has_complete_feedback
from question_bank.atomic_files import write_json_atomic
from question_bank.database.schema import connect, initialize_database
from question_bank.stored_json import load_stored_json, stored_json_text

MAX_PAGE_BYTES = 20 * 1024 * 1024
MAX_SUBMISSION_BYTES = 80 * 1024 * 1024
RECOVERABLE_ERRORS = frozenset({
    "response_saved", "storage_failure", "interrupted_after_request", "result_unknown", "timeout",
})


class TrainingAssessmentError(RuntimeError):
    pass


class SubmissionAssessmentNotFound(TrainingAssessmentError):
    pass


class AssessmentRevisionConflict(TrainingAssessmentError):
    def __init__(self, expected_revision: int, current_revision: int) -> None:
        self.expected_revision = int(expected_revision)
        self.current_revision = int(current_revision)
        super().__init__(
            "assessment revision conflict: "
            f"expected {expected_revision}, current {current_revision}"
        )


class AssessmentInputInvalid(TrainingAssessmentError):
    pass


class AssessmentResponseInvalid(TrainingAssessmentError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AssessmentReviewConflict(TrainingAssessmentError):
    def __init__(self, expected_revision: int, current_revision: int) -> None:
        self.expected_revision = int(expected_revision)
        self.current_revision = int(current_revision)
        super().__init__(
            "assessment review conflict: "
            f"expected {expected_revision}, current {current_revision}"
        )


class AssessmentOperationConflict(TrainingAssessmentError):
    pass


class TrainingAssessmentModule:
    """Deep module for one-request, non-score training assessment."""

    def __init__(
        self,
        *,
        db_path: Path,
        data_root: Path,
        gateway: TrainingAssessmentGateway,
        evidence_sink: TrainingEvidenceSink | None = None,
        clock: Any | None = None,
        semester_mastery: Any | None = None,
        next_round_profile=None,
        handout_export_db_path: Path | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.data_root = Path(data_root)
        self.gateway = gateway
        self.evidence_sink = evidence_sink
        self.semester_mastery = semester_mastery
        self.next_round_profile = next_round_profile
        self.handout_export_db_path = handout_export_db_path
        self.clock = clock or (lambda: datetime.now().isoformat(timespec="seconds"))
        self.artifact_root = (
            self.data_root / "question_bank" / "training_submissions"
        )
        self.response_root = self.artifact_root / "assessment_responses"

    def assess(
        self,
        submission_id: str,
        expected_revision: int,
    ) -> TrainingPaperOutcome:
        clean_id = _identifier(submission_id)
        clean_revision = int(expected_revision)
        if clean_revision < 1:
            raise ValueError("expected_revision must be positive")
        initialize_database(self.db_path)
        existing = self._outcome_by_submission(clean_id, clean_revision)
        if existing is not None:
            return existing
        with _submission_lock(clean_id):
            with connect(self.db_path) as connection:
                connection.execute("BEGIN IMMEDIATE")
                existing = self._find_run(connection, clean_id, clean_revision)
                if existing is not None:
                    return self._outcome(existing["run_id"], connection=connection)
                request, page_rows = self._load_request(connection, clean_id, clean_revision)
                run_id = _assessment_run_id(clean_id, clean_revision)
                self._reserve_run(connection, run_id, request)
            return self._execute_attempt(run_id, run_id, request, page_rows)

    def start_manual(
        self,
        submission_id: str,
        expected_revision: int,
    ) -> TrainingPaperOutcome:
        clean_id = _identifier(submission_id)
        clean_revision = int(expected_revision)
        if clean_revision < 1:
            raise ValueError("expected_revision must be positive")
        initialize_database(self.db_path)
        existing = self._outcome_by_submission(clean_id, clean_revision)
        if existing is not None and existing.status != "running":
            return existing
        lock = _submission_lock(clean_id)
        with lock:
            existing = self._outcome_by_submission(
                clean_id,
                clean_revision,
            )
            if existing is not None:
                return existing
            with connect(self.db_path) as connection:
                request, page_rows = self._load_request(connection, clean_id, clean_revision)
            self._load_pages(page_rows)
            run_id = _assessment_run_id(clean_id, clean_revision)
            reserved = self._reserve_manual_run(run_id, request)
            if not reserved:
                repeated = self._outcome_by_submission(
                    clean_id,
                    clean_revision,
                )
                if repeated is None:
                    raise TrainingAssessmentError(
                        "assessment run reservation did not converge"
                    )
                return repeated
            return self._require_outcome(run_id)

    def _execute_attempt(
        self,
        run_id: str,
        attempt_id: str,
        request: TrainingAssessmentRequest,
        page_rows: Sequence[Mapping[str, Any]],
    ) -> TrainingPaperOutcome:
        request_id = _assessment_request_id(run_id, attempt_id)
        sent = False

        def before_send_attempt(number: int) -> Callable[[], None]:
            nonlocal sent
            if number != 1:
                raise TrainingAssessmentError("training assessment allows one send per attempt")
            restore = self._record_request_started(run_id, attempt_id, request)
            sent = True

            def undo() -> None:
                nonlocal sent
                restore()
                sent = False

            return undo

        status = "failed"
        try:
            if self._should_stop(run_id):
                raise LLMRequestDeferred()
            request = replace(request, pages=self._load_pages(page_rows))
            raw = self.gateway.assess(
                request,
                operation_id=run_id,
                request_id=request_id,
                should_stop=lambda: self._should_stop(run_id),
                before_send_attempt=before_send_attempt,
            )
        except LLMRequestDeferred:
            status, error = "cancelled", "paused_before_request"
        except (asyncio.CancelledError, FutureCancelledError):
            status, error = "cancelled", "cancelled"
        except AssessmentRevisionConflict:
            error = "source_changed"
        except (AssessmentInputInvalid, OSError) as exc:
            error = "input_unavailable" if not sent else self._request_error(exc)
        except AssessmentContextExceeded:
            error = "context_limit"
        except Exception as exc:
            error = self._request_error(exc) if sent else "request_not_sent"
        else:
            return self._receive_response(run_id, attempt_id, request_id, request, raw)
        self._finish_failure(run_id, status, error, attempt_id)
        return self._require_outcome(run_id)

    @staticmethod
    def _request_error(exc: Exception) -> str:
        category = classify_transport_error(exc)
        if category in {
            None, LLMErrorCategory.CONNECTION, LLMErrorCategory.TIMEOUT,
            LLMErrorCategory.SERVER_TRANSIENT,
        }:
            return "result_unknown"
        return "model_failure"

    def _receive_response(
        self,
        run_id: str,
        attempt_id: str,
        request_id: str,
        request: TrainingAssessmentRequest,
        raw: AssessmentRawResponse,
    ) -> TrainingPaperOutcome:
        error = "storage_failure"
        try:
            write_json_atomic(self.response_root / f"{request_id}.json", asdict(raw))
            error = "response_saved"
            response = _parse_assessment_response(raw)
            with connect(self.db_path) as connection:
                connection.execute("BEGIN IMMEDIATE")
                run = self._reviewable_run(
                    connection, request.submission_id, request.submission_revision
                )
                attempt = self._latest_attempt(connection, run_id)
                if (
                    run["run_id"] == run_id
                    and run["status"] == "running"
                    and attempt is not None
                    and attempt["attempt_id"] == attempt_id
                    and attempt["status"] == "running"
                    and attempt["request_count"] == 1
                ):
                    self._store_candidates(connection, run, attempt_id, request.items, response)
        except AssessmentRevisionConflict:
            self._finish_failure(run_id, "failed", "source_changed", attempt_id)
        except AssessmentResponseInvalid as exc:
            self._finish_failure(run_id, "failed", exc.code, attempt_id)
        except Exception:
            self._finish_failure(run_id, "failed", error, attempt_id)
        return self._require_outcome(run_id)

    def get_outcome(
        self,
        submission_id: str,
        submission_revision: int,
    ) -> TrainingPaperOutcome | None:
        return self._outcome_by_submission(
            _identifier(submission_id),
            _positive_revision(submission_revision),
        )

    @staticmethod
    def _paper_group(row: dict[str, Any]) -> str:
        cutoff = datetime.now().timestamp() - 30 * 86400
        try:
            stamp = datetime.fromisoformat(str(row["last_activity_at"]).replace(" ", "T")).timestamp()
        except ValueError:
            stamp = 0
        if stamp < cutoff:
            return "older"
        if row["stage"] == "waiting":
            return "waiting"
        if row["stage"] in ("done", "exported"):
            return "done"
        return "needs_you"

    @staticmethod
    def _paper_ts(value) -> float | None:
        if value is None:
            return None
        try:
            dt = datetime.fromisoformat(str(value).replace(" ", "T"))
        except ValueError:
            return None
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return dt.timestamp()

    @staticmethod
    def _class_label(raw) -> str:
        raw = str(raw or "")
        if not raw or raw.endswith("班"):
            return raw
        return f"{raw}班"

    @staticmethod
    def _paper_title(names: list[str], class_label: str) -> str:
        if len(names) <= 3:
            return "、".join(names) if names else "未命名草稿"
        if class_label:
            return f"{class_label} {len(names)} 人"
        return "、".join(names[:3]) + f" 等 {len(names)} 人"

    @staticmethod
    def _needs_review(point: dict[str, Any]) -> bool:
        state = point.get("state")
        return not state or (not point.get("teacher_locked")
                             and state in ("uncertain", "unreadable"))

    @staticmethod
    def _latest_instances(instances) -> dict[str, Any]:
        latest: dict[str, Any] = {}
        for inst in instances:
            sid = str(inst["student_id"])
            current = latest.get(sid)
            if current is None or int(inst["series_version"]) >= int(current["series_version"]):
                latest[sid] = inst
        return latest

    def _paper_rows(self, connection, draft_id: str | None = None) -> list[dict[str, Any]]:
        where = """
            WHERE dismissed_at IS NULL
              AND (students_json IS NOT NULL
                   OR EXISTS (SELECT 1 FROM personalized_paper_instances p
                              WHERE p.draft_id = personalized_recommendation_drafts.draft_id
                                AND p.status = 'frozen'))
        """
        params: list[Any] = []
        if draft_id is not None:
            where += " AND draft_id = ?"
            params.append(draft_id)
        drafts = connection.execute(
            f"""
            SELECT draft_id, status, created_at, updated_at, purpose, paper_mode,
                   question_count, students_json, handout_exported_at,
                   handout_export_format
            FROM personalized_recommendation_drafts
            {where}
            ORDER BY created_at DESC, draft_id
            """,
            params,
        ).fetchall()
        rows: list[dict[str, Any]] = []
        for draft in drafts:
            draft_id = str(draft["draft_id"])
            students_json = json.loads(draft["students_json"] or "[]")
            instances = connection.execute(
                """
                SELECT paper_instance_id, student_id, student_name_snapshot,
                       class_id_snapshot, status, revision, series_version,
                       created_at, updated_at
                FROM personalized_paper_instances WHERE draft_id = ?
                """,
                (draft_id,),
            ).fetchall()
            latest = self._latest_instances(instances)
            roster: list[dict[str, str]] = []
            seen: set[str] = set()
            for s in students_json:
                sid = str(s.get("student_id") or "")
                roster.append({"sid": sid, "name": str(s.get("student_name") or ""),
                               "class_id": str(s.get("class_id") or "")})
                seen.add(sid)
            for sid, inst in latest.items():
                if sid not in seen:
                    roster.append({"sid": sid,
                                   "name": str(inst["student_name_snapshot"] or ""),
                                   "class_id": str(inst["class_id_snapshot"] or "")})
                    seen.add(sid)
            printed_sids = {sid for sid, i in latest.items() if str(i["status"]) == "frozen"}
            names = ([r["name"] for r in roster if r["sid"] in printed_sids]
                     if printed_sids else [r["name"] for r in roster])
            classes = ({r["class_id"] for r in roster if r["sid"] in printed_sids}
                       if printed_sids else {r["class_id"] for r in roster})
            classes.discard("")
            class_label = (self._class_label(next(iter(classes)))
                           if len(classes) == 1 else "")
            batch_items = connection.execute(
                """
                SELECT bi.status AS item_status, COUNT(*) AS total
                FROM personalized_paper_batch_items bi
                JOIN personalized_paper_batches b ON b.batch_run_id = bi.batch_run_id
                WHERE b.draft_id = ? GROUP BY bi.status
                """,
                (draft_id,),
            ).fetchall()
            item_counts = {str(r["item_status"]): int(r["total"]) for r in batch_items}
            latest_batch = connection.execute(
                """
                SELECT status, succeeded_count, updated_at, created_at
                FROM personalized_paper_batches WHERE draft_id = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (draft_id,),
            ).fetchone()
            subs = connection.execute(
                """
                SELECT s.submission_id, s.paper_instance_id, s.student_id, s.status,
                       s.revision, s.created_at, s.updated_at, s.expected_total_pages
                FROM training_submissions s
                JOIN personalized_paper_instances p ON p.paper_instance_id = s.paper_instance_id
                WHERE p.draft_id = ? AND s.status <> 'cancelled'
                """,
                (draft_id,),
            ).fetchall()
            scan_issue_pages = int(connection.execute(
                """
                SELECT COUNT(*) FROM training_submission_pages page
                JOIN training_scan_batches b ON b.batch_id = page.batch_id
                JOIN (SELECT DISTINCT paper_batch_id, draft_id FROM personalized_paper_instances) p
                  ON p.paper_batch_id = b.paper_batch_id
                LEFT JOIN training_submissions s ON s.submission_id = page.submission_id
                WHERE p.draft_id = ? AND b.status <> 'cancelled'
                  AND COALESCE(s.status, '') <> 'cancelled'
                  AND page.issue_code IS NOT NULL AND page.issue_code <> ''
                  AND page.state NOT IN ('replaced', 'dismissed')
                """,
                (draft_id,),
            ).fetchone()[0])
            returned_sids = {str(s["student_id"]) for s in subs}
            runs = connection.execute(
                """
                SELECT r.run_id, r.status, r.updated_at, r.submission_id,
                       f.feedback_json
                FROM training_submissions s
                JOIN personalized_paper_instances p ON p.paper_instance_id = s.paper_instance_id
                JOIN training_scan_batches b ON b.batch_id = s.batch_id
                JOIN training_assessment_runs r
                  ON r.submission_id = s.submission_id AND r.submission_revision = s.revision
                LEFT JOIN training_feedback_snapshots f
                  ON f.submission_id = s.submission_id AND f.submission_revision = s.revision
                WHERE p.draft_id = ? AND s.status <> 'cancelled'
                  AND b.status <> 'cancelled' AND r.status <> 'running'
                """,
                (draft_id,),
            ).fetchall()
            to_review = to_publish = published = 0
            review_points = 0
            for row in runs:
                if str(row["status"]) == "failed":
                    continue
                outcome = self._outcome(str(row["run_id"]), connection=connection)
                if outcome is None or not outcome.questions:
                    continue
                review_points += sum(
                    1 for q in outcome.questions for pt in q["review_points"]
                    if self._needs_review(pt)
                )
                if any(q["review_status"] != "completed" for q in outcome.questions):
                    to_review += 1
                else:
                    feedback = json.loads(row["feedback_json"]) if row["feedback_json"] else {}
                    if has_complete_feedback(
                        connection, feedback, outcome.submission_id, outcome.submission_revision,
                        outcome.review_revision, outcome.expected_question_count,
                    ):
                        published += 1
                    else:
                        to_publish += 1
            judged_sub_ids = {str(r["submission_id"]) for r in runs}
            to_judge = sum(
                1 for s in subs
                if str(s["status"]) == "ready" and str(s["submission_id"]) not in judged_sub_ids
            ) + sum(1 for r in runs if str(r["status"]) == "failed")
            missing = len([sid for sid in printed_sids if sid not in returned_sids])
            missing_names = [
                r["name"] for r in roster
                if r["sid"] in printed_sids and r["sid"] not in returned_sids
            ][:3]
            stamps = [
                self._paper_ts(value)
                for value in [draft["updated_at"], draft["created_at"]]
                + [i["updated_at"] for i in instances]
                + [i["created_at"] for i in instances]
                + [s["updated_at"] for s in subs] + [s["created_at"] for s in subs]
                + [r["updated_at"] for r in runs]
                + ([latest_batch["updated_at"], latest_batch["created_at"]]
                   if latest_batch is not None else [])
            ]
            stamps = [v for v in stamps if v is not None]
            last_activity = (
                datetime.fromtimestamp(max(stamps)).strftime("%Y-%m-%d %H:%M:%S")
                if stamps else str(draft["created_at"])
            )
            purpose = str(draft["purpose"] or "training")
            counts = {
                "printed": len(printed_sids), "returned": len(returned_sids & printed_sids),
                "missing": missing, "scan_issue_pages": scan_issue_pages,
                "to_judge": to_judge, "to_review": to_review,
                "review_points": review_points, "to_publish": to_publish,
                "published": published, "failed_print": item_counts.get("failed", 0),
            }
            if purpose == "handout":
                stage = "to_export" if not draft["handout_exported_at"] else "exported"
            elif not printed_sids:
                if latest_batch is not None and int(latest_batch["succeeded_count"] or 0) == 0 and str(latest_batch["status"]) != "creating":
                    stage = "print_failed"
                else:
                    stage = "draft" if str(draft["status"]) == "draft" else "to_print"
            elif scan_issue_pages:
                stage = "scan_issue"
            elif to_review:
                stage = "to_review"
            elif to_judge:
                stage = "to_judge"
            elif to_publish:
                stage = "to_publish"
            elif missing:
                stage = "waiting"
            else:
                stage = "done"
            rows.append({
                "draft_id": draft_id, "kind": "handout" if purpose == "handout" else "training",
                "title": self._paper_title(names, class_label),
                "class_label": class_label,
                "student_count": len(printed_sids) or len(roster),
                "question_count": draft["question_count"],
                "paper_mode": draft["paper_mode"], "created_at": str(draft["created_at"]),
                "printed_at": str(latest_batch["created_at"]) if latest_batch is not None and printed_sids else None,
                "last_activity_at": last_activity, "stage": stage,
                "counts": counts, "missing_student_names": missing_names,
                "_students_json": students_json,
                "_handout_exported_at": draft["handout_exported_at"],
            })
        return rows

    def paper_summaries(self, older_offset: int = 0) -> dict[str, Any]:
        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN DEFERRED")
            rows = self._paper_rows(connection)
        items: list[dict[str, Any]] = []
        older: list[dict[str, Any]] = []
        for row in sorted(rows, key=lambda r: str(r["last_activity_at"]), reverse=True):
            row["group"] = self._paper_group(row)
            if row["group"] == "older":
                older.append(row)
            else:
                items.append(row)
        items += older[int(older_offset):int(older_offset) + 20]
        for row in items:
            row.pop("_students_json", None)
            row.pop("_handout_exported_at", None)
        return {"items": items, "older_total": len(older), "older_offset": int(older_offset)}

    def paper_detail(self, draft_id: str) -> dict[str, Any] | None:
        clean_id = _identifier(draft_id)
        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN DEFERRED")
            draft = connection.execute(
                """
                SELECT draft_id, status, created_at, updated_at, purpose, paper_mode,
                       question_count, students_json, handout_exported_at, handout_export_format
                FROM personalized_recommendation_drafts
                WHERE draft_id = ? AND dismissed_at IS NULL
                """,
                (clean_id,),
            ).fetchone()
            if draft is None:
                return None
            summary = self._paper_rows(connection, clean_id)
            if not summary:
                return None
            summary[0]["group"] = self._paper_group(summary[0])
            summary[0].pop("_students_json", None)
            summary[0].pop("_handout_exported_at", None)
            instances = connection.execute(
                """
                SELECT paper_instance_id, student_id, student_name_snapshot,
                       class_id_snapshot, status, revision, series_version
                FROM personalized_paper_instances WHERE draft_id = ?
                """,
                (clean_id,),
            ).fetchall()
            inst_by_student = self._latest_instances(instances)
            frozen_ids = [str(inst["paper_instance_id"]) for inst in inst_by_student.values()
                          if inst["status"] == "frozen"]
            frozen_times: dict[str, list[int | None]] = {}
            if frozen_ids:
                for inst, raw in connection.execute("""
                    SELECT paper_instance_id, recommendation_snapshot_json
                    FROM personalized_paper_items
                    WHERE paper_instance_id IN (SELECT value FROM json_each(?))
                    """, (json.dumps(frozen_ids),)):
                    minutes = load_stored_json(raw).get("estimated_minutes")
                    frozen_times.setdefault(str(inst), []).append(minutes if type(minutes) is int and minutes >= 0 else None)
            subs = connection.execute(
                """
                SELECT s.submission_id, s.paper_instance_id, s.status, s.revision
                FROM training_submissions s
                JOIN personalized_paper_instances p ON p.paper_instance_id = s.paper_instance_id
                WHERE p.draft_id = ? AND s.status <> 'cancelled'
                """,
                (clean_id,),
            ).fetchall()
            pages_missing = {
                str(r["paper_instance_id"])
                for r in connection.execute(
                    """
                    SELECT DISTINCT page.paper_instance_id
                    FROM training_submission_pages page
                    JOIN personalized_paper_instances p
                      ON p.paper_instance_id = page.paper_instance_id
                    WHERE p.draft_id = ? AND page.issue_code IS NOT NULL
                      AND page.issue_code <> ''
                      AND page.state NOT IN ('replaced', 'dismissed')
                    """,
                    (clean_id,),
                ).fetchall()
            }
            runs = connection.execute(
                """
                SELECT r.run_id, r.status, r.submission_id, f.feedback_json
                FROM training_submissions s
                JOIN personalized_paper_instances p ON p.paper_instance_id = s.paper_instance_id
                JOIN training_scan_batches b ON b.batch_id = s.batch_id
                JOIN training_assessment_runs r
                  ON r.submission_id = s.submission_id AND r.submission_revision = s.revision
                LEFT JOIN training_feedback_snapshots f
                  ON f.submission_id = s.submission_id AND f.submission_revision = s.revision
                WHERE p.draft_id = ? AND s.status <> 'cancelled' AND b.status <> 'cancelled'
                  AND r.status <> 'running'
                """,
                (clean_id,),
            ).fetchall()
            run_by_sub: dict[str, dict[str, Any]] = {}
            for row in runs:
                outcome = self._outcome(str(row["run_id"]), connection=connection)
                if outcome is not None:
                    run_by_sub[str(row["submission_id"])] = {"outcome": outcome, "row": row}
            students_json = json.loads(draft["students_json"] or "[]")
            if not students_json:
                students_json = [
                    {"student_id": i["student_id"],
                     "student_name": i["student_name_snapshot"],
                     "class_id": i["class_id_snapshot"], "item_count": None}
                    for i in instances
                ]
            students: list[dict[str, Any]] = []
            for s in students_json:
                sid = str(s.get("student_id") or "")
                inst = inst_by_student.get(sid)
                inst_ids = {str(i["paper_instance_id"]) for i in instances
                            if str(i["student_id"]) == sid}
                sub = next((x for x in subs if str(x["paper_instance_id"]) in inst_ids), None)
                if inst is None:
                    print_state = "not_printed"
                elif str(inst["status"]) == "frozen":
                    print_state = "printed"
                elif str(inst["status"]) == "failed":
                    print_state = "failed"
                else:
                    print_state = "not_printed"
                returned = None
                judged = None
                met = total = points = None
                mastery = None
                if sub is not None:
                    returned = ("missing_pages" if str(sub["paper_instance_id"]) in pages_missing else "returned")
                    hit = run_by_sub.get(str(sub["submission_id"]))
                    if hit is None:
                        judged = "to_judge" if str(sub["status"]) == "ready" else None
                    else:
                        outcome = hit["outcome"]
                        total = sum(len(q["review_points"]) for q in outcome.questions)
                        met = sum(1 for q in outcome.questions for pt in q["review_points"] if pt.get("state") == "met")
                        points = sum(1 for q in outcome.questions for pt in q["review_points"] if self._needs_review(pt))
                        if str(hit["row"]["status"]) == "failed":
                            judged = "failed"
                        elif any(q["review_status"] != "completed" for q in outcome.questions):
                            judged = "to_review"
                        else:
                            judged = "judged"
                            feedback = json.loads(hit["row"]["feedback_json"]) if hit["row"]["feedback_json"] else {}
                            if has_complete_feedback(
                                connection, feedback, outcome.submission_id, outcome.submission_revision,
                                outcome.review_revision, outcome.expected_question_count,
                            ):
                                mastery = "published"
                            else:
                                mastery = "to_publish"
                estimates = frozen_times.get(str(inst["paper_instance_id"])) if print_state == "printed" else None
                minutes = s.get("estimated_minutes")
                if print_state == "printed":
                    minutes = sum(m for m in estimates if m is not None) if estimates and None not in estimates else None
                students.append({
                    "student_id": sid, "student_name": str(s.get("student_name") or ""),
                    "class_label": self._class_label(s.get("class_id")),
                    "item_count": int(s.get("item_count") or 0),
                    "estimated_minutes": minutes,
                    "paper_instance_id": str(inst["paper_instance_id"]) if inst is not None else None,
                    "submission_id": str(sub["submission_id"]) if sub is not None else None,
                    "print": print_state, "returned": returned, "judged": judged,
                    "met_count": met, "total_count": total,
                    "review_points": points, "mastery": mastery,
                })
            handout = None
            if str(draft["purpose"] or "") == "handout" and draft["handout_exported_at"]:
                handout = {"exported_at": str(draft["handout_exported_at"]),
                           "format": str(draft["handout_export_format"] or "")}
            return {"summary": summary[0], "students": students, "handout": handout}

    def dismiss_draft(self, draft_id: str) -> None:
        clean_id = _identifier(draft_id)
        initialize_database(self.db_path)
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            frozen = connection.execute(
                "SELECT COUNT(*) FROM personalized_paper_instances WHERE draft_id = ? AND status = 'frozen'",
                (clean_id,),
            ).fetchone()[0]
            if int(frozen) > 0:
                raise AssessmentRevisionConflict(clean_id, 1)
            connection.execute(
                "UPDATE personalized_recommendation_drafts SET dismissed_at = datetime('now','localtime') WHERE draft_id = ?",
                (clean_id,),
            )
            connection.commit()

    def sync_evidence(
        self,
        submission_id: str,
        submission_revision: int,
        command: EvidenceSyncCommand,
    ) -> dict[str, Any]:
        from backend.training_assessment.evidence import (
            TrainingEvidencePublisher,
        )

        clean_id = _identifier(submission_id)
        clean_revision = _positive_revision(submission_revision)
        initialize_database(self.db_path)
        return TrainingEvidencePublisher(
            db_path=self.db_path,
            data_root=self.data_root,
            outcome_loader=self.get_outcome,
            semester_mastery=self.semester_mastery,
            sink=self.evidence_sink,
            clock=lambda: _aware_clock(self.clock()),
            next_round_profile=self.next_round_profile,
            handout_export_db_path=self.handout_export_db_path,
        ).sync(clean_id, clean_revision, command)

    def replay_evidence_outbox(
        self,
        max_items: int | None = None,
    ) -> dict[str, Any]:
        from backend.training_assessment.evidence import (
            TrainingEvidencePublisher,
        )

        initialize_database(self.db_path)
        return TrainingEvidencePublisher(
            db_path=self.db_path,
            data_root=self.data_root,
            outcome_loader=self.get_outcome,
            semester_mastery=self.semester_mastery,
            sink=self.evidence_sink,
            clock=lambda: _aware_clock(self.clock()),
            next_round_profile=self.next_round_profile,
            handout_export_db_path=self.handout_export_db_path,
        ).replay(max_items)

    def get_feedback(
        self,
        submission_id: str,
        submission_revision: int,
    ) -> dict[str, Any] | None:
        from backend.training_assessment.evidence import (
            TrainingEvidencePublisher,
        )

        clean_id = _identifier(submission_id)
        clean_revision = _positive_revision(submission_revision)
        return TrainingEvidencePublisher(
            db_path=self.db_path,
            data_root=self.data_root,
            outcome_loader=self.get_outcome,
            semester_mastery=self.semester_mastery,
            sink=self.evidence_sink,
            clock=lambda: _aware_clock(self.clock()),
            next_round_profile=self.next_round_profile,
        ).get_feedback(clean_id, clean_revision)

    def review_point(
        self,
        submission_id: str,
        submission_revision: int,
        command: ReviewPointCommand,
    ) -> TrainingPaperOutcome:
        clean_id = _identifier(submission_id)
        clean_revision = _positive_revision(submission_revision)
        initialize_database(self.db_path)
        now = self._now()
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            run = self._reviewable_run(
                connection,
                clean_id,
                clean_revision,
            )
            current_review_revision = int(run["review_revision"])
            if current_review_revision != command.expected_review_revision:
                raise AssessmentReviewConflict(
                    command.expected_review_revision,
                    current_review_revision,
                )
            expected_point = self._expected_point(
                connection,
                clean_id,
                clean_revision,
                command.task_item_code,
                command.point_id,
            )
            next_revision = current_review_revision + 1
            lock_id = stable_hash(
                {
                    "submission_id": clean_id,
                    "submission_revision": clean_revision,
                    "task_item_code": command.task_item_code,
                    "point_id": command.point_id,
                }
            )
            connection.execute(
                """
                INSERT INTO training_point_locks (
                    lock_id, run_id, submission_id, submission_revision,
                    task_item_code, point_id, final_state,
                    teacher_evidence, teacher_reason, actor_ref,
                    lock_revision, expected_point_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (
                    submission_id, submission_revision,
                    task_item_code, point_id
                ) DO UPDATE SET
                    final_state = excluded.final_state,
                    teacher_evidence = excluded.teacher_evidence,
                    teacher_reason = excluded.teacher_reason,
                    actor_ref = excluded.actor_ref,
                    lock_revision = excluded.lock_revision,
                    expected_point_json = excluded.expected_point_json,
                    updated_at = excluded.updated_at
                """,
                (
                    lock_id,
                    str(run["run_id"]),
                    clean_id,
                    clean_revision,
                    command.task_item_code,
                    command.point_id,
                    command.final_state,
                    command.teacher_evidence,
                    command.teacher_reason,
                    command.actor_ref,
                    next_revision,
                    _json(expected_point),
                    now,
                    now,
                ),
            )
            self._advance_review_revision(
                connection,
                str(run["run_id"]),
                current_review_revision,
                next_revision,
                now,
            )
            self._insert_event(
                connection,
                run_id=str(run["run_id"]),
                token=command.operation_token,
                fingerprint="0" * 64,  # Unused for local teacher review.
                event_type="review_point",
                actor_ref=command.actor_ref,
                from_revision=current_review_revision,
                to_revision=next_revision,
                detail={
                    "task_item_code": command.task_item_code,
                    "point_id": command.point_id,
                    "final_state": command.final_state,
                    "learning_impact": command.learning_impact,
                },
                now=now,
            )
            connection.commit()
            run_id = str(run["run_id"])
        return self._require_outcome(run_id)

    def pause(
        self,
        submission_id: str,
        submission_revision: int,
        command: AssessmentActionCommand,
    ) -> TrainingPaperOutcome:
        return self._change_control(
            submission_id, submission_revision, "pause", command
        )

    def resume(
        self,
        submission_id: str,
        submission_revision: int,
        command: AssessmentActionCommand,
    ) -> TrainingPaperOutcome:
        return self.recover(submission_id, submission_revision, command)

    def cancel(
        self,
        submission_id: str,
        submission_revision: int,
        command: AssessmentActionCommand,
    ) -> TrainingPaperOutcome:
        return self._change_control(
            submission_id, submission_revision, "cancel", command
        )

    def recover(
        self,
        submission_id: str,
        submission_revision: int,
        command: AssessmentActionCommand,
    ) -> TrainingPaperOutcome:
        clean_id = _identifier(submission_id)
        clean_revision = _positive_revision(submission_revision)
        initialize_database(self.db_path)
        lock = _submission_lock(clean_id)
        if not lock.acquire(blocking=False):
            with connect(self.db_path) as connection:
                run = self._reviewable_run(connection, clean_id, clean_revision)
                return self._outcome(run["run_id"], connection=connection)
        try:
            return self._recover_attempt(clean_id, clean_revision, command)
        finally:
            lock.release()

    def _recover_attempt(
        self,
        submission_id: str,
        submission_revision: int,
        command: AssessmentActionCommand,
    ) -> TrainingPaperOutcome:
        fingerprint = self._action_fingerprint("recover", submission_id, submission_revision, command)
        run_id = _assessment_run_id(submission_id, submission_revision)
        response = None
        with connect(self.db_path) as lookup:
            attempt = self._latest_attempt(lookup, run_id)
        error = "interrupted_before_request"
        if attempt is not None and attempt["request_count"] == 1:
            error = "interrupted_after_request"
            if attempt["status"] == "running" or attempt["error_code"] in RECOVERABLE_ERRORS:
                try:
                    raw = self._read_saved_response(run_id, attempt)
                    if raw is not None:
                        response = _parse_assessment_response(raw)
                except AssessmentResponseInvalid as exc:
                    error = exc.code

        now = self._now()
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            if command.operation_token is not None:
                repeated = self._repeated_event(connection, command.operation_token, fingerprint)
                if repeated is not None:
                    connection.commit()
                    return self._require_outcome(repeated)
                self._reject_attempt_token(connection, command.operation_token)
            submission = self._current_submission(connection, submission_id, submission_revision)
            run = self._find_run(connection, submission_id, submission_revision)
            if run is None:
                raise SubmissionAssessmentNotFound(submission_id)
            run_id = str(run["run_id"])
            if run["status"] != "running" and not (
                run["status"] == "failed" and run["error_code"] in RECOVERABLE_ERRORS
            ):
                connection.commit()
                return self._require_outcome(run_id)
            current_review_revision = int(run["review_revision"])
            if current_review_revision != command.expected_review_revision:
                raise AssessmentReviewConflict(
                    command.expected_review_revision,
                    current_review_revision,
                )
            latest = self._latest_attempt(connection, run_id)
            if attempt is None or latest is None:
                raise TrainingAssessmentError(
                    "assessment attempt ledger is missing"
                )
            if latest["attempt_id"] != attempt["attempt_id"]:
                connection.commit()
                return self._require_outcome(run_id)
            if response is not None:
                items = self._load_items(connection, str(submission["paper_instance_id"]))
                self._store_candidates(connection, run, latest["attempt_id"], items, response)
            else:
                status = "failed"
                if error == "interrupted_after_request":
                    error = (
                        "response_unavailable" if run["error_code"] in {"response_saved", "storage_failure"}
                        else "unconfirmed_no_saved_response"
                    )
                elif run["control_state"] == "paused" and error == "interrupted_before_request":
                    status, error = "cancelled", "paused_before_request"
                self._write_failed_attempt(connection, run_id, latest["attempt_id"], status, error, now)
            next_revision = current_review_revision + 1
            self._advance_review_revision(connection, run_id, current_review_revision, next_revision, now)
            self._insert_action_event(
                connection,
                run_id=run_id,
                command=command,
                fingerprint=fingerprint,
                event_type="recover",
                from_revision=current_review_revision,
                to_revision=next_revision,
                detail={"error_code": error if response is None else None, "reason": command.reason},
                now=now,
            )
            connection.commit()
            run_id = str(run["run_id"])
        return self._require_outcome(run_id)

    def _read_saved_response(
        self,
        run_id: str,
        attempt: Mapping[str, Any],
    ) -> AssessmentRawResponse | None:
        request_id = _assessment_request_id(run_id, str(attempt["attempt_id"]))
        try:
            payload = json.loads((self.response_root / f"{request_id}.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            journal = JsonlDiagnosticJournal()
            text = journal.saved_response(request_id, run_id)
            if text is None:
                return None
            # A training request ID always denotes one physical attempt.
            call = journal.get_call(_call_id(request_id, 1))
            if not call or call["operation_id"] != run_id or call["raw_response"] != text:
                return None
            return AssessmentRawResponse(
                text=text,
                model_name=attempt["model_name"] or "未知模型",
                status=str(call.get("response_status") or ""),
                finish_reason=str(call.get("finish_reason") or (
                    "length" if call.get("parse_status") == "truncated_json" else ""
                )),
            )
        except ValueError:
            raise AssessmentResponseInvalid("invalid_response") from None
        try:
            return AssessmentRawResponse(
                text=payload["text"],
                model_name=payload["model_name"],
                usage=AssessmentUsage(**payload["usage"]),
                latency_ms=payload["latency_ms"],
                status=payload.get("status", ""),
                finish_reason=payload.get("finish_reason", ""),
                strict_output_error=payload.get("strict_output_error", ""),
            )
        except (KeyError, TypeError, ValueError):
            raise AssessmentResponseInvalid("invalid_response") from None

    def retry_failed(
        self,
        submission_id: str,
        submission_revision: int,
        command: AssessmentActionCommand,
    ) -> TrainingPaperOutcome:
        clean_id = _identifier(submission_id)
        with _submission_lock(clean_id):
            return self._retry_failed(clean_id, _positive_revision(submission_revision), command)

    def _retry_failed(
        self,
        clean_id: str,
        clean_revision: int,
        command: AssessmentActionCommand,
    ) -> TrainingPaperOutcome:
        initialize_database(self.db_path)
        if command.operation_token is None:
            raise AssessmentInputInvalid("重试判定需要确认请求费用")
        fingerprint = self._action_fingerprint(
            "retry", clean_id, clean_revision, command
        )
        now = self._now()
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_attempt = connection.execute(
                """
                SELECT run_id, request_fingerprint
                FROM training_assessment_attempts
                WHERE operation_token = ?
                """,
                (command.operation_token,),
            ).fetchone()
            if existing_attempt is not None:
                if str(existing_attempt["request_fingerprint"]) != fingerprint:
                    raise AssessmentOperationConflict(
                        "操作标识已被另一项判定操作使用"
                    )
                connection.commit()
                return self._require_outcome(
                    str(existing_attempt["run_id"])
                )
            self._reject_event_token(
                connection, command.operation_token
            )
            run = self._reviewable_run(
                connection, clean_id, clean_revision
            )
            current_review_revision = int(run["review_revision"])
            if current_review_revision != command.expected_review_revision:
                raise AssessmentReviewConflict(
                    command.expected_review_revision,
                    current_review_revision,
                )
            if str(run["status"]) not in {"failed", "cancelled"}:
                raise AssessmentInputInvalid(
                    "只有失败或已取消且没有候选结果的判定才能重试"
                )
            if run["error_code"] in RECOVERABLE_ERRORS:
                raise AssessmentInputInvalid("已有模型返回，请先在本地恢复判定")
            result_count = connection.execute(
                """
                SELECT COUNT(*) AS total
                FROM training_question_results WHERE run_id = ?
                """,
                (run["run_id"],),
            ).fetchone()
            if int(result_count["total"]) > 0:
                raise AssessmentInputInvalid(
                    "已有候选结果，请直接本地复核，不能重新调用模型"
                )
            request, page_rows = self._load_request(connection, clean_id, clean_revision)
            attempt_number = int(
                connection.execute(
                    """
                    SELECT COALESCE(MAX(attempt_number), 0) + 1 AS next_number
                    FROM training_assessment_attempts WHERE run_id = ?
                    """,
                    (run["run_id"],),
                ).fetchone()["next_number"]
            )
            attempt_id = stable_hash(
                {
                    "run_id": str(run["run_id"]),
                    "operation_token": command.operation_token,
                }
            )
            connection.execute(
                """
                INSERT INTO training_assessment_attempts (
                    attempt_id, run_id, attempt_number, operation_token,
                    request_fingerprint, status, request_count,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, ?)
                """,
                (
                    attempt_id,
                    run["run_id"],
                    attempt_number,
                    command.operation_token,
                    fingerprint,
                    now,
                    now,
                ),
            )
            next_revision = current_review_revision + 1
            connection.execute(
                """
                UPDATE training_assessment_runs
                SET status = 'running', control_state = 'active',
                    request_count = 0, error_code = NULL, finished_at = NULL,
                    review_revision = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (next_revision, now, run["run_id"]),
            )
            connection.commit()
            run_id = str(run["run_id"])
        return self._execute_attempt(run_id, attempt_id, request, page_rows)

    def _change_control(
        self,
        submission_id: str,
        submission_revision: int,
        action: str,
        command: AssessmentActionCommand,
    ) -> TrainingPaperOutcome:
        clean_id = _identifier(submission_id)
        clean_revision = _positive_revision(submission_revision)
        if action not in {"pause", "cancel"}:
            raise ValueError("unsupported assessment control action")
        initialize_database(self.db_path)
        fingerprint = self._action_fingerprint(
            action, clean_id, clean_revision, command
        )
        now = self._now()
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            if command.operation_token is not None:
                repeated = self._repeated_event(connection, command.operation_token, fingerprint)
                if repeated is not None:
                    connection.commit()
                    return self._require_outcome(repeated)
                self._reject_attempt_token(connection, command.operation_token)
            if action == "pause":
                run = self._find_run(connection, clean_id, clean_revision)
                if run is None:
                    # The browser's stop can reach the server before its start.
                    if command.expected_review_revision != 1:
                        raise AssessmentReviewConflict(command.expected_review_revision, 1)
                    request, _ = self._load_request(connection, clean_id, clean_revision)
                    run_id = _assessment_run_id(clean_id, clean_revision)
                    self._reserve_run(connection, run_id, request)
                    self._write_failed_attempt(connection, run_id, run_id, "cancelled", "paused_before_request", now)
                    run = self._find_run(connection, clean_id, clean_revision)
                else:
                    self._current_submission(connection, clean_id, clean_revision)
                    if run["status"] != "running" or run["control_state"] == "paused":
                        connection.commit()
                        return self._require_outcome(str(run["run_id"]))
            else:
                run = self._reviewable_run(connection, clean_id, clean_revision)
            current_review_revision = int(run["review_revision"])
            if current_review_revision != command.expected_review_revision:
                raise AssessmentReviewConflict(
                    command.expected_review_revision,
                    current_review_revision,
                )
            current_status = str(run["status"])
            if action == "pause":
                target_control = "paused"
                target_status = current_status
                error_code = run["error_code"]
                finished_at = run["finished_at"]
            else:
                if current_status != "running":
                    connection.commit()
                    return self._require_outcome(str(run["run_id"]))
                target_control = "cancelled"
                target_status = "cancelled"
                error_code = "cancelled_by_teacher"
                finished_at = now
            next_revision = current_review_revision + 1
            connection.execute(
                """
                UPDATE training_assessment_runs
                SET status = ?, control_state = ?, error_code = ?,
                    finished_at = ?, review_revision = ?, updated_at = ?
                WHERE run_id = ?
                """,
                (
                    target_status,
                    target_control,
                    error_code,
                    finished_at,
                    next_revision,
                    now,
                    run["run_id"],
                ),
            )
            if action == "cancel":
                attempt = self._latest_attempt(connection, run["run_id"])
                if attempt is not None and attempt["status"] in {"pending", "running"}:
                    self._write_attempt_failure(connection, attempt["attempt_id"], target_status, error_code, now)
            self._insert_action_event(
                connection,
                run_id=str(run["run_id"]),
                command=command,
                fingerprint=fingerprint,
                event_type=action,
                from_revision=current_review_revision,
                to_revision=next_revision,
                detail={"reason": command.reason},
                now=now,
            )
            connection.commit()
            run_id = str(run["run_id"])
        return self._require_outcome(run_id)

    def _insert_action_event(
        self,
        connection: Any,
        *,
        run_id: str,
        command: AssessmentActionCommand,
        fingerprint: str,
        event_type: str,
        from_revision: int,
        to_revision: int,
        detail: Mapping[str, Any],
        now: str,
    ) -> None:
        # The existing event table requires a token. Local actions use an event
        # ID allocated on write, while legacy clients retain their audit IDs.
        self._insert_event(
            connection, run_id=run_id, token=command.operation_token or uuid4().hex,
            fingerprint=fingerprint, event_type=event_type, actor_ref=command.actor_ref,
            from_revision=from_revision, to_revision=to_revision, detail=detail, now=now,
        )

    def _load_request(
        self,
        connection: Any,
        submission_id: str,
        expected_revision: int,
    ) -> tuple[TrainingAssessmentRequest, list[sqlite3.Row]]:
        submission = self._current_submission(connection, submission_id, expected_revision)
        if submission["status"] != "ready":
            raise AssessmentInputInvalid("submission is not ready for assessment")
        if submission["paper_status"] != "frozen":
            raise AssessmentInputInvalid("personalized paper is not frozen")
        page_rows = connection.execute(
            """
            SELECT claimed_page_number, image_sha256, image_path, state, issue_code
            FROM training_submission_pages
            WHERE submission_id = ?
            ORDER BY claimed_page_number
            """,
            (submission_id,),
        ).fetchall()
        expected_pages = int(submission["expected_total_pages"])
        if len(page_rows) != expected_pages:
            raise AssessmentInputInvalid("submission page set is incomplete")
        page_numbers = [int(row["claimed_page_number"] or 0) for row in page_rows]
        if page_numbers != list(range(1, expected_pages + 1)):
            raise AssessmentInputInvalid("submission pages are not contiguous")
        if any(
            str(row["state"]) != "assigned" or row["issue_code"] is not None
            for row in page_rows
        ):
            raise AssessmentInputInvalid(
                "submission contains unresolved page issues"
            )
        items = self._load_items(connection, str(submission["paper_instance_id"]))
        return TrainingAssessmentRequest(
            submission_id=submission_id,
            submission_revision=expected_revision,
            paper_instance_id=str(submission["paper_instance_id"]),
            items=items,
            pages=(),
        ), page_rows

    def _load_items(self, connection: Any, paper_instance_id: str) -> tuple[AssessmentItem, ...]:
        rows = connection.execute(
            """
            SELECT item_order, task_item_code, criterion_version_id,
                   criterion_hash, question_snapshot_json, criterion_snapshot_json
            FROM personalized_paper_items
            WHERE paper_instance_id = ? ORDER BY item_order
            """,
            (paper_instance_id,),
        )
        items = tuple(self._load_item(row) for row in rows)
        if not items:
            raise AssessmentInputInvalid(
                "personalized paper has no frozen items"
            )
        if sum(len(item.points) for item in items) < 1:
            raise AssessmentInputInvalid(
                "personalized paper has no frozen criterion points"
            )
        return items

    def _load_pages(self, rows: Sequence[Mapping[str, Any]]) -> tuple[AssessmentPage, ...]:
        pages: list[AssessmentPage] = []
        total_bytes = 0
        for row in rows:
            try:
                path = resolve_controlled_path(
                    row["image_path"], root=self.artifact_root, data_root=self.data_root,
                )
            except ControlledFileForbidden:
                raise AssessmentInputInvalid(
                    "submission page path escapes the controlled directory"
                ) from None
            if not path.is_file():
                raise AssessmentInputInvalid("submission page file is missing")
            content = path.read_bytes()
            if not content or len(content) > MAX_PAGE_BYTES:
                raise AssessmentInputInvalid(
                    "submission page file size is invalid"
                )
            total_bytes += len(content)
            if total_bytes > MAX_SUBMISSION_BYTES:
                raise AssessmentInputInvalid(
                    "submission page payload exceeds the assessment limit"
                )
            mime_type = _image_type(content)
            try:
                pages.append(
                    AssessmentPage(
                        page_number=int(row["claimed_page_number"]),
                        sha256=str(row["image_sha256"]),
                        mime_type=mime_type,
                        content=content,
                    )
                )
            except ValueError as exc:
                raise AssessmentInputInvalid(str(exc)) from None
        return tuple(pages)

    @staticmethod
    def _load_item(row: Mapping[str, Any]) -> AssessmentItem:
        try:
            question_snapshot = load_stored_json(
                row["question_snapshot_json"]
            )
            criterion_snapshot = load_stored_json(
                row["criterion_snapshot_json"]
            )
        except (TypeError, json.JSONDecodeError):
            raise AssessmentInputInvalid(
                "frozen item snapshot is invalid"
            ) from None
        if not isinstance(question_snapshot, Mapping) or not isinstance(
            criterion_snapshot,
            Mapping,
        ):
            raise AssessmentInputInvalid(
                "frozen item snapshot must be an object"
            )
        criteria = criterion_snapshot.get("criteria")
        if not isinstance(criteria, Mapping):
            raise AssessmentInputInvalid(
                "frozen criterion payload is missing"
            )
        _reject_nested_score_fields(criteria)
        raw_points = criteria.get("points")
        if not isinstance(raw_points, list) or not raw_points:
            raise AssessmentInputInvalid(
                "frozen criterion points are missing"
            )
        points: list[Mapping[str, Any]] = []
        point_ids: set[str] = set()
        for raw in raw_points:
            if not isinstance(raw, Mapping):
                raise AssessmentInputInvalid(
                    "frozen criterion point is invalid"
                )
            point_id = str(raw.get("point_id") or "").strip()
            if not point_id or point_id in point_ids:
                raise AssessmentInputInvalid(
                    "frozen criterion point identity is invalid"
                )
            point_ids.add(point_id)
            points.append(_safe_model_mapping(raw))
        version_id = str(row["criterion_version_id"])
        criterion_hash = str(row["criterion_hash"])
        if criterion_snapshot.get("version_id") not in {None, version_id}:
            raise AssessmentInputInvalid(
                "frozen criterion version identity changed"
            )
        if criterion_snapshot.get("criteria_hash") not in {
            None,
            criterion_hash,
        }:
            raise AssessmentInputInvalid(
                "frozen criterion hash changed"
            )
        context = question_snapshot.get("tagging_context")
        clean_context = (
            _safe_model_mapping(context)
            if isinstance(context, Mapping)
            else {}
        )
        question: dict[str, Any] = {}
        answer: dict[str, Any] = {}
        for key, value in clean_context.items():
            lowered = key.casefold()
            if any(
                marker in lowered
                for marker in ("answer", "solution", "reference")
            ):
                answer[key] = value
            else:
                question[key] = value
        auxiliary = criteria.get("auxiliary_rules")
        auxiliary_rules = (
            tuple(
                str(item).strip()
                for item in auxiliary
                if str(item).strip()
            )
            if isinstance(auxiliary, list)
            else ()
        )
        return AssessmentItem(
            item_order=int(row["item_order"]),
            task_item_code=str(row["task_item_code"]),
            criterion_version_id=version_id,
            criterion_hash=criterion_hash,
            question=question,
            answer=answer,
            points=tuple(points),
            auxiliary_rules=auxiliary_rules,
        )

    def _reserve_run(
        self,
        connection: Any,
        run_id: str,
        request: TrainingAssessmentRequest,
    ) -> None:
        now = self._now()
        connection.execute(
            """
            INSERT INTO training_assessment_runs (
                run_id, submission_id, submission_revision, status,
                request_count, expected_question_count,
                expected_point_count, issue_codes_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, 'running', 0, ?, ?, '[]', ?, ?)
            """,
            (
                run_id,
                request.submission_id,
                request.submission_revision,
                len(request.items),
                request.expected_point_count,
                now,
                now,
            ),
        )
        connection.execute(
            """
            INSERT INTO training_assessment_attempts (
                attempt_id, run_id, attempt_number, operation_token,
                request_fingerprint, status, request_count,
                created_at, updated_at
            ) VALUES (?, ?, 1, ?, ?, 'pending', 0, ?, ?)
            """,
            (
                run_id,
                run_id,
                run_id[:32],
                run_id,
                now,
                now,
            ),
        )
        connection.execute(
            """
            UPDATE training_submissions
            SET assessment_started_at = COALESCE(
                    assessment_started_at, ?
                ),
                updated_at = ?
            WHERE submission_id = ?
            """,
            (now, now, request.submission_id),
        )

    def _reserve_manual_run(
        self,
        run_id: str,
        request: TrainingAssessmentRequest,
    ) -> bool:
        now = self._now()
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                """
                SELECT status, revision
                FROM training_submissions
                WHERE submission_id = ?
                """,
                (request.submission_id,),
            ).fetchone()
            if current is None:
                raise SubmissionAssessmentNotFound(request.submission_id)
            revision = int(current["revision"])
            if revision != request.submission_revision:
                raise AssessmentRevisionConflict(
                    request.submission_revision,
                    revision,
                )
            if str(current["status"]) != "ready":
                raise AssessmentInputInvalid(
                    "submission changed before assessment"
                )
            existing = connection.execute(
                """
                SELECT run_id FROM training_assessment_runs
                WHERE submission_id = ? AND submission_revision = ?
                """,
                (request.submission_id, request.submission_revision),
            ).fetchone()
            if existing is not None:
                connection.commit()
                return False
            connection.execute(
                """
                INSERT INTO training_assessment_runs (
                    run_id, submission_id, submission_revision, status,
                    request_count, expected_question_count,
                    expected_point_count, issue_codes_json,
                    started_at, finished_at, created_at, updated_at
                ) VALUES (?, ?, ?, 'manual_review', 0, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    request.submission_id,
                    request.submission_revision,
                    len(request.items),
                    request.expected_point_count,
                    '["teacher_manual"]',
                    now,
                    now,
                    now,
                    now,
                ),
            )
            connection.execute(
                """
                UPDATE training_submissions
                SET assessment_started_at = COALESCE(
                        assessment_started_at, ?
                    ),
                    updated_at = ?
                WHERE submission_id = ?
                """,
                (now, now, request.submission_id),
            )
            self._insert_event(
                connection,
                run_id=run_id,
                token=uuid4().hex,
                fingerprint=stable_hash(
                    {"kind": "training-assessment-manual-start", "run_id": run_id}
                ),
                event_type="manual_start",
                actor_ref="teacher",
                from_revision=1,
                to_revision=1,
                detail={"request_count": 0},
                now=now,
            )
            connection.commit()
        return True

    def _record_request_started(
        self,
        run_id: str,
        attempt_id: str,
        request: TrainingAssessmentRequest,
    ) -> Callable[[], None]:
        now = self._now()
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            self._current_submission(connection, request.submission_id, request.submission_revision)
            attempt = self._latest_attempt(connection, run_id)
            if attempt is None or attempt["attempt_id"] != attempt_id or attempt["status"] != "pending":
                raise LLMRequestDeferred()
            run_cursor = connection.execute(
                """
                UPDATE training_assessment_runs
                SET request_count = 1, started_at = COALESCE(started_at, ?), updated_at = ?
                WHERE run_id = ? AND status = 'running' AND control_state = 'active'
                """,
                (now, now, run_id),
            )
            if run_cursor.rowcount != 1:
                raise LLMRequestDeferred()
            connection.execute(
                """
                UPDATE training_assessment_attempts
                SET request_count = 1, status = 'running', started_at = ?, updated_at = ?
                WHERE attempt_id = ?
                """,
                (now, now, attempt_id),
            )
        return lambda: self._undo_request_started(run_id, attempt_id)

    def _should_stop(self, run_id: str) -> bool:
        with closing(sqlite3.connect(self.db_path)) as connection:
            run = connection.execute(
                "SELECT status, control_state FROM training_assessment_runs WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return run != ("running", "active")

    def _undo_request_started(self, run_id: str, attempt_id: str) -> None:
        now = self._now()
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE training_assessment_attempts
                SET request_count = 0, started_at = NULL, updated_at = ?,
                    status = CASE WHEN status = 'running' THEN 'pending' ELSE status END
                WHERE attempt_id = ? AND run_id = ? AND request_count = 1
                  AND status IN ('running', 'cancelled')
                """,
                (now, attempt_id, run_id),
            )
            latest = self._latest_attempt(connection, run_id)
            if cursor.rowcount and latest["attempt_id"] == attempt_id:
                connection.execute(
                    """
                    UPDATE training_assessment_runs
                    SET request_count = 0,
                        started_at = (SELECT MIN(started_at) FROM training_assessment_attempts WHERE run_id = ?),
                        updated_at = ?
                    WHERE run_id = ?
                    """,
                    (run_id, now, run_id),
                )

    def _store_candidates(
        self,
        connection: Any,
        run: Mapping[str, Any],
        attempt_id: str,
        items: Sequence[AssessmentItem],
        response: AssessmentGatewayResponse,
    ) -> None:
        run_id = str(run["run_id"])
        submission_id = str(run["submission_id"])
        submission_revision = int(run["submission_revision"])
        now = self._now()
        expected_by_task = {
            item.task_item_code: item for item in items
        }
        by_task: dict[str, list[ModelPointResult]] = defaultdict(list)
        global_issues: set[str] = set()
        for result in response.results:
            if result.task_item_code not in expected_by_task:
                global_issues.add("unknown_task_item")
                continue
            by_task[result.task_item_code].append(result)
        prepared: list[dict[str, Any]] = []
        for item in items:
            results = by_task[item.task_item_code]
            expected_ids = set(item.point_ids)
            result_counts = Counter(result.point_id for result in results)
            returned_ids = set(result_counts)
            issue_codes: set[str] = set()
            if expected_ids - returned_ids:
                issue_codes.add("missing_point")
            if any(count > 1 for count in result_counts.values()):
                issue_codes.add("duplicate_point")
            if returned_ids - expected_ids:
                issue_codes.add("unknown_point")
            for result in results:
                if result.state not in POINT_STATES:
                    issue_codes.add("invalid_state")
                if not result.evidence or len(result.evidence) > 500:
                    issue_codes.add("invalid_evidence")
            clean_results = (
                tuple(results) if not issue_codes else ()
            )
            state_counts = Counter(
                result.state for result in clean_results
            )
            prepared.append(
                {
                    "item": item,
                    "status": (
                        "candidate" if not issue_codes else "manual_review"
                    ),
                    "issues": tuple(sorted(issue_codes)),
                    "results": clean_results,
                    "counts": state_counts,
                }
            )
        run_status = (
            "succeeded"
            if not global_issues
            and all(item["status"] == "candidate" for item in prepared)
            else "manual_review"
        )
        for prepared_item in prepared:
            item = prepared_item["item"]
            question_result_id = stable_hash(
                {
                    "run_id": run_id,
                    "task_item_code": item.task_item_code,
                }
            )
            counts = prepared_item["counts"]
            connection.execute(
                """
                INSERT INTO training_question_results (
                    question_result_id, run_id, submission_id,
                    submission_revision, task_item_code, item_order,
                    criterion_version_id, criterion_hash, status,
                    met_count, not_met_count, uncertain_count,
                    unreadable_count, total_count, issue_codes_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          ?, ?, ?)
                ON CONFLICT(run_id, task_item_code) DO NOTHING
                """,
                (
                    question_result_id,
                    run_id,
                    submission_id,
                    submission_revision,
                    item.task_item_code,
                    item.item_order,
                    item.criterion_version_id,
                    item.criterion_hash,
                    prepared_item["status"],
                    int(counts.get("met", 0)),
                    int(counts.get("not_met", 0)),
                    int(counts.get("uncertain", 0)),
                    int(counts.get("unreadable", 0)),
                    len(item.points),
                    _json(prepared_item["issues"]),
                    now,
                    now,
                ),
            )
            expected_points = {
                str(point["point_id"]): point for point in item.points
            }
            for result in prepared_item["results"]:
                point_result_id = stable_hash(
                    {
                        "submission_id": submission_id,
                        "submission_revision": submission_revision,
                        "task_item_code": item.task_item_code,
                        "point_id": result.point_id,
                    }
                )
                connection.execute(
                    """
                    INSERT INTO training_point_results (
                        point_result_id, run_id, question_result_id,
                        submission_id, submission_revision,
                        task_item_code, point_id,
                        criterion_version_id, criterion_hash,
                        expected_point_json, candidate_state,
                        model_evidence, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(run_id, task_item_code, point_id) DO NOTHING
                    """,
                    (
                        point_result_id,
                        run_id,
                        question_result_id,
                        submission_id,
                        submission_revision,
                        item.task_item_code,
                        result.point_id,
                        item.criterion_version_id,
                        item.criterion_hash,
                        _json({**expected_points[result.point_id], "result_metadata": {
                            "learning_impact": (result.learning_impact
                                if result.learning_impact in {"local", "method", "unknown"}
                                and (result.learning_impact != "local" or result.evidence.strip()) else "unknown")
                        }} if result.state == "not_met" else expected_points[result.point_id]),
                        result.state,
                        result.evidence,
                        now,
                        now,
                    ),
                )
        connection.execute(
            """
            UPDATE training_assessment_runs
            SET status = ?, model_name = ?,
                prompt_tokens = ?, completion_tokens = ?,
                total_tokens = ?, latency_ms = ?,
                issue_codes_json = ?, error_code = NULL,
                finished_at = ?, updated_at = ?
            WHERE run_id = ?
            """,
            (
                run_status,
                response.model_name,
                response.usage.prompt_tokens,
                response.usage.completion_tokens,
                response.usage.total_tokens,
                response.latency_ms,
                _json(sorted(global_issues)),
                now,
                now,
                run_id,
            ),
        )
        connection.execute(
            """
            UPDATE training_assessment_attempts
            SET status = 'succeeded', error_code = NULL,
                model_name = ?, prompt_tokens = ?,
                completion_tokens = ?, total_tokens = ?,
                latency_ms = ?, finished_at = ?, updated_at = ?
            WHERE attempt_id = ?
            """,
            (
                response.model_name,
                response.usage.prompt_tokens,
                response.usage.completion_tokens,
                response.usage.total_tokens,
                response.latency_ms,
                now,
                now,
                attempt_id,
            ),
        )

    def _finish_failure(
        self,
        run_id: str,
        status: str,
        error_code: str,
        attempt_id: str,
    ) -> None:
        now = self._now()
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            latest = self._latest_attempt(connection, run_id)
            if (
                latest is not None
                and latest["attempt_id"] == attempt_id
                and latest["status"] in {"pending", "running"}
            ):
                self._write_failed_attempt(connection, run_id, attempt_id, status, error_code, now)

    @staticmethod
    def _write_attempt_failure(
        connection: Any, attempt_id: str, status: str, error_code: str, now: str,
    ) -> None:
        connection.execute(
            """
            UPDATE training_assessment_attempts
            SET status = ?, error_code = ?, finished_at = ?, updated_at = ?
            WHERE attempt_id = ?
            """,
            (status, error_code, now, now, attempt_id),
        )

    def _write_failed_attempt(
        self, connection: Any, run_id: str, attempt_id: str, status: str, error_code: str, now: str,
    ) -> None:
        self._write_attempt_failure(connection, attempt_id, status, error_code, now)
        connection.execute(
            """
            UPDATE training_assessment_runs
            SET status = ?, error_code = ?, finished_at = ?, updated_at = ?
            WHERE run_id = ?
            """,
            (status, error_code, now, now, run_id),
        )

    @staticmethod
    def _latest_attempt(connection: Any, run_id: str) -> sqlite3.Row | None:
        return connection.execute(
            """
            SELECT * FROM training_assessment_attempts
            WHERE run_id = ? ORDER BY attempt_number DESC LIMIT 1
            """,
            (run_id,),
        ).fetchone()

    @staticmethod
    def _current_submission(
        connection: Any,
        submission_id: str,
        submission_revision: int,
    ) -> sqlite3.Row:
        submission = connection.execute(
            """
            SELECT s.*, p.status AS paper_status FROM training_submissions s
            JOIN personalized_paper_instances p ON p.paper_instance_id = s.paper_instance_id
            WHERE s.submission_id = ?
            """,
            (submission_id,),
        ).fetchone()
        if submission is None:
            raise SubmissionAssessmentNotFound(submission_id)
        current_revision = int(submission["revision"])
        if current_revision != submission_revision:
            raise AssessmentRevisionConflict(
                submission_revision, current_revision
            )
        return submission

    @staticmethod
    def _find_run(connection: Any, submission_id: str, submission_revision: int) -> sqlite3.Row | None:
        return connection.execute(
            """
            SELECT * FROM training_assessment_runs
            WHERE submission_id = ? AND submission_revision = ?
            """,
            (submission_id, submission_revision),
        ).fetchone()

    def _reviewable_run(
        self,
        connection: Any,
        submission_id: str,
        submission_revision: int,
    ) -> sqlite3.Row:
        self._current_submission(connection, submission_id, submission_revision)
        run = self._find_run(connection, submission_id, submission_revision)
        if run is None:
            raise AssessmentInputInvalid(
                "该答卷版本还没有判定运行"
            )
        return run

    @staticmethod
    def _expected_point(
        connection: Any,
        submission_id: str,
        submission_revision: int,
        task_item_code: str,
        point_id: str,
    ) -> Mapping[str, Any]:
        row = connection.execute(
            """
            SELECT i.criterion_snapshot_json
            FROM training_submissions s
            JOIN personalized_paper_items i
              ON i.paper_instance_id = s.paper_instance_id
            WHERE s.submission_id = ? AND s.revision = ?
              AND i.task_item_code = ?
            """,
            (submission_id, submission_revision, task_item_code),
        ).fetchone()
        if row is None:
            raise AssessmentInputInvalid(
                "题目不属于该答卷的冻结版本"
            )
        try:
            payload = load_stored_json(row["criterion_snapshot_json"])
            points = payload["criteria"]["points"]
        except (TypeError, KeyError, json.JSONDecodeError):
            raise AssessmentInputInvalid(
                "冻结判定点快照无法读取"
            ) from None
        for point in points:
            if (
                isinstance(point, Mapping)
                and str(point.get("point_id") or "").strip() == point_id
            ):
                return _safe_model_mapping(point)
        raise AssessmentInputInvalid(
            "判定点不属于该答卷的冻结版本"
        )

    @staticmethod
    def _advance_review_revision(
        connection: Any,
        run_id: str,
        current_revision: int,
        next_revision: int,
        now: str,
    ) -> None:
        cursor = connection.execute(
            """
            UPDATE training_assessment_runs
            SET review_revision = ?, updated_at = ?
            WHERE run_id = ? AND review_revision = ?
            """,
            (next_revision, now, run_id, current_revision),
        )
        if cursor.rowcount != 1:
            raise AssessmentReviewConflict(
                current_revision, current_revision + 1
            )

    @staticmethod
    def _insert_event(
        connection: Any,
        *,
        run_id: str,
        token: str,
        fingerprint: str,
        event_type: str,
        actor_ref: str,
        from_revision: int,
        to_revision: int,
        detail: Mapping[str, Any],
        now: str,
    ) -> None:
        event_id = stable_hash(
            {
                "kind": "training-assessment-event-v1",
                "operation_token": token,
            }
        )
        connection.execute(
            """
            INSERT INTO training_assessment_events (
                event_id, run_id, operation_token, request_fingerprint,
                event_type, actor_ref, from_review_revision,
                to_review_revision, detail_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                run_id,
                token,
                fingerprint,
                event_type,
                actor_ref,
                from_revision,
                to_revision,
                _json(detail),
                now,
            ),
        )

    @staticmethod
    def _repeated_event(
        connection: Any,
        token: str,
        fingerprint: str,
    ) -> str | None:
        event = connection.execute(
            """
            SELECT run_id, request_fingerprint
            FROM training_assessment_events
            WHERE operation_token = ?
            """,
            (token,),
        ).fetchone()
        if event is None:
            return None
        if str(event["request_fingerprint"]) != fingerprint:
            raise AssessmentOperationConflict(
                "操作标识已被另一项判定操作使用"
            )
        return str(event["run_id"])

    @staticmethod
    def _reject_attempt_token(connection: Any, token: str) -> None:
        exists = connection.execute(
            """
            SELECT 1 FROM training_assessment_attempts
            WHERE operation_token = ?
            """,
            (token,),
        ).fetchone()
        if exists is not None:
            raise AssessmentOperationConflict(
                "操作标识已被模型请求使用"
            )

    @staticmethod
    def _reject_event_token(connection: Any, token: str) -> None:
        exists = connection.execute(
            """
            SELECT 1 FROM training_assessment_events
            WHERE operation_token = ?
            """,
            (token,),
        ).fetchone()
        if exists is not None:
            raise AssessmentOperationConflict(
                "操作标识已被另一项判定操作使用"
            )

    @staticmethod
    def _action_fingerprint(
        action: str,
        submission_id: str,
        submission_revision: int,
        command: AssessmentActionCommand,
    ) -> str:
        return stable_hash(
            {
                "kind": f"training-assessment-{action}-v1",
                "submission_id": submission_id,
                "submission_revision": submission_revision,
                "expected_review_revision": (
                    command.expected_review_revision
                ),
                "actor_ref": command.actor_ref,
                "reason": command.reason,
            }
        )

    def _outcome_by_submission(
        self,
        submission_id: str,
        revision: int,
    ) -> TrainingPaperOutcome | None:
        with connect(self.db_path) as connection:
            row = connection.execute(
                """
                SELECT run_id FROM training_assessment_runs
                WHERE submission_id = ? AND submission_revision = ?
                """,
                (submission_id, revision),
            ).fetchone()
        return (
            None
            if row is None
            else self._outcome(str(row["run_id"]))
        )

    def _require_outcome(self, run_id: str) -> TrainingPaperOutcome:
        outcome = self._outcome(run_id)
        if outcome is None:
            raise TrainingAssessmentError("assessment outcome is missing")
        return outcome

    def _outcome(self, run_id: str, *, connection: Any | None = None) -> TrainingPaperOutcome | None:
        with connect(self.db_path, external_connection=connection) as connection:
            run = connection.execute(
                """
                SELECT * FROM training_assessment_runs WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
            if run is None:
                return None
            questions = connection.execute(
                """
                SELECT * FROM training_question_results
                WHERE run_id = ? ORDER BY item_order
                """,
                (run_id,),
            ).fetchall()
            points = connection.execute(
                """
                SELECT task_item_code, point_id, candidate_state,
                       model_evidence, expected_point_json
                FROM training_point_results
                WHERE run_id = ?
                ORDER BY task_item_code, point_id
                """,
                (run_id,),
            ).fetchall()
            locks = connection.execute(
                """
                SELECT task_item_code, point_id, final_state,
                       teacher_evidence, teacher_reason, actor_ref,
                       lock_revision, expected_point_json
                FROM training_point_locks
                WHERE run_id = ?
                ORDER BY task_item_code, point_id
                """,
                (run_id,),
            ).fetchall()
            impact_events = connection.execute(
                "SELECT event_type, to_review_revision, detail_json FROM training_assessment_events "
                "WHERE run_id = ? AND event_type = 'review_point' ORDER BY rowid",
                (run_id,),
            ).fetchall()
            attempts = connection.execute(
                """
                SELECT attempt_number, status, request_count, error_code,
                       model_name
                FROM training_assessment_attempts
                WHERE run_id = ? ORDER BY attempt_number
                """,
                (run_id,),
            ).fetchall()
            item_rows = connection.execute(
                """
                SELECT i.item_order, i.task_item_code,
                       i.criterion_snapshot_json
                FROM training_assessment_runs r
                JOIN training_submissions s
                  ON s.submission_id = r.submission_id
                JOIN personalized_paper_items i
                  ON i.paper_instance_id = s.paper_instance_id
                WHERE r.run_id = ?
                ORDER BY i.item_order
                """,
                (run_id,),
            ).fetchall()
        model_impacts, teacher_impacts = {}, {}
        for point in points:
            snapshot = load_stored_json(point["expected_point_json"])
            model_impacts[str(point["task_item_code"]), str(point["point_id"])] = (snapshot.get("result_metadata") or {}).get("learning_impact")
        for event in impact_events:
            detail = json.loads(event["detail_json"])
            teacher_impacts[(str(detail.get("task_item_code")), str(detail.get("point_id")),
                             int(event["to_review_revision"]))] = detail.get("learning_impact")
        point_payloads: dict[str, list[dict[str, Any]]] = defaultdict(list)
        candidate_by_identity: dict[tuple[str, str], Mapping[str, Any]] = {}
        for point in points:
            identity = (
                str(point["task_item_code"]),
                str(point["point_id"]),
            )
            candidate_by_identity[identity] = point
            point_payloads[str(point["task_item_code"])].append(
                {
                    "point_id": str(point["point_id"]),
                    "state": str(point["candidate_state"]),
                    "evidence": str(point["model_evidence"]),
                    "learning_impact": model_impacts.get(identity) if point["candidate_state"] == "not_met" else None,
                }
            )
        lock_by_identity = {
            (str(lock["task_item_code"]), str(lock["point_id"])): lock
            for lock in locks
        }
        question_by_task = {
            str(question["task_item_code"]): question
            for question in questions
        }
        question_payloads_list: list[dict[str, Any]] = []
        completed_questions = 0
        for item_row in item_rows:
            task_item_code = str(item_row["task_item_code"])
            expected_points = _criterion_points(
                stored_json_text(item_row["criterion_snapshot_json"])
            )
            review_points: list[dict[str, Any]] = []
            effective_counts: Counter[str] = Counter()
            needs_review = False
            for expected_point in expected_points:
                point_id = str(expected_point["point_id"])
                identity = (task_item_code, point_id)
                candidate = candidate_by_identity.get(identity)
                lock = lock_by_identity.get(identity)
                candidate_state = (
                    None
                    if candidate is None
                    else str(candidate["candidate_state"])
                )
                teacher_locked = lock is not None
                effective_state = (
                    str(lock["final_state"])
                    if lock is not None
                    else candidate_state
                )
                if effective_state is not None:
                    effective_counts[effective_state] += 1
                if effective_state is None or (
                    not teacher_locked
                    and effective_state in {"uncertain", "unreadable"}
                ):
                    needs_review = True
                review_points.append(
                    {
                        "point_id": point_id,
                        "expected_point": expected_point,
                        "candidate_state": candidate_state,
                        "state": effective_state,
                        "learning_impact": ((teacher_impacts.get((*identity, int(lock["lock_revision"])))
                                              if lock is not None else model_impacts.get(identity))
                                             if effective_state == "not_met" else None),
                        "evidence": (
                            str(lock["teacher_evidence"])
                            if lock is not None
                            else (
                                None
                                if candidate is None
                                else str(candidate["model_evidence"])
                            )
                        ),
                        "teacher_locked": teacher_locked,
                        "teacher_reason": (
                            None
                            if lock is None
                            else str(lock["teacher_reason"])
                        ),
                        "actor_ref": (
                            None
                            if lock is None
                            else str(lock["actor_ref"])
                        ),
                        "lock_revision": (
                            None
                            if lock is None
                            else int(lock["lock_revision"])
                        ),
                    }
                )
            stored_question = question_by_task.get(task_item_code)
            run_status = str(run["status"])
            if not needs_review and expected_points:
                review_status = "completed"
                completed_questions += 1
            elif run_status == "failed" and stored_question is None:
                review_status = "failed"
            else:
                review_status = "review_required"
            question_payloads_list.append(
                {
                    "task_item_code": task_item_code,
                    "item_order": int(item_row["item_order"]),
                    "status": (
                        str(stored_question["status"])
                        if stored_question is not None
                        else (
                            "failed"
                            if run_status == "failed"
                            else "pending"
                        )
                    ),
                    "review_status": review_status,
                    "met_count": int(effective_counts.get("met", 0)),
                    "not_met_count": int(
                        effective_counts.get("not_met", 0)
                    ),
                    "uncertain_count": int(
                        effective_counts.get("uncertain", 0)
                    ),
                    "unreadable_count": int(
                        effective_counts.get("unreadable", 0)
                    ),
                    "total_count": len(expected_points),
                    "issue_codes": (
                        ()
                        if stored_question is None
                        else tuple(
                            json.loads(
                                str(stored_question["issue_codes_json"])
                            )
                        )
                    ),
                    "points": tuple(point_payloads[task_item_code]),
                    "review_points": tuple(review_points),
                }
            )
        question_payloads = tuple(question_payloads_list)
        workflow_status, action_message = _workflow_summary(
            run_status=str(run["status"]),
            control_state=str(run["control_state"]),
            error_code=(
                None
                if run["error_code"] is None
                else str(run["error_code"])
            ),
            completed_questions=completed_questions,
            expected_questions=len(item_rows),
            attempt_sent=bool(attempts and attempts[-1]["request_count"]),
        )
        attempt_payloads = tuple(
            {
                "attempt_number": int(attempt["attempt_number"]),
                "status": str(attempt["status"]),
                "request_count": int(attempt["request_count"]),
                "error_code": (
                    None
                    if attempt["error_code"] is None
                    else str(attempt["error_code"])
                ),
                "model_name": (
                    None
                    if attempt["model_name"] is None
                    else str(attempt["model_name"])
                ),
            }
            for attempt in attempts
        )
        return TrainingPaperOutcome(
            run_id=str(run["run_id"]),
            submission_id=str(run["submission_id"]),
            submission_revision=int(run["submission_revision"]),
            status=str(run["status"]),
            request_count=sum(
                int(attempt["request_count"]) for attempt in attempts
            ),
            expected_question_count=int(run["expected_question_count"]),
            expected_point_count=int(run["expected_point_count"]),
            model_name=(
                None
                if run["model_name"] is None
                else str(run["model_name"])
            ),
            usage=AssessmentUsage(
                prompt_tokens=int(run["prompt_tokens"]),
                completion_tokens=int(run["completion_tokens"]),
                total_tokens=int(run["total_tokens"]),
            ),
            latency_ms=int(run["latency_ms"]),
            issue_codes=tuple(
                json.loads(str(run["issue_codes_json"]))
            ),
            error_code=(
                None
                if run["error_code"] is None
                else str(run["error_code"])
            ),
            questions=question_payloads,
            review_revision=int(run["review_revision"]),
            control_state=str(run["control_state"]),
            workflow_status=workflow_status,
            action_message=action_message,
            attempts=attempt_payloads,
        )

    def _now(self) -> str:
        value = self.clock()
        if isinstance(value, datetime):
            return value.isoformat(timespec="seconds")
        return str(value)


_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}


def _submission_lock(submission_id: str) -> threading.Lock:
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(submission_id, threading.Lock())


def _assessment_run_id(submission_id: str, submission_revision: int) -> str:
    return stable_hash({
        "kind": "training-assessment-v1",
        "submission_id": submission_id,
        "submission_revision": submission_revision,
    })


def _assessment_request_id(run_id: str, attempt_id: str) -> str:
    return stable_hash({"run_id": run_id, "attempt_id": attempt_id})


def _parse_assessment_response(raw: AssessmentRawResponse) -> AssessmentGatewayResponse:
    if raw.strict_output_error:
        raise AssessmentResponseInvalid(raw.strict_output_error)
    if (
        raw.status not in {"", "completed"}
        or raw.finish_reason in {"content_filter", "unknown"}
        or is_truncation_finish_reason(raw.finish_reason)
    ):
        raise AssessmentResponseInvalid("incomplete_response")
    try:
        return AssessmentGatewayResponse.from_payload(
            parse_json_object_locally(raw.text).payload,
            model_name=raw.model_name,
            usage=raw.usage,
            latency_ms=raw.latency_ms,
        )
    except (TypeError, ValueError):
        raise AssessmentResponseInvalid("invalid_response") from None


def _identifier(value: object) -> str:
    clean = str(value or "").strip().casefold()
    if len(clean) != 64 or any(char not in "0123456789abcdef" for char in clean):
        raise ValueError("submission_id must be a 64-character hex digest")
    return clean


def _positive_revision(value: object) -> int:
    revision = int(value)
    if revision < 1:
        raise ValueError("submission_revision must be positive")
    return revision


def _aware_clock(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value))
        except ValueError:
            parsed = datetime.now().astimezone()
    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=datetime.now().astimezone().tzinfo
        )
    return parsed


def _criterion_points(payload_json: str) -> tuple[dict[str, Any], ...]:
    try:
        payload = json.loads(payload_json)
        raw_points = payload["criteria"]["points"]
    except (TypeError, KeyError, json.JSONDecodeError):
        raise AssessmentInputInvalid(
            "frozen criterion snapshot is invalid"
        ) from None
    if not isinstance(raw_points, list):
        raise AssessmentInputInvalid(
            "frozen criterion points are invalid"
        )
    points: list[dict[str, Any]] = []
    for raw_point in raw_points:
        if not isinstance(raw_point, Mapping):
            raise AssessmentInputInvalid(
                "frozen criterion point is invalid"
            )
        point = _safe_model_mapping(raw_point)
        if not str(point.get("point_id") or "").strip():
            raise AssessmentInputInvalid(
                "frozen criterion point identity is invalid"
            )
        points.append(point)
    return tuple(points)


def _workflow_summary(
    *,
    run_status: str,
    control_state: str,
    error_code: str | None,
    completed_questions: int,
    expected_questions: int,
    attempt_sent: bool,
) -> tuple[str, str]:
    if run_status == "running":
        if control_state == "paused":
            return (
                "paused",
                "正在接收已发送请求的返回。" if attempt_sent else "正在停止发送这份答卷。",
            )
        return (
            "running",
            "请求已发送，正在等待返回。" if attempt_sent else "正在准备答卷或等待发送。",
        )
    if run_status == "cancelled" and error_code == "paused_before_request":
        return "cancelled", "已停止发送这份答卷，本次模型请求为 0 次。"
    if run_status == "failed" and error_code in RECOVERABLE_ERRORS:
        return (
            "recoverable",
            "已保存模型原返回，可以在本地恢复判定。" if error_code == "response_saved" else (
                "原请求结果待核对，可以在本地查找已保存的返回。"
            ),
        )
    if expected_questions > 0 and completed_questions == expected_questions:
        return (
            "completed",
            "全部题目已完成判定，可进入训练证据发布。",
        )
    if completed_questions > 0:
        if run_status == "cancelled":
            return (
                "partial_review",
                "判定已取消；已完成题和教师锁已保留，请复核其余题目。",
            )
        if run_status == "failed":
            return (
                "partial_review",
                "部分题目已完成；运行失败未覆盖这些明细，请复核其余题目。",
            )
        return (
            "partial_review",
            "部分题目已完成；请只复核仍标记待复核的判定点。",
        )
    if run_status == "cancelled":
        return (
            "cancelled",
            "判定已取消；已有候选和教师锁已保留，未完成点没有按未达成处理。",
        )
    if run_status == "failed":
        messages = {
            "unconfirmed_no_saved_response": "未找到已保存的原返回，原请求结果仍待核对。",
            "response_unavailable": "原返回保存未完成，本地未找到可恢复的内容。",
            "interrupted_before_request": (
                "应用在请求发出前中断，未产生模型调用；请教师显式重试。"
            ),
            "input_unavailable": "读取答卷资料失败，本次模型请求为 0 次。",
            "request_not_sent": "模型请求准备失败，本次模型请求为 0 次。请检查模型设置后重试。",
            "source_changed": "答卷版本已变化。请打开当前答卷。",
            "context_limit": (
                "整卷内容超过模型上下文限制；请核对答卷页后再决定是否重试。"
            ),
            "invalid_response": (
                "模型返回格式无法核对，未保存候选；请教师显式重试。"
            ),
            "incomplete_response": "模型返回不完整。可以人工判定，或确认费用后重试。",
            "model_failure": (
                "模型调用失败且未自动重试；请检查服务后显式重试。"
            ),
        }
        return (
            "failed",
            messages.get(
                error_code,
                "判定失败且未追加请求；请查看原因后由教师显式重试。",
            ),
        )
    return (
        "review_required",
        "当前题目仍需教师复核；不确定、无法辨认和缺失点均未按错误处理。",
    )


def _image_type(content: bytes) -> str:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    raise AssessmentInputInvalid("submission page is not a PNG or JPEG")


_FROZEN_SCORE_KEYS = frozenset(
    {
        "score",
        "max_score",
        "min_score",
        "step_score",
        "total_score",
        "points_awarded",
        "score_awarded",
        "full_score",
        "weight",
        "point_value",
    }
)


def _reject_nested_score_fields(value: object) -> None:
    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            if str(raw_key).strip().casefold() in _FROZEN_SCORE_KEYS:
                raise AssessmentInputInvalid(
                    "frozen training criterion contains a score field"
                )
            _reject_nested_score_fields(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _reject_nested_score_fields(child)


def _safe_model_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for raw_key, raw_value in value.items():
        key = str(raw_key)
        lowered = key.casefold()
        if any(
            marker in lowered
            for marker in (
                "path",
                "image",
                "student_name",
                "student_id",
                "class_id",
            )
        ):
            continue
        if isinstance(raw_value, Mapping):
            result[key] = _safe_model_mapping(raw_value)
        elif isinstance(raw_value, list):
            result[key] = [
                _safe_model_mapping(item)
                if isinstance(item, Mapping)
                else item
                for item in raw_value
            ]
        elif raw_value is None or isinstance(
            raw_value,
            (str, int, float, bool),
        ):
            result[key] = raw_value
    return result


def _json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
