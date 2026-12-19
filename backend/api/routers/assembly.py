from __future__ import annotations

import json
import pickle
import sqlite3
import threading
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import TypeAdapter

from backend.api.app import ApiError, ErrorResponse
from backend.api.read_connections import RequestReadContextCleanupError, request_read_context
from backend.api.dependencies import (
    get_assembly_workspace_service,
    get_job_manager,
    get_path_manager,
    get_personalized_recommendation_module,
    get_question_bank_db_path,
    get_question_bank_read_service,
    get_request_diagnosis_profile_service,
    get_request_personalized_recommendation_module,
)
from backend.api.routers.jobs import _job_response
from backend.api.schemas.assembly import (
    AssemblyAddabilityRequest,
    AssemblyAddabilityResponse,
    AssemblyAssistantRequest,
    AssemblyCandidatePagesRequest,
    AssemblyCandidatePagesResponse,
    AssemblyExamQuestionsRequest,
    AssemblyQuickDraftRequest,
    AssemblyAssistantResponse,
    AssemblyDraftResponse,
    AssemblyDraftWriteRequest,
    AssemblyExportSubmitRequest,
    AssemblyQuestionListResponse,
    AssemblyRecordDeleteResponse,
    AssemblyRecordListResponse,
    AssemblyRecordResponse,
    AssemblyRecordRestoreRequest,
)
from backend.api.schemas.jobs import JobResponse
from backend.jobs.manager import JobManager, UnsupportedJobTypeError
from integration.data_generation import commit_generation, data_version_token, database_generation
from integration.diagnosis_profile_service import (
    DiagnosisProfileService,
    _ASSEMBLY_QB_VERSION_DOMAINS,
    _path_generation,
)
from integration.result_cache import ResultCache, get_or_compute_versioned
from integration.semester_mastery_store import SemesterMasteryStore, publication_identity
from question_bank.question_types import training_keys
from question_bank.recommendation.personalized import PersonalizedRecommendationModule, PersonalizedRecommendationError, _candidate_training_keys
from question_bank.services.assembly_assistant import CandidateBatch, compose_class_paper, shortlist_candidates
from question_bank.services.assembly_coverage import DraftPool, build_draft_pool, exam_loss_counts
from question_bank.services.assembly_optimizer import optimize_paper
from question_bank.services.assembly_workspace_service import (
    AssemblyDraft,
    AssemblyDraftConflict,
    AssemblyRecord,
    AssemblyRecordFileExpired,
    AssemblyRecordFileForbidden,
    AssemblyRecordFileTypeError,
    AssemblyWorkspaceService,
)
from question_bank.exporters.print_settings import PDF_LOCK as _print_lock
from question_bank.services.question_projection import PROJECTION_RULES, projection_path
from question_bank.services.question_read_service import (
    QuestionBankReadService,
    QuestionBankSnapshotError,
)

router = APIRouter(prefix="/api/question-assembly", tags=["question-assembly"])
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
# Whole-result cache for the diagnosis, recent originals and selection rules.
_ASSISTANT_CACHE = ResultCache(limit=16)
_EXAM_QUESTIONS_CACHE = ResultCache(limit=8, max_bytes=32 * 1024 * 1024)
_COVERAGE_CACHE = ResultCache(limit=8, max_bytes=16 * 1024 * 1024)
_PAPER_CANDIDATES = ResultCache(limit=2, max_bytes=8 * 1024 * 1024)
_PUBLISHED_EXAM_BASIS = "assembly-exam-basis-v4"
_PUBLISHED_EXAM_BATCH = "assembly-exam-batch-v1"
_EXAM_BATCH_JSON = TypeAdapter(dict[str, Any])
_PUBLISHED_DEFAULT_CANDIDATES = "assembly-default-candidates-v5"
_DEFAULT_ASSEMBLY_SELECTION = (1, 8, 3, "handout")
_PAGE_PRIORITY = threading.Condition()
_FOREGROUND_PAGES = 0


def _uploaded_generation(service) -> tuple:
    """Generation of the rubric/evidence files under config/uploaded, which
    the database generations do not cover."""
    from integration.diagnosis_profile_service import _dir_generation

    data_root = getattr(service, "data_root", None)
    if data_root is None:
        bank_path = getattr(service, "question_bank_db_path", None)
        data_root = Path(bank_path).parent.parent if bank_path is not None else None
    return _dir_generation(Path(data_root) / "config" / "uploaded") if data_root else ()


def _refresh_headers(refreshing: bool) -> dict[str, str] | None:
    return {"X-Data-Refreshing": "1"} if refreshing else None


def _assembly_publication(service, volume_id: str, expected: str | None):
    identity = publication_identity(
        service.question_bank_db_path, volume_id,
        read_connection=getattr(service, "question_bank_connection", None),
    )
    if expected is not None and (identity is None or expected != identity[-1]):
        raise ApiError(409, "assembly_publication_changed", "学情已发布新版本，请刷新考试依据。")
    return identity


def _exam_basis(service: DiagnosisProfileService, classes: list[str], volume: str, publication):
    """The exam selector and quick draft use the same scores before applying their filters."""
    def source():
        if service.cache_identity is None:
            return None
        identity = service.tag_profile_cache_key(
            scope={"mode": "class", "class_ids": classes, "use_historical_fallback": False},
            exam_scope={"mode": "semester", "curriculum_volume_id": volume},
            publication_week=publication[1] if publication is not None else None)
        return identity, publication, service.assembly_file_state(volume)

    basis, stale = get_or_compute_versioned(
        _EXAM_QUESTIONS_CACHE,
        (_PUBLISHED_EXAM_BASIS, str(service.data_root), service.materialized_mastery, volume, tuple(classes)),
        source,
        lambda: (service.assembly_exam_basis(class_ids=classes, volume_id=volume),
                 service.stale_semester_publication),
    )
    if stale:
        service.stale_semester_publication = True
    return basis


def _candidate_data_version(db_path, *, purpose, recent_activity_count):
    domains = ("materials", "training_records")
    if recent_activity_count:
        # Both class paper formats show recent graded practice counts.
        domains += ("training_ops",)
    return PROJECTION_RULES, (data_version_token(db_path, *domains) or commit_generation(db_path))


def _candidate_conditions(diagnosis_key, uploaded, data_version, selection, target_keys, source_exam_item=None):
    minimum, maximum, recent, purpose = selection
    conditions = (diagnosis_key, uploaded, data_version, (float(minimum), float(maximum), recent, purpose),
                  None if target_keys is None else tuple(target_keys))
    return conditions if source_exam_item is None else (*conditions, source_exam_item)


def _attempted_loss_order(question):
    return (-question.get("attempted_loss_student_count", 0), -question["session_id"], question["question_id"])


def _default_candidates_key(classes):
    return f"{_PUBLISHED_DEFAULT_CANDIDATES}:{json.dumps(classes)}"


def _read_prepared_assembly(service, volume, key, basis_key):
    if not service.materialized_mastery:
        return None
    saved = service._read_semester_publication(lambda store, revision: store.read_response(
        volume, key, revision, validity=json.dumps(basis_key),
    ), volume_id=volume)
    return None if saved is None else pickle.loads(saved[0])


