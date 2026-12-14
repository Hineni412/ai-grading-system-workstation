from __future__ import annotations

import hashlib
import json
import math
import pickle
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field, fields
from operator import attrgetter
from pathlib import Path
from typing import Any, TypeVar

from backend.grading_workflow import teacher_lock_scale_changed
from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories
from backend.repositories.results import RubricUnreadableError
from backend.repositories.review import REVIEW_CONFIRMED_REASON, ReviewAdjustmentOwnershipError
from backend.review.rubric import ReviewRubricConfigError
from backend.scan_grading.grading_completeness import (
    combined_scoring_groups,
    is_objective_detail,
    review_confidence_threshold,
)
from path_manager import resolve_stored_file_path
from integration.data_generation import grading_read_token, resolved_file_state
from integration.result_cache import (
    ResultCache,
    cache_values,
    get_or_compute_versioned,
)
from backend.question_id_contract import (
    QuestionIdCatalog,
    QuestionIdContractError,
    canonical_parent_id,
    canonicalize_question_document,
    question_id_coordinates,
    resolve_known_question_id,
)

_REVIEW_VIEWS = ResultCache(24, max_bytes=64 * 1024 * 1024)
_View = TypeVar("_View")

# GET routes pass the immutable JSON from current_manual_snapshot. Internal
# callers can still provide an editable context; writes always use a dict.
ManualReadContext = dict[str, Any] | bytes | None

REVIEW_CONFIRMED_CATEGORY = "已复核"
REVIEW_CONFIRMED_SUMMARY = "manual_review_confirmed"
AI_RESULT_CONFLICT_REASON = "同一题存在多份 AI 评分结果，请人工确认。"
AI_RESULT_CONFLICT_CATEGORY = "AI 评分结果冲突"
AI_RESULT_CONFLICT_SUMMARY = "duplicate_ai_results_for_scoring_item"
AI_RESULT_INCOMPLETE_CATEGORY = "AI 结果未通过校验"
AI_RESULT_INCOMPLETE_SUMMARY = "ai_result_incomplete"


def _materialize_context(context: ManualReadContext) -> dict[str, Any] | None:
    return json.loads(context) if isinstance(context, bytes) else context


class ReviewDetailNotFoundError(LookupError):
    def __init__(
        self,
        *,
        session_id: int,
        question_id: str,
        result_id: int,
        detail_id: int,
    ) -> None:
        self.session_id = int(session_id)
        self.question_id = str(question_id)
        self.result_id = int(result_id)
        self.detail_id = int(detail_id)
        super().__init__(
            "Review detail not found for the requested session, result, and question."
        )


class ReviewValidationError(ValueError):
    """Raised when a review confirmation request is unsafe to apply."""


class ReviewRevisionConflictError(RuntimeError):
    """Raised when another browser has already changed a teacher score."""


@dataclass(frozen=True, slots=True)
class ReviewItem:
    review_item_id: str
    revision: int
    session_id: int
    student_id: int
    result_id: int | None
    detail_id: int | None
    question_id: str
    student_code: str | None
    student_name: str
    class_name: str | None
    score_awarded: float | None
    max_score: float
    deduction_reason: str | None
    error_category: str | None
    error_summary: str | None
    confidence_score: float | None
    needs_review: bool
    score_status: str
    score_source: str
    teacher_locked: bool
    candidate_scores: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    question_type: str | None = None

    def __reduce__(self):
        # Keep mutable evidence isolated in the process-local cache without
        # walking the frozen dataclass field definitions once per score.
        return type(self), _item_values(self)


_item_values = attrgetter(*(column.name for column in fields(ReviewItem)))


@dataclass(frozen=True, slots=True)
class ReviewQuestion:
    question_id: str
    total_count: int
    needs_review_count: int
    ungraded_count: int
    failed_count: int
    ai_ready_count: int
    teacher_confirmed_count: int
    max_score: float
    question_type: str | None


@dataclass(frozen=True, slots=True)
class _ScoredCounts:
    totals: Counter[str]
    pending: Counter[str]
    pending_detail_ids: set[int]


@dataclass(frozen=True, slots=True)
class ReviewConfirmationInput:
    result_id: int | None
    detail_id: int | None
    score_awarded: float
    review_item_id: str | None = None
    expected_revision: int = 0
    student_id: int | None = None
    deduction_reason: str | None = None
    error_category: str | None = None
    error_summary: str | None = None
    step_scores: list[dict[str, Any]] | None = None


@dataclass(frozen=True, slots=True)
class ReviewConfirmationResult:
    updated_details: int
    updated_results: int


