"""Grading-result and detail persistence boundaries."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from backend.domain_models import (
    GradingResult,
    QuestionGradingDetail,
    detail_ai_score,
)
from backend.question_id_contract import QuestionIdCatalog, rubric_score_map
from backend.repositories.base import RepositorySession, RepositorySessionProvider
from backend.repositories.providers import cached_grading_read
from backend.repositories.papers import (
    PaperRepository,
    sanitize_incomplete_failure_summary,
)
from backend.scan_grading.grading_completeness import (
    GradingCompletenessChecker,
    audit_grading_details,
    combined_scores_total,
    details_require_review,
    merge_detail_metadata,
    raw_combined_scores,
    safe_json_loads,
    saved_grading_completeness,
)
from path_manager import resolve_stored_file_path
from integration.result_cache import cache_values
from backend.scan_grading.solution_answer_guard import integer_business_score

class RubricUnreadableError(RuntimeError):
    """The session's configured rubric file cannot be read."""


def _validate_new_ai_details(
    details: list[QuestionGradingDetail], raw_json: dict[str, Any],
) -> None:
    """Check incoming grades before either full-save or selected retry writes."""
    question_ids = {str(detail.question_id) for detail in details}
    for detail in details:
        if integer_business_score(detail.score_awarded) is None:
            raise ValueError("score_contract_error: 新 AI 成绩必须为非负整数")
    metadata = raw_json.get("detail_metadata", {})
    if isinstance(metadata, dict) and any(
        str(question_id) in question_ids and isinstance(item, dict)
        and (item.get("step_assessments_error") or item.get("score_contract_error"))
        for question_id, item in metadata.items()
    ):
        raise ValueError("score_contract_error: 评分依据校验未通过，未保存成绩")


