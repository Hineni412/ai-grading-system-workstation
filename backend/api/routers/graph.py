from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Response

from backend.files.session_originals import originals_state
from backend.api.app import ApiError, ErrorResponse
from backend.api.dependencies import get_request_diagnosis_profile_service
from backend.api.schemas.graph import (
    CurrentGraphEvidenceRequest,
    CurrentGraphEvidenceResponse,
    CurrentGraphQueryRequest,
    CurrentGraphResponse,
    GraphExamRecord,
)
from integration.data_generation import commit_generation, data_version_token
from integration.result_cache import ResultCache
from integration.semester_mastery_store import publication_identity
from integration.diagnosis_profile_service import DiagnosisProfileService
from question_bank.current_knowledge import CurrentKnowledgeUnavailable
from question_bank.database.paths import question_bank_db_path
from question_bank.relations.query_service import (
    CurrentGraphQuery,
    CurrentKnowledgeGraphQueryService,
)

router = APIRouter(prefix="/api/graph", tags=["graph"])
GRAPH_DATABASE_RESPONSES = {
    503: {
        "model": ErrorResponse,
        "description": "Current graph data is temporarily unavailable",
    }
}
_GRAPH_SERVICE_CACHE_LOCK = threading.RLock()
_GRAPH_SERVICE_CACHE: tuple[
    tuple[str, ...],
    CurrentKnowledgeGraphQueryService,
] | None = None

def _raise_current_knowledge_unavailable(
    exc: CurrentKnowledgeUnavailable,
) -> None:
    raise ApiError(
        503,
        "current_knowledge_unavailable",
        "Current knowledge standard is unavailable",
        details={"reason": exc.reason},
    ) from exc


GraphServiceProvider = CurrentKnowledgeGraphQueryService | Callable[
    [], CurrentKnowledgeGraphQueryService
]
_GRAPH_QUERY_CACHE = ResultCache(limit=24, max_bytes=32 * 1024 * 1024)


def get_current_graph_query_service() -> GraphServiceProvider:
    return lambda: _cached_current_graph_service(question_bank_db_path())


def _cached_current_graph_service(db_path: Path) -> CurrentKnowledgeGraphQueryService:
    global _GRAPH_SERVICE_CACHE
    source = Path(db_path).resolve(strict=False)
    try:
        stat = source.stat()
        identity = f"{stat.st_dev}:{stat.st_ino}"
    except OSError:
        identity = "missing"
    key = (
        str(source),
        identity,
        data_version_token(source, "materials")
        or f"commits:{commit_generation(source)}",
    )
    with _GRAPH_SERVICE_CACHE_LOCK:
        if _GRAPH_SERVICE_CACHE is not None and _GRAPH_SERVICE_CACHE[0] == key:
            return _GRAPH_SERVICE_CACHE[1]
        service = CurrentKnowledgeGraphQueryService(source)
        _GRAPH_SERVICE_CACHE = (key, service)
        return service


def _materialize_graph_service(
    provider: GraphServiceProvider,
) -> CurrentKnowledgeGraphQueryService:
    if isinstance(provider, CurrentKnowledgeGraphQueryService):
        return provider
    try:
        return provider()
    except CurrentKnowledgeUnavailable as exc:
        raise ApiError(
            503,
            "current_knowledge_unavailable",
            "Current knowledge standard is unavailable",
            details={"reason": exc.reason},
        ) from exc


@router.post(
    "/query",
    response_model=CurrentGraphResponse,
    responses=GRAPH_DATABASE_RESPONSES,
)
def query_current_graph(
    body: CurrentGraphQueryRequest,
    response: Response,
    diagnosis_service: DiagnosisProfileService = Depends(
        get_request_diagnosis_profile_service
    ),
    graph_service_provider: GraphServiceProvider = Depends(
        get_current_graph_query_service
    ),
) -> CurrentGraphResponse:
    try:
        query = CurrentGraphQuery(
            knowledge_keys=tuple(body.knowledge_keys),
            prerequisite_depth=body.prerequisite_depth,
        )
    except ValueError as exc:
        raise ApiError(
            422,
            "graph_query_invalid",
            "Graph query is invalid",
        ) from exc
    graph_service = _materialize_graph_service(graph_service_provider)
    scope_dump = body.scope.model_dump(exclude_none=True)
    exam_scope_dump = body.exam_scope.model_dump(exclude_none=True)
    try:
        payload = compute_graph_query_payload(
            diagnosis_service,
            graph_service,
            scope=scope_dump,
            exam_scope=exam_scope_dump,
            query=query,
        )
    except ValueError as exc:
        raise ApiError(
            422,
            "graph_query_invalid",
            "Graph query is invalid",
        ) from exc
    except CurrentKnowledgeUnavailable as exc:
        _raise_current_knowledge_unavailable(exc)
    except (OSError, sqlite3.Error) as exc:
        raise ApiError(
            503,
            "graph_database_unavailable",
            "Graph data is temporarily unavailable",
        ) from exc
    if getattr(diagnosis_service, 'stale_semester_publication', False):
        response.headers["X-Data-Refreshing"] = "1"
    return CurrentGraphResponse.model_validate(payload)


