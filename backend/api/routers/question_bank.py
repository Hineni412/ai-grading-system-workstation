from __future__ import annotations

import errno
import json
import uuid
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Any, Literal, Mapping, NoReturn
from sqlite3 import Error as SQLiteError

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse

from backend.api.app import ApiError, ErrorResponse
from backend.api.dependencies import (
    get_data_root,
    get_job_manager,
    get_question_bank_db_path,
    get_question_bank_read_service,
    get_question_bank_write_service,
    get_skill_candidate_service,
    get_taxonomy_review_service,
    get_taxonomy_suggestion_service,
    get_training_criterion_module,
)
from backend.api.routers.jobs import _job_response
from backend.api.schemas.jobs import JobResponse
from backend.api.schemas.question_bank import (
    AnswerDraftJobRequest,
    ClassificationPrepareRequest, ClassificationOrganizeRequest, ClassificationPublishRequest,
    CurriculumCatalog,
    QuestionDetailResponse,
    QuestionErrorPatternEditRequest,
    QuestionFacetsResponse,
    QuestionImportJobSubmitRequest,
    QuestionImportRequestCreate,
    QuestionImportRequestResponse,
    QuestionImportUploadResponse,
    QuestionJobRetryRequest,
    QuestionListItem,
    QuestionListResponse,
    QuestionPaperListItem,
    PaperProofChange,
    PaperReextractChange,
    QuestionPaperListResponse,
    QuestionPaperMetadataUpdateRequest,
    QuestionPaperMetadataWriteResponse,
    QuestionPaperPermanentDeleteImpactRequest,
    QuestionPaperPermanentDeleteImpactResponse,
    QuestionPaperPermanentDeleteRequest,
    QuestionPaperPermanentDeleteResponse,
    QuestionPaperStateChangeRequest,
    ExamReferenceChangeRequest,
    EntranceTrendSubmitRequest,
    QuestionPaperStateWriteResponse,
    QuestionRefListItem,
    QuestionRefListResponse,
    QuestionSolutionEvidenceResponse,
    QuestionTeachingProgressWriteRequest,
    QuestionStateChangeRequest,
    QuestionTaggingJobRequest,
    QuestionRepairJobRequest,
    QuestionPoolTypeJobRequest,
    QuestionPoolTypePublishRequest,
    QuestionTagWriteRequest,
    QuestionTypeWriteRequest,
    QuestionSkillLinkRequest,
    EssayTasksWriteRequest,
    QuestionTaskContext,
    QuestionWriteResponse,
    SimilarQuestionItem,
    SimilarQuestionListResponse,
    SkillCandidateApprovedUpdateRequest,
    SkillCandidateReviewRequest,
    SkillCandidateRunCreateRequest,
    SkillCandidateRunRetryRequest,
    TaxonomyCatalogResponse,
    TaxonomyProposalApplicationRetryRequest,
    TaxonomyProposalListResponse,
    TaxonomyProposalReviewRequest,
    TaxonomyProposalReviewResponse,
    TaxonomyReviewOperationResponse,
    TaxonomyReviewOperationUndoRequest,
    TaxonomySuggestionBatchApplyRequest,
    TaxonomySuggestionBatchPreviewRequest,
    TaxonomySuggestionBatchPreviewResponse,
    TaxonomySuggestionCreateRequest,
    TaxonomySuggestionRetryRequest,
    TaxonomySuggestionRunResponse,
    TaxonomySuggestionStartResponse,
    TrainingCriterionBackfillCreateRequest,
    TrainingCriterionBackfillRetryRequest,
    TrainingCriterionBackfillRunResponse,
    TrainingCriterionBackfillStartResponse,
    TrainingCriterionDraftWriteRequest,
    TrainingCriterionReviewRequest,
    TrainingCriterionVersionResponse,
    TrainingCriterionWorkspaceResponse,
)
from backend.file_access import (
    ControlledFileExpired,
    ControlledFileForbidden,
    ControlledFileTypeError,
)
from question_bank.atomic_files import write_json_atomic
from backend.jobs.manager import JobManager, UnsupportedJobTypeError
from question_bank.services.repair_preview import repair_preview, stored_repair_rows
from backend.jobs.store import (
    JobRecord,
    QuestionRepairPlanConflictError,
    SkillCandidateJobBusyError,
    SkillCandidateJobRequestConflictError,
    TaggingSyncJobRequestConflictError,
    TaxonomySuggestionJobBusyError,
    TaxonomySuggestionJobRequestConflictError,
    repair_request_kind,
)
from question_bank.services.question_read_service import (
    QuestionBankReadService,
    QuestionBankSnapshotBusy,
    QuestionBankSnapshotError,
    QuestionMediaNotFound,
    QuestionReadFilters,
)
from question_bank.services.question_write_service import (
    ConfirmedQuestionTag,
    PaperMetadataConflict,
    PaperMetadataNotFound,
    PaperMetadataUpdate,
    PaperMetadataWriteResult,
    PaperPermanentDeleteConfirmationMismatch,
    PaperPermanentDeleteConflict,
    PaperPermanentDeleteDependencyConflict,
    PaperPermanentDeleteSelection,
    PaperPermanentDeleteStorageIncomplete,
    PaperStateConflict,
    PaperStateNotFound,
    PaperStateWriteResult,
    QuestionBankWriteService,
    QuestionImportStorageForbidden,
    QuestionImportTooLarge,
    QuestionImportTypeNotSupported,
    QuestionImportUploadNotFound,
    QuestionWriteConflict,
    QuestionWriteNotFound,
    QuestionWriteResult,
)
from question_bank.services.taxonomy_review_service import (
    TaxonomyReviewApplicationNotFound,
    TaxonomyReviewRequestConflict,
    TaxonomyReviewScopeUnavailable,
    TaxonomyReviewSelectionInvalid,
    TaxonomyReviewService,
    TaxonomyReviewUndoConflict,
)
from question_bank.services.skill_candidates import (
    SkillCandidateBusy,
    SkillCandidateInvalid,
    SkillCandidateNotFound,
    SkillCandidateRequestConflict,
    SkillCandidateRevisionConflict,
    SkillCandidateService,
    SkillCandidateStale,
)
from question_bank.services.taxonomy_review_suggestions import (
    TaxonomySuggestionInvalid,
    TaxonomySuggestionNotFound,
    TaxonomySuggestionRequestConflict,
    TaxonomySuggestionRevisionConflict,
    TaxonomySuggestionService,
)
from question_bank.solution_evidence.repository import (
    SolutionEvidenceRepository,
)
from question_bank.taxonomy.curriculum_catalog import (
    CurriculumCatalogError,
    curriculum_volume,
    load_curriculum_catalog,
)
from question_bank.taxonomy.governance import (
    TaxonomyProposalNotFound,
    TaxonomyReviewInvalid,
    TaxonomyRevisionConflict,
    TaxonomyStorageError,
    TaxonomyTargetTermNotFound,
    get_taxonomy_governance,
)
from question_bank.training_criteria import (
    CriterionQualityError,
    CriterionRequestConflict,
    CriterionReviewCommand,
    CriterionRevisionConflict,
    CriterionTransitionError,
    CriterionVersionNotFound,
    QuestionAnalysisInput,
    QuestionAnalysisInputLoader,
    TrainingCriterionModule,
)

router = APIRouter(prefix="/api/question-bank", tags=["question-bank"])
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
BINARY_SCHEMA = {"type": "string", "format": "binary"}
QUESTION_IMAGE_CONTENT = {
    media_type: {"schema": BINARY_SCHEMA}
    for media_type in ("image/jpeg", "image/png", "image/webp", "image/bmp")
}
QUESTION_SNAPSHOT_ERROR_RESPONSES = {
    503: {
        "model": ErrorResponse,
        "description": "Question bank snapshot is temporarily unavailable",
    }
}


@router.get('/task-context/{job_id}', response_model=QuestionTaskContext)
def question_task_context(
    job_id: int,
    manager: JobManager = Depends(get_job_manager),
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> QuestionTaskContext:
    job = manager.get(job_id)
    if job is None or job.job_type not in {
        'question_import', 'tagging_sync', 'question_bank_repair',
        'criterion_backfill', 'knowledge_link', 'answer_draft',
    }:
        raise ApiError(404, 'question_task_not_found', '题库任务不存在', {})

    def ids(value: object) -> list[int]:
        return [item for item in value if type(item) is int and item > 0] if isinstance(value, list) else []

    paper_ids = ids(job.payload.get('paper_ids')) or ids(job.result.get('imported_paper_ids'))
    if type(job.payload.get('paper_id')) is int and job.payload['paper_id'] > 0:
        paper_ids.append(job.payload['paper_id'])
    question_ids = [] if paper_ids else (
        ids(job.payload.get('question_ids'))
        or ids(job.result.get('successful_question_ids')) + ids(job.result.get('failed_question_ids'))
    )
    if type(job.payload.get('question_id')) is int and job.payload['question_id'] > 0 and not paper_ids:
        question_ids.append(job.payload['question_id'])
    try:
        papers = service.task_papers(question_ids=question_ids, paper_ids=paper_ids)
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    source_filename = None
    if job.job_type == 'question_import':
        source_filename = service.import_task_filename(str(job.payload.get('request_id') or ''))
    return QuestionTaskContext(papers=papers, source_filename=source_filename)

QUESTION_WRITE_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Question not found"},
    409: {"model": ErrorResponse, "description": "Question state conflict"},
}
PAPER_METADATA_WRITE_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Paper not found"},
    409: {"model": ErrorResponse, "description": "Paper metadata conflict"},
    422: {"model": ErrorResponse, "description": "Paper metadata is invalid"},
}
PAPER_STATE_WRITE_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Paper not found"},
    409: {"model": ErrorResponse, "description": "Paper state conflict"},
    422: {"model": ErrorResponse, "description": "Paper state is invalid"},
}
TAXONOMY_READ_ERROR_RESPONSES = {
    503: {
        "model": ErrorResponse,
        "description": "Taxonomy storage is temporarily unavailable",
    },
}
TAXONOMY_REVIEW_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Taxonomy proposal not found"},
    409: {"model": ErrorResponse, "description": "Taxonomy state conflict"},
    422: {"model": ErrorResponse, "description": "Taxonomy review is invalid"},
    **TAXONOMY_READ_ERROR_RESPONSES,
}
TAXONOMY_SUGGESTION_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Suggestion run not found"},
    409: {"model": ErrorResponse, "description": "Taxonomy state conflict"},
    422: {"model": ErrorResponse, "description": "Suggestion request is invalid"},
    **TAXONOMY_READ_ERROR_RESPONSES,
}
SKILL_CANDIDATE_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Skill candidate not found"},
    409: {"model": ErrorResponse, "description": "Skill candidate state conflict"},
    422: {"model": ErrorResponse, "description": "Skill candidate request is invalid"},
    **TAXONOMY_READ_ERROR_RESPONSES,
    **QUESTION_SNAPSHOT_ERROR_RESPONSES,
}
CRITERION_WRITE_ERROR_RESPONSES = {
    404: {
        "model": ErrorResponse,
        "description": "Question or criterion version not found",
    },
    409: {
        "model": ErrorResponse,
        "description": "Criterion version changed",
    },
    422: {
        "model": ErrorResponse,
        "description": "Criterion decision is invalid",
    },
}


@router.get("/curriculum", response_model=CurriculumCatalog)
def get_curriculum(
    include_knowledge_points: Annotated[bool, Query()] = True,
) -> CurriculumCatalog:
    try:
        payload = load_curriculum_catalog()
    except CurriculumCatalogError as exc:
        raise ApiError(
            503,
            "curriculum_catalog_unavailable",
            "Curriculum catalog is temporarily unavailable",
        ) from exc
    if not include_knowledge_points:
        payload = {
            **payload,
            "volumes": [
                {
                    **volume,
                    "chapters": [
                        {
                            **chapter,
                            "sections": [
                                {**section, "knowledge_points": []}
                                for section in chapter["sections"]
                            ],
                        }
                        for chapter in volume["chapters"]
                    ],
                }
                for volume in payload["volumes"]
            ],
        }
    return CurriculumCatalog(**payload)