class ReviewApplicationService:
    def __init__(
        self,
        db: GradingRepositoryAccess,
        manual_review_service: Any | None = None,
    ) -> None:
        self.db = as_grading_repositories(db)
        self.manual_review_service = manual_review_service

    def list_items(
        self,
        session_id: int,
        session: dict[str, Any],
        *,
        requested_question_id: str | None = None,
        requested_student_id: int | None = None,
        needs_review_only: bool = False,
        scope: str | None = None,
        manual_context: ManualReadContext = None,
        include_evidence: bool = True,
        cache_items: bool = True,
    ) -> list[ReviewItem]:
        def load_items() -> list[ReviewItem]:
            return self._list_items_uncached(
                int(session_id),
                session,
                requested_question_id=requested_question_id,
                requested_student_id=requested_student_id,
                needs_review_only=needs_review_only,
                scope=scope,
                manual_context=_materialize_context(manual_context),
                include_evidence=include_evidence,
            )

        if requested_student_id is not None or not cache_items:
            return load_items()
        return self.cached_view(
            session_id, session, manual_context=manual_context,
            view=("items", requested_question_id, needs_review_only, scope, include_evidence),
            compute=load_items,
        )

    def _view_key(
        self, session_id: int, session: dict[str, Any], view: tuple, manual_context: ManualReadContext,
    ) -> tuple:
        # A batch can contain thousands of papers. Keep a fingerprint including
        # manual edits rather than storing another roster with every view.
        context = None
        if manual_context is not None:
            encoded = (manual_context if isinstance(manual_context, bytes)
                       else pickle.dumps(manual_context, pickle.HIGHEST_PROTOCOL))
            context = hashlib.sha256(encoded).digest()
        return view, str(self.db.db_path), int(session_id), cache_values(session), context

    def cached_view(
        self,
        session_id: int,
        session: dict[str, Any],
        *,
        view: tuple,
        compute: Callable[[], _View],
        manual_context: ManualReadContext = None,
    ) -> _View:
        """Use the same invalidation and memory budget for ledger views and their summaries."""
        return get_or_compute_versioned(
            _REVIEW_VIEWS,
            self._view_key(session_id, session, view, manual_context),
            lambda: self._list_items_token(session),
            compute,
        )

    def _list_items_token(self, session: dict[str, Any]) -> tuple | None:
        """Version/file inputs for list_items; None disables the cache."""
        grading = grading_read_token(self.db)
        if grading is None:
            return None
        # Review scores and combined groups both come from this rubric.
        rubric_value = session.get("rubric_path")
        rubric_state = (
            resolved_file_state(
                resolve_stored_file_path(
                    rubric_value, data_root=_data_root(self.db)
                )
            )
            if str(rubric_value or "").strip()
            else ("rubric", "unset")
        )
        return (grading, rubric_state)

    def _list_items_uncached(
        self,
        session_id: int,
        session: dict[str, Any],
        *,
        requested_question_id: str | None = None,
        requested_student_id: int | None = None,
        needs_review_only: bool = False,
        scope: str | None = None,
        manual_context: dict[str, Any] | None = None,
        include_evidence: bool = True,
    ) -> list[ReviewItem]:
        normalized_scope = str(scope or "").strip()
        if normalized_scope not in {"", "teacher_pending", "ungraded", "ai_review", "teacher_final", "all"}:
            raise ReviewValidationError("Unsupported review scope.")
        rubric = _load_review_rubric(session, self.db)
        score_map, question_catalog, current_id_by_resolved, question_type_by_id = _load_scoring_item_map(rubric)
        combined_groups = combined_scoring_groups(rubric)

        def matches_question(stored_id: str) -> bool:
            return _current_scoring_item_id(
                stored_id, score_map, question_catalog, current_id_by_resolved,
            ) == requested_question_id

        select_frozen = (manual_context is not None and requested_question_id is not None
                         and requested_student_id is None and not combined_groups)
        raw_rows = self.db.reviews.get_session_review_rows(
            int(session_id), include_evidence=include_evidence, student_id=requested_student_id,
            # Combined grades need all the member rows on a paper.
            question_id=requested_question_id if manual_context is None and not combined_groups else None,
            matches_question=matches_question if select_frozen else None,
        )
        locks = self.db.reviews.list_teacher_score_locks(
            session_id, str(manual_context.get("scan_batch_id") or "").strip(), student_id=requested_student_id,
        ) if manual_context is not None else []
        group_items = []
        requested_member = None
        if combined_groups and score_map:
            resolve_member = _review_group_resolver(rubric, question_catalog)
            group_items = _combined_review_items(
                session_id, raw_rows, combined_groups, resolve_member, manual_context, locks,
            )
            requested_member = resolve_member(requested_question_id)
        grouped_members = {
            (item.student_id, member)
            for item in group_items for member in item.metadata["combined_group_members"]
        }
        if manual_context is not None:
            items = self._list_unified_items(
                int(session_id),
                score_map,
                raw_rows,
                manual_context,
                question_catalog,
                current_id_by_resolved,
                question_type_by_id,
                grouped_members,
                locks,
                requested_question_id=requested_question_id,
                requested_student_id=requested_student_id,
                include_evidence=include_evidence,
                ai_review_only=not include_evidence and normalized_scope == "ai_review",
                teacher_pending_only=not include_evidence and normalized_scope == "teacher_pending",
            )
        else:
            items = [
                item
                for row in raw_rows
                if requested_question_id is None
                or str(row.get("question_id") or "").strip() == requested_question_id
                if (
                    item := self._review_item_from_ai_row(
                        int(session_id),
                        score_map,
                        row,
                        question_type_by_id,
                        include_evidence=include_evidence,
                    )
                )
                is not None
            ]

        items.extend(group_items)
        filtered_items = [
            item
            for item in items
            if (
                requested_question_id is None
                or item.question_id == requested_question_id
                or requested_member
                in (item.metadata.get("combined_group_members") or ())
            )
            and _item_matches_scope(
                item,
                normalized_scope,
                needs_review_only,
            )
        ]
        sort_keys = {qid: _question_sort_key(qid) for qid in {item.question_id for item in filtered_items}}
        return sorted(
            filtered_items,
            key=lambda item: (
                sort_keys[item.question_id],
                item.class_name or "",
                item.student_code or "",
                item.student_name,
                item.review_item_id,
            ),
        )

    def _review_item_from_ai_row(
        self,
        session_id: int,
        score_map: dict[str, float],
        row: dict[str, Any],
        question_type_by_id: dict[str, str | None],
        *,
        include_evidence: bool = True,
    ) -> ReviewItem | None:
        question_id = str(row.get("question_id") or "").strip()
        if not question_id:
            return None
        raw_json = (
            row.get("raw_json")
            if isinstance(row.get("raw_json"), dict)
            else {}
        )
        if include_evidence:
            metadata = _detail_metadata_for_qid(raw_json, question_id)
        else:
            # Counts and write validation need flags, not every student's proof.
            metadata = _compact_review_metadata(raw_json, question_id)
        ai_score = row.get("ai_score_awarded")
        if ai_score is not None:
            metadata["ai_score_awarded"] = float(ai_score)
        candidate_scores = (
            metadata.get("candidate_scores")
            if isinstance(metadata, dict)
            else []
        )
        confidence = _clean_confidence(row.get("confidence_score"))
        needs_review = _row_needs_ai_review(row, question_type_by_id.get(question_id), metadata)
        detail_id = int(row.get("detail_id") or 0)
        student_id = int(row.get("student_id") or 0)
        if detail_id <= 0 or student_id <= 0:
            return None
        return ReviewItem(
            review_item_id=f"legacy:{detail_id}",
            revision=0,
            session_id=session_id,
            student_id=student_id,
            result_id=int(row.get("result_id") or 0),
            detail_id=detail_id,
            question_id=question_id,
            student_code=_clean_optional_text(row.get("student_code")),
            student_name=str(
                row.get("student_name") or row.get("ocr_name") or ""
            ),
            class_name=_clean_optional_text(row.get("class_name")),
            score_awarded=float(row.get("score_awarded") or 0),
            max_score=float(score_map.get(question_id) or 0),
            deduction_reason=_clean_optional_text(row.get("deduction_reason")),
            error_category=_clean_optional_text(row.get("error_category")),
            error_summary=_clean_optional_text(row.get("error_summary")),
            confidence_score=confidence,
            needs_review=needs_review,
            score_status="ai_review" if needs_review else "ai_ready",
            score_source="ai",
            teacher_locked=False,
            candidate_scores=(
                candidate_scores
                if isinstance(candidate_scores, list)
                else []
            ),
            metadata=metadata,
            question_type=question_type_by_id.get(question_id),
        )

    def _list_unified_items(
        self,
        session_id: int,
        score_map: dict[str, float],
        raw_rows: list[dict[str, Any]],
        manual_context: dict[str, Any],
        question_catalog: QuestionIdCatalog | None,
        current_id_by_resolved: dict[str, str],
        question_type_by_id: dict[str, str | None],
        grouped_members: set[tuple[int, str]],
        locks: list[dict[str, Any]],
        *,
        requested_question_id: str | None = None,
        requested_student_id: int | None = None,
        include_evidence: bool = True,
        ai_review_only: bool = False,
        teacher_pending_only: bool = False,
    ) -> list[ReviewItem]:
        scan_batch_id = str(manual_context.get("scan_batch_id") or "").strip()
        papers = [
            item
            for item in manual_context.get("papers", [])
            if isinstance(item, dict) and item.get("student_id") is not None
            and (requested_student_id is None or int(item["student_id"]) == requested_student_id)
        ]
        lock_by_key = {
            (int(item["student_id"]), str(item["question_id"])): item
            for item in locks
        }
        ai_rows_by_key: dict[
            tuple[int, str],
            list[dict[str, Any]],
        ] = {}
        current_ids: dict[str, str | None] = {}
        for row in raw_rows:
            student_id = int(row.get("student_id") or 0)
            stored_id = str(row.get("question_id") or "").strip()
            if stored_id not in current_ids:
                current_ids[stored_id] = _current_scoring_item_id(
                    stored_id, score_map, question_catalog, current_id_by_resolved,
                )
            current_question_id = current_ids[stored_id]
            if requested_question_id is not None and current_question_id != requested_question_id:
                continue
            if student_id > 0 and current_question_id is not None:
                ai_rows_by_key.setdefault(
                    (student_id, current_question_id),
                    [],
                ).append(row)
        students = {
            int(item["id"]): item
            for item in self.db.students.list_students()
            if item.get("id") is not None
        }
        regions = [
            dict(item)
            for item in self.db.templates.list_answer_regions(session_id)
        ]
        selected_scores = {
            qid: score for qid, score in score_map.items()
            if requested_question_id is None or qid == requested_question_id
        }
        needs_completeness_check = not ai_review_only and any(
            (int(paper["student_id"]), qid) not in ai_rows_by_key
            and (int(paper["student_id"]), qid) not in lock_by_key
            and (int(paper["student_id"]), qid) not in grouped_members
            for paper in papers for qid in selected_scores
        )
        incomplete_keys = self._incomplete_scoring_keys(
            session_id, score_map, question_catalog, current_id_by_resolved,
        ) if needs_completeness_check else set()

        source_regions = {
            qid: _source_region_id(regions, qid) for qid in selected_scores
        }
        pending_only = ai_review_only or teacher_pending_only
        items: list[ReviewItem] = []
        for paper in papers:
            student_id = int(paper["student_id"])
            student = students.get(student_id, {})
            for question_id, max_score in selected_scores.items():
                if (student_id, question_id) in grouped_members:
                    continue
                matching_rows = ai_rows_by_key.get(
                    (student_id, question_id),
                    [],
                )
                ai_result_conflict = len(matching_rows) > 1
                row = matching_rows[0] if len(matching_rows) == 1 else None
                lock = lock_by_key.get((student_id, question_id))
                lock_scale_changed = bool(lock and teacher_lock_scale_changed(lock, score_map))
                if ai_review_only and (row is None or lock is not None):
                    continue
                if teacher_pending_only and lock is not None and not lock_scale_changed:
                    continue
                if pending_only and lock is None and row is not None and int(row.get("detail_id") or 0) > 0:
                    stored_id = str(row.get("question_id") or "").strip()
                    flags = _compact_review_metadata(row.get("raw_json"), stored_id)
                    if not _row_needs_ai_review(row, question_type_by_id.get(stored_id), flags):
                        continue
                ai_item = (
                    self._review_item_from_ai_row(
                        session_id,
                        score_map,
                        row,
                        question_type_by_id,
                        include_evidence=include_evidence,
                    )
                    if row is not None
                    else None
                )
                if ai_review_only and (ai_item is None or not ai_item.needs_review):
                    continue
                metadata = dict(ai_item.metadata) if ai_item else {}
                if row is not None:
                    metadata["stored_question_id"] = str(
                        row.get("question_id") or ""
                    ).strip()
                metadata.update(
                    {
                        "scan_batch_id": scan_batch_id,
                        "preflight_target_type": str(
                            paper.get("target_type") or ""
                        ),
                        "preflight_target_id": str(
                            paper.get("target_id") or ""
                        ),
                        "preflight_front_media_url": str(
                            paper.get("front_media_url") or ""
                        ),
                        "preflight_back_media_url": (
                            str(paper.get("back_media_url"))
                            if paper.get("back_media_url")
                            else None
                        ),
                        "source_region_id": source_regions[question_id],
                    }
                )
                teacher_locked = lock is not None
                teacher_review = metadata.get("teacher_review")
                if teacher_review and (
                    not lock
                    or teacher_review.get("revision") != lock.get("revision")
                    or teacher_review.get("scan_batch_id") != scan_batch_id
                ):
                    metadata.pop("teacher_review", None)
                if teacher_locked:
                    score_status = (
                        "failed"
                        if lock_scale_changed
                        else "teacher_final"
                    )
                    score_source = "teacher"
                    score_awarded: float | None = float(
                        lock["score_awarded"]
                    )
                    needs_review = lock_scale_changed
                elif ai_result_conflict:
                    score_status = "failed"
                    score_source = "none"
                    score_awarded = None
                    needs_review = True
                elif ai_item is not None:
                    score_status = ai_item.score_status
                    score_source = "ai"
                    score_awarded = ai_item.score_awarded
                    needs_review = ai_item.needs_review
                else:
                    score_status = (
                        "failed"
                        if (student_id, question_id) in incomplete_keys
                        else "ungraded"
                    )
                    score_source = "none"
                    score_awarded = None
                    needs_review = True
                items.append(
                    ReviewItem(
                        review_item_id=(
                            f"{scan_batch_id}:{student_id}:{question_id}"
                        ),
                        revision=int(lock.get("revision") or 0)
                        if lock
                        else 0,
                        session_id=session_id,
                        student_id=student_id,
                        result_id=ai_item.result_id if ai_item else None,
                        detail_id=ai_item.detail_id if ai_item else None,
                        question_id=question_id,
                        student_code=_clean_optional_text(
                            student.get("student_code")
                        ),
                        student_name=str(
                            student.get("name")
                            or paper.get("student_name")
                            or ""
                        ),
                        class_name=_clean_optional_text(
                            student.get("class_name")
                        ),
                        score_awarded=score_awarded,
                        max_score=float(max_score),
                        deduction_reason=(
                            _clean_optional_text(lock.get("deduction_reason"))
                            if lock
                            else (
                                AI_RESULT_CONFLICT_REASON
                                if ai_result_conflict
                                else (
                                    ai_item.deduction_reason
                                    if ai_item
                                    else None
                                )
                            )
                        ),
                        error_category=(
                            (
                                "评分依据已变化"
                                if lock_scale_changed
                                else "教师已确认"
                            )
                            if teacher_locked
                            else (
                                AI_RESULT_CONFLICT_CATEGORY
                                if ai_result_conflict
                                else (
                                    ai_item.error_category
                                    if ai_item
                                    else (
                                        AI_RESULT_INCOMPLETE_CATEGORY
                                        if (student_id, question_id)
                                        in incomplete_keys
                                        else None
                                    )
                                )
                            )
                        ),
                        error_summary=(
                            (
                                "teacher_score_scale_changed"
                                if lock_scale_changed
                                else "teacher_score_locked"
                            )
                            if teacher_locked
                            else (
                                AI_RESULT_CONFLICT_SUMMARY
                                if ai_result_conflict
                                else (
                                    ai_item.error_summary
                                    if ai_item
                                    else (
                                        AI_RESULT_INCOMPLETE_SUMMARY
                                        if (student_id, question_id)
                                        in incomplete_keys
                                        else None
                                    )
                                )
                            )
                        ),
                        confidence_score=(
                            ai_item.confidence_score if ai_item else None
                        ),
                        needs_review=needs_review,
                        score_status=score_status,
                        score_source=score_source,
                        teacher_locked=teacher_locked,
                        candidate_scores=(
                            list(ai_item.candidate_scores)
                            if ai_item
                            else []
                        ),
                        metadata=metadata,
                        question_type=question_type_by_id.get(question_id),
                    )
                )
        return items

    def _scored_counts(
        self, session_id: int, session: dict[str, Any], question_types: dict[str, str | None],
    ) -> _ScoredCounts:
        """Read the flags once for the queue, the workbench and per-student analysis."""
        def collect() -> _ScoredCounts:
            counts = _ScoredCounts(Counter(), Counter(), set())
            for row in self.db.reviews.iter_ai_review_count_rows(session_id):
                qid = str(row.get("question_id") or "").strip()
                if not qid or int(row.get("detail_id") or 0) <= 0 or int(row.get("student_id") or 0) <= 0:
                    continue
                counts.totals[qid] += 1
                if _row_needs_ai_review(row, question_types.get(qid), _compact_review_metadata(row.get("raw_json"), qid)):
                    counts.pending[qid] += 1
                    counts.pending_detail_ids.add(int(row["detail_id"]))
            return counts

        return self.cached_view(
            session_id, session, view=("scored-counts", cache_values(question_types)), compute=collect,
        )

    def pending_detail_ids(
        self, session_id: int, session: dict[str, Any],
    ) -> set[int]:
        """Flags for scored details only. Combined scores have no detail ID."""
        rubric = _load_review_rubric(session, self.db)
        _, _, _, question_types = _load_scoring_item_map(rubric)
        return self._scored_counts(session_id, session, question_types).pending_detail_ids

    def ai_review_summary(
        self,
        session_id: int,
        session: dict[str, Any],
        *,
        manual_context: dict[str, Any] | None = None,
    ) -> dict[str, int]:
        """Count scored items using the review queue's rubric and status rules."""
        questions = self.list_questions(session_id, session, scope="ai_review", manual_context=manual_context)
        return {"question_count": len(questions), "item_count": sum(q.total_count for q in questions)}

    def _incomplete_scoring_keys(
        self, session_id: int, score_map: dict[str, float],
        question_catalog: QuestionIdCatalog | None, current_id_by_resolved: dict[str, str],
    ) -> set[tuple[int, str]]:
        incomplete_keys: set[tuple[int, str]] = set()
        try:
            incomplete_results = self.db.results.list_incomplete_results(session_id)
        except RubricUnreadableError as exc:
            raise ReviewRubricConfigError(str(exc)) from exc
        except Exception:
            incomplete_results = []
        for incomplete in incomplete_results:
            incomplete_student_id = int(incomplete.get("student_id") or 0)
            if incomplete_student_id <= 0:
                continue
            for missing_id in incomplete.get("missing_question_ids") or []:
                current_missing_id = _current_scoring_item_id(
                    missing_id,
                    score_map,
                    question_catalog,
                    current_id_by_resolved,
                )
                if current_missing_id is not None:
                    incomplete_keys.add(
                        (incomplete_student_id, current_missing_id)
                    )
        return incomplete_keys

    def _batch_questions(
        self, session_id: int, context: dict[str, Any], scope: str, scores: dict[str, float],
        catalog: QuestionIdCatalog | None, current_ids: dict[str, str],
        types: dict[str, str | None], order: dict[str, tuple],
    ) -> list[ReviewQuestion]:
        """Count the same paper/question pairs as the unified queue, without their evidence."""
        papers = Counter(int(p["student_id"]) for p in context.get("papers", [])
                         if isinstance(p, dict) and p.get("student_id") is not None)
        batch_id = str(context.get("scan_batch_id") or "").strip()
        locks = {(int(lock["student_id"]), str(lock["question_id"])): lock
                 for lock in self.db.reviews.list_teacher_score_locks(session_id, batch_id)}
        statuses: dict[tuple[int, str], str] = {}
        normalized: dict[str, str | None] = {}
        for row in self.db.reviews.iter_ai_review_count_rows(session_id):
            student = int(row.get("student_id") or 0)
            if student <= 0 or student not in papers:
                continue
            stored = str(row.get("question_id") or "").strip()
            if stored not in normalized:
                normalized[stored] = _current_scoring_item_id(stored, scores, catalog, current_ids)
            qid = normalized[stored]
            if qid is None:
                continue
            key = (student, qid)
            if key in statuses:
                statuses[key] = "failed"
            elif int(row.get("detail_id") or 0) <= 0:
                statuses[key] = "ungraded"
            else:
                flags = _compact_review_metadata(row.get("raw_json"), stored)
                pending = _row_needs_ai_review(row, types.get(stored), flags)
                statuses[key] = "ai_review" if pending else "ai_ready"

        incomplete = None
        questions = []
        for qid in sorted(scores, key=order.__getitem__):
            counts: Counter[str] = Counter()
            confirmed = 0
            for student, amount in papers.items():
                key = (student, qid)
                lock = locks.get(key)
                status = statuses.get(key)
                if lock is not None:
                    status = "failed" if teacher_lock_scale_changed(lock, scores) else "teacher_final"
                elif status is None:
                    if scope == "ai_review":
                        continue
                    if incomplete is None:
                        incomplete = self._incomplete_scoring_keys(session_id, scores, catalog, current_ids)
                    status = "failed" if key in incomplete else "ungraded"
                if _status_matches_scope(status, scope):
                    counts[status] += amount
                    if lock is not None:
                        confirmed += amount
            if counts:
                questions.append(ReviewQuestion(
                    question_id=qid, total_count=counts.total(), needs_review_count=counts["ai_review"],
                    ungraded_count=counts["ungraded"], failed_count=counts["failed"],
                    ai_ready_count=counts["ai_ready"], teacher_confirmed_count=confirmed,
                    max_score=float(scores[qid]), question_type=types.get(qid),
                ))
        return questions

    def list_questions(
        self,
        session_id: int,
        session: dict[str, Any],
        *,
        scope: str | None = None,
        manual_context: ManualReadContext = None,
    ) -> list[ReviewQuestion]:
        def summarize() -> list[ReviewQuestion]:
            # A scored paper without manual assignments or combined scores
            # has only two statuses. Stream its counters instead of creating
            # a ReviewItem with names and evidence for every detail.
            normalized = str(scope or "").strip()
            context = _materialize_context(manual_context)
            if context is not None and normalized in {
                "", "all", "ai_review", "teacher_pending", "ungraded", "teacher_final",
            }:
                rubric = _load_review_rubric(session, self.db)
                if not combined_scoring_groups(rubric):
                    scores, catalog, current_ids, types = _load_scoring_item_map(rubric)
                    order = {qid: tuple(_question_sort_key(qid)) for qid in scores}
                    if len(set(order.values())) == len(order):
                        return self._batch_questions(
                            session_id, context, normalized, scores, catalog, current_ids, types, order,
                        )
            if context is None and normalized in {"", "all", "ai_review", "teacher_pending"}:
                rubric = _load_review_rubric(session, self.db)
                if not combined_scoring_groups(rubric):
                    scores, _, _, types = _load_scoring_item_map(rubric)
                    counts = self._scored_counts(session_id, session, types)
                    totals = counts.pending if normalized in {"ai_review", "teacher_pending"} else counts.totals
                    order = {qid: tuple(_question_sort_key(qid)) for qid in totals}
                    # For equal keys (Q01 and Q1), keep the full student sort as tie breaker.
                    if len(set(order.values())) == len(order):
                        return [
                            ReviewQuestion(
                                question_id=qid,
                                total_count=totals[qid],
                                needs_review_count=counts.pending[qid],
                                ungraded_count=0,
                                failed_count=0,
                                ai_ready_count=totals[qid] - counts.pending[qid],
                                teacher_confirmed_count=0,
                                max_score=float(scores.get(qid) or 0),
                                question_type=types.get(qid),
                            )
                            for qid in sorted(totals, key=order.__getitem__)
                        ]
            # Cache only the per-question counts. No student evidence is needed
            # to reopen the queue or to count pending reviews before reporting.
            groups: dict[str, list[ReviewItem]] = defaultdict(list)
            for item in self._list_items_uncached(
                int(session_id), session, scope=scope, manual_context=context,
                include_evidence=False,
            ):
                groups[item.question_id].append(item)
            questions = []
            for question_id, items in groups.items():
                statuses = Counter(item.score_status for item in items)
                questions.append(ReviewQuestion(
                    question_id=question_id,
                    total_count=len(items),
                    needs_review_count=statuses["ai_review"],
                    ungraded_count=statuses["ungraded"],
                    failed_count=statuses["failed"],
                    ai_ready_count=statuses["ai_ready"],
                    teacher_confirmed_count=sum(item.teacher_locked for item in items),
                    max_score=max(item.max_score for item in items),
                    question_type=next((item.question_type for item in items if item.question_type), items[-1].question_type),
                ))
            return questions

        return self.cached_view(
            session_id, session, manual_context=manual_context,
            view=("questions", scope), compute=summarize,
        )

    def has_pending_for_question(
        self, session_id: int, session: dict[str, Any], question_id: str,
        *, manual_context: dict[str, Any] | None,
    ) -> bool:
        """Decide whether a confirmation can clear the last pending item."""
        if manual_context is None:
            rubric = _load_review_rubric(session, self.db)
            if not combined_scoring_groups(rubric):
                # A scored detail without a frozen batch can only be ready or
                # pending. Stop at the first match and close the read snapshot.
                _, _, _, types = _load_scoring_item_map(rubric)
                with closing(self.db.reviews.iter_ai_review_count_rows(
                    session_id, question_id=question_id,
                )) as rows:
                    return any(
                        question_id and int(row["detail_id"]) > 0 and int(row["student_id"]) > 0
                        and _row_needs_ai_review(
                            row, types.get(question_id), _compact_review_metadata(row["raw_json"], question_id),
                        )
                        for row in rows
                    )
        # Manual queues can have missing scores or locks. Combined groups can
        # hide their members. The full queue handles both cases.
        return bool(self.list_items(
            session_id, session, requested_question_id=question_id, scope="teacher_pending",
            manual_context=manual_context, include_evidence=False,
        ))

    def prepare_adjustments(
        self,
        session_id: int,
        session: dict[str, Any],
        question_id: str,
        items: list[ReviewConfirmationInput],
    ) -> list[dict[str, Any]]:
        requested_session_id = int(session_id)
        requested_question_id = str(question_id or "").strip()
        session_context_id = session.get("id")
        if session_context_id is not None and int(session_context_id) != requested_session_id:
            raise ReviewValidationError("Session context does not match the requested session.")
        if not items:
            raise ReviewValidationError("Review confirmation must contain at least one item.")

        score_map = _load_score_map(session, self.db)
        detail_lookup = self.db.reviews.get_adjustment_details(
            requested_session_id, [int(item.detail_id or 0) for item in items],
        )
        normalized: list[dict[str, Any]] = []
        seen_detail_ids: set[int] = set()
        for item in items:
            result_id = int(item.result_id or 0)
            detail_id = int(item.detail_id or 0)
            if detail_id in seen_detail_ids:
                raise ReviewValidationError(
                    f"Review confirmation contains duplicate detail_id {detail_id}."
                )
            seen_detail_ids.add(detail_id)

            row = detail_lookup.get(detail_id)
            row_result_id = int(row.get("result_id") or 0) if row is not None else 0
            row_question_id = (
                str(row.get("question_id") or "").strip() if row is not None else ""
            )
            if (
                row is None
                or row_result_id != result_id
                or row_question_id != requested_question_id
            ):
                raise ReviewDetailNotFoundError(
                    session_id=requested_session_id,
                    question_id=requested_question_id,
                    result_id=result_id,
                    detail_id=detail_id,
                )

            try:
                score = float(item.score_awarded)
            except (TypeError, ValueError) as exc:
                raise ReviewValidationError(
                    f"{requested_question_id} score must be a finite nonnegative number."
                ) from exc
            if not math.isfinite(score) or score < 0:
                raise ReviewValidationError(
                    f"{requested_question_id} score must be a finite nonnegative number."
                )

            max_score = score_map.get(requested_question_id)
            if max_score is None or not math.isfinite(max_score) or max_score < 0:
                raise ReviewValidationError(
                    f"No valid rubric maximum is available for {requested_question_id}."
                )
            if score > max_score:
                raise ReviewValidationError(
                    f"{requested_question_id} score {score:g} exceeds rubric maximum {max_score:g}."
                )

            # 教师“批语”= 提交的 deduction_reason（去空白后非空）。确认分仍有
            # 扣分且未填批语时保留明细原理由与原概要；确认满分或无原值时写占位。
            teacher_note = str(item.deduction_reason or "").strip()
            prior_reason = str(row.get("deduction_reason") or "").strip()
            prior_summary = str(row.get("error_summary") or "").strip()
            submitted_summary = str(item.error_summary or "").strip()
            confirmed_full = score >= max_score
            normalized.append(
                {
                    "session_id": requested_session_id,
                    "result_id": result_id,
                    "detail_id": detail_id,
                    "question_id": requested_question_id,
                    "score_awarded": score,
                    "deduction_reason": teacher_note or (
                        REVIEW_CONFIRMED_REASON
                        if confirmed_full
                        else (prior_reason or REVIEW_CONFIRMED_REASON)
                    ),
                    "error_category": item.error_category or REVIEW_CONFIRMED_CATEGORY,
                    "error_summary": submitted_summary or (
                        REVIEW_CONFIRMED_SUMMARY
                        if confirmed_full
                        else (prior_summary or REVIEW_CONFIRMED_SUMMARY)
                    ),
                }
            )
        return normalized

    def confirm(
        self,
        session_id: int,
        session: dict[str, Any],
        question_id: str,
        items: list[ReviewConfirmationInput],
        *,
        manual_context: dict[str, Any] | None = None,
    ) -> ReviewConfirmationResult:
        result = self._confirm(
            session_id, session, question_id, items,
            manual_context=manual_context,
        )
        if result.updated_details or result.updated_results:
            from backend.files.storage_housekeeping import schedule_storage_reclaim

            schedule_storage_reclaim(self.db.db_path, "session_scans", session_id)
        return result

    def _confirm(
        self,
        session_id: int,
        session: dict[str, Any],
        question_id: str,
        items: list[ReviewConfirmationInput],
        *,
        manual_context: dict[str, Any] | None = None,
    ) -> ReviewConfirmationResult:
        if manual_context is not None:
            return self._confirm_unified_items(
                int(session_id),
                session,
                str(question_id),
                items,
                manual_context,
            )
        if self.manual_review_service is None:
            raise RuntimeError("Manual review service is required for confirmation.")
        if any(item.step_scores is not None for item in items):
            raise ReviewValidationError("Step review requires the current frozen scan batch.")
        adjustments = self.prepare_adjustments(
            session_id,
            session,
            question_id,
            items,
        )
        try:
            result = self.manual_review_service.apply_review_adjustments(
                session_id,
                adjustments,
            )
        except ReviewAdjustmentOwnershipError as exc:
            raise ReviewDetailNotFoundError(
                session_id=exc.session_id,
                question_id=exc.question_id,
                result_id=exc.result_id,
                detail_id=exc.detail_id,
            ) from exc
        return ReviewConfirmationResult(
            updated_details=int(result.get("updated_details") or 0),
            updated_results=int(result.get("updated_results") or 0),
        )

    def _confirm_unified_items(
        self,
        session_id: int,
        session: dict[str, Any],
        question_id: str,
        inputs: list[ReviewConfirmationInput],
        manual_context: dict[str, Any],
    ) -> ReviewConfirmationResult:
        requested_question_id = str(question_id or "").strip()
        if not requested_question_id or not inputs:
            raise ReviewValidationError(
                "Teacher confirmation must contain at least one item."
            )
        scan_batch_id = str(
            manual_context.get("scan_batch_id") or ""
        ).strip()
        if not scan_batch_id:
            raise ReviewValidationError(
                "The current frozen scan batch is unavailable."
            )
        available = self.list_items(
            session_id,
            session,
            requested_question_id=requested_question_id,
            scope="all",
            manual_context=manual_context,
            # 逐步改分需要 AI 的 step_assessments（沿用错误标记），其余确认仍只取复核标记。
            include_evidence=any(raw.step_scores is not None for raw in inputs),
        )
        by_review_item_id = {
            item.review_item_id: item for item in available
        }
        by_legacy_identity = {
            (item.result_id, item.detail_id): item
            for item in available
            if item.result_id is not None and item.detail_id is not None
        }
        confirmations: list[dict[str, Any]] = []
        step_rubric = None
        if any(raw.step_scores is not None for raw in inputs):
            try:
                step_rubric = canonicalize_question_document(json.loads(resolve_stored_file_path(
                    session.get("rubric_path"), data_root=_data_root(self.db),
                ).read_text(encoding="utf-8")))
            except (OSError, ValueError) as exc:
                raise ReviewValidationError("The step scoring standard is unavailable.") from exc
        seen_ids: set[str] = set()
        for raw in inputs:
            item = (
                by_review_item_id.get(str(raw.review_item_id))
                if raw.review_item_id
                else by_legacy_identity.get((raw.result_id, raw.detail_id))
            )
            if item is None or item.metadata.get("combined_group_id"):
                raise ReviewDetailNotFoundError(
                    session_id=session_id,
                    question_id=requested_question_id,
                    result_id=int(raw.result_id or 0),
                    detail_id=int(raw.detail_id or 0),
                )
            if item.review_item_id in seen_ids:
                raise ReviewValidationError(
                    "Teacher confirmation contains a duplicate item."
                )
            seen_ids.add(item.review_item_id)
            if (
                raw.student_id is not None
                and int(raw.student_id) != item.student_id
            ):
                raise ReviewValidationError(
                    "Teacher confirmation student does not match the item."
                )
            try:
                score = float(raw.score_awarded)
            except (TypeError, ValueError) as exc:
                raise ReviewValidationError(
                    "Teacher score must be a finite nonnegative number."
                ) from exc
            if (
                not math.isfinite(score)
                or score < 0
                or score > item.max_score
            ):
                raise ReviewValidationError(
                    f"{requested_question_id} score must be between "
                    f"0 and {item.max_score:g}."
                )
            expected_revision = int(raw.expected_revision)
            if expected_revision != item.revision:
                raise ReviewRevisionConflictError(
                    "Teacher score changed in another window."
                )
            confirmations.append(
                {
                    "student_id": item.student_id,
                    "question_id": item.question_id,
                    "score_awarded": score,
                    "max_score": item.max_score,
                    # 锁表值保持“有批语存批语、无批语存占位”；teacher_note 单独
                    # 标记教师是否填写了批语，供明细扣分理由按规则写回。
                    "deduction_reason": (
                        str(raw.deduction_reason or "").strip()
                        or REVIEW_CONFIRMED_REASON
                    ),
                    "teacher_note": (
                        str(raw.deduction_reason or "").strip() or None
                    ),
                    "source_target_type": str(
                        "answer_region"
                    ),
                    "source_target_id": int(
                        item.metadata.get("source_region_id") or 0
                    ),
                    "expected_revision": expected_revision,
                    "result_id": item.result_id,
                    "detail_id": item.detail_id,
                    "detail_question_id": (
                        str(item.metadata.get("stored_question_id") or "").strip()
                        or item.question_id
                    ),
                    "teacher_steps": (
                        _normalize_teacher_steps(raw.step_scores, step_rubric, item, score)
                        if raw.step_scores is not None else None
                    ),
                }
            )

        try:
            result = self.db.reviews.confirm_teacher_scores(
                session_id,
                scan_batch_id,
                confirmations,
            )
        except ValueError as exc:
            message = str(exc).lower()
            if "revision" in message or "changed" in message:
                raise ReviewRevisionConflictError(
                    "Teacher score changed in another window."
                ) from exc
            raise ReviewValidationError(
                "Teacher score could not be saved safely."
            ) from exc

        return ReviewConfirmationResult(
            updated_details=int(
                result.get("updated_details")
                or result.get("synced_details")
                or 0
            ),
            updated_results=int(result.get("updated_results") or 0),
        )