@router.post("/assistant/candidates", response_model=AssemblyAssistantResponse)
def get_assistant_candidates(
    body: AssemblyAssistantRequest,
    diagnosis_service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
    read_service: QuestionBankReadService = Depends(get_question_bank_read_service),
    recommendations: PersonalizedRecommendationModule = Depends(get_request_personalized_recommendation_module),
) -> AssemblyAssistantResponse | Response:
    try:
        result = compute_assistant_candidates(
            diagnosis_service=diagnosis_service,
            read_service=read_service,
            recommendations=recommendations,
            class_id=body.class_id,
            class_ids=body.class_ids,
            session_ids=body.session_ids,
            curriculum_volume_id=body.curriculum_volume_id,
            expected_publication=body.publication,
            chapter_id=body.chapter_id,
            teaching_progress_chapter_id=body.teaching_progress_chapter_id,
            target_keys=body.target_keys,
            source_exam_item=(body.source_exam_item.session_id, body.source_exam_item.question_id)
            if body.source_exam_item else None,
            question_type=body.question_type,
            relative_difficulty=body.relative_difficulty, single_only=body.single_only,
            shenzhen_only=body.shenzhen_only, entrance_only=body.entrance_only,
            difficulty_min=body.difficulty_min,
            difficulty_max=body.difficulty_max,
            exclude_exam_originals=body.exclude_exam_originals,
            exclude_recent=body.exclude_recent,
            recent_activity_count=body.recent_activity_count, purpose=body.purpose,
        )
    except ValueError as exc:
        raise ApiError(422, "assembly_assistant_scope_invalid", "Class evidence or candidate filters changed") from exc
    except (OSError, sqlite3.Error, QuestionBankSnapshotError, RequestReadContextCleanupError) as exc:
        raise ApiError(503, "assembly_assistant_unavailable", "Class evidence or question bank is temporarily unavailable") from exc
    response = AssemblyAssistantResponse.model_validate(result)
    if isinstance(diagnosis_service, DiagnosisProfileService):
        return Response(response.model_dump_json(), media_type="application/json",
                        headers=_refresh_headers(diagnosis_service.stale_semester_publication))
    return response


@router.post("/assistant/candidate-pages", response_model=AssemblyCandidatePagesResponse)
def get_candidate_pages(
    body: AssemblyCandidatePagesRequest,
    diagnosis_service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
    read_service: QuestionBankReadService = Depends(get_question_bank_read_service),
    recommendations: PersonalizedRecommendationModule = Depends(get_request_personalized_recommendation_module),
) -> Response:
    """One foreground page or a small lookahead, with a single read of the visible stems."""
    global _FOREGROUND_PAGES
    foreground = len(body.selections) == 1
    scope = body.model_dump(exclude={"publication", "selections", "preview_count"})
    pages = []
    batch = None
    if not foreground and all(len(s.target_keys or ()) == 1 for s in body.selections):
        batch = CandidateBatch(tuple(s.target_keys[0] for s in body.selections))
    if foreground:
        with _PAGE_PRIORITY:
            _FOREGROUND_PAGES += 1
    try:
        for selection in body.selections:
            if not foreground:
                # Let a click interrupt lookahead between targets. Bound the
                # pause because this request holds a read transaction.
                with _PAGE_PRIORITY:
                    _PAGE_PRIORITY.wait_for(lambda: not _FOREGROUND_PAGES, timeout=0.5)
            source = selection.source_exam_item
            result = compute_assistant_candidates(
                diagnosis_service=diagnosis_service, read_service=read_service, recommendations=recommendations,
                **scope, expected_publication=body.publication, target_keys=selection.target_keys,
                source_exam_item=(source.session_id, source.question_id) if source else None, batch=batch,
            )
            pages.append(AssemblyAssistantResponse.model_validate(result))
        ids = list(dict.fromkeys(item.question_id for page in pages for item in page.candidates[:body.preview_count]))
        previews = (resolve_assembly_questions(ids, read_service) if ids
                    else AssemblyQuestionListResponse(items=[], missing_question_ids=[]))
    except ValueError as exc:
        raise ApiError(422, "assembly_assistant_scope_invalid", "Class evidence or candidate filters changed") from exc
    except (OSError, sqlite3.Error, QuestionBankSnapshotError, RequestReadContextCleanupError) as exc:
        raise ApiError(503, "assembly_assistant_unavailable", "Class evidence or question bank is temporarily unavailable") from exc
    finally:
        if foreground:
            with _PAGE_PRIORITY:
                _FOREGROUND_PAGES -= 1
                _PAGE_PRIORITY.notify_all()
    response = AssemblyCandidatePagesResponse(pages=pages, previews=previews)
    return Response(response.model_dump_json(), media_type="application/json",
                    headers=_refresh_headers(getattr(diagnosis_service, "stale_semester_publication", False)))


