from __future__ import annotations

import json
import math
from datetime import UTC, datetime
import pickle
import sqlite3
import threading
from collections import Counter, OrderedDict, defaultdict
from collections.abc import Iterable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypedDict

from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories
from backend.repositories.grading_database import open_grading_repositories
from backend.repositories.results import RubricUnreadableError
from integration.data_generation import (
    commit_generation,
    database_change_stamp,
    data_version_token,
    data_versions,
)
from integration.evidence_scope import EvidenceScopeResolver
from integration.persistent_entries import persistent_entry_store
from integration.question_tag_projection_service import (
    ProjectedQuestionTags,
    QuestionTagProjection,
    QuestionTagProjectionService,
)
from question_bank.current_knowledge import (
    CurrentKnowledgeResolver,
    CurrentKnowledgeUnavailable,
)
from question_bank.mastery.current import (
    CurrentMastery,
    CurrentMasteryCalculator,
    CURRENT_MASTERY_PARAMETERS,
    aggregate_current_mastery,
)
from question_bank.question_types import (
    chapter_target_kind, chapter_target_kinds, is_training_target, is_type_key, target_kind_for_key,
)
from question_bank.services.assembly_peer import ItemLoss, compare_exams
from question_bank.services.stem_printing import clean_stem_text

GENERIC_ERROR_REASONS = {
    "未作答",
    "未选择正确答案",
    "答案不等价",
    "答案不正确",
}

_TAG_PROFILE_CACHE_LOCK = threading.RLock()
_TAG_PROFILE_CACHE_LIMIT = 12
_SESSION_ERROR_MAX_ENTRIES = 64
_SESSION_ERROR_MAX_BYTES = 256 * 1024 * 1024
# Cached payloads are stored as pickle bytes: rebuilding a hit with
# pickle.loads is far cheaper than deepcopy on large profiles, and bytes are
# inherently isolated from caller mutation in both directions.
_TAG_PROFILE_CACHE: dict[
    tuple[str, ...],
    tuple[bytes, bytes],
] = {}


class _ProfileFlight:
    """Single-flight slot for an in-progress profile computation."""

    __slots__ = ("event", "error")

    def __init__(self) -> None:
        self.event = threading.Event()
        self.error: BaseException | None = None


_TAG_PROFILE_FLIGHTS: dict[tuple[str, ...], _ProfileFlight] = {}


def _claim_or_wait_tag_profile(
    cache_key: tuple[str, ...],
) -> tuple[bytes, bytes] | None:
    """Return the cached entry, or None when this caller owns the compute.

    Concurrent callers for the same key wait on the in-progress flight
    instead of duplicating the computation.
    """

    while True:
        with _TAG_PROFILE_CACHE_LOCK:
            cached = _TAG_PROFILE_CACHE.get(cache_key)
            if cached is not None:
                return cached
            flight = _TAG_PROFILE_FLIGHTS.get(cache_key)
            if flight is None:
                flight = _ProfileFlight()
                _TAG_PROFILE_FLIGHTS[cache_key] = flight
                return None
        flight.event.wait()
        if flight.error is not None:
            raise flight.error


def _release_tag_profile_flight(
    cache_key: tuple[str, ...],
    error: BaseException | None = None,
) -> None:
    with _TAG_PROFILE_CACHE_LOCK:
        flight = _TAG_PROFILE_FLIGHTS.pop(cache_key, None)
        if flight is not None:
            flight.error = error
            flight.event.set()


def _normalized_profile_scope(
    scope: Mapping[str, Any],
    exam_scope: Mapping[str, Any],
) -> Mapping[str, Any]:
    normalized = dict(scope)
    classes = _text_list(scope.get("class_ids"))
    legacy_class = str(scope.get("class_id") or scope.get("class_name") or "").strip()
    if not classes and legacy_class:
        classes = [legacy_class]
    if classes:
        normalized["class_ids"] = classes
        normalized.pop("class_id", None)
        normalized.pop("class_name", None)
    if exam_scope.get("mode") == "semester":
        normalized["use_historical_fallback"] = False
    return normalized


class DiagnosisSnapshot(TypedDict, total=False):
    """Teacher-visible diagnosis snapshot returned by build_profiles/build_tag_profiles."""

    scope: dict[str, Any]
    exam_scope: dict[str, Any]
    students: list[dict[str, Any]]
    group_weak_points: list[dict[str, Any]]
    knowledge_catalog: list[dict[str, Any]]
    knowledge_associations: list[dict[str, Any]]
    coverage: dict[str, Any]
    confirmed_concept_ids: list[Any]
    suggested_terms: list[Any]
    unmapped_terms: list[Any]
    warnings: list[str]
    diagnosis_identity: str


_ASSEMBLY_CAUSES = ("概念理解", "计算与化简", "审题与条件", "方法与思路", "过程与依据", "书写与规范", "未作答")
_ASSEMBLY_REASONS = ("review", "carry_forward", "positive_only", "missing")


@dataclass(frozen=True)
class _AssemblyClassQuestion:
    count: int
    rate_sum: float
    full_score: float
    lost: int
    classified: int
    causes: Counter[str]
    reasons: Counter[str]
    attempted_losses: int = 0


@dataclass(frozen=True)
class _AssemblyExam:
    fields: dict[str, Any]
    participants: Counter[str]
    totals: list[tuple[str, float]]
    questions: list[tuple[dict[str, Any], str, dict[str, _AssemblyClassQuestion]]]


@dataclass(frozen=True)
class AssemblyExamBasis:
    roster_counts: Counter[str]
    target_kinds: dict[str, Any]
    exams: list[_AssemblyExam]
    # Private to the service. Only aggregate counts leave view().
    losses: dict[tuple[int, str], ItemLoss] = field(default_factory=dict, repr=False)
    members: dict[str, frozenset[str]] = field(default_factory=dict, repr=False)

    def selected_losses(self, classes):
        # Older pickled snapshots predate peer evidence.
        members = getattr(self, "members", {})
        roster = frozenset().union(*(members.get(c, ()) for c in classes))
        return {key: loss.selected(roster) for key, loss in getattr(self, "losses", {}).items()}

    def view(self, class_ids: Iterable[str]) -> dict[str, Any]:
        classes = sorted(set(class_ids))
        losses = self.selected_losses(classes)
        exams = []
        for exam in self.exams:
            present = [name for name in classes if exam.participants[name]]
            if not present:
                continue
            count = sum(exam.participants[name] for name in present)
            present_names = set(present)
            questions = []
            for fields, status, by_class in exam.questions:
                included = [(name, by_class[name]) for name in present if name in by_class]
                if not included:
                    continue
                rates = []
                students = lost = classified = attempted_losses = 0
                rate_sum = 0.0
                causes: Counter[str] = Counter()
                reasons: Counter[str] = Counter()
                for name, part in included:
                    students += part.count
                    lost += part.lost
                    classified += part.classified
                    attempted_losses += part.attempted_losses
                    rate_sum += part.rate_sum
                    causes.update(part.causes)
                    reasons.update(part.reasons)
                    rates.append({"class_id": name, "student_count": part.count,
                                  "class_rate": round(part.rate_sum / part.count, 4)})
                loss = losses.get((fields["session_id"], fields["question_id"]), ItemLoss())
                questions.append({**fields, "student_count": students,
                    "avoidable_loss_count": len(loss.avoidable),
                    "low_confidence_count": len(loss.low_confidence),
                    "attempted_loss_student_count": attempted_losses,
                    "full_score": max(part.full_score for _, part in included),
                    "class_rate": round(rate_sum / students, 4), "class_rates": rates,
                    "cause_category_counts": None if lost and not classified else [
                        {"category": category, "count": causes[category]} for category in _ASSEMBLY_CAUSES],
                    "cause_unclassified_count": lost - classified,
                    "cause_availability": {"status": status, "unclassified_by_reason": [
                        {"reason": reason, "count": reasons[reason]} for reason in _ASSEMBLY_REASONS
                        if reasons[reason]]}})
            exams.append({**exam.fields, "class_ids": present, "student_count": count,
                          "average_score": round(sum(score for name, score in exam.totals
                                                      if name in present_names) / count, 2),
                          "questions": questions})
        return {**self.target_kinds, "student_count": sum(self.roster_counts[name] for name in classes),
                "exams": exams}