@router.get(
    "/taxonomy/catalog",
    response_model=TaxonomyCatalogResponse,
    responses=TAXONOMY_READ_ERROR_RESPONSES,
)
def get_taxonomy_catalog() -> TaxonomyCatalogResponse:
    governance = get_taxonomy_governance()
    try:
        payload = governance.catalog()
    except (TaxonomyStorageError, OSError, TimeoutError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomyCatalogResponse(**payload)


@router.get("/standard-summary", responses=QUESTION_SNAPSHOT_ERROR_RESPONSES)
def get_standard_summary(
    curriculum_volume_id: Annotated[str, Query(min_length=1)],
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> dict[str, Any]:
    try:
        return service.standard_summary(curriculum_volume_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)


def json_bytes(payload: Any) -> bytes:
    """Encode a payload exactly like FastAPI's JSONResponse."""
    from fastapi.encoders import jsonable_encoder
    import json

    return json.dumps(
        jsonable_encoder(payload),
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")


@router.get("/skill-index", responses=QUESTION_SNAPSHOT_ERROR_RESPONSES)
def get_skill_index(
    curriculum_volume_id: Annotated[str, Query(min_length=1)],
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> Response:
    try:
        content = json_bytes(service.skill_index(curriculum_volume_id))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    return Response(content=content, media_type="application/json")


@router.get("/exam-reference")
def get_exam_reference(
    curriculum_volume_id: str | None = None,
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> dict[str, Any]:
    try:
        return service.entrance_exam_profile(curriculum_volume_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/entrance-profile")
def get_entrance_profile(
    curriculum_volume_id: Annotated[str, Query(min_length=1)],
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> dict[str, Any]:
    try:
        return service.entrance_profile(curriculum_volume_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/entrance-trends")
def get_entrance_trends(
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
    manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    from question_bank.services.entrance_trends import read_report
    try:
        return read_report(service, manager)
    except ValueError as exc:
        raise ApiError(422, "entrance_trend_invalid", str(exc)) from exc


@router.post("/entrance-trends/prepare")
def prepare_entrance_trends(
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> dict[str, Any]:
    from question_bank.services.ai_tagging_service import AITaggingService
    from question_bank.services.entrance_trends import prepare_report
    gateway = AITaggingService()
    try:
        return prepare_report(service, model=str(gateway.model), configured=not gateway.mock_mode)
    except ValueError as exc:
        raise ApiError(422, "entrance_trend_invalid", str(exc)) from exc


@router.post("/entrance-trends/jobs", response_model=JobResponse, status_code=202)
def submit_entrance_trends(
    body: EntranceTrendSubmitRequest,
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    from question_bank.services.entrance_trends import submit_report
    try:
        return _job_response(submit_report(service, manager, body.request_id))
    except UnsupportedJobTypeError as exc:
        raise ApiError(503, "job_type_not_supported", "趋势分析任务暂不可用") from exc
    except ValueError as exc:
        raise ApiError(409, "entrance_trend_changed", str(exc)) from exc


@router.get("/entrance-profile/correspondence")
def get_entrance_correspondence(
    question_id: Annotated[int, Query(gt=0)],
    tier: Annotated[str, Query(min_length=1, max_length=1)],
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> dict[str, Any]:
    try:
        return service.entrance_correspondence(question_id, tier)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/entrance-profile/same-type")
def get_entrance_same_type(
    question_id: Annotated[int, Query(gt=0)],
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> dict[str, Any]:
    try:
        return service.entrance_same_type(question_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch("/papers/{paper_id}/exam-reference")
def set_exam_reference(
    paper_id: int,
    body: ExamReferenceChangeRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> dict[str, Any]:
    try:
        return service.set_exam_reference(paper_id, expected_updated_at=body.expected_updated_at, starred=body.starred)
    except PaperMetadataNotFound as exc:
        raise ApiError(404, "paper_not_found", "试卷不存在") from exc
    except PaperMetadataConflict as exc:
        raise ApiError(409, "paper_metadata_conflict", "试卷已更新，已刷新卡片，请重试", {"current_updated_at": exc.current_updated_at}) from exc
    except ValueError as exc:
        raise ApiError(422, "exam_reference_invalid", str(exc)) from exc


@router.get("/chapter-exam-profile", responses=QUESTION_SNAPSHOT_ERROR_RESPONSES)
def get_chapter_exam_profile(
    curriculum_volume_id: Annotated[str, Query(min_length=1)],
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> Response:
    try:
        content = json_bytes(service.chapter_exam_profile(curriculum_volume_id))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    return Response(content=content, media_type="application/json")


@router.get("/skill-gaps", responses=SKILL_CANDIDATE_ERROR_RESPONSES)
def get_skill_gaps(
    curriculum_volume_id: Annotated[str, Query(min_length=1)],
    service: SkillCandidateService = Depends(get_skill_candidate_service),
) -> dict[str, Any]:
    try:
        return service.gap_preview(curriculum_volume_id)
    except SkillCandidateInvalid as exc:
        raise ApiError(
            422, "skill_candidate_invalid", "Skill gap request is invalid"
        ) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    except (OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)


@router.post(
    "/skill-candidate-runs",
    status_code=202,
    responses=SKILL_CANDIDATE_ERROR_RESPONSES,
)
def start_skill_candidate_run(
    body: SkillCandidateRunCreateRequest,
    service: SkillCandidateService = Depends(get_skill_candidate_service),
    manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    token = body.client_request_token.lower()
    try:
        run = service.create_run(
            curriculum_volume_id=body.curriculum_volume_id,
            fingerprint=body.fingerprint,
            request_token=token,
        )
        job, _created = manager.submit_idempotent_skill_candidate(
            {
                "run_id": run["run_id"],
                "operation": "process",
                "client_request_token": token,
            }
        )
    except SkillCandidateRevisionConflict as exc:
        raise ApiError(
            409,
            "skill_candidate_revision_conflict",
            "Skill gaps changed; refresh the preview and retry",
        ) from exc
    except SkillCandidateBusy as exc:
        raise ApiError(
            409,
            "skill_candidate_busy",
            "Another skill candidate run is still active",
        ) from exc
    except SkillCandidateRequestConflict as exc:
        raise ApiError(
            409,
            "skill_candidate_request_conflict",
            "This request token was already used",
        ) from exc
    except SkillCandidateJobRequestConflictError as exc:
        raise ApiError(
            409,
            "skill_candidate_job_request_conflict",
            "This request token was already used",
        ) from exc
    except SkillCandidateJobBusyError as exc:
        raise ApiError(
            409,
            "skill_candidate_busy",
            "This skill candidate run already has active work",
        ) from exc
    except (SkillCandidateInvalid, ValueError) as exc:
        raise ApiError(
            422,
            "skill_candidate_invalid",
            "Skill candidate request is invalid",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            503,
            "skill_candidate_unavailable",
            "Skill candidate processing is temporarily unavailable",
        ) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    except (OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return {"job": _job_response(job), "run": run}


@router.get(
    "/skill-candidate-runs/{run_id}",
    responses=SKILL_CANDIDATE_ERROR_RESPONSES,
)
def get_skill_candidate_run(
    run_id: str,
    service: SkillCandidateService = Depends(get_skill_candidate_service),
    manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    try:
        run = service.get_run(run_id)
        latest_job = _latest_skill_candidate_job(manager, run_id)
        if (
            run.get("status") in {"queued", "running", "cancelling"}
            and latest_job is not None
            and latest_job.status in {"succeeded", "failed", "cancelled"}
        ):
            run = service.recover_interrupted(
                run_id,
                cancelled=(
                    latest_job.status == "cancelled"
                    or run.get("status") == "cancelling"
                ),
            )
    except SkillCandidateNotFound as exc:
        raise ApiError(
            404,
            "skill_candidate_not_found",
            "Skill candidate run not found",
            {"run_id": run_id},
        ) from exc
    except (OSError, TimeoutError, RuntimeError, ValueError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    if latest_job is not None and latest_job.status in {"queued", "running", "paused"}:
        return {**run, "active_job": _job_response(latest_job)}
    return run


@router.post(
    "/skill-candidate-runs/{run_id}/retry",
    status_code=202,
    responses=SKILL_CANDIDATE_ERROR_RESPONSES,
)
def retry_skill_candidate_run(
    run_id: str,
    body: SkillCandidateRunRetryRequest,
    service: SkillCandidateService = Depends(get_skill_candidate_service),
    manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    token = body.client_request_token.lower()
    try:
        run = service.get_run(run_id)
        if run.get("stale"):
            raise ApiError(
                409,
                "skill_candidate_stale",
                "Knowledge standard changed; start a new candidate run",
            )
        operation = (
            "process"
            if run.get("status") in {"queued", "running"}
            else "retry"
        )
        job, _created = manager.submit_idempotent_skill_candidate(
            {
                "run_id": run["run_id"],
                "operation": operation,
                "client_request_token": token,
            }
        )
    except ApiError:
        raise
    except SkillCandidateNotFound as exc:
        raise ApiError(
            404,
            "skill_candidate_not_found",
            "Skill candidate run not found",
            {"run_id": run_id},
        ) from exc
    except SkillCandidateJobRequestConflictError as exc:
        raise ApiError(
            409,
            "skill_candidate_job_request_conflict",
            "This request token was already used",
        ) from exc
    except SkillCandidateJobBusyError as exc:
        raise ApiError(
            409,
            "skill_candidate_busy",
            "This skill candidate run already has active work",
        ) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "skill_candidate_invalid",
            "Skill candidate retry is invalid",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            503,
            "skill_candidate_unavailable",
            "Skill candidate processing is temporarily unavailable",
        ) from exc
    except (OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return {"job": _job_response(job), "run": run}


@router.post(
    "/skill-candidate-runs/{run_id}/cancel",
    responses=SKILL_CANDIDATE_ERROR_RESPONSES,
)
def cancel_skill_candidate_run(
    run_id: str,
    service: SkillCandidateService = Depends(get_skill_candidate_service),
    manager: JobManager = Depends(get_job_manager),
) -> dict[str, Any]:
    try:
        run = service.cancel_run(run_id)
        for job in _active_skill_candidate_jobs(manager, run_id):
            manager.cancel(job.id)
    except SkillCandidateNotFound as exc:
        raise ApiError(
            404,
            "skill_candidate_not_found",
            "Skill candidate run not found",
            {"run_id": run_id},
        ) from exc
    except (OSError, TimeoutError, RuntimeError, ValueError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return run


@router.get("/skill-candidates/summary", responses=SKILL_CANDIDATE_ERROR_RESPONSES)
def get_skill_candidate_summary(
    curriculum_volume_id: Annotated[str, Query(min_length=1)],
    service: SkillCandidateService = Depends(get_skill_candidate_service),
) -> dict[str, Any]:
    try:
        return service.summary(curriculum_volume_id)
    except SkillCandidateInvalid as exc:
        raise ApiError(
            422, "skill_candidate_invalid", "Skill candidate request is invalid"
        ) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    except (OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)


@router.get("/skill-candidates", responses=SKILL_CANDIDATE_ERROR_RESPONSES)
def list_skill_candidates(
    curriculum_volume_id: Annotated[str, Query(min_length=1)],
    service: SkillCandidateService = Depends(get_skill_candidate_service),
) -> dict[str, Any]:
    try:
        return service.list_candidates(curriculum_volume_id)
    except SkillCandidateInvalid as exc:
        raise ApiError(
            422, "skill_candidate_invalid", "Skill candidate request is invalid"
        ) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    except (OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)


@router.post(
    "/skill-candidates/{suggestion_id}/review",
    responses=SKILL_CANDIDATE_ERROR_RESPONSES,
)
def review_skill_candidate(
    suggestion_id: str,
    body: SkillCandidateReviewRequest,
    service: SkillCandidateService = Depends(get_skill_candidate_service),
) -> dict[str, Any]:
    try:
        return service.review(
            suggestion_id,
            decision=body.decision,
            expected_revision=body.expected_revision,
            edits=(
                body.edits.model_dump() if body.edits is not None else None
            ),
            gap_keys=body.gap_keys,
        )
    except SkillCandidateNotFound as exc:
        raise ApiError(
            404,
            "skill_candidate_not_found",
            "Skill candidate suggestion not found",
            {"suggestion_id": suggestion_id},
        ) from exc
    except SkillCandidateRevisionConflict as exc:
        raise ApiError(
            409,
            "skill_candidate_revision_conflict",
            "Skill candidate state changed; refresh and retry",
        ) from exc
    except SkillCandidateStale as exc:
        raise ApiError(
            409,
            "skill_candidate_stale",
            "Knowledge standard changed; this suggestion is limited",
        ) from exc
    except (SkillCandidateInvalid, ValueError) as exc:
        raise ApiError(
            422,
            "skill_candidate_invalid",
            "Skill candidate review is invalid",
        ) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    except (OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)


@router.patch(
    "/skill-candidates/approved/{skill_id}",
    responses=SKILL_CANDIDATE_ERROR_RESPONSES,
)
def update_skill_candidate_approved(
    skill_id: str,
    body: SkillCandidateApprovedUpdateRequest,
    service: SkillCandidateService = Depends(get_skill_candidate_service),
) -> dict[str, Any]:
    try:
        return service.update_approved(
            skill_id,
            name=body.name,
            include=body.include,
            exclude=body.exclude,
            examples=body.examples,
            expected_revision=body.expected_revision,
        )
    except SkillCandidateNotFound as exc:
        raise ApiError(
            404,
            "skill_candidate_not_found",
            "Approved skill not found",
            {"skill_id": skill_id},
        ) from exc
    except SkillCandidateRevisionConflict as exc:
        raise ApiError(
            409,
            "skill_candidate_revision_conflict",
            "Skill candidate state changed; refresh and retry",
        ) from exc
    except SkillCandidateStale as exc:
        raise ApiError(
            409,
            "skill_candidate_stale",
            "Approved skill can no longer be edited",
        ) from exc
    except (SkillCandidateInvalid, ValueError) as exc:
        raise ApiError(
            422,
            "skill_candidate_invalid",
            "Approved skill update is invalid",
        ) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    except (OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)


def _active_skill_candidate_jobs(
    manager: JobManager,
    run_id: str,
) -> list[JobRecord]:
    return _skill_candidate_jobs(
        manager,
        run_id,
        statuses=("queued", "running", "paused"),
    )


def _latest_skill_candidate_job(
    manager: JobManager,
    run_id: str,
) -> JobRecord | None:
    jobs = _skill_candidate_jobs(manager, run_id)
    return jobs[0] if jobs else None


def _skill_candidate_jobs(
    manager: JobManager,
    run_id: str,
    *,
    statuses: tuple[str, ...] = (),
) -> list[JobRecord]:
    matched: list[JobRecord] = []
    offset = 0
    while True:
        jobs, total = manager.list(
            job_types=("skill_candidate",),
            statuses=statuses,
            limit=100,
            offset=offset,
        )
        matched.extend(
            job
            for job in jobs
            if str(job.payload.get("run_id") or "") == str(run_id)
        )
        offset += len(jobs)
        if not jobs or offset >= total:
            return matched


@router.get(
    "/taxonomy/proposals",
    response_model=TaxonomyProposalListResponse,
    responses=TAXONOMY_READ_ERROR_RESPONSES,
)
def list_taxonomy_proposals(
    status: Annotated[Literal["pending"], Query()] = "pending",
    summary: Annotated[bool, Query()] = False,
    service: TaxonomySuggestionService = Depends(
        get_taxonomy_suggestion_service
    ),
) -> TaxonomyProposalListResponse:
    governance = get_taxonomy_governance()
    try:
        if summary:
            payload = service.proposal_summary()
        else:
            payload = governance.list_proposals(status=status)
            payload = service.contextualize_proposal_page(payload)
    except (TaxonomyStorageError, OSError, TimeoutError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomyProposalListResponse(**payload)


@router.post(
    "/taxonomy/suggestions",
    response_model=TaxonomySuggestionStartResponse,
    status_code=202,
    responses=TAXONOMY_SUGGESTION_ERROR_RESPONSES,
)
def start_taxonomy_suggestions(
    body: TaxonomySuggestionCreateRequest,
    service: TaxonomySuggestionService = Depends(
        get_taxonomy_suggestion_service
    ),
    manager: JobManager = Depends(get_job_manager),
) -> TaxonomySuggestionStartResponse:
    token = body.request_token.lower()
    try:
        run = service.create_run(
            proposal_ids=body.proposal_ids,
            expected_revision=body.expected_revision,
            request_token=token,
        )
        job, _created = manager.submit_idempotent_taxonomy_suggestion(
            {
                "run_id": run["run_id"],
                "operation": "process",
                "client_request_token": token,
            }
        )
    except TaxonomySuggestionRevisionConflict as exc:
        raise ApiError(
            409,
            "taxonomy_revision_conflict",
            "Taxonomy state changed; refresh and retry",
        ) from exc
    except TaxonomySuggestionRequestConflict as exc:
        raise ApiError(
            409,
            "taxonomy_suggestion_request_conflict",
            "This suggestion request token was already used",
        ) from exc
    except TaxonomySuggestionJobRequestConflictError as exc:
        raise ApiError(
            409,
            "taxonomy_suggestion_job_request_conflict",
            "This suggestion job request token was already used",
        ) from exc
    except TaxonomySuggestionJobBusyError as exc:
        raise ApiError(
            409,
            "taxonomy_suggestion_busy",
            "This suggestion run already has active work",
        ) from exc
    except (TaxonomySuggestionInvalid, ValueError) as exc:
        raise ApiError(
            422,
            "taxonomy_suggestion_invalid",
            "Taxonomy suggestion request is invalid",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            503,
            "taxonomy_suggestion_unavailable",
            "Taxonomy suggestion is temporarily unavailable",
        ) from exc
    except (TaxonomyStorageError, OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomySuggestionStartResponse(
        job=_job_response(job),
        run=TaxonomySuggestionRunResponse(**run),
    )


@router.get(
    "/taxonomy/suggestions/{run_id}",
    response_model=TaxonomySuggestionRunResponse,
    responses=TAXONOMY_SUGGESTION_ERROR_RESPONSES,
)
def get_taxonomy_suggestion_run(
    run_id: str,
    service: TaxonomySuggestionService = Depends(
        get_taxonomy_suggestion_service
    ),
    manager: JobManager = Depends(get_job_manager),
) -> TaxonomySuggestionRunResponse:
    try:
        latest_job = _latest_taxonomy_suggestion_job(manager, run_id)
        if latest_job is not None and latest_job.status in {"succeeded", "failed", "cancelled"}:
            run = service.recover_interrupted(run_id, cancelled=latest_job.cancel_requested)
        else:
            run = service.get_run(run_id)
    except TaxonomySuggestionNotFound as exc:
        raise ApiError(
            404,
            "taxonomy_suggestion_not_found",
            "Taxonomy suggestion run not found",
            {"run_id": run_id},
        ) from exc
    except (OSError, TimeoutError, RuntimeError, ValueError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomySuggestionRunResponse(**run)


@router.post(
    "/taxonomy/suggestions/{run_id}/retry",
    response_model=TaxonomySuggestionStartResponse,
    status_code=202,
    responses=TAXONOMY_SUGGESTION_ERROR_RESPONSES,
)
def retry_taxonomy_suggestions(
    run_id: str,
    body: TaxonomySuggestionRetryRequest,
    service: TaxonomySuggestionService = Depends(
        get_taxonomy_suggestion_service
    ),
    manager: JobManager = Depends(get_job_manager),
) -> TaxonomySuggestionStartResponse:
    token = body.request_token.lower()
    try:
        prior = manager.store.find_latest_job_by_payload(
            job_type="taxonomy_suggestion", payload_equals={"client_request_token": token},
        )
        latest = _latest_taxonomy_suggestion_job(manager, run_id)
        active = latest is not None and latest.status in {"queued", "running", "paused"}
        if prior is not None or active:
            run = service.get_run(run_id)
        else:
            run = service.recover_interrupted(run_id, cancelled=bool(latest and latest.cancel_requested))
        if run.get("stale"):
            raise ApiError(
                409,
                "taxonomy_suggestion_stale",
                "Pending proposals changed; start a new suggestion run",
            )
        if prior is not None:
            if (prior.payload.get("run_id") != run_id or prior.payload.get("operation") != "retry"
                    or (body.proposal_ids is not None
                        and set(body.proposal_ids) != set(prior.payload.get("proposal_ids", ())))):
                raise TaxonomySuggestionJobRequestConflictError("taxonomy suggestion request token was reused")
            return TaxonomySuggestionStartResponse(job=_job_response(prior), run=TaxonomySuggestionRunResponse(**run))
        if active:
            raise TaxonomySuggestionJobBusyError("taxonomy suggestion has active work")
        eligible = service.retryable_proposal_ids(run)
        selected = set(body.proposal_ids) if body.proposal_ids is not None else eligible
        if run["stale"] or not selected or not selected.issubset(eligible):
            raise ApiError(409, "taxonomy_suggestion_retry_not_available", "Only remaining proposals can be retried")
        job, _created = manager.submit_idempotent_taxonomy_suggestion(
            {
                "run_id": run["run_id"],
                "operation": "retry",
                "client_request_token": token,
                "proposal_ids": sorted(selected),
            }
        )
    except ApiError:
        raise
    except TaxonomySuggestionNotFound as exc:
        raise ApiError(
            404,
            "taxonomy_suggestion_not_found",
            "Taxonomy suggestion run not found",
            {"run_id": run_id},
        ) from exc
    except TaxonomySuggestionJobRequestConflictError as exc:
        raise ApiError(
            409,
            "taxonomy_suggestion_job_request_conflict",
            "This suggestion job request token was already used",
        ) from exc
    except TaxonomySuggestionJobBusyError as exc:
        raise ApiError(
            409,
            "taxonomy_suggestion_busy",
            "This suggestion run already has active work",
        ) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "taxonomy_suggestion_invalid",
            "Taxonomy suggestion retry is invalid",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            503,
            "taxonomy_suggestion_unavailable",
            "Taxonomy suggestion is temporarily unavailable",
        ) from exc
    except (OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomySuggestionStartResponse(
        job=_job_response(job),
        run=TaxonomySuggestionRunResponse(**run),
    )


@router.post(
    "/taxonomy/suggestions/{run_id}/cancel",
    response_model=TaxonomySuggestionRunResponse,
    responses=TAXONOMY_SUGGESTION_ERROR_RESPONSES,
)
def cancel_taxonomy_suggestions(
    run_id: str,
    service: TaxonomySuggestionService = Depends(
        get_taxonomy_suggestion_service
    ),
    manager: JobManager = Depends(get_job_manager),
) -> TaxonomySuggestionRunResponse:
    try:
        run = service.cancel_run(run_id)
        for job in _active_taxonomy_suggestion_jobs(manager, run_id):
            manager.cancel(job.id)
    except TaxonomySuggestionNotFound as exc:
        raise ApiError(
            404,
            "taxonomy_suggestion_not_found",
            "Taxonomy suggestion run not found",
            {"run_id": run_id},
        ) from exc
    except (OSError, TimeoutError, RuntimeError, ValueError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomySuggestionRunResponse(**run)


@router.post(
    "/taxonomy/suggestions/{run_id}/batch-preview",
    response_model=TaxonomySuggestionBatchPreviewResponse,
    responses=TAXONOMY_REVIEW_ERROR_RESPONSES,
)
def preview_taxonomy_suggestion_batch(
    run_id: str,
    body: TaxonomySuggestionBatchPreviewRequest,
    suggestion_service: TaxonomySuggestionService = Depends(
        get_taxonomy_suggestion_service
    ),
    review_service: TaxonomyReviewService = Depends(
        get_taxonomy_review_service
    ),
) -> TaxonomySuggestionBatchPreviewResponse:
    try:
        run = suggestion_service.get_run(run_id)
        payload = review_service.preview_suggestion_batch(
            run,
            base_revision=body.base_revision,
            policy_version=body.policy_version,
        )
    except TaxonomySuggestionNotFound as exc:
        raise ApiError(404, "taxonomy_suggestion_not_found", "Suggestion run not found") from exc
    except (TaxonomyReviewSelectionInvalid, ValueError) as exc:
        raise ApiError(409, "taxonomy_suggestion_batch_stale", "Suggestion evidence changed") from exc
    except (TaxonomyStorageError, OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomySuggestionBatchPreviewResponse(**payload)


@router.post(
    "/taxonomy/suggestions/{run_id}/apply",
    response_model=TaxonomyReviewOperationResponse,
    responses=TAXONOMY_REVIEW_ERROR_RESPONSES,
)
def apply_taxonomy_suggestion_batch(
    run_id: str,
    body: TaxonomySuggestionBatchApplyRequest,
    suggestion_service: TaxonomySuggestionService = Depends(
        get_taxonomy_suggestion_service
    ),
    review_service: TaxonomyReviewService = Depends(
        get_taxonomy_review_service
    ),
) -> TaxonomyReviewOperationResponse:
    try:
        run = suggestion_service.get_run(run_id)
        payload = review_service.apply_suggestion_batch(
            run,
            base_revision=body.base_revision,
            request_token=body.request_token.lower(),
            policy_version=body.policy_version,
            accepted_manual_decisions=[
                item.model_dump() for item in body.accepted_manual_decisions
            ],
            load_saved_scope=suggestion_service.saved_review_scope,
        )
    except TaxonomySuggestionNotFound as exc:
        raise ApiError(404, "taxonomy_suggestion_not_found", "Suggestion run not found") from exc
    except TaxonomyRevisionConflict as exc:
        raise ApiError(
            409,
            "taxonomy_revision_conflict",
            "Taxonomy state changed; refresh and retry",
            {"current_revision": exc.current_revision},
        ) from exc
    except TaxonomyReviewRequestConflict as exc:
        raise ApiError(409, "taxonomy_review_request_conflict", "Request token was reused") from exc
    except TaxonomyReviewScopeUnavailable as exc:
        raise ApiError(409, "taxonomy_review_scope_unavailable", str(exc)) from exc
    except (TaxonomyReviewSelectionInvalid, TaxonomyReviewInvalid, ValueError) as exc:
        raise ApiError(422, "taxonomy_review_invalid", "Taxonomy batch is invalid") from exc
    except (TaxonomyStorageError, OSError, TimeoutError, RuntimeError, SQLiteError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomyReviewOperationResponse(**payload)


@router.get(
    "/taxonomy/review-operations/{operation_id}",
    response_model=TaxonomyReviewOperationResponse,
    responses=TAXONOMY_REVIEW_ERROR_RESPONSES,
)
def get_taxonomy_review_operation(
    operation_id: str,
    service: TaxonomyReviewService = Depends(get_taxonomy_review_service),
) -> TaxonomyReviewOperationResponse:
    try:
        payload = service.read_operation(operation_id)
    except TaxonomyReviewApplicationNotFound as exc:
        raise ApiError(404, "taxonomy_review_operation_not_found", "Operation not found") from exc
    except (TaxonomyStorageError, OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomyReviewOperationResponse(**payload)


@router.post(
    "/taxonomy/review-operations/{operation_id}/continue",
    response_model=TaxonomyReviewOperationResponse,
    responses=TAXONOMY_REVIEW_ERROR_RESPONSES,
)
def continue_taxonomy_review_operation(
    operation_id: str,
    service: TaxonomyReviewService = Depends(get_taxonomy_review_service),
    suggestions: TaxonomySuggestionService = Depends(get_taxonomy_suggestion_service),
) -> TaxonomyReviewOperationResponse:
    try:
        payload = service.continue_operation(operation_id, load_saved_scope=suggestions.saved_review_scope)
    except TaxonomyReviewApplicationNotFound as exc:
        raise ApiError(404, "taxonomy_review_operation_not_found", "Operation not found") from exc
    except TaxonomyReviewUndoConflict as exc:
        raise ApiError(409, "taxonomy_review_undo_conflict", str(exc)) from exc
    except TaxonomyReviewScopeUnavailable as exc:
        raise ApiError(409, "taxonomy_review_scope_unavailable", str(exc)) from exc
    except (TaxonomyStorageError, OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomyReviewOperationResponse(**payload)


@router.post(
    "/taxonomy/review-operations/{operation_id}/undo",
    response_model=TaxonomyReviewOperationResponse,
    responses=TAXONOMY_REVIEW_ERROR_RESPONSES,
)
def undo_taxonomy_review_operation(
    operation_id: str,
    body: TaxonomyReviewOperationUndoRequest,
    service: TaxonomyReviewService = Depends(get_taxonomy_review_service),
) -> TaxonomyReviewOperationResponse:
    try:
        payload = service.undo_operation(
            operation_id=operation_id,
            expected_revision=body.expected_revision,
            request_token=body.request_token.lower(),
        )
    except TaxonomyReviewApplicationNotFound as exc:
        raise ApiError(404, "taxonomy_review_operation_not_found", "Operation not found") from exc
    except (TaxonomyReviewUndoConflict, TaxonomyRevisionConflict) as exc:
        raise ApiError(409, "taxonomy_review_undo_conflict", "Later changes prevent undo") from exc
    except (TaxonomyStorageError, OSError, TimeoutError, RuntimeError, SQLiteError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return TaxonomyReviewOperationResponse(**payload)


@router.post(
    "/taxonomy/proposals/{proposal_id}/review",
    response_model=TaxonomyProposalReviewResponse,
    responses=TAXONOMY_REVIEW_ERROR_RESPONSES,
)
def review_taxonomy_proposal(
    proposal_id: str,
    body: TaxonomyProposalReviewRequest,
    service: TaxonomyReviewService = Depends(get_taxonomy_review_service),
) -> TaxonomyProposalReviewResponse:
    try:
        payload = service.review_proposal(
            proposal_id=proposal_id,
            decision=body.decision,
            edited_name=body.edited_name,
            target_term_ids=[
                *body.target_term_ids,
                *([body.target_term_id] if body.target_term_id else []),
            ],
            question_ids=body.question_ids,
            expected_revision=body.expected_revision,
            request_token=body.request_token.lower(),
        )
    except TaxonomyRevisionConflict as exc:
        raise ApiError(
            409,
            "taxonomy_revision_conflict",
            "Taxonomy state changed; refresh and retry",
            {"current_revision": exc.current_revision},
        ) from exc
    except TaxonomyProposalNotFound as exc:
        raise ApiError(
            404,
            "taxonomy_proposal_not_found",
            "Taxonomy proposal not found",
            {"proposal_id": proposal_id},
        ) from exc
    except TaxonomyTargetTermNotFound as exc:
        raise ApiError(
            422,
            "taxonomy_target_term_not_found",
            "Taxonomy merge target is invalid",
        ) from exc
    except TaxonomyReviewRequestConflict as exc:
        raise ApiError(
            409,
            "taxonomy_review_request_conflict",
            "This review request token was already used for another decision",
        ) from exc
    except (TaxonomyReviewSelectionInvalid, TaxonomyReviewInvalid, ValueError) as exc:
        raise ApiError(
            422,
            "taxonomy_review_invalid",
            "Taxonomy review is invalid",
        ) from exc
    except (TaxonomyStorageError, OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return _taxonomy_review_response(payload)


@router.post(
    "/taxonomy/review-applications/retry",
    response_model=TaxonomyProposalReviewResponse,
    responses=TAXONOMY_REVIEW_ERROR_RESPONSES,
)
def retry_taxonomy_review_application(
    body: TaxonomyProposalApplicationRetryRequest,
    service: TaxonomyReviewService = Depends(get_taxonomy_review_service),
) -> TaxonomyProposalReviewResponse:
    try:
        payload = service.retry_application(
            application_token=body.application_token.lower(),
            request_token=body.request_token.lower(),
            question_ids=body.question_ids,
        )
    except TaxonomyReviewApplicationNotFound as exc:
        raise ApiError(
            404,
            "taxonomy_review_application_not_found",
            "Taxonomy review application not found",
        ) from exc
    except TaxonomyReviewRequestConflict as exc:
        raise ApiError(
            409,
            "taxonomy_review_request_conflict",
            "This review request token was already used for another decision",
        ) from exc
    except (TaxonomyReviewSelectionInvalid, ValueError) as exc:
        raise ApiError(
            422,
            "taxonomy_review_invalid",
            "Taxonomy review application retry is invalid",
        ) from exc
    except (TaxonomyStorageError, OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    return _taxonomy_review_response(payload)


def _taxonomy_review_response(
    payload: dict,
) -> TaxonomyProposalReviewResponse:
    application = payload.get("application")
    status = (
        str(application.get("status") or "not_requested")
        if isinstance(application, dict)
        else "not_requested"
    )
    return TaxonomyProposalReviewResponse(
        revision=payload["revision"],
        proposal=payload["proposal"],
        approved_term=payload.get("approved_term"),
        approved_terms=payload.get("approved_terms") or [],
        application=(
            application
            if isinstance(application, dict)
            else {
                "status": "not_requested",
                "selected_question_ids": [],
                "applied_question_ids": [],
                "failures": [],
            }
        ),
        application_status=status,
        application_token=str(payload.get("request_token") or "").lower()
        or None,
    )


def _active_taxonomy_suggestion_jobs(
    manager: JobManager,
    run_id: str,
) -> list[JobRecord]:
    return _taxonomy_suggestion_jobs(
        manager,
        run_id,
        statuses=("queued", "running", "paused"),
    )


def _latest_taxonomy_suggestion_job(
    manager: JobManager,
    run_id: str,
) -> JobRecord | None:
    jobs = _taxonomy_suggestion_jobs(manager, run_id)
    return jobs[0] if jobs else None


def _taxonomy_suggestion_jobs(
    manager: JobManager,
    run_id: str,
    *,
    statuses: tuple[str, ...] = (),
) -> list[JobRecord]:
    matched: list[JobRecord] = []
    offset = 0
    while True:
        jobs, total = manager.list(
            job_types=("taxonomy_suggestion",),
            statuses=statuses,
            limit=100,
            offset=offset,
        )
        matched.extend(
            job
            for job in jobs
            if str(job.payload.get("run_id") or "") == str(run_id)
        )
        offset += len(jobs)
        if not jobs or offset >= total:
            return matched


@router.put(
    "/questions/{question_id}/tags",
    response_model=QuestionWriteResponse,
    responses=QUESTION_WRITE_ERROR_RESPONSES,
)
def replace_question_tags(
    question_id: int,
    body: QuestionTagWriteRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionWriteResponse:
    try:
        result = service.replace_tags(
            question_id,
            expected_revision=body.expected_revision,
            tags=[
                ConfirmedQuestionTag(tag.tag_type, tag.tag_value, tag.confidence)
                for tag in body.tags
            ],
        )
    except ValueError as exc:
        raise ApiError(
            422,
            "question_tags_invalid",
            "Question tags are invalid",
        ) from exc
    except (QuestionWriteNotFound, QuestionWriteConflict) as exc:
        _raise_question_write_api_error(exc, question_id)
    return _question_write_response(result)


@router.get("/essay-task-catalog")
def essay_task_catalog():
    from question_bank.essay_tasks import catalog
    return catalog()


@router.put("/questions/{question_id}/essay-tasks", response_model=QuestionWriteResponse,
            responses=QUESTION_WRITE_ERROR_RESPONSES)
def replace_essay_tasks(question_id: int, body: EssayTasksWriteRequest,
        service: QuestionBankWriteService = Depends(get_question_bank_write_service)) -> QuestionWriteResponse:
    try:
        result = service.replace_essay_tasks(question_id, body.expected_revision, body.parts)
    except ValueError as exc:
        raise ApiError(422, "essay_tasks_invalid", str(exc)) from exc
    except (QuestionWriteNotFound, QuestionWriteConflict) as exc:
        _raise_question_write_api_error(exc, question_id)
    return _question_write_response(result)


@router.put("/questions/{question_id}/skill-link", response_model=QuestionWriteResponse,
            responses={**QUESTION_WRITE_ERROR_RESPONSES, **QUESTION_SNAPSHOT_ERROR_RESPONSES})
def fill_question_skill_link(question_id: int, body: QuestionSkillLinkRequest,
        service: QuestionBankWriteService = Depends(get_question_bank_write_service)) -> QuestionWriteResponse:
    try:
        result = service.fill_skill_link(question_id, **body.model_dump())
    except (QuestionWriteNotFound, QuestionWriteConflict) as exc:
        _raise_question_write_api_error(exc, question_id)
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    except ValueError as exc:
        raise ApiError(422, "skill_link_invalid", "请选择当前词表中可用的关键步骤。") from exc
    return _question_write_response(result)


@router.put("/questions/{question_id}/question-types", response_model=QuestionWriteResponse,
            responses=QUESTION_WRITE_ERROR_RESPONSES)
def replace_question_types(question_id: int, body: QuestionTypeWriteRequest,
        service: QuestionBankWriteService = Depends(get_question_bank_write_service)) -> QuestionWriteResponse:
    try:
        result = service.replace_question_types(question_id, expected_revision=body.expected_revision,
            primary_type_key=body.primary_type_key, secondary_type_keys=body.secondary_type_keys)
    except ValueError as exc:
        raise ApiError(422, 'question_types_invalid', str(exc)) from exc
    except (QuestionWriteNotFound, QuestionWriteConflict) as exc:
        _raise_question_write_api_error(exc, question_id)
    return _question_write_response(result)


@router.delete(
    "/questions/{question_id}",
    response_model=QuestionWriteResponse,
    responses=QUESTION_WRITE_ERROR_RESPONSES,
)
def delete_question(
    question_id: int,
    body: QuestionStateChangeRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionWriteResponse:
    try:
        result = service.set_deleted(
            question_id,
            expected_revision=body.expected_revision,
            deleted=True,
        )
    except (QuestionWriteNotFound, QuestionWriteConflict) as exc:
        _raise_question_write_api_error(exc, question_id)
    return _question_write_response(result)


@router.post(
    "/questions/{question_id}/restore",
    response_model=QuestionWriteResponse,
    responses=QUESTION_WRITE_ERROR_RESPONSES,
)
def restore_question(
    question_id: int,
    body: QuestionStateChangeRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionWriteResponse:
    try:
        result = service.set_deleted(
            question_id,
            expected_revision=body.expected_revision,
            deleted=False,
        )
    except (QuestionWriteNotFound, QuestionWriteConflict) as exc:
        _raise_question_write_api_error(exc, question_id)
    return _question_write_response(result)


@router.post(
    "/import-uploads",
    response_model=QuestionImportUploadResponse,
    status_code=201,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                "application/octet-stream": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
    responses={
        403: {
            "model": ErrorResponse,
            "description": "Question import storage is unavailable",
        },
        413: {
            "model": ErrorResponse,
            "description": "Question import upload is too large",
        },
        415: {
            "model": ErrorResponse,
            "description": "Question import type is not supported",
        }
    },
)
async def stage_question_import_upload(
    request: Request,
    filename: str = Query(min_length=1, max_length=255),
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionImportUploadResponse:
    try:
        content_length = request.headers.get("content-length")
        if content_length is not None and int(content_length) > service.max_upload_bytes:
            raise QuestionImportTooLarge("Question import upload is too large")
        upload = await service.stage_upload_stream(
            filename=filename,
            chunks=request.stream(),
        )
    except QuestionImportTooLarge as exc:
        raise ApiError(
            413,
            "question_import_too_large",
            "Question import upload is too large",
        ) from exc
    except QuestionImportStorageForbidden as exc:
        raise ApiError(
            403,
            "question_import_storage_forbidden",
            "Question import storage is unavailable",
        ) from exc
    except QuestionImportTypeNotSupported as exc:
        raise ApiError(
            415,
            "question_import_type_not_supported",
            "Question import file type is not supported",
        ) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "question_import_upload_invalid",
            "Question import upload is invalid",
        ) from exc
    return QuestionImportUploadResponse(**upload.to_dict())


@router.post(
    "/import-requests",
    response_model=QuestionImportRequestResponse,
    status_code=201,
    responses={
        403: {
            "model": ErrorResponse,
            "description": "Question import storage is unavailable",
        },
        404: {
            "model": ErrorResponse,
            "description": "Question import upload not found",
        }
    },
)
def create_question_import_request(
    body: QuestionImportRequestCreate,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionImportRequestResponse:
    try:
        request = service.create_import_request(upload_id=body.upload_id)
    except QuestionImportStorageForbidden as exc:
        raise ApiError(
            403,
            "question_import_storage_forbidden",
            "Question import storage is unavailable",
        ) from exc
    except QuestionImportUploadNotFound as exc:
        raise ApiError(
            404,
            "question_import_upload_not_found",
            "Question import upload not found",
        ) from exc
    return QuestionImportRequestResponse(**request.to_dict())


QUESTION_JOB_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Question bank job source not found"},
    409: {"model": ErrorResponse, "description": "Question bank job cannot be retried"},
    503: {"model": ErrorResponse, "description": "Question bank job type unavailable"},
}
QUESTION_IMPORT_SUBMIT_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Question import request not found"},
    503: {"model": ErrorResponse, "description": "Question import job type unavailable"},
}


@router.post("/import-parts")
async def stage_import_part(request: Request, filename: str = Query(min_length=1, max_length=255),
                            size: int = Query(gt=0), digest: str = Query(pattern="^[0-9a-f]{64}$"),
                            token: str = "", offset: int = 0,
                            service: QuestionBankWriteService = Depends(get_question_bank_write_service)):
    import anyio
    buf = bytearray()
    async for piece in request.stream():
        if len(buf) + len(piece) > 4 * 1024**2:
            raise ApiError(413, "import_part_too_large", "分块超过 4 MB")
        buf.extend(piece)
    try:
        return await anyio.to_thread.run_sync(service.upload_part, filename, size, digest,
                                               token, offset, bytes(buf))
    except (OSError, ValueError, QuestionImportStorageForbidden) as exc:
        raise ApiError(409, "import_part_invalid", "上传进度已失效，请重新选择文件") from exc


@router.post("/import-roles")
def import_roles(ids: list[str], service: QuestionBankWriteService = Depends(get_question_bank_write_service)):
    from question_bank.importers.paper_roles import document_role, matching_stem
    if len(ids) > 100:
        raise ApiError(422, "import_roles_limit", "每次最多检查 100 个文件")
    result = {}
    for key in dict.fromkeys(ids):
        try:
            file = service.load_import_resource(key)
        except QuestionImportUploadNotFound:
            continue
        result[key] = {"role": document_role(file.source_path, Path(file.filename).stem),
                       "stem": matching_stem(file.filename)}
    return result


def _import_paper_defaults(
    curriculum_volume_id: str | None,
) -> dict[str, str] | None:
    """把可选的教材册别转成导入默认值；文件名已推断的字段仍然优先。"""
    clean_id = str(curriculum_volume_id or "").strip()
    if not clean_id:
        return None
    volume = curriculum_volume(volume_id=clean_id)
    if volume is None:
        raise ApiError(
            422,
            "curriculum_volume_invalid",
            "请选择有效的教材册别后再导入",
        )
    return {
        "grade": str(volume["grade"]),
        "semester": str(volume["semester"]),
        "textbook_version": str(volume["textbook_version"]),
    }


@router.post(
    "/import-requests/{request_id}/jobs",
    response_model=JobResponse,
    status_code=202,
    responses=QUESTION_IMPORT_SUBMIT_RESPONSES,
)
def submit_question_import_job(
    request_id: str,
    body: QuestionImportJobSubmitRequest | None = None,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    try:
        resource = service.load_import_resource(request_id)
    except QuestionImportUploadNotFound as exc:
        raise ApiError(
            404,
            "question_import_request_not_found",
            "Question import request not found",
        ) from exc
    payload: dict[str, Any] = {"request_id": resource.request_id}
    if body and body.as_paper:
        payload["as_paper"] = True
    if body and body.answer_request_id:
        if body.answer_request_id == request_id:
            raise ApiError(422, "invalid_companion", "配套答案不能是原卷本身")
        payload["answer_request_id"] = body.answer_request_id
    paper_defaults = _import_paper_defaults(
        None if body is None else body.curriculum_volume_id
    )
    if paper_defaults is not None:
        payload["paper_defaults"] = paper_defaults
    return _submit_question_bank_job(
        manager,
        "question_import",
        payload,
    )


@router.post(
    "/question-import-jobs/{job_id}/retry",
    response_model=JobResponse,
    status_code=202,
    responses=QUESTION_JOB_RESPONSES,
)
def retry_question_import_job(
    job_id: int,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    source = _require_question_bank_job(
        manager,
        job_id,
        "question_import",
        "question_import_job_not_found",
    )
    retryable = source.status in {"failed", "cancelled"} or bool(
        source.result.get("retryable")
    )
    if not retryable:
        raise ApiError(
            409,
            "question_import_retry_not_available",
            "Question import job cannot be retried",
            {"job_id": int(job_id)},
        )
    request_id = str(source.payload.get("request_id") or "")
    try:
        resource = service.load_import_resource(request_id)
    except QuestionImportUploadNotFound as exc:
        raise ApiError(
            404,
            "question_import_request_not_found",
            "Question import request not found",
        ) from exc
    payload: dict[str, Any] = {
        "request_id": resource.request_id,
        "retry_of_job_id": source.id,
    }
    # 首次提交时选择的教材册别要在重试中保留，否则补齐的元数据会丢失。
    paper_defaults = source.payload.get("paper_defaults")
    for key in ("as_paper", "answer_request_id"):
        if key in source.payload:
            payload[key] = source.payload[key]
    if isinstance(paper_defaults, dict):
        payload["paper_defaults"] = dict(paper_defaults)
    return _submit_question_bank_job(
        manager,
        "question_import",
        payload,
    )


def _pool_state_status(data_root: Path, job_id: int) -> str:
    path = Path(data_root) / 'question_bank' / 'pool_type_runs' / f'job-{int(job_id)}.json'
    try:
        return str(json.loads(path.read_text(encoding='utf-8')).get('status') or '')
    except (OSError, json.JSONDecodeError):
        return ''


def _pool_review_jobs(manager: JobManager, data_root: Path) -> list[dict[str, Any]]:
    jobs, _ = manager.store.list_jobs(job_types=('question_type_pool', 'chapter_type_organize'),
        statuses=('succeeded',), result_outcome='ready_for_review', limit=100)
    return [{'job_id': int(job.id), 'source': job.job_type,
             'volume_id': job.result.get('volume_id'),
             'proposal_count': len(job.result.get('proposal', {}).get('types', []))}
            for job in jobs if _pool_state_status(data_root, int(job.id)) == 'ready_for_review']


def _pool_review_job_id(manager: JobManager, data_root: Path) -> int | None:
    jobs = _pool_review_jobs(manager, data_root)
    return int(jobs[0]['job_id']) if jobs else None


@router.get('/repair-preview', responses=QUESTION_SNAPSHOT_ERROR_RESPONSES)
def question_repair_preview(kind: Literal['skills', 'analysis', 'all'] = 'all',
        service: QuestionBankReadService = Depends(get_question_bank_read_service),
        manager: JobManager = Depends(get_job_manager), *,
        response_mode: Literal['full', 'summary', 'page'] = 'full',
        lane: Literal['manual', 'ai', 'criteria', 'source', 'no_link', 'pool', 'complete'] | None = None,
        step: Literal['analysis', 'types', 'types_junior', 'knowledge_points', 'skills'] | None = None,
        page: int = Query(default=1, ge=1), page_size: int = Query(default=20, ge=1, le=100)) -> Response:
    # 全部试卷共用一份逐题结论；旧页面传来的 curriculum_volume_id 不影响结果。
    try:
        preview_data = repair_preview(service, kind, response_mode=response_mode,
                                      lane=lane, page=page, page_size=page_size, step=step)
    except ValueError as exc:
        raise ApiError(422, 'repair_scope_invalid', str(exc)) from exc
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    preview_data['type_review_jobs'] = _pool_review_jobs(manager, service.data_root)
    preview_data['pool_review_job_id'] = (preview_data['type_review_jobs'][0]['job_id']
                                          if preview_data['type_review_jobs'] else None)
    reviews = _classification_review_jobs(manager)
    preview_data['classification_review_count'] = sum(row['proposal_count'] for row in
        preview_data['type_review_jobs'] + reviews)
    if response_mode == 'summary' and reviews:
        preview_data['classification_review_jobs'] = reviews
    preview_data['pool_fingerprint'] = _pool_input_fingerprint(
        {item['id']: item for item in preview_data['items'] if item.get('blocked_kind') == 'type_pool'})
    preview_data.pop('completion_by_question', None)
    return Response(content=json_bytes(preview_data), media_type="application/json")


@router.get('/submitted-job', response_model=JobResponse,
            responses={404: {"model": ErrorResponse, "description": "Submitted job not found"}})
def find_submitted_question_bank_job(
        job_type: Literal['question_bank_repair', 'question_type_pool', 'classification_organize'],
        client_request_token: Annotated[str, Query(pattern=r'^[0-9a-f]{32}$')],
        response: Response, manager: JobManager = Depends(get_job_manager)) -> JobResponse:
    job = manager.store.find_latest_job_by_payload(
        job_type=job_type, payload_equals={'client_request_token': client_request_token})
    if job is None:
        raise ApiError(404, 'submitted_question_bank_job_not_found', '暂未查到原任务',
                       headers=NO_STORE_HEADERS)
    response.headers.update(NO_STORE_HEADERS)
    return _job_response(job)


@router.post('/repair-jobs', response_model=JobResponse, status_code=202, responses=QUESTION_JOB_RESPONSES)
def submit_question_repair(body: QuestionRepairJobRequest,
        service: QuestionBankReadService = Depends(get_question_bank_read_service),
        manager: JobManager = Depends(get_job_manager)) -> JobResponse:
    ids = sorted(_unique_positive_ids(body.question_ids))
    revisions = {str(qid): str(body.revisions.get(str(qid)) or '') for qid in ids}
    existing = manager.store.find_latest_job_by_payload(job_type='question_bank_repair', payload_equals={'client_request_token': body.client_request_token})
    if existing:
        if (sorted(existing.payload.get('question_ids', [])) != ids
            or existing.payload.get('revisions') != revisions
            or repair_request_kind(existing.payload, body.client_request_token) != body.kind
            or (body.request_plan is not None and existing.payload.get('request_plan') != body.request_plan)):
            raise ApiError(409, 'repair_request_conflict', '本次请求编号已用于其他补齐清单')
        return _job_response(existing)
    # 提交时只核对已保存的逐题结论；付费前任务再按题现场核对。
    try:
        rows = stored_repair_rows(service, ids)
    except QuestionBankSnapshotError as exc:
        raise ApiError(409, 'repair_preview_changed', '题库处理结果尚未更新，请先完成题库资料维护。') from exc
    if any(qid not in rows or rows[qid]['blocked_reason'] or rows[qid]['revision'] != revisions[str(qid)]
           for qid in ids):
        raise ApiError(409, 'repair_preview_changed', '题目或缺失部分已变化，请重新查看补齐清单')
    from question_bank.services.repair_preview import repair_request_plan
    request_plan = repair_request_plan([rows[qid] for qid in ids],
        completion=body.request_plan is not None and 'classification_requests' in body.request_plan)
    if body.request_plan is not None and body.request_plan != request_plan:
        raise ApiError(409, 'repair_preview_changed', '补齐请求上限已变化，请重新确认费用')
    payload = {'kind': body.kind, 'client_request_token': body.client_request_token,
               'question_ids': ids, 'revisions': revisions,
               'request_plan': request_plan,
               'fingerprint': sha256(json.dumps(revisions, sort_keys=True).encode()).hexdigest()}
    try:
        job, _ = manager.submit_idempotent_question_repair(payload)
    except QuestionRepairPlanConflictError as exc:
        raise ApiError(409, 'repair_plan_conflict', '相同题目正在按另一费用计划补齐，请等原任务结束后重新统计') from exc
    except TaggingSyncJobRequestConflictError as exc:
        raise ApiError(409, 'repair_request_conflict', '本次请求编号已用于其他补齐清单') from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(503, 'job_type_not_supported', '补齐任务暂不可用') from exc
    return _job_response(job)


def _pool_input_fingerprint(pool_items: Mapping[int, Mapping[str, Any]]) -> str:
    rows = sorted((int(qid), str(item.get('revision') or ''),
                   str((item.get('no_match') or {}).get('types') or ''))
                  for qid, item in pool_items.items())
    return sha256(json.dumps(rows, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _read_classification_recovery_receipt(job, service):
    if job.status not in {'failed', 'cancelled'}:
        return None
    from backend.jobs.classifications import classification_state_path
    path = classification_state_path(service.data_root, job.id)
    try:
        state = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return None
    if isinstance(state, dict) and state.get('status') in {'received', 'ready_for_review', 'completed'}:
        return path, state
    return None


def _recover_classification_receipt(job, manager, service):
    receipt = _read_classification_recovery_receipt(job, service)
    if receipt is None:
        return job
    path, state = receipt
    if state['status'] == 'received':
        from backend.jobs.classifications import _save_proposal
        from backend.jobs.manager import JobContext
        context = JobContext(job_id=job.id, job_type=job.job_type, payload=job.payload, store=manager.store)
        result = _save_proposal(context, path, state, state['prepared'], state['response'],
            read_service=service)
    else:
        result = state['result']
    manager.store.recover_classification_result(job.id, result)
    return manager.store.get_job(job.id)


@router.get('/classification-jobs/{job_id}/saved-return')
def get_classification_saved_return(
        job_id: int, response: Response,
        service: QuestionBankReadService = Depends(get_question_bank_read_service),
        manager: JobManager = Depends(get_job_manager)) -> dict[str, bool]:
    response.headers.update(NO_STORE_HEADERS)
    job = manager.store.get_job(job_id)
    if job is None or job.job_type != 'classification_organize':
        raise ApiError(404, 'classification_job_not_found', '整理任务不存在')
    try:
        available = _read_classification_recovery_receipt(job, service) is not None
    except (OSError, ValueError) as exc:
        raise ApiError(503, 'classification_return_read_failed', '暂时无法读取原返回的保存状态。') from exc
    return {'available': available}


def _classification_review_jobs(manager):
    jobs, _ = manager.store.list_jobs(job_types=('classification_organize',), statuses=('succeeded',),
        result_outcome='ready_for_review', limit=100)
    return [{'job_id': int(job.id), 'field': job.result.get('field'), 'label': job.result.get('label'),
        'question_count': job.result.get('question_count', 0),
        'proposal_count': sum(g['action'] != 'keep' for g in job.result.get('groups', []))} for job in jobs]


@router.get('/classification-reserve')
def get_classification_reserve(service: QuestionBankReadService = Depends(get_question_bank_read_service),
        suggestions: TaxonomySuggestionService = Depends(get_taxonomy_suggestion_service),
        legacy_skills: SkillCandidateService = Depends(get_skill_candidate_service),
        manager: JobManager = Depends(get_job_manager),
        review_service: TaxonomyReviewService = Depends(get_taxonomy_review_service),
        review_operations_offset: Annotated[int, Query(ge=0)] = 0):
    from question_bank.services.classification_reserve import reserve_items
    value = reserve_items(service, suggestions)
    value['legacy_skill_reviews'] = legacy_skills.legacy_review_summary()
    value['review_jobs'] = _classification_review_jobs(manager)
    value['type_review_jobs'] = _pool_review_jobs(manager, service.data_root)
    try:
        operations, total, offset = review_service.list_operations(review_operations_offset)
    except (TaxonomyStorageError, OSError, TimeoutError, RuntimeError) as exc:
        _raise_taxonomy_storage_api_error(exc)
    value['taxonomy_review_operations'] = operations
    value['taxonomy_review_operations_total'] = total
    value['taxonomy_review_operations_offset'] = offset
    return value


@router.post('/classification-reserve/prepare')
def prepare_classification_reserve(body: ClassificationPrepareRequest,
        service: QuestionBankReadService = Depends(get_question_bank_read_service),
        suggestions: TaxonomySuggestionService = Depends(get_taxonomy_suggestion_service)):
    from question_bank.services.classification_reserve import prepare_reserve, ClassificationReserveInvalid
    try:
        value = prepare_reserve(service, suggestions, body.field, body.item_keys)
    except ClassificationReserveInvalid as exc:
        raise ApiError(409, 'classification_reserve_changed', str(exc)) from exc
    return {key: value[key] for key in ('field', 'label', 'question_ids', 'item_keys',
        'input_fingerprint', 'base_release_id', 'question_count', 'item_count', 'planned_requests', 'model_calls', 'model_name')}


@router.post('/classification-jobs', response_model=JobResponse, status_code=202)
def organize_classification_reserve(body: ClassificationOrganizeRequest,
        service: QuestionBankReadService = Depends(get_question_bank_read_service),
        suggestions: TaxonomySuggestionService = Depends(get_taxonomy_suggestion_service),
        manager: JobManager = Depends(get_job_manager)):
    from question_bank.services.classification_reserve import prepare_reserve, ClassificationReserveInvalid
    payload = body.model_dump(exclude={'recover_only'})
    try:
        existing, _ = manager.store.register_classification_request(payload, original_only=body.recover_only)
        if existing is not None:
            if body.recover_only or existing.payload.get('input_fingerprint') == body.input_fingerprint:
                existing = _recover_classification_receipt(existing, manager, service)
            return _job_response(existing)
        if body.recover_only:
            raise ApiError(404, 'classification_job_not_found', '整理任务不存在')
        value = prepare_reserve(service, suggestions, body.field, body.item_keys)
        if value['input_fingerprint'] != body.input_fingerprint:
            raise ClassificationReserveInvalid('分类储备已变化，请重新查看')
        payload.update(question_ids=value['question_ids'], fingerprint=value['input_fingerprint'])
        job, created = manager.submit_idempotent_classification(payload)
        if not created and job.payload.get('input_fingerprint') == body.input_fingerprint:
            job = _recover_classification_receipt(job, manager, service)
    except ClassificationReserveInvalid as exc:
        raise ApiError(409, 'classification_reserve_changed', str(exc)) from exc
    except TaggingSyncJobRequestConflictError as exc:
        raise ApiError(409, 'classification_request_conflict', '请求编号已用于其他清单') from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(503, 'job_type_not_supported', '分类整理暂不可用') from exc
    return _job_response(job)


@router.post('/classification-jobs/{job_id}/publish', response_model=JobResponse, status_code=202)
def publish_classification_reserve(job_id: int, body: ClassificationPublishRequest,
        manager: JobManager = Depends(get_job_manager)):
    existing = manager.store.find_latest_job_by_payload(job_type='classification_publish',
        payload_equals={'source_job_id': int(job_id)}, statuses=('queued', 'running', 'succeeded'))
    if existing:
        return _job_response(existing)
    source = manager.store.get_job(job_id)
    if not source or source.job_type != 'classification_organize':
        raise ApiError(404, 'classification_job_not_found', '整理任务不存在')
    allowed = {g['id'] for g in source.result.get('groups', []) if g['action'] != 'keep'}
    if source.status != 'succeeded' or source.result.get('outcome') not in {'ready_for_review', 'dismissed'}:
        raise ApiError(409, 'classification_not_ready', '分类建议尚未就绪')
    if not set(body.group_ids).issubset(allowed):
        raise ApiError(422, 'classification_groups_invalid', '勾选分组不在本次提案中')
    try:
        return _job_response(manager.submit('classification_publish', {'source_job_id': int(job_id),
            'group_ids': list(dict.fromkeys(body.group_ids))}))
    except UnsupportedJobTypeError as exc:
        raise ApiError(503, 'job_type_not_supported', '分类发布暂不可用') from exc


@router.post('/classification-jobs/{job_id}/dismiss', response_model=JobResponse)
def dismiss_classification_reserve(job_id: int,
        service: QuestionBankReadService = Depends(get_question_bank_read_service),
        manager: JobManager = Depends(get_job_manager)):
    from backend.jobs.classifications import classification_state_path
    source = manager.store.get_job(job_id)
    if source is None or source.job_type != 'classification_organize':
        raise ApiError(404, 'classification_job_not_found', '整理任务不存在')
    publishing = manager.store.find_latest_job_by_payload(job_type='classification_publish',
        payload_equals={'source_job_id': int(job_id)}, statuses=('queued', 'running'))
    if publishing:
        raise ApiError(409, 'classification_publishing', '本批正在发布，请等待本次确认结果')
    path = classification_state_path(service.data_root, job_id)
    if not path.is_file():
        raise ApiError(404, 'classification_job_not_found', '整理提案不存在')
    state = json.loads(path.read_text(encoding='utf-8'))
    if state.get('status') not in {'ready_for_review', 'dismissed'}:
        raise ApiError(409, 'classification_not_ready', '本批提案当前不能保留为储备')
    state['status'] = 'dismissed'
    write_json_atomic(path, state)
    manager.store.complete_classification_review(job_id, 'dismissed')
    return _job_response(manager.store.get_job(job_id))


@router.post('/pool-type-jobs', response_model=JobResponse, status_code=202, responses=QUESTION_JOB_RESPONSES)
def submit_pool_type_job(body: QuestionPoolTypeJobRequest,
        service: QuestionBankReadService = Depends(get_question_bank_read_service),
        manager: JobManager = Depends(get_job_manager)) -> JobResponse:
    ids = sorted(_unique_positive_ids(body.question_ids))
    existing = manager.store.find_latest_job_by_payload(
        job_type='question_type_pool', payload_equals={'client_request_token': body.client_request_token})
    if existing:
        if (sorted(existing.payload.get('question_ids', [])) != ids
                or existing.payload.get('input_fingerprint') != body.input_fingerprint):
            raise ApiError(409, 'pool_request_conflict', '本次请求编号已用于其他整理清单')
        return _job_response(existing)
    preview = {'items': list(stored_repair_rows(service).values())}
    latest = manager.store.find_latest_job_by_payload(
        job_type='question_type_pool', payload_equals={},
        statuses=('queued', 'running', 'succeeded'))
    if latest is not None and (
            latest.status in ('queued', 'running')
            or (latest.result.get('outcome') == 'ready_for_review'
                and _pool_state_status(service.data_root, int(latest.id)) == 'ready_for_review')):
        raise ApiError(409, 'pool_review_pending', '上一次整理还未勾选发布，请先查看提案')
    pool = {item['id']: item for item in preview['items'] if item['blocked_kind'] == 'type_pool'}
    if (_pool_input_fingerprint(pool) != body.input_fingerprint or not set(ids).issubset(pool)):
        raise ApiError(409, 'pool_preview_changed', '新题型储备已变化，请重新查看')
    try:
        job = manager.submit('question_type_pool', {**body.model_dump(), 'question_ids': ids})
    except UnsupportedJobTypeError as exc:
        raise ApiError(503, 'job_type_not_supported', '新题型整理暂不可用') from exc
    return _job_response(job)


@router.post('/pool-type-jobs/{job_id}/publish', response_model=JobResponse,
             status_code=202, responses=QUESTION_JOB_RESPONSES)
def publish_pool_type_job(job_id: int, body: QuestionPoolTypePublishRequest,
        manager: JobManager = Depends(get_job_manager)) -> JobResponse:
    existing = manager.store.find_latest_job_by_payload(
        job_type='question_type_pool_publish', payload_equals={'source_job_id': int(job_id)},
        statuses=('queued', 'running', 'succeeded'))
    if existing:
        return _job_response(existing)
    source = manager.store.get_job(job_id)
    if source is None or source.job_type not in {'question_type_pool', 'chapter_type_organize'}:
        raise ApiError(404, 'pool_job_not_found', '整理任务不存在')
    if source.result.get('outcome') != 'ready_for_review':
        raise ApiError(409, 'pool_review_not_ready', '整理结果尚未就绪，不能发布')
    allowed = {row['type_id'] for row in source.result['proposal']['types']}
    if not set(body.type_ids).issubset(allowed):
        raise ApiError(422, 'pool_type_ids_invalid', '勾选的题型不在本次整理提案中')
    try:
        job = manager.submit('question_type_pool_publish', {
            'source_job_id': int(job_id), 'type_ids': list(dict.fromkeys(body.type_ids)),
            'curriculum_volume_id': source.payload.get('curriculum_volume_id')})
    except UnsupportedJobTypeError as exc:
        raise ApiError(503, 'job_type_not_supported', '新题型发布暂不可用') from exc
    return _job_response(job)


@router.post('/pool-type-jobs/{job_id}/dismiss', response_model=JobResponse,
             responses=QUESTION_JOB_RESPONSES)
def dismiss_pool_type_job(job_id: int,
        service: QuestionBankReadService = Depends(get_question_bank_read_service),
        manager: JobManager = Depends(get_job_manager)) -> JobResponse:
    source = manager.store.get_job(job_id)
    if source is None or source.job_type not in {'question_type_pool', 'chapter_type_organize'}:
        raise ApiError(404, 'pool_job_not_found', '整理任务不存在')
    path = Path(service.data_root) / 'question_bank' / 'pool_type_runs' / f'job-{int(job_id)}.json'
    if path.is_file():
        try:
            state = json.loads(path.read_text(encoding='utf-8'))
        except json.JSONDecodeError:
            state = {}
        if state.get('status') == 'ready_for_review':
            state['status'] = 'dismissed'
            write_json_atomic(path, state)
    manager.store.complete_classification_review(job_id, 'dismissed')
    return _job_response(manager.store.get_job(job_id))


def _tagging_type_scope(question_ids: list[int], scope: object) -> tuple[int, ...]:
    values = question_ids if scope is None else scope
    if (not isinstance(values, list) or not 1 <= len(values) <= 10000
            or any(type(value) is not int or value <= 0 for value in values)
            or not set(question_ids).issubset(values)):
        raise ApiError(422, 'chapter_type_scope_invalid', '整理范围必须包含本次分析题目，请重新查看费用预估')
    return tuple(sorted(set(values)))


@router.post("/tagging-jobs/preview")
def preview_tagging_job(body: QuestionTaggingJobRequest,
        service: QuestionBankReadService = Depends(get_question_bank_read_service)) -> dict[str, Any]:
    from question_bank.services.chapter_type_service import preview_chapter_type_plan
    plan = preview_chapter_type_plan(db_path=service.db_path, data_root=service.data_root or service.db_path.parent.parent,
        volume_id=body.curriculum_volume_id, question_ids=_tagging_type_scope(body.question_ids, body.chapter_type_scope_question_ids))
    count = len(_unique_positive_ids(body.question_ids))
    from question_bank.services.repair_preview import intake_link_plan
    return {**plan, 'link_plan': intake_link_plan(count)}


@router.post(
    "/tagging-jobs",
    response_model=JobResponse,
    status_code=202,
    responses=QUESTION_JOB_RESPONSES,
)
def submit_tagging_sync_job(
    body: QuestionTaggingJobRequest,
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    question_ids = _unique_positive_ids(body.question_ids)
    volume = curriculum_volume(volume_id=body.curriculum_volume_id)
    if volume is None:
        raise ApiError(
            422,
            "curriculum_volume_invalid",
            "请选择有效的教材册别后再继续分析",
        )
    if body.source_job_id is not None:
        source = _require_question_bank_job(
            manager,
            body.source_job_id,
            "question_import",
            "question_import_job_not_found",
        )
        available = {
            int(item) for item in source.result.get("successful_question_ids", [])
        }
        if source.status != "succeeded" or not set(question_ids).issubset(available):
            raise ApiError(
                409,
                "question_tagging_request_invalid",
                "Question IDs are not available from the import job",
            )
    payload: dict[str, object] = {
        "question_ids": question_ids,
        "curriculum_volume_id": str(volume["id"]),
    }
    if body.link_authorization is not None:
        count = len(question_ids)
        from question_bank.services.repair_preview import intake_link_plan
        plan = {**intake_link_plan(count, completion='completion_version' in body.link_authorization), 'confirmed': True}
        if body.link_authorization != plan:
            raise ApiError(409, 'link_preview_changed', '补关联预估已变化，请重新确认费用')
        payload['link_authorization'] = dict(plan)
    if body.chapter_type_authorization is not None:
        authorization = body.chapter_type_authorization
        from question_bank.services.chapter_type_service import preview_chapter_type_plan
        plan = preview_chapter_type_plan(db_path=service.db_path, data_root=service.data_root or service.db_path.parent.parent,
            volume_id=body.curriculum_volume_id, question_ids=_tagging_type_scope(question_ids, authorization.get('pending_question_ids')))
        if (authorization.get('confirmed') is not True or authorization.get('request_limit') != plan['planned_requests']
                or {key: value for key, value in authorization.items() if key not in {'confirmed', 'request_limit'}} != plan):
            raise ApiError(409, 'chapter_type_preview_changed', '题型整理预估已变化，请重新确认费用')
        if plan['planned_requests']:
            payload['chapter_type_authorization'] = authorization
    if body.force_retag:
        payload["force_retag_question_ids"] = question_ids
    if body.source_job_id is not None:
        payload["source_job_id"] = int(body.source_job_id)
    if body.client_request_token is None:
        return _submit_question_bank_job(manager, "tagging_sync", payload)
    payload["client_request_token"] = body.client_request_token
    try:
        job, _created = manager.submit_idempotent_tagging_sync(payload)
    except TaggingSyncJobRequestConflictError as exc:
        raise ApiError(
            409,
            "question_tagging_request_conflict",
            "This tagging request token was already used for other questions",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            503,
            "job_type_not_supported",
            "Question bank job type is unavailable",
            {"job_type": "tagging_sync"},
        ) from exc
    return _job_response(job)


@router.post("/tagging-jobs/{job_id}/recover", response_model=JobResponse, status_code=202,
             responses=QUESTION_JOB_RESPONSES)
def recover_tagging_job(job_id: int, body: QuestionJobRetryRequest,
        manager: JobManager = Depends(get_job_manager)) -> JobResponse:
    source = manager.store.get_job(job_id)
    if source is None or source.job_type not in {"tagging_sync", "question_bank_repair"}:
        raise ApiError(404, "tagging_sync_job_not_found", "原分析任务不存在")
    if source.payload.get("recover_of_job_id") is not None:
        source = manager.store.get_job(int(source.payload["recover_of_job_id"]))
    if source is None or source.status in {"queued", "running", "paused"}:
        raise ApiError(409, "tagging_sync_recovery_not_available", "请等待原分析任务结束后再本地恢复")
    available = set(_unique_positive_ids(source.payload.get("question_ids", [])))
    selected = _unique_positive_ids(body.question_ids or sorted(available))
    if not selected or not set(selected).issubset(available):
        raise ApiError(409, "tagging_sync_recovery_not_available", "恢复题目不属于原分析任务")
    active = manager.store.find_latest_job_by_payload(job_type="tagging_sync",
        payload_equals={"recover_of_job_id": source.id}, statuses=("queued", "running"))
    if active is not None:
        if set(active.payload.get('question_ids', ())) != set(selected):
            raise ApiError(409, 'tagging_sync_recovery_not_available', '已有本地恢复任务正在处理其他题目，请等待它结束')
        return _job_response(active)
    return _submit_question_bank_job(manager, "tagging_sync", {
        "question_ids": selected, "recover_of_job_id": source.id,
        "curriculum_volume_id": source.payload.get("curriculum_volume_id", ""),
    })


@router.post(
    "/tagging-jobs/{job_id}/retry",
    response_model=JobResponse,
    status_code=202,
    responses=QUESTION_JOB_RESPONSES,
)
def retry_tagging_sync_job(
    job_id: int,
    body: QuestionJobRetryRequest,
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    source = _require_question_bank_job(
        manager,
        job_id,
        "tagging_sync",
        "tagging_sync_job_not_found",
    )
    if source.status in {"failed", "cancelled"}:
        available = _unique_positive_ids(source.payload.get("question_ids", []))
    elif (
        source.status == "succeeded"
        and bool(source.result.get("retryable"))
        and source.result.get("failed_question_ids")
    ):
        available = _unique_positive_ids(source.result["failed_question_ids"])
    else:
        available = []
    if not available:
        raise ApiError(
            409,
            "tagging_sync_retry_not_available",
            "Tagging sync job cannot retry the requested questions",
            {"job_id": int(job_id)},
        )
    selected = _unique_positive_ids(body.question_ids or available)
    if not set(selected).issubset(set(available)):
        raise ApiError(
            409,
            "tagging_sync_retry_not_available",
            "Tagging sync job cannot retry the requested questions",
            {"job_id": int(job_id)},
        )
    payload: dict[str, object] = {
        "question_ids": selected,
        "retry_of_job_id": source.id,
    }
    volume = curriculum_volume(
        volume_id=source.payload.get("curriculum_volume_id")
    )
    if volume is None:
        raise ApiError(
            409,
            "curriculum_volume_required",
            "原任务没有保存教材册别，请从试卷库点击继续完成",
            {"job_id": int(job_id)},
        )
    payload["curriculum_volume_id"] = str(volume["id"])
    if body.link_authorization is not None:
        from question_bank.services.repair_preview import intake_link_plan
        plan = {**intake_link_plan(len(selected), completion='completion_version' in body.link_authorization), 'confirmed': True}
        if body.link_authorization != plan:
            raise ApiError(409, 'link_preview_changed', '补关联预估已变化，请重新确认费用')
        payload['link_authorization'] = plan
    raw_evidence_failed = source.result.get("evidence_failed_question_ids")
    evidence_failed = (
        set(_unique_positive_ids(raw_evidence_failed))
        if raw_evidence_failed
        else set()
    )
    retry_evidence_ids = [
        question_id for question_id in selected if question_id in evidence_failed
    ]
    if retry_evidence_ids:
        payload["retry_evidence_question_ids"] = retry_evidence_ids
    if source.payload.get("source_job_id") is not None:
        payload["source_job_id"] = int(source.payload["source_job_id"])
    return _submit_question_bank_job(manager, "tagging_sync", payload)


@router.post(
    "/answer-draft-jobs",
    response_model=JobResponse,
    status_code=202,
    responses=QUESTION_JOB_RESPONSES,
)
def submit_answer_draft_job(
    body: AnswerDraftJobRequest,
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    question_ids = _unique_positive_ids(body.question_ids)
    return _submit_question_bank_job(
        manager,
        "answer_draft",
        {"question_ids": question_ids},
    )


@router.post(
    "/answer-draft-jobs/{job_id}/retry",
    response_model=JobResponse,
    status_code=202,
    responses=QUESTION_JOB_RESPONSES,
)
def retry_answer_draft_job(
    job_id: int,
    body: QuestionJobRetryRequest,
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    source = _require_question_bank_job(
        manager,
        job_id,
        "answer_draft",
        "answer_draft_job_not_found",
    )
    if source.status in {"failed", "cancelled"}:
        raw_available = source.payload.get("question_ids") or []
    elif source.status == "succeeded" and bool(source.result.get("retryable")):
        raw_available = source.result.get("failed_question_ids") or []
    else:
        raw_available = []
    available = _unique_positive_ids(raw_available) if raw_available else []
    if not available:
        raise ApiError(
            409,
            "answer_draft_retry_not_available",
            "Answer draft job cannot retry the requested questions",
            {"job_id": int(job_id)},
        )
    selected = _unique_positive_ids(body.question_ids or available)
    if not set(selected).issubset(set(available)):
        raise ApiError(
            409,
            "answer_draft_retry_not_available",
            "Answer draft job cannot retry the requested questions",
            {"job_id": int(job_id)},
        )
    return _submit_question_bank_job(
        manager,
        "answer_draft",
        {"question_ids": selected, "retry_of_job_id": source.id},
    )


def _submit_question_bank_job(
    manager: JobManager,
    job_type: str,
    payload: dict[str, object],
) -> JobResponse:
    try:
        return _job_response(manager.submit(job_type, payload))
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            503,
            "job_type_not_supported",
            "Question bank job type is unavailable",
            {"job_type": job_type},
        ) from exc


def _require_question_bank_job(
    manager: JobManager,
    job_id: int,
    job_type: str,
    error_code: str,
) -> JobRecord:
    job = manager.get(int(job_id))
    if job is None or job.job_type != job_type:
        raise ApiError(
            404,
            error_code,
            "Question bank job not found",
            {"job_id": int(job_id)},
        )
    return job


def _unique_positive_ids(values) -> list[int]:
    result: list[int] = []
    seen: set[int] = set()
    for value in values:
        question_id = int(value)
        if question_id <= 0:
            raise ApiError(
                422,
                "question_tagging_request_invalid",
                "Question IDs must be positive integers",
            )
        if question_id not in seen:
            seen.add(question_id)
            result.append(question_id)
    if not result:
        raise ApiError(
            422,
            "question_tagging_request_invalid",
            "At least one question ID is required",
        )
    return result


@router.get(
    "/criteria/questions/{question_id}",
    response_model=TrainingCriterionWorkspaceResponse,
    responses={404: {"model": ErrorResponse}},
)
def get_training_criterion_workspace(
    question_id: int,
    module: TrainingCriterionModule = Depends(
        get_training_criterion_module
    ),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
    data_root: Path = Depends(get_data_root),
) -> TrainingCriterionWorkspaceResponse:
    question = _load_criterion_question(
        question_id,
        db_path=question_bank_db_path,
        data_root=data_root,
    )
    return TrainingCriterionWorkspaceResponse(**module.read(question))


@router.get(
    "/criteria/versions/{version_id}",
    response_model=TrainingCriterionVersionResponse,
    responses={404: {"model": ErrorResponse}},
)
def get_training_criterion_version(
    version_id: str,
    module: TrainingCriterionModule = Depends(
        get_training_criterion_module
    ),
) -> TrainingCriterionVersionResponse:
    try:
        payload = module.get_version(version_id)
    except CriterionVersionNotFound as exc:
        raise ApiError(
            404,
            "criterion_version_not_found",
            "Training criterion version was not found",
        ) from exc
    return TrainingCriterionVersionResponse(**payload)


@router.post(
    "/criteria/questions/{question_id}/drafts",
    response_model=TrainingCriterionWorkspaceResponse,
    responses=CRITERION_WRITE_ERROR_RESPONSES,
)
def edit_training_criterion_draft(
    question_id: int,
    body: TrainingCriterionDraftWriteRequest,
    module: TrainingCriterionModule = Depends(
        get_training_criterion_module
    ),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
    data_root: Path = Depends(get_data_root),
) -> TrainingCriterionWorkspaceResponse:
    question = _load_criterion_question(
        question_id,
        db_path=question_bank_db_path,
        data_root=data_root,
    )
    try:
        payload = module.edit(
            question=question,
            criteria={
                "schema_version": "training-criteria-draft-v1",
                "question_id": question_id,
                "points": [
                    item.model_dump() for item in body.points
                ],
                "auxiliary_rules": list(body.auxiliary_rules),
                "rationale": body.rationale,
                "confidence": body.confidence,
            },
            expected_revision=body.expected_revision,
            parent_version_id=body.parent_version_id,
            request_token=uuid.uuid4().hex,
            actor_ref="local_teacher",
            reason=body.reason,
        )
    except CriterionRevisionConflict as exc:
        raise ApiError(
            409,
            "criterion_revision_conflict",
            "Training criteria changed; refresh before saving",
            {"current_revision": exc.current_revision},
        ) from exc
    except CriterionVersionNotFound as exc:
        raise ApiError(
            404,
            "criterion_version_not_found",
            "Parent criterion version was not found",
        ) from exc
    except (TypeError, ValueError) as exc:
        raise ApiError(
            422,
            "criterion_draft_invalid",
            "Training criterion draft is invalid",
        ) from exc
    return TrainingCriterionWorkspaceResponse(**payload)


@router.post(
    "/criteria/questions/{question_id}/review",
    response_model=TrainingCriterionWorkspaceResponse,
    responses=CRITERION_WRITE_ERROR_RESPONSES,
)
def review_training_criterion(
    question_id: int,
    body: TrainingCriterionReviewRequest,
    module: TrainingCriterionModule = Depends(
        get_training_criterion_module
    ),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
    data_root: Path = Depends(get_data_root),
) -> TrainingCriterionWorkspaceResponse:
    question = _load_criterion_question(
        question_id,
        db_path=question_bank_db_path,
        data_root=data_root,
    )
    try:
        payload = module.review(
            CriterionReviewCommand(
                question_id=question_id,
                version_id=body.version_id,
                expected_revision=body.expected_revision,
                action=body.action,
                actor_ref="local_teacher",
                reason=body.reason,
            ),
            question=question,
        )
    except CriterionRevisionConflict as exc:
        raise ApiError(
            409,
            "criterion_revision_conflict",
            "Training criteria changed; refresh before reviewing",
            {"current_revision": exc.current_revision},
        ) from exc
    except CriterionQualityError as exc:
        raise ApiError(
            422,
            "criterion_quality_failed",
            "Training criteria must pass the quality gate before approval",
            {"quality_codes": list(exc.quality_codes)},
        ) from exc
    except CriterionVersionNotFound as exc:
        raise ApiError(
            404,
            "criterion_version_not_found",
            "Training criterion version was not found",
        ) from exc
    except (CriterionTransitionError, TypeError, ValueError) as exc:
        raise ApiError(
            422,
            "criterion_review_invalid",
            "Training criterion review is invalid",
        ) from exc
    return TrainingCriterionWorkspaceResponse(**payload)


@router.post(
    "/criteria/backfill-runs",
    response_model=TrainingCriterionBackfillStartResponse,
    status_code=202,
    responses=CRITERION_WRITE_ERROR_RESPONSES,
)
def start_training_criterion_backfill(
    body: TrainingCriterionBackfillCreateRequest,
    module: TrainingCriterionModule = Depends(
        get_training_criterion_module
    ),
    manager: JobManager = Depends(get_job_manager),
) -> TrainingCriterionBackfillStartResponse:
    try:
        run, created = module.create_backfill_run(
            question_ids=body.question_ids,
            request_token=body.request_token.lower(),
            mode=body.mode,
        )
    except CriterionRequestConflict as exc:
        raise ApiError(
            409,
            "criterion_backfill_request_conflict",
            "This backfill request token was already used",
        ) from exc
    except CriterionVersionNotFound as exc:
        raise ApiError(
            404,
            "criterion_backfill_question_not_found",
            "One or more selected questions were not found",
        ) from exc
    except (TypeError, ValueError) as exc:
        raise ApiError(
            422,
            "criterion_backfill_invalid",
            "Criterion backfill selection is invalid",
        ) from exc
    job = _criterion_backfill_job(manager, run["run_id"])
    if created or (job is None and run["status"] == "pending"):
        try:
            job = manager.submit_criterion_backfill({"run_id": run["run_id"]})
        except UnsupportedJobTypeError as exc:
            raise ApiError(
                503,
                "criterion_backfill_unavailable",
                "Criterion backfill is temporarily unavailable",
            ) from exc
    return TrainingCriterionBackfillStartResponse(
        run=TrainingCriterionBackfillRunResponse(**run),
        job=None if job is None else _job_response(job),
    )


@router.get(
    "/criteria/backfill-runs/{run_id}",
    response_model=TrainingCriterionBackfillRunResponse,
    responses={404: {"model": ErrorResponse}},
)
def get_training_criterion_backfill(
    run_id: str,
    module: TrainingCriterionModule = Depends(
        get_training_criterion_module
    ),
) -> TrainingCriterionBackfillRunResponse:
    try:
        payload = module.get_backfill_run(run_id)
    except CriterionVersionNotFound as exc:
        raise ApiError(
            404,
            "criterion_backfill_not_found",
            "Criterion backfill run was not found",
        ) from exc
    return TrainingCriterionBackfillRunResponse(**payload)


@router.post(
    "/criteria/backfill-runs/{run_id}/cancel",
    response_model=TrainingCriterionBackfillRunResponse,
    responses={404: {"model": ErrorResponse}},
)
def cancel_training_criterion_backfill(
    run_id: str,
    module: TrainingCriterionModule = Depends(
        get_training_criterion_module
    ),
    manager: JobManager = Depends(get_job_manager),
) -> TrainingCriterionBackfillRunResponse:
    from backend.jobs.criterion_backfill import backfill_summary, recover_criterion_backfill

    job = _criterion_backfill_job(manager, run_id)
    try:
        payload = module.get_backfill_run(run_id)
    except CriterionVersionNotFound as exc:
        raise ApiError(
            404,
            "criterion_backfill_not_found",
            "Criterion backfill run was not found",
        ) from exc
    if job is not None and job.status in {"queued", "running"}:
        manager.cancel(job.id)
        job = manager.get(job.id)
    if job is None and payload["status"] == "pending":
        payload = module.cancel_backfill(run_id)
    elif job is not None and job.status in {"cancelled", "failed"} and payload["status"] in {"pending", "running"}:
        payload = recover_criterion_backfill(module, run_id, stopped=job.cancel_requested)
        manager.store.settle_criterion_backfill_result(job.id, backfill_summary(payload))
    return TrainingCriterionBackfillRunResponse(**payload)


@router.post(
    "/criteria/backfill-runs/{run_id}/retry",
    response_model=TrainingCriterionBackfillStartResponse,
    status_code=202,
    responses=CRITERION_WRITE_ERROR_RESPONSES,
)
def retry_training_criterion_backfill(
    run_id: str,
    body: TrainingCriterionBackfillRetryRequest,
    module: TrainingCriterionModule = Depends(
        get_training_criterion_module
    ),
    manager: JobManager = Depends(get_job_manager),
) -> TrainingCriterionBackfillStartResponse:
    from backend.jobs.criterion_backfill import backfill_summary, recover_criterion_backfill

    try:
        source = module.get_backfill_run(run_id)
    except CriterionVersionNotFound as exc:
        raise ApiError(
            404,
            "criterion_backfill_not_found",
            "Criterion backfill run was not found",
        ) from exc
    original = _criterion_backfill_job(manager, run_id)
    if original is not None and original.status in {"queued", "running"}:
        raise ApiError(409, "criterion_backfill_retry_not_available", "Wait for the original backfill to finish")
    if source["status"] != "pending" or original is not None or body.recover_only:
        source = recover_criterion_backfill(
            module, run_id, stopped=bool(original and original.cancel_requested),
            governance=get_taxonomy_governance(),
        )
        if original is not None:
            result = backfill_summary(source, link_job_queued=bool(original.result.get("link_job_queued")))
            if result != original.result:
                manager.store.settle_criterion_backfill_result(original.id, result)
                original = manager.get(original.id)
    if body.recover_only:
        return TrainingCriterionBackfillStartResponse(
            run=TrainingCriterionBackfillRunResponse(**source),
            job=_job_response(original) if original is not None else None,
        )
    retryable = {
        int(item["question_id"])
        for item in source["items"]
        if item["status"] in {"failed", "cancelled"}
        and item["error_category"] not in {"response_saved", "version_save", "local_storage", "needs_review"}
    }
    selected = set(body.question_ids or sorted(retryable))
    if not selected or not selected.issubset(retryable):
        raise ApiError(
            409,
            "criterion_backfill_retry_not_available",
            "Only failed or cancelled questions can be retried",
        )
    try:
        run, _created = module.create_backfill_run(
            question_ids=sorted(selected),
            request_token=body.request_token.lower(),
            mode=source["mode"],
        )
        job = manager.submit_criterion_backfill({"run_id": run["run_id"], "retry_of_run_id": run_id})
    except CriterionRequestConflict as exc:
        raise ApiError(
            409,
            "criterion_backfill_request_conflict",
            "This backfill request token was already used",
        ) from exc
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            503,
            "criterion_backfill_unavailable",
            "Criterion backfill is temporarily unavailable",
        ) from exc
    return TrainingCriterionBackfillStartResponse(
        run=TrainingCriterionBackfillRunResponse(**run),
        job=_job_response(job),
    )


def _load_criterion_question(
    question_id: int,
    *,
    db_path: Path,
    data_root: Path,
) -> QuestionAnalysisInput:
    try:
        return QuestionAnalysisInputLoader(
            db_path=db_path,
            data_root=data_root,
        ).load((int(question_id),))[0]
    except (KeyError, TypeError, ValueError) as exc:
        raise ApiError(
            404,
            "criterion_question_not_found",
            "Question was not found",
        ) from exc


def _criterion_backfill_job(
    manager: JobManager,
    run_id: str,
) -> JobRecord | None:
    return manager.store.find_latest_job_by_payload(
        job_type="criterion_backfill", payload_equals={"run_id": run_id},
    )


@router.get(
    "/papers",
    response_model=QuestionPaperListResponse,
    responses=QUESTION_SNAPSHOT_ERROR_RESPONSES,
)
def list_papers(
    deleted: bool = False,
    include_analysis: bool = True,
    paper_ids: str | None = None,
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> QuestionPaperListResponse:
    try:
        selected = ([int(value) for value in paper_ids.split(',') if value.strip().isdigit()]
                    if paper_ids is not None else None)
        rows = service.list_papers(deleted=deleted, include_analysis=include_analysis, paper_ids=selected)
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    items = [QuestionPaperListItem(**row) for row in rows]
    return QuestionPaperListResponse(items=items, total=len(items))


@router.post("/import-fingerprints")
def match_paper_files(digests: list[str], service: QuestionBankWriteService = Depends(get_question_bank_write_service)):
    from question_bank.database.schema import connect
    if len(digests) > 500 or any(len(key) != 64 or key.strip("0123456789abcdef") for key in digests):
        raise HTTPException(422, "文件摘要格式不正确")
    if not digests or not service.db_path.exists():
        return {}
    with connect(service.db_path, update_read_models=False) as conn:
        return {row[0]: row[1] for row in conn.execute("""
            SELECT content_fingerprint,MIN(id) FROM papers
            WHERE content_fingerprint IN (SELECT value FROM json_each(?))
              AND COALESCE(import_status,'') <> 'deleted' GROUP BY content_fingerprint
        """, (json.dumps(digests),))}


@router.get("/papers/{paper_id}/proof")
def read_paper_proof(paper_id: int, service: QuestionBankWriteService = Depends(get_question_bank_write_service)):
    from question_bank.services.paper_proof import proof
    try:
        return proof(service, paper_id)
    except LookupError:
        raise HTTPException(404, "试卷不在目录中") from None
    except (ValueError, OSError, SQLiteError):
        raise HTTPException(503, "暂时无法读取校对资料") from None


def _reextract_original(service, paper_id, change=None):
    from question_bank.services.paper_proof import StaleProof
    from question_bank.services.paper_reextract import reextract
    try:
        return reextract(service, paper_id, change)
    except StaleProof:
        raise HTTPException(409, "原卷或题库内容已变化，请重新预览") from None
    except (FileNotFoundError, LookupError):
        raise HTTPException(404, "未找到可读取的原卷，原题已保留") from None
    except ValueError:
        raise HTTPException(422, "无法安全更新所选题面，请核对原卷和题号") from None
    except (OSError, SQLiteError, RuntimeError):
        raise HTTPException(503, "重新提取未完成，请重新打开试卷核实") from None


@router.post("/papers/{paper_id}/reextract")
def preview_paper_reextract(paper_id: int, service: QuestionBankWriteService = Depends(get_question_bank_write_service)):
    return _reextract_original(service, paper_id)


@router.put("/papers/{paper_id}/reextract")
def apply_paper_reextract(paper_id: int, body: PaperReextractChange,
                          service: QuestionBankWriteService = Depends(get_question_bank_write_service)):
    return _reextract_original(service, paper_id, body)


@router.post("/papers/{paper_id}/reread")
def reread_paper_material(paper_id: int, page: int = Query(0, ge=0), question: int = Query(0, ge=0),
                          image: int = Query(-1, ge=-1),
                          service: QuestionBankWriteService = Depends(get_question_bank_write_service),
                          reader: QuestionBankReadService = Depends(get_question_bank_read_service)):
    from question_bank.services.paper_proof import reread_material
    try:
        return reread_material(service, reader, paper_id, page=page, question=question, image=image)
    except LookupError:
        raise HTTPException(404, "找不到本卷的对应资料") from None
    except (OSError, RuntimeError, ValueError, ControlledFileExpired, ControlledFileForbidden, ControlledFileTypeError):
        raise HTTPException(422, "本机识别未完成，原题已保留") from None


@router.put("/papers/{paper_id}/proof")
def correct_paper(paper_id: int, body: PaperProofChange,
                  service: QuestionBankWriteService = Depends(get_question_bank_write_service)):
    from question_bank.services.paper_proof import StaleProof, save_proof
    try:
        return save_proof(service, paper_id, body)
    except StaleProof:
        raise HTTPException(409, "试卷已更新，请重新打开") from None
    except LookupError:
        raise HTTPException(404, "试卷不在目录中") from None
    except ValueError:
        raise HTTPException(422, "请检查题号、题干以及配图") from None
    except (OSError, SQLiteError):
        raise HTTPException(503, "校对保存异常，请重新打开核实") from None


@router.get("/papers/{paper_id}/original")
def paper_original(paper_id: int, page: int = Query(0, ge=0),
                   service: QuestionBankWriteService = Depends(get_question_bank_write_service)):
    from question_bank.services.paper_proof import original
    try:
        value = original(service, paper_id, page)
    except (LookupError, OSError, ValueError, RuntimeError):
        raise HTTPException(404, "原卷暂时无法预览") from None
    if page:
        return Response(value, media_type="image/png", headers=NO_STORE_HEADERS)
    return value


@router.post(
    "/papers/permanent-deletion-impact",
    response_model=QuestionPaperPermanentDeleteImpactResponse,
)
def preview_paper_permanent_deletion(
    body: QuestionPaperPermanentDeleteImpactRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionPaperPermanentDeleteImpactResponse:
    try:
        impact = service.preview_paper_permanent_delete(
            PaperPermanentDeleteSelection(
                id=item.id,
                expected_updated_at=item.expected_updated_at,
            )
            for item in body.selections
        )
    except PaperStateNotFound as exc:
        raise ApiError(
            404,
            "paper_not_found",
            "找不到这份试卷。请刷新题库后重试。",
        ) from exc
    return QuestionPaperPermanentDeleteImpactResponse(**impact.__dict__)


@router.post(
    "/papers/permanent-delete",
    response_model=QuestionPaperPermanentDeleteResponse,
)
def permanently_delete_papers(
    body: QuestionPaperPermanentDeleteRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionPaperPermanentDeleteResponse:
    try:
        result = service.permanently_delete_papers(
            (
                PaperPermanentDeleteSelection(
                    id=item.id,
                    expected_updated_at=item.expected_updated_at,
                )
                for item in body.selections
            ),
            confirmation_phrase=body.confirmation_phrase,
            request_token=uuid.uuid4().hex,
        )
    except PaperStateNotFound as exc:
        raise ApiError(
            404,
            "paper_not_found",
            "找不到这份试卷。请刷新题库后重试。",
        ) from exc
    except PaperPermanentDeleteConflict as exc:
        raise ApiError(
            409,
            "paper_permanent_delete_conflict",
            "试卷内容已发生变化。请刷新题库，重新查看影响后再删除。",
        ) from exc
    except PaperPermanentDeleteDependencyConflict as exc:
        raise ApiError(
            409,
            "paper_permanent_delete_dependency_conflict",
            "题库中存在当前版本无法安全处理的关联数据。请先更新应用，再重新删除；本次没有删除任何内容。",
        ) from exc
    except PaperPermanentDeleteConfirmationMismatch as exc:
        raise ApiError(
            422,
            "paper_permanent_delete_confirmation_mismatch",
            "确认文字不匹配。请按提示完整输入后再删除。",
        ) from exc
    except PaperPermanentDeleteStorageIncomplete as exc:
        raise ApiError(
            409,
            "paper_permanent_delete_storage_incomplete",
            "试卷文件未通过安全删除检查。请关闭可能占用文件的 Word 或 PDF 后重试；本次没有删除任何内容。",
        ) from exc
    return QuestionPaperPermanentDeleteResponse(
        deleted_paper_ids=list(result.deleted_paper_ids),
        deleted_question_count=result.deleted_question_count,
        deleted_tag_count=result.deleted_tag_count,
        deleted_analysis_record_count=result.deleted_analysis_record_count,
        removed_training_link_count=result.removed_training_link_count,
        removed_knowledge_graph_link_count=result.removed_knowledge_graph_link_count,
        deleted_file_count=result.deleted_file_count,
        skipped_shared_file_count=result.skipped_shared_file_count,
        storage_cleanup_pending=result.storage_cleanup_pending,
        post_delete_updates_pending=result.post_delete_updates_pending,
    )


@router.patch(
    "/papers/{paper_id}",
    response_model=QuestionPaperMetadataWriteResponse,
    responses=PAPER_METADATA_WRITE_ERROR_RESPONSES,
)
def update_paper_metadata(
    paper_id: int,
    body: QuestionPaperMetadataUpdateRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionPaperMetadataWriteResponse:
    try:
        result = service.update_paper_metadata(
            paper_id,
            expected_updated_at=body.expected_updated_at,
            metadata=PaperMetadataUpdate(
                title=body.metadata.title,
                year=body.metadata.year,
                province=body.metadata.province,
                city=body.metadata.city,
                district=body.metadata.district,
                exam_type=body.metadata.exam_type,
                grade=body.metadata.grade,
                semester=body.metadata.semester,
                folder_name=body.metadata.folder_name,
                textbook_version=body.metadata.textbook_version,
            ),
        )
    except PaperMetadataNotFound as exc:
        raise ApiError(
            404,
            "paper_not_found",
            "Paper not found",
            {"paper_id": int(paper_id)},
        ) from exc
    except PaperMetadataConflict as exc:
        raise ApiError(
            409,
            "paper_metadata_conflict",
            "Paper metadata changed; refresh and retry",
            {
                "paper_id": int(paper_id),
                "current_updated_at": exc.current_updated_at,
            },
        ) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "paper_metadata_invalid",
            "Paper metadata is invalid",
            {"paper_id": int(paper_id)},
        ) from exc
    return _paper_metadata_write_response(result)


@router.post(
    "/papers/{paper_id}/trash",
    response_model=QuestionPaperStateWriteResponse,
    responses=PAPER_STATE_WRITE_ERROR_RESPONSES,
    include_in_schema=False,
)
def trash_paper(
    paper_id: int,
    body: QuestionPaperStateChangeRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionPaperStateWriteResponse:
    return _change_paper_state(
        paper_id,
        expected_updated_at=body.expected_updated_at,
        deleted=True,
        service=service,
    )


@router.post(
    "/papers/{paper_id}/restore",
    response_model=QuestionPaperStateWriteResponse,
    responses=PAPER_STATE_WRITE_ERROR_RESPONSES,
    include_in_schema=False,
)
def restore_paper(
    paper_id: int,
    body: QuestionPaperStateChangeRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
) -> QuestionPaperStateWriteResponse:
    return _change_paper_state(
        paper_id,
        expected_updated_at=body.expected_updated_at,
        deleted=False,
        service=service,
    )


@router.get(
    "/facets",
    response_model=QuestionFacetsResponse,
    responses=QUESTION_SNAPSHOT_ERROR_RESPONSES,
)
def list_question_facets(
    question_number: str | None = None,
    keyword: str | None = None,
    knowledge_point: str | None = None,
    knowledge_points: Annotated[list[str] | None, Query()] = None,
    type_keys: Annotated[list[str] | None, Query()] = None,
    missing_type: bool = False,
    missing_knowledge: bool = False,
    skill_keys: Annotated[list[str] | None, Query()] = None,
    skill_unlinked: bool = False,
    exam_same_type: bool = False,
    abilities: Annotated[list[str] | None, Query()] = None,
    methods: Annotated[list[str] | None, Query()] = None,
    thoughts: Annotated[list[str] | None, Query()] = None,
    models: Annotated[list[str] | None, Query()] = None,
    special_types: Annotated[list[str] | None, Query()] = None,
    error_types: Annotated[list[str] | None, Query()] = None,
    error_pattern_categories: Annotated[list[str] | None, Query()] = None,
    student_levels: Annotated[list[str] | None, Query()] = None,
    teaching_stages: Annotated[list[str] | None, Query()] = None,
    sub_skills: Annotated[list[str] | None, Query()] = None,
    difficulty_min: Annotated[float | None, Query(ge=1, le=10)] = None,
    difficulty_max: Annotated[float | None, Query(ge=1, le=10)] = None,
    question_types: Annotated[list[str] | None, Query()] = None,
    essay_terms: Annotated[list[str] | None, Query()] = None,
    essay_mode: Literal["any", "all"] = "any",
    paper_ids: Annotated[list[int] | None, Query()] = None,
    years: Annotated[list[str] | None, Query()] = None,
    exam_types: Annotated[list[str] | None, Query()] = None,
    grades: Annotated[list[str] | None, Query()] = None,
    curriculum_volume_ids: Annotated[list[str] | None, Query()] = None,
    exam_scopes: Annotated[list[str] | None, Query()] = None,
    curriculum_sections: Annotated[list[str] | None, Query()] = None,
    tag_status: Literal["all", "tagged", "untagged"] = "all",
    analysis_status: Literal["all", "complete", "incomplete"] = "all",
    criteria_needs_review: bool = False,
    teaching_progress_chapter: str | None = None,
    collapse_duplicates: bool = False,
    scope_mode: Literal["any", "primary", "strict"] = "primary",
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> QuestionFacetsResponse:
    _validate_difficulty_range(difficulty_min, difficulty_max)
    try:
        facets = service.list_facets(
            QuestionReadFilters(
                type_keys=tuple(type_keys or ()),
                missing_type=missing_type,
                missing_knowledge=missing_knowledge,
                skill_keys=tuple(skill_keys or ()),
                skill_unlinked=skill_unlinked,
                exam_same_type=exam_same_type,
                question_number=question_number,
                keyword=keyword,
                knowledge_point=knowledge_point,
                knowledge_points=tuple(knowledge_points or ()),
                abilities=tuple(abilities or ()),
                methods=tuple(methods or ()),
                thoughts=tuple(thoughts or ()),
                models=tuple(models or ()),
                special_types=tuple(special_types or ()),
                error_types=tuple(error_types or ()),
                error_pattern_categories=tuple(error_pattern_categories or ()),
                student_levels=tuple(student_levels or ()),
                teaching_stages=tuple(teaching_stages or ()),
                sub_skills=tuple(sub_skills or ()),
                difficulty_min=difficulty_min,
                difficulty_max=difficulty_max,
                question_types=tuple(question_types or ()),
                essay_terms=tuple(essay_terms or ()), essay_mode=essay_mode,
                paper_ids=tuple(paper_ids or ()),
                years=tuple(years or ()),
                exam_types=tuple(exam_types or ()),
                grades=tuple(grades or ()),
                curriculum_volume_ids=tuple(curriculum_volume_ids or ()),
                exam_scopes=tuple(exam_scopes or ()),
                curriculum_sections=tuple(curriculum_sections or ()),
                tag_status=tag_status,
                analysis_status=analysis_status,
                criteria_needs_review=criteria_needs_review,
                teaching_progress_chapter=teaching_progress_chapter or "",
                collapse_duplicates=collapse_duplicates,
                scope_mode=scope_mode,
            )
        )
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    return QuestionFacetsResponse(**facets)


@router.get(
    "/questions",
    response_model=QuestionListResponse,
    responses=QUESTION_SNAPSHOT_ERROR_RESPONSES,
)
def list_questions(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    question_number: str | None = None,
    keyword: str | None = None,
    knowledge_point: str | None = None,
    knowledge_points: Annotated[list[str] | None, Query()] = None,
    type_keys: Annotated[list[str] | None, Query()] = None,
    primary_type_only: bool = False,
    excluded_question_ids: Annotated[list[int] | None, Query()] = None,
    missing_type: bool = False,
    missing_knowledge: bool = False,
    skill_keys: Annotated[list[str] | None, Query()] = None,
    skill_unlinked: bool = False,
    exam_same_type: bool = False,
    include_skills: bool = False,
    abilities: Annotated[list[str] | None, Query()] = None,
    methods: Annotated[list[str] | None, Query()] = None,
    thoughts: Annotated[list[str] | None, Query()] = None,
    models: Annotated[list[str] | None, Query()] = None,
    special_types: Annotated[list[str] | None, Query()] = None,
    error_types: Annotated[list[str] | None, Query()] = None,
    error_pattern_categories: Annotated[list[str] | None, Query()] = None,
    student_levels: Annotated[list[str] | None, Query()] = None,
    teaching_stages: Annotated[list[str] | None, Query()] = None,
    sub_skills: Annotated[list[str] | None, Query()] = None,
    difficulty_min: Annotated[float | None, Query(ge=1, le=10)] = None,
    difficulty_max: Annotated[float | None, Query(ge=1, le=10)] = None,
    question_types: Annotated[list[str] | None, Query()] = None,
    essay_terms: Annotated[list[str] | None, Query()] = None,
    essay_mode: Literal["any", "all"] = "any",
    question_ids: Annotated[list[int] | None, Query()] = None,
    paper_ids: Annotated[list[int] | None, Query()] = None,
    years: Annotated[list[str] | None, Query()] = None,
    exam_types: Annotated[list[str] | None, Query()] = None,
    grades: Annotated[list[str] | None, Query()] = None,
    curriculum_volume_ids: Annotated[list[str] | None, Query()] = None,
    exam_scopes: Annotated[list[str] | None, Query()] = None,
    curriculum_sections: Annotated[list[str] | None, Query()] = None,
    tag_status: Literal["all", "tagged", "untagged"] = "all",
    analysis_status: Literal["all", "complete", "incomplete"] = "all",
    teaching_progress_chapter: str | None = None,
    sort: Literal[
        "difficulty_desc",
        "difficulty_asc",
        "frequency_desc",
        "frequency_asc",
        # Legacy values remain accepted so old bookmarks and local clients do
        # not break; the product UI no longer presents them.
        "newest",
        "paper_order",
        "difficulty",
        "frequency_midterm",
        "frequency_final",
        "frequency_zhongkao",
        "frequency_contextual",
    ] = "newest",
    compact: bool = False,
    criteria_needs_review: bool = False,
    collapse_duplicates: bool = False,
    scope_mode: Literal["any", "primary", "strict"] = "primary",
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> QuestionListResponse:
    _validate_difficulty_range(difficulty_min, difficulty_max)
    if question_ids is not None and len(question_ids) > 500:
        raise ApiError(
            422,
            "invalid_question_ids",
            "question_ids supports at most 500 values",
        )

    try:
        result = service.list_questions(
            QuestionReadFilters(
                type_keys=tuple(type_keys or ()),
                primary_type_only=primary_type_only,
                excluded_question_ids=tuple(excluded_question_ids or ()),
                missing_type=missing_type,
                missing_knowledge=missing_knowledge,
                skill_keys=tuple(skill_keys or ()),
                skill_unlinked=skill_unlinked,
                exam_same_type=exam_same_type,
                include_skills=include_skills,
                page=page,
                page_size=page_size,
                question_ids=tuple(question_ids or ()),
                question_number=question_number,
                keyword=keyword,
                knowledge_point=knowledge_point,
                knowledge_points=tuple(knowledge_points or ()),
                abilities=tuple(abilities or ()),
                methods=tuple(methods or ()),
                thoughts=tuple(thoughts or ()),
                models=tuple(models or ()),
                special_types=tuple(special_types or ()),
                error_types=tuple(error_types or ()),
                error_pattern_categories=tuple(error_pattern_categories or ()),
                student_levels=tuple(student_levels or ()),
                teaching_stages=tuple(teaching_stages or ()),
                sub_skills=tuple(sub_skills or ()),
                difficulty_min=difficulty_min,
                difficulty_max=difficulty_max,
                question_types=tuple(question_types or ()),
                essay_terms=tuple(essay_terms or ()), essay_mode=essay_mode,
                paper_ids=tuple(paper_ids or ()),
                years=tuple(years or ()),
                exam_types=tuple(exam_types or ()),
                grades=tuple(grades or ()),
                curriculum_volume_ids=tuple(curriculum_volume_ids or ()),
                exam_scopes=tuple(exam_scopes or ()),
                curriculum_sections=tuple(curriculum_sections or ()),
                tag_status=tag_status,
                analysis_status=analysis_status,
                sort=sort,
                criteria_needs_review=criteria_needs_review,
                teaching_progress_chapter=teaching_progress_chapter or "",
                collapse_duplicates=collapse_duplicates,
                scope_mode=scope_mode,
            )
        )
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    items = result.items
    if compact:
        items = [_compact_question_list_item(item) for item in items]
    return QuestionListResponse(
        items=[QuestionListItem(**item) for item in items],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        total_pages=result.total_pages,
    )


@router.get(
    "/question-refs",
    response_model=QuestionRefListResponse,
    responses=QUESTION_SNAPSHOT_ERROR_RESPONSES,
)
def list_question_refs(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=500)] = 500,
    paper_ids: Annotated[list[int] | None, Query()] = None,
    analysis_status: Literal["all", "complete", "incomplete"] = "all",
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> QuestionRefListResponse:
    """Slim question identity rows for poll-driven UI refresh cascades."""
    try:
        result = service.list_question_refs(
            QuestionReadFilters(
                page=page,
                page_size=page_size,
                paper_ids=tuple(paper_ids or ()),
                analysis_status=analysis_status,
                sort="paper_order",
            )
        )
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    return QuestionRefListResponse(
        items=[QuestionRefListItem(**item) for item in result.items],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
        total_pages=result.total_pages,
    )


def _compact_question_list_item(item: dict[str, Any]) -> dict[str, Any]:
    """Drop answer document blocks from list previews; detail remains lossless."""

    compact_item = dict(item)
    rich_content = dict(compact_item.get("rich_content") or {})
    rich_content["answer_blocks"] = []
    rich_content["answer_block_count"] = 0
    compact_item["rich_content"] = rich_content
    return compact_item


@router.get(
    "/questions/{question_id}/similar",
    response_model=SimilarQuestionListResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Question not found"},
        **QUESTION_SNAPSHOT_ERROR_RESPONSES,
    },
)
def list_similar_questions(
    question_id: int,
    limit: Annotated[int, Query(ge=1, le=20)] = 6,
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> SimilarQuestionListResponse:
    try:
        items = service.find_similar_questions(question_id, limit=limit)
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    if items is None:
        raise ApiError(
            404,
            "question_not_found",
            "Question not found",
            {"question_id": int(question_id)},
        )
    return SimilarQuestionListResponse(
        question_id=int(question_id),
        items=[SimilarQuestionItem(**item) for item in items],
    )


@router.get(
    "/questions/{question_id}/solution-evidence",
    response_model=QuestionSolutionEvidenceResponse,
    responses={404: {"model": ErrorResponse}},
)
def get_question_solution_evidence(
    question_id: int,
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
    data_root: Path = Depends(get_data_root),
) -> QuestionSolutionEvidenceResponse:
    try:
        exists = service.has_active_question(question_id)
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    if not exists:
        raise ApiError(
            404,
            "question_not_found",
            "Question not found",
            {"question_id": int(question_id)},
        )
    from question_bank.services.question_skill_index import point_display_labels
    from question_bank.solution_evidence.part_assessments import load_profiles
    profile = load_profiles(question_bank_db_path, [question_id], data_root=data_root).get(question_id)
    if profile and profile["available"]:
        return QuestionSolutionEvidenceResponse(
            question_id=int(question_id), available=True,
            evidence_version_id=profile["evidence_version_id"],
            status=profile["evidence_status"], evidence=profile["evidence"],
            point_labels=point_display_labels(question_bank_db_path, profile["evidence_version_id"]),
            part_assessments=profile["parts"], assessment_revision=profile["revision"],
        )
    historical = SolutionEvidenceRepository(question_bank_db_path).historical_status(question_id)
    version_id, status = historical or (None, None)
    return QuestionSolutionEvidenceResponse(
        question_id=question_id, available=False,
        evidence_version_id=version_id, status=status,
    )


@router.get(
    "/questions/{question_id}",
    response_model=QuestionDetailResponse,
    responses=QUESTION_SNAPSHOT_ERROR_RESPONSES,
)
def get_question(
    question_id: int,
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> QuestionDetailResponse:
    try:
        item = service.get_question(question_id)
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    if item is None:
        raise ApiError(
            404,
            "question_not_found",
            "Question not found",
            {"question_id": int(question_id)},
        )
    return QuestionDetailResponse(**item)


@router.put(
    "/questions/{question_id}/teaching-progress",
    response_model=QuestionDetailResponse,
    responses={**QUESTION_SNAPSHOT_ERROR_RESPONSES, **QUESTION_WRITE_ERROR_RESPONSES},
)
def set_question_teaching_progress(
    question_id: int,
    body: QuestionTeachingProgressWriteRequest,
    service: QuestionBankWriteService = Depends(get_question_bank_write_service),
    read_service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> QuestionDetailResponse:
    try:
        service.set_teaching_progress(
            question_id, expected_revision=body.expected_revision, mode=body.mode,
            min_volume_id=body.min_volume_id,
        )
    except (QuestionWriteNotFound, QuestionWriteConflict) as exc:
        _raise_question_write_api_error(exc, question_id)
    except ValueError as exc:
        raise ApiError(422, "question_teaching_progress_invalid", str(exc)) from exc
    return get_question(question_id, read_service)


@router.patch(
    "/questions/{question_id}/error-patterns/{pattern_id}",
    response_model=QuestionDetailResponse,
    responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
)
def edit_question_error_pattern(
    question_id: int,
    pattern_id: int,
    body: QuestionErrorPatternEditRequest,
    db_path: Path = Depends(get_question_bank_db_path),
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> QuestionDetailResponse:
    from backend.error_causes import CAUSE_CATEGORIES
    from question_bank.database.schema import connect
    from question_bank.services.error_pattern_service import (
        reject_pattern,
        rename_patterns,
    )

    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT question_id, pattern, status FROM question_error_patterns WHERE id=?",
            (int(pattern_id),),
        ).fetchone()
        if row is None or int(row["question_id"]) != int(question_id):
            raise ApiError(404, "error_pattern_not_found", "Typical error not found")
        if row["status"] not in ("confirmed", "candidate") or (
            str(row["pattern"]) != body.expected_pattern
        ):
            raise ApiError(409, "error_pattern_changed", "Typical error has changed")
        if body.action == "reject":
            changed = reject_pattern(
                db_path, pattern_id=pattern_id, question_id=question_id,
                connection=conn,
            )
        else:
            name = str(body.pattern or "").strip() or str(body.expected_pattern)
            category = str(body.category or "").strip() or None
            if len(name) > 80 or (
                category is not None and category not in CAUSE_CATEGORIES[:-1]
            ):
                raise ApiError(422, "error_pattern_invalid", "Typical error name or category is invalid")
            update_skill = "skill_key" in body.model_fields_set
            skill_key = str(body.skill_key).strip() if body.skill_key else None
            if update_skill and skill_key is not None:
                selectable = {
                    item["key"]
                    for item in service.question_skill_options(question_id)
                }
                if skill_key not in selectable:
                    raise ApiError(
                        422,
                        "error_pattern_skill_invalid",
                        "The linked skill is not one of this question's skills",
                    )
            try:
                changed = rename_patterns(
                    db_path, question_ids=[question_id], pattern_id=pattern_id,
                    old_pattern=body.expected_pattern, new_pattern=name,
                    category=category, connection=conn,
                    skill_key=skill_key, update_skill=update_skill,
                ) > 0
            except ValueError as exc:
                raise ApiError(409, "error_pattern_conflict", str(exc)) from exc
        if not changed:
            raise ApiError(409, "error_pattern_changed", "Typical error has changed")
    return get_question(question_id, service)


@router.get(
    "/questions/{question_id}/assets/{asset_index}",
    response_class=FileResponse,
    responses={
        200: {"content": QUESTION_IMAGE_CONTENT},
        **QUESTION_SNAPSHOT_ERROR_RESPONSES,
    },
)
def get_question_asset(
    question_id: int,
    asset_index: int,
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> FileResponse:
    details = {
        "question_id": int(question_id),
        "asset_index": int(asset_index),
    }
    try:
        resolved = service.resolve_asset(question_id, asset_index)
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    except (
        QuestionMediaNotFound,
        ControlledFileExpired,
        ControlledFileForbidden,
        ControlledFileTypeError,
    ) as exc:
        _raise_question_media_api_error(exc, details)
    return FileResponse(
        resolved.path,
        media_type=resolved.media_type,
        headers=NO_STORE_HEADERS,
    )


@router.get(
    "/questions/{question_id}/previews/{preview_type}",
    response_class=FileResponse,
    responses={
        200: {"content": QUESTION_IMAGE_CONTENT},
        **QUESTION_SNAPSHOT_ERROR_RESPONSES,
    },
)
def get_question_preview(
    question_id: int,
    preview_type: Literal["question", "answer"],
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> FileResponse:
    details = {
        "question_id": int(question_id),
        "preview_type": preview_type,
    }
    try:
        resolved = service.resolve_preview(question_id, preview_type)
    except QuestionBankSnapshotError as exc:
        _raise_question_snapshot_api_error(exc)
    except (
        QuestionMediaNotFound,
        ControlledFileExpired,
        ControlledFileForbidden,
        ControlledFileTypeError,
    ) as exc:
        _raise_question_media_api_error(exc, details)
    return FileResponse(
        resolved.path,
        media_type=resolved.media_type,
        headers=NO_STORE_HEADERS,
    )


def _raise_question_snapshot_api_error(
    exc: QuestionBankSnapshotError,
) -> NoReturn:
    if isinstance(exc, QuestionBankSnapshotBusy):
        raise ApiError(
            503,
            "question_bank_snapshot_busy",
            "Question bank snapshot is temporarily busy",
            headers={**NO_STORE_HEADERS, "Retry-After": "1"},
        ) from exc
    raise ApiError(
        503,
        "question_bank_snapshot_unavailable",
        "Question bank snapshot is unavailable",
        headers=NO_STORE_HEADERS,
    ) from exc


def _raise_taxonomy_storage_api_error(exc: Exception) -> NoReturn:
    error_number = getattr(exc, "errno", None)
    if isinstance(exc, PermissionError) or error_number in {
        errno.EACCES,
        errno.EPERM,
        errno.EROFS,
    }:
        raise ApiError(
            503,
            "taxonomy_storage_read_only",
            "Taxonomy storage is not writable",
            {
                "category": "read_only",
                "requires_restart": True,
            },
            headers=NO_STORE_HEADERS,
        ) from exc

    message = str(exc).casefold()
    if isinstance(exc, TimeoutError) or (
        isinstance(exc, TaxonomyStorageError)
        and "timed out waiting for taxonomy lock" in message
    ):
        raise ApiError(
            503,
            "taxonomy_storage_busy",
            "Taxonomy review storage is temporarily busy",
            {"category": "busy"},
            headers={**NO_STORE_HEADERS, "Retry-After": "1"},
        ) from exc

    if isinstance(exc, RuntimeError) or (
        isinstance(exc, TaxonomyStorageError)
        and ("invalid" in message or "ambiguous" in message)
    ):
        raise ApiError(
            503,
            "taxonomy_storage_invalid",
            "Taxonomy review storage requires local repair",
            {"category": "invalid"},
            headers=NO_STORE_HEADERS,
        ) from exc

    raise ApiError(
        503,
        "taxonomy_storage_unavailable",
        "Taxonomy storage is temporarily unavailable",
        {"category": "unavailable"},
        headers=NO_STORE_HEADERS,
    ) from exc


def _validate_difficulty_range(
    difficulty_min: float | None,
    difficulty_max: float | None,
) -> None:
    if (difficulty_min is None) != (difficulty_max is None):
        raise ApiError(
            422,
            "invalid_difficulty_range",
            "Both difficulty_min and difficulty_max are required",
        )
    if (
        difficulty_min is not None
        and difficulty_max is not None
        and difficulty_min > difficulty_max
    ):
        raise ApiError(
            422,
            "invalid_difficulty_range",
            "difficulty_min must not exceed difficulty_max",
        )


def _question_write_response(result: QuestionWriteResult) -> QuestionWriteResponse:
    return QuestionWriteResponse(
        question_id=result.question_id,
        revision=result.revision,
        deleted=result.deleted,
        tags=[
            {
                "tag_type": tag.tag_type,
                "tag_value": tag.tag_value,
                "confidence": tag.confidence,
            }
            for tag in result.tags
        ],
    )


def _paper_metadata_write_response(
    result: PaperMetadataWriteResult,
) -> QuestionPaperMetadataWriteResponse:
    return QuestionPaperMetadataWriteResponse(
        id=result.id,
        title=result.title,
        year=result.year,
        province=result.province,
        city=result.city,
        district=result.district,
        exam_type=result.exam_type,
        grade=result.grade,
        semester=result.semester,
        folder_name=result.folder_name,
        textbook_version=result.textbook_version,
        updated_at=result.updated_at,
        display_only=result.display_only,
    )


def _change_paper_state(
    paper_id: int,
    *,
    expected_updated_at: str,
    deleted: bool,
    service: QuestionBankWriteService,
) -> QuestionPaperStateWriteResponse:
    try:
        result = service.set_paper_deleted(
            paper_id,
            expected_updated_at=expected_updated_at,
            deleted=deleted,
        )
    except PaperStateNotFound as exc:
        raise ApiError(
            404,
            "paper_not_found",
            "Paper not found",
            {"paper_id": int(paper_id)},
        ) from exc
    except PaperStateConflict as exc:
        raise ApiError(
            409,
            "paper_state_conflict",
            "Paper state changed; refresh and retry",
            {
                "paper_id": int(paper_id),
                "current_updated_at": exc.current_updated_at,
                "deleted": exc.deleted,
            },
        ) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "paper_state_invalid",
            "Paper state request is invalid",
            {"paper_id": int(paper_id)},
        ) from exc
    return _paper_state_write_response(result)


def _paper_state_write_response(
    result: PaperStateWriteResult,
) -> QuestionPaperStateWriteResponse:
    return QuestionPaperStateWriteResponse(
        id=result.id,
        deleted=result.deleted,
        import_status=result.import_status,
        updated_at=result.updated_at,
        affected_question_count=result.affected_question_count,
    )


def _raise_question_write_api_error(
    exc: Exception,
    question_id: int,
) -> NoReturn:
    if isinstance(exc, QuestionWriteConflict):
        raise ApiError(
            409,
            "question_write_conflict",
            "Question changed; refresh and retry",
            {
                "question_id": int(question_id),
                "current_revision": exc.current_revision,
            },
        ) from exc
    raise ApiError(
        404,
        "question_not_found",
        "Question not found",
        {"question_id": int(question_id)},
    ) from exc


def _raise_question_media_api_error(
    exc: Exception,
    details: dict[str, object],
) -> NoReturn:
    if isinstance(exc, QuestionMediaNotFound):
        raise ApiError(
            404,
            "question_media_not_found",
            "Question media resource not found",
            details,
            headers=NO_STORE_HEADERS,
        ) from exc
    if isinstance(exc, ControlledFileExpired):
        raise ApiError(
            410,
            "question_media_expired",
            "Question media resource is no longer available",
            details,
            headers=NO_STORE_HEADERS,
        ) from exc
    if isinstance(exc, ControlledFileForbidden):
        raise ApiError(
            403,
            "question_media_forbidden",
            "Question media resource is outside the allowed storage boundary",
            details,
            headers=NO_STORE_HEADERS,
        ) from exc
    raise ApiError(
        415,
        "question_media_type_not_supported",
        "Question media type is not supported",
        details,
        headers=NO_STORE_HEADERS,
    ) from exc