def _data_root(db: GradingRepositoryAccess) -> Path | None:
    return db.db_path.parent.parent if db.db_path.parent.name == "databases" else None


def _normalize_teacher_steps(
    submitted: list[dict[str, Any]], rubric: dict[str, Any], item: ReviewItem, total: float,
) -> list[dict[str, Any]]:
    from backend.scan_grading.solution_answer_guard import (
        integer_business_score,
        part_requires_process,
        rubric_scoring_unit_steps,
    )

    if item.result_id is None or item.detail_id is None:
        raise ReviewValidationError("Step review requires an existing grading detail.")
    expected = rubric_scoring_unit_steps(rubric, item.question_id)
    if not expected or len(expected) != len(submitted):
        raise ReviewValidationError("All current scoring steps must be supplied exactly once.")
    by_identity = {}
    for raw in submitted:
        key = (str(raw.get("part_id") or ""), str(raw.get("step_id") or ""))
        if key in by_identity:
            raise ReviewValidationError("Duplicate teacher scoring step.")
        by_identity[key] = raw
    normalized = []
    ai_assessments = item.metadata.get("step_assessments")
    teacher_review = item.metadata.get("teacher_review") or {}
    saved_steps = teacher_review.get("steps", []) if teacher_review.get("revision") == item.revision else []
    for step in expected:
        key = (str(step.get("part_id") or ""), str(step.get("step_id") or ""))
        raw = by_identity.get(key)
        maximum = integer_business_score(step.get("step_score"))
        awarded = integer_business_score(raw.get("score_awarded")) if raw else None
        if maximum is None or maximum <= 0 or awarded is None or awarded > maximum:
            raise ReviewValidationError("Teacher step score must be an integer within its current maximum.")
        record = {
            "part_id": key[0], "step_id": key[1], "score_awarded": awarded,
            "max_score": maximum, "achievement": "full" if awarded == maximum else "none",
            "core_goal": str(step.get("core_goal") or ""),
            "evidence_point_ids": list(step.get("evidence_point_ids") or []),
        }
        matches = [entry for entry in (ai_assessments or [])
                   if isinstance(entry, dict) and str(entry.get("step_id") or "") == key[1]
                   and (not entry.get("part_id") or entry.get("part_id") == key[0])] if isinstance(ai_assessments, list) else []
        ai = matches[0] if len(matches) == 1 else {}
        ai_score = integer_business_score(ai.get("score_awarded"))
        record["ai_score_awarded"] = ai_score
        source = "none" if awarded == maximum else "ai" if ai_score is not None and ai_score < maximum else "teacher"
        record["deduction_source"] = source
        if source == "ai":
            for field in ("reason", "missing_or_error", "student_evidence", "mechanism"):
                if ai.get(field) is not None:
                    record[field] = ai[field]
        elif source == "teacher":
            note = str(raw.get("teacher_note") or "").strip()
            if note:
                record["teacher_note"] = note
        carried = raw.get("carried_error_from") if "carried_error_from" in raw else ai.get("carried_error_from")
        previous = next((entry for entry in normalized
                         if entry["part_id"] == key[0] and entry["step_id"] == carried), None)
        if awarded == 0 and previous and previous["score_awarded"] < previous["max_score"]:
            record["carried_error_from"] = carried
        if part_requires_process(rubric, key[0] or item.question_id):
            saved = next((entry for entry in saved_steps if entry.get("part_id") == key[0] and entry.get("step_id") == key[1]), None)
            inherited = (saved.get("learning_impact") if saved and saved.get("score_awarded") == awarded
                         else ai.get("learning_impact") if saved is None and source == "ai" else None)
            impact = raw.get("learning_impact") if "learning_impact" in raw else inherited
            if awarded < maximum and not record.get("carried_error_from") and impact in {"local", "method", "unknown"}:
                record["learning_impact"] = impact
            elif awarded < maximum and not record.get("carried_error_from") and "learning_impact" in raw:
                record["learning_impact"] = None
        normalized.append(record)
    if sum(step["max_score"] for step in normalized) != item.max_score or sum(step["score_awarded"] for step in normalized) != total:
        raise ReviewValidationError("Teacher step scores must sum to the submitted question score.")
    return normalized


