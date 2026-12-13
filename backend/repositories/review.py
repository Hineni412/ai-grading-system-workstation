"""Teacher-review persistence and ownership checks."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Generator, Iterator
from pathlib import Path
from typing import Any

from backend.repositories.base import RepositoryCursor, RepositorySession, RepositorySessionProvider
from backend.repositories.results import safe_json_loads
from backend.scan_grading.grading_completeness import combined_scores_total
from backend.question_id_contract import question_id_coordinates

REVIEW_CONFIRMED_REASON = "人工复核已确认"

_REVIEW_STATUS_PAYLOAD = """CASE WHEN json_valid(raw_json)
    THEN json_object(
        'detail_metadata', (
            SELECT json_group_object(m.key, json_object(
                'need_review', json(m.value -> '$.need_review'),
                'needs_human_review', json(m.value -> '$.needs_human_review'),
                'alternative_solution_detected', json(m.value -> '$.alternative_solution_detected')
            ))
            FROM json_each(raw_json, '$.detail_metadata') AS m
            WHERE json_type(raw_json, '$.detail_metadata') = 'object' AND m.type = 'object'
        ), 'combined_scores', json_extract(raw_json, '$.combined_scores')
    ) ELSE raw_json END"""


class ReviewAdjustmentOwnershipError(ValueError):
    def __init__(
        self,
        *,
        session_id: int,
        result_id: int,
        question_id: str,
        detail_id: int,
    ) -> None:
        self.session_id = int(session_id)
        self.result_id = int(result_id)
        self.question_id = str(question_id)
        self.detail_id = int(detail_id)
        super().__init__(
            f"Review detail {self.detail_id} does not belong to the requested "
            "session, result, and question."
        )


class TeacherScoreLockRevisionConflict(ValueError):
    """A teacher score confirmation was based on a stale lock revision."""

    def __init__(
        self,
        *,
        session_id: int,
        scan_batch_id: str,
        student_id: int,
        question_id: str,
        expected_revision: int,
        current_revision: int | None,
    ) -> None:
        self.session_id = int(session_id)
        self.scan_batch_id = str(scan_batch_id)
        self.student_id = int(student_id)
        self.question_id = str(question_id)
        self.expected_revision = int(expected_revision)
        self.current_revision = (
            None if current_revision is None else int(current_revision)
        )
        super().__init__(
            "Teacher score lock revision does not match the stored value."
        )


class TeacherScoreLockOwnershipError(ValueError):
    """A teacher score lock references data outside its declared owner."""


def _nonblank_text(value: Any, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field_name} must be nonblank.")
    return text


def _optional_nonblank_text(value: Any) -> str | None:
    text = str(value or "").strip()
    return text or None


def _integer_at_least(value: Any, field_name: str, minimum: int) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer.")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an integer.") from exc
    if not math.isfinite(numeric) or not numeric.is_integer():
        raise ValueError(f"{field_name} must be an integer.")
    normalized = int(numeric)
    if normalized < minimum:
        raise ValueError(f"{field_name} must be at least {minimum}.")
    return normalized


def _positive_integer(value: Any, field_name: str) -> int:
    return _integer_at_least(value, field_name, 1)


def _optional_positive_integer(value: Any, field_name: str) -> int | None:
    if value is None:
        return None
    return _positive_integer(value, field_name)


def _finite_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a finite number.")
    try:
        normalized = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a finite number.") from exc
    if not math.isfinite(normalized):
        raise ValueError(f"{field_name} must be a finite number.")
    return normalized


def _normalize_teacher_score_confirmation(
    raw: dict[str, Any],
    *,
    allow_fractional_scores: bool = False,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("Teacher score confirmation must be an object.")
    score_awarded = _finite_number(raw.get("score_awarded"), "score_awarded")
    max_score = _finite_number(raw.get("max_score"), "max_score")
    if max_score <= 0:
        raise ValueError("max_score must be greater than zero.")
    if score_awarded < 0 or score_awarded > max_score:
        raise ValueError("score_awarded must be between zero and max_score.")
    # 智学网导入可能带半分；扫描批改的教师确认仍只接受整数分。
    if not allow_fractional_scores:
        if not score_awarded.is_integer():
            raise ValueError("score_awarded must be an integer score.")
        score_awarded = float(int(score_awarded))
    deduction_reason = raw.get("deduction_reason")
    if deduction_reason is not None:
        deduction_reason = str(deduction_reason).strip() or None
    # teacher_note 仅由复核服务层显式提供（无批语时为 None）：区分“教师没填”
    # 与“旧调用方没传该键”，避免用占位串反推有无批语。
    teacher_note_provided = "teacher_note" in raw
    teacher_note = raw.get("teacher_note")
    if teacher_note is not None:
        teacher_note = str(teacher_note).strip() or None
    result_id = _optional_positive_integer(raw.get("result_id"), "result_id")
    detail_id = _optional_positive_integer(raw.get("detail_id"), "detail_id")
    if (result_id is None) != (detail_id is None):
        raise ValueError(
            "result_id and detail_id must either both be provided or both be null."
        )
    return {
        "student_id": _positive_integer(raw.get("student_id"), "student_id"),
        "question_id": _nonblank_text(
            raw.get("question_id"),
            "question_id",
        ),
        "score_awarded": score_awarded,
        "max_score": max_score,
        "deduction_reason": deduction_reason,
        "source_target_type": _nonblank_text(
            raw.get("source_target_type"),
            "source_target_type",
        ).casefold(),
        "source_target_id": _positive_integer(
            raw.get("source_target_id"),
            "source_target_id",
        ),
        "expected_revision": _integer_at_least(
            raw.get("expected_revision"),
            "expected_revision",
            0,
        ),
        "result_id": result_id,
        "detail_id": detail_id,
        "detail_question_id": (
            _optional_nonblank_text(raw.get("detail_question_id"))
            or _nonblank_text(raw.get("question_id"), "question_id")
        ),
        "teacher_steps": raw.get("teacher_steps"),
        "teacher_note": teacher_note,
        "teacher_note_provided": teacher_note_provided,
    }


def _validate_teacher_score_lock_revision(
    *,
    session_id: int,
    scan_batch_id: str,
    item: dict[str, Any],
    current: dict[str, Any] | None,
) -> None:
    expected_revision = int(item["expected_revision"])
    current_revision = None if current is None else int(current["revision"])
    if (
        expected_revision == 0
        and current is None
        or expected_revision > 0
        and current_revision == expected_revision
    ):
        return
    raise TeacherScoreLockRevisionConflict(
        session_id=session_id,
        scan_batch_id=scan_batch_id,
        student_id=item["student_id"],
        question_id=item["question_id"],
        expected_revision=expected_revision,
        current_revision=current_revision,
    )


def _region_matches_question(region_question: str, requested_question: str) -> bool:
    region_identity = question_id_coordinates(region_question)
    requested_identity = question_id_coordinates(requested_question)
    if region_identity is None or requested_identity is None:
        return (
            str(region_question or "").strip()
            == str(requested_question or "").strip()
        )
    if region_identity == requested_identity:
        return True
    return (
        region_identity[0] == requested_identity[0]
        and (
            region_identity[1] is None
            or requested_identity[1] is None
        )
    )


class ReviewRepository:
    """Session-bound review writes without transaction ownership."""

    def __init__(self, session: RepositorySession) -> None:
        self._session = session

    @property
    def session(self) -> RepositorySession:
        return self._session

    def clear_session_annotation_paths(self, session_id: int, *, legacy_root: Path | None = None) -> None:
        rows = self._session.connection.execute(
            "SELECT result_id, annotated_front_path, annotated_back_path FROM annotated_results WHERE session_id = ?",
            (int(session_id),),
        ).fetchall()
        for row in rows:
            front, back = row["annotated_front_path"], row["annotated_back_path"]
            if legacy_root is not None:
                def legacy(value: str | None) -> bool:
                    if not value:
                        return False
                    from backend.files.session_cleanup import _resolve_stored_candidate, _is_under
                    candidate = _resolve_stored_candidate(value, legacy_root.parent)
                    # Also invalidate missing old files, which will be regenerated.
                    fallback = Path(value)
                    if not fallback.is_absolute():
                        fallback = legacy_root.parent / fallback
                    return _is_under(candidate or fallback, legacy_root)
                front = None if legacy(front) else front
                back = None if legacy(back) else back
            else:
                front = back = None
            self.upsert_annotated_result(session_id, int(row["result_id"]), front, back)

    def list_teacher_score_locks(
        self,
        session_id: int,
        scan_batch_id: str | None = None,
        *,
        student_id: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["session_id = ?"]
        parameters: list[Any] = [int(session_id)]
        if scan_batch_id is not None:
            clauses.append("scan_batch_id = ?")
            parameters.append(_nonblank_text(scan_batch_id, "scan_batch_id"))
        if student_id is not None:
            clauses.append("student_id = ?")
            parameters.append(_positive_integer(student_id, "student_id"))
        rows = self.session.connection.execute(
            f"""
            SELECT
                id, session_id, scan_batch_id, student_id, question_id,
                score_awarded, max_score, deduction_reason,
                source_target_type, source_target_id, revision,
                created_at, updated_at
            FROM teacher_score_locks
            WHERE {" AND ".join(clauses)}
            ORDER BY scan_batch_id, student_id, question_id, id
            """,
            parameters,
        ).fetchall()
        return [dict(row) for row in rows]

    def get_teacher_score_lock(
        self,
        session_id: int,
        scan_batch_id: str,
        student_id: int,
        question_id: str,
    ) -> dict[str, Any] | None:
        row = self.session.connection.execute(
            """
            SELECT
                id, session_id, scan_batch_id, student_id, question_id,
                score_awarded, max_score, deduction_reason,
                source_target_type, source_target_id, revision,
                created_at, updated_at
            FROM teacher_score_locks
            WHERE session_id = ?
              AND scan_batch_id = ?
              AND student_id = ?
              AND question_id = ?
            """,
            (
                int(session_id),
                _nonblank_text(scan_batch_id, "scan_batch_id"),
                _positive_integer(student_id, "student_id"),
                _nonblank_text(question_id, "question_id"),
            ),
        ).fetchone()
        return dict(row) if row else None

    def confirm_teacher_score_lock(
        self,
        *,
        session_id: int,
        scan_batch_id: str,
        student_id: int,
        question_id: str,
        score_awarded: float,
        max_score: float,
        deduction_reason: str | None,
        source_target_type: str,
        source_target_id: int,
        expected_revision: int,
        sync_existing_detail: bool = True,
    ) -> dict[str, Any]:
        report = self.confirm_teacher_score_locks(
            session_id,
            scan_batch_id,
            [
                {
                    "student_id": student_id,
                    "question_id": question_id,
                    "score_awarded": score_awarded,
                    "max_score": max_score,
                    "deduction_reason": deduction_reason,
                    "source_target_type": source_target_type,
                    "source_target_id": source_target_id,
                    "expected_revision": expected_revision,
                }
            ],
            sync_existing_details=sync_existing_detail,
        )
        return {
            "lock": report["locks"][0],
            "inserted": report["inserted"] == 1,
            "synced_details": report["synced_details"],
            "updated_results": report["updated_results"],
        }

    def confirm_teacher_scores(
        self,
        session_id: int,
        scan_batch_id: str,
        confirmations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        return self.confirm_teacher_score_locks(
            session_id,
            scan_batch_id,
            confirmations,
        )

    def confirm_teacher_score_locks(
        self,
        session_id: int,
        scan_batch_id: str,
        confirmations: list[dict[str, Any]],
        *,
        sync_existing_details: bool = True,
        allow_fractional_scores: bool = False,
    ) -> dict[str, Any]:
        """Insert new confirmations or CAS-update existing teacher score locks.

        Transaction ownership belongs to the caller. The gateway below always
        invokes this method under one immediate transaction.
        """
        requested_session_id = _positive_integer(session_id, "session_id")
        requested_batch_id = _nonblank_text(scan_batch_id, "scan_batch_id")
        if not confirmations:
            return {
                "locks": [],
                "inserted": 0,
                "updated": 0,
                "synced_details": 0,
                "updated_results": 0,
            }
        if self.session.connection.execute(
            "SELECT 1 FROM grading_sessions WHERE id = ?",
            (requested_session_id,),
        ).fetchone() is None:
            raise TeacherScoreLockOwnershipError(
                "Teacher score lock session does not exist."
            )

        normalized: list[dict[str, Any]] = []
        seen_keys: set[tuple[int, str]] = set()
        for raw in confirmations:
            item = _normalize_teacher_score_confirmation(
                raw,
                allow_fractional_scores=allow_fractional_scores,
            )
            key = (item["student_id"], item["question_id"])
            if key in seen_keys:
                raise ValueError(
                    "The same student and question cannot be confirmed twice "
                    "in one teacher score lock batch."
                )
            seen_keys.add(key)
            normalized.append(item)

        student_ids = sorted({item["student_id"] for item in normalized})
        placeholders = ",".join("?" for _ in student_ids)
        existing_students = {
            int(row["id"])
            for row in self.session.connection.execute(
                f"SELECT id FROM students WHERE id IN ({placeholders})",
                student_ids,
            ).fetchall()
        }
        missing_students = [
            student_id
            for student_id in student_ids
            if student_id not in existing_students
        ]
        if missing_students:
            raise TeacherScoreLockOwnershipError(
                f"Teacher score lock students do not exist: {missing_students}"
            )

        detail_targets: dict[tuple[int, str], dict[str, int] | None] = {}
        current_locks: dict[tuple[int, str], dict[str, Any] | None] = {}
        seen_detail_ids: set[int] = set()
        for item in normalized:
            key = (item["student_id"], item["question_id"])
            current = self.get_teacher_score_lock(
                requested_session_id,
                requested_batch_id,
                item["student_id"],
                item["question_id"],
            )
            current_locks[key] = current
            _validate_teacher_score_lock_revision(
                session_id=requested_session_id,
                scan_batch_id=requested_batch_id,
                item=item,
                current=current,
            )
            self._validate_teacher_score_source_owner(
                requested_session_id,
                item,
            )
            detail = self._resolve_teacher_score_detail(
                requested_session_id,
                item["student_id"],
                item["question_id"],
                detail_question_id=item["detail_question_id"],
                result_id=item["result_id"],
                detail_id=item["detail_id"],
                source_target_type=item["source_target_type"],
                source_target_id=item["source_target_id"],
            )
            if detail is not None:
                detail_id = int(detail["detail_id"])
                if detail_id in seen_detail_ids:
                    raise ValueError(
                        "The same session detail cannot be synchronized twice "
                        "in one teacher score lock batch."
                    )
                seen_detail_ids.add(detail_id)
            detail_targets[key] = detail

        inserted = 0
        updated = 0
        persisted_ids: list[int] = []
        for item in normalized:
            key = (item["student_id"], item["question_id"])
            current = current_locks[key]
            if item["expected_revision"] == 0:
                cursor = self.session.connection.execute(
                    """
                    INSERT INTO teacher_score_locks (
                        session_id, scan_batch_id, student_id, question_id,
                        score_awarded, max_score, deduction_reason,
                        source_target_type, source_target_id, revision
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    """,
                    (
                        requested_session_id,
                        requested_batch_id,
                        item["student_id"],
                        item["question_id"],
                        item["score_awarded"],
                        item["max_score"],
                        item["deduction_reason"],
                        item["source_target_type"],
                        item["source_target_id"],
                    ),
                )
                persisted_ids.append(int(cursor.lastrowid))
                inserted += 1
                continue

            cursor = self.session.connection.execute(
                """
                UPDATE teacher_score_locks
                SET score_awarded = ?,
                    max_score = ?,
                    deduction_reason = ?,
                    source_target_type = ?,
                    source_target_id = ?,
                    revision = revision + 1,
                    updated_at = datetime('now','localtime')
                WHERE id = ? AND revision = ?
                """,
                (
                    item["score_awarded"],
                    item["max_score"],
                    item["deduction_reason"],
                    item["source_target_type"],
                    item["source_target_id"],
                    int(current["id"]),
                    item["expected_revision"],
                ),
            )
            if cursor.rowcount != 1:
                latest = self.get_teacher_score_lock(
                    requested_session_id,
                    requested_batch_id,
                    item["student_id"],
                    item["question_id"],
                )
                raise TeacherScoreLockRevisionConflict(
                    session_id=requested_session_id,
                    scan_batch_id=requested_batch_id,
                    student_id=item["student_id"],
                    question_id=item["question_id"],
                    expected_revision=item["expected_revision"],
                    current_revision=(
                        None if latest is None else int(latest["revision"])
                    ),
                )
            persisted_ids.append(int(current["id"]))
            updated += 1

        affected_result_ids: set[int] = set()
        synced_details = 0
        if sync_existing_details:
            # 明细扣分理由写回规则：有批语写批语；无批语且确认满分写复核占位；
            # 无批语且仍扣分时保留明细原理由（原值为空才写占位）。
            # 未显式提供 teacher_note 的旧调用方维持原行为：deduction_reason 即写入值。
            for item in normalized:
                detail = detail_targets[
                    (item["student_id"], item["question_id"])
                ]
                if detail is None:
                    continue
                if not item["teacher_note_provided"]:
                    detail_reason = item["deduction_reason"]
                elif item["teacher_note"] is not None:
                    detail_reason = item["teacher_note"]
                elif item["score_awarded"] >= item["max_score"]:
                    detail_reason = REVIEW_CONFIRMED_REASON
                else:
                    detail_reason = (
                        str(detail.get("deduction_reason") or "").strip()
                        or REVIEW_CONFIRMED_REASON
                    )
                cursor = self.session.connection.execute(
                    """
                    UPDATE session_details
                    SET score_awarded = ?, deduction_reason = ?
                    WHERE id = ?
                    """,
                    (
                        item["score_awarded"],
                        detail_reason,
                        int(detail["detail_id"]),
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError(
                        "Teacher score detail synchronization did not update "
                        "exactly one row."
                    )
                synced_details += 1
                affected_result_ids.add(int(detail["result_id"]))
            for result_id in sorted(affected_result_ids):
                self.recalculate_result_score(result_id)

        persisted_by_id = {
            int(row["id"]): row
            for row in self.session.connection.execute(
                f"""
                SELECT
                    id, session_id, scan_batch_id, student_id, question_id,
                    score_awarded, max_score, deduction_reason,
                    source_target_type, source_target_id, revision,
                    created_at, updated_at
                FROM teacher_score_locks
                WHERE id IN ({",".join("?" for _ in persisted_ids)})
                """,
                persisted_ids,
            ).fetchall()
        }
        # The final score, lock revision and teacher step evidence commit in
        # the same transaction. AI evidence remains separate and unchanged.
        payloads: dict[int, dict[str, Any]] = {}
        for item in normalized:
            detail = detail_targets[(item["student_id"], item["question_id"])]
            if detail is None:
                if item["teacher_steps"] is not None:
                    raise ValueError("Teacher steps require a stored result detail.")
                continue
            result_id = int(detail["result_id"])
            if result_id not in payloads:
                stored = self.session.connection.execute(
                    "SELECT raw_json FROM session_results WHERE id = ?", (result_id,),
                ).fetchone()
                raw = safe_json_loads(stored["raw_json"])
                payloads[result_id] = raw if isinstance(raw, dict) else {}
            reviews = payloads[result_id].setdefault("teacher_reviews", {})
            qid = item["detail_question_id"]
            if item["teacher_steps"] is None:
                reviews.pop(qid, None)
            else:
                reviews[qid] = {
                    "revision": item["expected_revision"] + 1,
                    "scan_batch_id": requested_batch_id,
                    "score_awarded": item["score_awarded"],
                    "steps": item["teacher_steps"],
                }
        for result_id, payload in payloads.items():
            self.session.connection.execute(
                "UPDATE session_results SET raw_json = ? WHERE id = ?",
                (json.dumps(payload, ensure_ascii=False), result_id),
            )
        return {
            "locks": [dict(persisted_by_id[lock_id]) for lock_id in persisted_ids],
            "inserted": inserted,
            "updated": updated,
            "synced_details": synced_details,
            "updated_results": len(affected_result_ids),
        }

    def delete_session_teacher_score_locks(self, session_id: int) -> int:
        cursor = self.session.connection.execute(
            "DELETE FROM teacher_score_locks WHERE session_id = ?",
            (int(session_id),),
        )
        return max(0, int(cursor.rowcount))

    def _resolve_teacher_score_detail(
        self,
        session_id: int,
        student_id: int,
        question_id: str,
        *,
        detail_question_id: str,
        result_id: int | None,
        detail_id: int | None,
        source_target_type: str,
        source_target_id: int,
    ) -> dict[str, int] | None:
        if result_id is not None and detail_id is not None:
            row = self.session.connection.execute(
                """
                SELECT
                    sd.id AS detail_id,
                    sd.result_id,
                    sd.question_id,
                    sd.deduction_reason
                FROM session_details sd
                JOIN session_results sr ON sr.id = sd.result_id
                WHERE sd.id = ?
                  AND sd.result_id = ?
                  AND sr.session_id = ?
                  AND sr.student_id = ?
                """,
                (
                    int(detail_id),
                    int(result_id),
                    int(session_id),
                    int(student_id),
                ),
            ).fetchone()
            if (
                row is None
                or str(row["question_id"] or "").strip()
                != str(detail_question_id)
            ):
                raise TeacherScoreLockOwnershipError(
                    "Teacher score detail does not belong to the requested "
                    "session, student, result, and question."
                )
            if (
                source_target_type == "session_detail"
                and int(source_target_id) != int(detail_id)
            ):
                raise TeacherScoreLockOwnershipError(
                    "Teacher score source detail does not match detail_id."
                )
            return dict(row)

        if source_target_type != "session_detail":
            return None
        rows = self.session.connection.execute(
            """
            SELECT sd.id AS detail_id, sd.result_id, sd.deduction_reason
            FROM session_details sd
            JOIN session_results sr ON sr.id = sd.result_id
            WHERE sr.session_id = ?
              AND sr.student_id = ?
              AND sd.question_id = ?
            ORDER BY sd.id
            """,
            (int(session_id), int(student_id), str(detail_question_id)),
        ).fetchall()
        if len(rows) > 1:
            raise ValueError(
                "Multiple session details match one teacher score lock."
            )
        detail = dict(rows[0]) if rows else None
        if (
            detail is None or int(detail["detail_id"]) != int(source_target_id)
        ):
            raise TeacherScoreLockOwnershipError(
                "Teacher score source detail does not belong to the requested "
                "session, student, and question."
            )
        return detail

    def _validate_teacher_score_source_owner(
        self,
        session_id: int,
        item: dict[str, Any],
    ) -> None:
        target_type = item["source_target_type"]
        target_id = item["source_target_id"]
        if target_type == "answer_region":
            row = self.session.connection.execute(
                """
                SELECT session_id, mapped_question_id, detected_question_id
                FROM answer_regions
                WHERE id = ?
                """,
                (target_id,),
            ).fetchone()
            target_question = (
                str(row["mapped_question_id"] or row["detected_question_id"] or "").strip()
                if row is not None
                else ""
            )
            if (
                row is None
                or int(row["session_id"]) != int(session_id)
                or not _region_matches_question(
                    target_question,
                    item["question_id"],
                )
            ):
                raise TeacherScoreLockOwnershipError(
                    "Teacher score source region does not belong to the "
                    "requested session and question."
                )
        elif target_type == "exam_paper":
            row = self.session.connection.execute(
                """
                SELECT session_id, student_id
                FROM exam_papers
                WHERE id = ?
                """,
                (target_id,),
            ).fetchone()
            if (
                row is None
                or int(row["session_id"]) != int(session_id)
                or row["student_id"] is None
                or int(row["student_id"]) != item["student_id"]
            ):
                raise TeacherScoreLockOwnershipError(
                    "Teacher score source paper does not belong to the "
                    "requested session and student."
                )
        elif target_type != "session_detail":
            raise TeacherScoreLockOwnershipError(
                "Teacher score source type is not supported."
            )

    def apply_session_review_adjustments(
        self,
        session_id: int,
        adjustments: list[dict[str, Any]],
    ) -> dict[str, int]:
        if not adjustments:
            return {"updated_details": 0, "updated_results": 0}

        requested_session_id = int(session_id)
        validated: list[tuple[dict[str, Any], int]] = []
        seen_detail_ids: set[int] = set()
        # Read ownership again under BEGIN IMMEDIATE. Never reuse the preflight
        # lookup, which may have been taken before another writer committed.
        connection = self.session.connection
        owners = {
            row["detail_id"]: row
            for row in connection.execute(
                """
                SELECT sd.id AS detail_id, sd.result_id, sd.question_id, sr.session_id
                FROM session_details sd
                CROSS JOIN session_results sr ON sr.id = sd.result_id
                WHERE sd.id IN (SELECT value FROM json_each(?) WHERE type = 'integer')
                """,
                (json.dumps([int(item["detail_id"]) for item in adjustments]),),
            )
        }
        for item in adjustments:
            detail_id = int(item["detail_id"])
            if detail_id in seen_detail_ids:
                raise ValueError(f"Duplicate review detail_id: {detail_id}")
            seen_detail_ids.add(detail_id)

            expected_session_id = int(item["session_id"])
            expected_result_id = int(item["result_id"])
            expected_question_id = str(item["question_id"] or "").strip()
            row = owners.get(detail_id)
            if (
                expected_session_id != requested_session_id
                or row is None
                or int(row["session_id"]) != requested_session_id
                or int(row["result_id"]) != expected_result_id
                or str(row["question_id"] or "").strip() != expected_question_id
            ):
                raise ReviewAdjustmentOwnershipError(
                    session_id=requested_session_id,
                    result_id=expected_result_id,
                    question_id=expected_question_id,
                    detail_id=detail_id,
                )
            validated.append((item, expected_result_id))

        cursor = connection.executemany(
            """
            UPDATE session_details
            SET score_awarded = ?, deduction_reason = ?,
                error_category = ?, error_summary = ?,
                ai_score_awarded = CASE
                    WHEN ai_score_awarded IS NULL
                      AND (confidence_score IS NOT NULL OR deduction_reason IS NOT NULL)
                    THEN score_awarded
                    ELSE ai_score_awarded
                END
            WHERE id = ?
            """,
            (
                (float(item["score_awarded"]), item.get("deduction_reason"),
                 item.get("error_category"), item.get("error_summary"), int(item["detail_id"]))
                for item, _ in validated
            ),
        )
        # Every submitted ID is unique and updates at most one primary key.
        if cursor.rowcount != len(validated):
            raise RuntimeError(f"Review detail update affected {cursor.rowcount} rows.")

        result_ids = sorted({result_id for _item, result_id in validated})
        # Consume the read cursor before updating the same table. Keep only
        # totals in memory, including combined scores once per result.
        totals = [
            (float(row["total"]) + combined_scores_total(row["raw_json"]), row["id"], requested_session_id)
            for row in connection.execute(
                """
                SELECT sr.id, sr.raw_json,
                       (SELECT COALESCE(SUM(sd.score_awarded), 0)
                        FROM session_details sd WHERE sd.result_id = sr.id) AS total
                FROM session_results sr
                WHERE sr.id IN (SELECT value FROM json_each(?))
                ORDER BY sr.id
                """,
                (json.dumps(result_ids),),
            )
        ]
        cursor = connection.executemany(
            "UPDATE session_results SET student_score = ? WHERE id = ? AND session_id = ?",
            totals,
        )
        if cursor.rowcount != len(result_ids):
            raise RuntimeError(f"Review result update affected {cursor.rowcount} rows.")

        return {
            "updated_details": len(validated),
            "updated_results": len(result_ids),
        }

    def get_adjustment_details(
        self, session_id: int, detail_ids: list[int],
    ) -> dict[int, dict[str, Any]]:
        """Read the submitted details and the text preserved by a partial score."""
        # CROSS JOIN keeps the detail lookup first in SQLite. Starting at the
        # session would probe every submitted ID for each student. The write
        # transaction separately rechecks each detail's current owner.
        rows = self.session.connection.execute(
            """
            SELECT sd.id AS detail_id, sd.result_id, sd.question_id,
                   sd.deduction_reason, sd.error_summary
            FROM session_details sd
            CROSS JOIN session_results sr ON sr.id = sd.result_id
            JOIN students s ON s.id = sr.student_id
            JOIN exam_papers ep ON ep.id = sr.paper_id
            WHERE sd.id IN (SELECT value FROM json_each(?) WHERE type = 'integer')
              AND sr.session_id = ?
            """,
            (json.dumps(detail_ids), int(session_id)),
        )
        return {int(row["detail_id"]): dict(row) for row in rows}

    def get_session_review_rows(
        self,
        session_id: int,
        *, include_evidence: bool = True, student_id: int | None = None,
        question_id: str | None = None,
        matches_question: Callable[[str], bool] | None = None,
    ) -> list[dict[str, Any]]:
        where = "sr.session_id = ?"
        parameters: list[Any] = [int(session_id)]
        if student_id is not None:
            where += " AND sr.student_id = ?"
            parameters.append(int(student_id))
        detail_filter = ""
        detail_parameters = parameters.copy()
        if matches_question is not None:
            # A frozen batch can refer to older spellings of the rubric ID.
            # Resolve each spelling once within the same read transaction.
            spellings = self.session.connection.execute(
                "SELECT DISTINCT sd.question_id FROM session_results sr "
                f"JOIN session_details sd ON sd.result_id = sr.id WHERE {where}", parameters,
            )
            ids = [value for (value,) in spellings if matches_question(value)]
            if not ids:
                return []
            if len(ids) <= 256:
                detail_filter = " AND sd.question_id IN (" + ",".join("?" for _ in ids) + ")"
                detail_parameters.extend(ids)
        elif question_id:
            # Keep a superset for historical IDs with surrounding whitespace.
            detail_filter = " AND instr(sd.question_id, ?) > 0"
            detail_parameters.append(question_id)
        rows = self.session.connection.execute(
            f"""
            SELECT
                sr.id AS result_id,
                sr.student_id,
                s.student_code,
                s.name AS student_name,
                s.class_name,
                ep.ocr_name,
                sd.id AS detail_id,
                sd.question_id,
                sd.score_awarded,
                sd.ai_score_awarded,
                sd.deduction_reason,
                sd.error_category,
                sd.error_summary,
                sd.confidence_score
            FROM session_results sr
            JOIN students s ON s.id = sr.student_id
            JOIN exam_papers ep ON ep.id = sr.paper_id
            LEFT JOIN session_details sd ON sd.result_id = sr.id
            WHERE {where}{detail_filter}
            ORDER BY sr.id, sd.id
            """,
            detail_parameters,
        )
        payload = "raw_json" if include_evidence else _REVIEW_STATUS_PAYLOAD
        payloads = self.session.connection.execute(
            f"SELECT id, {payload} AS raw_json FROM session_results sr WHERE {where} ORDER BY sr.id",
            parameters,
        )
        return list(self._rows_with_payloads(rows, payloads, question_id=question_id))

    def iter_ai_review_count_rows(
        self, session_id: int, *, question_id: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Read the fields used to count scored items, in result order."""
        connection = self.session.connection
        parameters = (int(session_id),)
        question_filter = "" if question_id is None else " AND instr(sd.question_id, ?) > 0"
        details = connection.execute(
            f"""
            SELECT sr.id AS result_id, sr.student_id, sd.id AS detail_id, sd.question_id,
                   sd.deduction_reason, sd.error_category, sd.confidence_score
            FROM session_results sr
            JOIN students s ON s.id = sr.student_id
            JOIN exam_papers ep ON ep.id = sr.paper_id
            JOIN session_details sd ON sd.result_id = sr.id
            WHERE sr.session_id = ?{question_filter}
            ORDER BY sr.id, sd.id
            """,
            parameters if question_id is None else (*parameters, question_id),
        )
        payloads = connection.execute(
            f"SELECT id, {_REVIEW_STATUS_PAYLOAD} AS raw_json "
            "FROM session_results WHERE session_id = ? ORDER BY id",
            parameters,
        )
        yield from self._rows_with_payloads(details, payloads, question_id=question_id)

    @staticmethod
    def _rows_with_payloads(
        details: RepositoryCursor, payloads: RepositoryCursor, *, question_id: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        # Both cursors follow result order in one read transaction. Decode the
        # metadata once per matching paper without a second copy of all rows.
        columns = tuple(column[0] for column in details.description)
        current_id = None
        raw_json: Any = {}
        payload = next(payloads, None)
        for row in details:
            if question_id is not None and str(row["question_id"] or "").strip() != question_id:
                continue
            result_id = row["result_id"]
            if result_id != current_id:
                while payload is not None and payload["id"] < result_id:
                    payload = next(payloads, None)
                raw_json = safe_json_loads(payload["raw_json"]) if payload and payload["id"] == result_id else {}
                current_id = result_id
            if row["detail_id"] is None and not (isinstance(raw_json, dict) and raw_json.get("combined_scores")):
                continue
            item = dict(zip(columns, row))
            item["raw_json"] = raw_json
            yield item

    def get_review_media_context(
        self,
        session_id: int,
        result_id: int,
        detail_id: int,
    ) -> dict[str, Any] | None:
        row = self.session.connection.execute(
            """
            SELECT
                sr.session_id,
                sr.id AS result_id,
                sd.id AS detail_id,
                sd.question_id,
                ep.front_image,
                ep.back_image,
                ep.student_id
            FROM session_details sd
            JOIN session_results sr ON sr.id = sd.result_id
            JOIN exam_papers ep ON ep.id = sr.paper_id
            WHERE sr.session_id = ?
              AND sr.id = ?
              AND sd.id = ?
            """,
            (int(session_id), int(result_id), int(detail_id)),
        ).fetchone()
        return dict(row) if row else None

    def update_result_detail(
        self,
        detail_id: int,
        score_awarded: float,
        deduction_reason: str | None,
        error_category: str | None = None,
        error_summary: str | None = None,
    ) -> None:
        self.session.connection.execute(
            """
            UPDATE session_details
            SET score_awarded = ?, deduction_reason = ?,
                error_category = ?, error_summary = ?
            WHERE id = ?
            """,
            (
                float(score_awarded),
                deduction_reason,
                error_category,
                error_summary,
                detail_id,
            ),
        )

    def recalculate_result_score(self, result_id: int) -> None:
        row = self.session.connection.execute(
            """
            SELECT raw_json,
                (SELECT COALESCE(SUM(score_awarded), 0)
                 FROM session_details WHERE result_id = session_results.id)
                AS score
            FROM session_results
            WHERE id = ?
            """,
            (result_id,),
        ).fetchone()
        if row is None:
            return
        total = float(row["score"]) + combined_scores_total(row["raw_json"])
        self.session.connection.execute(
            """
            UPDATE session_results
            SET student_score = ?
            WHERE id = ?
            """,
            (float(total), result_id),
        )

    def update_session_detail_scores(
        self,
        session_id: int,
        adjustments: list[dict[str, Any]],
    ) -> dict[str, int]:
        if not adjustments:
            return {"updated_details": 0, "updated_results": 0}
        detail_ids = [int(item["detail_id"]) for item in adjustments]
        if len(detail_ids) != len(set(detail_ids)):
            raise ValueError("同一评分明细不能重复调整。")
        placeholders = ",".join("?" for _ in detail_ids)
        rows = self.session.connection.execute(
            f"""
            SELECT sd.id AS detail_id, sd.result_id
            FROM session_details sd
            JOIN session_results sr ON sr.id = sd.result_id
            WHERE sr.session_id = ? AND sd.id IN ({placeholders})
            """,
            [int(session_id), *detail_ids],
        ).fetchall()
        result_by_detail = {
            int(row["detail_id"]): int(row["result_id"]) for row in rows
        }
        missing_ids = [
            detail_id
            for detail_id in detail_ids
            if detail_id not in result_by_detail
        ]
        if missing_ids:
            raise ValueError(f"评分明细不属于当前考试：{missing_ids}")

        for item in adjustments:
            self.session.connection.execute(
                """
                UPDATE session_details
                SET score_awarded = ?,
                    ai_score_awarded = CASE
                        WHEN ai_score_awarded IS NULL
                          AND (
                              confidence_score IS NOT NULL
                              OR deduction_reason IS NOT NULL
                          )
                        THEN score_awarded
                        ELSE ai_score_awarded
                    END
                WHERE id = ?
                """,
                (float(item["score_awarded"]), int(item["detail_id"])),
            )
        result_ids = sorted(set(result_by_detail.values()))
        for result_id in result_ids:
            self.recalculate_result_score(result_id)
        return {
            "updated_details": len(adjustments),
            "updated_results": len(result_ids),
        }

    def upsert_annotated_result(
        self,
        session_id: int,
        result_id: int,
        annotated_front_path: str | None,
        annotated_back_path: str | None,
    ) -> dict[str, Any] | None:
        requested_session_id = int(session_id)
        requested_result_id = int(result_id)
        owner = self.session.connection.execute(
            "SELECT session_id FROM session_results WHERE id = ?",
            (requested_result_id,),
        ).fetchone()
        if owner is None or int(owner["session_id"]) != requested_session_id:
            raise ValueError(
                "Annotated result must belong to the requested session."
            )
        existing = self.session.connection.execute(
            """
            SELECT
                id, session_id, result_id,
                annotated_front_path, annotated_back_path
            FROM annotated_results
            WHERE result_id = ?
            """,
            (requested_result_id,),
        ).fetchone()
        if existing:
            self.session.connection.execute(
                """
                UPDATE annotated_results
                SET session_id = ?, annotated_front_path = ?,
                    annotated_back_path = ?,
                    updated_at = datetime('now','localtime')
                WHERE result_id = ?
                """,
                (
                    requested_session_id,
                    annotated_front_path,
                    annotated_back_path,
                    requested_result_id,
                ),
            )
        else:
            self.session.connection.execute(
                """
                INSERT INTO annotated_results (
                    session_id, result_id,
                    annotated_front_path, annotated_back_path
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    requested_session_id,
                    requested_result_id,
                    annotated_front_path,
                    annotated_back_path,
                ),
            )
        return dict(existing) if existing else None

    def get_annotated_result(
        self,
        result_id: int,
    ) -> dict[str, Any] | None:
        row = self.session.connection.execute(
            """
            SELECT
                id, session_id, result_id,
                annotated_front_path, annotated_back_path, updated_at
            FROM annotated_results
            WHERE result_id = ?
            """,
            (result_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_session_annotation_path_rows(
        self,
        session_id: int,
    ) -> list[dict[str, Any]]:
        rows = self.session.connection.execute(
            """
            SELECT annotated_front_path, annotated_back_path
            FROM annotated_results
            WHERE session_id = ?
            """,
            (int(session_id),),
        ).fetchall()
        return [dict(row) for row in rows]

    def delete_session_annotations(
        self,
        session_id: int,
        result_ids: list[int],
    ) -> int:
        deleted = 0
        normalized_ids = [int(value) for value in result_ids]
        if normalized_ids:
            placeholders = ",".join("?" for _ in normalized_ids)
            cursor = self.session.connection.execute(
                f"""
                DELETE FROM annotated_results
                WHERE result_id IN ({placeholders})
                """,
                normalized_ids,
            )
            deleted += max(0, int(cursor.rowcount))
        cursor = self.session.connection.execute(
            "DELETE FROM annotated_results WHERE session_id = ?",
            (int(session_id),),
        )
        return deleted + max(0, int(cursor.rowcount))


class ReviewRepositoryGateway:
    """Open one immediate transaction for each review write batch."""

    def __init__(self, sessions: RepositorySessionProvider) -> None:
        self._sessions = sessions

    def clear_session_annotation_paths(self, session_id: int, *, legacy_root: Path | None = None) -> None:
        from backend.files.storage_ledger import track_storage_reference_update
        with track_storage_reference_update(self._sessions):
            with self._sessions.session() as session:
                with session.transaction():
                    ReviewRepository(session).clear_session_annotation_paths(session_id, legacy_root=legacy_root)

    def list_teacher_score_locks(
        self,
        session_id: int,
        scan_batch_id: str | None = None,
        *,
        student_id: int | None = None,
    ) -> list[dict[str, Any]]:
        with self._sessions.session(read_only=True) as session:
            return ReviewRepository(session).list_teacher_score_locks(
                session_id,
                scan_batch_id=scan_batch_id,
                student_id=student_id,
            )

    def get_teacher_score_lock(
        self,
        session_id: int,
        scan_batch_id: str,
        student_id: int,
        question_id: str,
    ) -> dict[str, Any] | None:
        with self._sessions.session(read_only=True) as session:
            return ReviewRepository(session).get_teacher_score_lock(
                session_id,
                scan_batch_id,
                student_id,
                question_id,
            )

    def confirm_teacher_score_lock(
        self,
        *,
        session_id: int,
        scan_batch_id: str,
        student_id: int,
        question_id: str,
        score_awarded: float,
        max_score: float,
        deduction_reason: str | None,
        source_target_type: str,
        source_target_id: int,
        expected_revision: int,
        sync_existing_detail: bool = True,
    ) -> dict[str, Any]:
        with self._sessions.session() as session:
            with session.transaction(immediate=True):
                return ReviewRepository(session).confirm_teacher_score_lock(
                    session_id=session_id,
                    scan_batch_id=scan_batch_id,
                    student_id=student_id,
                    question_id=question_id,
                    score_awarded=score_awarded,
                    max_score=max_score,
                    deduction_reason=deduction_reason,
                    source_target_type=source_target_type,
                    source_target_id=source_target_id,
                    expected_revision=expected_revision,
                    sync_existing_detail=sync_existing_detail,
                )

    def confirm_teacher_scores(
        self,
        session_id: int,
        scan_batch_id: str,
        confirmations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        with self._sessions.session() as session:
            with session.transaction(immediate=True):
                repository = ReviewRepository(session)
                return repository.confirm_teacher_score_locks(
                    session_id, scan_batch_id, confirmations,
                )

    def confirm_teacher_score_locks(
        self,
        session_id: int,
        scan_batch_id: str,
        confirmations: list[dict[str, Any]],
        *,
        sync_existing_details: bool = True,
    ) -> dict[str, Any]:
        if not confirmations:
            return {
                "locks": [],
                "inserted": 0,
                "updated": 0,
                "synced_details": 0,
                "updated_results": 0,
            }
        with self._sessions.session() as session:
            with session.transaction(immediate=True):
                return ReviewRepository(session).confirm_teacher_score_locks(
                    session_id,
                    scan_batch_id,
                    confirmations,
                    sync_existing_details=sync_existing_details,
                )

    def delete_session_teacher_score_locks(self, session_id: int) -> int:
        with self._sessions.session() as session:
            with session.transaction(immediate=True):
                return ReviewRepository(
                    session
                ).delete_session_teacher_score_locks(session_id)

    def apply_session_review_adjustments(
        self,
        session_id: int,
        adjustments: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not adjustments:
            return {"updated_details": 0, "updated_results": 0}
        with self._sessions.session() as session:
            with session.transaction(immediate=True):
                return ReviewRepository(session).apply_session_review_adjustments(session_id, adjustments)

    def get_adjustment_details(
        self, session_id: int, detail_ids: list[int],
    ) -> dict[int, dict[str, Any]]:
        with self._sessions.session(read_only=True) as session:
            return ReviewRepository(session).get_adjustment_details(session_id, detail_ids)

    def get_session_review_rows(
        self,
        session_id: int,
        *, include_evidence: bool = True, student_id: int | None = None,
        question_id: str | None = None,
        matches_question: Callable[[str], bool] | None = None,
    ) -> list[dict[str, Any]]:
        with self._sessions.session(read_only=True) as session:
            with session.transaction():
                return ReviewRepository(session).get_session_review_rows(
                    session_id, include_evidence=include_evidence, student_id=student_id,
                    question_id=question_id, matches_question=matches_question,
                )

    def iter_ai_review_count_rows(
        self, session_id: int, *, question_id: str | None = None,
    ) -> Generator[dict[str, Any], None, None]:
        with self._sessions.session(read_only=True) as session:
            with session.transaction():
                yield from ReviewRepository(session).iter_ai_review_count_rows(session_id, question_id=question_id)

    def get_review_media_context(
        self,
        session_id: int,
        result_id: int,
        detail_id: int,
    ) -> dict[str, Any] | None:
        with self._sessions.session(read_only=True) as session:
            return ReviewRepository(session).get_review_media_context(
                session_id,
                result_id,
                detail_id,
            )

    def update_result_detail(
        self,
        detail_id: int,
        score_awarded: float,
        deduction_reason: str | None,
        error_category: str | None = None,
        error_summary: str | None = None,
    ) -> None:
        with self._sessions.session() as session:
            with session.transaction():
                ReviewRepository(session).update_result_detail(
                    detail_id,
                    score_awarded,
                    deduction_reason,
                    error_category,
                    error_summary,
                )

    def recalculate_result_score(self, result_id: int) -> None:
        with self._sessions.session() as session:
            with session.transaction():
                ReviewRepository(session).recalculate_result_score(result_id)

    def update_session_detail_scores(
        self,
        session_id: int,
        adjustments: list[dict[str, Any]],
    ) -> dict[str, int]:
        if not adjustments:
            return {"updated_details": 0, "updated_results": 0}
        with self._sessions.session() as session:
            with session.transaction():
                return ReviewRepository(session).update_session_detail_scores(
                    session_id,
                    adjustments,
                )

    def upsert_annotated_result(
        self,
        session_id: int,
        result_id: int,
        annotated_front_path: str | None,
        annotated_back_path: str | None,
    ) -> dict[str, Any] | None:
        from backend.files.storage_ledger import track_storage_reference_update
        with track_storage_reference_update(self._sessions):
            with self._sessions.session() as session:
                with session.transaction(immediate=True):
                    return ReviewRepository(session).upsert_annotated_result(
                        session_id,
                        result_id,
                        annotated_front_path,
                        annotated_back_path,
                    )

    def get_annotated_result(
        self,
        result_id: int,
    ) -> dict[str, Any] | None:
        with self._sessions.session(read_only=True) as session:
            return ReviewRepository(session).get_annotated_result(result_id)

    def get_session_annotation_path_rows(
        self,
        session_id: int,
    ) -> list[dict[str, Any]]:
        with self._sessions.session(read_only=True) as session:
            return ReviewRepository(
                session
            ).get_session_annotation_path_rows(session_id)
