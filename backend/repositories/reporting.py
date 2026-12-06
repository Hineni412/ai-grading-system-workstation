"""Consistent read snapshots for session report exports."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.repositories.base import RepositorySession, RepositorySessionProvider


@dataclass(frozen=True, slots=True)
class SessionReportSnapshot:
    session: dict[str, Any] | None
    results: list[dict[str, Any]]
    attendance: list[dict[str, Any]]
    details: list[dict[str, Any]]
    locks: list[dict[str, Any]]
    # Read-only backfill from the question bank: question_id -> knowledge
    # point entries ({"path": full hierarchical tag, "label": leaf segment}).
    # Empty when the question bank is unavailable or the session is unlinked.
    knowledge_backfill: dict[str, list[dict[str, str]]] = field(
        default_factory=dict
    )
    question_assessments: dict[str, dict[str, Any]] = field(default_factory=dict)


class ReportRepository:
    """Build one report projection from one repository transaction."""

    def __init__(self, session: RepositorySession) -> None:
        self._session = session

    def get_session_rubric_path(self, session_id: int) -> str | None:
        row = self._session.connection.execute(
            "SELECT rubric_path FROM grading_sessions WHERE id = ?",
            (int(session_id),),
        ).fetchone()
        if row is None or not row["rubric_path"]:
            return None
        return str(row["rubric_path"])

    def session_report_snapshot(
        self, session_id: int, *, include_answer_evidence: bool = True,
        evidence_question_ids: tuple[str, ...] | None = None,
        include_secondary_errors: bool = False,
        scores_only: bool = False,
        answer_student_id: int | None = None,
        student_scope_id: int | None = None,
        score_export: bool = False,
    ) -> SessionReportSnapshot:
        connection = self._session.connection
        session_params = (int(session_id),)
        student_filter = ""
        if student_scope_id is not None:
            session_params += (int(student_scope_id),)
            student_filter = "AND {alias}.student_id = ?"
        session_row = connection.execute(
            """
            SELECT id, session_name, rubric_path, answer_key_path
            FROM grading_sessions
            WHERE id = ?
            """,
            (int(session_id),),
        ).fetchone()
        without_answers = (
            "CASE WHEN json_valid(sr.raw_json) THEN "
            "json_remove(sr.raw_json, '$.detail_metadata', '$.grading_details') ELSE sr.raw_json END"
        )
        raw_payload = "sr.raw_json" if include_answer_evidence else without_answers
        raw_params: list[Any] = []
        if include_answer_evidence and evidence_question_ids is not None:
            from backend.question_id_contract import question_id_coordinates
            parents = {coords[0] for qid in evidence_question_ids if (coords := question_id_coordinates(qid)) is not None}
            if parents:
                # 前问证据沿用同一大题的小问。其他题目的作答正文留在数据库。
                result_filter = student_filter.format(alias="sr")
                keys = connection.execute(f"""SELECT DISTINCT m.key FROM session_results sr,
                    json_each(CASE WHEN json_valid(sr.raw_json) THEN sr.raw_json ELSE '{{}}' END, '$.detail_metadata') m
                    WHERE sr.session_id=? {result_filter} UNION
                    SELECT DISTINCT json_extract(d.value, '$.question_id') FROM session_results sr,
                    json_each(CASE WHEN json_valid(sr.raw_json) THEN sr.raw_json ELSE '{{}}' END, '$.grading_details') d
                    WHERE sr.session_id=? {result_filter} AND d.type='object'""", session_params * 2).fetchall()
                selected_keys = sorted({str(row[0]) for row in keys
                    if (coords := question_id_coordinates(row[0])) is not None and coords[0] in parents})
                raw_payload = """CASE WHEN json_valid(sr.raw_json) THEN json_set(
                    json_remove(sr.raw_json, '$.detail_metadata', '$.grading_details'),
                    '$.detail_metadata', json((SELECT json_group_object(m.key, json(m.value))
                        FROM json_each(sr.raw_json, '$.detail_metadata') m
                        WHERE m.type='object' AND m.key IN (SELECT value FROM json_each(?)))),
                    '$.grading_details', json((SELECT json_group_array(json(d.value))
                        FROM json_each(sr.raw_json, '$.grading_details') d
                        WHERE d.type='object' AND json_extract(d.value, '$.question_id')
                            IN (SELECT value FROM json_each(?))))) ELSE sr.raw_json END"""
                raw_params = [json.dumps(selected_keys), json.dumps(selected_keys)]
        if include_answer_evidence and answer_student_id is not None:
            raw_payload = f"CASE WHEN sr.student_id = ? THEN {raw_payload} ELSE {without_answers} END"
            raw_params.insert(0, answer_student_id)
        result_rows = connection.execute(
            f"""
            SELECT
                sr.id AS result_id,
                sr.student_id,
                s.student_code,
                s.name AS student_name,
                s.class_name,
                sr.total_score,
                sr.student_score,
                sr.ai_student_score,
                sr.needs_human_review,
                sr.graded_at,
                {raw_payload} AS raw_json
            FROM session_results sr
            JOIN students s ON s.id = sr.student_id
            WHERE sr.session_id = ? {student_filter.format(alias="sr")}
            ORDER BY sr.id ASC
            """,
            (*raw_params, *session_params),
        )
        results = []
        for row in result_rows:
            result = dict(row)
            if score_export:
                _project_score_export_result(result)
            results.append(result)
        attendance_rows = connection.execute(
            f"""
            SELECT
                sa.student_id,
                s.student_code,
                s.name AS student_name,
                s.class_name,
                sa.attendance_status,
                sa.source_reason,
                sa.created_at
            FROM session_attendance sa
            JOIN students s ON s.id = sa.student_id
            WHERE sa.session_id = ? {student_filter.format(alias="sa")}
            ORDER BY s.class_name ASC, s.student_code ASC, s.name ASC
            """,
            session_params,
        ).fetchall()
        if scores_only:
            from backend.scan_grading.grading_completeness import safe_json_loads, saved_grading_completeness

            legacy_results = []
            for result in results:
                payload = safe_json_loads(result["raw_json"])
                result["raw_json"] = payload
                if saved_grading_completeness(payload) is None:
                    legacy_results.append(result["result_id"])
            details = [
                dict(row) for row in connection.execute(
                    """SELECT result_id,question_id,score_awarded FROM session_details
                       WHERE result_id IN (SELECT value FROM json_each(?))
                       ORDER BY result_id,id""",
                    (json.dumps(legacy_results),),
                )
            ] if legacy_results else []
        else:
            details = self._question_details(
                session_id,
                include_secondary_errors=include_secondary_errors,
                student_scope_id=student_scope_id,
            )
        lock_rows = connection.execute(
            f"""
            SELECT
                tsl.student_id,
                s.student_code,
                s.name AS student_name,
                s.class_name,
                tsl.scan_batch_id,
                tsl.question_id,
                tsl.score_awarded,
                tsl.max_score,
                tsl.deduction_reason,
                tsl.revision,
                tsl.updated_at
            FROM teacher_score_locks tsl
            JOIN students s ON s.id = tsl.student_id
            WHERE tsl.session_id = ? {student_filter.format(alias="tsl")}
            ORDER BY tsl.student_id ASC, tsl.question_id ASC, tsl.id ASC
            """,
            session_params,
        ).fetchall()
        locks = [dict(row) for row in lock_rows]
        result_student_ids = {int(row["student_id"]) for row in results}
        manual_locks = [
            lock for lock in locks
            if int(lock["student_id"]) not in result_student_ids
        ]
        if manual_locks:
            # Students graded entirely by the teacher have no AI result row,
            # including in sessions where other students used AI grading.
            manual_results, manual_details = _synthesize_manual_results(manual_locks)
            results.extend(manual_results)
            details.extend(manual_details)
        return SessionReportSnapshot(
            session=dict(session_row) if session_row is not None else None,
            results=results,
            attendance=[dict(row) for row in attendance_rows],
            details=details,
            locks=locks,
        )

    def _question_details(
        self, session_id: int, *, include_secondary_errors: bool, student_scope_id: int | None,
    ) -> list[dict[str, Any]]:
        secondary_errors_column = ", sd.secondary_errors_json" if include_secondary_errors else ""
        params = (int(session_id),)
        student_filter = ""
        if student_scope_id is not None:
            params += (int(student_scope_id),)
            student_filter = "AND sr.student_id = ?"
        detail_rows = self._session.connection.execute(
            f"""
            SELECT
                sr.id AS result_id,
                sr.student_id,
                s.student_code,
                s.name AS student_name,
                s.class_name,
                sd.question_id,
                sd.score_awarded,
                sd.ai_score_awarded,
                sd.deduction_reason,
                sd.knowledge_ids,
                sd.error_category,
                sd.error_summary,
                sd.confidence_score{secondary_errors_column}
            FROM session_details sd
            JOIN session_results sr ON sr.id = sd.result_id
            JOIN students s ON s.id = sr.student_id
            WHERE sr.session_id = ? {student_filter}
            ORDER BY sr.id ASC, sd.id ASC
            """,
            params,
        ).fetchall()
        details = [_detail_with_knowledge_ids(row) for row in detail_rows]
        if include_secondary_errors:
            from backend.repositories.results import _parse_secondary_errors

            for detail in details:
                detail["secondary_errors"] = _parse_secondary_errors(detail.pop("secondary_errors_json"))
        return details


def _project_score_export_result(result: dict[str, Any]) -> None:
    """成绩表只保留完整性、合并给分与待复核题数所需数据。"""
    from backend.scan_grading.grading_completeness import safe_json_loads

    payload = safe_json_loads(result["raw_json"])
    raw = payload if isinstance(payload, dict) else {}
    metadata = raw.get("detail_metadata")
    result["pending_review_count"] = sum(
        bool(item.get("need_review") or item.get("needs_human_review"))
        for item in metadata.values() if isinstance(item, dict)
    ) if isinstance(metadata, dict) else 0
    result["raw_json"] = json.dumps(
        {key: raw[key] for key in ("grading_completeness", "combined_scores", "hybrid_batch_fallback") if key in raw},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _synthesize_manual_results(
    locks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    results: list[dict[str, Any]] = []
    details: list[dict[str, Any]] = []
    locks_by_student: dict[int, list[dict[str, Any]]] = {}
    for lock in locks:
        locks_by_student.setdefault(int(lock["student_id"]), []).append(lock)
    for student_id in sorted(locks_by_student):
        student_locks = locks_by_student[student_id]
        first = student_locks[0]
        # Negative synthetic ids cannot collide with real AUTOINCREMENT ids
        # and stay stable for one snapshot.
        result_id = -student_id
        results.append(
            {
                "result_id": result_id,
                "student_id": student_id,
                "student_code": first["student_code"],
                "student_name": first["student_name"],
                "class_name": first["class_name"],
                "total_score": float(
                    sum(float(lock["max_score"]) for lock in student_locks)
                ),
                "student_score": float(
                    sum(float(lock["score_awarded"]) for lock in student_locks)
                ),
                "ai_student_score": None,
                "needs_human_review": 0,
                "graded_at": max(
                    str(lock["updated_at"] or "") for lock in student_locks
                ),
                "raw_json": "{}",
            }
        )
        for lock in student_locks:
            details.append(
                {
                    "result_id": result_id,
                    "student_id": student_id,
                    "student_code": lock["student_code"],
                    "student_name": lock["student_name"],
                    "class_name": lock["class_name"],
                    "question_id": str(lock["question_id"]),
                    "score_awarded": float(lock["score_awarded"]),
                    "ai_score_awarded": None,
                    "deduction_reason": lock["deduction_reason"],
                    "knowledge_ids": ["UNKNOWN"],
                    "knowledge_id": "UNKNOWN",
                    "error_category": "教师已确认",
                    "error_summary": "teacher_score_locked",
                }
            )
    return results, details


def _detail_with_knowledge_ids(row: Any) -> dict[str, Any]:
    detail = dict(row)
    raw_ids = detail.get("knowledge_ids")
    knowledge_ids = json.loads(raw_ids) if isinstance(raw_ids, str) else list(raw_ids)
    detail["knowledge_ids"] = knowledge_ids
    detail["knowledge_id"] = knowledge_ids[0]
    return detail


class ReportRepositoryGateway:
    """Open one consistent read transaction per report snapshot."""

    def __init__(self, sessions: RepositorySessionProvider) -> None:
        self._sessions = sessions

    def score_revisions(self, session_id: int) -> dict[int, int]:
        with self._sessions.session(read_only=True) as session:
            return dict(session.connection.execute(
                "SELECT student_id, revision FROM semester_student_revisions WHERE session_id = ?",
                (int(session_id),),
            ).fetchall())

    def get_session_report_snapshot(
        self,
        session_id: int,
        *,
        question_bank_path: Path | None = None,
        include_answer_evidence: bool = True,
        evidence_question_ids: tuple[str, ...] | None = None,
        include_secondary_errors: bool = False,
        scores_only: bool = False,
        answer_student_id: int | None = None,
        student_scope_id: int | None = None,
        score_export: bool = False,
    ) -> SessionReportSnapshot:
        with self._sessions.session(read_only=True) as session:
            with session.transaction():
                snapshot = ReportRepository(session).session_report_snapshot(
                    session_id, include_answer_evidence=include_answer_evidence,
                    evidence_question_ids=evidence_question_ids,
                    include_secondary_errors=include_secondary_errors,
                    scores_only=scores_only, answer_student_id=answer_student_id,
                    student_scope_id=student_scope_id, score_export=score_export,
                )
        backfill: dict[str, list[dict[str, str]]] = {}
        assessments: dict[str, dict[str, Any]] = {}
        if question_bank_path is not None:
            from path_manager import resolve_stored_file_path
            from backend.question_id_contract import canonicalize_question_document
            try:
                rubric_path = resolve_stored_file_path(
                    (snapshot.session or {}).get("rubric_path"),
                    data_root=Path(question_bank_path).parent.parent,
                )
                rubric = canonicalize_question_document(json.loads(rubric_path.read_text(encoding="utf-8")))
            except (OSError, ValueError, TypeError):
                rubric = {}
            backfill, assessments = load_session_report_knowledge(
                Path(question_bank_path), int(session_id), rubric,
            )
        if not backfill:
            return snapshot
        return SessionReportSnapshot(
            session=snapshot.session,
            results=snapshot.results,
            attendance=snapshot.attendance,
            details=snapshot.details,
            locks=snapshot.locks,
            knowledge_backfill=backfill,
            question_assessments=assessments,
        )

    def get_session_rubric_path(self, session_id: int) -> str | None:
        with self._sessions.session(read_only=True) as session:
            return ReportRepository(session).get_session_rubric_path(session_id)


def load_question_bank_knowledge_backfill(
    question_bank_path: Path,
    session_id: int,
) -> dict[str, list[dict[str, str]]]:
    """Read confirmed question-bank knowledge tags for one grading session.

    The question bank is a separate module database; this is a read-only
    lookup keyed by ``grading_question_links.grading_session_id``.  Each
    entry carries the full hierarchical tag path plus its leaf label, so
    callers can bucket by path while displaying the label.  Any failure to
    open or read the question bank yields an empty mapping rather than
    breaking report export.
    """
    path = Path(question_bank_path)
    if not path.is_file():
        return {}
    try:
        connection = sqlite3.connect(
            f"{path.resolve(strict=True).as_uri()}?mode=ro",
            uri=True,
            isolation_level=None,
            timeout=5.0,
        )
    except (OSError, sqlite3.Error):
        return {}
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        available = {
            str(row["name"])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        if not {"grading_question_links", "question_tags", "questions"}.issubset(
            available
        ):
            return {}
        rows = connection.execute(
            """
            SELECT
                link.source_question_id,
                tag.tag_value
            FROM grading_question_links AS link
            JOIN questions AS question
                ON question.id = link.bank_question_id
               AND COALESCE(question.is_deleted, 0) = 0
            JOIN question_tags AS tag
                ON tag.question_id = question.id
               AND tag.tag_type = 'knowledge_point'
               AND TRIM(tag.tag_value) <> ''
            WHERE link.status = 'confirmed'
              AND CAST(link.grading_session_id AS INTEGER) = ?
            ORDER BY link.source_question_id, tag.tag_value
            """,
            (int(session_id),),
        ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        connection.close()
    backfill: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        question_id = str(row["source_question_id"] or "").strip()
        tag_path = str(row["tag_value"] or "").strip()
        if not question_id or not tag_path:
            continue
        label = _knowledge_leaf_label(tag_path)
        entries = backfill.setdefault(question_id, [])
        if all(entry["path"] != tag_path for entry in entries):
            entries.append({"path": tag_path, "label": label})
    return backfill


def _knowledge_leaf_label(tag_path: str) -> str:
    """Leaf segment of a hierarchical knowledge path (full-width separators)."""
    segments = [
        segment.strip()
        for segment in str(tag_path or "").replace("|", "｜").split("｜")
    ]
    for segment in reversed(segments):
        if segment:
            return segment
    return ""


def load_session_report_knowledge(
    question_bank_path: Path, session_id: int, rubric: dict[str, Any], *, projection=None,
) -> tuple[dict[str, list[dict[str, str]]], dict[str, dict[str, Any]]]:
    """Use the same exact part/source matching as the knowledge heatmap."""
    from integration.question_tag_projection_service import QuestionTagProjectionService
    from question_bank.solution_evidence.part_assessments import reading
    if not question_bank_path.is_file():
        return {}, {}
    try:
        with reading(question_bank_path) as connection:
            overrides = {
                str(row[0]): [] for row in connection.execute(
                    """SELECT link.source_question_id FROM grading_question_links link
                       WHERE link.status='confirmed' AND CAST(link.grading_session_id AS INTEGER)=?""", (session_id,),
                )
            }
            # Missing rubric/parts cannot justify falling back to parent tags.
            if not rubric:
                return overrides, {}
            if projection is None:
                projection = QuestionTagProjectionService(
                    question_bank_path, external_connection=connection,
                ).project_session(grading_session_id=session_id, rubric=rubric)
            parts = [item for item in projection.items if item.assessment.get("granularity") == "part"]
            keys = {key for item in parts for key in item.tags.get("knowledge_point", ())}
            names = {
                str(row["stable_key"]): str(row["display_name"])
                for row in connection.execute(
                    "SELECT stable_key,display_name FROM knowledge_tag_identities "
                    "WHERE stable_key IN (SELECT value FROM json_each(?))",
                    (json.dumps(sorted(keys)),),
                )
            }
        assessments = {}
        for item in parts:
            # An explicit empty list prevents old parent/rubric tags from being
            # spread across parts whose historical source cannot be matched.
            overrides[item.item_ref] = [
                {"path": names.get(key, key), "label": _knowledge_leaf_label(names.get(key, key)), "stable_key": key}
                for key in item.tags.get("knowledge_point", ())
            ]
            assessments[item.item_ref] = dict(item.assessment)
        return overrides, assessments
    except (sqlite3.Error, OSError, ValueError, KeyError):
        return load_question_bank_knowledge_backfill(question_bank_path, session_id), {}


__all__ = [
    "ReportRepository",
    "ReportRepositoryGateway",
    "SessionReportSnapshot",
    "load_question_bank_knowledge_backfill",
    "load_session_report_knowledge",
]
