from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Query, Request

from backend.files.session_originals import originals_state
from backend.api.app import ApiError, ErrorResponse
from backend.error_causes import display_error_category
from backend.api.dependencies import (
    get_grading_db,
    get_question_bank_db_path,
    get_student_repository,
    get_student_roster_module,
    get_job_manager,
)
from backend.api.schemas.students import (
    StudentDeleteResponse,
    StudentDeletionImpactResponse,
    StudentExamResultItem,
    StudentExamResultSession,
    StudentExamResultsResponse,
    StudentImportCommitRequest,
    StudentImportCommitResponse,
    StudentImportPreviewResponse,
    StudentKeyStepRepeatsResponse,
    StudentListResponse,
    StudentMutationResponse,
    StudentResponse,
    StudentUpdateRequest,
    StudentUpsertRequest,
    StudentUpsertResponse,
    StudentWorkspaceResponse,
    WrongQuestionBookPreviewRequest,
    WrongQuestionBookSubmitRequest,
)
from backend.repositories.access import GradingRepositoryAccess
from backend.repositories.students import StudentRecord, StudentRepositoryGateway
from backend.students import (
    StudentBackupFailed,
    StudentCodeConflict,
    StudentDeleteFailed,
    StudentGradingActive,
    StudentRosterConflict,
    StudentRosterError,
    StudentRosterModule,
    StudentRosterNotFound,
)
from backend.students.exam_evidence import student_exam_evidence
from backend.students.wrong_question_book import build_wrong_question_books
from backend.jobs.manager import JobManager
from backend.api.schemas.jobs import JobResponse
from backend.api.routers.jobs import _job_response

router = APIRouter(prefix="/api", tags=["students"])


@router.post("/students/wrong-question-books/preview")
def preview_wrong_question_books(
    body: WrongQuestionBookPreviewRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
) -> dict:
    try:
        plan = build_wrong_question_books(db, question_bank_db_path, body.student_ids,
                                         body.curriculum_volume_id, body.session_ids, body.scope_keys,
                                         filter_current_needs=body.filter_current_needs)
    except ValueError as exc:
        raise ApiError(422, "wrong_question_scope_invalid", str(exc)) from exc
    return {key: value for key, value in plan.items() if key != "books"}