def compute_assistant_candidates(
    *,
    diagnosis_service: DiagnosisProfileService,
    read_service: QuestionBankReadService,
    recommendations: PersonalizedRecommendationModule,
    class_id: str = "",
    class_ids: list[str] | None = None,
    session_ids: list[int] | None = None,
    curriculum_volume_id: str,
    expected_publication: str | None = None,
    chapter_id: str = "",
    teaching_progress_chapter_id: str = "",
    target_keys: list[str] | None = None,
    source_exam_item: tuple[int, str] | None = None,
    question_type: str = "",
    relative_difficulty: str = "", single_only: bool = False,
    shenzhen_only: bool = False, entrance_only: bool = False,
    difficulty_min: float = 1,
    difficulty_max: float = 8,
    exclude_exam_originals: bool = True,
    exclude_recent: bool = True,
    recent_activity_count: int = 3, purpose: str = "training",
    prepared: tuple | None = None,
    prepared_recent: tuple | None = None,
    batch: CandidateBatch | None = None,
) -> dict:
    """Shared per-request candidate compute path."""
    difficulty_min = float(difficulty_min)
    difficulty_max = float(difficulty_max)
    recent_activity_count = int(recent_activity_count)
    if target_keys is not None:
        target_keys = [str(key) for key in target_keys]
    if difficulty_min > difficulty_max:
        raise ValueError("Difficulty range is reversed")
    class_ids = sorted({str(item) for item in (class_ids or [class_id])})
    session_ids = sorted({int(item) for item in (session_ids or [])})
    scope = {"mode": "class", "class_ids": class_ids,
             "use_historical_fallback": False}
    exam_scope = {"mode": "manual" if session_ids else "semester", "session_ids": session_ids,
                  "curriculum_volume_id": curriculum_volume_id}

    def _compute() -> dict:
        recent = prepared_recent
        if batch is not None and batch.profile is not None:
            diagnosis, mastery = batch.profile
            recent = batch.recent
            if batch.stale:
                diagnosis_service.stale_semester_publication = True
        elif prepared is None:
            build = getattr(diagnosis_service, "build_assembly_profiles", diagnosis_service.build_profiles)
            diagnosis = build(scope=scope, exam_scope=exam_scope)
            published = getattr(diagnosis_service, "published_mastery_for", None)
            mastery = published(diagnosis) if callable(published) else None
            if batch is not None:
                # Request-local only. Keep the base profile untouched: each selection
                # binds its own exam question's frozen step evidence below.
                ids = tuple(str(item["student_id"]) for item in diagnosis.get("students", []))
                recent = recommendations.assembly_recent(
                    ids, diagnosis=diagnosis, graded_activities=diagnosis_service.graded_activities(list(ids)),
                    recent_activity_count=recent_activity_count, purpose=purpose,
                )
                batch.profile = diagnosis, mastery
                batch.recent = recent
        else:
            diagnosis, mastery = prepared
        if source_exam_item is not None and isinstance(diagnosis_service, DiagnosisProfileService):
            diagnosis = diagnosis_service.with_assembly_exam_steps(diagnosis, source_exam_item)
        graded_activities = None if recent is not None else diagnosis_service.graded_activities(
            [str(item["student_id"]) for item in diagnosis.get("students", [])]
        )
        result = shortlist_candidates(
            diagnosis=diagnosis, read_service=read_service,
            published_mastery=mastery, prepared_recent=recent, batch=batch,
            volume_id=curriculum_volume_id, chapter_id=chapter_id,
            teaching_progress_chapter_id=teaching_progress_chapter_id,
            target_keys=target_keys, question_type=question_type,
            source_exam_item=source_exam_item,
            difficulty_min=difficulty_min, difficulty_max=difficulty_max,
            relative_difficulty=relative_difficulty, single_only=single_only,
            shenzhen_only=shenzhen_only, entrance_only=entrance_only,
            excluded_question_ids=set(),
            recommendations=recommendations,
            graded_activities=graded_activities,
            recent_activity_count=recent_activity_count, purpose=purpose,
        )
        if batch is not None:
            batch.stale = getattr(diagnosis_service, "stale_semester_publication", False)
        return result
    key_fn = getattr(diagnosis_service, "tag_profile_cache_key", None)
    if prepared is not None or not callable(key_fn):
        return _compute()

    publication = _assembly_publication(diagnosis_service, curriculum_volume_id, expected_publication)
    if (publication is not None and not session_ids
            and isinstance(diagnosis_service, DiagnosisProfileService) and diagnosis_service.materialized_mastery):
        diagnosis_key, uploaded = ("publication", publication[0]), ()
    else:
        diagnosis_key = key_fn(scope=scope, exam_scope=exam_scope)
        uploaded = _uploaded_generation(diagnosis_service)
    selection = (difficulty_min, difficulty_max, recent_activity_count, purpose)
    data_version = _candidate_data_version(read_service.db_path, purpose=purpose,
                                           recent_activity_count=recent_activity_count)
    if batch is not None:
        if batch.data_version is None:
            batch.data_version = data_version
        elif batch.data_version != data_version:
            # Never cache an earlier recent-activity window under a later generation.
            batch = None
    conditions = _candidate_conditions(diagnosis_key, uploaded, data_version, selection, target_keys, source_exam_item)
    if (isinstance(diagnosis_service, DiagnosisProfileService)
            and not (session_ids or chapter_id or teaching_progress_chapter_id or question_type
                     or relative_difficulty or single_only or shenzhen_only or entrance_only)
            and selection == _DEFAULT_ASSEMBLY_SELECTION and target_keys):
        result = _read_prepared_assembly(
            diagnosis_service, curriculum_volume_id, _default_candidates_key(class_ids),
            conditions,
        )
        if result is not None:
            return result

    def _compute_for_cache() -> tuple[dict, bool]:
        # Quick draft can already have used stale exam evidence in this request.
        # The cached header belongs only to the candidate calculation.
        previously_stale = getattr(diagnosis_service, "stale_semester_publication", False)
        if previously_stale:
            diagnosis_service.stale_semester_publication = False
        try:
            return _compute(), getattr(diagnosis_service, "stale_semester_publication", False)
        finally:
            if previously_stale:
                diagnosis_service.stale_semester_publication = True

    result, stale = _ASSISTANT_CACHE.get_or_compute(
        (
            "assistant-shortlist-v5", relative_difficulty, single_only, shenzhen_only, entrance_only,
            str(read_service.db_path.resolve(strict=False)),
            publication,
            conditions,
            tuple(class_ids), tuple(session_ids),
            chapter_id,
            teaching_progress_chapter_id,
            question_type,
        ),
        _compute_for_cache,
    )
    if stale:
        diagnosis_service.stale_semester_publication = True
    return result


def _originals_by_target(questions):
    originals = {}
    for q in questions:
        keys = ([s["key"] for s in q["skills"] if s.get("in_volume", True)]
                if "skills" in q else q.get("skill_keys", ()))
        for key in keys:
            originals.setdefault(key, []).append(q)
    return originals


def _initial_originals(view):
    return _originals_by_target(q for exam in view["exams"] for q in exam["questions"]
                                if q["class_rate"] is not None and 0 <= q["class_rate"] <= .7)


def _exam_view_with_counts(basis, classes):
    """Legacy publications and ad-hoc groups can count losses immediately."""
    view = basis.view(classes)
    losses = basis.selected_losses(classes)
    if losses:
        view["default_loss_counts"] = exam_loss_counts(_initial_originals(view), losses)
    return view


def _exam_batch_validity(grading_path, bank_path, roster, *, snapshot=None):
    # Recent activities span semesters. Use the publisher's pinned grading
    # snapshot, and never persist a process-local commit counter.
    grading = snapshot[:3] if snapshot else _path_generation(grading_path)
    bank = data_version_token(bank_path, *_ASSEMBLY_QB_VERSION_DOMAINS, include_file_identity=True)
    if grading[1] != "dv" or bank is None:
        return None
    return json.dumps((roster, grading, bank, PROJECTION_RULES))


def semester_assembly_responses(service: DiagnosisProfileService, volume: str, *,
                                 profile, mastery, projections, causes, revision: str):
    """Publish the shared exam basis and the usual class shortlists with the term."""
    roster = sorted({student["class_name"] for student in service.db.students.list_students()
                     if student.get("class_name")})
    if not roster:
        return
    basis = service.assembly_exam_basis(
        class_ids=roster, volume_id=volume, prepared_causes=causes, prepared_projections=projections)
    yield (_PUBLISHED_EXAM_BASIS, json.dumps(roster),
           pickle.dumps(basis, pickle.HIGHEST_PROTOCOL))
    db_path = service.question_bank_db_path
    read_service = QuestionBankReadService(db_path, data_root=service.data_root)
    recommendations = PersonalizedRecommendationModule(db_path=db_path, data_root=service.data_root)
    exam_scope = {"mode": "semester", "session_ids": [], "curriculum_volume_id": volume}
    difficulty_min, difficulty_max, recent_activity_count, purpose = _DEFAULT_ASSEMBLY_SELECTION
    version = _candidate_data_version(db_path, purpose=purpose, recent_activity_count=recent_activity_count)
    validity = _exam_batch_validity(service.grading_db_path, db_path, roster, snapshot=service.cache_identity)
    batch = basis.view(roster)
    batch["class_views"] = {name: basis.view([name]) for name in roster} if len(roster) > 1 else {}
    scopes = [roster, *([name] for name in roster)] if len(roster) > 1 else [roster]
    for classes in scopes:
        view = batch if classes == roster else batch["class_views"][classes[0]]
        originals = _initial_originals(view)
        if not originals:
            continue
        losses = basis.selected_losses(classes)
        view["default_loss_counts"] = exam_loss_counts(originals, losses)
        # The pane still chooses the target. A row is read only for a matching target and rules.
        _, target, source_exam_item = min(
            (_attempted_loss_order(q), key, (q["session_id"], q["question_id"]))
            for key, rows in originals.items() for q in rows)
        scope = {"mode": "class", "class_ids": classes, "use_historical_fallback": False}
        diagnosis = service.read_semester_profile(
            scope=scope, exam_scope=exam_scope, include_unobserved=False, prepared=(profile, mastery))
        target_keys = [target]
        ids = tuple(str(student["student_id"]) for student in diagnosis["students"])
        members = set(ids)
        selected_values = {key: value for key, value in mastery.items()
                           if key[0] in members and key[1] in originals}
        try:
            recent = recommendations.assembly_recent(
                ids, diagnosis=diagnosis, graded_activities=service.graded_activities(ids),
                recent_activity_count=recent_activity_count, purpose=purpose)
        except (ValueError, PersonalizedRecommendationError):
            continue
        if validity is not None:
            try:
                # Match the initial 0–70% handout view. Only class totals
                # belong in the public batch, never loss sets or candidate pools.
                view["default_target_metrics"] = build_draft_pool(
                    recommendations, diagnosis, selected_values, recent[0], originals, losses,
                    volume_id=volume, chapter_id="", progress="", metrics_only=True,
                    rules={"difficulty_max": 5, "purpose": purpose, "recent_activity_count": recent_activity_count,
                           "max_written_questions": 2}).metrics
                del view["default_loss_counts"]
            except (ValueError, PersonalizedRecommendationError):
                # Incomplete teaching progress can still leave usable exam evidence.
                pass
        try:
            result = compute_assistant_candidates(
                diagnosis_service=service, read_service=read_service, recommendations=recommendations,
                class_ids=classes, curriculum_volume_id=volume, target_keys=target_keys,
                source_exam_item=source_exam_item,
                difficulty_min=difficulty_min, difficulty_max=difficulty_max,
                recent_activity_count=recent_activity_count, purpose=purpose, prepared=(diagnosis, selected_values),
                prepared_recent=recent,
            )
        except (ValueError, PersonalizedRecommendationError):
            continue
        key = _candidate_conditions(("publication", revision), (), version, _DEFAULT_ASSEMBLY_SELECTION,
                                    target_keys, source_exam_item)
        view["weaknesses"] = result["weaknesses"]
        yield (_default_candidates_key(classes), json.dumps(key), pickle.dumps(result, pickle.HIGHEST_PROTOCOL))
    if validity is not None:
        yield (_PUBLISHED_EXAM_BATCH, validity, JSONResponse(batch).body)