class ResultRepository:
    """Session-bound result SQL without connection or transaction ownership."""

    def __init__(self, session: RepositorySession) -> None:
        self._session = session

    @property
    def session(self) -> RepositorySession:
        return self._session

    def has_student_annotation_paths(self, session_id: int, student_id: int) -> bool:
        return self.session.connection.execute(
            "SELECT 1 FROM annotated_results a JOIN session_results r ON r.id=a.result_id "
            "WHERE r.session_id=? AND r.student_id=? AND "
            "(COALESCE(a.annotated_front_path,'')<>'' OR COALESCE(a.annotated_back_path,'')<>'') LIMIT 1",
            (session_id, student_id),
        ).fetchone() is not None

    def save_session_result(
        self,
        session_id: int,
        student_id: int,
        paper_id: int,
        grading_result: GradingResult,
        *,
        scan_batch_id: str | None = None,
    ) -> int:
        # 在覆盖既有成绩、合并教师锁之前拒绝无效的新 AI 结果。
        # 历史读取和锁定的教师最终分不经过这条新成绩校验；智学网导入
        # 写入的就是教师最终分（允许半分），在导入预览里已校验范围。
        if (grading_result.raw_json or {}).get("source") != "score_import":
            _validate_new_ai_details(
                grading_result.grading_details,
                grading_result.raw_json or {},
            )
        details, student_score, raw_json = self._merge_teacher_locks(
            session_id=session_id,
            student_id=student_id,
            scan_batch_id=scan_batch_id,
            grading_result=grading_result,
        )
        ai_scores = [detail_ai_score(detail) for detail in details]
        known_ai_scores = [score for score in ai_scores if score is not None]
        ai_student_score = (
            float(sum(known_ai_scores)) if known_ai_scores else None
        )
        old_rows = self.session.connection.execute(
            """
            SELECT id, raw_json
            FROM session_results
            WHERE session_id = ? AND student_id = ?
            """,
            (session_id, student_id),
        ).fetchall()
        raw_json.pop("teacher_reviews", None)
        for old_row in old_rows:
            old_payload = safe_json_loads(old_row["raw_json"])
            reviews = old_payload.get("teacher_reviews", {}) if isinstance(old_payload, dict) else {}
            if not isinstance(reviews, dict):
                continue
            for qid, review in reviews.items():
                if isinstance(review, dict) and review.get("scan_batch_id") == scan_batch_id:
                    raw_json.setdefault("teacher_reviews", {})[qid] = review
        cursor = self.session.connection.execute(
            """
            INSERT INTO session_results (
                session_id, student_id, paper_id, total_score, student_score,
                needs_human_review, raw_json, ai_student_score
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                student_id,
                paper_id,
                grading_result.total_score,
                student_score,
                1 if grading_result.needs_human_review else 0,
                json.dumps(raw_json, ensure_ascii=False),
                ai_student_score,
            ),
        )
        result_id = int(cursor.lastrowid)
        for old_row in old_rows:
            old_id = int(old_row["id"])
            self.session.connection.execute(
                """
                UPDATE grading_run_items
                SET result_id = CASE WHEN paper_id = ? AND student_id = ? THEN ? END
                WHERE result_id = ?
                """,
                (paper_id, student_id, result_id, old_id),
            )
            self.session.connection.execute(
                "DELETE FROM annotated_results WHERE result_id = ?",
                (old_id,),
            )
            self.session.connection.execute(
                "DELETE FROM session_details WHERE result_id = ?",
                (old_id,),
            )
            self.session.connection.execute(
                "DELETE FROM session_results WHERE id = ?",
                (old_id,),
            )
        self._insert_details(result_id, zip(details, ai_scores, strict=True))
        return result_id

    def _merge_teacher_locks(
        self,
        *,
        session_id: int,
        student_id: int,
        scan_batch_id: str | None,
        grading_result: GradingResult,
    ) -> tuple[list[QuestionGradingDetail], float, dict[str, Any]]:
        details_by_qid = {
            str(detail.question_id): detail
            for detail in grading_result.grading_details
        }
        if not scan_batch_id:
            return (
                list(details_by_qid.values()),
                float(grading_result.student_score),
                dict(grading_result.raw_json or {}),
            )

        rows = self.session.connection.execute(
            """
            SELECT
                question_id, score_awarded, deduction_reason, revision
            FROM teacher_score_locks
            WHERE session_id = ? AND scan_batch_id = ? AND student_id = ?
            ORDER BY id
            """,
            (int(session_id), str(scan_batch_id), int(student_id)),
        ).fetchall()
        if not rows:
            return (
                list(details_by_qid.values()),
                float(grading_result.student_score),
                dict(grading_result.raw_json or {}),
            )

        locked_question_ids: list[str] = []
        imported = str(
            (grading_result.raw_json or {}).get("source") or ""
        ) == "score_import"
        for row in rows:
            question_id = str(row["question_id"])
            previous = details_by_qid.get(question_id)
            details_by_qid[question_id] = QuestionGradingDetail(
                question_id=question_id,
                score_awarded=float(row["score_awarded"]),
                deduction_reason=(
                    None
                    if imported
                    else (
                        str(row["deduction_reason"])
                        if row["deduction_reason"] is not None
                        else "教师人工批改已确认"
                    )
                ),
                knowledge_id=(
                    previous.knowledge_id if previous is not None else "UNKNOWN"
                ),
                error_category="教师已确认",
                error_summary="teacher_score_locked",
                confidence_score=(
                    previous.confidence_score if previous is not None else None
                ),
                knowledge_ids=(
                    list(previous.knowledge_ids) if previous is not None else []
                ),
                secondary_errors=(
                    list(previous.secondary_errors) if previous is not None else []
                ),
                ai_score_awarded=(
                    detail_ai_score(previous) if previous is not None else None
                ),
            )
            locked_question_ids.append(question_id)

        details = list(details_by_qid.values())
        raw_json = dict(grading_result.raw_json or {})
        raw_json["teacher_score_locks"] = {
            "scan_batch_id": str(scan_batch_id),
            "question_ids": locked_question_ids,
        }
        return (
            details,
            sum(float(item.score_awarded) for item in details)
            + combined_scores_total(raw_json),
            raw_json,
        )

    def current_assignment_matches(
        self,
        session_id: int,
        student_id: int,
        paper_id: int,
    ) -> bool:
        row = self.session.connection.execute(
            """
            SELECT 1
            FROM exam_papers
            WHERE id = ?
              AND session_id = ?
              AND student_id = ?
              AND match_status = 'matched'
            """,
            (paper_id, session_id, student_id),
        ).fetchone()
        return row is not None

    def get_session_results(self, session_id: int, *, include_raw_json: bool = True) -> list[dict[str, Any]]:
        rows = self.session.connection.execute(
            f"""
            SELECT
                sr.id AS result_id,
                sr.student_id,
                s.student_code,
                s.name AS student_name,
                s.class_name,
                ep.ocr_name,
                ep.front_image,
                ep.back_image,
                sr.total_score,
                sr.student_score,
                sr.ai_student_score,
                sr.needs_human_review,
                sr.graded_at,
                {'sr.raw_json' if include_raw_json else 'NULL'} AS raw_json
            FROM session_results sr
            JOIN students s ON s.id = sr.student_id
            JOIN exam_papers ep ON ep.id = sr.paper_id
            WHERE sr.session_id = ?
            ORDER BY sr.id ASC
            """,
            (session_id,),
        ).fetchall()
        results = [dict(row) for row in rows]
        for item in results:
            item["raw_json"] = safe_json_loads(item.get("raw_json"))
        return results

    def get_result_details(self, result_id: int) -> list[dict[str, Any]]:
        rows = self.session.connection.execute(
            """
            SELECT
                id AS detail_id,
                question_id,
                score_awarded,
                deduction_reason,
                knowledge_ids,
                error_category,
                error_summary,
                confidence_score,
                secondary_errors_json,
                ai_score_awarded
            FROM session_details
            WHERE result_id = ?
            ORDER BY id ASC
            """,
            (result_id,),
        ).fetchall()
        return [_detail_row_with_secondary_errors(dict(row)) for row in rows]

    def get_session_analysis_source(
        self,
        session_id: int,
        class_name: str | None = None,
        *,
        select_ids: Callable[[Iterable[str]], list[str] | None] | None = None,
        scores_only: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
        """Read the effective scores and reasons used by the two analysis views."""
        class_filter = ""
        params: list[Any] = [int(session_id)]
        if class_name is not None:
            class_filter = " AND COALESCE(NULLIF(s.class_name, ''), '未分班') = ?"
            params.append(class_name)
        result_rows = self.session.connection.execute(
            f"""
            SELECT
                sr.id AS result_id,
                sr.student_id,
                s.student_code,
                s.name AS student_name,
                s.class_name,
                ep.ocr_name
            FROM session_results sr
            JOIN students s ON s.id = sr.student_id
            JOIN exam_papers ep ON ep.id = sr.paper_id
            WHERE sr.session_id = ?{class_filter}
            ORDER BY sr.id ASC
            """,
            params,
        ).fetchall()
        results = [dict(row) for row in result_rows]
        if not results:
            return [], {}
        detail_source = f"""
            FROM session_details sd
            JOIN session_results sr ON sr.id = sd.result_id
            JOIN students s ON s.id = sr.student_id
            JOIN exam_papers ep ON ep.id = sr.paper_id
            WHERE sr.session_id = ?{class_filter}
        """
        if select_ids is not None:
            # Inspect spellings and retrieve rows inside the same snapshot.
            spellings = self.session.connection.execute(
                "SELECT DISTINCT sd.question_id " + detail_source, params,
            )
            selected = select_ids(row[0] for row in spellings)
            if selected == []:
                return results, {}
            if selected is not None and len(selected) <= 256:
                detail_source += " AND sd.question_id IN (" + ",".join("?" for _ in selected) + ")"
                params.extend(selected)
        detail_rows = self.session.connection.execute(
            f"""
            SELECT
                sd.result_id,
                sd.id AS detail_id,
                sd.question_id,
                sd.score_awarded,
                {"NULL" if scores_only else "sd.deduction_reason"} AS deduction_reason
            {detail_source}
            ORDER BY sd.id ASC
            """,
            params,
        )
        details_by_result: dict[int, list[dict[str, Any]]] = {}
        for row in detail_rows:
            details_by_result.setdefault(row["result_id"], []).append({
                "detail_id": row["detail_id"],
                "question_id": row["question_id"],
                "score_awarded": row["score_awarded"],
                "deduction_reason": row["deduction_reason"],
            })
        return results, details_by_result

    def get_result_context(
        self,
        result_id: int,
    ) -> dict[str, Any] | None:
        row = self.session.connection.execute(
            """
            SELECT
                sr.id AS result_id,
                sr.session_id,
                sr.student_id,
                sr.paper_id,
                ep.front_image,
                ep.back_image
            FROM session_results sr
            JOIN exam_papers ep ON ep.id = sr.paper_id
            WHERE sr.id = ?
            """,
            (result_id,),
        ).fetchone()
        return dict(row) if row else None

    def get_session_combined_scores(
        self,
        session_id: int,
    ) -> dict[int, dict[str, dict[str, Any]]]:
        """Per-student 合并给分组总分 written by the score import."""
        rows = self.session.connection.execute(
            "SELECT student_id, "
            "CASE WHEN json_valid(raw_json) "
            "THEN CASE WHEN json_type(raw_json)='object' "
            "THEN json_object('combined_scores',json_extract(raw_json,'$.combined_scores')) "
            "ELSE raw_json END ELSE raw_json END AS raw_json "
            "FROM session_results WHERE session_id = ?",
            (int(session_id),),
        ).fetchall()
        result: dict[int, dict[str, dict[str, Any]]] = {}
        for row in rows:
            combined = raw_combined_scores(row["raw_json"])
            if combined:
                result[int(row["student_id"])] = combined
        return result

    def get_session_completeness_source(
        self,
        session_id: int,
        *,
        candidates_only: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
        # 旧记录也可能在顶层写 status，需要保留给解析器判断优先级。
        candidate_filter = (
            """
              AND CASE
                  WHEN json_valid(sr.raw_json) THEN
                      json_type(sr.raw_json, '$.status') IS NOT NULL
                      OR json_extract(sr.raw_json, '$.grading_completeness.status') IS NOT 'complete'
                  ELSE 1
              END"""
            if candidates_only
            else ""
        )
        raw_payload = (
            "CASE WHEN json_valid(sr.raw_json) THEN "
            "json_remove(sr.raw_json, '$.detail_metadata', '$.grading_details') ELSE sr.raw_json END"
            if candidates_only else "sr.raw_json"
        )
        connection = self.session.connection
        result_rows = connection.execute(
            f"""
            SELECT
                sr.id AS result_id,
                sr.student_id,
                sr.paper_id,
                {raw_payload} AS raw_json,
                ep.front_image,
                ep.back_image,
                ep.ocr_name,
                ep.match_status,
                ep.processing_status,
                ep.error_message,
                s.student_code,
                s.name AS student_name,
                s.class_name
            FROM session_results sr
            JOIN exam_papers ep ON ep.id = sr.paper_id
            JOIN students s ON s.id = sr.student_id
            WHERE sr.session_id = ? {candidate_filter}
            ORDER BY sr.id ASC
            """,
            (int(session_id),),
        )
        results = []
        result_ids = []
        for row in result_rows:
            result = dict(row)
            saved = None
            if candidates_only:
                result["raw_json"] = safe_json_loads(result["raw_json"])
                saved = saved_grading_completeness(result["raw_json"])
                if saved is not None and saved["status"] == "complete":
                    continue
            results.append(result)
            if saved is None:
                result_ids.append(int(result["result_id"]))
        if not result_ids:
            return results, {}

        # 已存完整性结论覆盖明细。历史记录只需题号和分值即可重算。
        detail_columns = "" if candidates_only else """
            , deduction_reason, knowledge_ids, error_category, error_summary,
              confidence_score, secondary_errors_json
        """
        detail_rows = connection.execute(
            f"""
            SELECT result_id, question_id, score_awarded {detail_columns}
            FROM session_details
            WHERE result_id IN (SELECT value FROM json_each(?))
            ORDER BY id ASC
            """,
            (json.dumps(result_ids),),
        )
        details_by_result: dict[int, list[dict[str, Any]]] = {}
        for row in detail_rows:
            detail = dict(row)
            if not candidates_only:
                detail = _detail_row_with_knowledge_ids(detail)
            details_by_result.setdefault(int(row["result_id"]), []).append(detail)
        return results, details_by_result

    def get_graded_exam_participation(self, *, student_ids: list[int]) -> list[dict[str, Any]]:
        """Actual scored participation with the same detail/teacher-lock joins."""
        if not student_ids:
            return []
        rows = self.session.connection.execute(
            """SELECT DISTINCT sr.student_id,sr.session_id
               FROM session_results sr
               JOIN grading_sessions gs ON gs.id=sr.session_id
               JOIN students s ON s.id=sr.student_id
               JOIN exam_papers ep ON ep.id=sr.paper_id
               WHERE COALESCE(gs.is_deleted,0)=0
                 AND sr.student_id IN (SELECT value FROM json_each(?))
                 AND EXISTS (
                     SELECT 1 FROM session_details sd
                     LEFT JOIN teacher_score_locks tsl
                       ON tsl.session_id=sr.session_id AND tsl.student_id=sr.student_id
                      AND tsl.question_id=sd.question_id
                     WHERE sd.result_id=sr.id
                       AND COALESCE(tsl.score_awarded,sd.score_awarded) IS NOT NULL)
               ORDER BY sr.student_id,sr.session_id""",
            (json.dumps(student_ids),),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_active_assessment_rows(
        self,
        *,
        student_ids: list[int],
        session_ids: list[int],
        include_diagnostics: bool = True,
        include_assessment_state: bool = True,
        question_ids: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        diagnostic_columns = """
                sd.knowledge_ids, sd.deduction_reason, sd.error_category,
                sd.error_summary, sd.secondary_errors_json,
                gs.created_at AS exam_created_at, sr.student_score, sr.total_score,
                s.student_code, s.name AS student_name, s.class_name,
                ep.front_image, ep.back_image,
        """ if include_diagnostics else ""
        params: list[Any] = []
        lock_table = "teacher_score_locks"
        lock_prefix = ""
        if not include_diagnostics or not include_assessment_state:
            lock_filters = []
            for column, values in (("session_id", session_ids), ("student_id", student_ids)):
                if values:
                    lock_filters.append(f"{column} IN (SELECT value FROM json_each(?))")
                    params.append(json.dumps([int(value) for value in values]))
            where = " AND ".join(lock_filters) or "1 = 1"
            # The persisted lock index starts with session and scan batch.
            # Materialize this request's scope once so SQLite can join by
            # session/student/question without rescanning a session per detail.
            lock_table = "selected_assessment_locks"
            lock_prefix = f"""WITH {lock_table} AS MATERIALIZED (
                SELECT session_id, student_id, question_id, score_awarded,
                       max_score, scan_batch_id, revision
                FROM teacher_score_locks WHERE {where}
            )"""
        query = f"""
            {lock_prefix}
            SELECT
                sr.session_id,
                gs.session_name,
                sr.id AS result_id,
                sr.student_id,
                sd.question_id,
                sd.id AS detail_id,
                sr.graded_at,
                {diagnostic_columns}
                COALESCE(tsl.score_awarded, sd.score_awarded) AS score_awarded,
                tsl.max_score AS teacher_final_max_score,
                tsl.scan_batch_id AS teacher_final_scan_batch_id,
                tsl.revision AS teacher_final_revision
            FROM session_details sd
            JOIN session_results sr ON sr.id = sd.result_id
            JOIN grading_sessions gs ON gs.id = sr.session_id
            JOIN students s ON s.id = sr.student_id
            JOIN exam_papers ep ON ep.id = sr.paper_id
            LEFT JOIN {lock_table} tsl
                ON tsl.session_id = sr.session_id AND tsl.student_id = sr.student_id
                AND tsl.question_id = sd.question_id
            WHERE COALESCE(gs.is_deleted, 0) = 0
        """
        if student_ids:
            placeholders = ",".join("?" for _ in student_ids)
            query += f" AND sr.student_id IN ({placeholders})"
            params.extend(int(value) for value in student_ids)
        if session_ids:
            placeholders = ",".join("?" for _ in session_ids)
            query += f" AND sr.session_id IN ({placeholders})"
            params.extend(int(value) for value in session_ids)
        if question_ids is not None:
            query += " AND sd.question_id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(question_ids))
        query += " ORDER BY sr.session_id, sr.student_id, sd.id"
        if lock_prefix:
            query += ", tsl.scan_batch_id"
        rows = self.session.connection.execute(query, params).fetchall()
        if not include_assessment_state:
            return [
                _detail_row_with_secondary_errors(dict(row)) if include_diagnostics else dict(row)
                for row in rows
            ]
        result = []
        metadata_by_result = {}
        teacher_reviews_by_result = {}
        # Extract only assessment metadata once per sheet, without transferring
        # or decoding the answer text and unrelated model output. Invalid JSON
        # retains the existing Python compatibility parsing below.
        result_ids = list(dict.fromkeys(row['result_id'] for row in rows))
        for offset in range(0, len(result_ids), 500):
            batch = result_ids[offset:offset + 500]
            placeholders = ','.join('?' for _ in batch)
            for raw_row in self.session.connection.execute(
                'SELECT id, json_valid(raw_json) AS valid_json, '
                "CASE WHEN json_valid(raw_json) THEN json_extract(raw_json, '$.detail_metadata', '$.teacher_reviews') "
                f'ELSE raw_json END AS assessment_json FROM session_results WHERE id IN ({placeholders})', batch
            ):
                result_id = raw_row['id']
                try:
                    payload = json.loads(raw_row['assessment_json'] or '{}')
                    if raw_row['valid_json']:
                        metadata, reviews = payload
                    else:
                        metadata = payload.get('detail_metadata', {})
                        reviews = payload.get('teacher_reviews')
                    metadata_by_result[result_id] = metadata if isinstance(metadata, dict) else {}
                    teacher_reviews_by_result[result_id] = reviews if isinstance(reviews, dict) else {}
                except (TypeError, ValueError, AttributeError):
                    metadata_by_result[result_id] = {}
        columns = rows[0].keys() if rows else ()
        for raw_row in rows:
            row = dict(zip(columns, raw_row))
            detail = metadata_by_result.get(row["result_id"], {}).get(row["question_id"], {})
            row["assessment_state"] = {
                key: detail.get(key) for key in (
                    "need_review", "answer_is_blank_or_no_valid_work", "answer_discarded_by_smudge",
                    "step_assessments", "recognized_answer", "answer_only_correct",
                    "needs_human_review", "prompt_injection_detected", "clerical_slip",
                ) if key in detail
            } if isinstance(detail, dict) else {}
            teacher_reviews = teacher_reviews_by_result.get(row["result_id"], {})
            teacher_review = teacher_reviews.get(row["question_id"])
            if isinstance(teacher_review, dict):
                row["assessment_state"]["teacher_review"] = teacher_review
            result.append(_detail_row_with_secondary_errors(row) if include_diagnostics else row)
        return result

    def get_session_result_ids(self, session_id: int) -> list[int]:
        rows = self.session.connection.execute(
            "SELECT id FROM session_results WHERE session_id = ?",
            (int(session_id),),
        ).fetchall()
        return [int(row["id"]) for row in rows]

    def delete_result_details(self, result_ids: list[int]) -> int:
        normalized_ids = [int(value) for value in result_ids]
        if not normalized_ids:
            return 0
        placeholders = ",".join("?" for _ in normalized_ids)
        cursor = self.session.connection.execute(
            f"""
            DELETE FROM session_details
            WHERE result_id IN ({placeholders})
            """,
            normalized_ids,
        )
        return max(0, int(cursor.rowcount))

    def delete_session_results(self, session_id: int) -> int:
        cursor = self.session.connection.execute(
            "DELETE FROM session_results WHERE session_id = ?",
            (int(session_id),),
        )
        return max(0, int(cursor.rowcount))

    def replace_result_details_atomic(
        self,
        result_id: int,
        remove_question_ids: list[str],
        replacement_details: list[QuestionGradingDetail],
        *,
        needs_human_review: bool,
        raw_json: dict[str, Any],
        rubric: dict[str, Any] | None = None,
        scan_batch_id: str | None = None,
        require_complete: bool = True,
    ) -> None:
        _validate_new_ai_details(replacement_details, raw_json)
        owner = self.session.connection.execute(
            "SELECT session_id, student_id, raw_json FROM session_results WHERE id = ?",
            (result_id,),
        ).fetchone()
        if owner is None:
            raise ValueError(f"Unknown session result: {result_id}")

        locked_rows: list[Any] = []
        if scan_batch_id:
            locked_rows = self.session.connection.execute(
                """
                SELECT question_id, score_awarded, deduction_reason
                FROM teacher_score_locks
                WHERE session_id = ?
                  AND scan_batch_id = ?
                  AND student_id = ?
                ORDER BY id
                """,
                (
                    int(owner["session_id"]),
                    str(scan_batch_id),
                    int(owner["student_id"]),
                ),
            ).fetchall()
        catalog = QuestionIdCatalog.from_document(rubric) if locked_rows and rubric is not None else None

        def detail_identity(question_id: str) -> str:
            if catalog is None:
                return question_id
            return catalog.resolve_detail(question_id) or question_id

        lock_ids = {
            detail_identity(str(row["question_id"])): str(row["question_id"])
            for row in locked_rows
        }
        stored_lock_ids: dict[str, str] = {}
        if catalog is not None:
            # A lock uses the current question ID, while its detail and
            # teacher step evidence may still use a historical spelling.
            for row in self.session.connection.execute(
                "SELECT question_id FROM session_details WHERE result_id = ? ORDER BY id",
                (result_id,),
            ):
                question_id = str(row["question_id"])
                identity = detail_identity(question_id)
                if identity not in lock_ids:
                    continue
                if question_id == lock_ids[identity]:
                    stored_lock_ids[identity] = question_id
                else:
                    stored_lock_ids.setdefault(identity, question_id)
        locked_storage_ids = {**lock_ids, **stored_lock_ids}
        protected_question_ids = set(locked_storage_ids.values())
        question_ids = list(
            dict.fromkeys(
                str(value)
                for value in remove_question_ids
                if str(value) not in protected_question_ids
            )
        )
        if question_ids:
            placeholders = ",".join("?" for _ in question_ids)
            self.session.connection.execute(
                f"""
                DELETE FROM session_details
                WHERE result_id = ? AND question_id IN ({placeholders})
                """,
                (result_id, *question_ids),
            )
        replaced_question_ids = question_ids.copy()
        metadata = raw_json.get("detail_metadata")
        if isinstance(metadata, dict):
            metadata = dict(metadata)
            raw_json = {**raw_json, "detail_metadata": metadata}
        locked_replacement_ai_scores: dict[str, float] = {}
        additions = []
        for detail in replacement_details:
            question_id = str(detail.question_id)
            identity = detail_identity(question_id)
            stored_question_id = locked_storage_ids.get(identity)
            if stored_question_id is None:
                replaced_question_ids.append(question_id)
                additions.append((detail, detail_ai_score(detail)))
                continue
            ai_score = detail_ai_score(detail)
            if ai_score is None:
                continue
            locked_replacement_ai_scores[identity] = ai_score
            replaced_question_ids.append(question_id)
            if stored_question_id != question_id:
                replaced_question_ids.append(stored_question_id)
                if isinstance(metadata, dict) and question_id in metadata:
                    evidence = metadata.pop(question_id)
                    if isinstance(evidence, dict):
                        metadata[stored_question_id] = {**evidence, "question_id": stored_question_id}

        if additions:
            self._insert_details(result_id, additions)

        # Preserve existing locked details and materialize missing ones before
        # the completeness audit. Only a new AI score replaces the old one.
        for lock in locked_rows:
            identity = detail_identity(str(lock["question_id"]))
            question_id = locked_storage_ids[identity]
            score = float(lock["score_awarded"])
            reason = str(lock["deduction_reason"] or "教师人工批改已确认")
            ai_score = locked_replacement_ai_scores.get(identity)
            cursor = self.session.connection.execute(
                """
                UPDATE session_details
                SET score_awarded = ?,
                    deduction_reason = ?,
                    error_category = '教师已确认',
                    error_summary = 'teacher_score_locked',
                    ai_score_awarded = COALESCE(?, ai_score_awarded)
                WHERE result_id = ? AND question_id = ?
                """,
                (score, reason, ai_score, result_id, question_id),
            )
            if cursor.rowcount:
                continue
            locked_detail = QuestionGradingDetail(
                question_id=question_id,
                score_awarded=score,
                deduction_reason=reason,
                error_category="教师已确认",
                error_summary="teacher_score_locked",
                ai_score_awarded=ai_score,
            )
            self._insert_details(result_id, [(locked_detail, ai_score)])

        stored_details = [
            _detail_row_with_knowledge_ids(dict(row))
            for row in self.session.connection.execute(
                """
                SELECT
                    question_id, score_awarded, deduction_reason,
                    knowledge_ids, error_category, error_summary,
                    confidence_score, secondary_errors_json, ai_score_awarded
                FROM session_details
                WHERE result_id = ?
                ORDER BY id ASC
                """,
                (result_id,),
            ).fetchall()
        ]
        old_payload = safe_json_loads(owner["raw_json"])
        persisted_raw_json = merge_detail_metadata(old_payload, raw_json, replaced_question_ids)
        # 部分明细替换不重建合并给分；沿用结果里已有的组总分。
        if (
            isinstance(old_payload, dict)
            and "combined_scores" not in persisted_raw_json
            and isinstance(old_payload.get("combined_scores"), dict)
        ):
            persisted_raw_json["combined_scores"] = old_payload[
                "combined_scores"
            ]
        recalculated_score = sum(
            float(detail["score_awarded"]) for detail in stored_details
        ) + combined_scores_total(persisted_raw_json)
        known_ai_scores = [
            float(detail["ai_score_awarded"])
            for detail in stored_details
            if detail["ai_score_awarded"] is not None
        ]
        recalculated_ai_score = (
            float(sum(known_ai_scores)) if known_ai_scores else None
        )
        persisted_raw_json.pop("teacher_reviews", None)
        if isinstance(old_payload, dict) and isinstance(old_payload.get("teacher_reviews"), dict):
            persisted_raw_json["teacher_reviews"] = old_payload["teacher_reviews"]
        if scan_batch_id and locked_rows:
            persisted_raw_json["teacher_score_locks"] = {
                "scan_batch_id": str(scan_batch_id),
                "question_ids": [
                    str(row["question_id"]) for row in locked_rows
                ],
            }
        if rubric is not None:
            completeness = audit_grading_details(
                rubric,
                stored_details,
                combined_scores=(
                    persisted_raw_json.get("combined_scores")
                    if isinstance(persisted_raw_json, dict)
                    else None
                ),
            )
            if require_complete and completeness["status"] != "complete":
                raise ValueError(
                    "Atomic replacement must leave a complete grading result; "
                    f"got {completeness['status']}"
                )
            persisted_raw_json["grading_completeness"] = completeness
            needs_human_review = details_require_review(stored_details, persisted_raw_json)
        self.session.connection.execute(
            """
            UPDATE session_results
            SET student_score = ?, needs_human_review = ?, raw_json = ?,
                ai_student_score = ?
            WHERE id = ?
            """,
            (
                float(recalculated_score),
                1 if needs_human_review else 0,
                json.dumps(persisted_raw_json, ensure_ascii=False),
                recalculated_ai_score,
                result_id,
            ),
        )

    def record_result_retry_failure(
        self,
        result_id: int,
        attempt: dict[str, Any],
    ) -> None:
        row = self.session.connection.execute(
            "SELECT raw_json FROM session_results WHERE id = ?",
            (result_id,),
        ).fetchone()
        if row is None:
            return
        loaded = safe_json_loads(row["raw_json"])
        raw_json = loaded if isinstance(loaded, dict) else {}
        attempts = raw_json.get("grading_retry_attempts")
        if not isinstance(attempts, list):
            attempts = []
        attempts.append(dict(attempt))
        raw_json["grading_retry_attempts"] = attempts
        self.session.connection.execute(
            """
            UPDATE session_results
            SET needs_human_review = 1, raw_json = ?
            WHERE id = ?
            """,
            (json.dumps(raw_json, ensure_ascii=False), result_id),
        )

    def _insert_details(
        self,
        result_id: int,
        rows: Iterable[tuple[QuestionGradingDetail, float | None]],
    ) -> None:
        # A single prepared statement per paper, within the caller's transaction.
        self.session.connection.executemany(
            """
            INSERT INTO session_details (
                result_id, question_id, score_awarded, deduction_reason,
                knowledge_ids, error_category, error_summary,
                confidence_score, secondary_errors_json, ai_score_awarded
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    result_id,
                    detail.question_id,
                    detail.score_awarded,
                    detail.deduction_reason,
                    json.dumps(_detail_knowledge_ids(detail), ensure_ascii=False),
                    getattr(detail, "error_category", None),
                    getattr(detail, "error_summary", None),
                    getattr(detail, "confidence_score", None),
                    _serialize_secondary_errors(getattr(detail, "secondary_errors", [])),
                    ai_score,
                )
                for detail, ai_score in rows
            ),
        )

    def get_student_result_for_retry(
        self,
        session_id: int,
        student_id: int,
    ) -> dict[str, Any] | None:
        row = self.session.connection.execute(
            """
            SELECT
                id AS result_id, paper_id,
                total_score,
                student_score,
                needs_human_review,
                raw_json
            FROM session_results
            WHERE session_id = ? AND student_id = ?
            """,
            (int(session_id), int(student_id)),
        ).fetchone()
        if row is None:
            return None
        item = dict(row)
        item["needs_human_review"] = bool(item["needs_human_review"])
        loaded = safe_json_loads(item.get("raw_json"))
        item["raw_json"] = loaded if isinstance(loaded, dict) else {}
        item["details"] = self.get_result_details(int(item["result_id"]))
        return item


