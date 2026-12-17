from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, fields, replace
from operator import attrgetter
from typing import Any

from backend.error_causes import display_error_category
from backend.name_pinyin import student_name_initials, student_name_pinyin
from backend.review.service import ManualReadContext, ReviewApplicationService, ReviewItem


@dataclass(frozen=True, slots=True)
class ResultsCenterItem:
    review_item_id: str
    question_id: str
    score_awarded: float | None
    max_score: float
    score_status: str
    score_source: str
    confidence_score: float | None
    needs_review: bool
    review_reason: str | None
    result_id: int | None
    detail_id: int | None
    alternative_solution_detected: bool = False
    combined_group: bool = False
    combined_group_members: list[str] = field(default_factory=list)
    ai_score_awarded: float | None = None

    def __reduce__(self):
        return type(self), _item_values(self)


_item_values = attrgetter(*(column.name for column in fields(ResultsCenterItem)))


@dataclass(frozen=True, slots=True)
class ResultsCenterQuestion:
    question_id: str
    max_score: float
    total_count: int
    ungraded_count: int
    failed_count: int
    needs_review_count: int
    ai_ready_count: int
    teacher_final_count: int
    average_score: float | None
    combined_group: bool = False


@dataclass(frozen=True, slots=True)
class ResultsCenterStudent:
    student_id: int
    student_code: str | None
    student_name: str
    class_name: str | None
    pinyin_initials: str
    pinyin_full: str
    current_score: float
    max_score: float
    ungraded_count: int
    failed_count: int
    needs_review_count: int
    status: str
    items: list[ResultsCenterItem] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ResultsCenterSummary:
    student_count: int
    complete_student_count: int
    average_sample_count: int
    average_score: float | None
    highest_score: float | None
    lowest_score: float | None
    max_score: float
    ungraded_item_count: int
    failed_item_count: int
    needs_review_item_count: int
    ai_ready_item_count: int
    teacher_final_item_count: int


@dataclass(frozen=True, slots=True)
class ResultsCenterSnapshot:
    session_id: int
    session_name: str
    summary: ResultsCenterSummary
    questions: list[ResultsCenterQuestion] = field(default_factory=list)
    students: list[ResultsCenterStudent] = field(default_factory=list)


class ResultsCenterService:
    """Build a safe, read-only view over the unified review ledger."""

    def __init__(self, review_service: ReviewApplicationService) -> None:
        self.review_service = review_service

    def get_snapshot(
        self,
        session_id: int,
        session: dict[str, Any],
        *,
        manual_context: ManualReadContext = None,
        include_items: bool = True,
        cache_full: bool = True,
    ) -> ResultsCenterSnapshot:
        def build() -> ResultsCenterSnapshot:
            full: ResultsCenterSnapshot | None = None

            def build_summary() -> ResultsCenterSnapshot:
                nonlocal full
                snapshot = self._build_snapshot(session_id, session, manual_context, include_items)
                if not include_items:
                    return snapshot
                # Keep only the overview on this key. The next overview request
                # need not deserialize every detail just to discard it.
                full = snapshot
                return replace(snapshot, students=[replace(student, items=[]) for student in snapshot.students])

            summary = self.review_service.cached_view(
                session_id, session, manual_context=manual_context,
                view=("results-snapshot", False), compute=build_summary,
            )
            if not include_items:
                return summary
            # An overview hit contains no details. A full response still needs them.
            return full if full is not None else self._build_snapshot(session_id, session, manual_context, True)

        # The HTTP route already retains the validated response bytes.
        if not include_items or not cache_full:
            return build()
        return self.review_service.cached_view(
            session_id, session, manual_context=manual_context,
            view=("results-snapshot", True), compute=build,
        )

    def _build_snapshot(
        self, session_id: int, session: dict[str, Any],
        manual_context: ManualReadContext, include_items: bool,
    ) -> ResultsCenterSnapshot:
        items = self.review_service.list_items(
            int(session_id),
            session,
            scope="all",
            manual_context=manual_context,
            include_evidence=False,
            cache_items=False,
        )
        items_by_question: dict[str, list[ReviewItem]] = defaultdict(list)
        items_by_student: dict[int, list[ReviewItem]] = defaultdict(list)
        for item in items:
            items_by_question[item.question_id].append(item)
            items_by_student[int(item.student_id)].append(item)

        questions = [
            _question_summary(question_id, question_items)
            for question_id, question_items in items_by_question.items()
        ]
        category_labels: dict[str | None, str] = {}
        students = [
            _student_summary(
                student_id,
                student_items,
                include_items=include_items,
                category_labels=category_labels,
            )
            for student_id, student_items in items_by_student.items()
        ]
        students.sort(
            key=lambda student: (
                student.class_name or "",
                student.student_code or "",
                student.student_name,
                student.student_id,
            )
        )

        complete_students = [
            student
            for student in students
            if student.ungraded_count == 0 and student.failed_count == 0
        ]
        complete_scores = [
            student.current_score
            for student in complete_students
        ]
        # 组条目可能是整组唯一的记录。按实际组员排除拆分项，合并分只计一次。
        grouped_members = {
            member for item in items if item.metadata.get("combined_group_id") is not None
            for member in item.metadata["combined_group_members"]
        }
        summary = ResultsCenterSummary(
            student_count=len(students),
            complete_student_count=len(complete_students),
            average_sample_count=len(complete_scores),
            average_score=_average(complete_scores),
            highest_score=max(complete_scores) if complete_scores else None,
            lowest_score=min(complete_scores) if complete_scores else None,
            max_score=sum(q.max_score for q in questions if q.question_id not in grouped_members),
            ungraded_item_count=sum(q.ungraded_count for q in questions),
            failed_item_count=sum(q.failed_count for q in questions),
            needs_review_item_count=sum(q.needs_review_count for q in questions),
            ai_ready_item_count=sum(q.ai_ready_count for q in questions),
            teacher_final_item_count=sum(q.teacher_final_count for q in questions),
        )
        return ResultsCenterSnapshot(
            session_id=int(session_id),
            session_name=str(
                session.get("session_name")
                or session.get("name")
                or ""
            ),
            summary=summary,
            questions=questions,
            students=students,
        )