def _prepared_exam_batch(paths, body):
    roster = sorted(set(body.roster_class_ids))
    if not roster or roster != sorted(set(body.class_ids)) or not getattr(paths, "materialized_mastery", False):
        return None
    validity = _exam_batch_validity(paths.db_path, paths.qb_db_path, roster)
    if validity is None:
        return None
    saved = SemesterMasteryStore(paths.qb_db_path).read_display_response(
        body.curriculum_volume_id, _PUBLISHED_EXAM_BATCH)
    if saved is None or _exam_batch_validity(paths.db_path, paths.qb_db_path, roster) != validity:
        return None
    content, publication, stale, saved_validity = saved
    if saved_validity != validity:
        # A publication still owns its class summary and exam losses when
        # recent practice or the bank changes. Never cross roster boundaries.
        previous_roster, grading, bank, rules = json.loads(saved_validity)
        _, current_grading, current_bank, _ = json.loads(validity)
        if (previous_roster != roster or rules != PROJECTION_RULES or bank[:2] != current_bank[:2]
                or grading[:2] != current_grading[:2]
                or grading[2].partition(";")[0] != current_grading[2].partition(";")[0]):
            return None
    if body.publication is not None and body.publication != publication:
        raise ApiError(409, "assembly_publication_changed", "学情已发布新版本，请刷新考试依据。")
    if saved_validity != validity and not stale:
        # Only the fit count depends on live candidate availability. During
        # publication the UI labels the entire previous snapshot as such.
        batch = _EXAM_BATCH_JSON.validate_json(content)
        for view in (batch, *batch["class_views"].values()):
            metrics = view.pop("default_target_metrics", None)
            if metrics is not None:
                for counts in metrics.values():
                    del counts["max_fit_count"]
                view["default_loss_counts"] = metrics
        batch["publication"] = publication
        return Response(_EXAM_BATCH_JSON.dump_json(batch), media_type="application/json")
    # The commit timestamp is assigned after serialization. Append it without
    # parsing and re-encoding every question for every class on each visit.
    payload = b"".join((memoryview(content)[:-1], b',"publication":', json.dumps(publication).encode(), b"}"))
    return Response(payload, media_type="application/json", headers=_refresh_headers(stale))


@router.post("/assistant/exam-questions")
def read_assistant_exams(body: AssemblyExamQuestionsRequest, paths=Depends(get_path_manager)) -> Response:
    try:
        response = _prepared_exam_batch(paths, body)
        if response is not None:
            return response
        with request_read_context(paths) as context:
            return get_assistant_exam_questions(body, context.diagnosis_service)
    except (OSError, sqlite3.Error, QuestionBankSnapshotError, RequestReadContextCleanupError) as exc:
        raise ApiError(503, "assembly_assistant_unavailable", "考试依据暂时无法读取") from exc


def get_assistant_exam_questions(body: AssemblyExamQuestionsRequest, service: DiagnosisProfileService) -> Any:
    classes = sorted({str(item) for item in body.class_ids})
    if isinstance(service, DiagnosisProfileService):
        roster = sorted(set(body.roster_class_ids)) or classes
        volume = body.curriculum_volume_id
        try:
            if not set(classes).issubset(roster):
                raise ValueError("The selection is outside the loaded roster")
            publication = _assembly_publication(service, volume, body.publication)
            basis = (_read_prepared_assembly(service, volume, _PUBLISHED_EXAM_BASIS, roster)
                     if body.roster_class_ids else None)
            if basis is None:
                basis = _exam_basis(service, roster, volume, publication)
            result = _exam_view_with_counts(basis, classes)
            if body.roster_class_ids:
                result["publication"] = publication[-1] if publication is not None else None
                if roster == classes:
                    result["class_views"] = {name: _exam_view_with_counts(basis, [name])
                                             for name in roster} if len(roster) > 1 else {}
        except ValueError as exc:
            raise ApiError(422, "assembly_assistant_scope_invalid", "请确认班级与教学学期") from exc
        except (OSError, sqlite3.Error, QuestionBankSnapshotError, RequestReadContextCleanupError) as exc:
            raise ApiError(503, "assembly_assistant_unavailable", "考试依据暂时无法读取") from exc
        return JSONResponse(result, headers=_refresh_headers(service.stale_semester_publication))
    try:
        return service.assembly_exam_questions(class_ids=classes, volume_id=body.curriculum_volume_id)
    except ValueError as exc:
        raise ApiError(422, "assembly_assistant_scope_invalid", "请确认班级与教学学期") from exc
    except (OSError, sqlite3.Error, QuestionBankSnapshotError) as exc:
        raise ApiError(503, "assembly_assistant_unavailable", "考试依据暂时无法读取") from exc


