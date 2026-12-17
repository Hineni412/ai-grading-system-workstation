from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any

from question_bank.current_knowledge import CurrentKnowledgeResolver
from question_bank.question_types import is_training_target, question_type_key, target_kind_for_key
from question_bank.mastery.model import (
    MasteryModel, MasteryParameters, build_exam_observations, classify_evidence, lineage, week_of, method_observations,
)
from question_bank.stored_json import load_stored_json

_CHINA_TIMEZONE = timezone(timedelta(hours=8))
CURRENT_MASTERY_PARAMETERS = MasteryParameters()
DEFAULT_REFERENCE_DIFFICULTY = 4.0
_BANK_PRIOR_WEIGHT = 2
_PRIORITY_MAX_DIFFICULTY = 4.5
_PRIORITY_OVERALL_PROBABILITY = 0.60
TREND_LAST_ERROR = "最近一次出错"
TREND_JUST_RIGHT = "最近做对了"
TREND_STREAK_TEMPLATE = "最近 {streak} 次全对 ↑"
_STREAK_PREFIX, _, _STREAK_SUFFIX = TREND_STREAK_TEMPLATE.partition("{streak}")


def recent_trend_improved(trend: str | None) -> bool:
    if not trend:
        return False
    if trend == TREND_JUST_RIGHT:
        return True
    return (trend.startswith(_STREAK_PREFIX) and trend.endswith(_STREAK_SUFFIX)
            and trend[len(_STREAK_PREFIX):-len(_STREAK_SUFFIX)].isdigit())


@dataclass(frozen=True, slots=True)
class TrainingEvidence:
    evidence_id: str
    stable_key: str
    occurred_at: datetime
    achieved_points: float
    total_points: float
    part_difficulty: float | None = None
    evidence_weight: float = 1.0
    difficulty_weight: float = 1.0
    item_key: tuple = ()
    activity: tuple = ()
    source_id: str = ""
    display_name: str = ""
    learning_impact: str | None = None
    practice_part: dict | None = None
    response_key: tuple = ()
    observed_step: bool = False
    type_keys: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class CurrentMastery:
    stable_key: str
    display_name: str
    status: str
    value: float | None
    evidence_count: int
    effective_weight: float
    parameter_version: str
    reason: str | None = None
    contributing_student_count: int = 1
    exam_evidence_count: int = 0
    training_evidence_count: int = 0
    evidence_contributions: tuple[tuple[str, float, float], ...] = ()
    direct_evidence_count: int = 0
    precise_training_evidence_count: int = 0
    interval_low: float | None = None
    interval_high: float | None = None
    tier: str = "insufficient"
    observation_count: int = 0
    full_correct_count: int = 0
    recent_trend: str | None = None
    tier_counts: tuple[tuple[str, int], ...] = ()
    logit_mean: float | None = None
    logit_sd: float | None = None
    difficulty_slope: float | None = None
    reference_difficulty: float | None = None
    focus_priority: str | None = None
    response_counts: dict[str, int] | None = None

    def __reduce__(self):
        # Positional construction beats the per-field dataclass pickle protocol;
        # this object is serialized tens of thousands of times per snapshot.
        return (CurrentMastery, (
            self.stable_key, self.display_name, self.status, self.value,
            self.evidence_count, self.effective_weight, self.parameter_version,
            self.reason, self.contributing_student_count, self.exam_evidence_count,
            self.training_evidence_count, self.evidence_contributions,
            self.direct_evidence_count, self.precise_training_evidence_count,
            self.interval_low, self.interval_high, self.tier,
            self.observation_count, self.full_correct_count, self.recent_trend,
            self.tier_counts, self.logit_mean, self.logit_sd, self.difficulty_slope,
            self.reference_difficulty, self.focus_priority, self.response_counts,
        ))

    def to_dict(self) -> dict[str, object]:
        return {
            "display_name": self.display_name,
            "status": self.status,
            "value": self.value,
            "evidence_count": self.evidence_count,
            "effective_weight": self.effective_weight,
            "parameter_version": self.parameter_version,
            "reason": self.reason,
            "contributing_student_count": self.contributing_student_count,
            "exam_evidence_count": self.exam_evidence_count,
            "training_evidence_count": self.training_evidence_count,
            "interval_low": self.interval_low,
            "interval_high": self.interval_high,
            "tier": self.tier,
            "observation_count": self.observation_count,
            "full_correct_count": self.full_correct_count,
            "recent_trend": self.recent_trend,
            "response_counts": self.response_counts,
            "tier_counts": dict(self.tier_counts),
            "logit_mean": self.logit_mean,
            "logit_sd": self.logit_sd,
            "difficulty_slope": self.difficulty_slope,
            "reference_difficulty": self.reference_difficulty,
            "focus_priority": self.focus_priority,
        }


