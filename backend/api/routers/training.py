from __future__ import annotations

import json
import math
import re
import sqlite3
import uuid
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict
from hashlib import blake2b
from pathlib import Path
from tempfile import SpooledTemporaryFile
from typing import Any, Callable, NoReturn
from urllib.parse import unquote

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, TypeAdapter
from starlette.concurrency import run_in_threadpool

from backend.api.app import ApiError, ErrorResponse
from backend.api.read_connections import RequestReadContextCleanupError
from backend.api.dependencies import (
    get_diagnosis_profile_service,
    get_assembly_workspace_service,
    get_job_manager,
    get_personalized_paper_module,
    get_personalized_recommendation_module,
    get_request_diagnosis_profile_service,
    get_training_assessment_module,
    get_training_submission_module,
    get_grading_db,
    get_question_bank_db_path,
)
from backend.api.schemas.training import (
    PersonalizedPaperBatchCreateRequest,
    PersonalizedPaperBatchListResponse,
    PersonalizedPaperBatchResponse,
    PersonalizedPaperBatchRetryRequest,
    PersonalizedPaperCreateRequest,
    PersonalizedPaperInstanceListResponse,
    PersonalizedPaperInstanceResponse,
    PersonalizedRecommendationCreateRequest,
    PersonalizedRecommendationDraftResponse,
    PersonalizedRecommendationEditRequest,
    PersonalizedHandoutExportRequest,
    TrainingFromAssemblyRequest,
    TrainingAssessmentActionRequest,
    TrainingAssessmentOutcomeResponse,
    TrainingAssessmentReviewRequest,
    TrainingAssessmentStartRequest,
    TrainingDiagnosisRequest,
    TrainingExamScopeRequest,
    TrainingGroupingRequest,
    TrainingScopeRequest,
    TrainingDiagnosisResponse,
    TrainingDiagnosisSummaryResponse,
    TrainingDraftKeyStepMatchesResponse,
    TrainingKeyStepTypeStatsResponse,
    TrainingPaperDiagnosisResponse,
    TrainingPaperCatalogNode,
    TrainingPaperEvidenceReference,
    TrainingPaperStudent,
    TrainingPaperWeakPoint,
    TrainingWeakPointSummary,
    TrainingDisplayDiagnosisResponse,
    TrainingDisplaySharedDiagnosisResponse,
    TrainingDisplayWeakPoint,
    TrainingDisplayPointMetadata,
    TrainingDisplayPointValues,
    TrainingDisplayCatalogNode,
    TrainingEvidenceReplayRequest,
    TrainingEvidenceReplayResponse,
    TrainingEvidenceSyncRequest,
    TrainingFeedbackResponse,
    TrainingOverviewRequest,
    TrainingOverviewResponse,
    TrainingPaperDetailResponse,
    TrainingPaperListResponse,
    TrainingScanBatchCreateRequest,
    TrainingScanBatchListResponse,
    TrainingScanBatchResponse,
    TrainingScanPageResolveRequest,
    TrainingSubmissionCancelRequest,
)
from backend.api.routers.jobs import _job_response
from backend.api.schemas.jobs import JobResponse
from backend.jobs.manager import JobManager
from backend.jobs.training_handout import checked_handout_draft
from backend.training_assessment import (
    AssessmentActionCommand,
    AssessmentInputInvalid,
    AssessmentOperationConflict,
    AssessmentReviewConflict,
    AssessmentRevisionConflict,
    EvidenceReviewConflict,
    EvidenceSourceInvalid,
    EvidenceSyncCommand,
    EvidenceSyncConflict,
    ReviewPointCommand,
    SubmissionAssessmentNotFound,
    TrainingAssessmentError,
    TrainingAssessmentModule,
    TrainingEvidenceError,
)
from integration.data_generation import commit_generation, data_version_token
from integration.diagnosis_profile_service import DiagnosisProfileService
from integration.mastery_overview import build_mastery_overview, overview_payload
from integration.result_cache import ResultCache, get_or_compute_versioned
from integration.semester_mastery_store import publication_identity
from question_bank.services.question_read_service import QuestionBankSnapshotError
from question_bank.personalized_papers import (
    CreatePaperCommand,
    FreezePaperCommand,
    PaperArtifactNotFound,
    PaperBudgetExceeded,
    PaperInstanceNotFound,
    PaperInvalid,
    PaperRenderUnavailable,
    PaperRevisionConflict,
    PaperSourceChanged,
    PersonalizedPaperError,
    PersonalizedPaperModule,
)
from question_bank.personalized_papers.module import PaperBatchInProgress
from question_bank.recommendation.personalized import (
    PersonalizedRecommendationConfig,
    PersonalizedRecommendationModule,
    RecommendationDraftNotFound,
    RecommendationEditCommand,
    RecommendationEditInvalid,
    RecommendationRequestConflict,
    RecommendationRevisionConflict,
    RecommendationSourceChanged,
)
from question_bank.training_submissions import (
    MAX_UPLOAD_BYTES,
    CancelSubmissionCommand,
    CreateScanBatchCommand,
    IngestUploadCommand,
    InvalidSubmissionUpload,
    ResolvePageCommand,
    SubmissionNotFound,
    SubmissionRequestConflict,
    SubmissionRevisionConflict,
    TrainingSubmissionError,
    TrainingSubmissionModule,
)

router = APIRouter(prefix="/api/training", tags=["training"])
TRAINING_DATABASE_RESPONSES = {
    503: {
        "model": ErrorResponse,
        "description": "Training data is temporarily unavailable",
    }
}
PERSONALIZED_PAPER_UPLOAD_LIMIT = 50 * 1024 * 1024
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
_GROUPING_RESULT_CACHE = ResultCache(limit=8)
_DIAGNOSIS_RESPONSE_CACHE = ResultCache(limit=8)
_GROUPING_RESPONSE_ADAPTER = TypeAdapter(TrainingDiagnosisResponse.model_fields['grouping'].annotation)


def _diagnosis_summary(public):
    point_fields = TrainingWeakPointSummary.model_fields
    def points(values):
        return [{key: value for key, value in point.items() if key in point_fields}
                for point in values]
    return {**public, 'include_student_detail': False,
            'students': [{**student, 'weak_points': points(student['weak_points'])}
                         for student in public['students']],
            'group_weak_points': points(public.get('group_weak_points', []))}


def _diagnosis_display(public):
    point_fields = TrainingDisplayWeakPoint.model_fields
    node_fields = TrainingDisplayCatalogNode.model_fields

    def points(values):
        return [{**{key: value for key, value in point.items()
                    if key in point_fields},
                 'source_reference_count': len(point['source_question_refs'])}
                for point in values]
    return {**public, 'response_mode': 'display',
            'students': [{**student, 'weak_points': points(student['weak_points'])}
                         for student in public['students']],
            'group_weak_points': points(public.get('group_weak_points', [])),
            'knowledge_catalog': [{key: value for key, value in node.items()
                                   if key in node_fields}
                                  for node in public.get('knowledge_catalog', [])],
            'knowledge_associations': []}


def _diagnosis_display_shared(public) -> TrainingDisplaySharedDiagnosisResponse:
    catalog: list[TrainingDisplayPointMetadata] = []
    positions: dict[tuple[str, str, str | None], int] = {}
    point_fields = TrainingDisplayWeakPoint.model_fields
    node_fields = TrainingDisplayCatalogNode.model_fields

    def values(points) -> list[TrainingDisplayPointValues]:
        result = []
        for source in points:
            # Validate the same display fields once before packing. Evidence
            # details are not copied into intermediate summary/display trees.
            point = TrainingDisplayWeakPoint.model_validate({
                **{key: source[key] for key in point_fields if key in source},
                'source_reference_count': len(source['source_question_refs']),
            })
            if point.mastery is not None and not math.isfinite(point.mastery):
                raise ValueError('non-finite diagnosis number')
            key = (point.knowledge_key, point.knowledge_point, point.parent_knowledge_key)
            index = positions.get(key)
            if index is None:
                index = len(catalog)
                positions[key] = index
                catalog.append(TrainingDisplayPointMetadata(
                    knowledge_key=point.knowledge_key, knowledge_point=point.knowledge_point,
                    parent_knowledge_key=point.parent_knowledge_key))
            result.append((index, point.mastery, point.tier, point.observation_count,
                           point.evidence_count, point.source_reference_count))
        return result

    students = [{**_public_training_mapping(
                    {key: value for key, value in student.items() if key != 'weak_points'},
                    reject_nonfinite=True),
                 'weak_points': values(student['weak_points'])} for student in public['students']]
    group_points = values(public.get('group_weak_points', []))
    header = _public_training_mapping({key: value for key, value in public.items()
        if key not in {'response_mode', 'students', 'group_weak_points', 'knowledge_catalog', 'knowledge_associations'}},
        reject_nonfinite=True)
    model = TrainingDisplaySharedDiagnosisResponse.model_validate({
        **header,
        'knowledge_catalog': [{key: value for key, value in node.items()
                               if key in node_fields}
                              for node in public.get('knowledge_catalog', [])],
        'knowledge_associations': [],
        'response_mode': 'display_shared', 'students': students,
        'group_weak_points': group_points, 'weak_point_catalog': catalog,
    })
    _reject_nonfinite_diagnosis_model(model)
    return model


def _diagnosis_paper(public):
    """出卷页字段：在公开数据整理前只保留页面实际使用的键。"""
    ref_fields = TrainingPaperEvidenceReference.model_fields
    point_fields = TrainingPaperWeakPoint.model_fields
    student_fields = TrainingPaperStudent.model_fields
    node_fields = TrainingPaperCatalogNode.model_fields

    def refs(values):
        return [{key: value for key, value in ref.items() if key in ref_fields}
                for ref in values]

    def points(values):
        return [{**{key: value for key, value in point.items()
                    if key in point_fields},
                 'source_question_refs': refs(point['source_question_refs'])}
                for point in values]

    return {**public, 'response_mode': 'paper',
            'students': [{**{key: value for key, value in student.items()
                             if key in student_fields},
                          'weak_points': points(student['weak_points'])}
                         for student in public['students']],
            'group_weak_points': points(public.get('group_weak_points', [])),
            'knowledge_catalog': [{key: value for key, value in node.items()
                                   if key in node_fields}
                                  for node in public.get('knowledge_catalog', [])],
            'knowledge_associations': []}


def _reject_nonfinite_diagnosis_model(model: BaseModel) -> None:
    # Typed fields can convert numeric strings after the public-data walk.
    pending = [model]
    while pending:
        for value in pending.pop().__dict__.values():
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError('non-finite diagnosis number')
            if isinstance(value, BaseModel):
                pending.append(value)
            elif isinstance(value, list):
                pending.extend(item for item in value if isinstance(item, BaseModel))


def _validated_diagnosis_json(public, *, include_student_detail=True, response_mode='full') -> bytes:
    public = {key: value for key, value in public.items() if not str(key).startswith('_')}
    if public.get('diagnosis_identity') != 'question_tag':
        raise ValueError('unexpected diagnosis identity')
    if response_mode == 'display_shared':
        model = _diagnosis_display_shared(public)
        return model.__pydantic_serializer__.to_json(model, exclude_none=True)
    if response_mode == 'display':
        # Select the response fields before walking nested evidence that this
        # view never returns. The retained fields still use the same cleanup
        # and numeric validation as the complete response.
        public = _diagnosis_display(public)
    elif response_mode == 'paper':
        public = _diagnosis_paper(public)
    public = _public_training_mapping(public, reject_nonfinite=True)
    if response_mode in {'display', 'display_shared'}:
        model = TrainingDisplayDiagnosisResponse.model_validate(public)
    elif response_mode == 'paper':
        model = TrainingPaperDiagnosisResponse.model_validate(public)
    else:
        model = (TrainingDiagnosisResponse.model_validate(public) if include_student_detail
                 else TrainingDiagnosisSummaryResponse.model_validate(_diagnosis_summary(public)))
    _reject_nonfinite_diagnosis_model(model)
    return model.__pydantic_serializer__.to_json(model, exclude_none=True)