def _question_sort_key(question_id: str) -> list[Any]:
    parts = re.split(r"(\d+)", str(question_id or ""))
    return [int(part) if part.isdigit() else part for part in parts]


def _source_region_id(
    regions: list[dict[str, Any]],
    question_id: str,
) -> int:
    requested = str(question_id or "").strip()
    requested_coordinates = question_id_coordinates(requested)
    if requested_coordinates is not None:
        coordinate_rows = [
            (
                region,
                question_id_coordinates(
                    region.get("mapped_question_id")
                    or region.get("detected_question_id")
                ),
            )
            for region in regions
        ]
        for region, coordinates in coordinate_rows:
            if coordinates == requested_coordinates:
                return int(region.get("id") or 0)

        requested_parent, requested_part = requested_coordinates
        if requested_part is not None:
            for region, coordinates in coordinate_rows:
                if coordinates == (requested_parent, None):
                    return int(region.get("id") or 0)
            return 0

        child_regions = [
            region
            for region, coordinates in coordinate_rows
            if (
                coordinates is not None
                and coordinates[0] == requested_parent
                and coordinates[1] is not None
            )
        ]
        if len(child_regions) == 1:
            return int(child_regions[0].get("id") or 0)
        return 0

    exact = {requested}
    if requested.startswith("Q"):
        exact.add(requested[1:])
    else:
        exact.add(f"Q{requested}")
    for region in regions:
        mapped = str(
            region.get("mapped_question_id")
            or region.get("detected_question_id")
            or ""
        ).strip()
        if mapped in exact:
            return int(region.get("id") or 0)

    return 0