@router.post("/students/wrong-question-books", response_model=JobResponse, status_code=202)
def submit_wrong_question_books(
    body: WrongQuestionBookSubmitRequest,
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    # Replay the exact submitted scope even if marks/roster changed after submission.
    payload = body.model_dump()
    payload["client_request_token"] = uuid.uuid4().hex
    try:
        job, _created = manager.submit_idempotent_export("wrong_question_export", payload)
    except ValueError as exc:
        raise ApiError(409, "wrong_question_request_conflict", str(exc)) from exc
    return _job_response(job)


def _student_response(row: dict) -> StudentResponse:
    return StudentResponse(
        id=int(row["id"]),
        student_code=str(row["student_code"]),
        name=str(row["name"]),
        class_name=row.get("class_name"),
        created_at=row.get("created_at"),
    )

@router.get("/students", response_model=StudentListResponse)
def list_students(
    students: StudentRepositoryGateway = Depends(get_student_repository),
) -> StudentListResponse:
    items = [_student_response(row) for row in students.list_students()]
    return StudentListResponse(items=items, total=len(items))


@router.get(
    "/students/workspace",
    response_model=StudentWorkspaceResponse,
)
def get_student_workspace(
    search: str = Query(default="", max_length=200),
    class_name: str = Query(default="", max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=200),
    roster: StudentRosterModule = Depends(get_student_roster_module),
) -> StudentWorkspaceResponse:
    workspace = roster.workspace(
        search=search,
        class_name=class_name,
        page=page,
        page_size=page_size,
    )
    return StudentWorkspaceResponse.model_validate(workspace.to_dict())


@router.post(
    "/students/import/preview",
    response_model=StudentImportPreviewResponse,
)
async def preview_student_import(
    request: Request,
    filename: str = Query(min_length=1, max_length=255),
    student_code_column: str | None = Query(default=None, max_length=255),
    name_column: str | None = Query(default=None, max_length=255),
    class_name_column: str | None = Query(default=None, max_length=255),
    roster: StudentRosterModule = Depends(get_student_roster_module),
) -> StudentImportPreviewResponse:
    content_length = request.headers.get("content-length")
    try:
        if (
            content_length is not None
            and int(content_length) > roster.max_upload_bytes
        ):
            raise ApiError(
                413,
                "student_roster_too_large",
                "Student roster file is too large",
            )
    except ValueError as exc:
        raise ApiError(
            422,
            "student_roster_invalid_length",
            "Student roster content length is invalid",
        ) from exc
    content = bytearray()
    async for chunk in request.stream():
        content.extend(chunk)
        if len(content) > roster.max_upload_bytes:
            raise ApiError(
                413,
                "student_roster_too_large",
                "Student roster file is too large",
            )
    mapping = {
        "student_code": student_code_column,
        "name": name_column,
        "class_name": class_name_column,
    }
    try:
        preview = roster.preview_import(filename, bytes(content), mapping)
    except StudentRosterError as exc:
        message = (
            "Student roster file is unreadable"
            if exc.code == "student_roster_unreadable"
            else "Student roster preview is invalid"
        )
        raise ApiError(422, exc.code, message) from exc
    return StudentImportPreviewResponse.model_validate(preview.to_dict())


@router.post(
    "/students/import/commit",
    response_model=StudentImportCommitResponse,
    responses={
        409: {
            "model": ErrorResponse,
            "description": "Student roster changed after preview",
        }
    },
)
def commit_student_import(
    request: StudentImportCommitRequest,
    roster: StudentRosterModule = Depends(get_student_roster_module),
) -> StudentImportCommitResponse:
    try:
        result = roster.commit_import(
            request.expected_revision,
            [item.model_dump() for item in request.items],
        )
    except StudentRosterConflict as exc:
        raise ApiError(
            409,
            exc.code,
            "Student roster changed; preview it again",
        ) from exc
    except StudentRosterError as exc:
        raise ApiError(
            422,
            exc.code,
            "Student roster import is invalid",
        ) from exc
    return StudentImportCommitResponse.model_validate(result.to_dict())


@router.post("/students", response_model=StudentUpsertResponse, status_code=201)
def upsert_students(
    request: StudentUpsertRequest,
    students: StudentRepositoryGateway = Depends(get_student_repository),
) -> StudentUpsertResponse:
    result = students.upsert_students(
        [
            StudentRecord(
                student_code=item.student_code,
                name=item.name,
                class_name=item.class_name,
            )
            for item in request.items
        ]
    )
    items = [_student_response(row) for row in students.list_students()]
    return StudentUpsertResponse(
        inserted=int(result["inserted"]),
        updated=int(result["updated"]),
        total=int(result["total"]),
        items=items,
    )


@router.patch(
    "/students/{student_id}",
    response_model=StudentMutationResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Student not found"},
        409: {"model": ErrorResponse, "description": "Student roster conflict"},
    },
)
def update_student(
    student_id: int,
    request: StudentUpdateRequest,
    roster: StudentRosterModule = Depends(get_student_roster_module),
) -> StudentMutationResponse:
    try:
        result = roster.update_student(
            int(student_id),
            request.expected_revision,
            request.model_dump(exclude={"expected_revision"}),
        )
    except StudentRosterNotFound as exc:
        raise ApiError(
            404,
            exc.code,
            "Student not found",
            {"student_id": int(student_id)},
        ) from exc
    except StudentCodeConflict as exc:
        raise ApiError(
            409,
            exc.code,
            "Student code already exists",
            {"student_code": request.student_code, "student_id": int(student_id)},
        ) from exc
    except StudentRosterConflict as exc:
        raise ApiError(
            409,
            exc.code,
            "Student roster changed; refresh it and try again",
        ) from exc
    except StudentRosterError as exc:
        raise ApiError(422, exc.code, "Student update is invalid") from exc
    return StudentMutationResponse.model_validate(result.to_dict())