def _diagnosis_response_bytes(service: DiagnosisProfileService, *, scope, exam_scope,
                             diagnosis=None, grouping_cache_key=None, diagnosis_factory=None,
                             include_student_detail=True, response_mode='full') -> bytes:
    """Serialize the validated response for this request's source snapshot."""
    key = (*service.tag_profile_cache_key(scope=scope, exam_scope=exam_scope),
           'api-diagnosis-json', grouping_cache_key,
           True if response_mode in {'display_shared', 'paper'} else include_student_detail,
           response_mode,
           publication_identity(
               _service_paths(service).qb_db_path,
               exam_scope.get('curriculum_volume_id')))
    value = _DIAGNOSIS_RESPONSE_CACHE.get_or_compute(
        key,
        lambda: (_diagnosis_response_bytes_inner(
            service, scope=scope, exam_scope=exam_scope, diagnosis=diagnosis,
            grouping_cache_key=grouping_cache_key, diagnosis_factory=diagnosis_factory,
            include_student_detail=include_student_detail, response_mode=response_mode),
            service.stale_semester_publication))
    if value[1]:
        service.stale_semester_publication = True
    return value[0]


def _diagnosis_response_bytes_inner(service, *, scope, exam_scope, diagnosis=None,
                                    grouping_cache_key=None, diagnosis_factory=None,
                                    include_student_detail=True, response_mode='full') -> bytes:
    if grouping_cache_key is not None:
        # Grouping only adds the final field to this same source snapshot.
        # The grouping computation already read this complete diagnosis.
        # Reuse it for the base response rather than reading it a second time.
        source = diagnosis if diagnosis is not None else diagnosis_factory()
        base = _diagnosis_response_bytes(service, scope=scope, exam_scope=exam_scope,
            diagnosis={key: value for key, value in source.items() if key != 'grouping'},
            include_student_detail=include_student_detail, response_mode=response_mode)
        public_group = _public_training_mapping({'grouping': source['grouping']}, reject_nonfinite=True)
        grouping = _GROUPING_RESPONSE_ADAPTER.validate_python(public_group.get('grouping'))
        if grouping is None:
            return base
        group_payload = _GROUPING_RESPONSE_ADAPTER.dump_python(grouping, mode='json', exclude_none=True)
        tail = json.dumps(group_payload, ensure_ascii=False, allow_nan=False,
                          separators=(',', ':')).encode('utf-8')
        return base[:-1] + b',"grouping":' + tail + b'}'
    published = (getattr(service, 'materialized_mastery', False)
                 and exam_scope.get('mode') == 'semester' and exam_scope.get('curriculum_volume_id'))
    reader = (getattr(service, 'build_summary_profiles', service.build_profiles)
              if response_mode in {'display', 'display_shared'} and not published else service.build_profiles)
    source = diagnosis if diagnosis is not None else reader(scope=scope, exam_scope=exam_scope)
    # Direct serialization avoids another full dict construction and walk.
    return _validated_diagnosis_json(source, include_student_detail=include_student_detail,
                                    response_mode=response_mode)


def _build_grouped_diagnosis(service, grouping_module, *, scope_dump, exam_scope_dump, grouping,
                             asset_state=()):
    diagnosis = service.build_profiles(
        scope=scope_dump,
        exam_scope=exam_scope_dump,
    )
    if grouping is not None:
        assert grouping_module is not None
        grouping_config = PersonalizedRecommendationConfig(
            paper_mode="shared", scope_keys=tuple(grouping.scope_keys),
            group_scope_keys=tuple(grouping.scope_keys), question_count=grouping.question_count,
            purpose=grouping.purpose, max_questions_per_skill=grouping.max_questions_per_skill,
            max_written_questions=grouping.max_written_questions, recent_activity_count=grouping.recent_activity_count,
            expected_minutes=grouping.expected_minutes, difficulty_min=grouping.difficulty_min,
            difficulty_max=grouping.difficulty_max,
            exclude_current_exam_originals=grouping.exclude_current_exam_originals,
            curriculum_volume_id=grouping.curriculum_volume_id,
            training_intent=grouping.training_intent,
            teaching_progress_chapter_id=grouping.teaching_progress_chapter_id,
            source_years=tuple(grouping.source_years),
            source_exam_types=tuple(grouping.source_exam_types),
            source_paper_ids=tuple(grouping.source_paper_ids),
        )

        def _grouping_compute() -> dict[str, Any]:
            return grouping_module.chapter_groups(
                diagnosis=diagnosis,
                config=grouping_config,
                member_ids=grouping.member_ids,
                target_keys=grouping.target_keys,
                _selection_only=bool(grouping.member_ids),
                graded_activities=service.graded_activities(
                    tuple(
                        str(item["student_id"])
                        for item in diagnosis.get("students", [])
                    )
                ),
            )

        grouping_key_fn = getattr(service, "tag_profile_cache_key", None)
        grouping_release = str(
            getattr(
                getattr(grouping_module, "current_knowledge", None),
                "release_id",
                "",
            )
        )
        if callable(grouping_key_fn) and asset_state is not None:
            grouping_cache_key = (
                "grouping-v1",
                grouping_key_fn(scope=scope_dump, exam_scope=exam_scope_dump),
                json.dumps(asdict(grouping_config), sort_keys=True, default=str),
                tuple(grouping.member_ids),
                tuple(grouping.target_keys),
                data_version_token(
                    _service_paths(service).qb_db_path,
                    "materials", "training_records", "training_ops",
                ) or commit_generation(_service_paths(service).qb_db_path),
                grouping_release,
                # A result computed from a stale publication is replaced once
                # the new publication lands.
                publication_identity(
                    _service_paths(service).qb_db_path, grouping.curriculum_volume_id),
                asset_state,
            )
            diagnosis["grouping"] = _GROUPING_RESULT_CACHE.get_or_compute(
                grouping_cache_key,
                _grouping_compute,
            )
        else:
            diagnosis["grouping"] = _grouping_compute()
    return diagnosis


def _grouped_asset_state(service):
    return data_version_token(_service_paths(service).qb_db_path, 'materials')


def _grouped_diagnosis_response_bytes(service, module, *, scope, exam_scope, grouping,
                                     include_student_detail=True, response_mode='full') -> bytes:
    # Reuse the existing materials version; ordinary reads do not scan assets.
    # Resource writes participate in that same question-bank category.
    asset_state = _grouped_asset_state(service)
    factory = lambda: _build_grouped_diagnosis(service, module() if callable(module) else module,
        scope_dump=scope, exam_scope_dump=exam_scope, grouping=grouping,
        asset_state=asset_state)
    if asset_state is None:
        return _validated_diagnosis_json(factory(), include_student_detail=include_student_detail,
                                        response_mode=response_mode)
    # The outer response key already covers both source database generations.
    # The saved entry is checked against their logical content revisions, so
    # process-local counters must not appear again in this persistent suffix.
    key = ('grouping-public-v2', json.dumps(grouping.model_dump(), sort_keys=True),
           asset_state)
    return _diagnosis_response_bytes(service, scope=scope, exam_scope=exam_scope,
        grouping_cache_key=key, diagnosis_factory=factory, include_student_detail=include_student_detail,
        response_mode=response_mode)


def _service_paths(service: DiagnosisProfileService):
    from backend.api.read_connections import service_source_paths

    return service_source_paths(service)


def _display_response(content: bytes, refreshing: bool) -> Response:
    headers = {"X-Data-Refreshing": "1"} if refreshing else None
    return Response(content=content, media_type="application/json", headers=headers)


def _overview_response_bytes(
    service,
    *,
    scope: Mapping[str, Any],
    exam_scope: Mapping[str, Any],
    volume_id: str,
    include_student_detail: bool,
) -> bytes:
    overview = overview_payload(
        service, scope=scope, exam_scope=exam_scope, volume_id=volume_id,
        include_student_detail=include_student_detail)
    return _encode_overview(overview)


def _overview_without_student_detail(overview: dict[str, Any]) -> dict[str, Any]:
    return {
        **overview,
        "associations": [],
        "students": [],
        "nodes": [{**node, "students": []} for node in overview["nodes"]],
    }