def _clean_optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none", "<na>"}:
        return None
    return text


def _clean_confidence(value: Any) -> float | None:
    if value is None:
        return None
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return None
    return confidence if math.isfinite(confidence) else None


def _load_review_rubric(
    session: dict[str, Any],
    db: GradingRepositoryAccess,
) -> dict[str, Any]:
    rubric_path = resolve_stored_file_path(
        session.get("rubric_path"),
        data_root=_data_root(db),
    )
    if not rubric_path.exists():
        return {}
    try:
        rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    try:
        return canonicalize_question_document(rubric)
    except QuestionIdContractError:
        # Historical ambiguous question IDs retain their stored identity.
        return rubric


def _load_score_map(
    session: dict[str, Any],
    db: GradingRepositoryAccess,
) -> dict[str, float]:
    rubric = _load_review_rubric(session, db)
    questions = rubric.get("questions") if isinstance(rubric, dict) else []
    if not isinstance(questions, list):
        return {}

    return {
        qid: score for question in questions if isinstance(question, dict)
        for qid, score in _review_scoring_items(question, include_parent=True)
    }


def _review_scoring_items(question: dict, *, include_parent: bool) -> Iterator[tuple[str, float]]:
    qid = str(question.get("question_id") or "").strip()
    parts = question.get("parts")
    parts = parts if isinstance(parts, list) else []
    part_scores = [
        (str(part["part_id"]).strip(), part.get("part_score", 0))
        for part in parts if isinstance(part, dict) and str(part.get("part_id") or "").strip()
    ]
    sole_same = len(parts) == len(part_scores) == 1 and part_scores[0][0] == qid
    entries = [(pid, score) for pid, score in part_scores if pid != qid]
    if qid and (include_parent or not part_scores or sole_same):
        maximum = question.get("max_score", 0)
        if sole_same and question.get("max_score") is None:
            maximum = part_scores[0][1]
        entries.append((qid, maximum))
    for item_id, maximum in entries:
        try:
            yield item_id, float(maximum)
        except (TypeError, ValueError, OverflowError):
            continue


