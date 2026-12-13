from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from backend.analytics import SessionAnalysisService
from backend.api.dependencies import get_grading_db, get_session_analysis_service
from backend.api.routers.sessions import _require_session
from backend.api.schemas.analytics import (
    AnalysisScope,
    QuestionAnalysisItem,
    QuestionAnalysisListResponse,
    StudentAnalysisItem,
    StudentAnalysisListResponse,
)
from backend.repositories.access import GradingRepositoryAccess
from backend.files.session_originals import originals_state

router = APIRouter(prefix="/api", tags=["analytics"])

OptionalTextQuery = Annotated[
    str | None,
    Query(min_length=1, pattern=r"\S"),
]


@router.get(
    "/sessions/{session_id}/analysis/questions",
    response_model=QuestionAnalysisListResponse,
)
def list_question_analysis(
    session_id: int,
    class_name: OptionalTextQuery = None,
    question_id: OptionalTextQuery = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    service: SessionAnalysisService = Depends(get_session_analysis_service),
) -> QuestionAnalysisListResponse:
    session = _require_session(db.sessions, session_id)
    clean_class_name = _clean_optional_text(class_name)
    clean_question_id = _clean_optional_text(question_id)
    rows = service.list_questions(session_id, class_name=clean_class_name, session=session)
    if clean_question_id is not None:
        rows = [row for row in rows if row.question_id == clean_question_id]
    total = len(rows)
    offset = (page - 1) * page_size
    return QuestionAnalysisListResponse(
        scope=AnalysisScope(
            session_id=session_id,
            class_name=clean_class_name,
            question_id=clean_question_id,
        ),
        classes=db.results.get_session_classes(session_id),
        items=[
            QuestionAnalysisItem.model_validate(row, from_attributes=True)
            for row in rows[offset : offset + page_size]
        ],
        total=total,
        page=page,
        page_size=page_size,
        total_pages=_total_pages(total, page_size),
    )


@router.get(
    "/sessions/{session_id}/analysis/questions/{question_id}/students",
    response_model=StudentAnalysisListResponse,
)
def list_student_analysis(
    session_id: int,
    question_id: Annotated[str, Path(min_length=1, pattern=r"\S")],
    class_name: OptionalTextQuery = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    service: SessionAnalysisService = Depends(get_session_analysis_service),
) -> StudentAnalysisListResponse:
    session = _require_session(db.sessions, session_id)
    clean_question_id = question_id.strip()
    clean_class_name = _clean_optional_text(class_name)
    rows = service.list_students(
        session_id,
        clean_question_id,
        class_name=clean_class_name,
        session=session,
    )
    total = len(rows)
    offset = (page - 1) * page_size
    items = []
    page_rows = rows[offset : offset + page_size]
    originals_available = bool(page_rows) and originals_state(
        db.db_path.parent.parent, session_id
    ) not in {"clearing", "cleared"}
    for row in page_rows:
        evidence_url = (
            f"/api/sessions/{session_id}/results/{row.result_id}"
            f"/details/{row.detail_id}/crop"
        ) if originals_available else None
        items.append(StudentAnalysisItem(
            result_id=row.result_id, detail_id=row.detail_id, student_id=row.student_id,
            student_code=row.student_code, student_name=row.student_name, class_name=row.class_name,
            question_id=row.question_id, score_awarded=row.score_awarded, max_score=row.max_score,
            deduction_amount=row.deduction_amount, deduction_reason=row.deduction_reason,
            needs_review=row.needs_review, evidence_url=evidence_url,
        ))
    return StudentAnalysisListResponse(
        scope=AnalysisScope(
            session_id=session_id,
            class_name=clean_class_name,
            question_id=clean_question_id,
        ),
        items=items,
        total=total,
        page=page,
        page_size=page_size,
        total_pages=_total_pages(total, page_size),
    )


def _clean_optional_text(value: str | None) -> str | None:
    return value.strip() if value is not None else None


def _total_pages(total: int, page_size: int) -> int:
    return (total + page_size - 1) // page_size