@router.get(
    "/students/{student_id}/exam-results",
    response_model=StudentExamResultsResponse,
    responses={404: {"model": ErrorResponse, "description": "Student not found"}},
)
def get_student_exam_results(
    student_id: int,
    only_deducted: bool = Query(default=True),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    curriculum_volume_id: str | None = Query(default=None, max_length=100),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    students: StudentRepositoryGateway = Depends(get_student_repository),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
) -> StudentExamResultsResponse:
    student_row = next(
        (
            row
            for row in students.list_students()
            if int(row["id"]) == int(student_id)
        ),
        None,
    )
    if student_row is None:
        raise ApiError(
            404,
            "student_not_found",
            "Student not found",
            {"student_id": int(student_id)},
        )
    rows = student_exam_evidence(db, question_bank_db_path, [int(student_id)], curriculum_volume_id)
    if only_deducted:
        rows = [row for row in rows if row.get("is_deducted")]

    sessions: dict[int, dict[str, Any]] = {}
    for row in rows:
        session_id = int(row["session_id"])
        result_id = int(row["result_id"])
        detail_id = int(row["detail_id"])
        bucket = sessions.setdefault(
            session_id,
            {
                "session_id": session_id,
                "session_name": str(row.get("session_name") or ""),
                "graded_at": row.get("graded_at"),
                "exam_created_at": row.get("exam_created_at"),
                "result_id": result_id,
                "student_score": float(row.get("student_score") or 0.0),
                "total_score": float(row.get("total_score") or 0.0),
                "items": [],
            },
        )
        bucket["items"].append(
            StudentExamResultItem(
                detail_id=detail_id,
                question_id=str(row.get("question_id") or ""),
                bank_question_id=row.get("bank_question_id"),
                score_awarded=float(row['score_awarded']) if row.get('score_awarded') is not None else None,
                max_score=row.get("max_score"),
                deduction_amount=row.get("deduction_amount"),
                deduction_reason=row.get("deduction_reason"),
                error_category=(
                    display_error_category(row.get("error_category")) or None
                ),
                error_summary=row.get("error_summary"),
                evidence_url=row.get('diagnosis_evidence_url') or (
                    f"/api/sessions/{session_id}/results/{result_id}"
                    f"/details/{detail_id}/crop"
                ) if originals_state(db.db_path.parent.parent, session_id) not in {"clearing", "cleared"} else None,
            )
        )
    ordered = sorted(
        sessions.values(),
        key=lambda bucket: (
            str(bucket.get("graded_at") or bucket.get("exam_created_at") or ""),
            int(bucket["session_id"]),
        ),
        reverse=True,
    )
    total = len(ordered)
    offset = (page - 1) * page_size
    from backend.step_diagnosis import build_session_step_diagnosis
    for bucket in ordered[offset : offset + page_size]:
        diagnosis = build_session_step_diagnosis(
            db, bucket["session_id"], student_ids=[int(student_id)],
            question_bank_path=question_bank_db_path,
        )
        items = diagnosis.students.get(int(student_id), {})
        for item in bucket["items"]:
            item.step_diagnosis = items.get(item.question_id)
    return StudentExamResultsResponse(
        student=_student_response(student_row),
        sessions=[
            StudentExamResultSession(**bucket)
            for bucket in ordered[offset : offset + page_size]
        ],
        total_sessions=total,
        page=page,
        page_size=page_size,
        total_pages=(total + page_size - 1) // page_size,
    )