def _load_scoring_item_map(
    rubric: dict[str, Any],
) -> tuple[
    dict[str, float],
    QuestionIdCatalog | None,
    dict[str, str],
    dict[str, str | None],
]:
    """Return rubric leaves only, so an ungraded item is never double-counted."""

    questions = rubric.get("questions") if isinstance(rubric, dict) else []
    if not isinstance(questions, list):
        return {}, None, {}, {}
    try:
        question_catalog = QuestionIdCatalog.from_document(rubric)
    except QuestionIdContractError:
        question_catalog = None

    scores: dict[str, float] = {}
    question_type_by_id: dict[str, str | None] = {}
    for question in questions:
        if not isinstance(question, dict):
            continue
        question_type = _clean_optional_text(question.get("question_type"))
        if question_type is not None:
            question_type = question_type.lower()
        for question_id, score in _review_scoring_items(question, include_parent=False):
            scores[question_id] = score
            question_type_by_id[question_id] = question_type
    current_id_by_resolved: dict[str, str] = {}
    if question_catalog is not None:
        for question_id in scores:
            resolved = question_catalog.resolve(question_id)
            if resolved is not None:
                current_id_by_resolved[resolved] = question_id
    return (
        scores,
        question_catalog,
        current_id_by_resolved,
        question_type_by_id,
    )