def _public_item(item: ReviewItem, category_labels: dict[str | None, str]) -> ResultsCenterItem:
    # The overview needs the saved original only where it differs from the effective score.
    ai_score = item.metadata.get("ai_score_awarded")
    return ResultsCenterItem(
        review_item_id=item.review_item_id,
        question_id=item.question_id,
        score_awarded=(
            float(item.score_awarded)
            if item.score_awarded is not None
            else None
        ),
        max_score=float(item.max_score),
        score_status=item.score_status,
        score_source=item.score_source,
        confidence_score=(
            float(item.confidence_score)
            if item.confidence_score is not None
            else None
        ),
        needs_review=bool(item.needs_review),
        review_reason=_review_reason(item, category_labels),
        result_id=item.result_id,
        detail_id=item.detail_id,
        ai_score_awarded=ai_score if ai_score != item.score_awarded else None,
        alternative_solution_detected=(
            item.question_type not in {"choice", "fill_blank"}
            and item.metadata.get("alternative_solution_detected") is True
        ),
        combined_group=item.metadata.get("combined_group_id") is not None,
        combined_group_members=list(item.metadata.get("combined_group_members") or []),
    )


def _review_reason(item: ReviewItem, category_labels: dict[str | None, str]) -> str | None:
    if not item.needs_review:
        return None
    category = item.error_category
    if category not in category_labels:
        category_labels[category] = display_error_category(category)
    for value in (
        category_labels[category],
        item.error_summary,
        item.deduction_reason,
    ):
        reason = _clean_text(value)
        if reason is not None:
            return reason
    if item.score_status == "ungraded":
        return "尚未评分"
    if item.score_status == "failed":
        return "评分结果需要处理"
    if item.score_status == "ai_review":
        return "AI 置信度较低，建议复核"
    return "需要人工复核"


def _question_summary(
    question_id: str,
    items: list[ReviewItem],
) -> ResultsCenterQuestion:
    statuses = Counter(item.score_status for item in items)
    scored = [
        float(item.score_awarded)
        for item in items
        if _is_scored(item)
    ]
    return ResultsCenterQuestion(
        question_id=question_id,
        max_score=max(
            (float(item.max_score) for item in items),
            default=0.0,
        ),
        total_count=len(items),
        ungraded_count=statuses["ungraded"],
        failed_count=statuses["failed"],
        needs_review_count=statuses["ai_review"],
        ai_ready_count=statuses["ai_ready"],
        teacher_final_count=statuses["teacher_final"],
        average_score=_average(scored),
        combined_group=any(item.metadata.get("combined_group_id") is not None for item in items),
    )


def _student_summary(
    student_id: int,
    items: list[ReviewItem],
    *, include_items: bool, category_labels: dict[str | None, str],
) -> ResultsCenterStudent:
    identity = items[0]
    statuses = Counter(item.score_status for item in items)
    ungraded_count = statuses["ungraded"]
    failed_count = statuses["failed"]
    needs_review_count = statuses["ai_review"]
    if failed_count:
        status = "failed"
    elif ungraded_count:
        status = "incomplete"
    elif needs_review_count:
        status = "needs_review"
    else:
        status = "complete"
    return ResultsCenterStudent(
        student_id=int(student_id),
        student_code=identity.student_code,
        student_name=identity.student_name,
        class_name=identity.class_name,
        pinyin_initials=student_name_initials(identity.student_name),
        pinyin_full=student_name_pinyin(identity.student_name),
        current_score=sum(
            float(item.score_awarded)
            for item in items
            if _is_scored(item)
        ),
        max_score=sum(float(item.max_score) for item in items),
        ungraded_count=ungraded_count,
        failed_count=failed_count,
        needs_review_count=needs_review_count,
        status=status,
        items=[_public_item(item, category_labels) for item in items] if include_items else [],
    )


def _is_scored(item: ReviewItem) -> bool:
    return (
        item.score_awarded is not None
        and item.score_status not in {"ungraded", "failed"}
    )


def _average(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _clean_text(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None