@router.get(
    "/students/{student_id}/key-step-repeats",
    response_model=StudentKeyStepRepeatsResponse,
    responses={404: {"model": ErrorResponse, "description": "Student not found"}},
)
def get_student_key_step_repeats(
    student_id: int,
    curriculum_volume_id: str | None = Query(default=None, max_length=100),
    only_deducted: bool = Query(default=True),
    page_size: int = Query(default=10, ge=1, le=100),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    students: StudentRepositoryGateway = Depends(get_student_repository),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
) -> StudentKeyStepRepeatsResponse:
    student_row = next(
        (row for row in students.list_students() if int(row["id"]) == int(student_id)),
        None,
    )
    if student_row is None:
        raise ApiError(404, "student_not_found", "Student not found", {"student_id": int(student_id)})
    rows = student_exam_evidence(db, question_bank_db_path, [int(student_id)], curriculum_volume_id)
    session_ids = sorted({int(row["session_id"]) for row in rows})
    evidence_rows = [row for row in rows if row.get("is_deducted")] if only_deducted else rows
    evidence_sessions = {
        int(row["session_id"]): row
        for row in evidence_rows
    }
    ordered_sessions = sorted(
        evidence_sessions.values(),
        key=lambda row: (
            str(row.get("graded_at") or row.get("exam_created_at") or ""),
            int(row["session_id"]),
        ),
        reverse=True,
    )
    session_pages = {
        int(row["session_id"]): index // page_size + 1
        for index, row in enumerate(ordered_sessions)
    }
    from backend.step_diagnosis import (
        build_session_step_diagnosis,
        collect_student_key_step_repeats,
        collect_student_stuck_chains,
    )
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume
    diagnoses = [
        build_session_step_diagnosis(
            db, session_id, student_ids=[int(student_id)],
            question_bank_path=question_bank_db_path,
        )
        for session_id in session_ids
    ]
    repeats = collect_student_key_step_repeats(diagnoses, int(student_id))
    volume = curriculum_volume(volume_id=curriculum_volume_id) if curriculum_volume_id else None
    chains = collect_student_stuck_chains(
        diagnoses, int(student_id), int(volume["order"]) if volume else None,
    )
    for entries in (repeats["repeated"], repeats["singles"], chains["nodes"]):
        for entry in entries:
            for item in entry["items"]:
                item["evidence_page"] = session_pages.get(int(item["session_id"]))
    return StudentKeyStepRepeatsResponse(
        student=_student_response(student_row), **repeats, chains=chains,
    )


@router.get(
    "/students/{student_id}/deletion-impact",
    response_model=StudentDeletionImpactResponse,
    responses={404: {"model": ErrorResponse, "description": "Student not found"}},
)
def get_student_deletion_impact(
    student_id: int,
    roster: StudentRosterModule = Depends(get_student_roster_module),
) -> StudentDeletionImpactResponse:
    try:
        impact = roster.deletion_impact(int(student_id))
    except StudentRosterNotFound as exc:
        raise ApiError(
            404,
            exc.code,
            "Student not found",
            {"student_id": int(student_id)},
        ) from exc
    return StudentDeletionImpactResponse.model_validate(impact.to_dict())


@router.delete(
    "/students/{student_id}",
    response_model=StudentDeleteResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Student not found"},
        409: {
            "model": ErrorResponse,
            "description": "Student roster changed or grading is still active",
        },
        500: {"model": ErrorResponse, "description": "Student deletion failed"},
    },
)
def delete_student(
    student_id: int,
    expected_revision: str = Query(min_length=1, max_length=256),
    confirmed: bool = Query(),
    roster: StudentRosterModule = Depends(get_student_roster_module),
) -> StudentDeleteResponse:
    try:
        result = roster.delete_student(
            int(student_id),
            expected_revision,
            confirmed=confirmed,
        )
    except StudentRosterNotFound as exc:
        raise ApiError(
            404,
            exc.code,
            "Student not found",
            {"student_id": int(student_id)},
        ) from exc
    except StudentRosterConflict as exc:
        raise ApiError(
            409,
            exc.code,
            "Student roster changed; refresh the impact before deleting",
        ) from exc
    except StudentGradingActive as exc:
        raise ApiError(
            409,
            exc.code,
            "Wait for grading to finish before deleting this student",
        ) from exc
    except StudentBackupFailed as exc:
        raise ApiError(
            500,
            exc.code,
            "Student backup failed; no student data was deleted",
        ) from exc
    except StudentDeleteFailed as exc:
        raise ApiError(
            500,
            exc.code,
            "Student deletion failed; no student data was changed",
        ) from exc
    except StudentRosterError as exc:
        raise ApiError(422, exc.code, "Student deletion is not confirmed") from exc
    return StudentDeleteResponse.model_validate(result.to_dict())
