from __future__ import annotations

import json
import pickle
import re
import sqlite3
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from fastapi.responses import FileResponse, JSONResponse

from backend.api.app import ApiError, ErrorResponse
from backend.api.read_connections import RequestReadContextCleanupError
from backend.api.dependencies import (
    get_assembly_workspace_service,
    get_job_manager,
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
from backend.api.schemas.training import RecommendationRulesRequest
from backend.jobs.manager import JobManager, UnsupportedJobTypeError
from integration.data_generation import commit_generation, data_version_token
from integration.diagnosis_profile_service import DiagnosisProfileService
from integration.result_cache import ResultCache, get_or_compute_versioned
from integration.semester_mastery_store import publication_identity
from question_bank.question_types import training_keys
from question_bank.recommendation.personalized import PersonalizedRecommendationModule, PersonalizedRecommendationError, _candidate_training_keys
from question_bank.services.assembly_assistant import shortlist_candidates
from question_bank.services.assembly_workspace_service import (
    AssemblyDraft,
    AssemblyDraftConflict,
    AssemblyRecord,
    AssemblyRecordFileExpired,
    AssemblyRecordFileForbidden,
    AssemblyRecordFileTypeError,
    AssemblyWorkspaceService,
)
from question_bank.services.question_projection import PROJECTION_RULES
from question_bank.services.question_read_service import (
    QuestionBankReadService,
    QuestionBankSnapshotError,
)

router = APIRouter(prefix="/api/question-assembly", tags=["question-assembly"])
NO_STORE_HEADERS = {"Cache-Control": "no-store"}
_LEADING_SCORE = re.compile(r"^[（(]\s*(\d+)\s*分\s*[）)]")
# Whole-result cache for the diagnosis, recent originals and selection rules.
_ASSISTANT_CACHE = ResultCache(limit=16)
_EXAM_QUESTIONS_CACHE = ResultCache(limit=8, max_bytes=32 * 1024 * 1024)
_PUBLISHED_EXAM_BASIS = "assembly-exam-basis-v2"
_PUBLISHED_DEFAULT_CANDIDATES = "assembly-default-candidates-v3"
_DEFAULT_ASSEMBLY_SELECTION = (1, 8, 3, "handout")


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
        (str(service.data_root), service.materialized_mastery, volume, tuple(classes)),
        source,
        lambda: (service.assembly_exam_basis(class_ids=classes, volume_id=volume),
                 service.stale_semester_publication),
    )
    if stale:
        service.stale_semester_publication = True
    return basis