def _class_pool(body, service, module, basis, classes, publication, originals, limit):
    if not originals:
        return DraftPool()
    volume = body.curriculum_volume_id
    rules = body.rules.model_dump()
    rules["difficulty_max"] = limit
    scope = {"mode": "class", "class_ids": classes, "use_historical_fallback": False}
    exam_scope = {"mode": "manual" if body.session_ids else "semester",
                  "session_ids": body.session_ids, "curriculum_volume_id": volume}

    def compute():
        profile = service.build_assembly_profiles(scope=scope, exam_scope=exam_scope)
        published = service.published_mastery_for(profile)
        if not body.coverage_only:
            profile = service.with_assembly_draft_steps(profile, originals)
        ids = tuple(str(s["student_id"]) for s in profile["students"])
        recent, _ = module.assembly_recent(
            ids, diagnosis=profile, graded_activities=service.graded_activities(ids),
            recent_activity_count=rules["recent_activity_count"], purpose=rules["purpose"])
        return build_draft_pool(module, profile, published, recent, originals, basis.selected_losses(classes),
                                volume_id=volume, chapter_id=body.chapter_id,
                                progress=body.teaching_progress_chapter_id, rules=rules, metrics_only=body.coverage_only)

    if service.cache_identity is None:
        return compute()
    version = service.tag_profile_cache_key(scope=scope, exam_scope=exam_scope,
                                            publication_week=publication[1] if publication else None)
    key = (str(module.db_path), version, publication, service.assembly_file_state(volume),
           _candidate_data_version(module.db_path, purpose=rules["purpose"],
                                   recent_activity_count=rules["recent_activity_count"]),
           tuple(classes), volume, tuple(body.session_ids), limit, rules["recent_activity_count"], rules["purpose"],
           rules["max_written_questions"] == 0, body.coverage_only,
           body.chapter_id, body.teaching_progress_chapter_id,
           tuple(sorted((k, tuple(q["key"] for q in rows)) for k, rows in originals.items())))
    return _COVERAGE_CACHE.get_or_compute(key, compute)


def _optimized_draft(body, service, module, basis, classes, publication, questions, skipped):
    originals = _originals_by_target(questions)
    basket = list(dict.fromkeys(body.question_ids))
    if not body.coverage_only and body.ordered_target_keys == [] and not basket:
        return [], {"draft_limit": body.draft_limit}
    pool = _class_pool(body, service, module, basis, classes, publication, originals, body.draft_limit)
    result = {"target_metrics": pool.metrics, "draft_limit": body.draft_limit}
    if body.coverage_only:
        if body.preview_changes is not None:
            result["basket_coverage"] = pool.preview(basket, body.preview_changes)
        return [], result
    rules = body.rules.model_dump()
    choices, sources = pool.select(body.ordered_target_keys, basket)
    wanted = set(choices).union(basket)
    rows = module._source_snapshot(question_ids=sorted(wanted), include_relations=False)[0] if wanted else []
    descriptors = {q["question_id"]: q for q in rows}
    # A lower drafting limit must never invalidate a hand-picked question.
    high = [i for i in basket if (descriptors.get(i, {}).get("difficulty") or 0) > body.draft_limit]
    if high:
        global_pool = _class_pool(body, service, module, basis, classes, publication, originals, rules["difficulty_max"])
        choices.update(global_pool.select([], high)[0])
    if not set(basket) <= descriptors.keys() or module.paper_rule_violations(basket, rules, _candidate_cache=descriptors):
        skipped["unavailable"] += 1
        return [], result
    additions, summary = optimize_paper(choices, descriptors, basket, rules, body.mode)
    final = basket + [a["question_id"] for a in additions]
    problems = module.paper_rule_violations(final, rules, _candidate_cache=descriptors)
    if problems:
        for problem in problems:
            skipped[problem["code"]] = skipped.get(problem["code"], 0) + 1
        return [], result
    by_key = {q["key"]: q for q in questions}
    for item in additions:
        item["source"] = by_key[sources[item["question_id"]]]
    result["coverage"] = summary
    if len(final) < rules["question_count"]:
        targets = pool.metrics if body.ordered_target_keys is None else set(body.ordered_target_keys)
        skipped["unavailable"] += sum(not item["max_fit_count"] for k, item in pool.metrics.items() if k in targets)
    return additions, result


@router.post("/assistant/quick-draft")
def quick_draft(
    body: AssemblyQuickDraftRequest,
    diagnosis_service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
    read_service: QuestionBankReadService = Depends(get_question_bank_read_service),
    recommendations: PersonalizedRecommendationModule = Depends(get_request_personalized_recommendation_module),
) -> dict:
    volume = body.curriculum_volume_id
    classes = sorted({str(item) for item in body.class_ids})
    publication = None
    if body.publication is not None or isinstance(diagnosis_service, DiagnosisProfileService):
        publication = _assembly_publication(diagnosis_service, volume, body.publication)
    source_generation = commit_generation(recommendations.db_path)
    basis = None
    if isinstance(diagnosis_service, DiagnosisProfileService):
        if body.coverage_only and body.publication and body.roster_class_ids:
            roster = sorted(set(body.roster_class_ids))
            if set(classes).issubset(roster):
                basis = _read_prepared_assembly(diagnosis_service, volume, _PUBLISHED_EXAM_BASIS, roster)
        if basis is None:
            basis = _exam_basis(diagnosis_service, classes, volume, publication)
        evidence = basis.view(classes)
    else:
        evidence = diagnosis_service.assembly_exam_questions(class_ids=classes, volume_id=volume)
    scored_questions = [q for e in evidence['exams'] if not body.session_ids or e['session_id'] in body.session_ids
                        for q in e['questions'] if q['class_rate'] is not None]
    if body.score_rate_range is None:
        questions = [q for q in scored_questions if body.threshold == 100 or q['class_rate'] < body.threshold / 100]
    else:
        minimum, maximum = (bound / 100 for bound in body.score_rate_range)
        questions = [q for q in scored_questions if minimum <= q['class_rate'] <= maximum]
    if body.sort in {'loss', 'rate'}:
        questions.sort(key=lambda q: (q['class_rate'], q['key']))
    elif body.sort in {'weak', 'priority', 'attempted_loss'}:
        questions.sort(key=_attempted_loss_order)
    skipped = dict.fromkeys(('skill', 'written', 'difficulty', 'similar', 'unavailable'), 0)
    extra = {}
    if basis is not None:
        try:
            additions, extra = _optimized_draft(body, diagnosis_service, recommendations, basis,
                                                classes, publication, questions, skipped)
        except (ValueError, PersonalizedRecommendationError) as exc:
            raise ApiError(422, "assembly_assistant_scope_invalid", "请确认班级与教学学期") from exc
    elif body.coverage_only:
        additions = []
    else:
        additions = _legacy_draft(body, diagnosis_service, read_service, recommendations, questions, skipped)
    if body.publication is not None:
        _assembly_publication(diagnosis_service, volume, body.publication)
    if source_generation != commit_generation(recommendations.db_path):
        raise ApiError(409, 'assembly_source_changed', '题库在起草期间已更新，请重新起草；已有组卷篮保持不变。')
    return {'question_ids': [a['question_id'] for a in additions], 'additions': additions, 'skipped': skipped, **extra}