def response_counts(records):
    """Count eligible parts once, even when several linked points were lost."""
    parts, lost, exams, training, failed = set(), set(), set(), set(), set()
    for row in records:
        activity = row["activity"]
        (exams if row["source"] == "exam" else training).add(activity)
        part = (activity, row.get("response_key") or row.get("qkey") or row["item"][:2])
        parts.add(part)
        if row["y"] < 1:
            lost.add(part)
            failed.add(activity)
    return dict(parts=len(parts), lost_parts=len(lost), exams=len(exams), failed_exams=len(failed & exams),
                trainings=len(training), failed_trainings=len(failed & training))


def _semester_roots(volume_id):
    from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog

    return next(({str(chapter["knowledge_id"]) for chapter in volume["chapters"]}
                 for volume in load_curriculum_catalog()["volumes"] if volume["id"] == volume_id), None)


def observations_through(observations, cutoff):
    if cutoff is None:
        return observations
    return [observation for observation in observations
            if not isinstance(observation.get("occurred_at"), datetime) or observation["occurred_at"] <= cutoff]


def _valid_difficulty(value):
    number = _optional_number(value)
    return number if number is not None and 1 <= number <= 10 else None


def representative_difficulties(observations, parent, bank_difficulties):
    """Pool distinct exam items over the whole semester population."""
    observed = set()
    exams = defaultdict(dict)
    for row in observations:
        observed.update(row["links"])
        if row.get("source") != "exam":
            continue
        difficulty = _valid_difficulty(row.get("observed_difficulty", row["d"]))
        if difficulty is None:
            continue
        for key in row["links"]:
            items = exams[key]
            items[row["item"]] = min(items.get(row["item"], difficulty), difficulty)

    children = defaultdict(set)
    for key in observed:
        for child, ancestor in pairwise(lineage(key, parent)):
            children[ancestor].add(child)

    references = {}
    keys = observed | children.keys() | bank_difficulties.keys()
    for key in sorted(keys, key=lambda key: (-len(lineage(key, parent)), key)):
        child_references = [references[child] for child in sorted(children[key]) if child in references]
        if child_references:
            reference = math.fsum(child_references) / len(child_references)
        else:
            items = exams[key]
            count = len(items)
            prior = bank_difficulties.get(key)
            if count >= 3:
                reference = median(items.values())
            elif prior is None:
                reference = DEFAULT_REFERENCE_DIFFICULTY
            else:
                exam_weight = count * median(items.values()) if items else 0.0
                reference = (exam_weight + _BANK_PRIOR_WEIGHT * prior) / (count + _BANK_PRIOR_WEIGHT)
        references[key] = min(6.0, max(3.0, reference))
    return references


def mastery_fit_basis(inputs, *, cutoff=None, observed_only=False):
    """Compare numerical inputs independent of their order and presentation metadata."""
    week, parameters, _, volume, observations, nodes, relations = inputs[:7]
    observations = observations_through(observations, cutoff)
    if not observations:
        return None
    parent = {child: ancestor for child, ancestor, kind in relations if kind == "parent"}
    identities = {key for observation in observations for key in observation["links"]}
    paths = {key: tuple(lineage(key, parent)) for key in identities}
    if not observed_only:
        roots = _semester_roots(volume)
        if roots is None:
            roots = {path[-1] for path in paths.values()}
        for key, _name in nodes:
            path = tuple(lineage(key, parent))
            if path[-1] in roots:
                paths[key] = path
    evidence = Counter(
        (row["student"], row["item"], row["activity"], row.get("qkey"), row.get("response_key"), row.get("source"),
         row.get("occurred_at"), row["week"], row["d"], row["y"],
         tuple(sorted(row["links"].items())), tuple(sorted(row.get("neutral_targets", ()))))
        for row in observations
    )
    prediction_week = parameters.prediction_week(cutoff) if cutoff else (week if parameters.varies_by_week else None)
    bank_difficulties = inputs[8] if len(inputs) > 8 else {}
    references = representative_difficulties(observations, parent, bank_difficulties)
    return (parameters.fit_parameters, prediction_week, paths, evidence,
            {key: references.get(key, DEFAULT_REFERENCE_DIFFICULTY) for key in paths})


def refresh_mastery_values(values, observations, resolver, parameters):
    """Apply current labels to estimates with a matching fit and tier basis."""
    training_names = {}
    for row in reversed(observations):
        for key, name in row.get("display_names", {}).items():
            if name:
                training_names[row["student"], key] = name
    names = {node.stable_key: node.display_name for node in resolver.nodes}
    updated = {}
    for (student, key), value in values.items():
        name = names.get(key, training_names.get((student, key), key))
        if name == value.display_name and parameters.version == value.parameter_version:
            continue
        if parameters.version != value.parameter_version:
            return None
        updated[student, key] = replace(value, display_name=name)
    return {**values, **updated} if updated else values