@router.post(
    "/evidence",
    response_model=CurrentGraphEvidenceResponse,
    responses=GRAPH_DATABASE_RESPONSES,
)
def get_current_graph_evidence(
    body: CurrentGraphEvidenceRequest,
    response: Response,
    diagnosis_service: DiagnosisProfileService = Depends(
        get_request_diagnosis_profile_service
    ),
    graph_service_provider: GraphServiceProvider = Depends(
        get_current_graph_query_service
    ),
) -> CurrentGraphEvidenceResponse:
    graph_service = _materialize_graph_service(graph_service_provider)
    scope = body.scope.model_dump(exclude_none=True)
    exam_scope = body.exam_scope.model_dump(exclude_none=True)
    record = (body.exam_record.session_id, body.exam_record.question_id) if body.exam_record else None

    def compute() -> dict[str, Any]:
        return graph_service.evidence(
            _build_profile_dicts(diagnosis_service, scope, exam_scope),
            stable_key=body.stable_key,
            page=body.page,
            page_size=body.page_size,
            exam_record=record,
        )

    try:
        payload = _graph_view(
            diagnosis_service, graph_service, scope, exam_scope,
            ("evidence", body.stable_key, body.page, body.page_size, record), compute,
        )
        # Only the page of source references is cached. Scores, diagnosis and
        # access to originals are checked against the current request every time.
        _attach_assessment_evidence(payload, diagnosis_service, exam_record=body.exam_record)
    except KeyError as exc:
        raise ApiError(
            404,
            "knowledge_identity_not_found",
            "Knowledge identity does not exist",
        ) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "graph_query_invalid",
            "Graph query is invalid",
        ) from exc
    except (OSError, sqlite3.Error) as exc:
        raise ApiError(
            503,
            "graph_database_unavailable",
            "Graph data is temporarily unavailable",
        ) from exc
    if getattr(diagnosis_service, 'stale_semester_publication', False):
        response.headers["X-Data-Refreshing"] = "1"
    return CurrentGraphEvidenceResponse.model_validate(payload)


def _attach_assessment_evidence(
    payload: dict[str, Any],
    diagnosis_service: DiagnosisProfileService,
    *, exam_record: GraphExamRecord | None = None,
) -> None:
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        return
    results = getattr(getattr(diagnosis_service, "db", None), "results", None)
    fetch = getattr(results, "get_active_assessment_evidence", None)
    if not callable(fetch):
        return
    session_ids = sorted(
        {
            int(item.get("session_id") or 0)
            for item in items
            if isinstance(item, dict)
        }
    )
    student_ids = sorted(
        {
            int(item.get("student_id") or 0)
            for item in items
            if isinstance(item, dict)
        }
    )
    if not session_ids or not student_ids:
        return
    question_ids = (exam_record.question_id,) if exam_record else tuple(sorted({
        str(item.get("question_id") or "") for item in items if isinstance(item, dict)
    }))
    links = getattr(results, "get_active_assessment_links", None)
    if exam_record is None and callable(links):
        rows = links(student_ids=student_ids, session_ids=session_ids, question_ids=question_ids)
    else:
        rows = fetch(student_ids=student_ids, session_ids=session_ids, question_ids=question_ids,
                     include_assessment_state=exam_record is not None)
    index: dict[tuple[int, int, str], dict[str, Any]] = {}
    for row in rows:
        key = (
            int(row.get("session_id") or 0),
            int(row.get("student_id") or 0),
            str(row.get("question_id") or ""),
        )
        index.setdefault(key, row)
    data_root = Path(diagnosis_service.db.db_path).parent.parent
    originals_available: dict[int, bool] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        key = (
            int(item.get("session_id") or 0),
            int(item.get("student_id") or 0),
            str(item.get("question_id") or ""),
        )
        row = index.get(key)
        if row is None:
            continue
        item["detail_id"] = row.get("detail_id") or None
        item["deduction_reason"] = str(row.get("deduction_reason") or "")
        image = row.get("diagnosis_evidence_url")
        if not image and item["detail_id"] and row.get("result_id"):
            image = f"/api/sessions/{key[0]}/results/{row['result_id']}/details/{row['detail_id']}/crop"
        if key[0] not in originals_available:
            originals_available[key[0]] = originals_state(data_root, key[0]) not in {"clearing", "cleared"}
        item["evidence_url"] = image if originals_available[key[0]] else None
        if exam_record:
            item["exam_score"] = row.get("score_awarded")
            max_score = row.get("teacher_final_max_score")
            item["exam_full_score"] = row.get("full_score") if max_score is None else max_score
            item["recorded_answer"] = str((row.get("assessment_state") or {}).get("recognized_answer") or "")
            if row.get("import_diagnosis_usable"):
                diagnosis = row["import_diagnosis"]
                item["recorded_answer"] = str(diagnosis.get("recognized_answer") or item["recorded_answer"])
                item["deduction_reason"] = item["deduction_reason"] or str(diagnosis.get("evidence") or "")
                assessment = item.get("assessment") or {}
                part_id = assessment.get("part_id")
                names = {point["evidence_point_id"]: point.get("target") or point["evidence_point_id"]
                         for part in (row.get("import_criteria") or {}).get("evidence", {}).get("parts", [])
                         for point in part.get("evidence_points", [])}
                item["loss_points"] = [
                    {"goal": names.get(point["evidence_point_id"], point["evidence_point_id"]),
                     "reason": point.get("evidence") or "", "carried": point.get("error_kind") == "carried"}
                    for point in diagnosis.get("points", []) if point.get("state") == "not_met"
                    and (not part_id or not point.get("part_id") or point["part_id"] == part_id)
                ]


