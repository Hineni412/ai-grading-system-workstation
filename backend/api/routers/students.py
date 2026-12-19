from __future__ import annotations

import pickle
from pathlib import Path

from fastapi import APIRouter, Depends, Query, Request, Response

from backend.api.app import ApiError, ErrorResponse
from backend.api.dependencies import (
    get_diagnosis_profile_service,
    get_grading_db,
    get_reports_dir,
    get_question_bank_db_path,
    get_student_repository,
    get_student_roster_module,
    get_job_manager,
)
from backend.api.schemas.students import (
    StudentDeleteResponse,
    StudentDeletionImpactResponse,
    StudentImportCommitRequest,
    StudentImportCommitResponse,
    StudentImportPreviewResponse,
    StudentKeyStepRepeatsResponse,
    StudentListItemResponse,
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
from backend.name_pinyin import student_name_initials, student_name_pinyin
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
from backend.students.exam_evidence import apply_original_availability, student_key_step_pages
from backend.students.cause_review import ReviewError, read_review, saved_review
from integration.diagnosis_profile_service import DiagnosisProfileService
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
    job = manager.submit("wrong_question_export", body.model_dump())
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
    items = [
        StudentListItemResponse(
            **_student_response(row).model_dump(),
            pinyin_initials=student_name_initials(row["name"]),
            pinyin_full=student_name_pinyin(row["name"]),
        )
        for row in students.list_students()
    ]
    return StudentListResponse(items=items, total=len(items))


@router.get(
    "/students/workspace",
    response_model=StudentWorkspaceResponse,
)
def get_student_workspace(
    search: str = Query(default="", max_length=200),
    student_id: int | None = Query(default=None, ge=1),
    class_name: str = Query(default="", max_length=200),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=100, ge=1, le=200),
    roster: StudentRosterModule = Depends(get_student_roster_module),
) -> StudentWorkspaceResponse:
    workspace = roster.workspace(
        search=search,
        student_id=student_id,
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
            request.model_dump(include={"items"})["items"],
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
    # This write just changed the roster. Validate its fresh rows in one
    # pass and avoid compressing another copy of the entire class list.
    return StudentUpsertResponse.model_validate({
        **result,
        "items": students.list_students(cache_result=False),
    })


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
    "/students/{student_id}/key-step-repeats",
    response_model=StudentKeyStepRepeatsResponse,
    responses={404: {"model": ErrorResponse, "description": "Student not found"}},
)
def get_student_key_step_repeats(
    student_id: int,
    curriculum_volume_id: str | None = Query(default=None, max_length=100),
    service: DiagnosisProfileService = Depends(get_diagnosis_profile_service),
) -> StudentKeyStepRepeatsResponse:
    saved = None
    if curriculum_volume_id and service.question_bank_db_path.is_file():
        saved = service._read_semester_publication(
            lambda store, revision: store.read_response(
                curriculum_volume_id, f"student-key-steps:{student_id}", revision,
                allow_stale=False),
            volume_id=curriculum_volume_id,
        )
    if saved is not None:
        detail = pickle.loads(saved[0])
    if saved is None or "trace" not in detail:
        db = service.db
        student = next((row for row in db.students.list_students() if row["id"] == student_id), None)
        if student is None:
            raise ApiError(404, "student_not_found", "Student not found", {"student_id": student_id})
        sessions = [row["id"] for row in db.sessions.list_grading_sessions()
                    if curriculum_volume_id is None or row.get("curriculum_volume_id") == curriculum_volume_id]
        rows = db.results.get_active_assessment_evidence(
            student_ids=[student_id], session_ids=sessions) if sessions else []
        _, detail = next(student_key_step_pages(service, curriculum_volume_id, [student], rows))
    apply_original_availability(detail, service.db.db_path.parent.parent)
    return StudentKeyStepRepeatsResponse.model_validate(detail)


@router.get("/students/{student_id}/recurring-causes")
def get_recurring_causes(
    student_id: int, response: Response, curriculum_volume_id: str = Query(min_length=1, max_length=100),
    service: DiagnosisProfileService = Depends(get_diagnosis_profile_service),
    reports: Path = Depends(get_reports_dir),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    try:
        review = read_review(service.db, service.data_root, reports, service.question_bank_db_path,
                             student_id, curriculum_volume_id)
        return saved_review(service.data_root, review)
    except ReviewError as exc:
        raise ApiError(409, "cause_review_unavailable", str(exc)) from exc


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