def _encode_overview(overview: dict[str, Any]) -> bytes:
    # Pydantic already prepares JSON-compatible fields; avoid FastAPI walking
    # the entire nested result again, while retaining the finite-number check.
    return json.dumps(TrainingOverviewResponse.model_validate(overview).model_dump(mode='json'),
                      ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')


def _grouping_module(body: TrainingDiagnosisRequest) -> Callable[[], PersonalizedRecommendationModule] | None:
    # A complete response hit needs source checks, not another resolver/module.
    return get_personalized_recommendation_module if body.grouping else None


def _page_request_key(kind, scope_dump, exam_scope_dump, grouping=None, **request):
    from integration.diagnosis_profile_service import _normalized_profile_scope
    request["grouping"] = grouping.model_dump() if grouping else None
    return json.dumps([kind, _normalized_profile_scope(scope_dump, exam_scope_dump),
                       exam_scope_dump, request],
                      ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      default=str)


def _page_validity(service, grouping):
    if grouping is None:
        return ""
    token = data_version_token(_service_paths(service).qb_db_path, "training_ops")
    asset_state = _grouped_asset_state(service)
    if token is None or asset_state is None:
        return None
    return json.dumps([token, blake2b(json.dumps(asset_state, default=str).encode(),
                                      digest_size=16).hexdigest()], default=str)


def _saved_page_response(service, kind, scope_dump, exam_scope_dump, grouping=None, **request):
    if exam_scope_dump.get("mode") != "semester":
        return None
    volume_id = exam_scope_dump.get("curriculum_volume_id")
    if not volume_id:
        return None
    validity = _page_validity(service, grouping)
    if validity is None:
        return None
    key = _page_request_key(kind, scope_dump, exam_scope_dump, grouping, **request)

    def read_valid_response(store, revision):
        saved = store.read_response(
            str(volume_id), key, revision,
            allow_stale=service.materialized_mastery)
        if saved is None:
            return None
        (content, saved_validity), stale = saved
        return (bytes(content), stale) if saved_validity == validity else None

    return service._read_semester_publication(read_valid_response, volume_id=str(volume_id))


def _semester_page_keys(volume_id, scope):
    exam_scope = TrainingExamScopeRequest(
        mode="semester", session_ids=[], curriculum_volume_id=volume_id).model_dump(exclude_none=True)
    scope = TrainingScopeRequest.model_validate(scope).model_dump(exclude_none=True)
    return scope, exam_scope, (
        *(_page_request_key("overview", scope, exam_scope, volume_id=volume_id,
                           include_student_detail=detail) for detail in (True, False)),
        _page_request_key("diagnosis", scope, exam_scope, response_mode="display_shared",
                          include_student_detail=True),
        _page_request_key("key-step-type-stats", scope, exam_scope),
    )


def _semester_class_scope(class_id):
    return {"mode": "class", "student_ids": [], "class_ids": [class_id],
            "use_historical_fallback": False}


def obsolete_semester_page_keys(volume_id, removed_classes):
    return (key for class_id in removed_classes if class_id
            for key in _semester_page_keys(volume_id, _semester_class_scope(class_id))[2])


def semester_page_responses(service: DiagnosisProfileService, volume_id: str, *, prepared, changes=None):
    """Yield (request_key, validity, content) for the semester page bodies."""
    from integration.semester_mastery_store import page_with_shared_scope

    def pages(scope, *, render_stats):
        scope_dump, exam_scope_dump, keys = _semester_page_keys(volume_id, scope)
        overview_input = service.read_semester_profile(
            scope=scope_dump, exam_scope=exam_scope_dump, view_kind="overview",
            prepared=(prepared["overview"], prepared["mastery"]))
        overview = overview_payload(
            service, scope=scope_dump, exam_scope=exam_scope_dump, volume_id=volume_id,
            prepared_profile=overview_input, resolver=prepared["resolver"])
        overview["scope"]["scope_revision"] = ""
        yield (keys[0], "", page_with_shared_scope(_encode_overview(overview)))
        yield (keys[1], "", page_with_shared_scope(
            _encode_overview(_overview_without_student_detail(overview))))
        diagnosis = service.read_semester_profile(
            scope=scope_dump, exam_scope=exam_scope_dump, resolver=prepared["resolver"],
            prepared=(prepared["diagnosis"], prepared["mastery"]))
        diagnosis["scope"]["scope_revision"] = ""
        yield (keys[2], "", page_with_shared_scope(
            _validated_diagnosis_json(diagnosis, response_mode="display_shared")))
        if not render_stats:
            return
        selected = {str(student["student_id"]) for student in diagnosis["students"]}
        evidence = prepared["key_steps"]
        stats = _key_step_type_stats({**evidence, "students": diagnosis["students"],
            "rows": {student: rows for student, rows in evidence["rows"].items() if student in selected}},
            volume_id)
        yield (keys[3], "", stats.model_dump_json().encode())

    yield from pages({"mode": "all", "student_ids": [], "use_historical_fallback": False},
                     render_stats=True)
    for class_id in sorted({student["class_id"] for student in prepared["diagnosis"]["students"]} - {""}):
        touched = changes is None or class_id in changes.classes
        if touched or changes.shared_score_profiles_changed:
            yield from pages(_semester_class_scope(class_id), render_stats=touched)


@router.post(
    "/diagnosis",
    response_model=TrainingDiagnosisResponse | TrainingDiagnosisSummaryResponse | TrainingDisplayDiagnosisResponse | TrainingDisplaySharedDiagnosisResponse | TrainingPaperDiagnosisResponse,
    response_model_exclude_none=True,
    responses=TRAINING_DATABASE_RESPONSES,
)
def build_training_diagnosis(
    body: TrainingDiagnosisRequest,
    service: DiagnosisProfileService = Depends(
        get_request_diagnosis_profile_service
    ),
    grouping_module: PersonalizedRecommendationModule | Callable[[], PersonalizedRecommendationModule] | None = Depends(_grouping_module),
) -> TrainingDiagnosisResponse | TrainingDiagnosisSummaryResponse | TrainingDisplayDiagnosisResponse | TrainingDisplaySharedDiagnosisResponse | TrainingPaperDiagnosisResponse | Response:
    if body.grouping is not None and not body.grouping.member_ids:
        raise ApiError(409, "training_group_recommendation_paused", "推荐小组已暂停，请使用名单勾选出卷。")
    try:
        scope_dump = body.scope.model_dump(exclude_none=True)
        exam_scope_dump = body.exam_scope.model_dump(exclude_none=True)
        if isinstance(service, DiagnosisProfileService):
            content = _saved_page_response(
                service, "diagnosis", scope_dump, exam_scope_dump, body.grouping,
                response_mode=body.response_mode,
                include_student_detail=body.response_mode in {"display_shared", "paper"} or body.include_student_detail)
            if content is None:
                if body.grouping is not None:
                    assert grouping_module is not None
                    content = _grouped_diagnosis_response_bytes(
                        service, grouping_module, scope=scope_dump,
                        exam_scope=exam_scope_dump, grouping=body.grouping,
                        include_student_detail=body.include_student_detail,
                        response_mode=body.response_mode)
                else:
                    content = _diagnosis_response_bytes(
                        service, scope=scope_dump, exam_scope=exam_scope_dump,
                        include_student_detail=body.include_student_detail,
                        response_mode=body.response_mode)
            return _display_response(
                content, getattr(service, 'stale_semester_publication', False))
        resolved_module = grouping_module() if callable(grouping_module) else grouping_module
        diagnosis = _build_grouped_diagnosis(service, resolved_module, scope_dump=scope_dump,
            exam_scope_dump=exam_scope_dump, grouping=body.grouping)
        if body.response_mode == 'display_shared':
            return Response(content=_validated_diagnosis_json(diagnosis, response_mode='display_shared'),
                            media_type='application/json')
    except ValueError as exc:
        raise ApiError(
            422,
            "training_scope_invalid",
            "Training scope is invalid",
        ) from exc
    except (OSError, sqlite3.Error, QuestionBankSnapshotError, RequestReadContextCleanupError) as exc:
        raise ApiError(
            503,
            "training_database_unavailable",
            "Training data is temporarily unavailable",
        ) from exc

    public = _public_training_mapping(
        {k: v for k, v in diagnosis.items() if not str(k).startswith("_")}
    )
    if public.get("diagnosis_identity") != "question_tag":
        raise ApiError(
            422,
            "training_scope_invalid",
            "Training scope is invalid",
        )
    if body.response_mode == 'display':
        return TrainingDisplayDiagnosisResponse.model_validate(_diagnosis_display(public))
    if body.response_mode == 'paper':
        return TrainingPaperDiagnosisResponse.model_validate(_diagnosis_paper(public))
    if not body.include_student_detail:
        return TrainingDiagnosisSummaryResponse.model_validate(_diagnosis_summary(public))
    return TrainingDiagnosisResponse.model_validate(public)


@router.post(
    "/overview",
    response_model=TrainingOverviewResponse,
    responses=TRAINING_DATABASE_RESPONSES,
)
def build_training_overview(
    body: TrainingOverviewRequest,
    service: DiagnosisProfileService = Depends(
        get_request_diagnosis_profile_service
    ),
) -> TrainingOverviewResponse | Response:
    try:
        if body.exam_scope.mode != "semester":
            raise ValueError("overview requires a semester exam scope")
        scope_dump = body.scope.model_dump(exclude_none=True)
        exam_scope_dump = body.exam_scope.model_dump(exclude_none=True)
        if isinstance(service, DiagnosisProfileService):
            volume_id = body.exam_scope.curriculum_volume_id or ""
            saved = _saved_page_response(
                service, "overview", scope_dump, exam_scope_dump, None,
                volume_id=volume_id,
                include_student_detail=body.include_student_detail)
            if saved is None and not body.include_student_detail:
                # Older releases published only the complete overview.
                full = _saved_page_response(
                    service, "overview", scope_dump, exam_scope_dump, None,
                    volume_id=volume_id, include_student_detail=True)
                if full is not None:
                    saved = _encode_overview(_overview_without_student_detail(json.loads(full)))
            if saved is not None:
                return _display_response(
                    saved, getattr(service, 'stale_semester_publication', False))
            content = _overview_response_bytes(
                service, scope=scope_dump, exam_scope=exam_scope_dump,
                volume_id=volume_id,
                include_student_detail=body.include_student_detail)
            return _display_response(
                content, getattr(service, 'stale_semester_publication', False))
        if callable(getattr(service, "tag_profile_cache_key", None)):
            overview = overview_payload(
                service,
                scope=scope_dump,
                exam_scope=exam_scope_dump,
                volume_id=body.exam_scope.curriculum_volume_id or "",
            )
        else:
            diagnosis = service.build_profiles(
                scope=scope_dump,
                exam_scope=exam_scope_dump,
            )
            overview = build_mastery_overview(
                diagnosis,
                volume_id=body.exam_scope.curriculum_volume_id or "",
            )
    except ValueError as exc:
        raise ApiError(
            422,
            "training_scope_invalid",
            "Training scope is invalid",
        ) from exc
    except (OSError, sqlite3.Error, QuestionBankSnapshotError, RequestReadContextCleanupError) as exc:
        raise ApiError(
            503,
            "training_database_unavailable",
            "Training data is temporarily unavailable",
        ) from exc
    if not body.include_student_detail:
        overview = _overview_without_student_detail(overview)
    return TrainingOverviewResponse.model_validate(overview)


def _parent_question_label(question_id: str) -> str:
    return question_id.rsplit("(P", 1)[0] if "(P" in question_id else question_id


def _key_step_type_evidence(service, profile, *, assessment_rows=None, volume_id=None):
    """Prepare the existing step diagnosis once in the semester publish job."""
    student_ids = [int(student["student_id"]) for student in profile.get("students") or []]
    sessions = profile.get("exam_scope", {}).get("sessions") or []
    session_ids = [int(session["session_id"]) for session in sessions]
    if not student_ids or not session_ids:
        return {"students": profile.get("students") or [], "sessions": sessions, "rows": {}}
    from backend.step_diagnosis import build_session_step_diagnosis
    by_session = {}
    if assessment_rows is not None:
        for row in assessment_rows:
            by_session.setdefault(int(row["session_id"]), []).append(row)
    diagnoses = [
        build_session_step_diagnosis(
            service.db, session_id, student_ids=student_ids,
            question_bank_path=service.question_bank_db_path,
            assessment_rows=by_session.get(session_id, []) if assessment_rows is not None else None,
        )
        for session_id in session_ids
    ]
    from backend.students.exam_evidence import confirmed_bank_question_links, lookup_bank_question_id
    links = confirmed_bank_question_links(service.question_bank_db_path, session_ids)
    bank_ids = sorted({bank_id for session_id in session_ids for diagnosis in diagnoses
                       if diagnosis.session_id == session_id
                       for student_items in diagnosis.students.values()
                       for qid in student_items
                       if (bank_id := lookup_bank_question_id(links, session_id, qid)) is not None})
    type_by_bank: dict[int, str] = {}
    if bank_ids:
        marks = ",".join("?" for _ in bank_ids)
        tag_sql = (
            "SELECT question_id,tag_value FROM question_tags "
            "WHERE tag_type='knowledge_point' AND tag_value LIKE 'kp\\_%' ESCAPE '\\' "
            f"AND question_id IN ({marks}) ORDER BY id"
        )
        if service.question_bank_connection is not None:
            tag_rows = service.question_bank_connection.execute(tag_sql, bank_ids).fetchall()
        else:
            from contextlib import closing
            from question_bank.services.question_read_service import _open_direct_read_connection
            with closing(_open_direct_read_connection(service.question_bank_db_path)) as bank:
                tag_rows = bank.execute(tag_sql, bank_ids).fetchall()
        for row in tag_rows:
            type_by_bank.setdefault(int(row["question_id"]), str(row["tag_value"]))
    rows = {}
    steps = {}
    order = 0
    for diagnosis in diagnoses:
        for student_id, student_items in diagnosis.students.items():
            for qid, item in student_items.items():
                bank_id = lookup_bank_question_id(links, diagnosis.session_id, str(qid))
                type_key = type_by_bank.get(bank_id or -1)
                if not type_key:
                    continue
                for step in item.get("steps") or []:
                    state = str(step.get("state") or "")
                    if state not in {"independent", "met"}:
                        continue
                    step_id = str(step.get("step_id") or "")
                    uid = (diagnosis.session_id, str(qid), step_id)
                    if uid not in steps:
                        steps[uid] = (
                            type_key,
                            tuple((str(target["key"]), str(target.get("name") or target["key"]))
                                  for target in step.get("key_steps") or [] if target.get("key")),
                            tuple((str(node["key"]), str(node["name"]), bool(node["direct"]))
                                  for node in diagnosis.linked_nodes.get((qid, step_id), ())))
                    if steps[uid][1] or steps[uid][2]:
                        rows.setdefault(str(student_id), []).append((order, *uid, state))
                        order += 1
    from backend.step_diagnosis import collect_student_stuck_chains
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume
    volume = curriculum_volume(volume_id=volume_id) if volume_id else None
    stuck_order = int(volume["order"]) if volume else None
    stuck_counts = {}
    for student_id in student_ids:
        chains = collect_student_stuck_chains(diagnoses, student_id, stuck_order)
        stuck_counts[str(student_id)] = len({
            node["key"] for node in chains["nodes"] if node["fails"] >= 2})
    return {"students": profile.get("students") or [], "sessions": sessions, "rows": rows,
            "steps": steps, "stuck_counts": stuck_counts}


def _key_step_type_stats(evidence, volume_id=None):
    """Aggregate only selected students' saved observations, preserving sets and groups.

    卡点链路：半数以上有记录学生独立失分的节点为红色起点，连线次数为在同一步一起失分的学生数。
    """
    from itertools import combinations

    from backend.step_diagnosis import StuckChainLayout
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume

    student_names = {
        str(student["student_id"]): str(student.get("student_name") or
            student.get("student_code") or student["student_id"])
        for student in evidence["students"]}
    session_names = {int(session["session_id"]): str(session.get("session_name") or "")
                     for session in evidence["sessions"]}
    steps = evidence.get("steps") or {}
    volume = curriculum_volume(volume_id=volume_id) if volume_id else None
    catalog = StuckChainLayout(int(volume["order"]) if volume else None)
    chain_keys = {
        uid: catalog.step_keys(
            [{"key": key, "name": name} for key, name in key_steps],
            [{"key": key, "name": name, "direct": direct} for key, name, direct in linked])
        for uid, (_type_key, key_steps, linked) in steps.items()}
    chain_data: dict[str, dict[str, Any]] = {}
    grouped: dict[str, dict[str, Any]] = {}
    rows = sorted(((*row, student_id)
                   for student_id, items in evidence["rows"].items() for row in items),
                  key=lambda row: row[0])
    for _order, session_id, qid, step_id, state, student_id in rows:
        uid = (session_id, qid, step_id)
        type_key, key_steps, _linked = steps[uid]
        chain = chain_data.setdefault(type_key, {
            "students": set(), "observed": defaultdict(set), "failed": defaultdict(set),
            "pairs": defaultdict(set)})
        chain["students"].add(student_id)
        for key in chain_keys[uid]:
            chain["observed"][key].add(student_id)
            if state == "independent":
                chain["failed"][key].add(student_id)
        if state == "independent":
            for pair in combinations(chain_keys[uid], 2):
                chain["pairs"][pair].add(student_id)
        for key, name in key_steps:
            bucket = grouped.setdefault(type_key, {}).setdefault(key, {
                "key": key, "name": name, "observed": set(), "independent": set(),
                "fails": {}, "questions": {}})
            bucket["observed"].add(student_id)
            question_group = bucket["questions"].setdefault(
                (session_id, _parent_question_label(qid)),
                {"session_id": session_id, "session_name": session_names.get(session_id, ""),
                 "parent_label": _parent_question_label(qid), "question_ids": set()})
            question_group["question_ids"].add(qid)
            if state == "independent":
                bucket["independent"].add(student_id)
                bucket["fails"].setdefault(student_id, set()).add(qid)
    rates_by_type = {
        type_key: {
            key: len(values["independent"]) / len(values["observed"])
            for key, values in type_steps.items() if values["observed"]
        }
        for type_key, type_steps in grouped.items()
    }
    common_counts = {
        key: sum(1 for type_rates in rates_by_type.values()
                 if type_rates.get(key, 0) >= 0.30)
        for type_rates in rates_by_type.values() for key in type_rates
    }
    result: dict[str, list[dict[str, Any]]] = {}
    for type_key, type_steps in grouped.items():
        result[type_key] = sorted((
            {
                "key": key,
                "name": values["name"],
                "independent": len(values["independent"]),
                "observed": len(values["observed"]),
                "rate": rates_by_type[type_key][key],
                "common": common_counts.get(key, 0) >= 2,
                "repeated_students": sorted((
                    {"student_id": str(student_id),
                     "student_name": student_names.get(str(student_id), f"学生 {student_id}"),
                     "fails": len(question_ids)}
                    for student_id, question_ids in values["fails"].items()
                    if len(question_ids) >= 2),
                    key=lambda item: (-item["fails"], item["student_name"], item["student_id"])),
                "questions": sorted((
                    {"session_id": group["session_id"],
                     "session_name": group["session_name"],
                     "parent_label": group["parent_label"],
                     "sub_count": len(group["question_ids"])}
                    for group in values["questions"].values()),
                    key=lambda item: (item["session_id"], item["parent_label"])),
            }
            for key, values in type_steps.items() if values["observed"]),
            key=lambda item: (-item["rate"], -item["independent"], item["name"]))
    chains: dict[str, dict[str, Any]] = {}
    for type_key, chain in chain_data.items():
        failed, observed = chain["failed"], chain["observed"]
        layout = catalog.layout(
            {key for key, students in observed.items() if len(failed[key]) * 2 >= len(students)},
            {pair: len(students) for pair, students in chain["pairs"].items()})
        if not layout["nodes"]:
            continue
        for node in layout["nodes"]:
            node["failed"] = len(failed[node["key"]])
            node["observed"] = len(observed[node["key"]])
            node["students"] = sorted(failed[node["key"]])
        chains[type_key] = {**layout, "observed": len(chain["students"])}
    student_ids = {str(student["student_id"]) for student in evidence["students"]}
    stuck_counts = {
        str(student_id): int(count)
        for student_id, count in (evidence.get("stuck_counts") or {}).items()
        if str(student_id) in student_ids}
    return TrainingKeyStepTypeStatsResponse(
        types=result, chains=chains, student_stuck_counts=stuck_counts)


def _published_key_step_type_stats(service, scope, exam_scope):
    from integration.diagnosis_profile_service import _normalized_profile_scope
    from integration.evidence_scope import EvidenceScopeResolver

    volume = str(exam_scope.get("curriculum_volume_id") or "")
    if exam_scope.get("mode") != "semester" or not volume:
        return None
    scope = _normalized_profile_scope(scope, exam_scope)

    def select(metadata):
        index = [{"id": student["student_id"], "name": student["student_name"],
                  "student_code": student["student_code"], "class_name": student["class_id"]}
                 for student in metadata["students"]]
        return [str(student["id"]) for student in EvidenceScopeResolver(service.db)._resolve_students(
            index, scope, metadata["score_profiles"], [])]

    evidence = service._read_semester_publication(
        lambda store, revision: store.read_key_step_evidence(
            volume, revision, select), volume_id=volume)
    if evidence is not None:
        return _key_step_type_stats(evidence, volume)
    if service.materialized_mastery:
        raise ApiError(503, "training_mastery_pending", "关键步骤统计等待后台发布。")
    return None


@router.post(
    "/key-step-type-stats",
    response_model=TrainingKeyStepTypeStatsResponse,
    responses=TRAINING_DATABASE_RESPONSES,
)
def build_key_step_type_stats(
    body: TrainingOverviewRequest,
    service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
) -> TrainingKeyStepTypeStatsResponse | Response:
    """Read saved semester observations for the requested student scope."""
    scope = body.scope.model_dump(exclude_none=True)
    exam_scope = body.exam_scope.model_dump(exclude_none=True)
    try:
        saved = _saved_page_response(service, "key-step-type-stats", scope, exam_scope)
        if saved is not None:
            return _display_response(saved, service.stale_semester_publication)
        result = _published_key_step_type_stats(service, scope, exam_scope)
        if result is None:
            profile = service.build_profiles(scope=scope, exam_scope=exam_scope)
            result = _key_step_type_stats(
                _key_step_type_evidence(
                    service, profile, volume_id=exam_scope.get("curriculum_volume_id")),
                exam_scope.get("curriculum_volume_id"))
        return _display_response(result.model_dump_json().encode(), service.stale_semester_publication)
    except (OSError, sqlite3.Error, QuestionBankSnapshotError, RequestReadContextCleanupError, ValueError) as exc:
        raise ApiError(503, "training_database_unavailable", "Training data is temporarily unavailable") from exc


@router.post(
    "/personalized-drafts",
    response_model=PersonalizedRecommendationDraftResponse,
    responses={
        409: {
            "model": ErrorResponse,
            "description": "Recommendation sources changed",
        },
        422: {
            "model": ErrorResponse,
            "description": "Personalized recommendation request is invalid",
        },
        **TRAINING_DATABASE_RESPONSES,
    },
)
def create_personalized_recommendation_draft(
    body: PersonalizedRecommendationCreateRequest,
    diagnosis_service: DiagnosisProfileService = Depends(
        get_diagnosis_profile_service
    ),
    module: PersonalizedRecommendationModule = Depends(
        get_personalized_recommendation_module
    ),
) -> PersonalizedRecommendationDraftResponse:
    try:
        diagnosis = diagnosis_service.build_profiles(
            scope=body.scope.model_dump(exclude_none=True),
            exam_scope=body.exam_scope.model_dump(exclude_none=True),
        )
        # Fetch before the weak-points filter: the stored activities cover every
        # scope student, matching the list build_profiles used to embed.
        graded_activities = diagnosis_service.graded_activities(
            [str(item["student_id"]) for item in diagnosis.get("students", [])]
        )
        explicitly_included = set(body.scope.include_student_ids)
        diagnosis["students"] = [
            student
            for student in diagnosis.get("students", [])
            if student.get("weak_points")
            or (body.paper_mode == "individual" and (body.max_unmeasured_questions > 0
                or body.purpose == "handout" and body.max_consolidation_questions > 0))
            or str(student.get("student_id") or "") in explicitly_included
        ]
        if not diagnosis["students"]:
            raise ValueError(
                "no students with evidence were selected for a recommendation draft"
            )
        draft = module.create(
            request_token=uuid.uuid4().hex,
            diagnosis=diagnosis,
            config=PersonalizedRecommendationConfig(
                paper_mode=body.paper_mode,
                remediation_only=body.remediation_only and body.paper_mode == "individual",
                max_unmeasured_questions=body.max_unmeasured_questions if body.paper_mode == "individual" else 0,
                max_consolidation_questions=body.max_consolidation_questions if body.paper_mode == "individual" and body.purpose == "handout" else 0,
                question_count=body.question_count,
                purpose=body.purpose, max_questions_per_skill=body.max_questions_per_skill,
                max_written_questions=body.max_written_questions, recent_activity_count=body.recent_activity_count,
                expected_minutes=body.expected_minutes,
                difficulty_min=body.difficulty_min,
                difficulty_max=body.difficulty_max,
                target_keys=(
                    tuple(body.target_keys)
                    if body.target_keys
                    else module.resolve_target_names(body.target_names)
                ),
                scope_keys=tuple(body.scope_keys),
                exclude_current_exam_originals=(
                    body.exclude_current_exam_originals
                ),
                curriculum_volume_id=body.curriculum_volume_id or "",
                group_scope_keys=tuple(body.group_scope_keys),
                group_source_version=body.group_source_version,
                training_intent=body.training_intent,
                teaching_progress_chapter_id=body.teaching_progress_chapter_id,
                source_years=tuple(body.source_years),
                source_exam_types=tuple(body.source_exam_types),
                source_paper_ids=tuple(body.source_paper_ids),
            ),
            actor_ref="local_teacher",
            graded_activities=graded_activities,
        )
    except RecommendationSourceChanged as exc:
        raise ApiError(409, "personalized_recommendation_source_changed",
                       "Group evidence or question sources changed; refresh the group") from exc
    except RecommendationRequestConflict as exc:
        raise ApiError(
            409,
            "personalized_recommendation_request_conflict",
            "This recommendation request token was already used",
        ) from exc
    except (TypeError, ValueError) as exc:
        raise ApiError(
            422,
            "personalized_recommendation_invalid",
            "Personalized recommendation request is invalid",
        ) from exc
    except (OSError, sqlite3.Error) as exc:
        raise ApiError(
            503,
            "training_database_unavailable",
            "Training data is temporarily unavailable",
        ) from exc
    return PersonalizedRecommendationDraftResponse.model_validate(
        _public_training_mapping(draft)
    )


@router.post('/personalized-drafts/from-assembly', response_model=PersonalizedRecommendationDraftResponse)
def create_training_from_assembly(
    body: TrainingFromAssemblyRequest,
    workspace=Depends(get_assembly_workspace_service),
    diagnosis_service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
    module: PersonalizedRecommendationModule = Depends(get_personalized_recommendation_module),
):
    draft = workspace.load_draft()
    if draft.revision != body.draft_revision:
        raise ApiError(409, 'assembly_draft_conflict', '试卷草稿已变化，请重新加载。')
    rules = body.rules.model_dump()
    if rules['purpose'] != 'training' or draft.practice_rules != rules or not 8 <= len(draft.order_ids) <= 12:
        raise ApiError(422, 'assembly_practice_rule', '请保存训练卷设置，并选入 8–12 道题。')
    context = draft.assembly_context or {}
    classes = sorted(set(body.class_ids))
    if classes != sorted(context.get('class_ids', [])) or not context.get('curriculum_volume_id'):
        raise ApiError(422, 'assembly_practice_rule', '班级或考试依据已变化，请返回组卷页核对。')
    sessions = context.get('session_ids', [])
    snapshot = {'source': '班级组卷 · 全班', 'revision': draft.revision, 'class_ids': classes,
                'session_ids': sessions, 'question_ids': list(draft.order_ids), 'title': draft.title}
    try:
        diagnosis = diagnosis_service.build_profiles(scope={'mode': 'class', 'class_ids': classes, 'use_historical_fallback': False},
            exam_scope={'mode': 'manual' if sessions else 'semester', 'session_ids': sessions, 'curriculum_volume_id': context['curriculum_volume_id']})
        if not diagnosis.get('students'):
            raise ValueError('所选班级没有学生。')
        descriptors, _, _ = module._source_snapshot(question_ids=draft.order_ids)
        targets = tuple(sorted({key for q in descriptors for key in q['stable_keys']}))
        if not targets:
            raise ValueError('所选题目没有有效知识或技能资料，请返回组卷页调整。')
        result = module.create(request_token=uuid.uuid4().hex, diagnosis=diagnosis,
            config=PersonalizedRecommendationConfig(paper_mode='shared', target_keys=targets, curriculum_volume_id=context['curriculum_volume_id'], **rules),
            actor_ref='teacher', assembly_snapshot=snapshot,
            graded_activities=diagnosis_service.graded_activities([str(s['student_id']) for s in diagnosis['students']]))
    except (RecommendationRequestConflict, RecommendationSourceChanged) as exc:
        raise ApiError(409, 'personalized_recommendation_request_conflict', '训练草稿来源或操作令牌已变化，请重新核对。') from exc
    except (TypeError, ValueError) as exc:
        raise ApiError(422, 'assembly_practice_rule', str(exc)) from exc
    except (OSError, sqlite3.Error) as exc:
        raise ApiError(503, 'training_database_unavailable', '训练数据暂时无法读取。') from exc
    return PersonalizedRecommendationDraftResponse.model_validate(_public_training_mapping(result))


@router.get(
    "/personalized-drafts/{draft_id}",
    response_model=PersonalizedRecommendationDraftResponse,
    responses={
        404: {
            "model": ErrorResponse,
            "description": "Personalized recommendation draft was not found",
        },
        **TRAINING_DATABASE_RESPONSES,
    },
)
def get_personalized_recommendation_draft(
    draft_id: str,
    module: PersonalizedRecommendationModule = Depends(
        get_personalized_recommendation_module
    ),
) -> PersonalizedRecommendationDraftResponse:
    try:
        draft = module.get(draft_id)
    except (RecommendationDraftNotFound, ValueError) as exc:
        raise ApiError(
            404,
            "personalized_recommendation_not_found",
            "Personalized recommendation draft was not found",
        ) from exc
    except (OSError, sqlite3.Error) as exc:
        raise ApiError(
            503,
            "training_database_unavailable",
            "Training data is temporarily unavailable",
        ) from exc
    return PersonalizedRecommendationDraftResponse.model_validate(
        _public_training_mapping(draft)
    )


@router.get(
    "/personalized-drafts/{draft_id}/key-step-matches",
    response_model=TrainingDraftKeyStepMatchesResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Personalized recommendation draft was not found"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def get_personalized_draft_key_step_matches(
    draft_id: str,
    module: PersonalizedRecommendationModule = Depends(get_personalized_recommendation_module),
    db=Depends(get_grading_db),
    question_bank_db_path: Path = Depends(get_question_bank_db_path),
) -> TrainingDraftKeyStepMatchesResponse:
    """Read-only labels: repeated student key steps also directly linked to draft questions."""
    try:
        draft = module.get(draft_id)
    except (RecommendationDraftNotFound, ValueError) as exc:
        raise ApiError(404, "personalized_recommendation_not_found",
                       "Personalized recommendation draft was not found") from exc
    students = draft.get("students") or []
    volume_id = str((draft.get("config") or {}).get("curriculum_volume_id") or "")
    question_ids = sorted({int(item["question_id"]) for student in students
                           for item in student.get("items") or []
                           if int(item.get("question_id") or 0) > 0})
    if not students or not volume_id or not question_ids:
        return TrainingDraftKeyStepMatchesResponse()
    try:
        session_ids = [
            int(row["id"]) for row in db.sessions.list_grading_sessions()
            if not row.get("is_deleted")
            and str(row.get("curriculum_volume_id") or "") == volume_id
        ]
        from backend.step_diagnosis import build_session_step_diagnosis, collect_student_key_step_repeats
        student_ids = [int(student["student_id"]) for student in students]
        diagnoses = [
            build_session_step_diagnosis(
                db, session_id, student_ids=student_ids,
                question_bank_path=question_bank_db_path,
            )
            for session_id in session_ids
        ]
        from contextlib import closing
        from question_bank.services.question_read_service import _open_direct_read_connection
        from question_bank.services.question_skill_index import build_skill_snapshot, short_node_name
        with closing(_open_direct_read_connection(question_bank_db_path)) as bank:
            snapshot = build_skill_snapshot(
                bank, question_bank_db_path, question_bank_db_path.parent.parent,
                question_ids=tuple(question_ids),
            )
        question_steps = {
            qid: set((snapshot.get("by_question") or {}).get(qid) or {})
            for qid in question_ids
        }
        result: dict[str, dict[str, list[dict[str, str]]]] = {}
        for student in students:
            student_id = str(student["student_id"])
            repeated_keys = {
                entry["key"] for entry in collect_student_key_step_repeats(
                    diagnoses, int(student_id))["repeated"]
            }
            for item in student.get("items") or []:
                qid = int(item.get("question_id") or 0)
                matches = repeated_keys & question_steps.get(qid, set())
                if not matches:
                    continue
                result.setdefault(student_id, {})[str(qid)] = sorted((
                    {"key": key,
                     "name": short_node_name(str((snapshot.get("nodes") or {}).get(key, {}).get("display_name") or key))}
                    for key in matches), key=lambda entry: entry["name"])
        return TrainingDraftKeyStepMatchesResponse(students=result)
    except (OSError, sqlite3.Error, QuestionBankSnapshotError) as exc:
        raise ApiError(503, "training_database_unavailable",
                       "Training data is temporarily unavailable") from exc


@router.post(
    "/personalized-drafts/{draft_id}/edits",
    response_model=PersonalizedRecommendationDraftResponse,
    responses={
        404: {
            "model": ErrorResponse,
            "description": "Personalized recommendation draft was not found",
        },
        409: {
            "model": ErrorResponse,
            "description": "Recommendation draft changed or its sources changed",
        },
        422: {
            "model": ErrorResponse,
            "description": "Recommendation draft edit is invalid",
        },
        **TRAINING_DATABASE_RESPONSES,
    },
)
def edit_personalized_recommendation_draft(
    draft_id: str,
    body: PersonalizedRecommendationEditRequest,
    module: PersonalizedRecommendationModule = Depends(
        get_personalized_recommendation_module
    ),
) -> PersonalizedRecommendationDraftResponse:
    try:
        draft = module.edit(
            draft_id,
            RecommendationEditCommand(
                request_token=uuid.uuid4().hex,
                expected_revision=body.expected_revision,
                action=body.action,
                student_id=body.student_id,
                item_id=body.item_id,
                actor_ref="local_teacher",
                reason=body.reason,
                replacement_question_id=body.replacement_question_id,
            ),
        )
    except RecommendationDraftNotFound as exc:
        raise ApiError(
            404,
            "personalized_recommendation_not_found",
            "Personalized recommendation draft was not found",
        ) from exc
    except RecommendationRevisionConflict as exc:
        raise ApiError(
            409,
            "personalized_recommendation_revision_conflict",
            "Recommendation draft changed; refresh before editing",
            {"current_revision": exc.current_revision},
        ) from exc
    except RecommendationSourceChanged as exc:
        raise ApiError(
            409,
            "personalized_recommendation_source_changed",
            "Recommendation sources changed; generate a new draft",
        ) from exc
    except (RecommendationEditInvalid, TypeError, ValueError) as exc:
        raise ApiError(
            422,
            "personalized_recommendation_edit_invalid",
            "Personalized recommendation edit is invalid",
        ) from exc
    except (OSError, sqlite3.Error) as exc:
        raise ApiError(
            503,
            "training_database_unavailable",
            "Training data is temporarily unavailable",
        ) from exc
    return PersonalizedRecommendationDraftResponse.model_validate(
        _public_training_mapping(draft)
    )


@router.post("/personalized-drafts/{draft_id}/handout-exports", response_model=JobResponse, status_code=202)
def export_personalized_handout(
    draft_id: str, body: PersonalizedHandoutExportRequest,
    module: PersonalizedRecommendationModule = Depends(get_personalized_recommendation_module),
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    payload = {"draft_id": draft_id, "expected_revision": body.expected_revision,
               "format": body.format}
    try:
        checked_handout_draft(module, draft_id, body.expected_revision)
        job = manager.submit("personalized_handout_export", payload)
    except RecommendationDraftNotFound as exc:
        raise ApiError(404, "personalized_recommendation_not_found", "讲义草稿不存在。") from exc
    except RecommendationRevisionConflict as exc:
        raise ApiError(409, "personalized_recommendation_revision_conflict", "草稿已改变，请刷新后导出。",
                       {"current_revision": exc.current_revision}) from exc
    except RecommendationSourceChanged as exc:
        raise ApiError(409, "personalized_recommendation_source_changed", "题目来源已变化，请先重新核对草稿。") from exc
    except ValueError as exc:
        raise ApiError(422, "personalized_handout_invalid", str(exc)) from exc
    except (OSError, sqlite3.Error) as exc:
        raise ApiError(503, "training_database_unavailable", "训练数据暂时不可用。") from exc
    return _job_response(job)


@router.post(
    "/personalized-drafts/{draft_id}/paper-instances",
    response_model=PersonalizedPaperInstanceResponse,
    status_code=201,
    responses={
        404: {"model": ErrorResponse, "description": "Draft was not found"},
        409: {"model": ErrorResponse, "description": "Draft or sources changed"},
        422: {"model": ErrorResponse, "description": "Paper preflight failed"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def create_personalized_paper_instance(
    draft_id: str,
    body: PersonalizedPaperCreateRequest,
    module: PersonalizedPaperModule = Depends(
        get_personalized_paper_module
    ),
) -> PersonalizedPaperInstanceResponse:
    try:
        instance = module.create_review_instance(
            draft_id,
            CreatePaperCommand(
                operation_token=uuid.uuid4().hex,
                expected_draft_revision=body.expected_draft_revision,
                student_id=body.student_id,
                actor_ref="local_teacher",
                context_window_tokens=body.context_window_tokens,
                direct_freeze=body.direct_freeze,
            ),
        )
    except (
        PersonalizedPaperError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_paper_api_error(exc)
    return _paper_instance_response(instance)


@router.post(
    "/personalized-drafts/{draft_id}/paper-batches",
    response_model=PersonalizedPaperBatchResponse,
    status_code=201,
    responses={
        404: {"model": ErrorResponse, "description": "Draft was not found"},
        409: {"model": ErrorResponse, "description": "Draft or sources changed"},
        422: {"model": ErrorResponse, "description": "Paper preflight failed"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def create_personalized_paper_batch(
    draft_id: str,
    body: PersonalizedPaperBatchCreateRequest,
    request: Request,
    module: PersonalizedPaperModule = Depends(get_personalized_paper_module),
) -> PersonalizedPaperBatchResponse:
    try:
        result = module.create_review_batch(
            draft_id,
            operation_token=uuid.uuid4().hex,
            expected_draft_revision=body.expected_draft_revision,
            student_ids=body.student_ids,
            actor_ref="local_teacher",
            context_window_tokens=body.context_window_tokens,
            direct_freeze=body.direct_freeze,
            on_progress=lambda draft, batch: request.app.state.task_updates.publish(("paper-batch", draft, batch)),
        )
    except (
        PersonalizedPaperError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_paper_api_error(exc)
    return _paper_batch_response(result)


@router.get(
    "/personalized-drafts/{draft_id}/paper-batches",
    response_model=PersonalizedPaperBatchListResponse,
    responses=TRAINING_DATABASE_RESPONSES,
)
def list_personalized_paper_batches(
    draft_id: str,
    module: PersonalizedPaperModule = Depends(get_personalized_paper_module),
) -> PersonalizedPaperBatchListResponse:
    try:
        batches = module.list_batches_for_draft(draft_id)
    except (PersonalizedPaperError, OSError, sqlite3.Error, ValueError) as exc:
        _raise_paper_api_error(exc)
    return PersonalizedPaperBatchListResponse(
        items=[_paper_batch_response(item) for item in batches]
    )


@router.get(
    "/paper-batches/{batch_run_id}",
    response_model=PersonalizedPaperBatchResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Batch was not found"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def get_personalized_paper_batch(
    batch_run_id: str,
    module: PersonalizedPaperModule = Depends(get_personalized_paper_module),
) -> PersonalizedPaperBatchResponse:
    try:
        batch = module.get_batch(batch_run_id)
    except (PersonalizedPaperError, OSError, sqlite3.Error, ValueError) as exc:
        _raise_paper_api_error(exc)
    return _paper_batch_response(batch)


@router.post(
    "/paper-batches/{batch_run_id}/cancel",
    response_model=PersonalizedPaperBatchResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Batch was not found"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def cancel_personalized_paper_batch(
    batch_run_id: str,
    request: Request,
    module: PersonalizedPaperModule = Depends(get_personalized_paper_module),
) -> PersonalizedPaperBatchResponse:
    try:
        batch = module.cancel_batch(batch_run_id)
    except (PersonalizedPaperError, OSError, sqlite3.Error, ValueError) as exc:
        _raise_paper_api_error(exc)
    request.app.state.task_updates.publish(("paper-batch", "", batch["batch_run_id"]))
    return _paper_batch_response(batch)


@router.post(
    "/paper-batches/{batch_run_id}/retry",
    response_model=PersonalizedPaperBatchResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Batch was not found"},
        409: {"model": ErrorResponse, "description": "Batch is still running"},
        422: {"model": ErrorResponse, "description": "Retry scope was invalid"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def retry_personalized_paper_batch(
    batch_run_id: str,
    body: PersonalizedPaperBatchRetryRequest,
    request: Request,
    module: PersonalizedPaperModule = Depends(get_personalized_paper_module),
) -> PersonalizedPaperBatchResponse:
    try:
        batch = module.retry_batch(
            batch_run_id,
            student_ids=body.student_ids,
            continue_batch=body.continue_batch,
            on_progress=lambda draft, batch: request.app.state.task_updates.publish(("paper-batch", draft, batch)),
        )
    except (PersonalizedPaperError, OSError, sqlite3.Error, ValueError) as exc:
        _raise_paper_api_error(exc)
    return _paper_batch_response(batch)


@router.get(
    "/personalized-drafts/{draft_id}/paper-instances",
    response_model=PersonalizedPaperInstanceListResponse,
    responses=TRAINING_DATABASE_RESPONSES,
)
def list_personalized_paper_instances(
    draft_id: str,
    module: PersonalizedPaperModule = Depends(
        get_personalized_paper_module
    ),
) -> PersonalizedPaperInstanceListResponse:
    try:
        items = module.list_for_draft(draft_id)
    except (
        PersonalizedPaperError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_paper_api_error(exc)
    return PersonalizedPaperInstanceListResponse(
        items=[_paper_instance_response(item) for item in items]
    )


@router.get(
    "/paper-instances/{paper_instance_id}",
    response_model=PersonalizedPaperInstanceResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Paper was not found"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def get_personalized_paper_instance(
    paper_instance_id: str,
    module: PersonalizedPaperModule = Depends(
        get_personalized_paper_module
    ),
) -> PersonalizedPaperInstanceResponse:
    try:
        instance = module.get(paper_instance_id)
    except (
        PersonalizedPaperError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_paper_api_error(exc)
    return _paper_instance_response(instance)


def _paper_item_rows(module: PersonalizedPaperModule, paper_instance_id: str):
    from contextlib import closing
    with closing(sqlite3.connect(
        module.db_path.resolve().as_uri() + "?mode=ro", uri=True
    )) as connection:
        connection.row_factory = sqlite3.Row
        return connection.execute(
            """
            SELECT task_item_code, item_order, question_snapshot_json
            FROM personalized_paper_items
            WHERE paper_instance_id = ? ORDER BY item_order
            """,
            (paper_instance_id,),
        ).fetchall()


def _block_asset_indexes(blocks: list[dict[str, Any]],
                         asset_indexes: dict[str, int]) -> set[int]:
    from question_bank.services.question_read_service import _question_asset_paths
    used: set[int] = set()
    for block in blocks:
        for path in _question_asset_paths(None, str(block.get("text") or "")):
            if path in asset_indexes:
                used.add(asset_indexes[path])
        for path in (block.get("image_relationships") or {}).values():
            if path in asset_indexes:
                used.add(asset_indexes[path])
    return used


def _project_snapshot_blocks(paper_instance_id: str, item_order: int,
                             blocks: list[dict[str, Any]], asset_indexes: dict[str, int],
                             tail_indexes: list[int], *,
                             question: bool, question_number: str | None) -> list[dict[str, Any]]:
    from question_bank.services.preview_html import block_preview_html
    from question_bank.services.question_read_service import (
        _question_asset_paths, _strip_image_markers, _structured_rich_text)
    from question_bank.services.rich_content_service import (
        strip_leading_question_number,
        strip_question_source_score_blocks,
    )
    prefix = f"/api/training/paper-instances/{paper_instance_id}/items/{item_order}/assets"
    if question:
        blocks = strip_question_source_score_blocks(
            [{**block, "xml": block.get("xml") or ""} for block in blocks],
            question_number=question_number,
        )
    if question_number:
        blocks = strip_leading_question_number(blocks, question_number)
    projected = []
    for position, block in enumerate(blocks):
        raw = str(block.get("text") or "")
        rels = block.get("image_relationships") or {}
        paths = [
            *_question_asset_paths(None, raw),
            *[str(p).strip() for p in rels.values() if str(p).strip()],
        ]
        indexes = list(dict.fromkeys(
            asset_indexes[path] for path in paths if path in asset_indexes
        ))
        if tail_indexes and position == len(blocks) - 1:
            indexes += tail_indexes
        rel_urls = {
            rel_id: f"{prefix}/{asset_indexes[path]}"
            for rel_id, path in rels.items()
            if path in asset_indexes
        }
        text = _strip_image_markers(raw)
        structured = _structured_rich_text(text)
        html = block_preview_html(str(block.get("xml") or ""), rel_urls, expected_text=text) or ""
        projected.append({
            "kind": structured["kind"], "text": text,
            "segments": structured["segments"], "rows": structured["rows"],
            "html": html, "asset_indexes": indexes,
            "asset_urls": [f"{prefix}/{index}" for index in indexes],
        })
    if question:
        from question_bank.services.calculation_layout import layout_calculation_preview
        return layout_calculation_preview(projected)
    return projected


@router.get("/paper-instances/{paper_instance_id}/items",
            responses=TRAINING_DATABASE_RESPONSES)
def paper_instance_items(
    paper_instance_id: str,
    module: PersonalizedPaperModule = Depends(get_personalized_paper_module),
):
    try:
        module.get(paper_instance_id)
        rows = _paper_item_rows(module, paper_instance_id)
    except (PersonalizedPaperError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
        _raise_paper_api_error(exc)
    from question_bank.stored_json import load_stored_json
    items = []
    for row in rows:
        snapshot = load_stored_json(row["question_snapshot_json"]) or {}
        images = snapshot.get("images") or []
        asset_paths = [str(image.get("asset_path") or "") for image in images]
        asset_indexes = {path: index for index, path in enumerate(asset_paths)}
        question_blocks = snapshot.get("rich_question_blocks") or []
        answer_blocks = snapshot.get("rich_answer_blocks") or []
        used = (_block_asset_indexes(question_blocks, asset_indexes)
                | _block_asset_indexes(answer_blocks, asset_indexes))
        question_tail = [i for i, image in enumerate(images)
                         if str(image.get("role") or "") == "question" and i not in used]
        answer_tail = [i for i, image in enumerate(images)
                       if str(image.get("role") or "") != "question" and i not in used]
        context = snapshot.get("tagging_context") or {}
        from question_bank.services.rich_content_service import strip_answer_question_echo
        answer_blocks = strip_answer_question_echo(
            question_blocks, answer_blocks,
            data_root=getattr(module, "data_root", None),
        )
        items.append({
            "task_item_code": str(row["task_item_code"]),
            "item_order": int(row["item_order"]),
            "question_blocks": _project_snapshot_blocks(
                paper_instance_id, int(row["item_order"]),
                question_blocks, asset_indexes, question_tail, question=True,
                question_number=str(context.get("question_number") or "")),
            "answer_blocks": _project_snapshot_blocks(
                paper_instance_id, int(row["item_order"]),
                answer_blocks, asset_indexes, answer_tail, question=False,
                question_number=str(context.get("question_number") or "")),
        })
    return {"items": items}


@router.get("/paper-instances/{paper_instance_id}/items/{item_order}/assets/{index}",
            response_class=FileResponse, responses=TRAINING_DATABASE_RESPONSES)
def paper_instance_item_asset(
    paper_instance_id: str,
    item_order: int,
    index: int,
    module: PersonalizedPaperModule = Depends(get_personalized_paper_module),
) -> FileResponse:
    from question_bank.personalized_papers.rendering import _controlled_asset_path
    from question_bank.stored_json import load_stored_json
    try:
        rows = _paper_item_rows(module, paper_instance_id)
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        _raise_paper_api_error(exc)
    for row in rows:
        if int(row["item_order"]) == int(item_order):
            snapshot = load_stored_json(row["question_snapshot_json"]) or {}
            images = snapshot.get("images") or []
            if 0 <= int(index) < len(images):
                asset = _controlled_asset_path(module.data_root, str(images[int(index)].get("asset_path") or ""))
                if asset is not None and asset.exists():
                    return FileResponse(asset)
            break
    raise ApiError(404, "training_paper_asset_not_found", "这份卷子的图片不存在。")


@router.get("/paper-instances/{paper_instance_id}/item-positions",
            responses=TRAINING_DATABASE_RESPONSES)
def paper_instance_item_positions(
    paper_instance_id: str,
    module: PersonalizedPaperModule = Depends(get_personalized_paper_module),
):
    try:
        module.get(paper_instance_id)
        from contextlib import closing
        with closing(sqlite3.connect(
            module.db_path.resolve().as_uri() + "?mode=ro", uri=True
        )) as connection:
            connection.row_factory = sqlite3.Row
            instance_row = connection.execute(
                "SELECT frozen_pdf_path, status FROM personalized_paper_instances"
                " WHERE paper_instance_id = ?",
                (paper_instance_id,),
            ).fetchone()
    except (PersonalizedPaperError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
        _raise_paper_api_error(exc)
    pdf_path = str(instance_row["frozen_pdf_path"]) if instance_row else None
    if not pdf_path:
        raise ApiError(404, "training_paper_pdf_missing", "这份卷子还没有冻结 PDF。")
    path = Path(module.data_root) / str(pdf_path)
    if not path.exists():
        raise ApiError(404, "training_paper_pdf_missing", "这份卷子还没有冻结 PDF。")
    from question_bank.personalized_papers.rendering import question_positions
    count = len(_paper_item_rows(module, paper_instance_id))
    positions = question_positions(path, count)
    return {"items": [{"item_order": order, "page_number": page, "y_ratio": y}
                      for order, (page, y) in sorted(positions.items())]}


@router.post(
    "/paper-instances/{paper_instance_id}/freeze",
    response_model=PersonalizedPaperInstanceResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Paper changed"},
        413: {"model": ErrorResponse, "description": "DOCX is too large"},
        415: {"model": ErrorResponse, "description": "DOCX is invalid"},
        422: {"model": ErrorResponse, "description": "Paper preflight failed"},
        **TRAINING_DATABASE_RESPONSES,
    },
    openapi_extra={
        "parameters": [
            {
                "name": "X-Upload-Filename",
                "in": "header",
                "required": True,
                "schema": {"type": "string"},
            },
        ],
        "requestBody": {
            "required": True,
            "content": {
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        },
    },
)
async def freeze_personalized_paper_instance(
    paper_instance_id: str,
    request: Request,
    expected_revision: int = Query(ge=1),
    module: PersonalizedPaperModule = Depends(
        get_personalized_paper_module
    ),
) -> PersonalizedPaperInstanceResponse:
    media_type = (
        str(request.headers.get("content-type") or "")
        .split(";", 1)[0]
        .strip()
        .casefold()
    )
    expected_media_type = (
        "application/vnd.openxmlformats-officedocument."
        "wordprocessingml.document"
    )
    if media_type != expected_media_type:
        raise ApiError(
            415,
            "personalized_paper_docx_invalid",
            "Reviewed file must be a DOCX document",
        )
    try:
        declared_size = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared_size = 0
    if declared_size > PERSONALIZED_PAPER_UPLOAD_LIMIT:
        raise ApiError(
            413,
            "personalized_paper_docx_too_large",
            "Reviewed DOCX is too large",
        )
    try:
        command = FreezePaperCommand(
            operation_token=uuid.uuid4().hex,
            expected_revision=expected_revision,
            filename=unquote(
                str(request.headers.get("x-upload-filename") or "")
            ),
            actor_ref="local_teacher",
        )
        with SpooledTemporaryFile(
            max_size=1024 * 1024,
            mode="w+b",
        ) as upload:
            received = 0
            async for chunk in request.stream():
                received += len(chunk)
                if received > PERSONALIZED_PAPER_UPLOAD_LIMIT:
                    raise ApiError(
                        413,
                        "personalized_paper_docx_too_large",
                        "Reviewed DOCX is too large",
                    )
                upload.write(chunk)
            upload.seek(0)
            instance = module.freeze(
                paper_instance_id,
                command,
                upload,
            )
    except ApiError:
        raise
    except (
        PersonalizedPaperError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_paper_api_error(exc)
    return _paper_instance_response(instance)


@router.get(
    "/paper-instances/{paper_instance_id}/files/{kind}",
    response_class=FileResponse,
    responses={
        404: {"model": ErrorResponse, "description": "File was not found"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def download_personalized_paper_artifact(
    paper_instance_id: str,
    kind: str,
    module: PersonalizedPaperModule = Depends(
        get_personalized_paper_module
    ),
) -> FileResponse:
    if kind not in {"review-docx", "reviewed-docx", "frozen-pdf"}:
        raise ApiError(
            404,
            "personalized_paper_file_not_found",
            "Personalized paper file was not found",
        )
    try:
        path, media_type = module.artifact_path(paper_instance_id, kind)
        instance = module.get(paper_instance_id)
    except (
        PersonalizedPaperError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_paper_api_error(exc)
    extension = ".pdf" if kind == "frozen-pdf" else ".docx"
    filename = (
        f"personalized-paper-{paper_instance_id[:12]}-"
        f"v{int(instance['series_version'])}{extension}"
    )
    return FileResponse(
        path,
        filename=filename,
        media_type=media_type,
        headers=NO_STORE_HEADERS,
    )


@router.get(
    "/paper-batches/{batch_run_id}/files/{kind}",
    response_class=FileResponse,
    responses={404: {"model": ErrorResponse, "description": "File was not found"}},
)
def download_personalized_paper_batch(
    batch_run_id: str,
    kind: str,
    module: PersonalizedPaperModule = Depends(get_personalized_paper_module),
) -> FileResponse:
    try:
        path, media_type = module.batch_artifact_path(batch_run_id, kind)
    except (
        PersonalizedPaperError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_paper_api_error(exc)
    background = None
    if kind in {"bundle", "frozen-bundle"}:
        from starlette.background import BackgroundTask

        path.touch()
        background = BackgroundTask(
            module.consume_batch_bundle,
            batch_run_id,
            path.name,
            path,
            path.stat().st_mtime_ns,
        )
    filename = {
        "bundle": "个性化训练卷-批量审核稿.zip",
        "frozen-bundle": "个性化训练卷-批量正式卷.zip",
        "manifest": "个性化训练卷-生成清单.json",
    }[kind]
    return FileResponse(
        path,
        filename=filename,
        media_type=media_type,
        headers=NO_STORE_HEADERS,
        background=background,
    )


@router.get("/papers", response_model=TrainingPaperListResponse,
            responses=TRAINING_DATABASE_RESPONSES)
def training_paper_list(
    older_offset: int = Query(default=0, ge=0),
    module: TrainingAssessmentModule = Depends(get_training_assessment_module),
) -> TrainingPaperListResponse:
    try:
        result = module.paper_summaries(older_offset)
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        _raise_assessment_api_error(exc)
    return TrainingPaperListResponse.model_validate(result)


@router.get("/papers/{draft_id}", response_model=TrainingPaperDetailResponse,
            responses=TRAINING_DATABASE_RESPONSES)
def training_paper_detail(
    draft_id: str,
    module: TrainingAssessmentModule = Depends(get_training_assessment_module),
) -> TrainingPaperDetailResponse:
    try:
        detail = module.paper_detail(draft_id)
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        _raise_assessment_api_error(exc)
    if detail is None:
        raise ApiError(404, "training_paper_not_found", "这份训练卷不存在或已被移除。")
    return TrainingPaperDetailResponse.model_validate(detail)


@router.post("/personalized-drafts/{draft_id}/dismiss",
             responses=TRAINING_DATABASE_RESPONSES)
def dismiss_personalized_draft(
    draft_id: str,
    module: TrainingAssessmentModule = Depends(get_training_assessment_module),
):
    try:
        module.dismiss_draft(draft_id)
    except AssessmentRevisionConflict as exc:
        raise ApiError(409, "training_paper_already_printed",
                       "这份训练卷已经打印，不能再移除。") from exc
    except (OSError, sqlite3.Error, TypeError, ValueError) as exc:
        _raise_assessment_api_error(exc)
    return {"dismissed": True}


@router.get(
    "/scan-batches",
    response_model=TrainingScanBatchListResponse,
    responses=TRAINING_DATABASE_RESPONSES,
)
def list_training_scan_batches(
    paper_batch_id: str = Query(pattern=r"^[0-9a-fA-F]{64}$"),
    module: TrainingSubmissionModule = Depends(get_training_submission_module),
) -> TrainingScanBatchListResponse:
    try:
        items = module.list_batches(paper_batch_id)
    except (TrainingSubmissionError, OSError, sqlite3.Error, TypeError, ValueError) as exc:
        _raise_submission_api_error(exc)
    return TrainingScanBatchListResponse.model_validate({"items": items})


@router.post(
    "/scan-batches",
    response_model=TrainingScanBatchResponse,
    status_code=201,
    responses={
        409: {"model": ErrorResponse, "description": "Operation conflict"},
        422: {"model": ErrorResponse, "description": "Paper selection is invalid"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def create_training_scan_batch(
    body: TrainingScanBatchCreateRequest,
    module: TrainingSubmissionModule = Depends(
        get_training_submission_module
    ),
) -> TrainingScanBatchResponse:
    try:
        result = module.create_batch(
            CreateScanBatchCommand(
                operation_token=uuid.uuid4().hex,
                paper_instance_ids=tuple(body.paper_instance_ids),
                actor_ref="local_teacher",
            )
        )
    except (
        TrainingSubmissionError,
        PersonalizedPaperError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_submission_api_error(exc)
    return TrainingScanBatchResponse.model_validate(result)


@router.get(
    "/scan-batches/{batch_id}",
    response_model=TrainingScanBatchResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Scan batch was not found"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def get_training_scan_batch(
    batch_id: str,
    module: TrainingSubmissionModule = Depends(
        get_training_submission_module
    ),
) -> TrainingScanBatchResponse:
    try:
        result = module.get_batch(batch_id)
    except (
        TrainingSubmissionError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_submission_api_error(exc)
    return TrainingScanBatchResponse.model_validate(result)


@router.post(
    "/scan-batches/{batch_id}/uploads",
    response_model=TrainingScanBatchResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Scan batch changed"},
        413: {"model": ErrorResponse, "description": "Scan file is too large"},
        415: {"model": ErrorResponse, "description": "Scan file is invalid"},
        **TRAINING_DATABASE_RESPONSES,
    },
    openapi_extra={
        "parameters": [
            {
                "name": "X-Upload-Filename",
                "in": "header",
                "required": True,
                "schema": {"type": "string"},
            },
        ],
        "requestBody": {
            "required": True,
            "content": {
                "application/pdf": {"schema": {"type": "string", "format": "binary"}},
                "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
                "image/png": {"schema": {"type": "string", "format": "binary"}},
            },
        },
    },
)
async def ingest_training_scan_upload(
    batch_id: str,
    request: Request,
    expected_revision: int = Query(ge=1),
    module: TrainingSubmissionModule = Depends(
        get_training_submission_module
    ),
) -> TrainingScanBatchResponse:
    media_type = (
        str(request.headers.get("content-type") or "")
        .split(";", 1)[0]
        .strip()
        .casefold()
    )
    try:
        declared_size = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared_size = 0
    if declared_size > MAX_UPLOAD_BYTES:
        raise ApiError(
            413,
            "training_scan_too_large",
            "Training scan is too large",
        )
    try:
        command = IngestUploadCommand(
            operation_token=uuid.uuid4().hex,
            expected_revision=expected_revision,
            filename=unquote(
                str(request.headers.get("x-upload-filename") or "")
            ),
            media_type=media_type,
            actor_ref="local_teacher",
        )
        with SpooledTemporaryFile(max_size=1024 * 1024, mode="w+b") as upload:
            received = 0
            async for chunk in request.stream():
                received += len(chunk)
                if received > MAX_UPLOAD_BYTES:
                    raise ApiError(
                        413,
                        "training_scan_too_large",
                        "Training scan is too large",
                    )
                upload.write(chunk)
            upload.seek(0)
            result = await run_in_threadpool(module.ingest, batch_id, command, upload)
    except ApiError:
        raise
    except (
        TrainingSubmissionError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_submission_api_error(exc)
    return TrainingScanBatchResponse.model_validate(result)


@router.post(
    "/scan-batches/{batch_id}/pages/{scan_page_id}/resolve",
    response_model=TrainingScanBatchResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Scan batch changed"},
        422: {"model": ErrorResponse, "description": "Page resolution is invalid"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def resolve_training_scan_page(
    batch_id: str,
    scan_page_id: str,
    body: TrainingScanPageResolveRequest,
    module: TrainingSubmissionModule = Depends(
        get_training_submission_module
    ),
) -> TrainingScanBatchResponse:
    try:
        result = module.resolve_page(
            batch_id,
            ResolvePageCommand(
                operation_token=uuid.uuid4().hex,
                expected_revision=body.expected_revision,
                scan_page_id=scan_page_id,
                action=body.action,
                actor_ref="local_teacher",
                paper_instance_id=body.paper_instance_id,
                page_number=body.page_number,
            ),
        )
    except (
        TrainingSubmissionError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_submission_api_error(exc)
    return TrainingScanBatchResponse.model_validate(result)


@router.post(
    "/submissions/{submission_id}/cancel",
    response_model=TrainingScanBatchResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Scan batch changed"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def cancel_training_submission(
    submission_id: str,
    body: TrainingSubmissionCancelRequest,
    module: TrainingSubmissionModule = Depends(
        get_training_submission_module
    ),
) -> TrainingScanBatchResponse:
    try:
        result = module.cancel_submission(
            submission_id,
            CancelSubmissionCommand(
                operation_token=uuid.uuid4().hex,
                expected_revision=body.expected_revision,
                actor_ref="local_teacher",
                reason=body.reason,
            ),
        )
    except (
        TrainingSubmissionError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_submission_api_error(exc)
    return TrainingScanBatchResponse.model_validate(result)


@router.get(
    "/scan-batches/{batch_id}/pages/{scan_page_id}/preview",
    response_class=FileResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Scan page was not found"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def preview_training_scan_page(
    batch_id: str,
    scan_page_id: str,
    module: TrainingSubmissionModule = Depends(
        get_training_submission_module
    ),
) -> FileResponse:
    try:
        path = module.page_artifact_path(scan_page_id, batch_id=batch_id)
    except (
        TrainingSubmissionError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_submission_api_error(exc)
    return FileResponse(path, media_type="image/png", headers=NO_STORE_HEADERS)


@router.post(
    "/submissions/{submission_id}/assessment",
    response_model=TrainingAssessmentOutcomeResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Assessment changed"},
        422: {"model": ErrorResponse, "description": "Assessment is invalid"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def start_training_assessment(
    submission_id: str,
    body: TrainingAssessmentStartRequest,
    request: Request,
    response: Response,
    module: TrainingAssessmentModule = Depends(
        get_training_assessment_module
    ),
) -> TrainingAssessmentOutcomeResponse:
    try:
        outcome = module.assess(submission_id, body.expected_revision)
    except (
        TrainingAssessmentError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_assessment_api_error(exc)
    finally:
        request.app.state.task_updates.publish(("assessment", submission_id, body.expected_revision))
    response.headers.update(NO_STORE_HEADERS)
    return TrainingAssessmentOutcomeResponse.model_validate(
        _public_training_mapping(outcome.to_dict())
    )


@router.post(
    "/submissions/{submission_id}/assessment/manual",
    response_model=TrainingAssessmentOutcomeResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Assessment changed"},
        422: {"model": ErrorResponse, "description": "Assessment is invalid"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def start_manual_training_assessment(
    submission_id: str,
    body: TrainingAssessmentStartRequest,
    request: Request,
    response: Response,
    module: TrainingAssessmentModule = Depends(
        get_training_assessment_module
    ),
) -> TrainingAssessmentOutcomeResponse:
    try:
        outcome = module.start_manual(submission_id, body.expected_revision)
    except (
        TrainingAssessmentError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_assessment_api_error(exc)
    finally:
        request.app.state.task_updates.publish(("assessment", submission_id, body.expected_revision))
    response.headers.update(NO_STORE_HEADERS)
    return TrainingAssessmentOutcomeResponse.model_validate(
        _public_training_mapping(outcome.to_dict())
    )


@router.get(
    "/submissions/{submission_id}/assessment",
    response_model=TrainingAssessmentOutcomeResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Assessment was not found"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def get_training_assessment(
    submission_id: str,
    response: Response,
    submission_revision: int = Query(ge=1),
    module: TrainingAssessmentModule = Depends(
        get_training_assessment_module
    ),
) -> TrainingAssessmentOutcomeResponse:
    try:
        outcome = module.get_outcome(submission_id, submission_revision)
        if outcome is None:
            raise SubmissionAssessmentNotFound(
                "training assessment was not found"
            )
    except (
        TrainingAssessmentError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_assessment_api_error(exc)
    response.headers.update(NO_STORE_HEADERS)
    return TrainingAssessmentOutcomeResponse.model_validate(
        _public_training_mapping(outcome.to_dict())
    )


@router.post(
    "/submissions/{submission_id}/assessment/reviews",
    response_model=TrainingAssessmentOutcomeResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Review changed"},
        422: {"model": ErrorResponse, "description": "Review is invalid"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def review_training_assessment_point(
    submission_id: str,
    body: TrainingAssessmentReviewRequest,
    response: Response,
    module: TrainingAssessmentModule = Depends(
        get_training_assessment_module
    ),
) -> TrainingAssessmentOutcomeResponse:
    try:
        outcome = module.review_point(
            submission_id,
            body.submission_revision,
            ReviewPointCommand(
                operation_token=uuid.uuid4().hex,
                expected_review_revision=body.expected_review_revision,
                task_item_code=body.task_item_code,
                point_id=body.point_id,
                final_state=body.final_state,
                teacher_evidence=body.teacher_evidence,
                teacher_reason=body.teacher_reason,
                learning_impact=body.learning_impact,
                actor_ref="local_teacher",
            ),
        )
    except (
        TrainingAssessmentError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_assessment_api_error(exc)
    response.headers.update(NO_STORE_HEADERS)
    return TrainingAssessmentOutcomeResponse.model_validate(
        _public_training_mapping(outcome.to_dict())
    )


@router.post(
    "/submissions/{submission_id}/assessment/actions",
    response_model=TrainingAssessmentOutcomeResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Assessment changed"},
        422: {"model": ErrorResponse, "description": "Action is invalid"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def control_training_assessment(
    submission_id: str,
    body: TrainingAssessmentActionRequest,
    request: Request,
    response: Response,
    module: TrainingAssessmentModule = Depends(
        get_training_assessment_module
    ),
) -> TrainingAssessmentOutcomeResponse:
    command = AssessmentActionCommand(
        operation_token=body.operation_token.lower() if body.operation_token else None,
        expected_review_revision=body.expected_review_revision,
        actor_ref="local_teacher",
        reason=body.reason,
    )
    handlers = {
        "pause": module.pause,
        "resume": module.resume,
        "cancel": module.cancel,
        "recover": module.recover,
        "retry": module.retry_failed,
    }
    try:
        outcome = handlers[body.action](
            submission_id,
            body.submission_revision,
            command,
        )
    except (
        TrainingAssessmentError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_assessment_api_error(exc)
    finally:
        request.app.state.task_updates.publish(("assessment", submission_id, body.submission_revision))
    response.headers.update(NO_STORE_HEADERS)
    return TrainingAssessmentOutcomeResponse.model_validate(
        _public_training_mapping(outcome.to_dict())
    )


@router.post(
    "/submissions/{submission_id}/evidence",
    response_model=TrainingFeedbackResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Evidence changed"},
        422: {"model": ErrorResponse, "description": "Evidence is invalid"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def sync_training_evidence(
    submission_id: str,
    body: TrainingEvidenceSyncRequest,
    response: Response,
    module: TrainingAssessmentModule = Depends(
        get_training_assessment_module
    ),
) -> TrainingFeedbackResponse:
    try:
        feedback = module.sync_evidence(
            submission_id,
            body.submission_revision,
            EvidenceSyncCommand(
                operation_token=body.operation_token.lower(),
                expected_review_revision=body.expected_review_revision,
                action=body.action,
                actor_ref="local_teacher",
                reason=body.reason,
            ),
        )
    except (
        TrainingAssessmentError,
        TrainingEvidenceError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_assessment_api_error(exc)
    response.headers.update(NO_STORE_HEADERS)
    return TrainingFeedbackResponse.model_validate(
        _public_training_mapping(feedback)
    )


@router.get(
    "/submissions/{submission_id}/feedback",
    response_model=TrainingFeedbackResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Feedback was not found"},
        **TRAINING_DATABASE_RESPONSES,
    },
)
def get_training_feedback(
    submission_id: str,
    response: Response,
    submission_revision: int = Query(ge=1),
    module: TrainingAssessmentModule = Depends(
        get_training_assessment_module
    ),
) -> TrainingFeedbackResponse:
    try:
        feedback = module.get_feedback(
            submission_id, submission_revision
        )
        if feedback is None:
            raise SubmissionAssessmentNotFound(
                "training feedback was not found"
            )
    except (
        TrainingAssessmentError,
        TrainingEvidenceError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_assessment_api_error(exc)
    response.headers.update(NO_STORE_HEADERS)
    return TrainingFeedbackResponse.model_validate(
        _public_training_mapping(feedback)
    )


@router.post(
    "/evidence/replay",
    response_model=TrainingEvidenceReplayResponse,
    responses=TRAINING_DATABASE_RESPONSES,
)
def replay_training_evidence(
    body: TrainingEvidenceReplayRequest,
    response: Response,
    module: TrainingAssessmentModule = Depends(
        get_training_assessment_module
    ),
) -> TrainingEvidenceReplayResponse:
    try:
        result = module.replay_evidence_outbox(body.max_items)
    except (
        TrainingAssessmentError,
        TrainingEvidenceError,
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
    ) as exc:
        _raise_assessment_api_error(exc)
    response.headers.update(NO_STORE_HEADERS)
    return TrainingEvidenceReplayResponse.model_validate(
        _public_training_mapping(result)
    )


def _paper_instance_response(
    instance: dict[str, Any],
) -> PersonalizedPaperInstanceResponse:
    return PersonalizedPaperInstanceResponse.model_validate(
        _public_training_mapping(instance)
    )


def _paper_batch_response(
    batch: dict[str, Any],
) -> PersonalizedPaperBatchResponse:
    return PersonalizedPaperBatchResponse.model_validate({
        **_public_training_mapping(batch),
        "items": [
            _paper_instance_response(item).model_dump()
            for item in batch["items"]
        ],
    })


def _raise_paper_api_error(exc: Exception) -> NoReturn:
    if isinstance(exc, PaperBatchInProgress):
        raise ApiError(
            409,
            "personalized_paper_batch_in_progress",
            "正在制作的试卷仍在收尾，请稍后刷新再重试。",
        ) from exc
    if isinstance(exc, (PaperInstanceNotFound, PaperArtifactNotFound)):
        raise ApiError(
            404,
            "personalized_paper_not_found",
            "Personalized paper or file was not found",
        ) from exc
    if isinstance(exc, PaperRevisionConflict):
        raise ApiError(
            409,
            "personalized_paper_revision_conflict",
            "Personalized paper changed; refresh before continuing",
            {"current_revision": exc.current_revision},
        ) from exc
    if isinstance(exc, PaperSourceChanged):
        raise ApiError(
            409,
            "personalized_paper_source_changed",
            "Recommendation sources changed; generate a new paper version",
        ) from exc
    if isinstance(exc, PaperBudgetExceeded):
        raise ApiError(
            422,
            "personalized_paper_budget_exceeded",
            "Whole-paper assessment budget was exceeded",
            {"budget": _public_training_mapping(exc.budget)},
        ) from exc
    if isinstance(exc, PaperInvalid):
        raise ApiError(
            422,
            "personalized_paper_invalid",
            "Personalized paper request or reviewed DOCX is invalid",
        ) from exc
    if isinstance(exc, (PaperRenderUnavailable, OSError, sqlite3.Error)):
        raise ApiError(
            503,
            "personalized_paper_unavailable",
            "Personalized paper generation is temporarily unavailable",
        ) from exc
    raise ApiError(
        422,
        "personalized_paper_invalid",
        "Personalized paper request is invalid",
    ) from exc


def _raise_submission_api_error(exc: Exception) -> NoReturn:
    if isinstance(exc, SubmissionNotFound):
        raise ApiError(
            404,
            "training_submission_not_found",
            "Training scan batch, submission, or page was not found",
        ) from exc
    if isinstance(exc, SubmissionRevisionConflict):
        raise ApiError(
            409,
            "training_submission_revision_conflict",
            "Training scan batch changed; refresh before continuing",
            {"current_revision": exc.current_revision},
        ) from exc
    if isinstance(exc, SubmissionRequestConflict):
        raise ApiError(
            409,
            "training_submission_request_conflict",
            "This training scan operation conflicts with current state",
        ) from exc
    if isinstance(exc, InvalidSubmissionUpload):
        raise ApiError(
            422,
            "training_submission_invalid",
            "Training scan or page resolution is invalid",
        ) from exc
    if isinstance(exc, PersonalizedPaperError):
        raise ApiError(
            422,
            "training_submission_paper_invalid",
            "Expected personalized paper is not available",
        ) from exc
    if isinstance(exc, (OSError, sqlite3.Error)):
        raise ApiError(
            503,
            "training_submission_unavailable",
            "Training scan grouping is temporarily unavailable",
        ) from exc
    raise ApiError(
        422,
        "training_submission_invalid",
        "Training scan request is invalid",
    ) from exc


def _raise_assessment_api_error(exc: Exception) -> NoReturn:
    if isinstance(exc, SubmissionAssessmentNotFound):
        raise ApiError(
            404,
            "training_assessment_not_found",
            "Training assessment or feedback was not found",
        ) from exc
    if isinstance(exc, AssessmentRevisionConflict):
        raise ApiError(
            409,
            "training_assessment_revision_conflict",
            "Training submission changed; refresh before continuing",
            {"current_revision": exc.current_revision},
        ) from exc
    if isinstance(
        exc,
        (
            AssessmentReviewConflict,
            EvidenceReviewConflict,
        ),
    ):
        raise ApiError(
            409,
            "training_assessment_review_conflict",
            "Training review changed; refresh before continuing",
            {"current_revision": exc.current_revision},
        ) from exc
    if isinstance(
        exc,
        (
            AssessmentOperationConflict,
            EvidenceSyncConflict,
        ),
    ):
        raise ApiError(
            409,
            "training_assessment_operation_conflict",
            "This training assessment operation conflicts with current state",
        ) from exc
    if isinstance(
        exc,
        (
            AssessmentInputInvalid,
            EvidenceSourceInvalid,
            ValueError,
            TypeError,
        ),
    ):
        raise ApiError(
            422,
            "training_assessment_invalid",
            "Training assessment, review, or evidence request is invalid",
        ) from exc
    if isinstance(exc, (OSError, sqlite3.Error)):
        raise ApiError(
            503,
            "training_assessment_unavailable",
            "Training assessment data is temporarily unavailable",
        ) from exc
    raise ApiError(
        422,
        "training_assessment_invalid",
        "Training assessment action is not available in the current state",
    ) from exc


def _public_training_mapping(value: dict[str, object], *, reject_nonfinite=False) -> dict[str, object]:
    from question_bank.services.rich_content_service import strip_question_source_score

    score_texts: dict[tuple[str, str], str] = {}
    subtrees: dict[int, Any] = {}
    isfinite = math.isfinite
    scalar_types = (int, float, bool)

    def public(item: Any) -> Any:
        if item is None or type(item) in scalar_types:
            if reject_nonfinite and type(item) is float and not isfinite(item):
                raise ValueError('non-finite diagnosis number')
            return item
        if isinstance(item, dict):
            marker = id(item)
            if marker in subtrees:
                return subtrees[marker]
            result = {}
            subtrees[marker] = result
            for key, child in item.items():
                name = str(key)
                if name == "question_text" and isinstance(child, str):
                    score_key = (str(item.get("question_number") or ""), child)
                    if score_key not in score_texts:
                        score_texts[score_key] = strip_question_source_score(child, question_number=score_key[0])
                    child = score_texts[score_key]
                if child is None or type(child) in scalar_types:
                    if reject_nonfinite and type(child) is float and not isfinite(child):
                        raise ValueError('non-finite diagnosis number')
                    result[name] = child
                    continue
                result[name] = public(child)
            return result
        if isinstance(item, (list, tuple)):
            marker = id(item)
            if marker in subtrees:
                return subtrees[marker]
            result = []
            subtrees[marker] = result
            for child in item:
                if child is None or type(child) in scalar_types:
                    if reject_nonfinite and type(child) is float and not isfinite(child):
                        raise ValueError('non-finite diagnosis number')
                    result.append(child)
                    continue
                result.append(public(child))
            return result
        return item

    cleaned = public(value)
    return cleaned if isinstance(cleaned, dict) else {}


__all__ = ["router"]