class DiagnosisProfileService:
    def __init__(
        self,
        grading_db_path: str | Path,
        question_bank_db_path: str | Path,
        *,
        grading_db: GradingRepositoryAccess | None = None,
        question_bank_connection: sqlite3.Connection | None = None,
        cache_identity: tuple[str, ...] | None = None,
        data_root: Path | None = None,
        materialized_mastery: bool = False,
    ) -> None:
        self.grading_db_path = Path(grading_db_path)
        self.db = (
            as_grading_repositories(grading_db)
            if grading_db is not None
            else open_grading_repositories(Path(grading_db_path))
        )
        self.question_bank_db_path = Path(question_bank_db_path)
        self.question_bank_connection = question_bank_connection
        self.data_root = Path(data_root) if data_root is not None else self.question_bank_db_path.parent.parent
        self.cache_identity = cache_identity
        self.materialized_mastery = materialized_mastery
        self.stale_semester_publication = False
        self.latest_aggregated_mastery: dict[str, Any] = {}
        self.published_mastery = None

    def build_profiles(
        self,
        *,
        scope: Mapping[str, Any],
        exam_scope: Mapping[str, Any],
        include_practice_steps: bool = False,
    ) -> DiagnosisSnapshot:
        result = self.build_tag_profiles(scope=scope, exam_scope=exam_scope)
        volume = exam_scope.get("curriculum_volume_id")
        if volume and exam_scope.get("mode") == "semester" and "_exam_standing_tiers" not in result:
            # Older publications already store the standing in each pupil's overview.
            ids = [s["student_id"] for s in result["students"]]
            saved = self._read_semester_publication(lambda store, revision: store.read_profile(
                volume, revision, lambda header: ids, view_kind="overview", include_mastery=False,
                include_unobserved=False, allow_stale=self.materialized_mastery), volume_id=volume)
            if saved:
                result["_exam_standing_tiers"] = {s["student_id"]: (s.get("standing", {}).get("semester") or {}).get("tier")
                                                 for s in saved[0]["students"]}
        if include_practice_steps and result.get("students"):
            from integration.practice_steps import key_step_type_evidence, personal_exam_steps
            ids = [str(p["student_id"]) for p in result["students"]]
            evidence = (self._read_semester_publication(
                lambda store, revision: store.read_key_step_evidence(volume, revision, lambda _: ids),
                volume_id=volume) if volume and exam_scope.get("mode") == "semester" else None)
            if evidence is None:
                evidence = key_step_type_evidence(self, result, include_chains=False)
            metadata = result.get("_exam_source_metadata") or {}
            bank_ids = {ref["bank_question_id"] for p in result["students"] for point in p.get("weak_points", ())
                        for ref in point.get("source_question_refs", ()) if ref.get("bank_question_id")}
            from question_bank.services.question_read_service import _read_connection
            with (nullcontext(self.question_bank_connection) if self.question_bank_connection is not None
                  else _read_connection(self.question_bank_db_path)) as connection:
                forms = dict(connection.execute("SELECT id,question_type FROM questions WHERE id IN (SELECT value FROM json_each(?))",
                                                (json.dumps(sorted(bank_ids)),)))
            result = {**result, "students": [{**p, "practice_evidence": personal_exam_steps(p, evidence, metadata, forms)}
                                             for p in result["students"]]}
        return result

    def next_round_profile(self, student_id, original):
        """Refresh the original exam selection and this pupil's graded activities."""
        exam_scope = original.get("exam_scope") or {}
        scope = {"mode": "student", "student_ids": [student_id],
                 "use_historical_fallback": original.get("scope", {}).get("use_historical_fallback", True)}
        profile = self.build_profiles(scope=scope, exam_scope=exam_scope, include_practice_steps=True)
        return profile, self.graded_activities([student_id])

    def build_assembly_profiles(self, *, scope, exam_scope) -> DiagnosisSnapshot:
        """Keep every observed target and source; omit unused prior-only rows."""
        published = self.read_semester_profile(
            scope=scope, exam_scope=exam_scope, include_unobserved=False)
        return (published if published is not None
                else self.build_profiles(scope=scope, exam_scope=exam_scope))

    def with_assembly_draft_steps(self, diagnosis, questions):
        """Recover omitted step links in older profiles once per session, never from a different version."""
        sources = diagnosis.get("_exam_source_metadata") or {}
        missing = defaultdict(set)
        for rows in questions.values():
            for q in rows:
                sid, item = q["session_id"], q["question_id"]
                source = sources.get(str(sid), {}).get(item)
                if source and source.get("frozen_step_keys") is None:
                    missing[sid].add(item)
        if not missing:
            return diagnosis
        updated = dict(sources)
        for sid, items in missing.items():
            try:
                projection = self._tag_projections([sid])[sid]
            except RubricUnreadableError:
                continue
            session = updated[str(sid)] = dict(sources[str(sid)])
            for item in projection.items:
                if item.item_ref not in items:
                    continue
                source = session[item.item_ref]
                current = item.source_practice_metadata or {}
                if (current.get("frozen_step_keys") and source.get("evidence_version_id")
                        and all(current.get(k) == source.get(k) for k in (
                            "bank_question_id", "evidence_version_id", "evidence_part_id"))):
                    session[item.item_ref] = {**source, "frozen_step_keys": current["frozen_step_keys"]}
        return {**diagnosis, "_exam_source_metadata": updated}

    def with_assembly_exam_steps(
        self, diagnosis: DiagnosisSnapshot, source_exam_item: tuple[int, str],
    ) -> DiagnosisSnapshot:
        """Use the selected exam item's frozen links in its practice observations."""
        session_id, item_ref = source_exam_item
        sources = diagnosis.get("_exam_source_metadata") or {}
        session_sources = sources.get(str(session_id), {})
        source = session_sources.get(item_ref)
        if not source:
            return diagnosis
        step_keys = source.get("frozen_step_keys")
        if step_keys is None:
            try:
                projection = self._tag_projections([session_id])[session_id]
            except RubricUnreadableError:
                return diagnosis
            item = next((item for item in projection.items if item.item_ref == item_ref), None)
            current = item.source_practice_metadata if item else {}
            if not current or any(current.get(field) != source.get(field) for field in (
                "bank_question_id", "evidence_version_id", "evidence_part_id",
            )):
                return diagnosis
            step_keys = current["frozen_step_keys"]
        if not step_keys:
            return diagnosis
        observations = {
            key: [{**part, "evidence_points": [
                {**point, "task_terms": sorted(set(point.get("task_terms", ())).union(
                    step_keys.get(point["evidence_point_id"], ())))}
                for point in part["evidence_points"]
            ]} for part in parts]
            for key, parts in source["practice_observations_by_key"].items()
        }
        return {**diagnosis, "_exam_source_metadata": {**sources, str(session_id): {
            **session_sources, item_ref: {
                **source, "frozen_step_keys": step_keys, "practice_observations_by_key": observations,
            },
        }}}

    def build_summary_profiles(self, *, scope, exam_scope) -> DiagnosisSnapshot:
        """Internal overview/graph input; detailed evidence still uses build_profiles."""
        return self.build_tag_profiles(scope=scope, exam_scope=exam_scope,
                                       include_source_details=False)

    @staticmethod
    def _summary_tag_profile_snapshot(result: DiagnosisSnapshot) -> DiagnosisSnapshot:
        """Strip the per-question source details a summary view never shows.

        The summary variant shares the detailed snapshot's evidence scan and
        mastery merge; only the fields guarded by ``include_source_details``
        in ``_compute_tag_profiles`` differ, and each maps to a fixed value.
        """
        summary = dict(result)
        summary.pop("_type_class_question_totals", None)
        summary["knowledge_associations"] = []
        students = []
        for student in result.get("students") or ():
            students.append({
                **student,
                "weak_points": [{
                    **point,
                    "error_categories": [],
                    "error_patterns": [],
                    "source_question_refs": [
                        {key: ({} if key == "assessment" else value)
                         for key, value in reference.items() if key != "causes"}
                        for reference in point.get("source_question_refs") or ()
                    ],
                } for point in student.get("weak_points") or ()],
            })
        summary["students"] = students
        return summary

    def tag_profile_cache_key(
        self,
        *,
        scope: Mapping[str, Any],
        exam_scope: Mapping[str, Any],
        live: bool = False,
        publication_week: int | None = None,
    ) -> tuple[str, ...]:
        """Exact key under which build_tag_profiles caches this request."""

        scope = _normalized_profile_scope(scope, exam_scope)
        source_paths = (self.grading_db_path, self.question_bank_db_path)
        if live and self.cache_identity and len(self.cache_identity) == 6:
            source_paths = (Path(self.cache_identity[0]), Path(self.cache_identity[3]))
        source_identity = (None if live else self.cache_identity) or (
            *_path_generation(source_paths[0]),
            *_path_generation(source_paths[1], _QB_VERSION_DOMAINS),
        )
        if publication_week is not None:
            # Stored assembly responses use the week they were produced in.
            # Keep their validity keys readable as the wall clock advances.
            week = str(publication_week)
            semantics = ("exam-source-scores-v4", week)
        else:
            parameters = CURRENT_MASTERY_PARAMETERS
            prediction_week = None if self.materialized_mastery else parameters.prediction_week(datetime.now(UTC))
            week = "" if prediction_week is None else str(prediction_week)
            semantics = ("exam-source-scores-v4", parameters.version)
        source_identity = (*source_identity,
            *self._cause_changes(exam_scope),
            json.dumps(semantics, default=str))
        return (
            "\u0000".join(source_identity),
            "tag-profile",
            str(self.data_root),
            week,
            json.dumps(scope, ensure_ascii=False, sort_keys=True, default=str),
            json.dumps(exam_scope, ensure_ascii=False, sort_keys=True, default=str),
        )

    def mastery_exam_scope(self, exam_scope):
        if exam_scope.get("mode") == "semester":
            return {"mode": "semester", "curriculum_volume_id": exam_scope.get("curriculum_volume_id")}
        sessions = [s for s in self.db.sessions.list_grading_sessions() if not s.get("is_deleted")]
        selected = set(int(v) for v in exam_scope.get("session_ids", []))
        linked = [s for s in sessions if (not selected or int(s["id"]) in selected) and s.get("curriculum_volume_id")]
        if linked:
            latest = max(linked, key=lambda s: (str(s.get("created_at") or ""), int(s["id"])))
            return {"mode": "semester", "curriculum_volume_id": latest["curriculum_volume_id"]}
        return dict(exam_scope)

    def semester_observations(self, exam_scope, *, supplied=None, evidence_until=None):
        from question_bank.mastery.model import build_exam_observations
        exam_scope = self.mastery_exam_scope(exam_scope)
        key = (*self.tag_profile_cache_key(scope={"mode": "all", "use_historical_fallback": False}, exam_scope=exam_scope), "exam-observations")
        if evidence_until is not None:
            key = (*key, "until", evidence_until.isoformat())
        cached = _claim_or_wait_tag_profile(key)
        if cached is not None:
            return pickle.loads(cached[0])
        error = None
        try:
            if supplied is not None:
                observations = supplied
            else:
                # Fitting always uses all students. Resolve only the exams;
                # score profiles and ranks do not select this population.
                sessions = [s for s in self.db.sessions.list_grading_sessions() if not s.get("is_deleted")]
                if exam_scope.get("mode") == "semester":
                    volume = str(exam_scope.get("curriculum_volume_id") or "").strip()
                    sessions = [s for s in sessions if volume and s.get("curriculum_volume_id") == volume]
                selected = EvidenceScopeResolver(self.db)._resolve_sessions(sessions, exam_scope, [])
                ids = [int(s["id"]) for s in selected]
                session_times = self.mastery_session_times(exam_scope=exam_scope)
                if evidence_until is not None:
                    from question_bank.mastery.current import _parse_datetime
                    ids = [sid for sid in ids
                           if (occurred := _parse_datetime(session_times.get(str(sid)))) is not None
                           and occurred <= evidence_until]
                rows = self._projected_tag_evidence(student_ids=(),
                    session_ids=ids, projection_by_session=self._tag_projections(ids),
                    include_diagnostics=False, usable_imports_only=True)
                resolver = CurrentKnowledgeResolver.from_active_database(self.question_bank_db_path)
                observations = build_exam_observations(rows, resolver, session_times)
            entry = (pickle.dumps(observations, pickle.HIGHEST_PROTOCOL), b"")
            with _TAG_PROFILE_CACHE_LOCK:
                _TAG_PROFILE_CACHE[key] = entry
                while len(_TAG_PROFILE_CACHE) > _TAG_PROFILE_CACHE_LIMIT:
                    _TAG_PROFILE_CACHE.pop(next(iter(_TAG_PROFILE_CACHE)))
            return observations
        except BaseException as exc:
            error = exc
            raise
        finally:
            _release_tag_profile_flight(key, error)

    def semester_mastery(self, profile, *, exclude_training_evidence_ids=frozenset(), as_of=None, parameters=None, evidence_until=None, include_unobserved=True, allowed_student_ids=None, target_keys=()):
        """Query a published current semester; retain exact fitting for rare conditions."""
        parameters = parameters or CURRENT_MASTERY_PARAMETERS
        explicit_as_of = as_of is not None
        as_of = as_of or datetime.now(UTC)
        if not isinstance(as_of, datetime) or as_of.tzinfo is None:
            raise ValueError("mastery clock must include a timezone")
        exam_scope = self.mastery_exam_scope(profile.get("exam_scope") or {})
        volume = str(exam_scope.get("curriculum_volume_id") or "")
        common = (exam_scope.get("mode") == "semester" and volume
                  and not exclude_training_evidence_ids and evidence_until is None
                  and parameters == CURRENT_MASTERY_PARAMETERS)
        if common:
            values = self._read_semester_publication(lambda store, revision: store.read(
                volume, revision, parameters,
                prediction_week=parameters.prediction_week(as_of) if explicit_as_of else None,
                student_ids=allowed_student_ids,
                include_unobserved=include_unobserved, target_keys=target_keys,
                allow_stale=self.materialized_mastery), volume_id=volume)
            if values is not None:
                # A target-only read cannot stand in for a full publication.
                if not target_keys:
                    self.published_mastery = ((volume,
                        None if allowed_student_ids is None else frozenset(str(s) for s in allowed_student_ids),
                        include_unobserved), values)
                return values
        values = self._calculate_semester_mastery(
            profile, exclude_training_evidence_ids=exclude_training_evidence_ids,
            as_of=as_of, parameters=parameters, evidence_until=evidence_until,
            include_unobserved=include_unobserved,
            allowed_student_ids=allowed_student_ids, target_keys=target_keys)
        return values

    def semester_mastery_means(self, profile, *, as_of, evidence_until, allowed_student_ids, target_keys):
        """Exact historical probabilities for aggregate-only paper evaluation."""
        from integration.semester_mastery_store import SemesterMasteryStore, source_revision

        exam_scope = self.mastery_exam_scope(profile.get("exam_scope") or {})
        volume = str(exam_scope.get("curriculum_volume_id") or "")
        observations = (SemesterMasteryStore(self.question_bank_db_path).read_model_observations(
            volume, source_revision(self, volume)) if exam_scope.get("mode") == "semester" and volume else None)
        if observations is None:
            calculator, calculation_profile = self._semester_mastery_calculation(
                profile, as_of, CURRENT_MASTERY_PARAMETERS, evidence_until=evidence_until)
        else:
            resolver = (CurrentKnowledgeResolver.from_connection(self.question_bank_connection)
                        if self.question_bank_connection is not None else
                        CurrentKnowledgeResolver.from_active_database(self.question_bank_db_path))
            calculator = CurrentMasteryCalculator(self.question_bank_db_path, resolver,
                parameters=CURRENT_MASTERY_PARAMETERS, clock=lambda: as_of, data_root=self.data_root)
            calculation_profile = {"exam_scope": exam_scope}
        return calculator.mean_values(calculation_profile, evidence_until=evidence_until,
            allowed_student_ids=allowed_student_ids, target_keys=target_keys,
            prepared_observations=observations)

    def published_mastery_for(self, profile):
        """Values read for this exact profile earlier in the request, else None."""
        scope = self.mastery_exam_scope(profile.get("exam_scope") or {})
        if scope.get("mode") != "semester" or self.published_mastery is None:
            return None
        (key, values) = self.published_mastery
        if key == (str(scope.get("curriculum_volume_id") or ""),
                   frozenset(str(s["student_id"]) for s in profile.get("students", [])),
                   True):
            return values
        return None

    def _read_semester_publication(self, read, *, volume_id):
        from integration.semester_mastery_store import SemesterMasteryStore, source_revision

        store = SemesterMasteryStore(self.question_bank_db_path, read_connection=self.question_bank_connection)
        revision = source_revision(self, volume_id, for_display=self.materialized_mastery)
        result = read(store, revision)
        if result is None:
            return None
        payload, stale = result
        if stale:
            if not self.materialized_mastery:
                # Without the publish job nothing refreshes it: compute live.
                return None
            # Return the previous publication while the publisher prepares this volume.
            self.stale_semester_publication = True
        return payload

    def read_semester_profile(self, *, scope, exam_scope, view_kind="diagnosis",
                              include_source_details=True, resolver=None, include_unobserved=True,
                              prepared=None, include_group=True):
        """Select saved students, then aggregate their already fitted results."""
        if exam_scope.get("mode") != "semester" or not exam_scope.get("curriculum_volume_id"):
            return None
        from integration.evidence_scope import ResolvedEvidenceScope

        scope = _normalized_profile_scope(scope, exam_scope)
        no_evidence = "所选范围内没有已关联且带知识点标签的诊断证据。"

        def select(metadata):
            index = metadata.pop("_student_index")
            scores = metadata["scope"]["student_score_profiles"]
            warnings = [w for w in metadata["warnings"] if w != no_evidence]
            students = EvidenceScopeResolver(self.db)._resolve_students(index, scope, scores, warnings)
            resolved = ResolvedEvidenceScope(sessions=(), students=tuple(students),
                score_profiles=scores, historical_session_ids_by_student={}, warnings=tuple(warnings),
                revision=metadata["scope"]["scope_revision"])
            metadata["scope"] = resolved.normalized_scope(scope)
            metadata["warnings"] = _unique(warnings)
            return [str(student["id"]) for student in students]

        if prepared is None:
            saved = self._read_semester_publication(lambda store, revision: store.read_profile(
                str(exam_scope["curriculum_volume_id"]), revision, select,
                view_kind=view_kind, include_unobserved=include_unobserved,
                include_mastery=include_group and (include_unobserved or view_kind != "diagnosis"),
                allow_stale=self.materialized_mastery),
                volume_id=str(exam_scope["curriculum_volume_id"]))
        else:
            # The publish job already holds these exact students and fit. Use
            # the same selector and aggregation without a save/decode round trip.
            from integration.semester_mastery_store import _profile_header
            population, values = prepared
            result = _profile_header(population)
            selected = select(result)
            students = {str(student["student_id"]): student for student in population["students"]}
            result["students"] = [students[student] for student in selected]
            if not include_unobserved:
                result["students"] = [{**student, "weak_points": [point for point in student["weak_points"]
                    if point.get("source_question_refs") or (point.get("evidence_count") or 0) > 0]}
                    for student in result["students"]]
            allowed = set(selected)
            mastery = {key: value for key, value in sorted(values.items())
                       if key[0] in allowed and value.observation_count > 0}
            saved = result, mastery if include_group and (include_unobserved or view_kind != "diagnosis") else None
        if saved is None:
            return None
        result, mastery = saved
        if not any(student["weak_points"] for student in result["students"]):
            result["warnings"] = _unique([*result["warnings"], no_evidence])
        if not include_group:
            return result if include_source_details else self._summary_tag_profile_snapshot(result)
        if view_kind == "overview":
            aggregated = aggregate_current_mastery(mastery)
            result["group_weak_points"] = [{"knowledge_key": key, "mastery": value.value,
                "interval_low": value.interval_low, "interval_high": value.interval_high, "tier": value.tier}
                for key, value in aggregated.items() if value.value is not None]
            return result
        resolver = (CurrentKnowledgeResolver.from_connection(self.question_bank_connection)
                    if self.question_bank_connection is not None else resolver
                    or CurrentKnowledgeResolver.from_active_database(self.question_bank_db_path))
        if mastery is None:
            # Assembly needs the group summary. Student points already contain
            # these fitted fields; matching still reads full selected values.
            fields = ("evidence_count", "effective_weight", "parameter_version",
                      "direct_evidence_count", "interval_low", "interval_high",
                      "tier", "observation_count", "full_correct_count")
            values = {}
            for student in result["students"]:
                for point in student["weak_points"]:
                    if point.get("mastery") is None:
                        continue
                    if any(field not in point for field in fields):
                        return self.read_semester_profile(scope=scope, exam_scope=exam_scope,
                            include_source_details=include_source_details, resolver=resolver)
                    values[(str(student["student_id"]), str(point["knowledge_key"]))] = CurrentMastery(
                        stable_key=point["knowledge_key"], display_name=point["knowledge_point"],
                        status="available", value=point["mastery"],
                        **{field: point[field] for field in fields})
            aggregated = aggregate_current_mastery(dict(sorted(values.items())))
        else:
            aggregated = aggregate_current_mastery(mastery)
        self.latest_aggregated_mastery = dict(aggregated)
        result["group_weak_points"] = self._group_mastery_payload(result["students"], aggregated, resolver=resolver)
        for point in result["group_weak_points"]:
            point["target_kind"] = target_kind_for_key(point["knowledge_key"], resolver,
                                                       str(exam_scope["curriculum_volume_id"]))
        if "_type_class_question_totals" in result:
            needed = defaultdict(set)
            for student in result["students"]:
                for point in student["weak_points"]:
                    if is_type_key(point.get("knowledge_key")):
                        needed[student["class_id"]].update((str(ref["session_id"]), str(ref["question_id"]))
                            for ref in point.get("source_question_refs") or () if ref.get("source_kind") != "training")
            result["_type_class_question_totals"] = {
                class_id: {sid: {qid: values for qid, values in questions.items() if (sid, qid) in needed[class_id]}
                    for sid, questions in sessions.items() if any((sid, qid) in needed[class_id] for qid in questions)}
                for class_id, sessions in result["_type_class_question_totals"].items() if needed[class_id]}
        return result if include_source_details else self._summary_tag_profile_snapshot(result)

    def _calculate_semester_mastery(self, profile, *, exclude_training_evidence_ids=frozenset(), as_of=None, parameters=None, evidence_until=None, include_unobserved=True, allowed_student_ids=None, target_keys=()):
        parameters = parameters or CURRENT_MASTERY_PARAMETERS
        as_of = as_of or datetime.now(UTC)
        exam_scope = self.mastery_exam_scope(profile.get("exam_scope") or {})
        key = (*self.tag_profile_cache_key(scope={"mode": "all", "use_historical_fallback": False}, exam_scope=exam_scope),
            "mastery", str(parameters.prediction_week(as_of)), ",".join(sorted(exclude_training_evidence_ids)),
            parameters.version,
            evidence_until.isoformat() if evidence_until is not None else "")
        if not include_unobserved:
            key = (*key, "observed-nodes")
        if allowed_student_ids is not None or target_keys:
            key = (*key, "selected-results",
                   None if allowed_student_ids is None else tuple(sorted(allowed_student_ids)),
                   tuple(sorted(target_keys)))
        cached = _claim_or_wait_tag_profile(key)
        if cached is not None:
            return pickle.loads(cached[0])
        error = None
        try:
            calculator, calculation_profile = self._semester_mastery_calculation(
                profile, as_of, parameters, evidence_until=evidence_until)
            values = calculator.calculate(calculation_profile,
                        exclude_training_evidence_ids=exclude_training_evidence_ids,
                        evidence_until=evidence_until, include_unobserved=include_unobserved,
                        allowed_student_ids=allowed_student_ids, target_keys=frozenset(target_keys))
            entry = (pickle.dumps(values, pickle.HIGHEST_PROTOCOL), pickle.dumps({}, pickle.HIGHEST_PROTOCOL))
            with _TAG_PROFILE_CACHE_LOCK:
                _TAG_PROFILE_CACHE[key] = entry
                while len(_TAG_PROFILE_CACHE) > _TAG_PROFILE_CACHE_LIMIT:
                    _TAG_PROFILE_CACHE.pop(next(iter(_TAG_PROFILE_CACHE)))
            return values
        except BaseException as exc:
            error = exc
            raise
        finally:
            _release_tag_profile_flight(key, error)

    def _semester_mastery_calculation(self, profile, as_of, parameters, *, evidence_until=None):
        """Prepare the unchanged population and calculator for both publication and direct reads."""
        exam_scope = self.mastery_exam_scope(profile.get("exam_scope") or {})
        source_scope = profile.get("exam_scope") or {}
        same_scope = exam_scope == source_scope or (
            source_scope.get("mode") == "semester" and exam_scope == self.mastery_exam_scope(source_scope))
        supplied = profile.get("_mastery_observations") if profile.get("_mastery_population") and same_scope else None
        observations = self.semester_observations(exam_scope, supplied=supplied, evidence_until=evidence_until)
        resolver = (CurrentKnowledgeResolver.from_connection(self.question_bank_connection)
                    if self.question_bank_connection is not None else
                    CurrentKnowledgeResolver.from_active_database(self.question_bank_db_path))
        volume_id = exam_scope.get("curriculum_volume_id") if exam_scope.get("mode") == "semester" else None
        sessions = self.mastery_session_times(exam_scope=exam_scope, only_volume=volume_id)
        calculation_profile = {"exam_scope": exam_scope, "_mastery_observations": observations,
                               "_mastery_session_times": sessions}
        calculator = CurrentMasteryCalculator(self.question_bank_db_path, resolver,
             parameters=parameters, clock=lambda: as_of, data_root=self.data_root,
             read_connection=self.question_bank_connection)
        return calculator, calculation_profile

    def build_tag_profiles(
        self,
        *,
        scope: Mapping[str, Any],
        exam_scope: Mapping[str, Any],
        include_source_details: bool = True,
        include_group: bool = True,
    ) -> DiagnosisSnapshot:
        published = self.read_semester_profile(scope=scope, exam_scope=exam_scope,
                                              include_source_details=include_source_details, include_group=include_group)
        if published is not None:
            return published
        cache_key = self.tag_profile_cache_key(scope=scope, exam_scope=exam_scope)
        full_cache_key = cache_key
        if not include_source_details:
            cache_key = (*cache_key, 'summary-without-source-details-v1')
        cached = _claim_or_wait_tag_profile(cache_key)
        if cached is not None:
            self.latest_aggregated_mastery = pickle.loads(cached[1])
            return pickle.loads(cached[0])
        error: BaseException | None = None
        try:
            if include_source_details:
                result, aggregated = self._compute_tag_profiles(
                    scope=_normalized_profile_scope(scope, exam_scope),
                    exam_scope=exam_scope,
                )
            else:
                # Reuse an existing detailed snapshot when available;
                # otherwise compute without source details, because a
                # summary read must not load the private class baseline.
                with _TAG_PROFILE_CACHE_LOCK:
                    full_entry = _TAG_PROFILE_CACHE.get(full_cache_key)
                if full_entry is not None:
                    result = self._summary_tag_profile_snapshot(pickle.loads(full_entry[0]))
                    aggregated = dict(pickle.loads(full_entry[1]))
                else:
                    result, aggregated = self._compute_tag_profiles(
                        scope=_normalized_profile_scope(scope, exam_scope),
                        exam_scope=exam_scope, include_source_details=False,
                    )
        except BaseException as exc:
            error = exc
            raise
        else:
            entry = (
                pickle.dumps(result, pickle.HIGHEST_PROTOCOL),
                pickle.dumps(aggregated, pickle.HIGHEST_PROTOCOL),
            )
            with _TAG_PROFILE_CACHE_LOCK:
                _TAG_PROFILE_CACHE[cache_key] = entry
                while len(_TAG_PROFILE_CACHE) > _TAG_PROFILE_CACHE_LIMIT:
                    _TAG_PROFILE_CACHE.pop(next(iter(_TAG_PROFILE_CACHE)))
            self.latest_aggregated_mastery = dict(aggregated)
            return result
        finally:
            _release_tag_profile_flight(cache_key, error)

    def _cause_changes(self, exam_scope: Mapping[str, Any]) -> tuple[str, ...]:
        directory = self.data_root / "reports" / ".class_analysis"
        sessions = sorted(set(_safe_int(value) for value in exam_scope.get("session_ids", ())
                              if _safe_int(value) > 0))
        if not sessions:
            return _dir_generation(directory)
        return (str(directory), json.dumps([
            _session_error_file_state(directory / f"{sid}.json") for sid in sessions]))

    def _compute_tag_profiles(
        self,
        *,
        scope: Mapping[str, Any],
        exam_scope: Mapping[str, Any],
        include_source_details: bool = True,
        prepared=None,
    ) -> tuple[DiagnosisSnapshot, dict[str, Any]]:
        resolved = prepared["resolved"] if prepared is not None else EvidenceScopeResolver(self.db).resolve(
            scope=scope,
            exam_scope=exam_scope,
        )
        warnings = list(resolved.warnings)
        sessions = list(resolved.sessions)
        profile_volume = str(exam_scope.get("curriculum_volume_id") or "").strip()
        if not profile_volume:
            session_volumes = {str(item.get("curriculum_volume_id") or "").strip() for item in sessions}
            if len(session_volumes) == 1:
                profile_volume = next(iter(session_volumes))
        students = list(resolved.students)
        session_ids = [int(item["id"]) for item in sessions]
        student_ids = [str(item["id"]) for item in students]
        historical_by_student = {
            student_id: set(resolved.historical_session_ids_by_student.get(student_id, ()))
            for student_id in student_ids
        }
        evidence_session_ids = list(dict.fromkeys([
            *session_ids,
            *(
                session_id
                for values in historical_by_student.values()
                for session_id in values
            ),
        ]))
        if prepared is None:
            projection_by_session = self._tag_projections(evidence_session_ids)
            evidence_rows = self._projected_tag_evidence(
                student_ids=student_ids, session_ids=evidence_session_ids,
                projection_by_session=projection_by_session)
            cause_index = self._error_cause_index(evidence_session_ids) if include_source_details else {}
        else:
            projection_by_session = prepared["projections"]
            evidence_rows, cause_index = prepared["diagnosis_rows"], prepared["causes"]
        selected_session_ids = set(session_ids)
        evidence_rows = [
            row for row in evidence_rows
            if int(row.get("session_id") or 0) in selected_session_ids
            or int(row.get("session_id") or 0)
            in historical_by_student.get(str(row.get("student_id") or ""), set())
        ]

        grouped_by_student: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
        for row in evidence_rows:
            student_id = str(row.get("student_id") or "")
            awarded = max(_number(row.get("score_awarded")), 0.0)
            full_score = max(_number(row.get("full_score")), 0.0)
            score_for_rate = min(awarded, full_score) if full_score > 0 else awarded
            tags = row.get("question_tags") if isinstance(row.get("question_tags"), Mapping) else {}
            contributions = row.get("target_contributions")
            has_contributions = isinstance(contributions, Mapping)
            targets: Iterable[tuple[str, tuple[float, float]]] = (
                (
                    (str(key), (float(value[0]), float(value[1])))
                    for key, value in contributions.items()
                )
                if has_contributions
                else (
                    (str(point or ""), (score_for_rate, full_score))
                    for point in tags.get("knowledge_point", [])
                )
            )
            for knowledge_point, (point_score, point_full) in targets:
                point = str(knowledge_point or "").strip()
                if not point:
                    continue
                item = grouped_by_student[student_id].setdefault(
                    point,
                    {
                        "knowledge_key": f"knowledge_point:{point}",
                        "knowledge_point": point,
                        "score_sum": 0.0,
                        "full_score_sum": 0.0,
                        "deduction_count": 0,
                        "source_question_refs": [],
                        "actionable_reasons": [],
                        "tag_context": defaultdict(list),
                        "primary_errors": Counter(),
                        "secondary_errors": Counter(),
                        "cause_categories": set(),
                        "cause_patterns": set(),
                    },
                )
                item["score_sum"] += point_score
                item["full_score_sum"] += point_full
                if point_full > 0 and point_score < point_full - 1e-6:
                    item["deduction_count"] += 1
                reference = {
                    "session_id": int(row.get("session_id") or 0),
                    "session_name": str(row.get("session_name") or ""),
                    "occurred_at": str(row.get("exam_created_at") or row.get("graded_at") or ""),
                    "question_id": str(row.get("question_id") or ""),
                    "bank_question_id": int(row.get("bank_question_id") or 0),
                    "score_awarded": point_score if has_contributions else awarded,
                    "full_score": point_full if has_contributions else full_score,
                    "question_score_awarded": awarded,
                    "question_full_score": full_score,
                    "assessment": dict(row.get("assessment") or {}) if include_source_details else {},
                    "deduction_reason": str(row.get("deduction_reason") or "").strip(),
                    "error_summary": str(row.get("error_summary") or "").strip(),
                    "secondary_errors": [dict(error) for error in row.get("secondary_errors") or []
                                         if isinstance(error, Mapping)],
                    "score_rate": (round(point_score / point_full, 4) if point_full > 0 else None)
                    if has_contributions else (round(awarded / full_score, 4) if full_score > 0 else None),
                    "source_kind": (
                        "current_exam"
                        if int(row.get("session_id") or 0) in selected_session_ids
                        else "historical_exam"
                    ),
                }
                if row.get("combined_group_id"):
                    reference["combined_group_id"] = row["combined_group_id"]
                # 新错因体系：同场次同学同题的物化记录按证据挂到来源引用上，
                # 只引用当前答卷仍有效的实际错因，不把题库预测当作学生表现。
                cause_rows = cause_index.get(
                    (
                        int(row.get("session_id") or 0),
                        _safe_int(row.get("student_id")),
                        str(row.get("question_id") or ""),
                    ),
                    (),
                )
                if cause_rows:
                    reference["causes"] = [dict(cause) for cause in cause_rows]
                    for cause in cause_rows:
                        if cause.get("category"):
                            item["cause_categories"].add(str(cause["category"]))
                        if cause.get("pattern"):
                            item["cause_patterns"].add(str(cause["pattern"]))
                observations = row.get("point_observations")
                if include_source_details and isinstance(observations, list):
                    reference["assessment"]["point_observations"] = [
                        dict(observation) for observation in observations
                        if observation["stable_key"] == point
                    ]
                if reference not in item["source_question_refs"]:
                    item["source_question_refs"].append(reference)
                reasons = _actionable_reasons(
                    ";".join(
                        value
                        for value in (
                            str(row.get("deduction_reason") or "").strip(),
                            str(row.get("error_summary") or "").strip(),
                        )
                        if value
                    )
                )
                item["actionable_reasons"] = _unique(
                    [*item["actionable_reasons"], *reasons]
                )
                for tag_type in ("sub_skill", "method", "ability", "model", "prerequisite"):
                    for tag_value in tags.get(tag_type, []):
                        text = str(tag_value or "").strip()
                        if text and text not in item["tag_context"][tag_type]:
                            item["tag_context"][tag_type].append(text)
                primary_summary = str(row.get("error_summary") or "").strip()
                if primary_summary:
                    item["primary_errors"][primary_summary] += 1
                for secondary in row.get("secondary_errors") or []:
                    if not isinstance(secondary, Mapping):
                        continue
                    secondary_summary = str(secondary.get("summary") or "").strip()
                    if secondary_summary:
                        item["secondary_errors"][secondary_summary] += 1

        try:
            hierarchy_resolver: CurrentKnowledgeResolver | None = (
                CurrentKnowledgeResolver.from_active_database(
                    self.question_bank_db_path
                )
            )
        except (
            CurrentKnowledgeUnavailable,
            OSError,
            sqlite3.Error,
            TypeError,
            ValueError,
        ):
            hierarchy_resolver = None

        student_profiles: list[dict[str, Any]] = []
        for student in students:
            student_id = str(student["id"])
            weak_points: list[dict[str, Any]] = []
            for raw_item in grouped_by_student.get(student_id, {}).values():
                item = dict(raw_item)
                score_sum = float(item.pop("score_sum"))
                full_score_sum = float(item.pop("full_score_sum"))
                tag_context = {
                    tag_type: list(values)
                    for tag_type, values in item.pop("tag_context").items()
                    if values
                }
                primary_errors = dict(sorted(item.pop("primary_errors").items()))
                secondary_errors = dict(sorted(item.pop("secondary_errors").items()))
                cause_categories = sorted(item.pop("cause_categories"))
                cause_patterns = sorted(item.pop("cause_patterns"))
                references = sorted(
                    item["source_question_refs"],
                    key=lambda ref: (ref["session_id"], ref["question_id"]),
                )
                weak_points.append(
                    {
                        **item,
                        "mastery": round(score_sum / full_score_sum, 4)
                        if full_score_sum > 0
                        else 1.0,
                        "score_sum": round(score_sum, 4),
                        "full_score_sum": round(full_score_sum, 4),
                        "evidence_count": len(references),
                        "exam_count": len({ref["session_id"] for ref in references}),
                        "source_question_refs": references,
                        "tag_context": tag_context,
                        "error_counts": {
                            "primary": primary_errors,
                            "secondary": secondary_errors,
                        },
                        # 新错因体系输出：7 类大类 + 具体错法名；旧 error_types
                        # 词表由 mastery_adapter 继续按兼容输入换算。
                        "error_categories": cause_categories,
                        "error_patterns": cause_patterns,
                    }
                )
            self._apply_governed_hierarchy(
                weak_points,
                resolver=hierarchy_resolver,
            )
            weak_points = self._dedupe_governed_points(weak_points)
            weak_points.sort(key=lambda item: (
                item.get("parent_knowledge_point") or item["knowledge_point"],
                item["knowledge_point"],
            ))
            student_profiles.append(
                {
                    "student_id": student_id,
                    "student_code": str(student.get("student_code") or ""),
                    "student_name": str(student.get("name") or ""),
                    "class_id": str(student.get("class_name") or ""),
                    **resolved.score_profiles.get(student_id, {}),
                    "weak_points": weak_points,
                }
            )

        group_weak_points: list[dict[str, Any]] = []
        aggregated_mastery: dict[str, Any] = {}
        knowledge_catalog: list[dict[str, Any]] = []
        knowledge_associations: list[dict[str, Any]] = []
        try:
            resolver = hierarchy_resolver
            if resolver is None:
                raise CurrentKnowledgeUnavailable(
                    "current knowledge resolver is unavailable"
                )
            selected_students = set(student_ids)
            if prepared is None:
                mastery_profile = {
                    "scope": {"student_ids": student_ids}, "exam_scope": dict(exam_scope),
                    "students": student_profiles,
                    "_mastery_session_times": self.mastery_session_times(exam_scope=exam_scope)}
                from question_bank.mastery.model import build_exam_observations
                mastery_profile["_mastery_population"] = (selected_students == {str(s["id"]) for s in self.db.students.list_students()})
                mastery_profile["_mastery_observations"] = build_exam_observations(evidence_rows, resolver, mastery_profile["_mastery_session_times"])
                per_student_mastery = self.semester_mastery(mastery_profile, allowed_student_ids=selected_students)
            else:
                per_student_mastery = {key: value for key, value in prepared["mastery"].items() if key[0] in selected_students}
            self._merge_current_mastery(
                student_profiles,
                per_student_mastery,
                resolver=resolver,
            )
            aggregated_mastery = aggregate_current_mastery(per_student_mastery)
            group_weak_points = self._group_mastery_payload(
                student_profiles,
                aggregated_mastery,
                resolver=resolver,
            )
            parent_by_child = {
                relation.source_key: relation.target_key
                for relation in resolver.relations
                if relation.relation_type == "parent"
            }
            node_by_key = {node.stable_key: node for node in resolver.nodes}
            knowledge_catalog = [
                {
                    "knowledge_key": node.stable_key,
                    "knowledge_point": node.display_name,
                    "definition": node.definition,
                    "parent_knowledge_key": parent_by_child.get(node.stable_key),
                    "parent_knowledge_point": (
                        node_by_key[parent_by_child[node.stable_key]].display_name
                        if node.stable_key in parent_by_child else None
                    ),
                }
                for node in resolver.nodes
            ]
            from question_bank.recommendation.target_matching import (
                knowledge_skill_associations,
                load_question_facets,
                target_index,
            )
            facets_index = target_index(resolver)
            for item in knowledge_catalog:
                item["node_kind"] = facets_index.get(item["knowledge_key"], {}).get("kind", "topic")
                item["target_kind"] = target_kind_for_key(item["knowledge_key"], resolver, profile_volume)
            if include_source_details and "skill" in chapter_target_kinds(
                    resolver, profile_volume
                ).values():
                # Skill-knowledge edges only feed skill-rule chapters; type and
                # knowledge volumes drop them through is_training_target anyway.
                knowledge_associations = knowledge_skill_associations(
                    load_question_facets(self.question_bank_db_path, resolver,
                                         include_practice_observations=False)
                )
        except (
            CurrentKnowledgeUnavailable,
            OSError,
            sqlite3.Error,
            TypeError,
            ValueError,
        ):
            warnings.append("当前掌握度参数或训练证据暂不可用，已保留考试证据诊断。")

        coverage_missing: dict[str, str] = {}
        covered_items = 0
        total_items = 0
        for session_id, projection in projection_by_session.items():
            if session_id not in set(session_ids):
                continue
            covered_items += projection.covered_items
            total_items += projection.total_items
            coverage_missing.update(projection.missing_items)
        if coverage_missing:
            warnings.append(
                f"知识图谱仅覆盖 {covered_items}/{total_items} 个评分题；缺失题目已列出。"
            )
        if not any(item["weak_points"] for item in student_profiles):
            warnings.append("所选范围内没有已关联且带知识点标签的诊断证据。")

        from integration.mastery_overview import compute_exam_standings
        standings = compute_exam_standings(resolved.exam_positions)
        normalized_scope = resolved.normalized_scope(scope)
        result = {
            "_exam_standing_tiers": {sid: row["semester"]["tier"] for sid, row in standings.items()
                                    if row["semester"]["tier"]},
            "scope": normalized_scope,
            "exam_scope": {
                "mode": str(exam_scope.get("mode") or "current"),
                **({"curriculum_volume_id": str(exam_scope.get("curriculum_volume_id") or "")}
                   if exam_scope.get("mode") == "semester" else {}),
                "session_ids": session_ids,
                "sessions": [
                    {
                        "session_id": int(item["id"]),
                        "session_name": str(item.get("session_name") or ""),
                    }
                    for item in sessions
                ],
            },
            "students": student_profiles,
            "group_weak_points": group_weak_points,
            "knowledge_catalog": knowledge_catalog,
            "knowledge_associations": knowledge_associations,
            "coverage": {
                "covered_items": covered_items,
                "total_items": total_items,
                "missing_items": coverage_missing,
            },
            "confirmed_concept_ids": [],
            "suggested_terms": [],
            "unmapped_terms": [],
            "warnings": _unique(warnings),
            "diagnosis_identity": "question_tag",
            # An unconverted volume keeps its existing skill presentation.
            "target_kind": chapter_target_kind(hierarchy_resolver, profile_volume),
            "chapter_target_kinds": chapter_target_kinds(hierarchy_resolver, profile_volume),
            # Internal read-only contract. The API excludes root underscore
            # fields; source point text is not added to public references.
            "_exam_source_metadata": {
                str(session_id): {item.item_ref: dict(item.source_practice_metadata)
                    for item in projection.items if item.source_practice_metadata}
                for session_id, projection in projection_by_session.items()
            },
        }
        for student in student_profiles:
            for point in student["weak_points"]:
                point["target_kind"] = target_kind_for_key(point["knowledge_key"], hierarchy_resolver, profile_volume)
        for point in group_weak_points:
            point["target_kind"] = target_kind_for_key(point["knowledge_key"], hierarchy_resolver, profile_volume)
        if include_source_details and result["target_kind"] in {"type", "mixed"}:
            result["_type_class_question_totals"] = self._type_class_question_totals(
                student_profiles, evidence_rows,
            )
        return result, dict(aggregated_mastery)

    def _type_class_question_totals(
        self, profiles: list[dict[str, Any]], evidence_rows: list[dict[str, Any]],
    ) -> dict[str, dict[str, dict[str, dict[str, float | int]]]]:
        """Final-score totals for each target student's complete class.

        Only the exam items actually referenced by the selected type targets
        are included. Reuse selected students' rows; read missing classmates
        through the existing grading repository, without expanding targets.
        This measures scored exam items, not precise mastery observations.
        """
        needed: dict[str, set[tuple[int, str]]] = defaultdict(set)
        for student in profiles:
            class_id = str(student.get("class_id") or "")
            if not class_id.strip():
                continue
            for point in student.get("weak_points") or ():
                if not is_type_key(point.get("knowledge_key")):
                    continue
                for ref in point.get("source_question_refs") or ():
                    if not isinstance(ref, Mapping) or ref.get("source_kind") == "training":
                        continue
                    session_id = _safe_int(ref.get("session_id"))
                    question_id = str(ref.get("question_id") or "")
                    if session_id > 0 and question_id:
                        needed[class_id].add((session_id, question_id))
        if not needed:
            return {}
        selected = {str(student["student_id"]) for student in profiles}
        extra_students = tuple(str(student["id"]) for student in self.db.students.list_students()
            if str(student.get("class_name") or "") in needed and str(student["id"]) not in selected)
        rows = evidence_rows
        if extra_students:
            rows = [*rows, *self.db.results.get_active_assessment_evidence(
                student_ids=extra_students,
                session_ids=tuple(sorted({session for pairs in needed.values() for session, _ in pairs})),
            )]
        totals: dict[str, dict[str, dict[str, dict[str, float | int]]]] = {}
        seen: set[tuple[str, int, str]] = set()
        for row in rows:
            class_id = str(row.get("class_name") or "")
            session_id, question_id = _safe_int(row.get("session_id")), str(row.get("question_id") or "")
            if (session_id, question_id) not in needed.get(class_id, ()):
                continue
            state = row.get("assessment_state") or {}
            if row.get("teacher_final_revision") is None and (
                state.get("need_review") is True or state.get("answer_discarded_by_smudge") is True
            ):
                continue
            full_value = row.get("teacher_final_max_score")
            if full_value is None:
                full_value = row.get("full_score")
            try:
                score, full = float(row.get("score_awarded")), float(full_value)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(score) or not math.isfinite(full) or full <= 0:
                continue
            identity = (str(row.get("student_id")), session_id, question_id)
            if identity in seen:
                continue
            seen.add(identity)
            bucket = totals.setdefault(class_id, {}).setdefault(str(session_id), {}).setdefault(
                question_id, {"score_sum": 0.0, "full_score_sum": 0.0, "evidence_student_count": 0},
            )
            bucket["score_sum"] += min(max(score, 0.0), full)
            bucket["full_score_sum"] += full
            bucket["evidence_student_count"] += 1
        return totals

    def graded_activities(self, student_ids: Iterable[str]) -> list[dict[str, Any]]:
        """Read actual participation independently of tag coverage or score loss."""
        ids = tuple(student_ids)
        if not ids:
            return []
        sessions = {str(item["id"]): item for item in self.db.sessions.list_grading_sessions()
                    if not item.get("is_deleted")}
        activities: dict[tuple[str, str], dict[str, Any]] = {}
        for row in self.db.results.get_graded_exam_participation(student_ids=ids):
            sid, session = str(row["student_id"]), str(row["session_id"])
            if session not in sessions:
                continue
            activities.setdefault((sid, session), {
                "student_id": sid, "activity_id": "exam:" + session,
                "session_id": session, "occurred_at": str(sessions[session].get("created_at") or ""),
            })
        return sorted(activities.values(), key=lambda item: (item["student_id"], item["occurred_at"], item["activity_id"]))

    def _merge_current_mastery(
        self,
        student_profiles: list[dict[str, Any]],
        mastery: Mapping[tuple[str, str], Any],
        *,
        resolver: CurrentKnowledgeResolver,
    ) -> None:
        parent_by_child = {
            relation.source_key: relation.target_key
            for relation in resolver.relations
            if relation.relation_type == "parent"
        }
        children_by_parent: dict[str, list[str]] = defaultdict(list)
        for child, parent in parent_by_child.items():
            children_by_parent[parent].append(child)
        node_by_key = {node.stable_key: node for node in resolver.nodes}
        layouts = {}
        for stable_key, node in node_by_key.items():
            parent = node_by_key.get(parent_by_child.get(stable_key))
            layouts[stable_key] = (
                node.display_name,
                parent.stable_key if parent else None,
                parent.display_name if parent else None,
                'parent_summary' if stable_key in children_by_parent else 'child' if parent else 'root',
                tuple(sorted(children_by_parent.get(stable_key, ()))),
            )
        mastery_by_student = defaultdict(list)
        for (student_id, stable_key), current in mastery.items():
            mastery_by_student[student_id].append((stable_key, current))
        for student in student_profiles:
            student_id = str(student["student_id"])
            points = {
                str(item["knowledge_key"]): item
                for item in student.get("weak_points") or []
            }
            for point in points.values():
                point.update(mastery=None, evidence_count=0, effective_weight=0.0,
                             direct_evidence_count=0, child_evidence_count=0)
            for stable_key, current in mastery_by_student.get(student_id, ()):
                layout = layouts.get(stable_key)
                if layout is None:
                    continue
                name, parent_key, parent_name, hierarchy_kind, children = layout
                point = points.get(stable_key)
                if point is None:
                    point = {
                        "knowledge_key": stable_key,
                        "knowledge_point": name,
                        "score_sum": 0.0,
                        "full_score_sum": 0.0,
                        "deduction_count": 0,
                        "exam_count": 0,
                        "source_question_refs": [],
                        "actionable_reasons": [],
                        "tag_context": {},
                        "error_counts": {"primary": {}, "secondary": {}},
                        "parent_knowledge_key": parent_key,
                        "parent_knowledge_point": parent_name,
                    }
                    student["weak_points"].append(point)
                    points[stable_key] = point
                point.update({
                    "interval_low": current.interval_low,
                    "interval_high": current.interval_high,
                    "tier": current.tier,
                    "observation_count": current.observation_count,
                    "full_correct_count": current.full_correct_count,
                    "recent_trend": current.recent_trend,
                    "parameter_version": current.parameter_version,
                    "tier_counts": dict(current.tier_counts),
                    "logit_mean": current.logit_mean,
                    "logit_sd": current.logit_sd,
                    "difficulty_slope": current.difficulty_slope,
                    "reference_difficulty": current.reference_difficulty,
                    "focus_priority": current.focus_priority,
                    "reason": current.reason,
                    "mastery": float(current.value) if current.value is not None else None,
                    "evidence_count": int(current.evidence_count),
                    "effective_weight": float(current.effective_weight),
                    "hierarchy_kind": hierarchy_kind,
                    "child_knowledge_keys": list(children),
                    "direct_evidence_count": int(current.direct_evidence_count),
                    "precise_training_evidence_count": int(current.precise_training_evidence_count),
                    "child_evidence_count": max(
                        int(current.evidence_count) - int(current.direct_evidence_count),
                        0,
                    ),
                })
            student["weak_points"].sort(key=lambda item: (
                item.get("parent_knowledge_point") or item["knowledge_point"],
                item.get("hierarchy_kind") != "parent_summary",
                item["knowledge_point"],
            ))

    def _group_mastery_payload(
        self,
        student_profiles: list[dict[str, Any]],
        mastery: Mapping[str, Any],
        *,
        resolver: CurrentKnowledgeResolver,
    ) -> list[dict[str, Any]]:
        exemplars = {
            str(point["knowledge_key"]): point
            for student in student_profiles
            for point in student.get("weak_points") or []
        }
        node_by_key = {node.stable_key: node for node in resolver.nodes}
        result: list[dict[str, Any]] = []
        for stable_key, current in mastery.items():
            if current.value is None:
                continue
            exemplar = exemplars.get(stable_key, {})
            metadata = current.to_dict()
            result.append({
                "knowledge_key": stable_key,
                "knowledge_point": str(
                    exemplar.get("knowledge_point")
                    or node_by_key[stable_key].display_name
                ),
                **{field: metadata[field] for field in ("interval_low", "interval_high", "tier", "observation_count", "full_correct_count", "recent_trend", "parameter_version", "tier_counts")},
                "mastery": float(current.value),
                "score_sum": 0.0,
                "full_score_sum": 0.0,
                "deduction_count": 0,
                "evidence_count": int(current.evidence_count),
                "effective_weight": float(current.effective_weight),
                "exam_count": 0,
                "source_question_refs": [],
                "actionable_reasons": [],
                "tag_context": {},
                "error_counts": {"primary": {}, "secondary": {}},
                "hierarchy_kind": exemplar.get("hierarchy_kind", "root"),
                "parent_knowledge_key": exemplar.get("parent_knowledge_key"),
                "parent_knowledge_point": exemplar.get("parent_knowledge_point"),
                "child_knowledge_keys": list(exemplar.get("child_knowledge_keys") or []),
                "direct_evidence_count": int(current.direct_evidence_count),
                "child_evidence_count": max(
                    int(current.evidence_count) - int(current.direct_evidence_count),
                    0,
                ),
            })
        result.sort(key=lambda item: (item["mastery"], item["knowledge_point"]))
        return result

    def _apply_governed_hierarchy(
        self,
        weak_points: list[dict[str, Any]],
        *,
        resolver: CurrentKnowledgeResolver | None,
    ) -> None:
        if resolver is None:
            for item in weak_points:
                item.update({
                    "hierarchy_kind": "root",
                    "parent_knowledge_key": None,
                    "parent_knowledge_point": None,
                })
            return
        parent_by_child = {
            relation.source_key: relation.target_key
            for relation in resolver.relations
            if relation.relation_type == "parent"
        }
        node_by_key = {node.stable_key: node for node in resolver.nodes}
        for item in weak_points:
            targets = resolver.resolve(
                item.get("knowledge_point") or item.get("knowledge_key")
            )
            target = targets[0] if targets else None
            if target is None:
                item.update({
                    "hierarchy_kind": "root",
                    "parent_knowledge_key": None,
                    "parent_knowledge_point": None,
                })
                continue
            item["knowledge_key"] = target.stable_key
            item["knowledge_point"] = target.display_name
            parent_key = parent_by_child.get(target.stable_key)
            parent = node_by_key.get(parent_key) if parent_key else None
            item.update({
                "hierarchy_kind": "child" if parent is not None else "root",
                "parent_knowledge_key": parent.stable_key if parent else None,
                "parent_knowledge_point": parent.display_name if parent else None,
            })

    def _dedupe_governed_points(
        self,
        weak_points: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        grouped: dict[str, dict[str, Any]] = {}
        for item in weak_points:
            key = str(item["knowledge_key"])
            target = grouped.setdefault(key, {
                **item,
                "source_question_refs": [],
                "actionable_reasons": [],
                "tag_context": {},
                "error_counts": {"primary": {}, "secondary": {}},
            })
            references = {
                (int(reference["session_id"]), str(reference["question_id"])): reference
                for reference in target["source_question_refs"]
            }
            for reference in item.get("source_question_refs") or []:
                references.setdefault(
                    (int(reference["session_id"]), str(reference["question_id"])),
                    reference,
                )
            target["source_question_refs"] = sorted(
                references.values(),
                key=lambda reference: (
                    int(reference["session_id"]), str(reference["question_id"])
                ),
            )
            target["actionable_reasons"] = _unique([
                *target["actionable_reasons"],
                *(item.get("actionable_reasons") or []),
            ])
            for tag_type, values in (item.get("tag_context") or {}).items():
                target["tag_context"][tag_type] = _unique([
                    *target["tag_context"].get(tag_type, []), *values,
                ])
            for level in ("primary", "secondary"):
                counts = target["error_counts"][level]
                for label, count in (item.get("error_counts") or {}).get(level, {}).items():
                    counts[label] = max(int(counts.get(label, 0)), int(count))
        result: list[dict[str, Any]] = []
        for item in grouped.values():
            references = item["source_question_refs"]
            score_sum = sum(float(reference.get("score_awarded") or 0) for reference in references)
            full_score_sum = sum(float(reference.get("full_score") or 0) for reference in references)
            item.update({
                "mastery": round(score_sum / full_score_sum, 4) if full_score_sum > 0 else 1.0,
                "score_sum": round(score_sum, 4),
                "full_score_sum": round(full_score_sum, 4),
                "evidence_count": len(references),
                "exam_count": len({int(reference["session_id"]) for reference in references}),
            })
            result.append(item)
        return result

    def mastery_session_times(
        self,
        *,
        exam_scope: Mapping[str, Any],
        only_volume: str | None = None,
    ) -> dict[str, str]:
        """Expose evidence time only to the internal mastery adapter."""

        # The profile can contain explicitly labelled historical fallback evidence.
        # Return timestamps for all active sessions; only references already present
        # in the resolved profile are consumed by the mastery calculator.
        sessions = [
            item
            for item in self.db.sessions.list_grading_sessions()
            if not item.get("is_deleted") and (not only_volume or item.get("curriculum_volume_id") == only_volume)
        ]
        return {
            str(int(item["id"])): str(item.get("created_at") or "")
            for item in sessions
        }

    def tag_evidence(
        self,
        *,
        knowledge_point: str,
        student_ids: list[str] | tuple[str, ...] = (),
        session_ids: list[int] | tuple[int, ...] | None = None,
    ) -> list[dict[str, Any]]:
        target = str(knowledge_point or "").strip()
        if not target:
            raise ValueError("knowledge_point is required")
        selected_sessions = _int_list(session_ids)
        if session_ids is None:
            selected_sessions = [
                int(item["id"])
                for item in self.db.sessions.list_grading_sessions()
                if not item.get("is_deleted")
            ]
        if not selected_sessions:
            return []
        rows = self._projected_tag_evidence(
            student_ids=_text_list(student_ids),
            session_ids=selected_sessions,
            projection_by_session=self._tag_projections(selected_sessions),
        )
        return [
            row
            for row in rows
            if target in row.get("question_tags", {}).get("knowledge_point", [])
        ]

    def assembly_recent_question_ids(self, recommendations, context: Mapping[str, Any], rules: Mapping[str, Any]) -> set[int]:
        """Use the same roster and graded-activity contract as recommendations."""
        if not context.get('class_ids') or not rules.get('recent_activity_count', 3):
            return set()
        # The scan below walks every graded activity plus three question-bank
        # domains; draft saves call it on each GET/PUT, so memoize by the data
        # versions of both databases and return copies callers may mutate.
        grading_identity = (
            self.cache_identity[:3]
            if self.cache_identity and len(self.cache_identity) == 6
            else _path_generation(self.grading_db_path)
        )
        key = (
            tuple(grading_identity),
            _path_generation(Path(recommendations.db_path), _ASSEMBLY_QB_VERSION_DOMAINS),
            str(Path(recommendations.data_root).resolve())
                if getattr(recommendations, 'data_root', None) else "",
            tuple(sorted(str(c) for c in context['class_ids'])),
            int(rules.get('recent_activity_count', 3)),
            str(rules.get('purpose', 'handout')),
        )
        with _ASSEMBLY_RECENT_LOCK:
            cached = _ASSEMBLY_RECENT_CACHE.get(key)
            if cached is not None:
                _ASSEMBLY_RECENT_CACHE.move_to_end(key)
                return set(cached)
        students = [{'student_id': str(s['id'])} for s in self.db.students.list_students()
                    if s.get('class_name') in context['class_ids']]
        student_ids = tuple(s['student_id'] for s in students)
        recent, _ = recommendations.assembly_recent(
            student_ids, graded_activities=self.graded_activities(student_ids),
            recent_activity_count=rules.get('recent_activity_count', 3), purpose=rules.get('purpose', 'handout'))
        result = frozenset(qid for ids in recent.values() for qid in ids)
        with _ASSEMBLY_RECENT_LOCK:
            _ASSEMBLY_RECENT_CACHE[key] = result
            _ASSEMBLY_RECENT_CACHE.move_to_end(key)
            while len(_ASSEMBLY_RECENT_CACHE) > _ASSEMBLY_RECENT_CACHE_LIMIT:
                _ASSEMBLY_RECENT_CACHE.popitem(last=False)
        return set(result)

    def assembly_exam_questions(self, *, class_ids: list[str], volume_id: str) -> dict[str, Any]:
        """Read scored exam items through the existing evidence boundary; no persistence."""
        return self.assembly_exam_basis(class_ids=class_ids, volume_id=volume_id).view(class_ids)

    def assembly_file_state(self, volume_id: str) -> tuple:
        """Files outside the two pinned database snapshots that affect this term."""
        from path_manager import resolve_stored_file_path
        from question_bank.solution_evidence.evidence_snapshot import snapshot_path

        def stored(value):
            if not str(value or "").strip():
                return ("unset",)
            return _session_error_file_state(resolve_stored_file_path(value, data_root=self.data_root))

        uploaded = self.data_root / "config" / "uploaded"
        states = []
        for session in self.db.sessions.list_grading_sessions():
            if session.get("is_deleted") or session.get("curriculum_volume_id") != volume_id:
                continue
            sid = int(session["id"])
            analysis = self.data_root / "reports" / ".class_analysis" / f"{sid}.json"
            cause_state = _session_error_file_state(analysis)
            # Reading saved causes can also involve the answer key and the
            # imported score sheet. Neither contributes when no causes exist.
            details = () if cause_state == (str(analysis), "missing") else (
                stored(session.get("answer_key_path")),
                _session_error_file_state(self.data_root / "templates" / f"session_{sid}" / "import_context.json"),
            )
            states.append((sid, stored(session.get("rubric_path")),
                           _session_error_file_state(snapshot_path(uploaded, sid)), cause_state, details))
        return tuple(states)

    def assembly_exam_basis(self, *, class_ids: list[str], volume_id: str,
                            prepared_causes=None, prepared_projections=None) -> AssemblyExamBasis:
        """Read the term once and keep the inputs shared by all class filters."""
        from backend.config_generation.contract import iter_effective_rubric_item_refs
        from backend.scan_grading.grading_completeness import combined_scoring_groups
        classes = set(class_ids)
        # Include every attendee in same-volume exams when estimating ability,
        # even for a single-class request. Restrict the response separately.
        reference = {str(s["id"]): s["class_name"] for s in self.db.students.list_students()
                     if s.get("class_name")}
        students = {s: name for s, name in reference.items() if name in classes}
        roster_counts = Counter(students.values())
        sessions = [s for s in self.db.sessions.list_grading_sessions()
                    if not s.get("is_deleted") and s.get("curriculum_volume_id") == volume_id]
        published = None
        if self.materialized_mastery and students and sessions:
            from integration.semester_mastery_store import SemesterMasteryStore, source_revision
            published = SemesterMasteryStore(
                self.question_bank_db_path, read_connection=self.question_bank_connection,
            ).read_assembly(
                volume_id, source_revision(self, volume_id, for_display=True),
                session_ids=[int(s["id"]) for s in sessions], student_ids=reference,
                include_sources=True, include_error_details=False,
            )
            if published is None or published[1]:
                self.stale_semester_publication = True
        if not students or not sessions or (self.materialized_mastery and published is None):
            try:
                resolver = CurrentKnowledgeResolver.from_active_database(self.question_bank_db_path)
            except (CurrentKnowledgeUnavailable, OSError, sqlite3.Error, TypeError, ValueError):
                resolver = None
            return AssemblyExamBasis(roster_counts, {
                "target_kind": chapter_target_kind(resolver, volume_id),
                "chapter_target_kinds": chapter_target_kinds(resolver, volume_id),
            }, [])
        ids = [int(s["id"]) for s in sessions]
        rubrics = {sid: self.db.results._load_session_rubric(sid) for sid in ids}
        refs_by_session = {sid: list(iter_effective_rubric_item_refs(rubric)) for sid, rubric in rubrics.items()}
        sources = published[0][2] if published is not None and not published[1] else {}
        projections = {}
        missing_sources = []
        for sid in ids:
            refs = refs_by_session[sid]
            saved = sources.get(str(sid), {})
            if all(saved.get(qid, {}).get("direct_keys")
                   for qid, _parent, _question, _item in refs):
                projections[sid] = QuestionTagProjection(tuple(
                    ProjectedQuestionTags(item_ref=qid, parent_ref=parent,
                        bank_question_id=saved[qid]["bank_question_id"],
                        tags={"knowledge_point": tuple(saved[qid]["direct_keys"])})
                    for qid, parent, _question, _item in refs))
            elif prepared_projections is not None and sid in prepared_projections:
                projections[sid] = prepared_projections[sid]
            else:
                missing_sources.append(sid)
        if missing_sources:
            projections.update(self._tag_projections(missing_sources, rubrics=rubrics, include_assessment=False))
        if prepared_causes is not None:
            cause_availability, causes = prepared_causes
        elif self.materialized_mastery:
            cause_availability, causes = published[0][:2]
        else:
            causes = self._error_cause_index(ids)
            cause_availability = self._compute_assembly_cause_availability_index(ids)
        rows = self.db.results.get_active_assessment_rows(
            student_ids=[int(s) for s in reference], session_ids=ids,
            include_diagnostics=False, include_assessment_state=False)
        score_maps = {sid: self.db.results._load_rubric_maps_for_session(sid, rubric=rubrics[sid])["score"]
                      for sid in ids}
        by_item: dict[tuple[int, str], dict[str, tuple[float, float]]] = {}
        for row in rows:
            if row.get("score_awarded") is None:
                continue
            sid, qid = int(row["session_id"]), str(row["question_id"])
            maximum = row.get("teacher_final_max_score")
            maximum = float((score_maps[sid].get(qid) if maximum is None else maximum) or 0)
            if maximum > 0:
                awarded = min(max(float(row["score_awarded"]), 0), maximum)
                by_item.setdefault((sid, qid), {})[str(row["student_id"])] = awarded, maximum
        resolver = CurrentKnowledgeResolver.from_active_database(self.question_bank_db_path)
        from question_bank.recommendation.target_matching import target_index
        from question_bank.taxonomy.curriculum_catalog import curriculum_volume
        anchors = target_index(resolver)
        volume = curriculum_volume(volume_id=volume_id)
        # Questions can be linked to skills anchored in another textbook
        # volume; shortlist targets only exist inside this one. An unknown
        # volume keeps the previous everything-eligible behaviour.
        volume_sections = (
            None if volume is None else {
                str(section["knowledge_id"])
                for chapter in volume["chapters"]
                for section in chapter["sections"]
            }
        )
        bank_ids = sorted({p.bank_question_id for projection in projections.values() for p in projection.items
                           if p.bank_question_id and p.bank_question_id > 0})
        from question_bank.services.question_read_service import _read_connection
        from question_bank.services.standard_difficulty import difficulty_level
        bank_difficulty: dict[int, int | None] = {}
        if bank_ids:
            connection_scope = (nullcontext(self.question_bank_connection)
                                if self.question_bank_connection is not None
                                else _read_connection(self.question_bank_db_path))
            with connection_scope as connection:
                for offset in range(0, len(bank_ids), 500):
                    batch = bank_ids[offset:offset + 500]
                    placeholders = ",".join("?" for _ in batch)
                    rows = connection.execute(
                        f"""SELECT q.id, q.difficulty
                            FROM questions q LEFT JOIN papers p ON p.id = q.paper_id
                            WHERE q.id IN ({placeholders})
                              AND COALESCE(q.is_deleted, 0) = 0
                              AND COALESCE(p.import_status, '') <> 'deleted'""",
                        batch,
                    ).fetchall()
                    bank_difficulty.update({int(row["id"]): difficulty_level(row["difficulty"]) for row in rows})
        exams = []
        attempts = {}
        skill_labels: dict[str, dict[str, Any]] = {}
        for session in sorted(sessions, key=lambda s: (str(s.get("created_at") or ""), int(s["id"])), reverse=True):
            sid = int(session["id"])
            projection = {p.item_ref: p for p in projections[sid].items}
            questions = []
            participants: set[str] = set()
            totals: dict[str, float] = {}
            sid_rubric = rubrics[sid]
            sid_rubric_doc = (
                sid_rubric.get("rubric")
                if isinstance(sid_rubric, dict) and isinstance(sid_rubric.get("rubric"), dict)
                else sid_rubric
            )
            combined_members = {
                member
                for group in combined_scoring_groups(sid_rubric_doc)
                for member in group["question_ids"]
            }
            for qid, _parent, question, item in refs_by_session[sid]:
                scored = {s: score for s, score in by_item.get((sid, qid), {}).items() if s in students}
                if qid in combined_members:
                    # 合并给分组成员不展示单独得分率（只用极端学生会高估）；
                    # 成员明细仍计入本场总分。
                    for student, (awarded, _) in scored.items():
                        participants.add(student)
                        totals[student] = totals.get(student, 0.0) + awarded
                    continue
                participants.update(scored)
                availability = cause_availability.get((sid, qid), {})
                cause_status = availability.get("status", "missing")
                form = question.get("question_type") or item.get("question_type")
                objective = form in {"choice", "multi_choice", "fill_blank", "选择题", "多选题", "填空题"}
                reasons = availability.get("reasons_by_student", {})
                answers = attempts[sid, qid] = {}
                for student, (awarded, maximum) in by_item.get((sid, qid), {}).items():
                    owner = int(student)
                    if reasons.get(owner) in {"review", "carry_forward"}:
                        continue
                    labels = {record["category"] for record in (causes.get((sid, owner, qid)) or ())
                              if record.get("category") in _ASSEMBLY_CAUSES} if cause_status == "current" else set()
                    if "未作答" not in labels and (awarded > 0 or labels or objective):
                        answers[student] = awarded >= maximum
                if not scored:
                    continue
                by_class: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
                for student, (awarded, maximum) in scored.items():
                    by_class[students[student]].append((student, awarded, maximum))
                class_details = {}
                for name, values in sorted(by_class.items()):
                    rate_sum = full_score = 0.0
                    lost = classified = attempted_losses = 0
                    categories: Counter[str] = Counter()
                    unclassified_reasons: Counter[str] = Counter()
                    for student, awarded, maximum in values:
                        rate_sum += awarded / maximum
                        full_score = max(full_score, maximum)
                        totals[student] = totals.get(student, 0) + awarded
                        student_id = int(student)
                        student_causes = {record["category"] for record in (causes.get((sid, student_id, qid)) or ())
                                          if record.get("category") in _ASSEMBLY_CAUSES}
                        categories.update(student_causes)
                        if awarded < maximum:
                            lost += 1
                            reason = reasons.get(student_id, "missing")
                            if student in answers:
                                attempted_losses += 1
                            if student_causes:
                                classified += 1
                            else:
                                unclassified_reasons[reason] += 1
                    class_details[name] = _AssemblyClassQuestion(
                        len(values), rate_sum, full_score, lost, classified, categories, unclassified_reasons,
                        attempted_losses)
                projected = projection.get(qid)
                keys = list(projected.tags.get("knowledge_point", ())) if projected else []
                keys = [key for key in keys if is_training_target(key, resolver, volume_id)]
                for key in keys:
                    if key not in skill_labels:
                        node = resolver.node(key)
                        skill_labels[key] = {"key": key, "label": node.display_name if node else key,
                            "target_kind": target_kind_for_key(key, resolver, volume_id),
                            "in_volume": volume_sections is None or anchors.get(key, {}).get("section") in volume_sections}
                fields = {"key": f"{sid}:{qid}", "session_id": sid, "question_id": qid,
                    "question_type": {"choice": "选择题", "fill_blank": "填空题", "multi_choice": "多选题"}.get(form, form if objective else "解答题"),
                    "bank_question_id": projected.bank_question_id if projected else None,
                    "difficulty": bank_difficulty.get(projected.bank_question_id) if projected else None,
                    "skill_keys": keys, "skills": [skill_labels[key] for key in keys],
                    "question_text": clean_stem_text(str(question.get("question_text") or item.get("question_text") or ""))}
                questions.append((fields, cause_status, class_details))
            # 只存组总分的学生：合并给分计入本场总分与参与人数。
            for student_id, entries in (
                self.db.results.get_session_combined_scores(sid).items()
            ):
                student_key = str(student_id)
                if student_key not in students:
                    continue
                participants.add(student_key)
                for entry in entries.values():
                    totals[student_key] = (
                        totals.get(student_key, 0.0) + float(entry["score"])
                    )
            if participants:
                fields = {"session_id": sid, "title": session.get("session_name") or session.get("exam_name") or session.get("name") or session.get("title") or f"考试 {sid}",
                          "date": str(session.get("created_at") or "")}
                exams.append(_AssemblyExam(fields, Counter(students[s] for s in participants),
                    [(students[s], score) for s, score in totals.items()], questions))
        peer_losses = compare_exams(
            {int(s["id"]): s.get("occurred_at") or s.get("created_at") for s in sessions},
            by_item, attempts)
        members = {c: frozenset(s for s, name in students.items() if name == c) for c in classes}
        return AssemblyExamBasis(roster_counts, {
            "target_kind": chapter_target_kind(resolver, volume_id),
            "chapter_target_kinds": chapter_target_kinds(resolver, volume_id),
        }, exams, {key: loss.selected(students.keys()) for key, loss in peer_losses.items()}, members)

    def _compute_assembly_cause_availability_index(
        self,
        session_ids: Iterable[int],
    ) -> dict[tuple[int, str], dict[str, Any]]:
        """按已保存归属展示组卷错因状态与待核对等非大类原因。"""
        from backend.class_analysis import (
            ClassAnalysisStateStore, _saved_evidence_members, _step_units,
            assemble_cause_data,
        )
        from backend.report_results import resolve_result_state

        store = ClassAnalysisStateStore(self.data_root / "reports")
        index: dict[tuple[int, str], dict[str, Any]] = {}
        for session_id in session_ids:
            sid = int(session_id)
            state = store.load(sid) or {}
            for questions in self._session_error_records(sid, self.data_root / "reports").values():
                for qid in questions:
                    index[(sid, str(qid))] = {"status": "current", "reasons_by_student": {}}
            saved_questions = (state.get("cause_analysis") or {}).get("questions") or {}
            if not saved_questions:
                continue
            data = assemble_cause_data(self.db, sid, data_root=self.data_root)
            for qid, saved in saved_questions.items():
                if not isinstance(saved, dict) or not isinstance(saved.get("result"), dict):
                    continue
                status = resolve_result_state(saved, "causes")["status"]
                reasons: dict[int, str] = {}
                if (sid, str(qid)) in index:
                    continue
                index[(sid, str(qid))] = {"status": status, "reasons_by_student": reasons}
                source = saved.get("input")
                if not isinstance(source, dict) or not isinstance(source.get("evidence"), list):
                    continue
                members_by_evidence = _saved_evidence_members(data, source)
                units = _step_units(source)
                result = saved["result"]
                members: dict[str, set[str]] = {
                    "review": set(), "carry_forward": set(), "positive_only": set(),
                }
                for group in result.get("groups") or []:
                    kind = group.get("kind")
                    if kind not in ("review", "carry_forward"):
                        continue
                    refs = set(group.get("evidence_ids") or [])
                    refs.update(ref for variant in group.get("manifestations") or []
                                for ref in variant.get("evidence_ids") or [])
                    members[kind].update(units[ref][0] if ref in units else ref for ref in refs)
                for field, reason in (("uncertain_ids", "review"), ("positive_ids", "positive_only")):
                    members[reason].update(
                        units[ref][0] if ref in units else ref for ref in result.get(field) or []
                    )
                for reason in ("positive_only", "carry_forward", "review"):
                    for ref in members[reason]:
                        for student_id in members_by_evidence.get(ref, ()):
                            reasons[int(student_id)] = reason
        return index

    def _error_cause_index(
        self,
        session_ids: Iterable[int],
    ) -> dict[tuple[int, int, str], list[dict[str, Any]]]:
        """{(session_id, student_id, question_id): [{category, pattern, kind}]}。

        与报告共用已存记录读取；已有归类继续参与统计。
        """
        reports_dir = self.data_root / "reports"
        index: dict[tuple[int, int, str], list[dict[str, Any]]] = {}
        for session_id in session_ids:
            students = self._session_error_records(
                int(session_id), reports_dir,
            )
            for student_id, questions in students.items():
                for question_id, rows in questions.items():
                    key = (int(session_id), student_id, str(question_id))
                    seen = index.setdefault(key, [])
                    for row in rows:
                        signature = (row.get("kind"), row.get("category"), row.get("pattern"))
                        existing = next(
                            (item for item in seen
                             if (item.get("kind"), item.get("category"), item.get("pattern")) == signature),
                            None,
                        )
                        if existing is None:
                            existing = {name: row.get(name) for name in
                                        ("kind", "category", "pattern", "pattern_status", "step_id")}
                            if row.get("standard_cause_id"):
                                existing["standard_cause_id"] = row["standard_cause_id"]
                            existing["step_ids"] = (
                                [row["step_id"]] if row.get("step_id") else [])
                            seen.append(existing)
                        elif row.get("step_id") and row["step_id"] not in existing["step_ids"]:
                            existing["step_ids"].append(row["step_id"])
        return index

    def _session_error_records(
        self,
        session_id: int,
        reports_dir: Path,
    ) -> dict:
        """按场次复用已存归类；相关数据库提交或保存文件修改后刷新。"""
        changes = self._session_error_change_stamp(session_id)
        if changes is None:
            from backend.class_analysis import diagnosis_session_error_records

            return diagnosis_session_error_records(self.db, session_id, reports_dir, data_root=self.data_root)
        memo_key = (str(self.grading_db_path), str(self.data_root), session_id)
        with _SESSION_ERROR_LOCK:
            cached = _SESSION_ERROR_MEMO.get(memo_key)
            if cached is not None and cached[0] == changes:
                _SESSION_ERROR_MEMO.move_to_end(memo_key)
                return cached[1]
        store = persistent_entry_store(
            self.data_root / "reports" / ".training_diagnosis" / "sessions",
            max_entries=_SESSION_ERROR_MAX_ENTRIES,
            max_bytes=_SESSION_ERROR_MAX_BYTES,
            compact=True,
        )
        pkey = ("session-mechanisms-v1", session_id)
        records = store.get(pkey, changes)
        if not isinstance(records, dict):
            from backend.class_analysis import diagnosis_session_error_records

            records = diagnosis_session_error_records(self.db, session_id, reports_dir, data_root=self.data_root)
            store.put(pkey, changes, records)
        with _SESSION_ERROR_LOCK:
            _SESSION_ERROR_MEMO[memo_key] = (changes, records)
            _SESSION_ERROR_MEMO.move_to_end(memo_key)
            while len(_SESSION_ERROR_MEMO) > _SESSION_ERROR_MAX_ENTRIES:
                _SESSION_ERROR_MEMO.popitem(last=False)
        return records

    def _session_error_change_stamp(self, session_id: int) -> tuple | None:
        try:
            from path_manager import resolve_stored_file_path
            origins = self.cache_identity or (
                *_path_generation(self.grading_db_path),
                *_path_generation(self.question_bank_db_path, _QB_VERSION_DOMAINS),
            )
            session = self.db.sessions.get_grading_session(int(session_id)) or {}
            files = []
            for field in ("rubric_path", "answer_key_path"):
                try:
                    resolved = resolve_stored_file_path(session.get(field), data_root=self.data_root)
                except (OSError, RuntimeError):
                    resolved = None
                files.append(_session_error_file_state(resolved))
            state = self.data_root / "reports" / ".class_analysis" / f"{int(session_id)}.json"
            return (tuple(origins), tuple(files), _session_error_file_state(state))
        except (OSError, sqlite3.Error, TypeError, ValueError, AttributeError, KeyError):
            return None

    def _tag_projections(
        self,
        session_ids: Iterable[int],
        *,
        rubrics: Mapping[int, dict[str, Any]] | None = None,
        include_assessment: bool = True,
    ) -> dict[int, QuestionTagProjection]:
        service = QuestionTagProjectionService(
            self.question_bank_db_path,
            external_connection=self.question_bank_connection,
            data_root=self.data_root,
        )
        projections: dict[int, QuestionTagProjection] = {}
        for session_id in map(int, session_ids):
            rubric = rubrics[session_id] if rubrics is not None else self.db.results._load_session_rubric(session_id)
            projections[session_id] = service.project_session(
                grading_session_id=session_id,
                rubric=rubric,
                include_assessment=include_assessment,
            )
        return projections

    def _projected_tag_evidence(
        self,
        *,
        student_ids: Iterable[str],
        session_ids: Iterable[int],
        projection_by_session: Mapping[int, QuestionTagProjection],
        include_diagnostics: bool = True,
        assessment_rows=None,
        usable_imports_only: bool = False,
    ) -> list[dict[str, Any]]:
        # The repository's empty filter means all exams. Here the resolved
        # range is explicit, and training evidence is merged separately.
        session_ids = tuple(session_ids)
        if not session_ids:
            return []
        projected_by_item = {
            (session_id, item.item_ref): item
            for session_id, projection in projection_by_session.items()
            for item in projection.items
        }
        extra = {} if include_diagnostics else {"include_diagnostics": False}
        rows = (self.db.results.get_active_assessment_evidence(
            student_ids=tuple(student_ids), session_ids=session_ids, usable_imports_only=usable_imports_only, **extra)
            if assessment_rows is None else assessment_rows)
        from backend.scan_grading.grading_completeness import combined_scoring_groups

        combined_members: dict[int, dict[str, str]] = {}
        result: list[dict[str, Any]] = []
        for row in rows:
            key = (
                int(row.get("session_id") or 0),
                str(row.get("question_id") or ""),
            )
            projected = projected_by_item.get(key)
            if projected is None or not projected.is_graph_eligible:
                continue
            enriched = dict(row) if include_diagnostics else row
            sid = int(row.get("session_id") or 0)
            members = combined_members.get(sid)
            if members is None:
                rubric_doc = self.db.results._load_session_rubric(sid)
                rubric = (
                    rubric_doc.get("rubric")
                    if isinstance(rubric_doc, dict)
                    and isinstance(rubric_doc.get("rubric"), dict)
                    else rubric_doc
                )
                members = {
                    str(member): str(group["group_id"])
                    for group in combined_scoring_groups(
                        rubric if isinstance(rubric, dict) else {}
                    )
                    for member in group["question_ids"]
                }
                combined_members[sid] = members
            group_id = members.get(str(row.get("question_id") or ""))
            if group_id:
                enriched["combined_group_id"] = group_id
            enriched["bank_question_id"] = projected.bank_question_id
            enriched["source_practice_metadata"] = projected.source_practice_metadata
            from question_bank.solution_evidence.part_assessments import (
                exam_assessment_state,
            )
            enriched["assessment"] = exam_assessment_state(projected.assessment, row.get("assessment_state") or {},
                teacher_final=row.get("teacher_final_revision") is not None,
                teacher_score=float(row["score_awarded"]) if row.get("teacher_final_revision") is not None else None)
            teacher_records = _teacher_step_records(projected, row)
            if row.get('diagnosis_source') == 'import_diagnosis':
                from backend.score_import.evidence import projected_observations
                observations = projected_observations(projected, row)
                enriched['point_observations'] = observations
                enriched['target_contributions'] = _step_target_contributions(projected, [], observations=observations)
                enriched['assessment'].update(granularity='step', reason='import_answer_diagnosis',
                    eligible=bool(observations), evidence_weight=1.0)
            elif row.get("teacher_final_revision") is None or teacher_records is not None:
                records = teacher_records if teacher_records is not None else (row.get("assessment_state") or {}).get("step_assessments")
                observations = _step_point_observations(projected, records)
                contributions = _step_target_contributions(projected, records, observations=observations)
                if observations is not None:
                    enriched["point_observations"] = observations
                    enriched["target_contributions"] = contributions
                    if observations or any(isinstance(r, Mapping) and r.get("learning_impact") in {"local", "method", "unknown"}
                                           for r in (records or [])):
                        enriched["assessment"]["point_observations_available"] = True
                    enriched["assessment"].update(_local_loss_assessment(projected, records, row.get("score_awarded")))
                elif contributions:
                    enriched["target_contributions"] = contributions
                if teacher_records is not None:
                    enriched["assessment"].update(
                        granularity="step", reason="teacher_step_review", eligible=True,
                    )
                elif (not observations and not contributions and not projected.is_single_result
                      and enriched["assessment"].get("granularity") == "part"):
                    # A total for several independent points cannot locate
                    # which point failed. Keep its overall mastery input.
                    enriched["assessment"].update(
                        granularity="whole_question", reason="part_total_without_step_attribution",
                        evidence_weight=1.0 / max(len(projected.tags.get("knowledge_point", ())), 1),
                    )
            elif projected.is_single_result and enriched["assessment"].get("granularity") == "part":
                # The teacher's final score already judges the sole result;
                # superseded AI steps remain unused, even when they disagree.
                enriched["assessment"].update(
                    reason="teacher_final_single_result", evidence_weight=1.0,
                )
            else:
                # A teacher's final total does not supply new per-step facts.
                # Do not reintroduce the superseded AI step scores.
                enriched["assessment"].update(
                    granularity="whole_question", reason="teacher_final_without_step_attribution",
                    evidence_weight=1.0 / max(len(projected.tags.get("knowledge_point", ())), 1),
                )
            if row.get("teacher_final_max_score") is not None:
                enriched["full_score"] = row["teacher_final_max_score"]
            enriched["question_tags"] = {
                tag_type: list(values)
                for tag_type, values in projected.tags.items()
            } if include_diagnostics else projected.tags
            result.append(enriched)
        return sorted(
            result,
            key=lambda row: (
                int(row.get("session_id") or 0),
                int(row.get("student_id") or 0),
                str(row.get("question_id") or ""),
                int(row.get("result_id") or 0),
            ),
        )

    def _resolve_sessions(
        self,
        exam_scope: Mapping[str, Any],
        warnings: list[str],
    ) -> list[dict[str, Any]]:
        active = {
            int(item["id"]): item
            for item in self.db.sessions.list_grading_sessions()
            if not item.get("is_deleted")
        }
        mode = str(exam_scope.get("mode") or "current")
        requested = _int_list(exam_scope.get("session_ids"))
        if mode == "cross_exam":
            ids = sorted(active)
        elif mode == "manual":
            ids = [session_id for session_id in requested if session_id in active]
        elif mode == "current":
            if requested:
                ids = [requested[0]] if requested[0] in active else []
            else:
                ids = [max(active)] if active else []
        else:
            raise ValueError(f"unsupported exam scope mode: {mode}")
        missing = [session_id for session_id in requested if session_id not in active]
        if missing:
            warnings.append(f"已忽略不存在或已删除的考试：{', '.join(map(str, missing))}")
        if not ids:
            warnings.append("未选择可用考试。")
        return [active[session_id] for session_id in ids]

    def _resolve_students(
        self,
        scope: Mapping[str, Any],
        warnings: list[str],
    ) -> list[dict[str, Any]]:
        all_students = self.db.students.list_students()
        by_id = {str(item["id"]): item for item in all_students}
        mode = str(scope.get("mode") or "student")
        requested = _text_list(scope.get("student_ids"))
        if mode in {"student", "selected"}:
            selected = [by_id[student_id] for student_id in requested if student_id in by_id]
            missing = [student_id for student_id in requested if student_id not in by_id]
            if missing:
                warnings.append(f"已忽略不存在的学生：{', '.join(missing)}")
        elif mode == "class":
            class_id = str(scope.get("class_id") or scope.get("class_name") or "").strip()
            selected = [
                item
                for item in all_students
                if not class_id or str(item.get("class_name") or "") == class_id
            ]
            if requested:
                requested_set = set(requested)
                selected = [item for item in selected if str(item["id"]) in requested_set]
        else:
            raise ValueError(f"unsupported student scope mode: {mode}")
        if not selected:
            warnings.append("未选择可用学生。")
        return selected

    def _score_rates(
        self,
        students: list[dict[str, Any]],
        session_ids: list[int],
    ) -> dict[str, float | None]:
        student_id_by_code = {
            str(item.get("student_code") or ""): str(item["id"])
            for item in students
        }
        totals: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
        for session_id in session_ids:
            for result in self.db.results.get_session_results(session_id):
                student_id = student_id_by_code.get(str(result.get("student_code") or ""))
                if student_id is None:
                    continue
                totals[student_id][0] += _number(result.get("student_score"))
                totals[student_id][1] += _number(result.get("total_score"))
        fallback = {
            str(item["student_id"]): _number(item.get("avg_score_rate")) / 100
            for item in self.db.results.get_active_student_score_rates()
        }
        return {
            str(student["id"]): (
                round(totals[str(student["id"])][0] / totals[str(student["id"])][1], 4)
                if totals[str(student["id"])][1] > 0
                else fallback.get(str(student["id"]))
            )
            for student in students
        }

_GRADING_VERSION_DOMAINS = ("results",)
_QB_VERSION_DOMAINS = ("materials", "training_records")
# _recent_question_ids also reads training_ops (personalized_paper_items,
# training_submissions, training_assessment_runs), so the assembly cache keys
# on all three question-bank domains.
_ASSEMBLY_QB_VERSION_DOMAINS = ("materials", "training_ops", "training_records")
_ASSEMBLY_RECENT_CACHE: OrderedDict[tuple, frozenset] = OrderedDict()
_ASSEMBLY_RECENT_LOCK = threading.Lock()
_ASSEMBLY_RECENT_CACHE_LIMIT = 32


def _path_generation(path: Path, domains: tuple[str, ...] = _GRADING_VERSION_DOMAINS) -> tuple[str, ...]:
    """Cache identity for a database file: resolved path plus per-category
    data versions when triggers cover the schema, else file identity and the
    commit generation (``PRAGMA data_version`` monitor) so real commits
    invalidate while read-only opens and checkpoints do not."""

    versions = data_version_token(path, *domains, include_file_identity=True)
    if versions is not None:
        return str(versions[0]), "dv", ";".join(str(version) for version in versions[1:])
    source = Path(path).resolve(strict=False)
    try:
        stat = source.stat()
        identity = f"{stat.st_dev}:{stat.st_ino}"
    except OSError:
        identity = "missing"
    return (
        str(source),
        f"identity:{identity}",
        f"commits:{commit_generation(source)}",
    )


def _path_change_signature(path: Path) -> object:
    """Persisted-entry change marker: every domain version when covered,
    else the file stamp it replaces."""

    versions = data_versions(Path(path).resolve(strict=False))
    if versions is not None:
        return ("dv", tuple(sorted(versions.items())))
    return database_change_stamp(path)


def _dir_generation(path: Path) -> tuple[str, ...]:
    """目录改动通知：文件名集合 + 最新修改时间，用于 .class_analysis 状态目录。"""
    source = Path(path).resolve(strict=False)
    try:
        entries = sorted(
            (item.name, item.stat().st_mtime_ns)
            for item in source.glob("*.json")
        )
    except OSError:
        return (str(source), "missing")
    if not entries:
        return (str(source), "empty")
    names = ",".join(name for name, _ in entries)
    newest = max(mtime for _, mtime in entries)
    return (str(source), f"{len(entries)}:{names}:{newest}")


def _session_error_file_state(path: Path | None) -> tuple:
    """(path, dev, ino, size, mtime_ns) identity for one evidence file."""
    if path is None:
        return ("none",)
    try:
        info = Path(path).stat()
        return (str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    except OSError:
        return (str(path), "missing")


_SESSION_ERROR_MEMO: OrderedDict[tuple, tuple] = OrderedDict()
_SESSION_ERROR_LOCK = threading.Lock()


def _safe_int(value: object) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _actionable_reasons(value: object) -> list[str]:
    text = str(value or "").replace("；", ";")
    return [
        item
        for item in _unique(part.strip() for part in text.split(";"))
        if item and item not in GENERIC_ERROR_REASONS
    ]


def _int_list(value: object) -> list[int]:
    values = value if isinstance(value, Iterable) and not isinstance(value, (str, bytes, Mapping)) else [value]
    result: list[int] = []
    for item in values:
        try:
            number = int(item)
        except (TypeError, ValueError):
            continue
        if number not in result:
            result.append(number)
    return result


def _text_list(value: object) -> list[str]:
    values = value if isinstance(value, Iterable) and not isinstance(value, (str, bytes, Mapping)) else [value]
    return _unique(str(item or "").strip() for item in values if str(item or "").strip())


def _unique(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
    return result


def _number(value: object) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _teacher_step_records(projected: Any, row: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Use only the teacher steps attached to the current final-score revision."""
    review = (row.get("assessment_state") or {}).get("teacher_review")
    if not isinstance(review, Mapping) or row.get("teacher_final_revision") is None:
        return None
    if review.get("revision") != row.get("teacher_final_revision") or review.get("scan_batch_id") != row.get("teacher_final_scan_batch_id"):
        return None
    records = review.get("steps")
    expected = getattr(projected, "steps", ())
    if not isinstance(records, list) or not expected or len(records) != len(expected):
        return None
    if review.get("score_awarded") != row.get("score_awarded"):
        return None
    normalized = []
    for step in expected:
        matches = [record for record in records if isinstance(record, Mapping)
                   and record.get("step_id") == step.get("step_id")
                   and (not step.get("part_id") or record.get("part_id") == step.get("part_id"))]
        if len(matches) != 1:
            return None
        record = matches[0]
        awarded, maximum = _number(record.get("score_awarded")), _number(step.get("step_score"))
        if maximum <= 0 or not awarded.is_integer() or awarded < 0 or awarded > maximum:
            return None
        if record.get("max_score") != maximum or set(record.get("evidence_point_ids") or []) != set(step.get("evidence_point_ids") or []):
            return None
        normalized.append({**record, "achievement": "full" if awarded == maximum else "none"})
    if sum(_number(record.get("score_awarded")) for record in normalized) != row.get("score_awarded"):
        return None
    return normalized


def _observed_step_points(
    projected: Any, step_assessments: object,
) -> dict[str, tuple[float, float, str | None]] | None:
    """Resolve frozen points and their dependencies without counting missing evidence as failure."""
    points = getattr(projected, "evidence_points", None) or {}
    if not points or not isinstance(step_assessments, list) or not step_assessments:
        return None
    states: dict[str, tuple[float, float]] = {}
    impacts: dict[str, str] = {}
    for step in getattr(projected, "steps", ()):
        matches = [entry for entry in step_assessments if isinstance(entry, Mapping)
                   and str(entry.get("step_id") or "") == str(step.get("step_id") or "")
                   and (not entry.get("part_id") or not step.get("part_id")
                        or str(entry["part_id"]) == str(step["part_id"]))]
        if len(matches) != 1:
            continue
        record = matches[0]
        ids = list(dict.fromkeys(pid for pid in step.get("evidence_point_ids", ()) if pid in points))
        if not ids:
            continue
        score = _number(step.get("step_score"))
        achievement = str(record.get("achievement") or "").lower()
        if achievement in {"full", "equivalent"}:
            value = 1.0
        elif achievement == "none":
            # 沿用前步错误结果而判 none、但本步方法正确的步骤按达成计入。
            value = 1.0 if record.get("carried_error_from") else 0.0
        elif achievement == "partial" and len(ids) == 1:
            value = 0.5
        elif achievement == "partial" and score > 0:
            value = min(max(_number(record.get("score_awarded")) / score, 0.0), 1.0)
        else:
            continue
        for pid in ids:
            states[pid] = (value, score / len(ids))
            if achievement == "none" and record.get("learning_impact") in {"local", "method", "unknown"}:
                impacts[pid] = record["learning_impact"]
    observed = {}
    for pid, (achieved, score) in states.items():
        if achieved < 1.0 and any(states.get(dep, (None,))[0] != 1.0
                                  for dep in points[pid].get("depends_on", ())):
            continue
        observed[pid] = (achieved, score, impacts.get(pid))
    return observed


def _step_point_observations(projected: Any, step_assessments: object) -> list[dict[str, Any]] | None:
    """Allocate scored points to linked mastery targets."""
    points = _observed_step_points(projected, step_assessments)
    if points is None:
        return None
    links = getattr(projected, "point_links", None) or {}
    observed = []
    for pid, (achieved, score, impact) in points.items():
        direct = [link for link in links.get(pid, ())
                  if link.get("role") == "direct" and link.get("resolution_status") == "resolved"
                  and link.get("stable_key") and _number(link.get("weight")) > 0]
        if direct:
            observed.append((pid, achieved, score, impact, direct))
    return [{"point_id": pid, "stable_key": str(link["stable_key"]),
             "achieved": achieved, "weight": float(link["weight"]) / len(observed),
             "score_weight": score * float(link["weight"]),
             **({"learning_impact": impact} if impact is not None else {})}
            for pid, achieved, score, impact, direct in observed for link in direct]


def _local_loss_assessment(projected: Any, records: object, awarded: object) -> dict[str, Any]:
    """Classify the purpose of an authoritative loss, without changing its score."""
    if not isinstance(records, list) or not records:
        return {}
    selected = []
    for step in getattr(projected, "steps", ()):
        matches = [r for r in records if isinstance(r, Mapping)
                   and str(r.get("step_id") or "") == str(step.get("step_id") or "")
                   and (not r.get("part_id") or not step.get("part_id") or r["part_id"] == step["part_id"])]
        if len(matches) != 1:
            return {}
        selected.append((step, matches[0]))
    if not selected or abs(sum(_number(r.get("score_awarded")) for _, r in selected) - _number(awarded)) > 1e-6:
        return {}  # An unallocated deduction is not silently declared local.
    by_step = {(str(s.get("part_id") or ""), str(s.get("step_id") or "")): r for s, r in selected}
    def local(step, record, seen):
        key = (str(step.get("part_id") or ""), str(record.get("step_id") or ""))
        if key in seen or record.get("achievement") != "none":
            return False
        carried = record.get("carried_error_from")
        if carried:
            previous = by_step.get((key[0], str(carried)))
            return bool(previous and local(step, previous, seen | {key}))
        return record.get("learning_impact") == "local"
    failed, local_ids = set(), set()
    all_local = True
    for step, record in selected:
        if record.get("achievement") in {"full", "equivalent"}:
            continue
        ids = set(step.get("evidence_point_ids") or ())
        failed.update(ids)
        is_local = local(step, record, set())
        all_local = all_local and is_local
        if is_local:
            local_ids.update(ids)
    if not failed:
        return {}
    # Part identities come from the same frozen point metadata as recommendation.
    observations = (getattr(projected, "source_practice_metadata", None) or {}).get("practice_observations_by_key", {})
    local_parts = set()
    for entries in observations.values():
        for part in entries:
            lost = {str(p.get("evidence_point_id") or "") for p in part.get("evidence_points", ())} & failed
            if lost and lost <= local_ids:
                local_parts.add(str(part.get("part_id") or ""))
    return {"loss_scope": "local_only" if all_local else "mixed" if local_ids else "other",
            "local_loss_parts": sorted(local_parts)}


def _step_target_contributions(
    projected: Any,
    step_assessments: object,
    *, observations=...,
) -> dict[str, tuple[float, float]]:
    """Per-step achievement allocated to evidence-linked targets.

    Returns ``{stable_key: (score_sum, full_score_sum)}``; empty when the item
    has no step-level snapshot or no recorded step assessments.
    """
    if observations is ...:
        observations = _step_point_observations(projected, step_assessments)
    if observations is not None:
        totals: dict[str, list[float]] = {}
        for item in observations:
            bucket = totals.setdefault(item["stable_key"], [0.0, 0.0])
            bucket[0] += item["achieved"] * item["score_weight"]
            bucket[1] += item["score_weight"]
        return {key: (values[0], values[1]) for key, values in totals.items()}
    steps = getattr(projected, "steps", None) or ()
    step_targets = getattr(projected, "step_targets", None) or {}
    if not steps or not isinstance(step_assessments, list):
        return {}
    records = [
        entry for entry in step_assessments if isinstance(entry, Mapping)
    ]
    result: dict[str, list[float]] = {}
    for step in steps:
        step_id = str(step.get("step_id") or "")
        step_part = str(step.get("part_id") or "")
        record = None
        for entry in records:
            if str(entry.get("step_id") or "") != step_id:
                continue
            entry_part = str(entry.get("part_id") or "")
            if entry_part and step_part and entry_part != step_part:
                continue
            record = entry
            break
        step_score = _number(step.get("step_score"))
        if record is None or step_score <= 0:
            continue
        achievement = str(record.get("achievement") or "").lower()
        awarded = _number(record.get("score_awarded"))
        covered = step.get("evidence_point_ids") or []
        if achievement in {"full", "equivalent"}:
            achieved = 1.0
        elif achievement == "none":
            # 沿用前步错误结果而判 none、但本步方法正确的步骤按达成计入。
            achieved = 1.0 if record.get("carried_error_from") else 0.0
        elif achievement == "partial":
            achieved = 0.5 if len(covered) == 1 else min(max(awarded / step_score, 0.0), 1.0)
        else:
            achieved = min(max(awarded / step_score, 0.0), 1.0)
        for stable_key in step_targets.get(step_id, ()):
            bucket = result.setdefault(str(stable_key), [0.0, 0.0])
            bucket[0] += achieved * step_score
            bucket[1] += step_score
    return {key: (value[0], value[1]) for key, value in result.items()}


__all__ = ["DiagnosisProfileService"]