def _current_scoring_item_id(
    raw_question_id: object,
    score_map: dict[str, float],
    question_catalog: QuestionIdCatalog | None,
    current_id_by_resolved: dict[str, str],
) -> str | None:
    question_id = str(raw_question_id or "").strip()
    if not question_id:
        return None
    if question_id in score_map:
        return question_id
    if question_catalog is None:
        return None
    resolved = question_catalog.resolve(question_id)
    if resolved is None:
        return None
    current_question_id = current_id_by_resolved.get(resolved)
    if current_question_id is None:
        return None
    raw_coordinates = question_id_coordinates(question_id)
    current_coordinates = question_id_coordinates(current_question_id)
    if raw_coordinates is None or current_coordinates is None:
        return None
    raw_parent, raw_part = raw_coordinates
    current_parent, current_part = current_coordinates
    if raw_parent != current_parent:
        return None
    if raw_part is None:
        return current_question_id if current_part is None else None
    if current_part is None:
        return current_question_id if raw_part == 1 else None
    return current_question_id if raw_part == current_part else None


def _review_group_resolver(rubric: dict, catalog: QuestionIdCatalog | None) -> Callable[[object], str | None]:
    if catalog is not None:
        return catalog.resolve_detail
    # 旧配置可能只有一道题的编号冲突。其余父题独立核对，仍使用列表中的实际题号。
    questions = [q for q in rubric.get("questions") or [] if isinstance(q, dict)]
    counts = Counter(canonical_parent_id(q.get("question_id")) for q in questions)
    known = []
    for question in questions:
        parent = canonical_parent_id(question.get("question_id"))
        if parent is None or counts[parent] != 1:
            continue
        try:
            QuestionIdCatalog.from_document({"questions": [question]})
        except QuestionIdContractError:
            continue
        known.extend(qid for qid, _ in _review_scoring_items(question, include_parent=False))
    return lambda raw: resolve_known_question_id(raw, known)


def _unambiguous_review_groups(groups: list[dict], resolve_member: Callable[[object], str | None]) -> dict[str, dict]:
    by_id: dict[str, dict] = {}
    owners: dict[str, set[str]] = {}
    conflicts: set[str] = set()
    for group in groups:
        gid = group["group_id"]
        members = list(dict.fromkeys(resolve_member(qid) for qid in group["question_ids"]))
        normalized = {**group, "question_ids": members}
        previous = by_id.setdefault(gid, normalized)
        if None in members or previous != normalized:
            conflicts.add(gid)
        for member in members:
            if member is not None:
                owners.setdefault(member, set()).add(gid)
    for group_ids in owners.values():
        if len(group_ids) > 1:
            conflicts.update(group_ids)
    return {gid: group for gid, group in by_id.items() if gid not in conflicts}