class ResultRepositoryGateway:
    """Open one repository session per result operation."""

    def __init__(
        self,
        sessions: RepositorySessionProvider,
        *,
        db_path: Path | None = None,
    ) -> None:
        self._sessions = sessions
        self._db_path = (
            Path(db_path)
            if db_path is not None
            else getattr(sessions, "database", None)
        )
        self._rubric_map_cache: dict[int, dict[str, dict[str, Any]]] = {}

    def _invalidate_rubric_maps(self, session_id: int) -> None:
        self._rubric_map_cache.pop(session_id, None)

    def save_session_result(
        self,
        session_id: int,
        student_id: int,
        paper_id: int,
        grading_result: GradingResult,
        *,
        scan_batch_id: str | None = None,
    ) -> int:
        with self._sessions.session() as session, ExitStack() as storage_lifecycle:
            with session.transaction(immediate=True):
                repository = ResultRepository(session)
                if repository.has_student_annotation_paths(session_id, student_id):
                    from backend.files.storage_ledger import track_storage_reference_update
                    storage_lifecycle.enter_context(track_storage_reference_update(self._sessions))
                return repository.save_session_result(
                    session_id,
                    student_id,
                    paper_id,
                    grading_result,
                    scan_batch_id=scan_batch_id,
                )

    def publish_session_result_if_current_assignment(
        self,
        session_id: int,
        student_id: int,
        paper_id: int,
        grading_result: GradingResult,
        *,
        scan_batch_id: str | None = None,
        expected_result_id: int | None = None,
    ) -> int | None:
        """Publish if the assignment and any expected prior result still match."""
        with self._sessions.session() as session, ExitStack() as storage_lifecycle:
            with session.transaction(immediate=True):
                repository = ResultRepository(session)
                if not repository.current_assignment_matches(
                    session_id,
                    student_id,
                    paper_id,
                ):
                    return None
                if expected_result_id is not None:
                    prior = session.connection.execute(
                        "SELECT id FROM session_results WHERE session_id=? AND student_id=?",
                        (session_id, student_id),
                    ).fetchone()
                    if (int(prior["id"]) if prior is not None else 0) != expected_result_id:
                        return None
                if repository.has_student_annotation_paths(session_id, student_id):
                    from backend.files.storage_ledger import track_storage_reference_update
                    storage_lifecycle.enter_context(track_storage_reference_update(self._sessions))
                result_id = repository.save_session_result(
                    session_id,
                    student_id,
                    paper_id,
                    grading_result,
                    scan_batch_id=scan_batch_id,
                )
                PaperRepository(session).update_exam_paper_status(
                    paper_id,
                    "graded",
                    None,
                )
                return result_id

    def has_exportable_results(self, session_id: int) -> bool:
        with self._sessions.session(read_only=True) as session:
            row = session.connection.execute(
                """SELECT EXISTS (
                       SELECT 1 FROM session_results r
                       JOIN students s ON s.id = r.student_id
                       JOIN exam_papers p ON p.id = r.paper_id
                       WHERE r.session_id = ?
                   ) OR EXISTS (SELECT 1 FROM teacher_score_locks WHERE session_id = ?)""",
                (session_id, session_id),
            ).fetchone()
        return bool(row[0])

    def get_session_results(self, session_id: int, *, include_raw_json: bool = True) -> list[dict[str, Any]]:
        with self._sessions.session(read_only=True) as session:
            return ResultRepository(session).get_session_results(session_id, include_raw_json=include_raw_json)

    def get_session_classes(self, session_id: int) -> list[str]:
        return cached_grading_read(
            self._sessions, ("classes", int(session_id)), lambda: self._read_session_classes(session_id),
        )

    def _read_session_classes(self, session_id: int) -> list[str]:
        with self._sessions.session(read_only=True) as session:
            rows = session.connection.execute(
                """
                SELECT DISTINCT COALESCE(NULLIF(s.class_name, ''), '未分班') AS class_name
                FROM session_results sr
                JOIN students s ON s.id = sr.student_id
                JOIN exam_papers ep ON ep.id = sr.paper_id
                WHERE sr.session_id = ?
                ORDER BY class_name
                """,
                (int(session_id),),
            )
            return [row["class_name"] for row in rows]

    def get_scan_result_assignments(self, session_id: int) -> list[dict[str, Any]]:
        return cached_grading_read(
            self._sessions, ("scan-assignments", int(session_id)),
            lambda: self._read_scan_result_assignments(session_id),
        )

    def _read_scan_result_assignments(self, session_id: int) -> list[dict[str, Any]]:
        with self._sessions.session(read_only=True) as session:
            rows = session.connection.execute(
                """
                SELECT r.id AS result_id, r.student_id, p.front_image, p.back_image,
                       CASE WHEN json_valid(r.raw_json) THEN
                           json_extract(r.raw_json, '$.assistant_task_id') END AS assistant_task_id,
                       CASE WHEN json_valid(r.raw_json) THEN
                           json_extract(r.raw_json, '$.assistant_scan_batch_id') END AS assistant_scan_batch_id,
                       EXISTS (SELECT 1 FROM session_details d WHERE d.result_id = r.id) AS has_scores
                FROM session_results r
                LEFT JOIN exam_papers p ON p.id = r.paper_id AND p.session_id = r.session_id
                    AND p.student_id = r.student_id AND p.match_status = 'matched' AND p.processing_status = 'graded'
                WHERE r.session_id = ?
                """,
                (session_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_result_details(self, result_id: int) -> list[dict[str, Any]]:
        with self._sessions.session(read_only=True) as session:
            return ResultRepository(session).get_result_details(result_id)

    def get_session_analysis_source(
        self,
        session_id: int,
        class_name: str | None = None,
        *,
        select_ids: Callable[[Iterable[str]], list[str] | None] | None = None,
        scores_only: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
        with self._sessions.session(read_only=True) as session:
            with session.transaction():
                return ResultRepository(session).get_session_analysis_source(
                    session_id,
                    class_name,
                    select_ids=select_ids,
                    scores_only=scores_only,
                )

    def get_result_context(
        self,
        result_id: int,
    ) -> dict[str, Any] | None:
        with self._sessions.session(read_only=True) as session:
            return ResultRepository(session).get_result_context(result_id)

    def get_session_completeness_source(
        self,
        session_id: int,
        *,
        candidates_only: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
        with self._sessions.session(read_only=True) as session:
            return ResultRepository(
                session
            ).get_session_completeness_source(
                session_id, candidates_only=candidates_only
            )

    def get_session_combined_scores(
        self,
        session_id: int,
    ) -> dict[int, dict[str, dict[str, Any]]]:
        with self._sessions.session(read_only=True) as session:
            return ResultRepository(session).get_session_combined_scores(
                session_id
            )

    def get_graded_exam_participation(self, *, student_ids: list[str] | tuple[str, ...]) -> list[dict[str, Any]]:
        with self._sessions.session(read_only=True) as session:
            return ResultRepository(session).get_graded_exam_participation(
                student_ids=[int(value) for value in student_ids])

    def get_active_assessment_rows(
        self,
        *,
        student_ids: list[int],
        session_ids: list[int],
        include_diagnostics: bool = True,
        include_assessment_state: bool = True,
        question_ids: tuple[str, ...] | None = None,
    ) -> list[dict[str, Any]]:
        with self._sessions.session(read_only=True) as session:
            return ResultRepository(session).get_active_assessment_rows(
                student_ids=student_ids,
                session_ids=session_ids,
                include_diagnostics=include_diagnostics,
                include_assessment_state=include_assessment_state,
                question_ids=question_ids,
            )

    def replace_result_details_atomic(
        self,
        result_id: int,
        remove_question_ids: list[str],
        replacement_details: list[QuestionGradingDetail],
        *,
        student_score: float,
        needs_human_review: bool,
        raw_json: dict[str, Any],
        rubric: dict[str, Any] | None = None,
        scan_batch_id: str | None = None,
        expected_assignment: tuple[int, int, int] | None = None,
        require_complete: bool = True,
    ) -> bool:
        del student_score
        with self._sessions.session() as session:
            with session.transaction(immediate=True):
                repository = ResultRepository(session)
                if expected_assignment is not None:
                    session_id, student_id, paper_id = expected_assignment
                    if not repository.current_assignment_matches(session_id, student_id, paper_id):
                        return False
                repository.replace_result_details_atomic(
                    result_id,
                    remove_question_ids,
                    replacement_details,
                    needs_human_review=needs_human_review,
                    raw_json=raw_json,
                    rubric=rubric,
                    scan_batch_id=scan_batch_id,
                    require_complete=require_complete,
                )
                if expected_assignment is not None:
                    PaperRepository(session).update_exam_paper_status(paper_id, "graded")
                return True

    def record_result_retry_failure(
        self,
        result_id: int,
        attempt: dict[str, Any],
    ) -> None:
        with self._sessions.session() as session:
            with session.transaction():
                ResultRepository(session).record_result_retry_failure(
                    result_id,
                    attempt,
                )

    def get_student_result_for_retry(
        self,
        session_id: int,
        student_id: int,
    ) -> dict[str, Any] | None:
        with self._sessions.session(read_only=True) as session:
            return ResultRepository(session).get_student_result_for_retry(
                session_id,
                student_id,
            )

    def list_incomplete_results(
        self, session_id: int, *, rubric: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if rubric is not None:
            return self._incomplete_results(session_id, rubric)
        current = self._load_session_rubric(session_id)
        return cached_grading_read(
            self._sessions, ("incomplete", int(session_id), cache_values(current)),
            lambda: self._incomplete_results(session_id, current),
        )

    def _incomplete_results(
        self, session_id: int, rubric: dict[str, Any],
    ) -> list[dict[str, Any]]:
        result_rows, details_by_result = self.get_session_completeness_source(
            session_id, candidates_only=True
        )
        if not result_rows:
            return []

        items: list[dict[str, Any]] = []
        completeness_checker = GradingCompletenessChecker(rubric)
        for row in result_rows:
            parsed_raw_json = safe_json_loads(row["raw_json"])
            completeness = completeness_checker.resolve(
                parsed_raw_json,
                details=details_by_result.get(int(row["result_id"]), []),
            )
            if not isinstance(completeness, dict):
                continue
            if completeness.get("status") not in {"incomplete", "invalid"}:
                continue
            retry_attempts = _grading_retry_attempts(parsed_raw_json)
            items.append(
                {
                    "result_id": int(row["result_id"]),
                    "student_id": int(row["student_id"]),
                    "paper_id": int(row["paper_id"]),
                    "student_code": row["student_code"],
                    "student_name": row["student_name"],
                    "class_name": row["class_name"],
                    "ocr_name": row["ocr_name"],
                    "front_image": row["front_image"],
                    "back_image": row["back_image"],
                    "match_status": row["match_status"],
                    "processing_status": row["processing_status"],
                    "status": completeness["status"],
                    "missing_question_ids": list(completeness.get("missing_question_ids", [])),
                    "affected_major_question_ids": list(completeness.get("affected_major_question_ids", [])),
                    "last_failure_reason": _last_incomplete_failure_reason(
                        parsed_raw_json,
                        fallback_error=row["error_message"],
                        completeness_status=str(completeness.get("status") or ""),
                    ),
                    "retry_attempt_count": len(retry_attempts),
                }
            )
        return items

    def get_active_assessment_links(
        self, *, student_ids: list[int], session_ids: list[int], question_ids: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        """Read the first visible detail per student and question for graph links."""
        from backend.score_import.evidence import attach_import_diagnoses

        if not student_ids or not session_ids or not question_ids:
            return []
        # The graph keeps the first row ordered by detail id. Select that id
        # before fetching the reason. Teacher locks affect scores only.
        with self._sessions.session(read_only=True) as session:
            rows = session.connection.execute(
                """
                SELECT hit.session_id, hit.student_id, hit.question_id,
                       hit.detail_id, d.result_id, d.deduction_reason
                FROM (
                    SELECT r.session_id, r.student_id, sd.question_id, MIN(sd.id) AS detail_id
                    FROM session_results r
                    JOIN session_details sd ON sd.result_id = r.id
                    JOIN grading_sessions g ON g.id = r.session_id
                    JOIN students s ON s.id = r.student_id
                    JOIN exam_papers p ON p.id = r.paper_id
                    WHERE COALESCE(g.is_deleted, 0) = 0
                      AND r.session_id IN (SELECT value FROM json_each(?))
                      AND r.student_id IN (SELECT value FROM json_each(?))
                      AND sd.question_id IN (SELECT value FROM json_each(?))
                    GROUP BY r.session_id, r.student_id, sd.question_id
                ) AS hit
                JOIN session_details d ON d.id = hit.detail_id
                ORDER BY hit.session_id, hit.student_id, hit.detail_id
                """,
                (json.dumps(session_ids), json.dumps(student_ids), json.dumps(question_ids)),
            )
            details = [dict(row) for row in rows]
        # Imported cards also supply links for questions with no score row.
        enriched = attach_import_diagnoses(
            self._db_path, details, session_ids=session_ids, student_ids=student_ids,
            session_factory=self._sessions,
        )
        return [row for row in enriched if row["question_id"] in question_ids]

    def get_active_assessment_evidence(
        self,
        *,
        student_ids: list[str] | tuple[str, ...] = (),
        session_ids: list[int] | tuple[int, ...] = (),
        include_diagnostics: bool = True,
        include_assessment_state: bool = True,
        question_ids: tuple[str, ...] | None = None,
        usable_imports_only: bool = False,
    ) -> list[dict[str, Any]]:
        normalized_students = [int(value) for value in student_ids]
        normalized_sessions = [int(value) for value in session_ids]
        rows = self.get_active_assessment_rows(
            student_ids=normalized_students,
            session_ids=normalized_sessions,
            question_ids=question_ids,
            include_diagnostics=include_diagnostics,
            include_assessment_state=include_assessment_state,
        )
        scores = {sid: self._load_rubric_maps_for_session(sid)["score"]
                  for sid in dict.fromkeys(int(row["session_id"]) for row in rows)}
        for row in rows:
            full_score = scores[int(row["session_id"])].get(str(row["question_id"]))
            awarded = _safe_float(row.get("score_awarded"), 0.0)
            maximum = full_score if full_score is not None else 0.0
            row["full_score"] = maximum
            if include_diagnostics:
                row["max_score"] = maximum
                row["score_rate"] = round(awarded / maximum * 100, 2) if maximum else 0.0
                row["is_deducted"] = _is_deducted(awarded, full_score, str(row.get("deduction_reason") or ""))
                row["deduction_amount"] = max(0.0, round(maximum - awarded, 2))
        from backend.score_import.evidence import attach_import_diagnoses
        rows = attach_import_diagnoses(self._db_path, rows, session_ids=normalized_sessions,
                                       student_ids=normalized_students, usable_only=usable_imports_only,
                                       session_factory=self._sessions)
        if question_ids is None:
            return rows
        return [row for row in rows if row["question_id"] in question_ids]

    def _load_rubric_maps_for_session(self, session_id: int, *,
                                      rubric: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
        if rubric is None and session_id in self._rubric_map_cache:
            return self._rubric_map_cache[session_id]

        if rubric is None:
            rubric = self._read_session_rubric(session_id)
            if rubric is None:
                self._rubric_map_cache[session_id] = {"score": {}}
                return self._rubric_map_cache[session_id]
        return {"score": rubric_score_map(rubric)}

    def _load_session_rubric(self, session_id: int) -> dict[str, Any]:
        return self._read_session_rubric(session_id) or {}

    def _read_session_rubric(self, session_id: int) -> dict[str, Any] | None:
        session = self._get_grading_session_row(session_id)
        raw_rubric_path = str((session or {}).get("rubric_path") or "").strip()
        if not raw_rubric_path:
            return None
        rubric_path = self._resolve_stored_file_path(raw_rubric_path)
        if not rubric_path.exists():
            raise RubricUnreadableError(f"评分依据文件不存在: {rubric_path.name}")
        try:
            rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RubricUnreadableError(f"评分依据文件无法读取: {rubric_path.name}") from exc
        return rubric if isinstance(rubric, dict) else {}

    def _get_grading_session_row(self, session_id: int) -> dict[str, Any] | None:
        from backend.repositories.sessions import SessionRepositoryGateway

        return SessionRepositoryGateway(self._sessions).get_grading_session(session_id)

    def _resolve_stored_file_path(self, path_value: object) -> Path:
        db_path = self._db_path
        data_root = (
            db_path.parent.parent
            if db_path is not None and db_path.parent.name == "databases"
            else None
        )
        return resolve_stored_file_path(path_value, data_root=data_root)


def _detail_knowledge_ids(detail: Any) -> list[str]:
    raw_values = getattr(detail, "knowledge_ids", None)
    values: list[Any] = []
    if isinstance(raw_values, list):
        values.extend(raw_values)
    elif isinstance(raw_values, tuple):
        values.extend(raw_values)
    elif isinstance(raw_values, str) and raw_values.strip():
        parsed = safe_json_loads(raw_values)
        if isinstance(parsed, list):
            values.extend(parsed)
        else:
            values.extend(raw_values.replace("|", ",").split(","))
    normalized: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in normalized:
            normalized.append(text)
    if normalized:
        return normalized
    fallback = str(getattr(detail, "knowledge_id", None) or "").strip()
    return [fallback] if fallback else ["UNKNOWN"]


def _serialize_secondary_errors(errors: Any) -> str:
    payload: list[dict[str, str]] = []
    for raw_error in errors if isinstance(errors, (list, tuple)) else []:
        if isinstance(raw_error, dict):
            category = str(raw_error.get("category") or "").strip()
            summary = str(raw_error.get("summary") or "").strip()
            evidence = str(raw_error.get("evidence") or "").strip()
        else:
            category = str(getattr(raw_error, "category", "") or "").strip()
            summary = str(getattr(raw_error, "summary", "") or "").strip()
            evidence = str(getattr(raw_error, "evidence", "") or "").strip()
        if not category or not summary:
            continue
        payload.append(
            {"category": category, "summary": summary, "evidence": evidence}
        )
        if len(payload) == 2:
            break
    return json.dumps(payload, ensure_ascii=False) if payload else "[]"


def _parse_secondary_errors(raw: Any) -> list[dict[str, str]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            return []
    if not isinstance(raw, list):
        return []
    result: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        category = str(item.get("category") or "").strip()
        summary = str(item.get("summary") or "").strip()
        evidence = str(item.get("evidence") or "").strip()
        if not category or not summary:
            continue
        result.append(
            {"category": category, "summary": summary, "evidence": evidence}
        )
        if len(result) == 2:
            break
    return result


def _detail_row_with_secondary_errors(
    row: dict[str, Any],
) -> dict[str, Any]:
    _detail_row_with_knowledge_ids(row)
    row["secondary_errors"] = _parse_secondary_errors(
        row.get("secondary_errors_json")
    )
    return row


def _detail_row_with_knowledge_ids(
    row: dict[str, Any],
) -> dict[str, Any]:
    knowledge_ids = _knowledge_ids_from_row(row)
    row["knowledge_ids"] = knowledge_ids
    row["knowledge_id"] = knowledge_ids[0]
    return row


def _knowledge_ids_from_row(row: dict[str, Any]) -> list[str]:
    raw_values = row.get("knowledge_ids")
    if isinstance(raw_values, str):
        parsed = safe_json_loads(raw_values)
        raw_values = parsed if isinstance(parsed, list) else []
    normalized: list[str] = []
    for value in raw_values if isinstance(raw_values, (list, tuple)) else []:
        text = str(value or "").strip()
        if text and text not in normalized:
            normalized.append(text)
    if normalized:
        return normalized
    fallback = str(row.get("knowledge_id") or "").strip()
    return [fallback] if fallback else ["UNKNOWN"]


def _grading_retry_attempts(raw_json: Any) -> list[dict[str, Any]]:
    parsed = safe_json_loads(raw_json)
    attempts = parsed.get("grading_retry_attempts") if isinstance(parsed, dict) else None
    if not isinstance(attempts, list):
        return []
    return [dict(item) for item in attempts if isinstance(item, dict)]


def _last_incomplete_failure_reason(raw_json: Any, *, fallback_error: Any, completeness_status: str) -> str:
    raw_reason = ""
    attempts = _grading_retry_attempts(raw_json)
    if attempts:
        latest = attempts[-1]
        for key in ("error", "message", "reason"):
            value = str(latest.get(key) or "").strip()
            if value:
                raw_reason = value
                break

    parsed = safe_json_loads(raw_json)
    if not raw_reason and isinstance(parsed, dict):
        legacy = parsed.get("hybrid_batch_fallback")
        if isinstance(legacy, dict):
            items = legacy.get("items") if isinstance(legacy.get("items"), list) else []
            reasons = _unique_text_list(
                [
                    item.get("reason")
                    for item in items
                    if isinstance(item, dict)
                ]
            )
            if reasons:
                raw_reason = "；".join(reasons)

    if not raw_reason:
        raw_reason = str(fallback_error or "").strip()
    safe_reason = sanitize_incomplete_failure_summary(raw_reason)
    if safe_reason:
        return safe_reason
    if completeness_status == "invalid":
        return "批改结果存在异常题目或分值，建议补跑受影响大题"
    return "批改结果缺少部分小题，建议补跑受影响大题"


def _unique_text_list(values: Any) -> list[str]:
    if isinstance(values, (str, bytes)):
        values = [values]
    elif not isinstance(values, list):
        try:
            values = list(values)
        except TypeError:
            values = [values]
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _is_real_deduction_reason(reason: str) -> bool:
    text = str(reason or "").strip().lower()
    if not text:
        return False
    positive_markers = {
        "正确",
        "全对",
        "无扣分",
        "未扣分",
        "答案正确",
        "过程正确",
        "ok",
        "right",
        "correct",
        "none",
        "null",
        "无",
    }
    return text not in positive_markers


def _is_deducted(score_awarded: float, full_score: float | None, reason: str) -> bool:
    if full_score is not None and full_score > 0:
        return score_awarded < full_score - 0.01
    return _is_real_deduction_reason(reason)