def _legacy_draft(body, diagnosis_service, read_service, recommendations, questions, skipped):
    """Compatibility for providers that expose aggregate exam rows only."""
    classes, volume, rules = body.class_ids, body.curriculum_volume_id, body.rules.model_dump()
    # The left pane already knows the selected chapters and its exact target
    # order. A missing list denotes an older client, an empty one selects none.
    ordered = dict.fromkeys(body.ordered_target_keys or ())
    pools = {}
    if len(set(body.question_ids)) >= rules["question_count"]:
        questions = []
    for question in questions:
        meta = question.get('skills')
        keys = ([s['key'] for s in meta if s.get('in_volume', True)] if meta is not None
                else list(question.get('skill_keys') or ()))
        if body.ordered_target_keys is not None:
            keys = [k for k in keys if k in ordered]
        if not keys:
            if body.ordered_target_keys is None:
                skipped['unavailable'] += 1
            continue
        try:
            result = compute_assistant_candidates(
                diagnosis_service=diagnosis_service, read_service=read_service,
                recommendations=recommendations, class_ids=classes, session_ids=body.session_ids,
                curriculum_volume_id=volume, expected_publication=body.publication,
                source_exam_item=(question['session_id'], question['question_id']),
                chapter_id=body.chapter_id, teaching_progress_chapter_id=body.teaching_progress_chapter_id,
                target_keys=keys, difficulty_max=body.draft_limit,
                recent_activity_count=body.rules.recent_activity_count, purpose=body.rules.purpose)
        except ValueError:
            skipped['unavailable'] += 1
            continue
        variants = {q['question_id']: q for q in result.get('variants', ())}
        for key in keys:
            pool = pools.setdefault(key, {})
            for rank, head in enumerate(result['candidates']):
                for candidate in [head, *(variants[i] for i in head.get('similar_question_ids', ()) if i in variants)]:
                    if key not in candidate['target_keys']:
                        continue
                    qid = candidate['question_id']
                    priority = (candidate.get('match_tier') or 4, rank, candidate is not head)
                    if qid not in pool or priority < pool[qid][0]:
                        pool[qid] = (priority, question)
    goals = [k for k in ordered if k in pools] if ordered else list(pools)
    return compose_class_paper(recommendations, body.question_ids, rules, goals, pools, skipped)


@router.post("/assistant/addability", response_model=AssemblyAddabilityResponse)
def assistant_addability(
    body: AssemblyAddabilityRequest,
    diagnosis_service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
    recommendations: PersonalizedRecommendationModule = Depends(get_personalized_recommendation_module),
) -> AssemblyAddabilityResponse:
    """Per-candidate add verdicts under the same paper rules PUT /draft enforces."""
    rules = body.rules.model_dump()
    context = {
        'class_ids': body.class_ids,
        'session_ids': body.session_ids,
        'curriculum_volume_id': body.curriculum_volume_id,
    }
    try:
        recent = (diagnosis_service.assembly_recent_question_ids(recommendations, context, rules)
                  if context.get('class_ids') else set())
        base = list(dict.fromkeys(body.order_ids))
        check_ids = [qid for qid in dict.fromkeys(body.candidate_ids) if qid not in base]
        # One snapshot for the whole paper plus every candidate: per-request lazy
        # fetches inside paper_rule_violations would cost one round-trip each.
        cache = {qid: None for qid in [*base, *check_ids]}
        if cache:
            version = _paper_source_version(recommendations)
            descriptors, _, _ = recommendations._source_snapshot(question_ids=list(cache), include_relations=False)
            cache.update((item['question_id'], item) for item in descriptors)
            # Only share usable source material, never the add verdict or pupil history.
            if version == _paper_source_version(recommendations):
                _PAPER_CANDIDATES.put(version, {item['question_id']: item for item in descriptors})
        items = []
        for qid in check_ids:
            violations = recommendations.paper_rule_violations(
                [*base, qid], rules, recent_question_ids=recent, _candidate_cache=cache)
            replace_id = None
            other = next((v for v in violations if v['question_id'] != qid), None)
            if other is not None:
                pos = base.index(other['question_id']) + 1 if other['question_id'] in base else 0
                code = 'paper'
                message = f"试卷第 {pos} 题不符合当前出卷规则（{other['message']}），请先在组卷篮处理再加题。"
            elif violations:
                code = violations[0]['code']
                message = violations[0]['message']
                if {v['code'] for v in violations} & {'skill', 'count'}:
                    replace_id = _addability_replacement(recommendations, cache, base, qid, rules, recent)
            else:
                code, message = None, None
            items.append({'question_id': qid, 'code': code, 'message': message,
                          'replace_question_id': replace_id})
        return AssemblyAddabilityResponse(items=items)
    except ValueError as exc:
        raise ApiError(422, "assembly_practice_rule", str(exc)) from exc


def _addability_replacement(module: PersonalizedRecommendationModule, cache: dict, base: list[int],
                            qid: int, rules: dict, recent) -> int | None:
    """First same-target paper question whose in-place swap keeps every rule."""
    descriptor = cache.get(qid)
    if not descriptor:
        return None
    candidate_keys = _candidate_training_keys(descriptor)
    if not candidate_keys:
        return None
    for existing in base:
        other = cache.get(existing)
        if not other or not candidate_keys & _candidate_training_keys(other):
            continue
        trial = [qid if item == existing else item for item in base]
        if not module.paper_rule_violations(trial, rules, recent_question_ids=recent,
                                            _candidate_cache=cache):
            return existing
    return None


@router.get("/draft", response_model=AssemblyDraftResponse)
def get_assembly_draft(
    service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service),
) -> AssemblyDraftResponse:
    return AssemblyDraftResponse(**_draft_payload(service.load_draft()))


@router.put(
    "/draft",
    response_model=AssemblyDraftResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Assembly draft changed"},
    },
)
def save_assembly_draft(
    body: AssemblyDraftWriteRequest,
    service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service),
    db_path: Path = Depends(get_question_bank_db_path),
    diagnosis_service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
) -> AssemblyDraftResponse:
    previous = service.load_draft()
    if body.expected_revision != previous.revision:
        raise ApiError(409, 'assembly_draft_conflict', 'Assembly draft has changed', {'current_revision':previous.revision})
    violations = []
    if body.check_class_rules:
        violations = _assembly_violations(
            body.draft.model_dump(), db_path, service.data_root, diagnosis_service, reuse_preflight=True)
        if violations and set(body.draft.basket_ids) - set(previous.basket_ids):
            raise ApiError(422, 'assembly_practice_rule', violations[0]['message'])
    try:
        saved = service.save_draft(
            expected_revision=body.expected_revision,
            draft=body.draft.model_dump(),
        )
    except AssemblyDraftConflict as exc:
        raise ApiError(
            409,
            "assembly_draft_conflict",
            "Assembly draft has changed",
            {"current_revision": exc.current_revision},
        ) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "assembly_draft_invalid",
            "Assembly draft is invalid",
        ) from exc
    return AssemblyDraftResponse(**_draft_payload(saved), rule_violations=violations)


@router.post(
    "/export",
    response_model=JobResponse,
    status_code=202,
    responses={
        409: {"model": ErrorResponse, "description": "Assembly draft changed"},
    },
)
def submit_assembly_export(
    body: AssemblyExportSubmitRequest,
    service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service),
    manager: JobManager = Depends(get_job_manager),
    db_path: Path = Depends(get_question_bank_db_path),
    diagnosis_service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
) -> JobResponse:
    draft = service.load_draft()
    if body.draft_revision != draft.revision:
        raise ApiError(
            409,
            "assembly_draft_conflict",
            "Assembly draft has changed",
            {"current_revision": draft.revision},
        )
    if not draft.order_ids:
        raise ApiError(
            422,
            "assembly_draft_empty",
            "Assembly draft has no questions",
        )
    if body.source == "ai" and draft.practice_rules:
        violations = _assembly_violations(draft.to_payload(), db_path, service.data_root, diagnosis_service)
        if violations:
            raise ApiError(422, 'assembly_practice_rule', violations[0]['message'])
    payload: dict[str, object] = {
        "draft_revision": draft.revision,
        "draft": draft.to_payload(),
        "format": body.format,
        "question_count": len(draft.order_ids),
    }
    if body.source is not None:
        payload["source"] = body.source
    try:
        job = manager.submit("assembly_export", payload)
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            404,
            "job_type_not_supported",
            "Job type is not supported",
            {"job_type": "assembly_export"},
        ) from exc
    return _job_response(job)