class CurrentMasteryCalculator:
    """Compute the sole current mastery formula for current core identities."""

    def __init__(
        self,
        db_path: Path,
        resolver: CurrentKnowledgeResolver,
        *,
        parameters: MasteryParameters | None = CURRENT_MASTERY_PARAMETERS,
        clock: Callable[[], datetime] | None = None,
        data_root: Path | None = None,
        semester_mastery: Callable | None = None,
        read_connection: sqlite3.Connection | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.data_root = Path(data_root) if data_root is not None else self.db_path.parent.parent
        self.resolver = resolver
        self.parameters = parameters
        self.semester_mastery = semester_mastery
        self.read_connection = read_connection
        self.clock = clock or (lambda: datetime.now(UTC))

    def calculate(
        self, profile: Mapping[str, Any], *,
        exclude_training_evidence_ids: frozenset[str] = frozenset(),
        allowed_student_ids: frozenset[str] | None = None,
        evidence_until: datetime | None = None,
        as_of: datetime | None = None,
        include_unobserved: bool = True,
        prepared_observations: list | None = None,
        bank_difficulties: Mapping[str, float] | None = None,
        target_keys: frozenset[str] = frozenset(),
    ) -> dict[tuple[str, str], CurrentMastery]:
        if self.parameters is None:
            raise ValueError("current mastery parameters are unavailable")
        as_of = self.clock() if as_of is None else as_of
        if not isinstance(as_of, datetime) or as_of.tzinfo is None:
            raise ValueError("mastery clock must include a timezone")
        if self.semester_mastery is not None:
            selected = allowed_student_ids if allowed_student_ids is not None else frozenset(str(s["student_id"]) for s in profile.get("students", []))
            extra = {"evidence_until": evidence_until} if evidence_until is not None else {}
            if not include_unobserved:
                extra["include_unobserved"] = False
            if target_keys:
                extra["target_keys"] = target_keys
            all_values = self.semester_mastery(profile, exclude_training_evidence_ids=exclude_training_evidence_ids,
                                              as_of=as_of, parameters=self.parameters,
                                              allowed_student_ids=selected, **extra)
            return {identity: item for identity, item in all_values.items()
                    if identity[0] in selected and (not target_keys or identity[1] in target_keys)}
        observations = self._calculation_observations(profile, exclude_training_evidence_ids,
            evidence_until, prepared_observations)
        if not observations:
            return {}
        # Never fit a page's selected students: the supplied snapshot determines
        # the population; allowed_student_ids only filters the result.
        parent, model = self._fit_model(observations)
        if bank_difficulties is None:
            bank_difficulties = self.bank_difficulty_medians()
        references = representative_difficulties(observations, parent, bank_difficulties)
        paths = {}

        def path_for(key):
            if key not in paths:
                paths[key] = lineage(key, parent)
            return paths[key]

        counts = defaultdict(list)
        direct = defaultdict(list)
        for observation in observations:
            nodes = set()
            for key in observation["links"]:
                direct[observation["student"], key].append(observation)
                nodes.update(path_for(key))
            for key in nodes:
                counts[observation["student"], key].append(observation)
        # Include prior estimates for this semester's unobserved nodes, without
        # expanding each student to every textbook volume in the catalogue.
        if include_unobserved:
            roots = {path_for(key)[-1] for o in observations for key in o["links"]}
            volume_id = (profile.get("exam_scope") or {}).get("curriculum_volume_id")
            semester_roots = _semester_roots(volume_id) if volume_id else None
            if semester_roots is not None:
                roots = semester_roots
            active_keys = [node.stable_key for node in self.resolver.nodes if path_for(node.stable_key)[-1] in roots]
            for student in {o["student"] for o in observations}:
                for key in active_keys:
                    counts.setdefault((student, key), [])
        result = {}
        parameter_version = self.parameters.version
        week = week_of(as_of)
        difficulty_slope = model.difficulty_slope
        for (student, key), records in sorted(counts.items()):
            if allowed_student_ids is not None and student not in allowed_student_ids:
                continue
            if target_keys and key not in target_keys:
                continue
            node = self.resolver.node(key)
            trend = None
            correct_streak = failed_activities = 0
            if records:
                activities = defaultdict(list)
                neutral_activities = set()
                for o in sorted(records, key=lambda o: (o["occurred_at"], str(o["activity"]))):
                    activities[o["activity"]].append(o["y"] == 1)
                    if any(key in path_for(k) for k in o.get("neutral_targets", ())):
                        neutral_activities.add(o["activity"])
                perfect = [all(v) for activity, v in activities.items()
                           if not (activity in neutral_activities and all(v))]
                failed_activities = perfect.count(False)
                correct_streak = next((i for i, v in enumerate(reversed(perfect)) if not v), len(perfect))
                if perfect and not perfect[-1] and any(perfect[:-1]):
                    trend = TREND_LAST_ERROR
                elif correct_streak and failed_activities:
                    trend = (TREND_STREAK_TEMPLATE.format(streak=correct_streak)
                             if correct_streak >= 2 else TREND_JUST_RIGHT)
                exam_activities = {(o["activity"], o.get("qkey", o["item"])) for o in records if o["source"] == "exam"}
                training_activities = {(o["activity"], o["item"][:2]) for o in records if o["source"] == "training"}
            else:
                exam_activities = training_activities = ()
            direct_records = direct.get((student, key), ())
            reference = references.get(key, DEFAULT_REFERENCE_DIFFICULTY)
            calculated = model.estimate(student, key, week, reference)
            full_correct = sum(o["y"] == 1 for o in records)
            tier, reason = classify_evidence(calculated["value"], calculated["interval_low"], reference,
                observations=len(records), full_correct=full_correct, failed_activities=failed_activities,
                correct_streak=correct_streak)
            focus_priority = None
            if tier in {"weak", "unsteady"}:
                in_reach = (reference <= _PRIORITY_MAX_DIFFICULTY
                            or model.overall_probability(student, week, reference) >= _PRIORITY_OVERALL_PROBABILITY)
                focus_priority = "priority" if in_reach else "stretch"
            result[student, key] = CurrentMastery(stable_key=key, display_name=node.display_name if node is not None else next(
                    (o.get("display_names", {}).get(key) for o in records if o.get("display_names", {}).get(key)), key),
                status="available", evidence_count=len(records), effective_weight=float(len(records)),
                parameter_version=parameter_version, exam_evidence_count=len(exam_activities),
                reference_difficulty=reference, difficulty_slope=difficulty_slope, focus_priority=focus_priority,
                training_evidence_count=len(training_activities), direct_evidence_count=len(direct_records),
                precise_training_evidence_count=sum(o["source"] == "training" for o in direct_records),
                observation_count=len(records), full_correct_count=full_correct,
                response_counts=response_counts(records) if records else None,
                recent_trend=trend, tier=tier, reason=reason, **calculated)
        return result

    def mean_values(self, profile, *, evidence_until, allowed_student_ids, target_keys,
                    prepared_observations=None):
        """Observed probabilities only; retain the full population and exact fit.

        Group means exclude unobserved identities. Covariance, intervals and
        trends do not affect the fitted probabilities and are not needed here.
        """
        observations = self._calculation_observations(profile, frozenset(), evidence_until, prepared_observations)
        if not observations:
            return {}
        parent, model = self._fit_model(observations, laplace=False)
        references = representative_difficulties(observations, parent, self.bank_difficulty_medians())
        paths = {}
        identities = set()
        for observation in observations:
            student = observation["student"]
            if student not in allowed_student_ids:
                continue
            for key in observation["links"]:
                if key not in paths:
                    paths[key] = set(lineage(key, parent)) & target_keys
                identities.update((student, target) for target in paths[key])
        week = week_of(self.clock())
        return {identity: model.probability(*identity, week,
                    reference_difficulty=references.get(identity[1], DEFAULT_REFERENCE_DIFFICULTY))
                for identity in sorted(identities)}

    def _calculation_observations(self, profile, excluded, until, prepared):
        observations = (prepared if prepared is not None else
                        self.model_observations(profile, exclude_training_evidence_ids=excluded))
        return method_observations(observations_through(observations, until))

    def _fit_model(self, observations, *, laplace=True):
        from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
        parent = {r.source_key: r.target_key for r in self.resolver.relations if r.relation_type == "parent"}
        dynamic_nodes = {str(leaf["id"]) for volume in load_curriculum_catalog()["volumes"]
                         for chapter in volume["chapters"] for section in chapter["sections"]
                         for leaf in section["knowledge_points"]}
        dynamic_nodes.update(node.stable_key for node in self.resolver.nodes if node.stable_key.startswith("sk_"))
        model = MasteryModel(parent, self.parameters,
            dynamic_nodes=dynamic_nodes)
        return parent, model.fit(observations, laplace=laplace)

    def bank_difficulty_medians(self) -> dict[str, float]:
        """Read the active bank's formula difficulties by current target identity."""
        from question_bank.solution_evidence.knowledge_links import load_point_links
        from question_bank.solution_evidence.part_assessments import direct_targets, load_profiles, reading

        if self.read_connection is None and not self.db_path.is_file():
            return {}
        with reading(self.db_path, self.read_connection) as conn:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
            if not {"questions", "question_tags"} <= tables:
                return {}
            eligible = "SELECT q.id, q.difficulty FROM questions q WHERE q.is_deleted=0"
            if "papers" in tables:
                eligible += (" AND NOT EXISTS (SELECT 1 FROM papers p WHERE p.id=q.paper_id "
                             "AND p.import_status='deleted')")
            questions = {row[0]: _valid_difficulty(row[1]) for row in conn.execute(eligible)}
            features = defaultdict(dict)
            if "question_part_difficulty_features" in tables:
                for qid, part, level in conn.execute(
                    "SELECT question_id, part_id, formula_difficulty FROM question_part_difficulty_features "
                    "WHERE is_active=1 AND formula_difficulty BETWEEN 1 AND 10"
                ):
                    if qid in questions:
                        features[qid][part] = float(level)
            ids = sorted(qid for qid, difficulty in questions.items() if difficulty is not None or qid in features)
            if not ids:
                return {}
            tags = defaultdict(list)
            for qid, value in conn.execute(
                "SELECT question_id, tag_value FROM question_tags WHERE tag_type IN ('knowledge_point', 'canonical_knowledge_id') "
                "AND question_id IN (SELECT value FROM json_each(?)) ORDER BY id", (json.dumps(ids),)
            ):
                tags[qid].append(value)
            profiles = {}
            if {"question_solution_evidence_versions", "training_criterion_versions", "training_criterion_heads",
                "effective_evidence_point_knowledge_links"} <= tables:
                for start in range(0, len(ids), 500):
                    profiles.update(load_profiles(self.db_path, ids[start:start + 500], connection=conn))
            links = load_point_links(self.db_path, [p["evidence_version_id"] for p in profiles.values()],
                                     self.resolver.release_id, connection=conn)

        resolved = {}

        def keys_for(values):
            keys = set()
            for value in values:
                if value not in resolved:
                    resolved[value] = {target.stable_key for target in self.resolver.resolve(value)}
                keys.update(resolved[value])
            return keys

        samples = defaultdict(list)
        for qid in ids:
            question_keys = keys_for(tags[qid])
            type_keys = keys_for((question_type_key(tags[qid]),))
            profile = profiles.get(qid, {})
            point_links = links.get(profile.get("evidence_version_id"), {})
            part_keys = {part["part_id"]: keys_for(direct_targets(part, point_links))
                         for part in (profile.get("evidence") or {}).get("parts", ())}
            if qid in features:
                for part, level in features[qid].items():
                    for key in type_keys | (part_keys.get(part) or question_keys):
                        samples[key].append(level)
            else:
                for key in question_keys.union(*part_keys.values()):
                    samples[key].append(questions[qid])
        return {key: median(values) for key, values in samples.items()}

    def model_observations(self, profile, *, exclude_training_evidence_ids=frozenset()):
        """Build the same exam/training observations for fitting and validation."""
        supplied = profile.get("_mastery_observations")
        observations = list(supplied if supplied is not None else self.exam_observations(profile))
        exam_scope = profile.get("exam_scope") or {}
        training = self.training_observations(exclude_evidence_ids=exclude_training_evidence_ids,
            allowed_student_ids=None,
            semester_session_ids=frozenset(int(session) for session in (profile.get("_mastery_session_times") or {})),
            curriculum_volume_id=(str(exam_scope.get("curriculum_volume_id") or "") if exam_scope.get("mode") == "semester" else None))
        grouped = {}
        for (student, key), records in training.items():
            for record in records:
                item = record.item_key or ("training", record.evidence_id)
                activity = record.activity or ("training", record.evidence_id)
                identity = student, item, activity
                observation = grouped.setdefault(identity, dict(student=student, item=item, activity=activity,
                    response_key=record.response_key,
                    source="training", occurred_at=record.occurred_at, week=week_of(record.occurred_at),
                    d=record.part_difficulty or 5.5, y=record.achieved_points/record.total_points, links={},
                    **({"learning_impact": record.learning_impact} if record.learning_impact else {})))
                observation["links"][key] = observation["links"].get(key, 0.) + record.evidence_weight
                if record.display_name:
                    observation.setdefault("display_names", {})[key] = record.display_name
        for observation in grouped.values():
            total = sum(observation["links"].values())
            observation["links"] = {key: value/total for key, value in observation["links"].items()}
        observations.extend(grouped.values())
        return method_observations(observations)

    def exam_observations(self, profile):
        rows = {}
        for student in profile.get("students", []):
            for point in student.get("weak_points", []):
                if point.get("hierarchy_kind") == "parent_summary":
                    continue
                key = point.get("knowledge_key") or point.get("knowledge_point")
                for ref in point.get("source_question_refs", []):
                    if ref.get("source_kind") == "training":
                        continue
                    identity = str(student["student_id"]), int(ref.get("session_id") or 0), str(ref.get("question_id") or "")
                    row = rows.setdefault(identity, {**ref, "student_id": identity[0], "question_tags": {"knowledge_point": []}, "point_observations": []})
                    if key not in row["question_tags"]["knowledge_point"]:
                        row["question_tags"]["knowledge_point"].append(key)
                    assessment = ref.get("assessment") or {}
                    if assessment.get("point_observations_available"):
                        row["assessment"] = {**(row.get("assessment") or {}), "point_observations_available": True}
                    for observation in assessment.get("point_observations") or []:
                        if observation not in row["point_observations"]:
                            row["point_observations"].append(observation)
                    if assessment.get("granularity") in {"part", "step"} and not assessment.get("point_observations") and not assessment.get("point_observations_available"):
                        row.setdefault("target_contributions", {})[key] = (ref.get("score_awarded"), ref.get("full_score"))
        return build_exam_observations(rows.values(), self.resolver, _session_times(profile.get("_mastery_session_times")))

    def training_observations(
        self,
        *,
        exclude_evidence_ids: frozenset[str],
        allowed_student_ids: frozenset[str] | None,
        curriculum_volume_id: str | None = None,
        semester_session_ids: frozenset[int] = frozenset(),
    ) -> dict[tuple[str, str], list[TrainingEvidence]]:
        if not self.db_path.is_file():
            raise sqlite3.OperationalError("question bank database is missing")
        uri = self.db_path.resolve(strict=True).as_uri() + "?mode=ro"
        connection = self.read_connection
        if connection is None:
            connection = sqlite3.connect(uri, uri=True)
            connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(
                """
                SELECT *
                FROM training_evidence_records
                WHERE status = 'active'
                ORDER BY student_id, stable_key, occurred_at, evidence_id
                """
            ).fetchall()
            rows = [row for row in rows if str(row["evidence_id"]) not in exclude_evidence_ids
                    and (allowed_student_ids is None or str(row["student_id"]) in allowed_student_ids)]
            if curriculum_volume_id is not None:
                # Semester belongs to the frozen training request, not to the
                # day the teacher finally publishes the marking result.
                scoped_rows = []
                volumes_by_draft: dict[str, str] = {}
                sessions_by_draft: dict[str, set[int]] = {}
                for row in rows:
                    source = json.loads(row["source_json"])
                    draft_id = str(source.get("draft_id") or "")
                    if draft_id not in volumes_by_draft:
                        volume, sessions = training_scope(connection, draft_id)
                        volumes_by_draft[draft_id] = volume
                        sessions_by_draft[draft_id] = sessions
                    if curriculum_volume_id and (volumes_by_draft[draft_id] == curriculum_volume_id or
                            (not volumes_by_draft[draft_id] and sessions_by_draft[draft_id].intersection(semester_session_ids))):
                        scoped_rows.append(row)
                rows = scoped_rows
            if not rows:
                return {}
            from question_bank.solution_evidence.knowledge_links import links_from_embedded
            from question_bank.solution_evidence.part_assessments import training_part_observations
            source_by_id = {str(row["evidence_id"]): json.loads(row["source_json"]) for row in rows
                            if "source_json" in row.keys()}
            tables = {str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            connection_criteria = {}
            refined = {}
            practice_by_evidence = {}
            material_by_item = {}
            practice_by_item = {}
            for row in rows:
                source = source_by_id.get(str(row["evidence_id"]), {})
                material_key = (source.get("paper_instance_id"), row["task_item_code"], row["criterion_version_id"])
                if material_key not in material_by_item:
                    material_by_item[material_key] = _saved_training_material(connection, row, source, tables)
                frozen_criteria, assessment = material_by_item[material_key]
                connection_criteria[str(row["evidence_id"])] = frozen_criteria
                embedded = frozen_criteria.get("solution_evidence") or {}
                observations = training_part_observations(
                    {"parts": assessment.get("parts", [])}, frozen_criteria,
                    json.loads(row["final_points_json"]), links=links_from_embedded(embedded),
                ) if frozen_criteria else None
                if observations is not None:
                    refined[str(row["evidence_id"])] = observations
                    if material_key not in practice_by_item:
                        from question_bank.recommendation.target_matching import _question_evidence_metadata
                        practice_by_item[material_key] = _question_evidence_metadata(embedded, self.resolver,
                            links=links_from_embedded(embedded))["practice_observations_by_key"]
                    practice_by_evidence[str(row["evidence_id"])] = practice_by_item[material_key]
        finally:
            if self.read_connection is None:
                connection.close()
        result: dict[tuple[str, str], list[TrainingEvidence]] = defaultdict(list)
        seen: set[tuple[str, str, str]] = set()
        for row in rows:
            if str(row["evidence_id"]) in exclude_evidence_ids:
                continue
            student_id = str(row["student_id"])
            if allowed_student_ids is not None and student_id not in allowed_student_ids:
                continue
            if str(row["evidence_id"]) in refined:
                from question_bank.question_types import is_type_key
                from question_bank.taxonomy.step_observation import release_step_index, shows_action
                atoms = refined[str(row["evidence_id"])] or []
                final = {str(p["point_id"]): p for p in json.loads(row["final_points_json"])}
                skills = defaultdict(set)
                for atom in atoms:
                    if atom["stable_key"].startswith("sk_"):
                        skills[atom["point_id"]].add(atom["stable_key"])
                for observation in atoms:
                    for stable_key in _saved_training_target_keys(self.resolver, observation["stable_key"]):
                        observation_id = f"training:{row['submission_id']}:{row['submission_revision']}:{row['task_item_code']}:{observation['part_id']}"
                        atom_id = f"{observation_id}:target:{observation['point_id']}:{stable_key}"
                        identity = (student_id, stable_key, atom_id)
                        if identity in seen:
                            continue
                        seen.add(identity)
                        part = next((p for p in practice_by_evidence.get(str(row["evidence_id"]), {}).get(stable_key, [])
                                     if p["part_id"] == observation["part_id"]), None)
                        point = final[observation["point_id"]]
                        observed_step = bool(
                            skills[observation["point_id"]] == {stable_key}
                            and part and part["response_mode"] == "process_required"
                            and point.get("learning_impact") != "unknown"
                            and (point.get("teacher_locked") or shows_action(
                                release_step_index(self.resolver), stable_key, point.get("evidence"))))
                        type_keys = {k for k in [str(row["stable_key"]), *(a["stable_key"] for a in atoms
                                     if a["part_id"] == observation["part_id"])] if is_type_key(k)}
                        result[(student_id, stable_key)].append(TrainingEvidence(
                            evidence_id=atom_id, stable_key=stable_key,
                            display_name=observation.get("display_name", ""),
                            occurred_at=_parse_datetime(row["occurred_at"]),
                            achieved_points=observation["achieved"], total_points=1,
                            learning_impact=observation.get("learning_impact"),
                            response_key=(row["task_item_code"], observation["part_id"]),
                            practice_part=part, observed_step=observed_step, type_keys=tuple(sorted(type_keys)),
                            part_difficulty=observation["difficulty"], evidence_weight=observation["weight"],
                            item_key=("training", source_by_id[str(row["evidence_id"])].get("bank_question_id"), str(row["criterion_version_id"]), observation["point_id"]),
                            activity=("training", str(row["submission_id"]), int(row["submission_revision"])), source_id=str(row["evidence_id"]),
                        ))
                continue
            frozen = connection_criteria.get(str(row["evidence_id"]), {})
            final_points = json.loads(row["final_points_json"])
            states = {str(p["point_id"]): p["state"] for p in final_points}
            impacts = {str(p["point_id"]): p.get("learning_impact") for p in final_points}
            points = frozen.get("points", [])
            for point in points:
                pid = str(point["point_id"])
                if states.get(pid) not in {"met", "not_met"}:
                    continue
                if states[pid] == "not_met" and any(states.get(dep) != "met" for dep in point.get("depends_on", [])):
                    continue
                for stable_key in _saved_training_target_keys(self.resolver, str(row["stable_key"])):
                    atom = f"training:{row['submission_id']}:{row['submission_revision']}:{row['task_item_code']}:point:{pid}"
                    identity = student_id, stable_key, atom
                    if identity in seen:
                        continue
                    seen.add(identity)
                    result[student_id, stable_key].append(TrainingEvidence(
                        evidence_id=atom, stable_key=stable_key,
                        display_name=str(source_by_id.get(str(row["evidence_id"]), {}).get("matched_name") or ""),
                        occurred_at=_parse_datetime(row["occurred_at"]),
                        achieved_points=int(states[pid] == "met"), total_points=1,
                        learning_impact=impacts.get(pid),
                        response_key=(row["task_item_code"], point.get("part_id") or ""),
                        item_key=("training", source_by_id[str(row["evidence_id"])].get("bank_question_id"), str(row["criterion_version_id"]), pid),
                        activity=("training", str(row["submission_id"]), int(row["submission_revision"])), source_id=str(row["evidence_id"])))
        return result


def training_scope(connection, draft_id):
    """The same frozen volume/legacy exam scope for observations and invalidation."""
    row = connection.execute(
        "SELECT request_json FROM personalized_recommendation_drafts WHERE draft_id=?",
        (draft_id,)).fetchone() if draft_id else None
    request = load_stored_json(row[0]) if row else {}
    scope = request.get("diagnosis", {}).get("exam_scope", {})
    return (str(scope.get("curriculum_volume_id") or request.get("config", {}).get("curriculum_volume_id") or ""),
            frozenset(int(session) for session in scope.get("session_ids", [])))


def backfill_training_scopes(connection):
    """Record legacy training scopes at initialization; drafts are immutable."""
    pending = connection.execute(
        "SELECT evidence_id,json_extract(source_json,'$.draft_id') FROM training_evidence_records "
        "WHERE status='active' AND mastery_volume_id IS NULL").fetchall()
    scopes = {}
    for evidence_id, draft_id in pending:
        if draft_id not in scopes:
            try:
                volume, sessions = training_scope(connection, str(draft_id or ""))
            except (ValueError, TypeError, AttributeError):
                continue  # The original compatibility reader still handles this record.
            scopes[draft_id] = volume, json.dumps(sorted(sessions))
        connection.execute(
            "UPDATE training_evidence_records SET mastery_volume_id=?,mastery_session_ids_json=? "
            "WHERE evidence_id=?", (*scopes[draft_id], evidence_id))


def training_scope_version(connection, volume, active_session_ids, cutoff):
    """Latest training change in the volume or a matching legacy scope, before cutoff."""
    # SQLite treats naive timestamps as UTC, while the calculator uses UTC+8.
    # Use an indexed superset, then apply the calculator's exact time contract.
    sql_time = "COALESCE(julianday(occurred_at),0)<=julianday(?,'+8 hours')"
    if connection.execute(
            "SELECT 1 FROM training_evidence_records WHERE status='active' "
            f"AND mastery_volume_id IS NULL AND {sql_time} LIMIT 1", (cutoff.isoformat(),)).fetchone():
        return None
    age = cutoff.astimezone(UTC) - datetime(1, 1, 1, tzinfo=UTC)
    microseconds = (age.days * 86400 + age.seconds) * 1_000_000 + age.microseconds
    scopes = [f"volume:{volume}", *(f"session:{sid}" for sid in sorted(active_session_ids))]
    return tuple((scope, version) for scope, version in connection.execute(
        "SELECT scopes.value,(SELECT revision FROM paper_review_training_revisions r "
        "WHERE r.scope=scopes.value AND r.occurred_us<=? ORDER BY r.occurred_us DESC LIMIT 1) "
        "FROM json_each(?) AS scopes ORDER BY scopes.key",
        (microseconds, json.dumps(scopes))) if version is not None)


def _saved_training_target_keys(resolver, stable_key: str) -> tuple[str, ...]:
    targets = resolver.resolve(stable_key)
    return tuple(dict.fromkeys(target.stable_key for target in targets)) or (stable_key,)


def _saved_training_material(connection, row, source, tables):
    if source.get("paper_instance_id") and "personalized_paper_items" in tables:
        item = connection.execute(
            "SELECT * FROM personalized_paper_items WHERE paper_instance_id=? AND task_item_code=?",
            (source["paper_instance_id"], row["task_item_code"]),
        ).fetchone()
        if item and item["criterion_version_id"] == row["criterion_version_id"]:
            snapshot = load_stored_json(item["criterion_snapshot_json"])
            recommendation = load_stored_json(item["recommendation_snapshot_json"]) if "recommendation_snapshot_json" in item.keys() else {}
            return snapshot.get("criteria", {}), recommendation.get("part_assessment") or {}
    if "training_criterion_versions" in tables:
        criterion = connection.execute(
            "SELECT question_id,criteria_json FROM training_criterion_versions WHERE version_id=?",
            (row["criterion_version_id"],),
        ).fetchone()
        question_id = source.get("bank_question_id")
        if criterion and (not question_id or int(criterion["question_id"]) == int(question_id)):
            return load_stored_json(criterion["criteria_json"]), {}
    return {}, {}


def aggregate_current_mastery(values):
    grouped = defaultdict(list)
    for (_student, key), item in values.items():
        if item.value is not None and item.observation_count > 0:
            grouped[key].append(item)
    result = {}
    for key, items in grouped.items():
        exemplar = items[0]
        tiers = {name: sum(i.tier == name for i in items) for name in ("stable", "unsteady", "weak", "insufficient")}
        # A group has a distribution of individual tiers, not a confidence
        # claim inferred from its mean probability.
        tier = max(("weak", "unsteady", "stable", "insufficient"), key=lambda t: tiers[t])
        result[key] = CurrentMastery(stable_key=key, display_name=exemplar.display_name, status="available",
            value=sum(i.value for i in items)/len(items), evidence_count=sum(i.evidence_count for i in items),
            effective_weight=sum(i.effective_weight for i in items), parameter_version=exemplar.parameter_version,
            contributing_student_count=len(items), exam_evidence_count=sum(i.exam_evidence_count for i in items),
            training_evidence_count=sum(i.training_evidence_count for i in items),
            direct_evidence_count=sum(i.direct_evidence_count for i in items),
            observation_count=sum(i.observation_count for i in items), full_correct_count=sum(i.full_correct_count for i in items),
            interval_low=sum(i.interval_low for i in items if i.interval_low is not None)/len(items),
            interval_high=sum(i.interval_high for i in items if i.interval_high is not None)/len(items),
            tier=tier, tier_counts=tuple(tiers.items()))
    return result


def _session_times(value: object) -> dict[int, datetime]:
    if not isinstance(value, Mapping):
        return {}
    result: dict[int, datetime] = {}
    for raw_key, raw_value in value.items():
        try:
            session_id = int(raw_key)
        except (TypeError, ValueError):
            continue
        parsed = _parse_datetime(raw_value)
        if parsed is not None:
            result[session_id] = parsed
    return result


def _parse_datetime(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_CHINA_TIMEZONE)
    return parsed.astimezone(UTC)


def _optional_number(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


__all__ = [
    "CURRENT_MASTERY_PARAMETERS",
    "CurrentMastery",
    "CurrentMasteryCalculator",
    "aggregate_current_mastery",
    "recent_trend_improved",
]