def _candidate_data_version(db_path, *, purpose, recent_activity_count):
    domains = ("materials", "training_records")
    if purpose == "training" and recent_activity_count:
        # Recent practices use completed marking as well as published evidence.
        # Handouts only exclude graded exams, independent of export metadata.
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
    difficulty_min: float = 1,
    difficulty_max: float = 8,
    exclude_exam_originals: bool = True,
    exclude_recent: bool = True,
    recent_activity_count: int = 3, purpose: str = "training",
    prepared: tuple | None = None,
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
        if prepared is None:
            build = getattr(diagnosis_service, "build_assembly_profiles", diagnosis_service.build_profiles)
            diagnosis = build(scope=scope, exam_scope=exam_scope)
            published = getattr(diagnosis_service, "published_mastery_for", None)
            mastery = published(diagnosis) if callable(published) else None
        else:
            diagnosis, mastery = prepared
        if source_exam_item is not None and isinstance(diagnosis_service, DiagnosisProfileService):
            diagnosis = diagnosis_service.with_assembly_exam_steps(diagnosis, source_exam_item)
        graded_activities = diagnosis_service.graded_activities(
            [str(item["student_id"]) for item in diagnosis.get("students", [])]
        )
        return shortlist_candidates(
            diagnosis=diagnosis, read_service=read_service,
            published_mastery=mastery,
            volume_id=curriculum_volume_id, chapter_id=chapter_id,
            teaching_progress_chapter_id=teaching_progress_chapter_id,
            target_keys=target_keys, question_type=question_type,
            source_exam_item=source_exam_item,
            difficulty_min=difficulty_min, difficulty_max=difficulty_max,
            # Shared evaluation already excludes the same recent-original union.
            excluded_question_ids=set(),
            recommendations=recommendations,
            graded_activities=graded_activities,
            recent_activity_count=recent_activity_count, purpose=purpose,
        )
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
    conditions = _candidate_conditions(diagnosis_key, uploaded, data_version, selection, target_keys, source_exam_item)
    if (isinstance(diagnosis_service, DiagnosisProfileService)
            and not (session_ids or chapter_id or teaching_progress_chapter_id or question_type)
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
            "assistant-shortlist",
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
    scopes = [roster, *([name] for name in roster)] if len(roster) > 1 else [roster]
    for classes in scopes:
        # The pane still chooses the target. A row is read only for a matching target and rules.
        first = min(((_attempted_loss_order(question), skill["key"], question["session_id"], question["question_id"])
                     for exam in basis.view(classes)["exams"] for question in exam["questions"]
                     if question["class_rate"] <= 0.7
                     for skill in question["skills"] if skill["in_volume"]), default=None)
        if first is None:
            continue
        scope = {"mode": "class", "class_ids": classes, "use_historical_fallback": False}
        diagnosis = service.read_semester_profile(
            scope=scope, exam_scope=exam_scope, include_unobserved=False, prepared=(profile, mastery))
        target_keys = [first[1]]
        source_exam_item = (first[2], first[3])
        members = {str(student["student_id"]) for student in diagnosis["students"]}
        selected_values = {key: value for key, value in mastery.items()
                           if key[0] in members and key[1] == first[1]}
        try:
            result = compute_assistant_candidates(
                diagnosis_service=service, read_service=read_service, recommendations=recommendations,
                class_ids=classes, curriculum_volume_id=volume, target_keys=target_keys,
                source_exam_item=source_exam_item,
                difficulty_min=difficulty_min, difficulty_max=difficulty_max,
                recent_activity_count=recent_activity_count, purpose=purpose, prepared=(diagnosis, selected_values),
            )
        except (ValueError, PersonalizedRecommendationError):
            continue
        key = _candidate_conditions(("publication", revision), (), version, _DEFAULT_ASSEMBLY_SELECTION,
                                    target_keys, source_exam_item)
        yield (_default_candidates_key(classes), json.dumps(key), pickle.dumps(result, pickle.HIGHEST_PROTOCOL))


@router.post("/assistant/exam-questions")
def get_assistant_exam_questions(
    body: AssemblyExamQuestionsRequest,
    service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
) -> Any:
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
            result = basis.view(classes)
            if body.roster_class_ids:
                result["publication"] = publication[-1] if publication is not None else None
                if roster == classes:
                    result["class_views"] = {name: basis.view([name]) for name in roster} if len(roster) > 1 else {}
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


@router.post("/assistant/quick-draft")
def quick_draft(
    body: AssemblyQuickDraftRequest,
    diagnosis_service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
    read_service: QuestionBankReadService = Depends(get_question_bank_read_service),
    recommendations: PersonalizedRecommendationModule = Depends(get_request_personalized_recommendation_module),
) -> dict:
    rules = body.rules.model_dump()
    volume = body.curriculum_volume_id
    classes = sorted({str(item) for item in body.class_ids})
    if body.publication is not None or isinstance(diagnosis_service, DiagnosisProfileService):
        publication = _assembly_publication(diagnosis_service, volume, body.publication)
    source_generation = commit_generation(recommendations.db_path)
    if isinstance(diagnosis_service, DiagnosisProfileService):
        evidence = _exam_basis(diagnosis_service, classes, volume, publication).view(classes)
    else:
        evidence = diagnosis_service.assembly_exam_questions(class_ids=classes, volume_id=volume)
    scored_questions = [q for e in evidence['exams'] if not body.session_ids or e['session_id'] in body.session_ids
                        for q in e['questions'] if q['class_rate'] is not None]
    if body.score_rate_range is None:
        questions = [q for q in scored_questions if body.threshold == 100 or q['class_rate'] < body.threshold / 100]
    else:
        minimum, maximum = (bound / 100 for bound in body.score_rate_range)
        questions = [q for q in scored_questions if minimum <= q['class_rate'] <= maximum]
    if body.sort == 'attempted_loss':
        questions.sort(key=_attempted_loss_order)
    elif body.sort == 'loss':
        questions.sort(key=lambda q: (q['class_rate'], q['key']))
    selected = list(dict.fromkeys(body.question_ids))
    descriptors, _, _ = recommendations._source_snapshot(question_ids=selected) if selected else ([], [], '')
    candidate_cache = {qid: None for qid in selected}
    candidate_cache.update((item['question_id'], item) for item in descriptors)
    covered = {key for q in descriptors for key in _candidate_training_keys(q)}
    additions, skipped = [], {k: 0 for k in ('skill', 'written', 'difficulty', 'similar', 'unavailable')}
    pools = {}
    for question in questions:
        if len(selected) >= body.rules.question_count:
            break
        meta = question.get('skills')
        # Only skills anchored in this volume are valid shortlist targets;
        # entries without per-skill volume info keep the previous behaviour.
        keys = (tuple(s['key'] for s in meta if s.get('in_volume', True)) if meta is not None
                else tuple(question.get('skill_keys') or ()))
        if not keys:
            skipped['unavailable'] += 1
            continue
        if set(keys) & covered:
            skipped['skill'] += 1
            continue
        if keys not in pools:
            try:
                pools[keys] = compute_assistant_candidates(diagnosis_service=diagnosis_service, read_service=read_service,
                    recommendations=recommendations, class_ids=body.class_ids, session_ids=body.session_ids,
                    curriculum_volume_id=body.curriculum_volume_id, target_keys=list(keys), difficulty_max=10,
                    recent_activity_count=body.rules.recent_activity_count, purpose=body.rules.purpose)['candidates']
            except ValueError:
                pools[keys] = []
        rejected = set()
        for candidate in pools[keys]:
            qid = candidate['question_id']
            if qid in selected:
                continue
            violations = recommendations.paper_rule_violations([*selected, qid], rules, _candidate_cache=candidate_cache)
            if violations:
                rejected.update(v['code'] for v in violations)
                continue
            selected.append(qid)
            descriptor = candidate_cache[qid]
            covered.update(k for k in descriptor['stable_keys'] if k in _candidate_training_keys(descriptor))
            additions.append({'question_id': qid, 'source': question})
            break
        else:
            for code in rejected or {'unavailable'}:
                skipped[code if code in skipped else 'unavailable'] += 1
    if source_generation != commit_generation(recommendations.db_path):
        raise ApiError(409, 'assembly_source_changed', '题库在起草期间已更新，请重新起草；已有试卷篮保持不变。')
    return {'question_ids': [a['question_id'] for a in additions], 'additions': additions, 'skipped': skipped}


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
            descriptors, _, _ = recommendations._source_snapshot(question_ids=list(cache))
            cache.update((item['question_id'], item) for item in descriptors)
        items = []
        for qid in check_ids:
            violations = recommendations.paper_rule_violations(
                [*base, qid], rules, recent_question_ids=recent, _candidate_cache=cache)
            replace_id = None
            other = next((v for v in violations if v['question_id'] != qid), None)
            if other is not None:
                pos = base.index(other['question_id']) + 1 if other['question_id'] in base else 0
                code = 'paper'
                message = f"试卷第 {pos} 题不符合当前出卷规则（{other['message']}），请先在试卷篮处理再加题。"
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
    db_path: Path = Depends(get_question_bank_db_path),
    diagnosis_service: DiagnosisProfileService = Depends(get_request_diagnosis_profile_service),
) -> AssemblyDraftResponse:
    draft = service.load_draft()
    violations = _assembly_violations(draft.to_payload(), db_path, service.data_root, diagnosis_service)
    return AssemblyDraftResponse(**_draft_payload(draft), rule_violations=violations)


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
    if previous.practice_rules and body.draft.basket_ids and not body.draft.practice_rules:
        body.draft.practice_rules = RecommendationRulesRequest.model_validate(previous.practice_rules)
    rules = body.draft.practice_rules.model_dump() if hasattr(body.draft.practice_rules, 'model_dump') else body.draft.practice_rules
    # Changing limits or removing questions must remain possible on an invalid paper.
    violations = _assembly_violations({**body.draft.model_dump(), 'practice_rules': rules}, db_path, service.data_root, diagnosis_service)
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
    if draft.practice_rules:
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


def _assembly_violations(draft, db_path: Path, data_root: Path, diagnosis_service) -> list[dict]:
    rules = draft.get('practice_rules')
    if not rules or not draft.get('order_ids'):
        return []
    try:
        module = PersonalizedRecommendationModule(db_path=db_path, data_root=data_root)
        context = draft.get('assembly_context') or {}
        recent = diagnosis_service.assembly_recent_question_ids(module, context, rules) if context.get('class_ids') else set()
        return module.paper_rule_violations(draft['order_ids'], rules, recent_question_ids=recent)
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
        rows = service.get_questions(ordered_ids, include_analysis=False, display_tags=True)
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
            "score_value": _score_value(row["question_text"]),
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


def _score_value(question_text: object) -> int | None:
    match = _LEADING_SCORE.match(str(question_text or "").strip())
    return int(match.group(1)) if match else None