def _paper_source_version(module: PersonalizedRecommendationModule) -> tuple:
    return (database_generation(module.db_path),
            database_generation(projection_path(module.db_path, module.data_root)),
            module.current_knowledge.release_id)


def _assembly_violations(draft, db_path: Path, data_root: Path, diagnosis_service, *,
                         reuse_preflight: bool = False) -> list[dict]:
    rules = draft.get('practice_rules')
    if not rules or not draft.get('order_ids'):
        return []
    try:
        module = PersonalizedRecommendationModule(db_path=db_path, data_root=data_root)
        context = draft.get('assembly_context') or {}
        recent = diagnosis_service.assembly_recent_question_ids(module, context, rules) if context.get('class_ids') else set()
        # Missing or changed sources are loaded by paper_rule_violations. Export
        # and draft recovery always read their own snapshot.
        cache = _PAPER_CANDIDATES.get_or_compute(_paper_source_version(module), dict) if reuse_preflight else None
        return module.paper_rule_violations(draft['order_ids'], rules, recent_question_ids=recent,
                                            _candidate_cache=cache)
    except ValueError as exc:
        raise ApiError(422, "assembly_practice_rule", str(exc)) from exc


@router.post(
    "/exports/{job_id}/retry",
    response_model=JobResponse,
    status_code=202,
)
def retry_assembly_export(
    job_id: int,
    manager: JobManager = Depends(get_job_manager),
) -> JobResponse:
    source = manager.get(int(job_id))
    if source is None:
        raise ApiError(
            404,
            "job_not_found",
            "Job not found",
            {"job_id": int(job_id)},
        )
    if source.job_type != "assembly_export":
        raise ApiError(
            409,
            "assembly_export_retry_not_available",
            "Assembly export job is not available for retry",
            {"job_id": int(job_id)},
        )
    if source.status not in {"failed", "cancelled"}:
        raise ApiError(
            409,
            "assembly_export_retry_not_available",
            "Assembly export job is not available for retry",
            {"job_id": int(job_id), "status": source.status},
        )
    payload = dict(source.payload)
    payload["retry_of_job_id"] = source.id
    try:
        job = manager.submit("assembly_export", payload)
    except UnsupportedJobTypeError as exc:
        raise ApiError(
            404,
            "job_type_not_supported",
            "Job type is not supported",
            {"job_type": "assembly_export"},
        ) from exc
    return _job_response(job)


@router.get(
    "/questions",
    response_model=AssemblyQuestionListResponse,
    responses={
        503: {
            "model": ErrorResponse,
            "description": "Question bank snapshot is temporarily unavailable",
        }
    },
)
def resolve_assembly_questions(
    question_ids: Annotated[list[int], Query(min_length=1, max_length=500)],
    service: QuestionBankReadService = Depends(get_question_bank_read_service),
) -> AssemblyQuestionListResponse:
    ordered_ids: list[int] = []
    for question_id in question_ids:
        if question_id <= 0:
            raise ApiError(
                422,
                "assembly_question_ids_invalid",
                "Question IDs must be positive integers",
            )
        if question_id not in ordered_ids:
            ordered_ids.append(question_id)
    try:
        rows = service.get_questions(ordered_ids, include_analysis=False, for_assembly=True)
    except QuestionBankSnapshotError as exc:
        raise ApiError(
            503,
            "question_bank_snapshot_unavailable",
            "Question bank is temporarily unavailable",
        ) from exc
    found = {int(row["id"]) for row in rows}
    from question_bank.services.question_projection import candidate_question_ids, exam_reference_assessments
    from question_bank.services.question_read_service import _read_connection
    with _read_connection(service.db_path) as conn:
        try:
            selected = candidate_question_ids(conn, service.db_path, service.data_root,
                knowledge_keys=(), config=None, resolver=service.current_knowledge, question_ids=ordered_ids)
            skills = {}
            for qid, _, keys, _ in selected:
                targets = training_keys(keys, service.current_knowledge)
                skills[qid] = [key for key in keys if key in targets]
        except (ValueError, PersonalizedRecommendationError):
            skills = {}
        assessments = exam_reference_assessments(
            conn, service.db_path, service.data_root, [int(row["id"]) for row in rows])
    items = [
        {
            "id": row["id"],
            "exam_reference": assessments.get(int(row["id"])),
            "skill_keys": skills.get(row['id'], []),
            "revision": row["revision"],
            "question_number": row["question_number"],
            "question_type": row["question_type"],
            "question_text": row["question_text"],
            "answer_text": row["answer_text"],
            "difficulty": row["difficulty"],
            "paper_title": row["paper_title"],
            "tags": row["tags"],
            "asset_urls": row["asset_urls"],
            "rich_content": row["rich_content"],
            "score_value": row["score_value"],
        }
        for row in rows
    ]
    return AssemblyQuestionListResponse(
        items=items,
        missing_question_ids=[
            question_id for question_id in ordered_ids if question_id not in found
        ],
    )


@router.get("/records", response_model=AssemblyRecordListResponse)
def list_assembly_records(
    limit: Annotated[int, Query(ge=1, le=100)] = 100,
    service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service),
) -> AssemblyRecordListResponse:
    records = service.list_records(limit=limit)
    return AssemblyRecordListResponse(
        items=[_record_response(record) for record in records],
        total=len(records),
    )


@router.delete(
    "/records/{record_id}",
    response_model=AssemblyRecordDeleteResponse,
)
def delete_assembly_record(
    record_id: str,
    service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service),
) -> AssemblyRecordDeleteResponse:
    deleted = service.delete_record(record_id)
    if not deleted:
        raise ApiError(
            404,
            "assembly_record_not_found",
            "Assembly record not found",
            {"record_id": record_id},
        )
    return AssemblyRecordDeleteResponse(record_id=record_id, deleted=True)


@router.post(
    "/records/{record_id}/restore",
    response_model=AssemblyDraftResponse,
    responses={
        409: {"model": ErrorResponse, "description": "Assembly draft changed"},
    },
)
def restore_assembly_record(
    record_id: str,
    body: AssemblyRecordRestoreRequest,
    service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service),
) -> AssemblyDraftResponse:
    record = service.get_record(record_id)
    if record is None:
        raise ApiError(
            404,
            "assembly_record_not_found",
            "Assembly record not found",
            {"record_id": record_id},
        )
    try:
        restored = service.save_draft(
            expected_revision=body.expected_revision,
            draft={
                "basket_ids": list(record.question_ids),
                "order_ids": list(record.order_ids),
                "sections": [section.to_payload() for section in record.sections],
                "title": record.title,
                "header_text": "",
                "include_answer": record.include_answer,
                "layout_mode": "sections" if record.sections else "sequential",
                "preview_mode": "teacher",
            },
        )
    except AssemblyDraftConflict as exc:
        raise ApiError(
            409,
            "assembly_draft_conflict",
            "Assembly draft has changed",
            {"current_revision": exc.current_revision},
        ) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "assembly_record_restore_invalid",
            "Assembly record cannot be restored",
            {"record_id": record_id},
        ) from exc
    return AssemblyDraftResponse(**_draft_payload(restored))