def _combined_review_items(
    session_id: int, rows: list[dict], groups: list[dict], resolve_member: Callable[[object], str | None],
    manual_context: dict | None, locks: list[dict],
) -> list[ReviewItem]:
    """按当前评分项读取已保存的组总分；有歧义或已有成员分时保留逐题复核。"""
    by_id = _unambiguous_review_groups(groups, resolve_member)
    # 明细查询可能按题返回同一份整卷记录。只读取一次组总分。
    result_rows = {}
    individual = {(int(lock["student_id"]), resolve_member(lock["question_id"])) for lock in locks}
    for row in rows:
        result_rows.setdefault(int(row["result_id"]), row)
        if row.get("question_id") and row.get("score_awarded") is not None:
            individual.add((int(row["student_id"]), resolve_member(row["question_id"])))
    papers = {
        int(paper["student_id"]): paper for paper in (manual_context or {}).get("papers", [])
        if isinstance(paper, dict) and paper.get("student_id") is not None
    }
    batch = str((manual_context or {}).get("scan_batch_id") or "").strip()
    items: dict[tuple[int, str], ReviewItem | None] = {}
    for result_id, row in result_rows.items():
        student_id = int(row["student_id"])
        if manual_context is not None and student_id not in papers:
            continue
        raw = row.get("raw_json")
        saved = raw.get("combined_scores") if isinstance(raw, dict) else None
        if not isinstance(saved, dict):
            continue
        for gid, entry in saved.items():
            group = by_id.get(gid)
            if group is None:
                continue
            key = (student_id, gid)
            if key in items:
                items[key] = None
                continue
            items[key] = None
            members = group["question_ids"]
            if not isinstance(entry, dict) or any((student_id, member) in individual for member in members):
                continue
            saved_members = entry.get("question_ids")
            if saved_members is not None and (
                not isinstance(saved_members, list)
                or (saved_members and {resolve_member(qid) for qid in saved_members} != set(members))
            ):
                continue
            try:
                score = float(entry["score"])
                maximum = float(group["max_score"] if entry.get("max_score") is None else entry["max_score"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if not (math.isfinite(score) and math.isfinite(maximum) and 0 <= score <= maximum):
                continue
            paper = papers.get(student_id, {})
            items[key] = ReviewItem(
                review_item_id=f"{batch or 'legacy'}:{student_id}:{gid}", revision=0,
                session_id=session_id, student_id=student_id, result_id=result_id, detail_id=None,
                question_id=group["label"], student_code=_clean_optional_text(row.get("student_code")),
                student_name=str(row.get("student_name") or paper.get("student_name") or ""),
                class_name=_clean_optional_text(row.get("class_name")), score_awarded=score,
                max_score=maximum, deduction_reason=None, error_category="教师已确认",
                error_summary="合并给分", confidence_score=None, needs_review=False,
                score_status="teacher_final", score_source="teacher", teacher_locked=True,
                candidate_scores=[], metadata={
                    "scan_batch_id": batch, "preflight_target_type": str(paper.get("target_type") or ""),
                    "preflight_target_id": str(paper.get("target_id") or ""),
                    "preflight_front_media_url": str(paper.get("front_media_url") or ""),
                    "preflight_back_media_url": paper.get("back_media_url") or None,
                    "combined_group_id": gid, "combined_group_label": group["label"],
                    "combined_group_members": members,
                }, question_type=None,
            )
    return [item for item in items.values() if item is not None]


def _compact_review_metadata(raw_json: Any, question_id: str) -> dict[str, bool]:
    metadata = raw_json.get("detail_metadata") if isinstance(raw_json, dict) else None
    direct = metadata.get(question_id) if isinstance(metadata, dict) else None
    if not isinstance(direct, dict):
        return {}
    return {key: direct.get(key) is True
            for key in ("need_review", "needs_human_review", "alternative_solution_detected")}


def _row_needs_ai_review(row: dict[str, Any], question_type: str | None, metadata: dict[str, Any]) -> bool:
    return _is_substantive_review_reason(
        str(row.get("deduction_reason") or ""),
        str(row.get("error_category") or ""),
        row.get("confidence_score"),
        explicit_review=metadata.get("need_review") is True or metadata.get("needs_human_review") is True,
        objective=(question_type in {"choice", "fill_blank", "judgement", "true_false", "direct_answer"}
                   or is_objective_detail(row)),
    )


def _item_matches_scope(item: ReviewItem, scope: str, needs_review_only: bool) -> bool:
    if not scope:
        return not needs_review_only or item.needs_review
    return _status_matches_scope(item.score_status, scope)


def _status_matches_scope(status: str, scope: str) -> bool:
    if scope == "teacher_pending":
        return status in {"ungraded", "ai_review", "failed"}
    if scope in {"ungraded", "ai_review", "teacher_final"}:
        return status == scope
    return scope in {"", "all"}


def _detail_metadata_for_qid(raw_json: dict[str, Any], question_id: str) -> dict[str, Any]:
    metadata_map = raw_json.get("detail_metadata") if isinstance(raw_json, dict) else None
    if not isinstance(metadata_map, dict):
        metadata_map = {}
    direct = metadata_map.get(question_id)
    if not isinstance(direct, dict):
        direct = {}

    metadata = {
        key: direct[key]
        for key in (
            "question_id",
            "presentation_deduction",
            "presentation_deduction_pending_review",
            "equation_check",
            "final_answer_simplification",
            "need_review",
            "needs_human_review",
            "review_reason",
            "recognized_answer",
            "raw_answer",
            "observed_answer",
            "answer_state",
            "answer_evidence",
            "answer_evidence_box",
            "answer_regions",
            "answer_location_pending",
            "evidence_steps",
            "missing_steps",
            "step_assessments",
            "step_assessments_error",
            "score_contract_error",
            "answer_only_correct",
            "alternative_solution_detected",
            "alternative_solution_summary",
            "answer_is_blank_or_no_valid_work",
            "answer_discarded_by_smudge",
        )
        if key in direct
    }
    teacher_reviews = raw_json.get("teacher_reviews")
    if isinstance(teacher_reviews, dict) and isinstance(teacher_reviews.get(question_id), dict):
        metadata["teacher_review"] = dict(teacher_reviews[question_id])
    raw_candidates = direct.get("candidate_scores")
    if isinstance(raw_candidates, list):
        candidates = []
        for item in raw_candidates:
            if not isinstance(item, dict):
                continue
            candidate = {
                key: item[key]
                for key in ("score", "confidence", "reason")
                if key in item
            }
            if candidate:
                candidates.append(candidate)
        metadata["candidate_scores"] = candidates
    return metadata


def _is_substantive_review_reason(reason: str, cat: str = "", confidence: Any = None, *, explicit_review: bool = False, objective: bool = False) -> bool:
    text = str(reason or "").strip()
    cat_text = str(cat or "").strip()
    if "已复核" in cat_text or "人工复核" in cat_text or cat_text == "教师已确认":
        return False
    if explicit_review:
        return True

    for marker in ("需复核", "踴", "锟借复锟"):
        if marker in cat_text or marker in text:
            return True

    clean_confidence = _clean_confidence(confidence)
    return clean_confidence is not None and clean_confidence < review_confidence_threshold(objective)