def _build_profile_dicts(
    service: DiagnosisProfileService,
    scope: Mapping[str, Any],
    exam_scope: Mapping[str, Any],
    *, include_source_details: bool = True,
) -> dict[str, Any]:
    try:
        build = (service.build_summary_profiles
                 if not include_source_details and isinstance(service, DiagnosisProfileService)
                 else service.build_tag_profiles)
        profile = build(
            scope=dict(scope),
            exam_scope=dict(exam_scope),
        )
    except ValueError as exc:
        raise ApiError(
            422,
            "graph_scope_invalid",
            "Graph scope is invalid",
        ) from exc
    except (OSError, sqlite3.Error) as exc:
        raise ApiError(
            503,
            "graph_database_unavailable",
            "Graph data is temporarily unavailable",
        ) from exc
    if (
        not isinstance(profile, dict)
        or profile.get("diagnosis_identity") != "question_tag"
    ):
        raise ApiError(
            422,
            "graph_scope_invalid",
            "Graph scope is invalid",
        )
    time_provider = getattr(service, "mastery_session_times", None)
    if callable(time_provider):
        try:
            profile["_mastery_session_times"] = time_provider(
                exam_scope=dict(exam_scope),
            )
        except (OSError, sqlite3.Error, ValueError):
            profile["_mastery_session_times"] = {}
    return profile


def compute_graph_query_payload(
    diagnosis_service: DiagnosisProfileService,
    graph_service: CurrentKnowledgeGraphQueryService,
    *,
    scope: Mapping[str, Any],
    exam_scope: Mapping[str, Any],
    query: CurrentGraphQuery,
) -> dict[str, Any]:
    """Single compute path shared by /api/graph/query and the prewarm worker."""

    def _compute() -> dict[str, Any]:
        profile = _build_profile_dicts(
            diagnosis_service, scope=scope, exam_scope=exam_scope, include_source_details=False
        )
        mastery_by_key = getattr(diagnosis_service, "latest_aggregated_mastery", None)
        students = profile.get("students", [])
        population = getattr(diagnosis_service, "semester_mastery", None)
        if len(students) == 1 and callable(population):
            student_id = str(students[0]["student_id"])
            mastery_by_key = {key: item for (sid, key), item in population(profile).items() if sid == student_id}
        return graph_service.query(profile, query, mastery_by_key=mastery_by_key)


    return _graph_view(
        diagnosis_service, graph_service, scope, exam_scope,
        ("query", query.knowledge_keys, query.prerequisite_depth), _compute,
    )


def _graph_view(
    diagnosis_service: DiagnosisProfileService,
    graph_service: CurrentKnowledgeGraphQueryService,
    scope: Mapping[str, Any],
    exam_scope: Mapping[str, Any],
    view: tuple,
    compute: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    key_fn = getattr(diagnosis_service, "tag_profile_cache_key", None)
    if not callable(key_fn):
        return compute()
    resolver = graph_service.resolver
    key = (
        view, str(Path(graph_service.db_path).resolve(strict=False)),
        resolver.release_id, resolver.content_hash, resolver.taxonomy_revision,
        key_fn(scope=dict(scope), exam_scope=dict(exam_scope)),
        data_version_token(graph_service.db_path, "taxonomy", "training_ops"),
        publication_identity(
            getattr(diagnosis_service, "question_bank_db_path", None),
            exam_scope.get("curriculum_volume_id"),
            read_connection=getattr(diagnosis_service, "question_bank_connection", None),
        ),
    )
    payload, stale = _GRAPH_QUERY_CACHE.get_or_compute(
        key, lambda: (compute(), getattr(diagnosis_service, 'stale_semester_publication', False)))
    if stale:
        diagnosis_service.stale_semester_publication = True
    return payload


__all__ = [
    "compute_graph_query_payload",
    "get_current_graph_query_service",
    "router",
]