@router.get("/records/{record_id}/download", response_class=FileResponse)
def download_assembly_record(
    record_id: str,
    service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service),
) -> FileResponse:
    try:
        resolved = service.resolve_record_file(record_id)
    except AssemblyRecordFileExpired as exc:
        raise ApiError(
            410,
            "assembly_record_file_expired",
            "Assembly export file is no longer available",
            {"record_id": record_id},
            headers=NO_STORE_HEADERS,
        ) from exc
    except AssemblyRecordFileForbidden as exc:
        raise ApiError(
            403,
            "assembly_record_file_forbidden",
            "Assembly export file is outside the allowed storage boundary",
            {"record_id": record_id},
            headers=NO_STORE_HEADERS,
        ) from exc
    except AssemblyRecordFileTypeError as exc:
        raise ApiError(
            415,
            "assembly_record_file_type_not_supported",
            "Assembly export file type is not supported",
            {"record_id": record_id},
            headers=NO_STORE_HEADERS,
        ) from exc
    return FileResponse(
        resolved.path,
        filename=resolved.path.name,
        media_type=resolved.media_type,
        headers=NO_STORE_HEADERS,
    )


def _draft_payload(draft: AssemblyDraft) -> dict[str, object]:
    payload = draft.to_payload()
    payload.pop("schema_version", None)
    return {**payload, "revision": draft.revision}


def _record_response(record: AssemblyRecord) -> AssemblyRecordResponse:
    return AssemblyRecordResponse(
        **record.to_public_payload(),
        download_url=f"/api/question-assembly/records/{record.id}/download",
    )


_print_sets = {
    "student": ("student",), "teacher": ("teacher",), "sheet": ("sheet",),
    "exam": ("student", "sheet"), "pair": ("student", "teacher"),
    "all": ("student", "teacher", "sheet"),
}


@router.get("/print/{action}")
def print_assembly(
    action: str,
    revision: str,
    edition: str,
    output_format: Annotated[Literal["docx", "pdf"], Query(alias="format")] = "docx",
    offset: int = Query(default=0, ge=0),
    service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service),
    db_path: Path = Depends(get_question_bank_db_path),
) -> Response:
    import io
    import zipfile

    from backend.api.schemas.assembly import PaperPrintLayout

    draft = service.load_draft()
    if draft.revision != revision:
        raise ApiError(409, "assembly_draft_conflict", "草稿已更新，请重新加载。")
    versions = _print_sets.get(edition)
    if not versions or action not in ("preview", "download") or (action == "preview" and len(versions) != 1):
        raise ApiError(422, "assembly_print_invalid", "请选择导出版本。")
    # Older clients may request format=docx for previews. Only downloads select a format.
    if action == "preview":
        output_format = "pdf"
    if not draft.order_ids:
        raise ApiError(422, "assembly_draft_empty", "请先加入题目。")
    spec = PaperPrintLayout.model_validate(draft.print_layout or {}).model_dump()
    if "sheet" in versions and not spec["answer_sheet"]:
        raise ApiError(422, "assembly_sheet_disabled", "本卷未启用答题卡，可在卷头设置中开启。")
    read = QuestionBankReadService(db_path, data_root=service.data_root)
    questions = read.get_questions_for_export(draft.order_ids)
    if len(questions) != len(draft.order_ids):
        raise ApiError(422, "assembly_print_missing", "部分题目已不可用，请从试卷中移除。")
    for question in questions:
        if action == "preview" and edition != "sheet":
            question["_print_figures"] = []
    if "teacher" in versions and spec["knowledge"]:
        tags = {row["id"]: row["tags"] for row in read.get_questions(
            draft.order_ids, include_analysis=False, for_assembly=True)}
        for question in questions:
            question["knowledge"] = "、".join(t["tag_value"] for t in tags.get(question["id"], [])
                                              if t["tag_type"] == "knowledge_point")

    headers = {"Cache-Control": "private, no-store"}
    files = {}

    def check_current():
        if service.load_draft().revision != revision:
            raise ApiError(409, "assembly_draft_conflict", "草稿已更新，请重新加载。")

    try:
        if output_format == "docx":
            from question_bank.exporters.print_word import compose_word

            for version in versions:
                files[version] = compose_word(draft, spec, questions, service.data_root, version)
            check_current()
        else:
            from question_bank.exporters.print_paper import compose_print

            for version in versions:
                check_current()
                data, regions = compose_print(draft, spec, questions, service.data_root, version)
                if action == "preview":
                    with _print_lock:
                        check_current()
                        return _preview_response(data, regions, offset, headers, questions)
                files[version] = data
    except ApiError:
        raise
    except Exception:
        label = "Word" if output_format == "docx" else "PDF"
        raise ApiError(422, "assembly_print_failed", f"{label} 排版失败，请检查配图、公式和表格。") from None
    if len(files) == 1:
        headers["Content-Disposition"] = f'attachment; filename="{edition}.{output_format}"'
        mime = ("application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                if output_format == "docx" else "application/pdf")
        return Response(files[edition], media_type=mime, headers=headers)
    output = io.BytesIO()
    names = {"student": "学生卷", "teacher": "教师卷", "sheet": "答题卡"}
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for version, data in files.items():
            archive.writestr(names[version] + "." + output_format, data)
    headers["Content-Disposition"] = 'attachment; filename="papers.zip"'
    return Response(output.getvalue(), media_type="application/zip", headers=headers)


def _preview_response(data, regions, offset, headers, questions):
    import base64
    import fitz
    from question_bank.exporters.print_figures import figure_regions

    pages = []
    expected = {q["id"]: list(q["_print_figures"]) for q in questions if q.get("_print_figures")}
    with fitz.open(stream=data, filetype="pdf") as pdf:
        for index in range(offset, min(offset + 6, len(pdf))):
            page = pdf[index]
            zoom = min(2, 1750 / max(page.rect.width, page.rect.height))
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
            image = base64.b64encode(pix.tobytes("png")).decode("ascii")
            pages.append({"image": "data:image/png;base64," + image,
                          "figures": figure_regions(page, regions[index], expected),
                          "regions": regions[index], "width": page.rect.width})
    return JSONResponse({"pages": pages, "total": len(regions)}, headers=headers)


def _paper_copy_list(copies):
    return [{"id": key, "title": item.get("title") or "数学试卷", "count": len(item["order_ids"]),
             "revision": item["revision"]} for key, item in reversed(copies.items())]


@router.get("/paper-copies")
def list_paper_copies(service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service)):
    return _paper_copy_list(service.paper_copies())


@router.post("/paper-copies")
def copy_assembly_paper(revision: str, service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service)):
    try:
        return _paper_copy_list(service.paper_copies(save_revision=revision))
    except AssemblyDraftConflict:
        raise ApiError(409, "assembly_draft_conflict", "当前试卷已在另一窗口修改。") from None


@router.get("/paper-copies/{copy_id}", response_model=AssemblyDraftResponse)
def read_paper_copy(copy_id: str, service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service)):
    item = service.paper_copies().get(copy_id)
    if not item:
        raise ApiError(404, "assembly_copy_missing", "试卷副本已删除。")
    return AssemblyDraftResponse(**_draft_payload(service.normalize_draft(item)))


@router.delete("/paper-copies/{copy_id}")
def remove_paper_copy(copy_id: str, service: AssemblyWorkspaceService = Depends(get_assembly_workspace_service)):
    return _paper_copy_list(service.paper_copies(remove=copy_id))
