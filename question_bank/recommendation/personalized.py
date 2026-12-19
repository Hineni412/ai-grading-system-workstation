from __future__ import annotations

import json
import math
import re
import secrets
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from itertools import chain, combinations
from pathlib import Path
from statistics import median
from typing import Any, Literal

from question_bank.canonical_hash import canonical_hash, canonical_json as _json
from question_bank.current_knowledge import (
    CurrentKnowledgeResolver,
    CurrentKnowledgeUnavailable,
)
from question_bank.database.schema import connect
from question_bank.services.exam_reference import reference_priority
from question_bank.mastery.current import (
    CURRENT_MASTERY_PARAMETERS,
    CurrentMasteryCalculator,
    _parse_datetime,
    recent_trend_improved,
)
from question_bank.mastery.model import sigmoid
from question_bank.question_types import (
    is_training_target,
    is_type_key,
    target_kind_for_key,
    training_keys,
)
from question_bank.recommendation.recommendation_engine import normalize_question_text, text_similarity
from question_bank.recommendation.step_selection import StepSlot, select_step_paper
from question_bank.recommendation.target_matching import (
    MATCH_LABELS,
    TYPE_NEAR_MATCH_SIMILARITY,
    _question_evidence_metadata,
    match_target,
    singleton_type_sources,
    singleton_type_match,
    part_facets,
    point_task,
    point_task_matches,
    target_index,
    topic_keys,
)
from question_bank.services import standard_difficulty
from question_bank.services.knowledge_order import OrderEntry, knowledge_sections, skill_placements, section_placements, target_label
from question_bank.services.question_identity import (
    question_identities,
    same_question,
    same_question_ids,
    stored_exact_keys,
)
from question_bank.services.question_progress import progress_volume_order
from question_bank.services.similarity_service import strip_leading_score
from question_bank.stored_json import (
    encode_stored_json,
    load_stored_json,
    stored_json_text,
)
from question_bank.taxonomy.curriculum_catalog import (
    curriculum_volume,
    eligible_curriculum_knowledge_nodes,
    load_curriculum_catalog,
)
from question_bank.training_criteria import (
    QuestionAnalysisInputLoader,
    TrainingCriterionModule,
    usable_training_criterion,
)

from question_bank.training_criteria.analysis import source_content_hash_reuse

GROUP_MIN_SHARED_RATIO = 0.5
GROUP_MAX_AIM_GAP = 2.0
GROUP_MIN_RETENTION = 0.75
GROUP_MIN_QUESTIONS = 6
TOO_EASY_SUCCESS = 0.85
STARTER_SUCCESS = 0.80
TARGET_SUCCESS = 0.70
TOO_HARD_SUCCESS = 0.60
Stage = Literal["direct", "prerequisite", "transfer"]
Action = Literal["lock", "unlock", "exclude", "replace"]
_PRACTICE_TAG_KINDS = ("method", "model", "thought", "ability", "special_type")


def _recent_material_exclusions(recent: Mapping[str, set[int]], *, shared: bool) -> set[int]:
    if not recent:
        return set()
    values = list(recent.values())
    return set().union(*values) if shared else set(values[0]).intersection(*values[1:])


class PersonalizedRecommendationError(RuntimeError):
    pass


class RecommendationRequestConflict(PersonalizedRecommendationError):
    pass


class RecommendationDraftNotFound(PersonalizedRecommendationError):
    pass


class RecommendationRevisionConflict(PersonalizedRecommendationError):
    def __init__(self, expected_revision: int, current_revision: int) -> None:
        self.expected_revision = int(expected_revision)
        self.current_revision = int(current_revision)
        super().__init__("recommendation draft revision is stale")


class RecommendationSourceChanged(PersonalizedRecommendationError):
    pass


class RecommendationEditInvalid(PersonalizedRecommendationError):
    pass


@dataclass(frozen=True, slots=True)
class PersonalizedRecommendationConfig:
    purpose: Literal["training", "handout"] = "training"
    max_questions_per_skill: int = 1
    max_written_questions: int = 2
    recent_activity_count: int = 3
    paper_mode: Literal["individual", "shared"] = "individual"
    remediation_only: bool = False
    max_unmeasured_questions: int = 0
    max_consolidation_questions: int = 0
    question_count: int = 10
    expected_minutes: int = 45
    difficulty_min: int = 1
    difficulty_max: float = 8
    target_keys: tuple[str, ...] = ()
    scope_keys: tuple[str, ...] = ()
    exclude_current_exam_originals: bool = True
    curriculum_volume_id: str = ""
    group_scope_keys: tuple[str, ...] = ()
    group_source_version: str = ""
    training_intent: Literal["remediation", "challenge"] = "remediation"
    teaching_progress_chapter_id: str = ""
    source_years: tuple[str, ...] = ()
    source_exam_types: tuple[str, ...] = ()
    source_paper_ids: tuple[int, ...] = ()
    loss_step_matching: Literal["required", "preferred"] = "preferred"
    adaptive_training_quota: bool = False
    inferred_progress: Literal["", "focused", "all_learned"] = ""
    recent_handout_days: int = 30

    def __post_init__(self) -> None:
        if self.paper_mode not in {"individual", "shared"}:
            raise ValueError("paper_mode is invalid")
        if self.training_intent not in {"remediation", "challenge"}:
            raise ValueError("training_intent is invalid")
        if self.purpose not in {"training", "handout"}:
            raise ValueError("purpose is invalid")
        if self.loss_step_matching not in {"required", "preferred"}:
            raise ValueError("loss_step_matching is invalid")
        if self.adaptive_training_quota and (self.purpose != "training" or self.paper_mode != "individual" or not self.remediation_only):
            object.__setattr__(self, "adaptive_training_quota", False)
        for field, minimum in (("question_count", 1), ("max_questions_per_skill", 1),
                               ("max_written_questions", 0), ("recent_activity_count", 0),
                               ("max_unmeasured_questions", 0), ("max_consolidation_questions", 0),
                               ("recent_handout_days", 0)):
            value = getattr(self, field)
            if isinstance(value, bool) or int(value) != value or value < minimum:
                raise ValueError(f"{field} must be an integer >= {minimum}")
            object.__setattr__(self, field, int(value))
        if self.purpose == "training" and not 4 <= self.question_count <= 12:
            raise ValueError("question_count must be between 4 and 12")
        if self.max_questions_per_skill > self.question_count or self.max_written_questions > self.question_count:
            raise ValueError("paper quotas cannot exceed question_count")
        if (
            not 1 <= int(self.difficulty_min) <= 10
            or not 1 <= float(self.difficulty_max) <= 10
        ):
            raise ValueError("difficulty range is invalid")
        normalized_targets = _identity_keys(self.target_keys, field="target_keys")
        normalized_scope = _identity_keys(self.scope_keys, field="scope_keys")
        normalized_volume = str(self.curriculum_volume_id or "").strip()
        if normalized_volume and curriculum_volume(
            volume_id=normalized_volume
        ) is None:
            raise ValueError("curriculum_volume_id is not in the bundled catalog")
        object.__setattr__(self, "question_count", int(self.question_count))
        object.__setattr__(
            self, "expected_minutes", int(self.expected_minutes)
        )
        object.__setattr__(self, "difficulty_min", 1)
        object.__setattr__(self, "difficulty_max", float(self.difficulty_max))
        object.__setattr__(self, "target_keys", normalized_targets)
        object.__setattr__(self, "scope_keys", normalized_scope)
        object.__setattr__(self, "group_scope_keys", _identity_keys(self.group_scope_keys, field="group_scope_keys"))
        for field in ("source_years", "source_exam_types"):
            values = tuple(sorted({value.strip() for value in getattr(self, field) if value.strip()}))
            object.__setattr__(self, field, values)
        object.__setattr__(self, "source_paper_ids", tuple(sorted(set(self.source_paper_ids))))
        object.__setattr__(self, "curriculum_volume_id", normalized_volume)
        progress = str(self.teaching_progress_chapter_id or "").strip()
        if progress and not any(
            chapter["id"] == progress
            for volume in load_curriculum_catalog()["volumes"]
            if not normalized_volume or volume["id"] == normalized_volume
            for chapter in volume["chapters"]
        ):
            raise ValueError("teaching_progress_chapter_id must be a chapter in the selected volume")
        object.__setattr__(self, "teaching_progress_chapter_id", progress)
        if (
            self.paper_mode == "shared"
            and not normalized_targets
            and not normalized_scope
        ):
            raise ValueError(
                "shared paper mode requires teacher-selected targets"
            )

    def for_new_paper(self) -> PersonalizedRecommendationConfig:
        if self.loss_step_matching == "required" and (self.purpose == "training" or self.paper_mode == "shared"):
            return replace(self, loss_step_matching="preferred")
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            **{key: value for key, value in asdict(self).items()
               if key not in {"expected_minutes", "difficulty_min", "training_intent", "group_source_version"}
               and not key.startswith("source_")
               and (key != "loss_step_matching" or value != "required")
               and (key not in {"adaptive_training_quota", "inferred_progress"} or value)},
            **{key: list(getattr(self, key)) for key in ("source_years", "source_exam_types", "source_paper_ids")
               if getattr(self, key)},
            "target_keys": list(self.target_keys),
            "scope_keys": list(self.scope_keys),
            "group_scope_keys": list(self.group_scope_keys),
        }


def _allowed_keys_for_volume(volume_id: str, resolver: CurrentKnowledgeResolver | None = None) -> frozenset[str] | None:
    """Knowledge keys in the selected volume and every earlier volume.

    Returns None when no volume is selected, keeping candidate selection
    unbounded for legacy drafts and requests.
    """
    clean = str(volume_id or "").strip()
    if not clean:
        return None
    keys = frozenset(
        str(node["id"]) for node in eligible_curriculum_knowledge_nodes(clean)
    )
    return _include_published_skills(keys, resolver)


def _include_published_skills(keys: frozenset[str], resolver: CurrentKnowledgeResolver | None) -> frozenset[str]:
    if resolver is None:
        return keys
    return keys | frozenset(relation.source_key for relation in resolver.relations
                            if relation.relation_type == "parent"
                            and (relation.source_key.startswith("sk_")
                                 or is_type_key(relation.source_key))
                            and relation.target_key in keys)


@lru_cache(maxsize=128)
def _progress_chapter(config: PersonalizedRecommendationConfig, resolver: CurrentKnowledgeResolver | None = None) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    matches = []
    selected = set((*config.scope_keys, *config.target_keys))
    if resolver is not None:
        selected.update(relation.target_key for relation in resolver.relations
                        if relation.relation_type == "parent" and relation.source_key in selected)
    for volume in load_curriculum_catalog()["volumes"]:
        for chapter in volume["chapters"]:
            if config.teaching_progress_chapter_id:
                if chapter["id"] == config.teaching_progress_chapter_id:
                    return volume, chapter
            elif any(key == chapter["knowledge_id"] or key.startswith(chapter["knowledge_id"] + "_")
                     for key in selected):
                matches.append((volume, chapter))
    return max(matches, key=lambda item: (int(item[0]["order"]), int(item[1]["order"]))) if matches else None


@lru_cache(maxsize=128)
def _allowed_keys_for_config(config: PersonalizedRecommendationConfig, resolver: CurrentKnowledgeResolver | None = None) -> frozenset[str] | None:
    progress = _progress_chapter(config, resolver)
    if progress is None:
        return _allowed_keys_for_volume(config.curriculum_volume_id, resolver)
    volume, chapter = progress
    focus = _single_chapter(config)
    if focus and volume["id"] == config.curriculum_volume_id and int(focus["order"]) < int(chapter["order"]):
        chapter = focus
    chapter_keys = [item["knowledge_id"] for item in volume["chapters"] if int(item["order"]) <= int(chapter["order"])]
    keys = frozenset(str(node["id"]) for node in eligible_curriculum_knowledge_nodes(volume["id"])
                     if node["volume_id"] != volume["id"] or any(
                         node["id"] == key or node["id"].startswith(key + "_") for key in chapter_keys))
    volume_keys = _allowed_keys_for_volume(config.curriculum_volume_id)
    return _include_published_skills(keys if volume_keys is None else keys.intersection(volume_keys), resolver)


def resolve_practice_scope(config: PersonalizedRecommendationConfig, diagnosis: Mapping[str, Any],
                           resolver: CurrentKnowledgeResolver) -> PersonalizedRecommendationConfig:
    """An explicit scope is a focused exercise; otherwise cover learned chapters."""
    focused = bool(config.scope_keys or config.group_scope_keys or config.target_keys)
    if not config.curriculum_volume_id or (focused and config.teaching_progress_chapter_id):
        return config
    evidence_keys = {str(p.get('knowledge_key') or '') for student in diagnosis.get('students', ())
        for p in student.get('weak_points', ()) if p.get('exam_evidence_count', 0)
        or any(r.get('source_kind') != 'training' for r in p.get('source_question_refs', ()) if isinstance(r, Mapping))}
    evidence_keys.update(r.target_key for r in resolver.relations
                         if r.relation_type == 'parent' and r.source_key in evidence_keys)
    volume = curriculum_volume(volume_id=config.curriculum_volume_id)
    # Evidence can contain thousands of skill observations. Reduce to chapters
    # before constructing a request config; its target limit is for UI input.
    observed_chapters = tuple(c['knowledge_id'] for c in volume['chapters'] if any(
        k == c['knowledge_id'] or k.startswith(c['knowledge_id'] + '_') for k in evidence_keys))
    progress = _progress_chapter(config, resolver) if config.teaching_progress_chapter_id else None
    if progress is None and observed_chapters:
        progress = _progress_chapter(replace(config, scope_keys=observed_chapters, target_keys=()), resolver)
    if progress is None or progress[0]['id'] != config.curriculum_volume_id:
        raise ValueError('请选择已学到的章节，再生成综合训练')
    volume, chapter = progress
    inferred = "" if config.teaching_progress_chapter_id else ("focused" if focused else "all_learned")
    if focused:
        return replace(config, teaching_progress_chapter_id=chapter['id'], inferred_progress=inferred)
    return replace(config, teaching_progress_chapter_id=chapter['id'], inferred_progress=inferred,
                   scope_keys=tuple(c['knowledge_id'] for c in volume['chapters'] if int(c['order']) <= int(chapter['order'])))


@lru_cache(maxsize=64)
def _scope_descendants(scope_keys: frozenset[str], resolver: CurrentKnowledgeResolver) -> frozenset[str]:
    """Selected scope keys plus every descendant via parent relations."""
    selected = set(scope_keys)
    while True:
        children = {r.source_key for r in resolver.relations
                    if r.relation_type == "parent" and r.target_key in selected}
        expanded = selected | children
        if expanded == selected:
            return frozenset(selected)
        selected = expanded


@lru_cache(maxsize=32)
def _current_volume_keys(volume_id: str, resolver: CurrentKnowledgeResolver | None = None) -> frozenset[str]:
    """Knowledge keys that belong to the selected volume itself."""
    volume = curriculum_volume(volume_id=volume_id)
    if volume is None:
        return frozenset()
    keys = frozenset(str(n["id"]) for n in eligible_curriculum_knowledge_nodes(volume["id"])
                     if n["volume_id"] == volume["id"])
    return _include_published_skills(keys, resolver)


@lru_cache(maxsize=64)
def _single_chapter(config):
    if len(config.scope_keys) == 1 and config.curriculum_volume_id:
        volume = curriculum_volume(volume_id=config.curriculum_volume_id)
        return next((c for c in (volume or {}).get("chapters", ()) if c["knowledge_id"] == config.scope_keys[0]), None)
    return None


def _progress_volume_order(config: PersonalizedRecommendationConfig) -> int | None:
    return progress_volume_order(config.teaching_progress_chapter_id or config.curriculum_volume_id)


def _question_scope_allowed(candidate: Mapping[str, Any], config: PersonalizedRecommendationConfig,
                            allowed_keys: frozenset[str] | None,
                            resolver: CurrentKnowledgeResolver | None = None) -> bool:
    progress_order = _progress_volume_order(config)
    if progress_order and candidate.get("effective_min_volume_order", 1) > progress_order:
        return False
    required = set(candidate.get("required_keys", candidate["stable_keys"]))
    facets = candidate.get("target_facets", ())
    context_keys = {key for part in facets for key in part.get("topic_keys", ())}
    required.update(context_keys)
    required.update(candidate.get("supporting_keys", ()))
    if allowed_keys is not None and (not required or not required.issubset(allowed_keys)
            or (_progress_chapter(config, resolver) is not None and not candidate.get("scope_complete"))):
        return False
    # A selected chapter/section bounds all direct targets, independently of
    # the cumulative "already learned" check above. Auxiliary prerequisites
    # may come from earlier volumes only under this strict scope.
    if config.scope_keys and resolver is not None:
        selected = _scope_descendants(frozenset(config.scope_keys), resolver)
        # Known same-part topics locate the exercise in the teacher's scope.
        # A reusable, already-learned skill can have its catalog home elsewhere.
        direct_scope = context_keys if facets and all(part.get("topic_keys") for part in facets) else set(candidate["stable_keys"])
        chapter = _single_chapter(config)
        if chapter:
            tags = candidate.get("practice_tags", {})
            core = candidate.get("core_scope_key") or next((key for key in tags.get("knowledge_point", ()) if is_type_key(key)), None)
            core = core or next(iter(tags.get("curriculum_section", ())), None)
            if core:
                return bool(direct_scope.intersection(selected)) and (
                    core in selected or core in {s["display_name"] for s in chapter["sections"]})
        return direct_scope.issubset(selected)
    return True


def _loss_practice_parts(ref: Mapping[str, Any], key: str) -> list[dict[str, Any]]:
    """Keep failed frozen points, without assigning aggregate tags to a point."""
    parts = ref.get("practice_observations_by_key", {}).get(key, [])
    observed = {str(p.get("point_id") or ""): p for p in (ref.get("assessment") or {}).get("point_observations", [])}
    if not ref.get("task_evidence_version_matches") or not observed:
        return list(parts)
    result = []
    for part in parts:
        original = part.get("evidence_points", [])
        known = [p for p in original if str(p.get("evidence_point_id") or "") in observed]
        if not known:
            result.append(part)
            continue
        failed = [p for p in known if float(observed[str(p["evidence_point_id"])].get("achieved", 1)) < 1
                  and observed[str(p["evidence_point_id"])].get("learning_impact") != "local"]
        unknown = [p for p in original if str(p.get("evidence_point_id") or "") not in observed]
        relevant = failed or unknown
        if not relevant:
            continue  # This target's observed points were already correct.
        result.append({**part, "evidence_points": relevant,
            "part_observable": part.get("part_observable") or part.get("observable") or "",
            "observable": "；".join(str(p.get(field) or "") for p in relevant
                for field in ("target", "observable_evidence", "justification")),
            "fine_terms": part.get("fine_terms", []) if len(original) == 1 else [],
            "loss_point_ids": [str(p["evidence_point_id"]) for p in failed]})
    return result


def _task_evidence_level(parts: Sequence[Mapping[str, Any]]) -> str:
    if any(part.get("loss_point_ids") for part in parts):
        return "observed_step"
    if any(p.get("response_mode") in _RESPONSE_MODE_RANK for p in parts):
        return "observed_task"
    return "target_only"


def _repeated_local_tasks(target: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Allow one short practice only for repeated, attributable local tasks."""
    key = str(target.get("stable_key") or target.get("knowledge_key") or "")
    failures, successes = {}, {}
    for ref in _effective_target_refs(target):
        if not ref.get("task_evidence_version_matches"):
            continue
        try:
            when = datetime.fromisoformat(str(ref["occurred_at"]).replace("Z", "+00:00")).timestamp()
        except (ValueError, TypeError, KeyError):
            continue
        assessment = ref.get("assessment") or {}
        observed = {str(p.get("point_id")): p for p in assessment.get("point_observations", [])}
        identity = (ref.get("activity_id") or ref.get("session_id"), ref.get("question_id"), assessment.get("part_id"))
        for part in ref.get("practice_observations_by_key", {}).get(key, []):
            for point in part.get("evidence_points", []):
                result = observed.get(str(point.get("evidence_point_id")), {})
                goal = point_task({**point, "task_context": ref.get("question_text")})
                skills = tuple(sorted(term for term in goal["task_terms"] if term.startswith("sk_")))
                if not skills or not goal["action"] or not goal["family"]:
                    continue
                signature = (skills, goal["action"], goal["family"],
                             "" if goal["action"] == "state_condition" else goal["target"])
                if result.get("achieved") == 1:
                    successes[signature] = max(successes.get(signature, float("-inf")), when)
                elif result.get("learning_impact") == "local" and result.get("achieved") == 0:
                    bucket = failures.setdefault(signature, {})
                    bucket[identity] = (when, point, ref, part)
    tasks = []
    for signature, records in failures.items():
        if len(records) < 2:
            continue
        latest = max(records.values(), key=lambda record: record[0])
        if successes.get(signature, float("-inf")) >= latest[0]:
            continue
        _, point, ref, part = latest
        tasks.append({"code": "point_task", "label": str(point.get("target") or "局部短练"),
                    "goal": point_task({**point, "task_context": ref.get("question_text")}), "source_refs": [deepcopy(ref)],
            "response_modes": [part.get("response_mode") or "unknown"], "basis": "repeated_local"})
    return tasks


def _training_tasks(evidence: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Translate attributable losses into practice requirements, not new diagnoses."""
    tasks: dict[str, dict[str, Any]] = {}
    for ref in _loss_refs(evidence):
        assessment = ref.get("assessment") or {}
        if (assessment.get("eligible") is False or assessment.get("granularity") not in {"part", "step"}
                or assessment.get("loss_scope") == "local_only"
                or float(assessment.get("evidence_weight", 1.0)) < .999
                or float(ref.get("full_score") or 0) <= 0
                or float(ref.get("score_awarded") or 0) >= float(ref["full_score"])):
            continue
        key = str(evidence.get("stable_key") or evidence.get("knowledge_key") or "")
        original_parts = ref.get("practice_observations_by_key", {}).get(key, [])
        source_parts = _loss_practice_parts(ref, key)
        if original_parts and not source_parts:
            continue
        # A task is a demand on the new response, not an inferred cause of failure.
        # Frozen step observations take priority; unmatched ids never borrow a
        # newer step's meaning. Without them retain only the source part's demand.
        observed = {str(p.get("point_id") or ""): p for p in assessment.get("point_observations", [])}
        points = [point for part in original_parts for point in part.get("evidence_points", [])
                  if str(point.get("evidence_point_id") or "") in observed
                  and ref.get("task_evidence_version_matches", False)]
        failed = [p for p in points if float(observed[str(p["evidence_point_id"])].get("achieved", 1)) < 1
                  and observed[str(p["evidence_point_id"])].get("learning_impact") != "local"]
        reason = "；".join([str(ref.get("deduction_reason") or ""), str(ref.get("error_summary") or ""),
                           *(str(item.get("summary") or "") for item in ref.get("secondary_errors", []) if isinstance(item, Mapping))])
        if any(word in reason for word in ("待复核", "无法判断", "未独立观察", "证据不足")):
            continue
        # 来源引用上的 causes 已经通过整场输入及学生证据校验。
        # 有具体判定点时仍以冻结的失分点为准，错因只补充原小问的练习要求。
        causes = [cause for cause in ref.get("causes", []) if isinstance(cause, Mapping)
                  and cause.get("kind") in {"error", "process", "response_state"}
                  and cause.get("pattern_status") not in {"rejected", "merged"}]
        if causes and not points:
            reason = "；".join(str(cause.get("pattern") or "") for cause in causes)
        # 扣分说明常同时记录做对与缺失的步骤，任务只使用其中的问题片段。
        error_clauses = []
        for clause in re.split(r"[，,；;。\n]|但是|然而|但|却|而", reason):
            if (any(word in clause for word in ("正确", "无误", "完整", "齐全", "已写出"))
                    and not any(word in clause for word in ("不正确", "不完整", "未", "缺", "漏", "错误", "算错", "混淆", "跳步", "不足"))):
                continue
            error_clauses.append(clause)
        problem = "；".join(str(p.get("target") or "") for p in failed) if points else "；".join(error_clauses)
        codes: list[tuple[str, str]] = []
        # Keep the original point identities and observable demands together.
        for part in source_parts:
            for point in part.get("evidence_points", []):
                goal = point_task({**point, "task_context": ref.get("question_text")})
                if part.get("response_mode") == "exact_objective" and not (goal["action"] and goal["family"]):
                    continue  # A result letter alone is not a specific task.
                signature = _json(goal)
                confirmed_loss = point.get("evidence_point_id") in part.get("loss_point_ids", ())
                task = tasks.setdefault("point:" + signature, {
                    "code": "point_task", "label": str(point.get("target") or "完成失分步骤"),
                    "goal": goal, "source_refs": [], "response_modes": [],
                    "basis": "source_part"})
                if confirmed_loss:
                    task["basis"] = "observed_step"
                task["response_modes"] = sorted(set(task["response_modes"]) | {str(part.get("response_mode") or "unknown")})
                source = {field: deepcopy(ref.get(field)) for field in ("session_id", "question_id", "bank_question_id", "assessment")}
                if source not in task["source_refs"]:
                    task["source_refs"].append(source)
        if any(part.get("response_mode") == "process_required" for part in source_parts):
            codes.append(("process_practice", "写出原小问所需的列式或推导过程"))
        if any(word in problem for word in ("依据", "理由", "证明", "推理", "过程不完整", "跳步", "未明确", "未说明")):
            codes.append(("written_reasoning", "书写依据与推理步骤"))
        if any(word in problem for word in ("混淆", "辨析", "对应量", "单位错误", "数量关系")):
            codes.append(("quantity_discrimination", "辨析量及其对应关系"))
        modes = {str(part.get("response_mode") or "unknown") for part in source_parts}
        if any(word in problem for word in ("计算", "运算", "符号错误", "算错", "漏负", "验算", "移项错误", "解方程错误", "求解步骤")):
            codes.append(("calculation_check", "计算并核对结果" if modes == {"exact_objective"} else "列出计算步骤并核对结果"))
        blank_mentioned = any(word in reason for word in ("未作答", "空白", "未答"))
        observed_error = any(word in problem for word in ("错误", "算错", "混淆", "有误", "漏负", "跳步"))
        wholly_blank = bool(re.match(r"^[；\s]*(?:本题|本问|整题|整问|全题|全问)?[，\s]*(?:完全|全部)?(?:未作答|空白|未答)", reason))
        if not points and blank_mentioned and (wholly_blank or not observed_error):
            # “空白，未见计算/依据”只说明没有作答，不能反推计算或推理错误。
            codes = [code for code in codes if code[0] == "process_practice"]
            codes.append(("diagnostic_check", "确认原小问作答起点（空白原因未知）"))
        elif not codes and "未完成" in reason:
            codes.append(("diagnostic_check", "用短题确认起点（空白原因未知）"))
        for code, label in codes:
            task = tasks.setdefault(code, {"code": code, "label": label, "source_refs": [],
                                          "response_modes": [],
                                          "basis": "observed_step" if failed else "source_part" if code == "process_practice" else "classified_cause" if causes else "grading_note"})
            task["response_modes"] = sorted(set(task["response_modes"]) | modes or {"unknown"})
            if code == "calculation_check" and task["response_modes"] != ["exact_objective"]:
                task["label"] = "列出计算步骤并核对结果"
            source = {key: deepcopy(ref.get(key)) for key in ("session_id", "question_id", "bank_question_id", "assessment")}
            if source not in task["source_refs"]:
                task["source_refs"].append(source)
    return [tasks[key] for key in sorted(tasks)]


def _practice_part_fits(part: Mapping[str, Any], tasks: Sequence[Mapping[str, Any]]) -> bool:
    goals = [task["goal"] for task in tasks if task["code"] == "point_task"]
    if goals:
        return any(point_task_matches(goal, {**point, "task_context": part.get("task_context")}, str(part.get("response_mode") or "unknown"))
                   for goal in goals for point in part.get("evidence_points", []))
    requirements = [task for task in tasks if task["code"] != "diagnostic_check"]
    if not requirements:
        return True
    mode = part.get("response_mode")
    objective_task = all(task.get("response_modes") == ["exact_objective"]
                         and task["code"] not in {"process_practice", "written_reasoning"}
                         for task in requirements)
    if mode not in {"short_answer_points", "process_required"} and not (mode == "exact_objective" and objective_task):
        return False
    return all(task["code"] not in {"process_practice", "written_reasoning"} or mode == "process_required"
               for task in requirements)


def _practice_matches(candidate: Mapping[str, Any], key: str, tasks: Sequence[Mapping[str, Any]],
                      *, part_id: str | None = None) -> bool:
    if not any(task["code"] != "diagnostic_check" for task in tasks):
        return True
    return any(_practice_part_fits({**part, "task_context": candidate.get("question_text")}, tasks)
               for part in candidate.get("practice_observations_by_key", {}).get(key, [])
               if not part_id or part.get("part_id") == part_id)


_RESPONSE_MODE_RANK = {"exact_objective": 0, "short_answer_points": 1, "process_required": 2}


def _full_response_supported(part: Mapping[str, Any], tasks: Sequence[Mapping[str, Any]],
                             source_parts: Sequence[Mapping[str, Any]], *, solution: str = "") -> bool:
    """Full coverage needs a candidate mode at least as demanding as every
    known source mode; an unknown source mode never proves full coverage."""
    observed = str(part.get("part_observable") or part.get("observable") or "") + "；" + solution
    if not source_parts or not _practice_part_fits({**part, "part_observable": observed}, tasks):
        return False
    goals = [task["goal"] for task in tasks if task["code"] == "point_task"]
    if goals and not all(any(point_task_matches(goal, {**point, "task_context": part.get("task_context")}, str(part.get("response_mode") or "unknown"))
                             for point in part.get("evidence_points", [])) for goal in goals):
        return False
    candidate_rank = _RESPONSE_MODE_RANK.get(str(part.get("response_mode") or ""))
    if candidate_rank is None:
        return False
    return all(
        (source_rank := _RESPONSE_MODE_RANK.get(str(source.get("response_mode") or ""))) is not None
        and candidate_rank >= source_rank
        for source in source_parts
    )


def _is_core(entry: Mapping[str, Any]) -> bool:
    return entry.get("selection_kind") in {"direct", "task_matched"}


def _matches_loss_step(entry: Mapping[str, Any]) -> bool:
    return (_is_core(entry) and entry.get("practice_purpose") == "remediation"
            and entry.get("task_evidence_level") == "observed_step")


def _remediation_keys(entries: Iterable[Mapping[str, Any]]) -> set[str]:
    return {str(entry["key"]) for entry in entries
            if _is_core(entry) and not entry.get("singleton_fallback") and entry.get("practice_purpose") == "remediation"}


def _target_activities(target: Mapping[str, Any]) -> list:
    activities = {}
    for ref in _effective_target_refs(target):
        is_training = ref.get("source_kind") == "training"
        identity = ref.get("training_activity") if is_training else ref.get("session_id")
        identity = identity or ref.get("activity_id") or ref.get("occurred_at") or ref.get("question_id")
        activities.setdefault((is_training, str(identity)), []).append(ref)

    def activity_order(item):
        undated = datetime.min.replace(tzinfo=UTC)
        rows = item[1]
        at = max((_parse_datetime(row.get("occurred_at")) or undated for row in rows))
        current = at == undated and any(row.get("source_kind") == "current_exam" for row in rows)
        # A simultaneous success cannot clear a loss.
        return at, current, not all(map(_full_credit, rows)), item[0]

    return sorted(activities.items(), key=activity_order)


def _full_credit(ref: Mapping[str, Any]) -> bool:
    return float(ref["score_awarded"]) >= float(ref["full_score"]) - 1e-9


def _loss_refs(target: Mapping[str, Any]) -> list[dict[str, Any]]:
    open_losses = []
    for (is_training, _), rows in _target_activities(target):
        lost = [row for row in rows if _actionable_loss(row)]
        if lost:
            open_losses = [*lost, *open_losses]
        elif open_losses and all(map(_full_credit, rows)):
            if target.get("tier") == "stable":
                open_losses.clear()
            elif not is_training:
                demonstrated = max((d for row in rows if (d := _reference_difficulty(row)) is not None), default=0.)
                open_losses = [row for row in open_losses
                               if (d := _reference_difficulty(row)) is None or d > demonstrated]
    return [dict(row) for row in open_losses]


def _actionable_loss(ref: Mapping[str, Any]) -> bool:
    return not _full_credit(ref) and (ref.get("assessment") or {}).get("loss_scope") != "local_only"


def _repeated_stall(target: Mapping[str, Any]) -> bool:
    if target.get("repeated_step_loss"):
        return True
    step = str(target.get("stable_key") or target.get("knowledge_key") or "").startswith("sk_")
    failed_before = stalled = False
    for (is_training, _), rows in _target_activities(target):
        if any(map(_actionable_loss, rows)):
            stalled = stalled or (failed_before and (is_training or step))
            failed_before = True
        elif all(map(_full_credit, rows)):
            failed_before = stalled = False
    return stalled


def _reference_difficulty(ref: Mapping[str, Any]) -> float | None:
    part = _difficulty((ref.get("assessment") or {}).get("part_difficulty"))
    return part if part is not None else _difficulty(ref.get("question_difficulty"))


def _frozen_exam_source(ref: Mapping[str, Any], source: Mapping[str, Any]):
    return source.get("exam_sources", {}).get(str(ref.get("session_id") or ""), {}).get(str(ref.get("question_id") or ""))


def _aligned_exam_source(ref: Mapping[str, Any], frozen: Mapping[str, Any] | None) -> bool:
    assessment = ref.get("assessment") or {}
    return bool(frozen and assessment.get("evidence_version_id")
        and str(frozen.get("evidence_version_id")) == str(assessment["evidence_version_id"])
        and str(frozen.get("evidence_part_id") or "") == str(assessment.get("evidence_part_id") or assessment.get("part_id") or "")
        and str(frozen.get("bank_question_id")) == str(ref.get("bank_question_id")))


def _exam_ref_with_difficulty(ref: Mapping[str, Any], source: Mapping[str, Any]) -> Mapping[str, Any]:
    assessment = ref.get("assessment") or {}
    if ref.get("source_kind") == "training" or _difficulty(assessment.get("part_difficulty")) is not None:
        return ref
    frozen = _frozen_exam_source(ref, source)
    version = assessment.get("evidence_version_id")
    if (frozen is not None or (ref.get("source_kind") in {"current_exam", "historical_exam"} and version)) and not _aligned_exam_source(ref, frozen):
        return ref
    part_id = str(assessment.get("evidence_part_id") or assessment.get("part_id") or "")
    active = source.get("part_difficulties", {}).get(part_id)
    active_version = source.get("part_difficulty_version_id") or source.get("evidence_version_id")
    if active is not None and (not version or version == active_version):
        return {**ref, "assessment": {**assessment, "part_difficulty": active, "difficulty_source": "formula"}}
    if _difficulty(ref.get("question_difficulty")) is None and (whole := source.get("question_difficulty")) is not None:
        return {**ref, "question_difficulty": whole}
    return ref


def _effective_target_refs(target: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    refs = []
    for ref in target.get("source_question_refs", ()):
        assessment = ref.get("assessment") or {}
        if (assessment.get("eligible") is False
                or assessment.get("granularity") not in {None, "part", "step"}
                or float(assessment.get("evidence_weight", 1)) < .999):
            continue
        try:
            score, full = float(ref.get("score_awarded")), float(ref.get("full_score"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(score) and math.isfinite(full) and full > 0:
            refs.append(ref)
    return refs


def _unmeasured_entry(entry: Mapping[str, Any]) -> bool:
    target = entry.get("target", {})
    # A fresh question is not an unmeasured target. Require its own direct
    # target and no effective objective/part/step observation, including success.
    return bool(entry.get("selection_kind") == "direct"
        and entry.get("practice_purpose") == "new"
        and entry.get("key") == entry.get("matched_key")
        and entry.get("key") in entry["candidate"].get("stable_keys", ())
        and not _effective_target_refs(target)
        and (target.get("diagnostic_check") and _coarse_loss(target)
             or not (target.get("evidence_count", 0) and target.get("value", target.get("mastery")) is not None)))


def _consolidation_entry(entry: Mapping[str, Any], config: PersonalizedRecommendationConfig) -> bool:
    return (_is_core(entry) and entry.get("practice_purpose") == "consolidation"
            and (config.purpose == "handout" or (entry["target"].get("tier") == "stable"
                 and entry["key"] in entry["candidate"]["stable_keys"])))


def _coarse_loss(target: Mapping[str, Any]) -> bool:
    """An attributable total suggests a check, never a specific failed skill."""
    references = target.get("source_question_refs", ())
    current = [ref for ref in references if ref.get("source_kind") == "current_exam"]
    for ref in current or references:
        assessment = ref.get("assessment") or {}
        if (assessment.get("eligible") is False or assessment.get("granularity") != "whole_question"
                or assessment.get("reason") not in {"part_total_without_step_attribution", "teacher_final_without_step_attribution"}):
            continue
        try:
            score, full = float(ref.get("score_awarded")), float(ref.get("full_score"))
        except (TypeError, ValueError):
            continue
        if math.isfinite(score) and math.isfinite(full) and 0 <= score < full:
            return True
    return False


def _model_reference(target: Mapping[str, Any]) -> float:
    return (_difficulty(target.get("model_reference_difficulty", target.get("reference_difficulty")))
            or CURRENT_MASTERY_PARAMETERS.reference_difficulty)


def _mastery_level_label(target: Mapping[str, Any], attempts: Sequence[tuple[float | None, float]],
                         losses: Sequence[Mapping[str, Any]]) -> str | None:
    basics = [rate for level, rate in attempts if level is not None and level < 4]
    middle = [rate for level, rate in attempts if level is not None and 4 <= level < 7]
    advanced = [rate for level, rate in attempts if level is not None and level >= 7]
    if not (basics or middle or advanced):
        return None

    pending_levels = [level for ref in losses if (level := _reference_difficulty(ref)) is not None]
    stable = target.get("tier") == "stable"
    basic_ready = (sum(basics) / len(basics) >= .75 if basics
                   else max(middle + advanced, default=0.) >= .8 or stable)
    if not basic_ready or (any(level < 4 for level in pending_levels) and not stable):
        return "基础待固" if basics else "中档待稳"
    if any(level >= 7 for level in pending_levels):
        return "基础稳 · 压轴未过"
    if any(4 <= level < 7 for level in pending_levels) or (middle and sum(middle) / len(middle) < .75):
        return "中档待稳"
    if basics and middle and advanced and sum(advanced) / len(advanced) >= .8:
        return "各档已稳"
    if middle:
        return "中档已稳"
    return "基础已稳" if basics else None


def _scaffold_plan(plan: dict[str, Any]) -> dict[str, Any]:
    aim = min(plan["aim"], plan["maximum"])
    reduced = max(1., aim - .75)
    return {**plan, "repeated_stall": True, "baseline_aim": aim, "aim": reduced,
            "difficulty_reduction": round(aim - reduced, 2),
            "minimum": min(reduced, max(1., plan["minimum"] - .75)),
            "starter": min(reduced, max(1., plan["starter"] - .75)),
            "consolidation": reduced}


def _with_practice_status(plan: dict[str, Any], target: Mapping[str, Any],
                          attempts: Sequence[tuple[float | None, float]],
                          losses: Sequence[Mapping[str, Any]], *, adapt: bool) -> dict[str, Any]:
    plan["mastery_level_label"] = _mastery_level_label(target, attempts, losses)
    return _scaffold_plan(plan) if adapt and _repeated_stall(target) else plan


def _difficulty_plan(ref: Mapping[str, Any], score_rate: object, cap: int,
                     target: Mapping[str, Any] | None = None,
                     profile: Mapping[str, Any] | None = None, *,
                     anchor_losses: bool = True) -> dict[str, Any]:
    """One skill history, including successes; an explainable range, not probability.

    Each distinct part response contributes once. Median demonstrated levels
    keep an isolated trap from lowering a repeatedly demonstrated skill.
    """
    def observations(refs):
        unique = {}
        for row in _effective_target_refs({"source_question_refs": refs}):
            assessment = row.get("assessment") or {}
            full = float(row["full_score"])
            difficulty = _reference_difficulty(row)
            identity = (row.get("activity_id") or row.get("session_id"), row.get("question_id") or row.get("bank_question_id"),
                        assessment.get("part_id"), row.get("observation_id"))
            # Repeated tag references are the same response. Distinct scored
            # steps within one part form one observation, not several attempts.
            piece = (assessment.get("granularity") or "part", assessment.get("step_id") or row.get("step_id") or "")
            unique.setdefault(identity, {}).setdefault(piece, set()).add((difficulty, min(full, max(0., float(row.get("score_awarded") or 0))), full))
        result = []
        for pieces in unique.values():
            whole = [values for (kind, _), values in pieces.items() if kind == "part"]
            values = [min(rows, key=lambda value: (value[0] or math.inf, value[1], value[2]))
                      for rows in whole or list(pieces.values())]
            level = max((d for d, _, _ in values if d is not None), default=None)
            result.append((level, sum(v[1] for v in values)/sum(v[2] for v in values)))
        return result
    history = (target or {}).get("source_question_refs", []) or ([ref] if ref else [])
    attempts = observations(history)
    own_count = len(attempts)
    correct_count = sum(rate >= 1.0 - 1e-9 for _, rate in attempts)
    rows = [(difficulty, rate) for difficulty, rate in attempts if difficulty is not None]
    logit_mean = (target or {}).get("logit_mean")
    slope = (target or {}).get("difficulty_slope")
    has_student_evidence = any((point.get("evidence_count") or 0) > 0
                               for point in (profile or {}).get("weak_points", []))
    model_based = (isinstance(logit_mean, (int, float)) and math.isfinite(logit_mean)
                   and isinstance(slope, (int, float)) and math.isfinite(slope) and slope > 0 and has_student_evidence)
    losses = _loss_refs({**(target or {}), "source_question_refs": history}) if anchor_losses else []
    demonstrated_by_exam = {}
    stable = (target or {}).get("tier") == "stable"
    if stable and losses:
        for row in _effective_target_refs({"source_question_refs": history}):
            if (row.get("source_kind") != "training" and (session := row.get("session_id"))
                    and float(row["score_awarded"]) >= float(row["full_score"]) - 1e-9
                    and (difficulty := _reference_difficulty(row)) is not None):
                demonstrated_by_exam[session] = max(difficulty, demonstrated_by_exam.get(session, 0.))
    failed = []
    ignored_easy_losses = set()
    for loss in losses:
        difficulty = _reference_difficulty(loss)
        if difficulty is None:
            continue
        if stable and standard_difficulty.difficulty_level(difficulty) < 7:
            chance = _estimated_success(target, difficulty) if model_based else None
            harder_correct = (loss.get("source_kind") != "training"
                              and demonstrated_by_exam.get(loss.get("session_id"), 0.) > difficulty)
            if harder_correct or (chance is not None and chance >= TOO_EASY_SUCCESS):
                ignored_easy_losses.add(difficulty)
                continue
        failed.append(difficulty)
    failed_top = max(failed, default=0.)
    hard_loss = bool(failed and standard_difficulty.difficulty_level(failed_top) >= 7)
    basis = "同技能多次作答（含正确与失分）" if own_count > 1 else "同技能一次作答，证据较少"
    if not rows:
        key = str((target or {}).get("stable_key") or (target or {}).get("knowledge_key") or "")
        chapter = "_".join(key.split("_")[:6]) if key.startswith(("sk_bnu", "kp_bnu")) else ""
        related = [r for point in (profile or {}).get("weak_points", [])
                   if chapter and str(point.get("knowledge_key") or point.get("stable_key") or "").replace("sk_", "kp_", 1).startswith(chapter.replace("sk_", "kp_", 1)+'_')
                   for r in point.get("source_question_refs", [])]
        rows = [(difficulty, rate) for difficulty, rate in observations(related) if difficulty is not None]
        basis = "目标暂无直接难度依据，相关章节作答辅助" if rows else "目标暂无直接难度依据，整体表现辅助"
    confidence = ("repeated" if own_count > 1 else "sparse" if own_count
                  else "auxiliary" if rows or _rate(score_rate) is not None else "unknown")
    if model_based:
        scale = 1. - float(CURRENT_MASTERY_PARAMETERS.slip)
        reference = _model_reference(target)
        basis = ("按掌握度模型估计（本技能 %d 次有效作答）" % own_count if own_count > 1
                 else "按掌握度模型估计（本技能仅 1 次有效作答，证据较少）" if own_count == 1
                 else "本技能暂无直接作答，按所在节、章与整体表现估计")

        def planned(probability: float) -> float:
            odds = probability / scale
            if odds <= 0:
                return float("inf")
            if odds >= 1:
                return float("-inf")
            return reference + (float(logit_mean) - math.log(odds / (1 - odds))) / float(slope)

        minimum, starter = planned(TOO_EASY_SUCCESS), planned(STARTER_SUCCESS)
        aim = consolidation = planned(TARGET_SUCCESS)
        maximum = planned(TOO_HARD_SUCCESS)
        raw_maximum = maximum
        if maximum < 2.0 and not failed:
            minimum = starter = aim = consolidation = 1.
            maximum = min(float(cap), 2.)
            raw_maximum = 2.
            basis += "，预计最基础的题做对把握也不高，先安排最基础题"
        elif failed:
            upper = min(float(cap), failed_top + 1)
            anchor_floor = failed_top if hard_loss else failed_top - 1
            raw_upper = failed_top + 1
            raw_maximum = min(raw_upper, max(2., anchor_floor, raw_maximum))
            maximum = min(upper, raw_maximum)
            aim = consolidation = min(maximum, max(1.0, aim, maximum - 1.5))
            starter = max(1.0, aim - 1.0)
            minimum = max(1.0, maximum - 3.0)
            if hard_loss:
                minimum = max(minimum, min(float(cap), failed_top) - 1.5)
                aim = consolidation = min(maximum, max(aim, min(float(cap), failed_top) - 1.))
                starter = max(minimum, aim - 1.)
                basis += "，保留高难失分的补弱难度"
            else:
                basis += "，按本人该技能失分难度限定补弱范围"
        else:
            minimum = min(float(cap), max(1., minimum))
            starter = min(float(cap), max(1., starter))
            aim = consolidation = min(float(cap), max(1., aim))
            maximum = min(float(cap), max(1., maximum))
            if minimum > cap - 1:
                minimum = max(1., cap - 1.)
                starter = aim = consolidation = maximum = float(cap)
                basis += "，已到出卷难度上限"
        if ignored_easy_losses and not failed:
            basis += "，低难失分未压低适合难度"
        return _with_practice_status({"level": "foundation" if aim < 3 else "developing" if aim < 6 else "secure",
                "readiness": target.get("value", target.get("mastery")), "basis": basis,
                "evidence_count": own_count, "correct_count": correct_count, "confidence": confidence,
                "baseline_aim": aim, "model_based": True, "hard_loss": hard_loss, "failed_top": failed_top or None,
                "logit_mean": float(logit_mean), "difficulty_slope": float(slope),
                "model_reference_difficulty": reference,
                "minimum": minimum, "starter": starter,
                "consolidation": consolidation, "maximum": maximum,
                "uncapped_maximum": raw_maximum, "aim": aim}, target or {}, attempts, losses, adapt=anchor_losses)
    if rows:
        levels = [d if rate >= .75 else max(1., d-1) if rate >= .4 else max(1., d*.5)
                  for d, rate in rows if rate >= 1.0 - 1e-9 or d not in ignored_easy_losses]
        aim = median(levels) if levels else median(d for d, _ in rows)
        readiness = sum(rate for _, rate in rows) / len(rows)
    else:
        rate = _rate(score_rate)
        aim = 2. if rate is None else 2. + 3. * rate
        readiness = rate
        if rate is None:
            basis = "暂无难度作答依据，仅提供范围内基础新练习"
    raw_aim = aim
    aim = min(float(cap), max(1., aim))
    maximum = min(float(cap), aim + 1)
    unanchored_easy_loss = bool(ignored_easy_losses and not failed)
    if unanchored_easy_loss:
        basis += "，低难失分未压低适合难度"
    return _with_practice_status({"level": "foundation" if aim < 3 else "developing" if aim < 6 else "secure",
            "readiness": readiness, "basis": basis, "evidence_count": own_count, "correct_count": correct_count,
            "confidence": confidence, "unanchored_easy_loss": unanchored_easy_loss,
            "baseline_aim": aim, "failed_top": failed_top or None,
            "minimum": max(1., aim-2), "starter": max(1., aim-1),
            "consolidation": aim, "maximum": maximum,
            "uncapped_maximum": raw_aim + 1, "aim": aim}, target or {}, attempts, losses, adapt=anchor_losses)


def _direct_preference(candidate: Mapping[str, Any], key: str, ref: Mapping[str, Any], *,
                       tasks: Sequence[Mapping[str, Any]] | None = None,
                       similarity: float = 0.0) -> float:
    source_keys = set(ref.get("direct_keys") or [key])
    candidate_keys = set(candidate.get("stable_keys") or [])
    # Extra in-scope knowledge does not make a question less useful for the
    # source loss. Reward the source knowledge covered, not set equality.
    overlap = len(source_keys & candidate_keys) / max(1, len(source_keys))
    source_tags = ref.get("practice_tags") or {}
    profile_tags = (candidate.get("similarity_profile") or {}).get("tags", [])
    affinity = 0.0
    for kind in _PRACTICE_TAG_KINDS:
        expected = set(source_tags.get(kind) or [])
        actual = set(candidate.get("practice_tags", {}).get(kind, [])) or {tag["tag_value"] for tag in profile_tags if tag.get("tag_type") == kind}
        affinity += len(expected & actual) / max(1, len(expected))
    if tasks is None:
        tasks = _training_tasks({"stable_key": key, "source_question_refs": [ref]})
    response_fit = bool(tasks) and _practice_matches(candidate, key, tasks)
    type_fit = bool(ref.get("question_type")) and ref["question_type"] == candidate.get("question_type")
    observed = [cause for cause in ref.get("causes", [])
                if cause.get("pattern") and cause.get("pattern_status") not in {"rejected", "merged"}]
    cause_fit = len({
        cause.get("standard_cause_id") or cause["pattern"]
        for cause in observed for prediction in candidate.get("error_patterns", [])
        if (cause["standard_cause_id"] == prediction["standard_cause_id"]
            if cause.get("standard_cause_id") and prediction.get("standard_cause_id")
            else cause["pattern"] == prediction.get("pattern") and (
                not cause.get("category") or not prediction.get("category")
                or cause["category"] == prediction["category"]))
    })
    source_features = [part.get("features", {}) for part in ref.get("difficulty_features", [])]
    candidate_features = [part.get("features", {}) for part in candidate.get("difficulty_features", [])]
    feature_fit = max((sum(left.get(k) == right.get(k) for k in left.keys() & right.keys()) / max(1, len(left.keys() | right.keys()))
                       for left in source_features for right in candidate_features if left and right), default=0.)
    # Type mode anchors on the student's lost question: the candidate whose
    # stem pattern is closest wins within the same type (§3.5).
    anchored = 3.0 * similarity if is_type_key(key) else 0.
    return 4 * overlap + affinity + .5 * type_fit + .5 * response_fit + 2 * cause_fit + feature_fit + anchored


@lru_cache(maxsize=65536)
def _fixed_preference(candidate_input: str, key: str, source_input: str, task_input: str,
                      similarity: float = 0.0) -> float:
    """Content-only score; saved evidence ownership and student state are checked outside."""
    return _direct_preference(json.loads(candidate_input), key, json.loads(source_input),
                              tasks=json.loads(task_input), similarity=similarity)


def _preference_candidate_input(candidate: Mapping[str, Any]) -> str:
    """Only the fields read by the fixed scorer; full evidence stays in the snapshot."""
    fields = {field: candidate[field] for field in
              ("stable_keys", "practice_tags", "question_type", "question_text", "error_patterns", "difficulty_features")
              if field in candidate}
    fields["similarity_profile"] = {"tags": (candidate.get("similarity_profile") or {}).get("tags", [])}
    fields["practice_observations_by_key"] = {
        key: [{"response_mode": part.get("response_mode"), "evidence_points": part.get("evidence_points", [])} for part in parts]
        for key, parts in candidate.get("practice_observations_by_key", {}).items()}
    return _json(fields)


_MATCH_FACET_FIELDS = ("direct_keys", "skill_keys", "type_keys", "topic_keys",
                       "section_keys", "chapter_keys")


def _match_facets_input(parts: Sequence[Mapping[str, Any]]) -> tuple:
    return tuple((str(part.get("part_id") or ""),
                  *(tuple(part.get(field, ())) for field in _MATCH_FACET_FIELDS)) for part in parts)


def _stem_comparison():
    """Reuse token sets and stem pairs for one selection or replacement."""
    from question_bank.services.chapter_exam_profile import _template_grams
    from question_bank.services.similar_question_ranker import dice

    grams = lru_cache(maxsize=2048)(_template_grams)

    @lru_cache(maxsize=32768)
    def compare(source: str, candidate: str) -> float:
        return dice(grams(source), grams(candidate)) if source and candidate else 0.0

    return compare


@lru_cache(maxsize=65536)
def _fixed_target_matches(key: str, source_input: tuple, candidate_input: tuple,
                          section: str, chapter: str, similarity: float = 0.0,
                          source_secondary: tuple = (),
                          candidate_secondary: tuple = (), target_kind: str = "") -> tuple[str, ...]:
    def unpack(parts):
        return [{"part_id": part[0], **dict(zip(_MATCH_FACET_FIELDS, part[1:]))} for part in parts]
    sources = unpack(source_input)
    index = {key: {"section": section, "chapter": chapter, "target_kind": target_kind}}
    return tuple(_json(match) for part in unpack(candidate_input)
                 if (match := match_target(key, sources, [part], index,
                                           similarity=similarity,
                                           source_secondary=source_secondary,
                                           candidate_secondary=candidate_secondary)))


def _active_difficulty_features(rows: Sequence[Any]) -> list[dict[str, Any]]:
    """Ordinary reads use the saved active assessment, just like load_profiles."""
    from question_bank.models.tag_schema import PART_FEATURE_ORDER
    result = []
    for row in rows:
        try:
            payload = json.loads(row["features_json"])
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        result.append({"part_id": row["part_id"],
                       "features": {name: payload[name] for name in PART_FEATURE_ORDER if name in payload}})
    return result


@lru_cache(maxsize=8192)
def _practice_template(text: str) -> str:
    """A paper-local comparison only; it never changes stored question tags."""
    value = re.sub(r"\[\[IMAGE:.*?\]\]|!\[[^\]]*\]\([^)]*\)|<img\b[^>]*>", "", text, flags=re.I)
    value = strip_leading_score(value)
    value = re.sub(r"^\s*(?:第\s*)?\d+\s*[.．、题]\s*", "", value)
    value = strip_leading_score(value)
    stem = re.split(r"(?:^|\s|[。？?）)])(?:[A-D][.．、:：]|[（(][A-D][）)])", value, maxsplit=1)[0]
    # When the options contain the actual statements, keep them in comparison.
    if len(re.sub(r"\W", "", stem)) >= 16:
        value = stem
    value = re.sub(r"\d+(?:\.\d+)?", "数", value)
    value = re.sub(r"\b[A-Z]{1,3}\b", "字母", value)
    return re.sub(r"\s+", "", value)


@lru_cache(maxsize=8192)
def _practice_literal(text: str) -> str:
    """Keep all numbers/options when comparing reprinted question and answer."""
    value = re.sub(r"\[\[IMAGE:.*?\]\]|!\[[^\]]*\]\([^)]*\)|<img\b[^>]*>", "", text, flags=re.I)
    value = strip_leading_score(value)
    return re.sub(r"\s+", "", value).replace("．", ".").replace("•", "·")


@lru_cache(maxsize=8192)
def _practice_stem_literal(text: str) -> str:
    """Printed stem with numbers kept; question numbers and score labels removed."""
    value = _practice_literal(text)
    value = re.sub(r"^(?:第)?\d+[.．、题](?!\d)", "", value)
    return normalize_question_text(strip_leading_score(value))


def _target_word(targets) -> str:
    kinds = {target.get("target_kind") or ("type" if is_type_key(target.get("stable_key") or target.get("knowledge_key")) else "skill")
             for target in targets}
    return {"type": "题型", "knowledge": "知识点", "skill": "技能"}.get(next(iter(kinds)), "训练目标") if len(kinds) == 1 else "训练目标"


def _candidate_training_keys(candidate: Mapping[str, Any]) -> frozenset[str]:
    explicit = candidate.get("training_target_keys")
    return frozenset(explicit) if explicit is not None else training_keys(candidate.get("stable_keys", ()))


def _paper_skill_limit_exceeded(candidate: Mapping[str, Any], selected: Sequence[Mapping[str, Any]],
                               config: PersonalizedRecommendationConfig | None = None) -> set[str]:
    """Count whole questions by actual direct skills, independently of recommendation reasons."""
    skills = _candidate_training_keys(candidate)
    return {key for key in skills
            if sum(key in other.get("stable_keys", ()) for other in selected) >= (config.max_questions_per_skill if config else 1)}


def _paper_quota_state(selected, pair_memo):
    state = ("quota-counts", tuple(id(other) for other in selected))
    if state not in pair_memo:
        counts, written = {}, 0
        for other in selected:
            identity = ("quota-facts", id(other))
            if identity not in pair_memo:
                pair_memo[identity] = (other,
                    _candidate_training_keys(other),
                    _is_written_question(other))
            skills, is_written = pair_memo[identity][1:]
            written += is_written
            for key in skills:
                counts[key] = counts.get(key, 0) + 1
        pair_memo[state] = counts, written
    return pair_memo[state]


def _paper_diversity_allowed(candidate: Mapping[str, Any], selected: Sequence[Mapping[str, Any]],
                             config: PersonalizedRecommendationConfig | None = None, *,
                              pair_memo: dict | None = None, quota_state=None) -> bool:
    if pair_memo is None:
        if _paper_skill_limit_exceeded(candidate, selected, config):
            return False
        if _is_written_question(candidate) and sum(_is_written_question(other) for other in selected) >= (config.max_written_questions if config else 2):
            return False
        return paper_similarity_allowed(candidate, selected) and not paper_task_duplicates(candidate, selected)
    def facts(question):
        identity = ("quota-facts", id(question))
        if identity not in pair_memo:
            pair_memo[identity] = (question,
                _candidate_training_keys(question),
                _is_written_question(question))
        return pair_memo[identity][1:]
    # Counts belong to the exact current paper, never a prior selection state.
    counts, written = quota_state if quota_state is not None else _paper_quota_state(selected, pair_memo)
    skills, is_written = facts(candidate)
    if any(counts.get(key, 0) >= (config.max_questions_per_skill if config else 1) for key in skills):
        return False
    if is_written and written >= (config.max_written_questions if config else 2):
        return False
    # Candidate objects stay fixed during one selection request. Quotas above
    # still use the current paper; only the pairwise content checks are reused.
    for other in selected:
        pair = (id(candidate), id(other))
        if pair not in pair_memo:
            pair_memo[pair] = (paper_similarity_allowed(candidate, (other,))
                               and not paper_task_duplicates(candidate, (other,)))
        if not pair_memo[pair]:
            return False
    return True


def _task_response_form(candidate: Mapping[str, Any]) -> str:
    if _is_written_question(candidate):
        return "process"
    kind = str(candidate.get("question_type") or "")
    if "选择" in kind or "判断" in kind:
        return "selection"
    if "填空" in kind:
        return "result"
    return ""


def _single_practice_task(candidate: Mapping[str, Any]) -> bool:
    facets = candidate.get("target_facets", ())
    parts = {str(part.get("part_id")) for values in candidate.get("practice_observations_by_key", {}).values() for part in values}
    return len(facets) <= 1 and len(parts) <= 1 and not re.search(r"[（(][12][）)]", str(candidate.get("question_text") or ""))


def paper_task_duplicates(candidate: Mapping[str, Any], selected: Sequence[Mapping[str, Any]]) -> list[int]:
    """A paper quota, never candidate folding; generic single-task evidence only."""
    form = _task_response_form(candidate)
    if not form or not _single_practice_task(candidate):
        return []
    template = _practice_template(str(candidate.get("question_text") or ""))
    solution = str(candidate.get("solution_template") or "")
    skills = {str(key) for key in _candidate_training_keys(candidate)}
    if not skills:
        return []
    duplicates = []
    for other in selected:
        if form != _task_response_form(other) or not _single_practice_task(other):
            continue
        if candidate.get("image_identity", ()) != other.get("image_identity", ()):
            continue
        if skills != {str(key) for key in _candidate_training_keys(other)}:
            continue
        other_template = _practice_template(str(other.get("question_text") or ""))
        other_solution = str(other.get("solution_template") or "")
        if len(template) >= 8 and template == other_template:
            duplicates.append(int(other["question_id"]))
        elif (len(solution) >= 40 and len(other_solution) >= 40
                and text_similarity(template, other_template) >= .9
                and text_similarity(solution, other_solution) >= .85):
            duplicates.append(int(other["question_id"]))
    return duplicates


def _worked_solution(answer: str) -> str:
    return (re.split(r"【分析】|【解答】", answer, maxsplit=1)[-1]
            if "【分析】" in answer or "【解答】" in answer else "")


def _reprint_texts(question: Mapping[str, Any]) -> tuple[str, str]:
    return (_practice_stem_literal(str(question.get("question_text") or "")),
            normalize_question_text(_practice_literal(str(question.get("solution_observable") or ""))))


def _same_reprint(left: tuple[str, str], right: tuple[str, str]) -> bool:
    stem, solution = left
    other_stem, other_solution = right
    return (min(len(stem), len(other_stem)) >= 20 and min(len(solution), len(other_solution)) >= 20
            and min(len(stem), len(other_stem)) >= .9 * max(len(stem), len(other_stem))
            and min(len(solution), len(other_solution)) >= .8 * max(len(solution), len(other_solution))
            and text_similarity(stem, other_stem) >= .95
            and text_similarity(solution, other_solution) >= .9)


def paper_similarity_allowed(candidate: Mapping[str, Any], selected: Sequence[Mapping[str, Any]]) -> bool:
    """Compare question content only; candidate folding must not apply paper quotas."""
    template = _practice_template(str(candidate.get("question_text") or ""))
    reprint_texts = _reprint_texts(candidate)
    for other in selected:
        if same_question(candidate, other):
            return False
        # Reprints imported as separate records may carry different picture
        # encodings or skill tags; matching stem and worked solution still repeat.
        if _same_reprint(reprint_texts, _reprint_texts(other)):
            return False
        if not set(candidate.get("stable_keys", [])).intersection(other.get("stable_keys", [])):
            continue
        # Different image files do not exempt numeric variants. Require almost
        # identical stems AND matching solution structure and method/model tags;
        # drawing-only changes without numeric changes remain distinct.
        if candidate.get("image_identity", ()) != other.get("image_identity", ()):
            literal = _practice_literal(str(candidate.get("question_text") or ""))
            answer = _practice_literal(str(candidate.get("solution_observable") or ""))
            # Identical substantial text, all options and the full worked
            # answer are enough to avoid a reprint in one practice paper even
            # when the extracted picture files have different encodings.
            if (len(literal) >= 80 and len(answer) >= 60
                    and literal == _practice_literal(str(other.get("question_text") or ""))
                    and answer == _practice_literal(str(other.get("solution_observable") or ""))):
                return False
            left_tags = {(tag["tag_type"], tag["tag_value"]) for tag in
                         candidate.get("similarity_profile", {}).get("tags", []) if tag["tag_type"] in {"method", "model"}}
            right_tags = {(tag["tag_type"], tag["tag_value"]) for tag in
                          other.get("similarity_profile", {}).get("tags", []) if tag["tag_type"] in {"method", "model"}}
            left_solution, right_solution = candidate.get("solution_template", ""), other.get("solution_template", "")
            if not (left_tags and left_tags == right_tags and len(left_solution) >= 40 and len(right_solution) >= 40
                    and set(candidate.get("stable_keys", [])) == set(other.get("stable_keys", []))
                    and re.findall(r"\d+(?:\.\d+)?", str(candidate.get("question_text") or ""))
                        != re.findall(r"\d+(?:\.\d+)?", str(other.get("question_text") or ""))
                    and text_similarity(left_solution, right_solution) >= .85
                    and text_similarity(template, _practice_template(str(other.get("question_text") or ""))) >= .98):
                continue
        other_template = _practice_template(str(other.get("question_text") or ""))
        if len(template) >= 12 and len(other_template) >= 12 and text_similarity(template, other_template) >= .9:
            return False
    return True


def _is_written_question(candidate: Mapping[str, Any]) -> bool:
    kind = str(candidate.get("question_type") or "")
    return any(word in kind.casefold() for word in ("解答", "简答", "证明", "计算", "作图", "画图", "主观", "综合", "essay", "proof", "construction", "calculation")) or (
        not kind and any("process_required" in modes for modes in candidate.get("response_modes_by_key", {}).values()))


def _class_fit_weight(plan, difficulty, direction):
    """Continuous outside the personal window. Paper limits remain hard."""
    below = plan["minimum"] - difficulty
    above = difficulty - plan["maximum"]
    distance = max(0., below, above)
    width = 1.5 if (direction == "easier" and below > 0 or direction == "harder" and above > 0) else .5
    fraction = min(1., distance / width)
    return (1 - fraction) ** 2 * (1 + 2 * fraction)


def _difficulty_band(entry: Mapping[str, Any]) -> str:
    plan = entry["target"].get("difficulty_plan")
    if not plan:
        return "consolidation"
    difficulty = standard_difficulty.difficulty_level(entry["candidate"]["difficulty"])
    if difficulty is None:
        return "consolidation"
    if difficulty <= plan["starter"] and plan["starter"] < plan["consolidation"]:
        return "starter"
    return "consolidation" if difficulty <= plan["consolidation"] else "stretch"


def _need_id(entry: Mapping[str, Any], memo: dict | None = None) -> tuple[str, ...]:
    if memo is None:
        return _loss_need_id(entry)
    stored = memo.get(id(entry))
    if stored is not None and stored[0] is entry:
        return stored[1]
    need_id = _loss_need_id(entry)
    memo[id(entry)] = (entry, need_id)
    return need_id


def repeated_consolidation_only(entries: Sequence[Mapping[str, Any]]) -> bool:
    """Lower priority only when every useful matched need is repeatedly correct."""
    relevant = [e for e in entries if _is_core(e)] or list(entries)
    return bool(relevant) and all(
        e.get("practice_purpose") == "consolidation"
        and (plan := e.get("target", {}).get("difficulty_plan", {})).get("evidence_count", 0) >= 2
        and plan.get("correct_count", 0) == plan["evidence_count"]
        for e in relevant
    )


def _estimated_success(plan, difficulty):
    level = standard_difficulty.difficulty_level(difficulty)
    if level is None or plan.get("logit_mean") is None or not plan.get("difficulty_slope"):
        return None
    scale = 1. - float(CURRENT_MASTERY_PARAMETERS.slip)
    reference = _model_reference(plan)
    return scale * sigmoid(plan["logit_mean"] - plan["difficulty_slope"] * (level - reference))


def _practice_reason_summary(entries: Sequence[Mapping[str, Any]]) -> str:
    """Explain only this student's evaluated matches, deduplicated by target."""
    by_key = {}
    for entry in sorted(entries, key=lambda e: (not _is_core(e), e.get("practice_purpose") != "remediation", e["key"])):
        by_key.setdefault(entry["key"] if _is_core(entry) else entry["matched_key"], entry)
    reasons = []
    has_confirmed_steps = any(entry.get("step_match_names") for entry in by_key.values())
    for key, entry in by_key.items():
        if entry.get("singleton_fallback"):
            reasons.append("原题型只有一道题，改练同小节的共同知识点。作答只计入实际考查内容。")
            continue
        name = str(entry["candidate"].get("stable_names", {}).get(key)
                   or entry.get("target", {}).get("display_name") or key).split("｜")[-1].removeprefix("技能·")
        plan = entry.get("target", {}).get("difficulty_plan", {})
        count, correct = plan.get("evidence_count", 0), plan.get("correct_count", 0)
        purpose = entry.get("practice_purpose")
        water_level = plan.get("mastery_level_label")
        if purpose == "new":
            detail = "暂无直接作答证据，按适合难度安排，不认定为薄弱"
            label = "新练习"
            if entry.get("target", {}).get("diagnostic_check"):
                label = "诊断性新练习"
                detail = "旧综合题只有总分，未定位具体失分环节；用可独立判定的短题确认，不认定为已知薄弱点"
        else:
            label = "补弱" if purpose == "remediation" else "巩固"
            if entry.get("practice_role") == "type_practice":
                label = "同题型练习"
            if entry.get("local_practice"):
                reasons.append(f"{name}：局部短练。同一关键步骤在至少两个不同小问出现同类局部失分，且未见后续同任务达成；本题检查具体缺漏，不据此认定题型薄弱。")
                continue
            detail = (f"{count}次有效作答中{correct}次满分、{count-correct}次失分" if count else "已有作答依据，暂无可用的难度作答统计")
            stats = entry.get("target", {}).get("need_stats") or {}
            priority = entry.get("target", {}).get("practice_priority")
            if priority and (purpose == "remediation" or priority["pattern"] == "improved"):
                detail = priority["reason"].rstrip("。")
            elif purpose == "remediation" and stats.get("stable"):
                class_txt = (f"{stats['class_rate']:.0%}"
                             if stats.get("class_rate") is not None else "未知")
                class_label = "全班" if stats.get("class_baseline_scope") == "full_class" else "选中群体"
                detail = (f"正式考试稳定失分：考{stats['attempted']}错{stats['lost']}，"
                          f"本人 {stats['rate']:.0%}，{class_label} {class_txt}；" + detail)
            if count == 1 and not priority:
                detail += "，证据较少"
            if purpose == "consolidation" and count >= 2 and correct == count:
                detail += "，已多次答对，降低巩固优先级"
            mastery = _rate(entry.get("target", {}).get("value", entry.get("target", {}).get("mastery")))
            if purpose == "remediation" and mastery is not None and not water_level and plan.get("reference_difficulty") is None:
                detail += f"；当前掌握度{mastery:.0%}，掌握度提高后降低补弱优先级"
            if plan.get("reference_difficulty") is not None:
                detail += "；" + plan["basis"]
                if plan.get("reference_class_rate") is not None:
                    class_label = "全班" if plan.get("class_baseline_scope") == "full_class" else "选中群体"
                    detail += f"；{class_label}在参照题上的加权得分率 {plan['reference_class_rate']:.0%}"
        if water_level:
            detail += "。基础稳，但 7 级以上综合问曾失分" if water_level == "基础稳 · 压轴未过" else f"。{water_level}"
        elif (chance := _estimated_success(plan, entry["candidate"]["difficulty"])) is not None:
            detail += f"；按掌握度估计本题做对可能性约{round(100 * chance)}%"
        if purpose == "remediation":
            if entry.get("prefer_type_match") and entry.get("matched_topic_keys"):
                detail += "。原小问和本题小问命中同一具体知识点"
            if entry.get("written_source") and not _is_written_question(entry["candidate"]):
                detail += "。原题要求书写，本题只检查结果"
            if names := entry.get("step_match_names"):
                label = "步骤对口"
                verb = "回收后可逐点核对" if entry.get("step_recovery") else "本题直接练习"
                detail += f"。{verb}失分关键步骤（{'、'.join(names)}）"
                if unaligned := entry.get("step_tag_names"):
                    detail += f"；另涉及{'、'.join(unaligned)}，这些步骤暂按整题型回收"
            elif names := entry.get("step_tag_names"):
                detail += f"。本题涉及失分步骤（{'、'.join(names)}），训练判定点暂按整题型回收"
            elif entry.get("practice_role") == "type_practice":
                detail += "。本题用于补练该题型"
                if not has_confirmed_steps:
                    detail += "，与原失分步骤的对应尚未确认"
            else:
                detail += {"observed_step": "；已定位失分判定点",
                           "observed_task": "；已知原题任务要求，未定位具体失分步骤",
                           "target_only": "；仅有目标作答依据，不能确认完整任务覆盖"}.get(entry.get("task_evidence_level"), "")
        reasons.append(f"{label}·{name}：{detail}。")
    return " ".join(reasons)


def _member_entries(
    group: Sequence[dict[str, Any]], memo: dict | None = None,
) -> dict[str, dict[str, Any]]:
    if memo is not None:
        stored = memo.get(("members", id(group)))
        if stored is not None and stored[0] is group:
            return stored[1]
    members: dict[str, dict[str, Any]] = {}
    for entry in sorted(group, key=lambda e: (not _is_core(e), e.get("practice_purpose") != "remediation",
        _type_match_priority(e), e.get("practice_role") == "type_practice",
        (e.get("match_level", 2), *_entry_fit_rank(e)) if e.get("reference_radius") is not None
        else (e["distance"], e.get("match_level", 2)), _need_id(e, memo))):
        members.setdefault(entry["student_id"], entry)
    if memo is not None:
        memo[("members", id(group))] = (group, members)
    return members


def _common_entries(entries: Sequence[dict[str, Any]], members: Sequence[str]) -> list[dict[str, Any]]:
    """Shared difficulty suitability, allowing different purposes per member."""
    groups = {}
    for entry in entries:
        groups.setdefault(entry["candidate"]["question_id"], []).append(entry)
    expected = set(members)
    return [entry for group in groups.values()
            if {e["student_id"] for e in group} >= expected for entry in group]


def _loss_need_id(entry: Mapping[str, Any]) -> tuple[str, ...]:
    # Coverage is of the current skill/task need, not the count of old errors.
    return (str(entry["student_id"]), str(entry["key"]))


def _task_need_ids(entry: Mapping[str, Any], memo: dict | None = None) -> frozenset[tuple[str, ...]]:
    """Needs are (student, skill); the signature keeps priorities/coverage unchanged."""
    return frozenset({_loss_need_id(entry)})


def _exam_ref_key(ref: Mapping[str, Any]) -> tuple[str, str]:
    """The dedupe identity of one exam evidence ref: session + printed item."""
    session = str(ref.get("session_id") or "")
    question = str(ref.get("question_id") or ref.get("bank_question_id") or "")
    return session, question


def _exam_ref_score(ref: Mapping[str, Any]) -> tuple[float, float] | None:
    try:
        score, full = float(ref.get("score_awarded")), float(ref.get("full_score"))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(score) and math.isfinite(full) and full > 0):
        return None
    return score, full


def _type_class_totals(diagnosis: Mapping[str, Any], class_id: str = "") -> dict[tuple[str, str], list[float]]:
    """Full-class totals supplied by integration; legacy inputs use selected peers.

    The diagnosis carries each student's exam evidence under their measured
    keys; dedupe per student so a ref listed under several keys counts once.
    """
    if "_type_class_question_totals" in diagnosis:
        baselines = diagnosis.get("_type_class_question_totals")
        sessions = baselines.get(class_id, {}) if isinstance(baselines, Mapping) else {}
        totals = {}
        for session, questions in sessions.items() if isinstance(sessions, Mapping) else ():
            for question, row in questions.items() if isinstance(questions, Mapping) else ():
                if not isinstance(row, Mapping):
                    continue
                values = _exam_ref_score({"score_awarded": row.get("score_sum"),
                                          "full_score": row.get("full_score_sum")})
                if values is not None:
                    totals[(str(session), str(question))] = list(values)
        # An explicit empty/partial baseline is unknown, never selected peers.
        return totals
    seen: set[tuple[str, str, str]] = set()
    totals: dict[tuple[str, str], list[float]] = {}
    for student in diagnosis.get("students", []):
        sid = str(student.get("student_id") or "")
        for point in student.get("weak_points", []):
            for ref in point.get("source_question_refs", ()):
                if not isinstance(ref, Mapping) or ref.get("source_kind") == "training":
                    continue
                assessment = ref.get("assessment") or {}
                if (assessment.get("eligible") is False
                        or float(assessment.get("evidence_weight", 1.0) or 0) < .999):
                    continue
                session, question = _exam_ref_key(ref)
                if not session or not question:
                    continue
                identity = (sid, session, question)
                if identity in seen:
                    continue
                seen.add(identity)
                values = _exam_ref_score(ref)
                if values is None:
                    continue
                bucket = totals.setdefault((session, question), [0.0, 0.0])
                bucket[0] += values[0]
                bucket[1] += values[1]
    return totals


def _type_need_stats(target: Mapping[str, Any],
                     class_totals: Mapping[tuple[str, str], Sequence[float]], *,
                     comparison_scope: str = "selected_group") -> dict[str, Any] | None:
    """§3.6 type-level need evidence: weighted rate, class rate, stable loss."""
    refs: dict[tuple[str, str], tuple[float, float]] = {}
    for ref in _effective_target_refs(target):
        if ref.get("source_kind") == "training" or (ref.get("assessment") or {}).get("loss_scope") == "local_only":
            continue
        session, question = _exam_ref_key(ref)
        if not session or not question:
            continue
        values = _exam_ref_score(ref)
        if values is not None:
            refs.setdefault((session, question), values)
    if not refs:
        return None
    achieved = sum(score for score, _ in refs.values())
    total = sum(full for _, full in refs.values())
    rate = achieved / total if total > 0 else 0.0
    class_achieved = sum(float(class_totals.get(pair, (0.0, 0.0))[0]) for pair in refs)
    class_total = sum(float(class_totals.get(pair, (0.0, 0.0))[1]) for pair in refs)
    class_rate = (class_achieved / class_total if class_total > 0
                  and all(class_totals.get(pair, (0.0, 0.0))[1] > 0 for pair in refs) else None)
    attempted = len(refs)
    lost = sum(1 for score, full in refs.values() if score < full - 1e-9)
    failed = [pair for pair, (score, full) in refs.items() if score < full - 1e-9]
    def reference_rank(pair):
        class_score, class_full = class_totals.get(pair, (0.0, 0.0))
        class_rate = class_score / class_full if class_full > 0 else -1.0
        score, full = refs[pair]
        return (-class_rate, -(full - score), pair)
    reference = min(failed, key=reference_rank) if failed else None
    reference_class_rate = -reference_rank(reference)[0] if reference else None
    return {
        "rate": rate,
        "class_rate": class_rate,
        "gap": (class_rate - rate) if class_rate is not None else 0.0,
        "stable": attempted >= 2 and lost >= 2 and rate < 0.6,
        "attempted": attempted,
        "lost": lost,
        "points_lost": total - achieved,
        "reference_exam_key": list(reference) if reference else None,
        "reference_class_rate": reference_class_rate if reference_class_rate is not None and reference_class_rate >= 0 else None,
        "class_baseline_scope": comparison_scope,
    }


def _practice_priority(target):
    """Keep the model tier intact. Choose the next exercise using distinct attempts."""
    counts = target.get("response_counts") or {}
    losses = counts.get("lost_parts", 0)
    failed = counts.get("failed_exams", 0) + counts.get("failed_trainings", 0)
    if not losses or not failed:
        return None
    attempts = counts["exams"] + counts["trainings"]
    basis = f"{attempts} 场有效作答中有 {failed} 场失分，共 {losses} 个小问未拿满分"
    if recent_trend_improved(target.get("recent_trend")):
        return {"pattern": "improved", "reason": f"{basis}。{target['recent_trend']}，降低补练优先级。"}
    if failed > 1:
        return {"pattern": "repeated", "reason": f"{basis}。跨场反复，优先针对失分内容补练。"}
    if losses > 1:
        return {"pattern": "multiple", "reason": f"{basis}。失分集中在同一场，针对多处失误补练。"}
    return {"pattern": "single", "reason": f"{basis}。只失分一次，优先用短题确认。"}


def _type_need_priority(stats: Mapping[str, Any]) -> float:
    """Stable loss first, then signed class gap, with points lost breaking ties."""
    return ((3.0 if stats.get("stable") else 0.0) + 1.0
            + float(stats.get("gap") or 0.0)
            + min(float(stats.get("points_lost") or 0.0) * 1e-6, 1e-4))


def _type_reference_loss(losses, stats, *, stable=False):
    known = [(ref, difficulty) for ref in losses if (difficulty := _reference_difficulty(ref)) is not None]
    if stable and known:
        hardest, difficulty = max(known, key=lambda item: item[1])
        if standard_difficulty.difficulty_level(difficulty) >= 7:
            return hardest
    preferred = tuple(stats.get("reference_exam_key") or ())
    return next((ref for ref, _ in known if _exam_ref_key(ref) == preferred),
                known[0][0] if known else losses[0] if losses else None)


def _type_reference_plan(ref, target, cap, radius):
    difficulty = _reference_difficulty(ref) if ref else None
    if difficulty is None:
        return None
    stats = target.get("need_stats") or {}
    source_label = "最近训练失分小问" if ref.get("source_kind") == "training" else "本人失分参照题"
    basis = f"围绕{source_label}难度 {difficulty:.1f} 级，上下 {radius} 级"
    if radius == 2:
        basis += "；上下 1 级内可入卷候选不足时补充"
    return {"level": "foundation" if difficulty < 3 else "developing" if difficulty < 6 else "secure",
            "readiness": target.get("value", target.get("mastery")),
            "basis": basis, "evidence_count": stats.get("attempted", len(_effective_target_refs(target))),
            "correct_count": stats.get("attempted", 0) - stats.get("lost", 0),
            "confidence": "repeated" if stats.get("attempted", 0) > 1 else "sparse",
            "model_based": False, "reference_difficulty": difficulty,
            "reference_class_rate": stats.get("reference_class_rate")
                if _exam_ref_key(ref) == tuple(stats.get("reference_exam_key") or ()) else None,
            "reference_radius": radius,
            "class_baseline_scope": stats.get("class_baseline_scope", "selected_group"),
            "minimum": max(1.0, difficulty - radius), "maximum": min(float(cap), difficulty + radius),
            "uncapped_maximum": difficulty + radius,
            "starter": max(1.0, difficulty - 1), "consolidation": difficulty,
            "baseline_aim": difficulty, "aim": difficulty}


def _type_reference_plans(ref, target, cap, profile):
    """Mastery-model window for both candidate layers when available; else reference ± radius."""
    plan = _difficulty_plan({}, profile.get("score_rate"), cap, target, profile)
    if plan.get("model_based"):
        plan = {**plan, "basis": str(plan["basis"]).replace("技能", "题型")}
        return {1: plan, 2: plan}
    # Old returned papers sometimes hold an outcome without a calibrated part difficulty.
    if plan.get("unanchored_easy_loss") or (ref.get("source_kind") == "training" and _reference_difficulty(ref) is None):
        return {1: plan, 2: plan}
    plans = {radius: _type_reference_plan(ref, target, cap, radius) for radius in (1, 2)}
    for radius, reference in plans.items():
        if reference is not None:
            reference["mastery_level_label"] = plan["mastery_level_label"]
            reference["failed_top"] = plan["failed_top"]
            if plan.get("repeated_stall"):
                plans[radius] = _scaffold_plan(reference)
    return plans


def _type_match_priority(entry):
    if not entry.get("prefer_type_match"):
        return (0, False, False)
    return (-1 if entry.get("step_match_keys") else 0 if _matches_loss_step(entry) else 1 if entry.get("matched_topic_keys") else 2,
            bool(entry.get("written_source") and not _is_written_question(entry["candidate"])),
            bool(entry.get("target", {}).get("difficulty_plan", {}).get("foundation_first") and
                 (entry["candidate"]["difficulty"] > 2.5 or len(entry["candidate"].get("target_facets", ())) > 1)))


def _scaffold_rank(entry):
    target = entry.get("target", {})
    single = (target.get("practice_priority") or {}).get("pattern") == "single"
    if not single and not target.get("repeated_stall"):
        return 0
    candidate = entry["candidate"]
    parts = len((candidate.get("part_assessment") or {}).get("parts", ()))
    size = candidate.get("criterion_point_count", 0) + 2 * max(1, parts)
    return size + (0 if not single or _single_practice_task(candidate) else 2)


def _entry_fit_rank(entry):
    if entry.get("reference_stem_similarity") is not None:
        return (*_type_match_priority(entry), _scaffold_rank(entry), entry.get("reference_radius", 1), -entry["reference_stem_similarity"], entry["distance"])
    return (0, _scaffold_rank(entry), entry["distance"], -entry["preference"])


def _match_layer_band(entry):
    radius = entry.get("reference_radius")
    if radius is not None:
        return (*_type_match_priority(entry), entry.get("practice_role") == "type_practice", entry.get("match_level", 4), radius)
    if entry.get("target", {}).get("target_kind") == "knowledge":
        return 0, False, False, False, entry.get("match_level", 4), 0
    return None


def _prefer_type_candidate_layers(groups, *, prefer_loss_steps=False, step_choices=None):
    """Open a later target layer only when earlier candidates cannot enter."""
    if prefer_loss_steps:
        groups = [group for group in groups if any(_matches_loss_step(e) for e in group)] or groups
    available = {}
    for group in groups:
        for entry in group:
            band = _match_layer_band(entry)
            if band is not None:
                identity = (entry["student_id"], entry["key"])
                available[identity] = min(available.get(identity, band), band)
    def later(group):
        return any(band > available[(entry["student_id"], entry["key"])]
                   for entry in group if (band := _match_layer_band(entry)) is not None)
    if any(any(_match_layer_band(e) is not None for e in group) and not later(group) for group in groups):
        groups = [group for group in groups if not later(group)]
    if step_choices:
        groups = [g for g in groups if any((e["candidate"]["question_id"], e["key"]) in step_choices for e in g)] or groups
    return groups


def _type_section_penalty(entry: Mapping[str, Any],
                          section_counts: Mapping[str, int], chosen: int) -> int:
    """Soft section spread: exceeding the 2/3 share lowers selection priority.

    Type-mode only: skill entries and non-remediation rows return 0 so the
    ranking columns behave exactly as before on releases without type nodes.
    Penalised candidates remain usable when other sections cannot fill a paper.
    """
    if entry.get("practice_purpose") != "remediation" or not is_type_key(entry.get("key")):
        return 0
    section = str(entry.get("target_section") or "")
    if not section:
        return 0
    cap = math.ceil(2 * (chosen + 1) / 3)
    return max(0, section_counts.get(section, 0) + 1 - cap)


def _remediation_section_counts(paper: Sequence[tuple[Mapping[str, Any], Any]]) -> tuple[dict[str, int], int]:
    counts: dict[str, int] = {}
    total = 0
    for entry, _group in paper:
        if entry.get("practice_purpose") != "remediation" or not is_type_key(entry.get("key")):
            continue
        total += 1
        section = str(entry.get("target_section") or "")
        if section:
            counts[section] = counts.get(section, 0) + 1
    return counts, total


def _task_priorities(groups: Mapping[Any, Sequence[Mapping[str, Any]]], memo: dict | None = None) -> dict[tuple[str, ...], float]:
    priorities = {}
    for group in groups.values():
        for entry in group:
            if not _is_core(entry) or entry.get("practice_purpose") != "remediation":
                continue
            target = entry.get("target", {})
            stats = target.get("need_stats")
            if is_type_key(entry.get("key")) and stats is not None:
                priority = _type_need_priority(stats)
            else:
                mastery = _rate(target.get("value", target.get("mastery")))
                priority = 1. - mastery if mastery is not None else .5
            pattern = (target.get("practice_priority") or {}).get("pattern")
            if pattern:
                # Keep the existing class gap / points lost as tie breakers within each pattern.
                if is_type_key(entry.get("key")) and stats and stats.get("stable"):
                    priority -= 3.
                priority = {"improved": 0, "single": 1, "multiple": 2, "repeated": 3}[pattern] + priority / 3
            for need in _task_need_ids(entry, memo):
                priorities[need] = max(priorities.get(need, 0.), priority)
    return priorities


def _estimated_minutes(candidate: Mapping[str, Any], profile: Mapping[str, Any] | None) -> int:
    form = candidate.get("question_type")
    base = 2.0 if _is_written_question(candidate) else 1.15 if form == "填空题" else 0.75
    parts = {str(part["part_id"]): part.get("difficulty")
             for part in (candidate.get("part_assessment") or {}).get("parts", ())}
    features = {str(part["part_id"]): part["features"] for part in candidate.get("difficulty_features", ())}
    weights = {"reasoning": .35, "computation": .40, "cases": .35, "hidden": .25, "context": .20}
    total = 0.
    for part_id in sorted(parts.keys() | features.keys()) or ("",):
        level = _difficulty(parts.get(part_id)) or _difficulty(candidate.get("difficulty")) or 4.
        attributes = features.get(part_id, {})
        extra = sum(weight * float(value) for name, weight in weights.items()
                    if isinstance(value := attributes.get(name), (int, float)) and 0 <= value <= 5)
        total += base + .32 * level + extra
    profile = profile or {}
    tier, rate = profile.get("exam_standing_tier"), _rate(profile.get("score_rate"))
    scale = .9 if tier == "top" or (not tier and rate is not None and rate >= .8) else (
        1.1 if tier == "support" or (not tier and rate is not None and rate <= .35) else 1.)
    return max(1, round(total * scale))


def _refresh_supplement_warnings(draft: dict[str, Any], config: PersonalizedRecommendationConfig) -> None:
    for student in draft["students"]:
        items = student["items"]
        if (items or "estimated_minutes" in student) and all(item.get("estimated_minutes") is not None for item in items):
            student["estimated_minutes"] = sum(item["estimated_minutes"] for item in items)
        else:
            student.pop("estimated_minutes", None)
        student["structure"] = {
            "core_count": sum(_is_core(item) for item in items),
            "supplement_count": sum(item.get("selection_kind") == "supplement" for item in items),
            "task_matched_count": sum(item.get("selection_kind") == "task_matched" for item in items),
            "new_practice_count": sum(item.get("practice_purpose") == "new" for item in items),
            "written_count": sum(_is_written_question(item) for item in items), "written_limit": config.max_written_questions,
            "step_practice_count": sum(item.get("practice_role") == "step_practice" for item in items),
            "difficulty_bands": {band: sum(item.get("difficulty_band") == band for item in items)
                                 for band in ("starter", "consolidation", "stretch")}}
    draft["warnings"] = list(dict.fromkeys(w for student in draft["students"] for w in student["warnings"]))


def _gap_breakdown(rows: Sequence[Mapping[str, Any]], *, types: set[str],
                   selections: Sequence[Mapping[str, Any]], pool: Sequence[Mapping[str, Any]],
                   recent: set[int], rejections: Mapping[tuple[str, int], str],
                   config: PersonalizedRecommendationConfig, allowed: frozenset[str] | None,
                   pair_memo: dict) -> dict[str, int]:
    counts = dict.fromkeys(("recent", "beyond_progress", "missing_criteria", "difficulty", "quota"), 0)
    progress_order = _progress_volume_order(config)
    selected_ids = {item["question_id"] for item in selections}
    selected_originals = {row["original_key"] for row in rows if row["question_id"] in selected_ids and row["original_key"]}
    eligible = {(entry["key"], entry["candidate"]["question_id"]): entry["candidate"]
                for entry in pool if _is_core(entry)}
    per_key, written = _paper_quota_state(selections, pair_memo)
    rejected = {}
    priority = {reason: index for index, reason in enumerate(counts)}
    for row in rows:
        key, qid = row["type_key"], row["question_id"]
        if key not in types or qid in selected_ids or row["original_key"] in selected_originals:
            continue
        recorded = rejections.get((key, qid))
        candidate = eligible.get((key, qid))
        difficulty = _difficulty(row["difficulty"])
        if qid in recent or recorded == "recent":
            reason = "recent"
        elif ((progress_order and row["effective_min_volume_order"] > progress_order)
              or (allowed is not None and not allowed.issuperset(row["required_keys"]))):
            reason = "beyond_progress"
        elif not row["criteria_ready"]:
            reason = "missing_criteria"
        elif recorded == "difficulty" or (difficulty is not None and difficulty > config.difficulty_max):
            reason = "difficulty"
        elif candidate and (
            (_is_written_question(candidate) and written >= config.max_written_questions)
            or any(per_key.get(target, 0) >= config.max_questions_per_skill for target in _candidate_training_keys(candidate))
        ):
            reason = "quota"
        else:
            continue
        identity = row["original_key"] or qid
        prior = rejected.get(identity)
        if prior is None or priority[reason] < priority[prior]:
            rejected[identity] = reason
    for reason in rejected.values():
        counts[reason] += 1
    return counts


def _loss_coverage_warnings(uncovered: Sequence[Mapping[str, Any]]) -> list[str]:
    label = "失分题型" if any(is_type_key(item["stable_key"]) for item in uncovered) else "失分知识点"
    capacity = "、".join(item["display_name"] for item in uncovered if item["reason"] == "capacity")
    no_candidate = "、".join(item["display_name"] for item in uncovered if item["reason"] == "no_candidate")
    warnings = []
    if capacity:
        warnings.append(f"受本卷题量和整卷限制，以下{label}这次没放进：{capacity}（题库里有合适的题，可加大题量或下一轮再练）。")
    if no_candidate:
        warnings.append(f"以下{label}在题库里暂时没有符合具体任务、范围、难度和近期原题排除要求的题：{no_candidate}。")
    return warnings


def _order_practice_items(items: list[dict[str, Any]], placements=None) -> None:
    """Present selected whole questions from easy to hard, keeping tied order.

    Item ids and slots remain stable for editing; item_order is the displayed
    order also used when the draft becomes a paper snapshot.
    """
    if placements is None:
        items.sort(key=lambda item: _difficulty(item.get("difficulty")) or 11)
    else:
        sections = knowledge_sections([OrderEntry(int(item['question_id']), item.get('difficulty'),
            str(item.get('question_type', '')), str(item.get('question_text', ''))) for item in items], placements)
        by_id = {int(item['question_id']): item for item in items}
        ordered = []
        for section in sections:
            for qid in section.question_ids:
                item = by_id[qid]
                item['knowledge_section'] = {'id': section.section_id, 'title': section.title}
                placement = placements.get(qid)
                item['primary_skill_name'] = placement.skill_name if placement else ''
                item['primary_target_label'] = target_label(placement.skill_key) if placement and placement.skill_name else ''
                ordered.append(item)
        items[:] = ordered
    for order, item in enumerate(items, 1):
        item["item_order"] = order


def _group_rank(group: Sequence[Mapping[str, Any]], needs: set,
                priorities: Mapping[tuple[str, ...], float], *,
                members: set = frozenset(), covered: set = frozenset(),
                practiced: set = frozenset(), rank_memo: dict | None = None) -> tuple:
    """Cheap rank columns; pattern variety belongs between columns 6 and 7."""
    static = rank_memo.get(id(group)) if rank_memo is not None else None
    if static is None:
        core = [e for e in group if _is_core(e) and e.get("practice_purpose", "remediation") == "remediation"]
        static = ({e["student_id"] for e in core},
                  {(e['student_id'], e.get('matched_key', e['key'])) for e in group},
                  not bool(core), repeated_consolidation_only(group),
                  min(e.get("match_level", 4) for e in group),
                  min(_entry_fit_rank(e) for e in group if e.get("reference_stem_similarity") is not None)
                  if any(e.get("reference_stem_similarity") is not None for e in group)
                  else (0, min(_scaffold_rank(e) for e in group), median(e["distance"] for e in group), -max(e["preference"] for e in group)),
                  group[0]["candidate"]["question_id"])
        if rank_memo is not None:
            rank_memo[id(group)] = static
    beneficiaries, practice_needs, no_core, repeated, match_level, fit, qid = static
    return (-len(beneficiaries - members), -sum(priorities.get(n, .5) for n in needs - covered),
            -len(needs - covered), no_core, repeated, -len(practice_needs - practiced),
            match_level, *reference_priority(group[0]["candidate"]), *fit, qid)


def _add_typical_handout_variants(groups, first_choices, selected, *, config, limit, pair_memo):
    """Fill second, then third occurrences of types supported by independent papers."""
    type_sources: dict[str, set[str]] = {}
    for group in chain(groups.values(), (group for _, group in first_choices)):
        if not group:
            continue
        candidate = group[0]["candidate"]
        source = str(candidate.get("source_paper_group") or candidate.get("source_paper") or "").strip()
        if source:
            for entry in group:
                if is_type_key(entry["key"]):
                    type_sources.setdefault(entry["key"], set()).add(source)
    typical = {key: len(sources) for key, sources in type_sources.items() if len(sources) >= 2}
    per_type_limit = min(3, config.max_questions_per_skill)
    while typical and len(selected) < limit:
        printed = [entry["candidate"] for entry, _ in selected]
        quota_state = _paper_quota_state(printed, pair_memo)
        counts, _ = quota_state

        def rank(entry):
            candidate = entry["candidate"]
            return (counts[entry["key"]], -typical[entry["key"]],
                    _pattern_count(candidate, printed, pair_memo=pair_memo),
                    *_entry_fit_rank(entry), candidate["question_id"], entry["key"])

        choices = []
        for identity, group in groups.items():
            variants = [entry for entry in group if entry["key"] in typical
                        and 1 <= counts.get(entry["key"], 0) < per_type_limit]
            if variants and _paper_diversity_allowed(group[0]["candidate"], printed, config,
                                                      pair_memo=pair_memo, quota_state=quota_state):
                choices.append((min(variants, key=rank), variants, identity))
        if not choices:
            break
        best, variants, identity = min(choices, key=lambda choice: rank(choice[0]))
        selected.append((best, [{**entry, "variant_source_count": typical[entry["key"]]} for entry in variants]))
        groups.pop(identity)


def _personal_paper_rules(config, loss_count):
    if config.adaptive_training_quota:
        limit = 3 if 0 < loss_count < 4 else 2 if loss_count == 4 else 1
        return replace(config, max_questions_per_skill=min(config.question_count, limit))
    return config


def _choose_practice_entries(entries: Sequence[dict[str, Any]], question_count: int,
                             config: PersonalizedRecommendationConfig | None = None, *,
                             selection_audit: list[dict[str, Any]] | None = None,
                             pair_memo: dict | None = None, step_choices=None) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    pair_memo = {} if pair_memo is None else pair_memo
    rank_memo = {}
    groups = {}
    for entry in entries:
        groups.setdefault(entry["candidate"].get("duplicate_identity") or entry["candidate"]["question_id"], []).append(entry)
    local_groups = {qid: group for qid, group in groups.items()
                    if any(e.get("local_practice") for e in group)
                    and not any(e.get("practice_purpose") == "remediation" for e in group)}
    groups = {qid: group for qid, group in groups.items() if qid not in local_groups}
    personal_remediation = bool(config and config.remediation_only and config.paper_mode == "individual")
    consolidation_groups = {}
    if personal_remediation and config.max_consolidation_questions:
        for qid, group in groups.items():
            if any(_is_core(e) and e.get("practice_purpose") == "remediation" for e in group):
                continue
            eligible = [e for e in group if _consolidation_entry(e, config)]
            if eligible:
                consolidation_groups[qid] = group if config.purpose == "handout" else eligible
    unmeasured_groups = {qid: [entry for entry in group if _unmeasured_entry(entry)]
                         for qid, group in groups.items()
                         if personal_remediation and config.max_unmeasured_questions
                         and not any(_is_core(e) and e.get("practice_purpose") == "remediation" for e in group)}
    if personal_remediation:
        groups = {qid: group for qid, group in groups.items()
                  if any(_is_core(e) and e.get("practice_purpose") == "remediation" for e in group)}
    all_groups = dict(groups) if personal_remediation else {}
    task_memo = {}
    priorities = _task_priorities(groups, task_memo)
    group_needs = {qid: set().union(*(_task_need_ids(e, task_memo) for e in group
                   if _is_core(e) and e.get("practice_purpose", "remediation") == "remediation"))
                   for qid, group in groups.items()}
    selected, covered, members, practiced = [], set(), set(), set()
    section_counts: dict[str, int] = {}
    remediation_count = 0
    while groups and len(selected) < question_count:
        printed = [e["candidate"] for e, _ in selected]
        quota_state = _paper_quota_state(printed, pair_memo)
        usable = [group for group in groups.values() if _paper_diversity_allowed(group[0]["candidate"], printed, config, pair_memo=pair_memo, quota_state=quota_state)]
        if not usable:
            break
        # Open later type-match layers and the ±2 band only after the earlier
        # alternatives for those member/target pairs cannot enter this paper.
        if personal_remediation:
            first_practice = [group for group in usable if group_needs[group[0]["candidate"].get("duplicate_identity") or group[0]["candidate"]["question_id"]] - covered]
            usable = first_practice or usable
        usable = _prefer_type_candidate_layers(usable,
            prefer_loss_steps=config is not None and config.loss_step_matching == "preferred", step_choices=step_choices)
        ranked = [(group, _group_rank(
            group, group_needs[group[0]["candidate"].get("duplicate_identity") or group[0]["candidate"]["question_id"]],
            priorities, members=members, covered=covered, practiced=practiced,
            rank_memo=rank_memo)) for group in usable]
        # Type-mode section spread leads the group choice: a pick that would
        # push its target section past the 2/3 share yields to any unpenalised
        # group and wins again once every remaining group is penalised. The
        # penalty is 0 for skill entries and non-remediation rows, so releases
        # without type nodes keep the previous ordering exactly. Lexicographic
        # ranks can still only be changed by variety when the first six
        # columns tie, so text comparison is skipped for already-losing groups.
        penalised = [(min((_type_section_penalty(e, section_counts, remediation_count)
                          for e in group if e.get("practice_purpose") == "remediation"),
                         default=0), group, rank)
                     for group, rank in ranked]
        leading = min((penalty, rank[:6]) for penalty, _group, rank in penalised)
        group, _ = min(((g, r) for p, g, r in penalised if (p, r[:6]) == leading),
            key=lambda item: (0 if any(e.get("reference_radius") is not None for e in item[0])
                              else _pattern_count(item[0][0]["candidate"], printed, pair_memo=pair_memo), item[1][6:]))
        anchored_group = any(e.get("reference_stem_similarity") is not None for e in group)
        best = min(group, key=lambda e: (not _is_core(e),
            anchored_group and e.get("practice_purpose") != "remediation",
            _type_match_priority(e), e.get("practice_role") == "type_practice",
            _type_section_penalty(e, section_counts, remediation_count),
            *_entry_fit_rank(e), e["student_id"], e["key"]))
        selected.append((best, group))
        if best.get("practice_purpose") == "remediation" and is_type_key(best.get("key")):
            remediation_count += 1
            section = str(best.get("target_section") or "")
            if section:
                section_counts[section] = section_counts.get(section, 0) + 1
        covered.update(group_needs[best["candidate"].get("duplicate_identity") or best["candidate"]["question_id"]])
        practiced.update((e['student_id'], e.get('matched_key', e['key'])) for e in group)
        members.update(e["student_id"] for e in group if _is_core(e) and e.get("practice_purpose") == "remediation")
        groups.pop(best["candidate"].get("duplicate_identity") or best["candidate"]["question_id"])
    if personal_remediation:
        selected = _improve_personal_selection(all_groups, selected, question_count, config, selection_audit, task_memo, pair_memo, step_choices)
        # Method needs take priority. Local practice never increases paper size
        # or falls back to a full solution question when no short task fits.
        local_students = set()
        while len(selected) < question_count:
            printed = [entry["candidate"] for entry, _ in selected]
            choices = [group for group in local_groups.values()
                if not local_students.intersection(e["student_id"] for e in group if e.get("local_practice"))
                and _paper_diversity_allowed(group[0]["candidate"], printed, config, pair_memo=pair_memo)]
            if not choices:
                break
            group = min(choices, key=lambda group: (min(e["distance"] for e in group), group[0]["candidate"]["question_id"]))
            best = min((e for e in group if e.get("local_practice")), key=lambda e: (e["distance"], e["key"]))
            selected.append((best, group))
            local_students.update(e["student_id"] for e in group if e.get("local_practice"))
            local_groups.pop(best["candidate"].get("duplicate_identity") or best["candidate"]["question_id"])
        practiced = {e.get("matched_key", e["key"]) for _, group in selected for e in group}
        first_new = len(selected)
        added = 0
        while added < config.max_unmeasured_questions and len(selected) < question_count:
            printed = [entry["candidate"] for entry, _ in selected]
            quota_state = _paper_quota_state(printed, pair_memo)
            choices = [group for group in unmeasured_groups.values() if group
                       and _paper_diversity_allowed(group[0]["candidate"], printed, config, pair_memo=pair_memo, quota_state=quota_state)]
            fresh_types = [group for group in choices if any(e["key"] not in practiced for e in group)]
            choices = fresh_types or (choices if config.purpose == "training" else [])
            if not choices:
                break
            primer = added == 0 and min(config.max_unmeasured_questions, question_count - len(selected)) >= 2
            def new_rank(group):
                candidate = group[0]["candidate"]
                relaxed_only = all(e.get("relaxed_new_difficulty") for e in group)
                skills = set(_candidate_training_keys(candidate))
                new_keys = {e["key"] for e in group} - practiced
                novel_fraction = len(new_keys & skills) / len(skills) if skills else 1.
                distance = median(abs(float(candidate["difficulty"]) - float(
                    e.get("target", {}).get("difficulty_plan", {}).get("starter" if primer else "aim",
                        float(candidate["difficulty"]) - e["distance"]))) for e in group)
                return (relaxed_only, -candidate["difficulty"] if relaxed_only else 0.,
                    not any(e.get("target", {}).get("diagnostic_check") for e in group),
                    -novel_fraction, -len(new_keys),
                    _pattern_count(candidate, printed, pair_memo=pair_memo),
                    min(e.get("match_level", 4) for e in group), distance,
                    -max(e["preference"] for e in group), candidate["question_id"])
            group = min(choices, key=new_rank)
            best = min(group, key=lambda e: (e["distance"], -e["preference"], e["key"]))
            selected.append((best, group))
            practiced.update(e["key"] for e in group)
            unmeasured_groups.pop(best["candidate"].get("duplicate_identity") or best["candidate"]["question_id"])
            added += 1
        if config.purpose == "handout" and added < config.max_unmeasured_questions and len(selected) < question_count:
            _add_typical_handout_variants(unmeasured_groups, selected[first_new:], selected, config=config,
                                         limit=min(question_count, len(selected) + config.max_unmeasured_questions - added),
                                         pair_memo=pair_memo)
            practiced.update(e["key"] for _, group in selected[first_new:] for e in group)
        selected_ids = {entry['candidate'].get('duplicate_identity') or entry['candidate']['question_id'] for entry, _ in selected}
        consolidation_groups = {qid: group for qid, group in consolidation_groups.items() if qid not in selected_ids}
        added = 0
        while added < config.max_consolidation_questions and len(selected) < question_count:
            printed = [entry['candidate'] for entry, _ in selected]
            quota_state = _paper_quota_state(printed, pair_memo)
            choices = [group for group in consolidation_groups.values()
                       if _paper_diversity_allowed(group[0]['candidate'], printed, config, pair_memo=pair_memo, quota_state=quota_state)]
            if not choices:
                break
            def consolidation_rank(group):
                skills = {key for entry in group for key in _candidate_training_keys(entry['candidate'])}
                unpracticed = skills - practiced
                higher_level = -group[0]["candidate"]["difficulty"] if config.purpose == "training" else 0.
                return (not unpracticed, higher_level, repeated_consolidation_only(group), -len(unpracticed),
                    _pattern_count(group[0]['candidate'], printed, pair_memo=pair_memo), min(e.get('match_level', 4) for e in group),
                    median(e['distance'] for e in group), -max(e['preference'] for e in group), group[0]['candidate']['question_id'])
            group = min(choices, key=consolidation_rank)
            best = min((e for e in group if _consolidation_entry(e, config)),
                       key=lambda e: (e['distance'], -e['preference'], e['key']))
            selected.append((best, group))
            practiced.update(e.get('matched_key', e['key']) for e in group)
            consolidation_groups.pop(best['candidate'].get('duplicate_identity') or best['candidate']['question_id'])
            added += 1
    return selected


def _improve_personal_selection(groups, selected, question_count, config, audit, task_memo=None, pair_memo=None, step_choices=None):
    """Bounded one/two-question exchanges; every move retains whole-paper rules."""
    task_memo = {} if task_memo is None else task_memo
    prefer_loss_steps = config.loss_step_matching == "preferred"
    coverage = {qid: set().union(*(_task_need_ids(e, task_memo) for e in group
                      if _is_core(e) and e.get("practice_purpose") == "remediation"))
                for qid, group in groups.items()}
    full = {qid: set().union(*(_task_need_ids(e, task_memo) for e in group
                  if _is_core(e) and e.get("practice_purpose") == "remediation"
                  and e.get("practice_role") == "full_response"))
            for qid, group in groups.items()}
    steps = {qid: {_loss_need_id(e) for e in group if _matches_loss_step(e)}
             for qid, group in groups.items()} if prefer_loss_steps else {}
    priorities = _task_priorities(groups, task_memo)
    def identity(entry):
        return entry["candidate"].get("duplicate_identity") or entry["candidate"]["question_id"]
    def covered(paper, values):
        return set().union(*(values[identity(e)] for e, _ in paper)) if values else set()
    @lru_cache(maxsize=8192)
    def quality_value(needs, complete, step_targets):
        return (len(needs), len(step_targets), round(sum(priorities[n] for n in needs), 12),
                round(sum(priorities[n] for n in complete), 12), len(complete))
    def quality(needs, complete, step_targets):
        # Keep set iteration order because floating-point sums depend on it.
        return quality_value(tuple(needs), tuple(complete), frozenset(step_targets))
    def associated(paper, complete=False):
        return {_loss_need_id(e) for _, group in paper for e in group
                if _is_core(e) and e.get("practice_purpose") == "remediation"
                and (not complete or e.get("practice_role") == "full_response")}
    def section_excess(paper):
        counts, total = _remediation_section_counts(paper)
        cap = math.ceil(2 * total / 3)
        return sum(max(0, count - cap) for count in counts.values())
    layered_groups = {qid: any(_match_layer_band(e) is not None for e in group)
                      for qid, group in groups.items()}
    def earlier_type_choices(qid, printed, quota_state, layer_choices):
        if not layered_groups[qid]:
            return True
        if "preferred" not in layer_choices:
            usable = [other for other in groups.values() if _paper_diversity_allowed(
                other[0]["candidate"], printed, config, pair_memo=pair_memo, quota_state=quota_state)]
            layer_choices["preferred"] = {id(other) for other in _prefer_type_candidate_layers(
                usable, prefer_loss_steps=prefer_loss_steps, step_choices=step_choices)}
        return id(groups[qid]) in layer_choices["preferred"]
    representatives = {qid: min(group, key=lambda e: (not _is_core(e),
        e.get("practice_purpose") != "remediation", _type_match_priority(e), e.get("practice_role") == "type_practice",
        *_entry_fit_rank(e), e["student_id"], e["key"]))
        for qid, group in groups.items()}
    fit_ranks = {qid: _entry_fit_rank(entry) for qid, entry in representatives.items()}
    joint_checks = 0
    while True:
        current = covered(selected, coverage)
        current_full = covered(selected, full)
        current_quality = quality(current, current_full, covered(selected, steps))
        current_section_excess = section_excess(selected)
        selected_ids = {identity(e) for e, _ in selected}
        best = None
        positions = list(range(len(selected))) + ([-1] if len(selected) < question_count else [])
        for position in positions:
            remaining = [value for i, value in enumerate(selected) if i != position]
            kept = covered(remaining, coverage)
            kept_full = covered(remaining, full)
            kept_steps = covered(remaining, steps)
            printed = [e["candidate"] for e, _ in remaining]
            quota_state = _paper_quota_state(printed, pair_memo) if pair_memo is not None else None
            layer_choices = {}
            section_counts, remediation_count = _remediation_section_counts(remaining)
            for qid, group in groups.items():
                if qid in selected_ids:
                    continue
                new_quality = quality(kept | coverage[qid], kept_full | full[qid],
                                      kept_steps.union(steps.get(qid, ())))
                if new_quality <= current_quality:
                    continue
                entry = representatives[qid]
                rank = (*(-v for v in new_quality),
                        _type_section_penalty(entry, section_counts, remediation_count),
                        *fit_ranks[qid],
                        entry["candidate"]["question_id"], position)
                if best is not None and rank >= best[0]:
                    continue
                replacement = remaining + [(entry, group)] if position < 0 else [
                    (entry, group) if i == position else value for i, value in enumerate(selected)]
                # Preserve the greedy spread preference during exchanges. This
                # does not reject a same-section top-up or an already concentrated
                # paper when no other-section candidates are available.
                if position >= 0 and section_excess(replacement) > current_section_excess:
                    continue
                if not earlier_type_choices(qid, printed, quota_state, layer_choices):
                    continue
                if _paper_diversity_allowed(entry["candidate"], printed, config,
                                             pair_memo=pair_memo, quota_state=quota_state):
                    best = (rank, replacement, [selected[position]] if position >= 0 else [], [(entry, group)])
        if best is None and len(selected) >= 2 and joint_checks < 8000:
            # Search candidates which add a missing demand first. A fixed budget
            # makes repeated requests deterministic and limits foreground work.
            choices = sorted((qid for qid in groups if qid not in selected_ids), key=lambda qid: (
                -sum(priorities[n] for n in coverage[qid] - current),
                -sum(priorities[n] for n in full[qid] - current_full),
                representatives[qid]["distance"], representatives[qid]["candidate"]["question_id"]))[:36]
            for positions in combinations(range(len(selected)), 2):
                remaining = [value for i, value in enumerate(selected) if i not in positions]
                kept, kept_full = covered(remaining, coverage), covered(remaining, full)
                kept_steps = covered(remaining, steps)
                printed = [e["candidate"] for e, _ in remaining]
                quota_state = _paper_quota_state(printed, pair_memo) if pair_memo is not None else None
                layer_choices, extended_papers = {}, {}
                section_counts, remediation_count = _remediation_section_counts(remaining)
                for left, right in combinations(choices, 2):
                    if joint_checks >= 8000:
                        break
                    joint_checks += 1
                    new_quality = quality(kept | coverage[left] | coverage[right], kept_full | full[left] | full[right],
                                          kept_steps.union(steps.get(left, ()), steps.get(right, ())))
                    if new_quality <= current_quality:
                        continue
                    additions = [(representatives[qid], groups[qid]) for qid in (left, right)]
                    rank = (*(-v for v in new_quality),
                            sum(_type_section_penalty(e, section_counts, remediation_count + i)
                                for i, (e, _) in enumerate(additions)),
                            sum(e["distance"] for e, _ in additions),
                            tuple(e["candidate"]["question_id"] for e, _ in additions), positions)
                    if best is not None and rank >= best[0]:
                        continue
                    replacement = remaining + additions
                    if section_excess(replacement) > current_section_excess:
                        continue
                    if not earlier_type_choices(left, printed, quota_state, layer_choices):
                        continue
                    if left not in extended_papers:
                        with_left = printed + [representatives[left]["candidate"]]
                        with_left_quota = (_paper_quota_state(with_left, pair_memo)
                                           if pair_memo is not None else None)
                        extended_papers[left] = with_left, with_left_quota, {}
                    with_left, with_left_quota, with_left_layers = extended_papers[left]
                    if not earlier_type_choices(right, with_left, with_left_quota, with_left_layers):
                        continue
                    if not _paper_diversity_allowed(additions[0][0]["candidate"], printed, config,
                                                    pair_memo=pair_memo, quota_state=quota_state):
                        continue
                    if not _paper_diversity_allowed(additions[1][0]["candidate"], with_left, config,
                                                    pair_memo=pair_memo, quota_state=with_left_quota):
                        continue
                    best = (rank, replacement, [selected[i] for i in positions], additions)
                if joint_checks >= 8000:
                    break
        if best is None:
            return selected
        _, replacement, removed, additions = best
        if audit is not None:
            before, after = associated(selected), associated(replacement)
            change = {"removed_question_id": removed[0][0]["candidate"]["question_id"] if removed else None,
                "added_question_id": additions[0][0]["candidate"]["question_id"],
                "added_target_keys": sorted(key for _, key in after - before),
                "removed_target_keys": sorted(key for _, key in before - after),
                "covered_before": len(before), "covered_after": len(after),
                "full_response_before": len(associated(selected, True)),
                "full_response_after": len(associated(replacement, True))}
            if len(additions) == 2:
                change.update(removed_question_ids=[e["candidate"]["question_id"] for e, _ in removed],
                              added_question_ids=[e["candidate"]["question_id"] for e, _ in additions])
            audit.append(change)
        selected = replacement


def _pattern_count(candidate: Mapping[str, Any], printed: Sequence[Mapping[str, Any]], *,
                   pair_memo: dict | None = None) -> int:
    """Soft variety preference after covering needs; no new question taxonomy."""
    def tags(q):
        return {(t['tag_type'], t['tag_value']) for t in q.get('similarity_profile', {}).get('tags', ())
                if t['tag_type'] in {'model', 'method'}}
    own = tags(candidate)
    solution = candidate.get('solution_template', '')
    result = 0
    for q in printed:
        pair = ("pattern", id(candidate), id(q))
        if pair_memo is not None and pair in pair_memo:
            repeated = pair_memo[pair]
        else:
            repeated = bool((own and own == tags(q))
                or (len(solution) >= 40 and len(q.get('solution_template', '')) >= 40
                    and text_similarity(solution, q['solution_template']) >= .85))
            if pair_memo is not None:
                pair_memo[pair] = repeated
        result += repeated
    return result


_GRADE_RANK = {"七年级": 7, "八年级": 8, "九年级": 9}
_SEMESTER_RANK = {"上学期": 1, "下学期": 2}


def _paper_level_rank(grade: object, semester: object) -> int | None:
    """Order key for a source paper's grade and semester; None if unknown."""
    grade_rank = _GRADE_RANK.get(str(grade or "").strip())
    semester_rank = _SEMESTER_RANK.get(str(semester or "").strip())
    if grade_rank is None or semester_rank is None:
        return None
    return grade_rank * 10 + semester_rank


def _paper_level_limit_for_volume(volume_id: str) -> int | None:
    """Latest allowed source-paper level for the selected volume."""
    clean = str(volume_id or "").strip()
    if not clean:
        return None
    volume = curriculum_volume(volume_id=clean)
    if volume is None:
        return None
    return _paper_level_rank(volume.get("grade"), volume.get("semester"))


@dataclass(frozen=True, slots=True)
class RecommendationEditCommand:
    request_token: str
    expected_revision: int
    action: Action
    student_id: str
    item_id: str
    actor_ref: str
    reason: str
    replacement_question_id: int | None = None

    def __post_init__(self) -> None:
        _request_token(self.request_token)
        if int(self.expected_revision) < 1:
            raise ValueError("expected_revision must be positive")
        if self.action not in {"lock", "unlock", "exclude", "replace"}:
            raise ValueError("action is invalid")
        _required_text(self.student_id, "student_id")
        _required_text(self.item_id, "item_id")
        _required_text(self.actor_ref, "actor_ref")
        _required_text(self.reason, "reason")
        if (
            self.replacement_question_id is not None
            and int(self.replacement_question_id) <= 0
        ):
            raise ValueError("replacement_question_id must be positive")


def _personal_step_needs(profile, training_targets, *, stalled_types: set[str] | None = None):
    evidence = profile.get("practice_evidence") or {}
    losses = set(evidence.get("loss_types", ()))
    histories = evidence.get("step_attempts") or {
        typ: {key: [result] for key, result in skills.items()}
        for typ, skills in evidence.get("step_results", {}).items()}
    attempts = {(typ, key): {("exam", index): (when, failed)
                             for index, (at, failed) in enumerate(rows)
                             if (when := _parse_datetime(at)) is not None}
                for typ, skills in histories.items() if is_type_key(typ)
                for key, rows in skills.items() if key.startswith("sk_")}
    # A frozen training part links its type and skill observations by the very
    # same activity/part id, even if the bank question has since been retagged.
    part_types = {}
    for typ, target in training_targets.items():
        if not is_type_key(typ):
            continue
        if _loss_refs(target):
            losses.add(typ)
        else:
            losses.discard(typ)
        for ref in target.get("source_question_refs", ()):
            if ref.get("source_kind") == "training" and ref.get("activity_id"):
                part_types.setdefault(ref["activity_id"], set()).add(typ)
    for skill, target in training_targets.items():
        if not skill.startswith("sk_"):
            continue
        for ref in target.get("source_question_refs", ()):
            if ref.get("source_kind") != "training":
                continue
            types = set(part_types.get(ref.get("activity_id"), ()))
            types.update(key for key in ref.get("training_type_keys", ()) if is_type_key(key))
            if len(types) != 1 or not ref.get("task_evidence_version_matches"):
                continue
            at = _parse_datetime(ref.get("occurred_at"))
            if at is None:
                continue
            typ = next(iter(types))
            states = {point["achieved"] < 1 for point in ref["assessment"].get("point_observations", ())
                      if point.get("observed_step") is not False}
            if len(states) != 1:
                continue
            activity = ("training", str(ref.get("training_activity") or ref["activity_id"]))
            history = attempts.setdefault((typ, skill), {})
            outcome = (at, states.pop())
            history[activity] = max(history.get(activity, outcome), outcome)
    steps = {}
    for (typ, key), history in attempts.items():
        outcomes = sorted(history.values())
        if outcomes and outcomes[-1][1]:
            steps.setdefault(typ, set()).add(key)
            if stalled_types is not None and len(outcomes) >= 2 and outcomes[-2][1]:
                stalled_types.add(typ)
    losses.update(steps)
    return losses, steps


def _step_preferred_selection(selected, entries, profile, rules, needs, facts, seen, pair_memo, audit):
    losses, skills = needs
    if not selected or not skills:
        return selected
    sid = profile["student_id"]
    def make_slot(group):
        entry = _member_entries(group)[sid]
        q = entry["candidate"]
        typ, _, keys = facts.get(q["question_id"], ("", frozenset(), frozenset()))
        return StepSlot(entry, group, typ, _remediation_keys(group), keys.intersection(skills.get(typ, ())),
                        _is_written_question(q), _matches_loss_step(entry))

    groups = {}
    for entry in entries:
        qid = entry["candidate"]["question_id"]
        typ, _, keys = facts.get(qid, ("", frozenset(), frozenset()))
        if qid not in seen and not keys.isdisjoint(skills.get(typ, ())):
            groups.setdefault(qid, []).append(entry)
    options = [make_slot(g) for g in groups.values()]
    options = [v for v in options if v.entry["key"] == v.typ and v.purpose == "remediation"
               and _is_core(v.entry) and not v.entry.get("local_practice")]
    if not options:
        return selected
    old = [make_slot(g) for _, g in selected]
    old_ids = {v.qid for v in old}
    if all(v.qid in old_ids for v in options):
        return selected
    rate = profile.get("score_rate")
    foundation = rate is not None and rate <= .25
    choices = {(v.qid, v.typ) for v in options if not foundation or v.difficulty <= 3}
    preferred = (_choose_practice_entries(entries, rules.question_count, rules, step_choices=choices, pair_memo=pair_memo)
                 if choices else selected)
    winner = select_step_paper(old, options, [make_slot(g) for _, g in preferred], losses, foundation, rules, seen,
                               lambda q, kept: _paper_diversity_allowed(q, kept, rules, pair_memo=pair_memo))
    if winner is old:
        return selected
    final_ids = {v.qid for v in winner}
    removed = [v.qid for v in old if v.qid not in final_ids]
    added = [v.qid for v in winner if v.qid not in old_ids]
    before = {key for v in old for key in v.needs}
    after = {key for v in winner for key in v.needs}
    audit.append({"removed_question_id": removed[0], "added_question_id": added[0],
                  "removed_question_ids": removed, "added_question_ids": added,
                  "removed_target_keys": sorted(before - after), "added_target_keys": sorted(after - before),
                  "covered_before": len(before), "covered_after": len(after)})
    return [(v.entry, v.group) for v in winner]


class PersonalizedRecommendationModule:
    """Own deterministic recommendation, persistence and teacher adjustments."""

    def __init__(
        self,
        *,
        db_path: Path,
        data_root: Path,
        clock: Callable[[], datetime] | None = None,
        semester_mastery: Callable | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.data_root = Path(data_root)
        self.clock = clock or (lambda: datetime.now(UTC))
        self.semester_mastery = semester_mastery
        try:
            self.current_knowledge = (
                CurrentKnowledgeResolver.from_active_database(self.db_path)
            )
        except CurrentKnowledgeUnavailable as exc:
            raise PersonalizedRecommendationError(
                "current knowledge standard is unavailable"
            ) from exc

    def validate_paper_questions(self, question_ids: Sequence[int], rules: Mapping[str, Any] | None = None, *, recent_question_ids: Sequence[int] = ()) -> None:
        violations = self.paper_rule_violations(question_ids, rules, recent_question_ids=recent_question_ids)
        if violations:
            raise ValueError(violations[0]["message"])
        loader = QuestionAnalysisInputLoader(db_path=self.db_path, data_root=self.data_root)
        questions = loader.load(list(dict.fromkeys(question_ids)), load_failures={})
        workspaces = TrainingCriterionModule(self.db_path, data_root=self.data_root).read_many(
            questions, verify_source=True)
        if any(qid not in workspaces or usable_training_criterion(workspaces[qid]) is None
               for qid in dict.fromkeys(question_ids)):
            raise ValueError("所选题目的训练资料需要核对，已有草稿仍可打开。")

    def paper_rule_violations(self, question_ids: Sequence[int], rules: Mapping[str, Any] | None = None, *, recent_question_ids: Sequence[int] = (), _candidate_cache: dict | None = None) -> list[dict[str, Any]]:
        """Apply the same whole-paper limits when a teacher assembles a practice."""
        if not question_ids:
            return []
        explicit_count = bool(rules and 'question_count' in rules)
        rules = rules or {}
        config = PersonalizedRecommendationConfig(purpose=rules.get("purpose", "handout"), question_count=rules.get("question_count", 10),
            difficulty_max=rules.get("difficulty_max", 8), max_questions_per_skill=rules.get("max_questions_per_skill", 1),
            max_written_questions=rules.get("max_written_questions", 2), recent_activity_count=rules.get("recent_activity_count", 3))
        if _candidate_cache is None:
            candidates, _, _ = self._source_snapshot(question_ids=question_ids)
            by_id = {item["question_id"]: item for item in candidates}
        else:
            missing = [qid for qid in dict.fromkeys(question_ids) if qid not in _candidate_cache]
            if missing:
                candidates, _, _ = self._source_snapshot(question_ids=missing)
                _candidate_cache.update((qid, None) for qid in missing)
                _candidate_cache.update((item["question_id"], item) for item in candidates)
            by_id = _candidate_cache
        selected = []
        violations = []
        for qid in dict.fromkeys(question_ids):
            def reject(code, message):
                violations.append({"question_id": qid, "code": code, "message": message})
            candidate = by_id.get(qid)
            if qid in recent_question_ids:
                reject('recent', '这道题属于所选班级近期已做原题，请调整选题或近期排除次数。')
            if candidate is None:
                reject("unavailable", f"第 {qid} 题缺少有效的训练资料，请移出本次学情卷。")
                continue
            if candidate["difficulty"] is None or not 1 <= candidate["difficulty"] <= config.difficulty_max:
                reject("difficulty", f"学情卷的题目难度须在 1–{config.difficulty_max:g} 级内，请调整选题。")
            if _is_written_question(candidate) and sum(_is_written_question(q) for q in selected) >= config.max_written_questions:
                reject("written", f"学情卷最多选 {config.max_written_questions} 道解答题，请先移除一道再添加。")
            exceeded = _paper_skill_limit_exceeded(candidate, selected, config)
            if exceeded:
                target_word = _target_word([{ "stable_key": key, "target_kind": target_kind_for_key(key, self.current_knowledge)} for key in exceeded])
                names = [candidate.get("stable_names", {}).get(key) or f"该{target_word}" for key in sorted(exceeded)]
                reject("skill", f"同一{target_word}最多选 {config.max_questions_per_skill} 道题；{'、'.join(dict.fromkeys(names))}已达上限，请先移除相关题目再添加。")
            if not paper_similarity_allowed(candidate, selected):
                reject("similar", "这道题与已选题目重复或高度相似，请选用其他练习。")
            task_duplicates = paper_task_duplicates(candidate, selected)
            if task_duplicates:
                reject("task", f"这道题与已选题的数学任务和作答要求相近（题库 {'、'.join(map(str, task_duplicates))}），请优选其中一道。")
            if explicit_count and len(selected) >= config.question_count:
                reject("count", f"超出：每卷最多 {config.question_count} 道题。")
            selected.append(candidate)
        return violations

    def chapter_groups(
        self, *, diagnosis: Mapping[str, Any], config: PersonalizedRecommendationConfig,
        member_ids: Sequence[str] = (), target_keys: Sequence[str] = (),
        graded_activities: Sequence[Mapping[str, Any]] | None = None,
        _selection_only: bool = False,
    ) -> dict[str, Any]:
        """Read-only preview using the same source and eligibility rules as drafts."""
        config = config.for_new_paper()
        students = diagnosis.get("students", [])
        if not students:
            return {"groups": [], "unassigned": [], "selection": None,
                    "scope_keys": list(config.group_scope_keys), "warnings": ["当前范围没有学生。"],
                    "summary": {"student_count": 0, "students_with_needs": 0, "unlinked_loss_count": 0,
                                "grouped_student_count": 0, "group_count": 0}}
        normalized = _normalize_diagnosis(diagnosis)
        if graded_activities is None:
            graded_activities = diagnosis.get("_graded_activities")
        excluded = set()
        relations = tuple({"relation_type": relation.relation_type, "source_key": relation.source_key,
                           "target_key": relation.target_key} for relation in self.current_knowledge.relations)
        leaves = _scope_leaves(config.group_scope_keys, diagnosis=normalized, relations=relations,
                               resolver=self.current_knowledge, volume_id=config.curriculum_volume_id)
        volume_id = config.curriculum_volume_id or normalized.get("exam_scope", {}).get("curriculum_volume_id", "")
        typed_scope = any(target_kind_for_key(key, self.current_knowledge, volume_id) in {"type", "knowledge"}
                          and is_training_target(key, self.current_knowledge, volume_id) for key in leaves)
        governed = {node.stable_key for node in self.current_knowledge.nodes}
        if not leaves or not set(leaves) <= governed:
            raise ValueError("grouping requires a current chapter or section")
        mastery = self._mastery_snapshot(normalized)
        mastery_by_student: dict[str, dict[str, Any]] = {}
        for (sid, key), point in mastery.items():
            mastery_by_student.setdefault(sid, {})[key] = point
        for profile in normalized["students"]:
            by_key = {p["knowledge_key"]: p for p in profile["weak_points"]}
            for key, point in mastery_by_student.get(profile["student_id"], {}).items():
                if key not in leaves:
                    continue
                if key not in by_key:
                    by_key[key] = {"knowledge_key": key, "knowledge_point": point["display_name"],
                                   "mastery": point.get("value"), "evidence_count": point.get("evidence_count", 0)}
                    profile["weak_points"].append(by_key[key])
                by_key[key]["source_question_refs"] = point.get("source_question_refs", [])
        needs = _group_needs(normalized, leaves, cap=config.difficulty_max, resolver=self.current_knowledge, volume_id=volume_id)
        need_sids = sorted(sid for sid in needs if needs[sid])
        candidates, recent = (), {}
        metadata = self._source_practice_metadata(normalized)
        links = self._links_for_metadata(metadata)
        part_cache: dict = {}
        unlinked_losses = sum(
            _unlinked_loss_count(student, set(leaves),
                                 lambda r: self._enrich_source_ref(r, metadata, links, part_cache), resolver=self.current_knowledge)
            for student in normalized["students"])
        # All borrowed inputs below are read-only for this grouping call.
        evaluation_memo: dict = {"group_input_values": {}}
        # Read question bodies whenever any member need could be served; a
        # coarse-only diagnosis needs no question pool.
        if need_sids or member_ids:
            recent = self._recent_question_ids(tuple(str(student["student_id"]) for student in students), diagnosis=normalized, graded_activities=graded_activities, recent_activity_count=config.recent_activity_count, purpose=config.purpose)
            candidates, relations, _ = self._source_snapshot(
                excluded_question_ids=excluded, knowledge_keys=leaves, candidate_config=config,
                deferred_question_ids=_recent_material_exclusions(recent, shared=False),
            )
        pools: dict[str, list[dict[str, Any]]] = {}
        if need_sids and not _selection_only:
            need_set = set(need_sids)
            # Type priorities compare against the whole selected class,
            # including classmates who have no remediation need here.
            pools = self.evaluate_candidates(
                diagnosis=(normalized if typed_scope else
                           {**normalized, "students": [profile for profile in normalized["students"]
                                                       if str(profile["student_id"]) in need_set]}),
                config=replace(config, paper_mode="individual",
                               target_keys=tuple(sorted({key for sid in need_sids for key in needs[sid]}))),
                candidates=candidates, mastery=mastery, source_metadata=metadata,
                recent={sid: recent.get(sid, set()) for sid in need_sids},
                excluded=excluded, evaluation_memo=evaluation_memo,
                _borrow_inputs=True)["pools"]
        personal_coverage = None
        if typed_scope and pools:
            personal_config = replace(config, paper_mode="individual", remediation_only=True)
            personal_coverage = {}
            for sid in need_sids:
                selected = _choose_practice_entries(pools.get(sid, ()), config.question_count, personal_config,
                    pair_memo=evaluation_memo.setdefault("paper_pairs", {}))
                personal_coverage[sid] = {e["key"] for _, group in selected for e in group
                    if e["student_id"] == sid and _is_core(e) and e.get("practice_purpose") == "remediation"
                    and e["key"] in needs[sid]}
        grouped_members = (_quality_group_members(needs=needs, pools=pools, recent=recent, config=config,
                                                  personal_coverage=personal_coverage,
                                                  pair_memo=evaluation_memo.setdefault("paper_pairs", {}))
                           if not _selection_only else [])
        groups = [self._chapter_group_summary(
            diagnosis=normalized, members=members, targets=(), needs=needs, config=config,
            candidates=candidates, relations=relations, recent=recent, excluded=excluded, metadata=metadata,
            mastery=mastery, graded_activities=graded_activities, evaluation_memo=evaluation_memo,
            personal_coverage=personal_coverage,
        ) for members in grouped_members]
        if personal_coverage is not None:
            # A group preview recalculates member-specific anchors. Verify its
            # actual selected paper again, rather than trusting the pool trial.
            groups = [group for group in groups if group["ready"]]
        groups.sort(key=lambda group: (not group["ready"], -len(group["targets"]),
                                      -group["compatibility"], -len(group["members"]), group["group_id"]))
        covered = {member["student_id"] for group in groups for member in group["members"]}
        selection = None
        if member_ids:
            if not set(member_ids) <= set(needs):
                raise ValueError("group members are outside the selected student scope")
            selection = self._chapter_group_summary(
                diagnosis=normalized, members=tuple(sorted(set(member_ids))), targets=target_keys, needs=needs, config=config,
                candidates=candidates, relations=relations, recent=recent, excluded=excluded, metadata=metadata,
                mastery=mastery, graded_activities=graded_activities, evaluation_memo=evaluation_memo,
            )
        return {"scope_keys": list(config.group_scope_keys),
                "source_scope_revision": str(diagnosis.get("scope", {}).get("scope_revision") or ""),
                "groups": groups, "selection": selection,
                "summary": {"student_count": len(normalized["students"]),
                            "students_with_needs": sum(1 for student in normalized["students"]
                                                       if needs.get(student["student_id"])),
                            "unlinked_loss_count": unlinked_losses,
                            "grouped_student_count": len(covered),
                            "group_count": len(groups)},
                "unassigned": [{"student_id": student["student_id"], "student_name": student["student_name"],
                                "class_id": student["class_id"],
                                "reason_kind": ("no_group_fit" if needs[student["student_id"]] else "no_direct_evidence"),
                                "reason": ("与其他同学共用一卷时，本人能练到的补弱目标少于单独出卷的四分之三，或可共用的题不足 6 道；建议一人一卷。"
                                           if needs[student["student_id"]] else "暂无足够的直接薄弱证据；无证据、整题或多目标综合失分不按不会处理。")}
                               for student in normalized["students"] if not _selection_only and student["student_id"] not in covered],
                "warnings": ["按同一训练目标多次作答形成的适合难度范围分组，共用卷须保留每位成员至少四分之三的个人补弱练习；无证据不推断薄弱。"]}

    def _chapter_group_summary(
        self, *, diagnosis: Mapping[str, Any], members: Sequence[str], targets: Sequence[str],
        needs: Mapping[str, Mapping[str, Any]], config: PersonalizedRecommendationConfig,
        candidates: Sequence[dict[str, Any]], relations: Sequence[Mapping[str, Any]],
        recent: Mapping[str, set[int]], excluded: set[int],
        metadata: Mapping[int, Mapping[str, Any]],
        mastery: Mapping[tuple[str, str], Mapping[str, Any]],
        graded_activities: Sequence[Mapping[str, Any]] | None = None,
        evaluation_memo: dict | None = None,
        personal_coverage: Mapping[str, set[str]] | None = None,
    ) -> dict[str, Any]:
        profiles = {student["student_id"]: student for student in diagnosis["students"]}
        union = set().union(*(set(needs[sid]) for sid in members)) if members else set()
        keys = tuple(sorted(key for key in (set(targets) if targets else union)
                            if is_training_target(key, self.current_knowledge, config.curriculum_volume_id)))
        issues = []
        warnings = []
        if len(members) < 2:
            issues.append("群体训练至少需要两名学生；单人请使用按学生训练。")
        allowed_targets = set(_scope_leaves(config.group_scope_keys or config.scope_keys, diagnosis=diagnosis, relations=relations,
                                                    resolver=self.current_knowledge, volume_id=config.curriculum_volume_id))
        if not keys or not set(keys) <= allowed_targets:
            issues.append("所选目标不在当前教学范围内，请调整目标。")
        rows = []
        pools: dict[str, set[int]] = {}
        removed: set[int] = set()
        shared_recent = set().union(*(recent.get(sid, set()) for sid in members)) if members else set()
        for key in keys:
            available = [needs[sid][key] for sid in members if key in needs[sid]]
            values = [item["mastery"] for item in available if item.get("mastery") is not None]
            rows.append({"knowledge_key": key, "knowledge_point": available[0]["knowledge_point"] if available else key,
                         "target_kind": target_kind_for_key(key, self.current_knowledge, config.curriculum_volume_id),
                         "min_mastery": min(values, default=0), "max_mastery": max(values, default=0),
                         "median_mastery": median(values) if values else 0,
                         "evidence_count": sum(item["evidence_count"] for item in available),
                         "sparse_member_count": sum(item["evidence_count"] == 1 for item in available),
                         "affected_student_count": len(available), "eligible_member_ids": [],
                         "difficulty_unknown": not values, "target_difficulty": None, "available_question_count": 0})
        scoped_diagnosis = {**diagnosis, "students": [profiles[sid] for sid in members]}
        config = replace(config, paper_mode="shared", target_keys=keys)
        evaluated = self.evaluate_candidates(diagnosis=scoped_diagnosis, config=config, candidates=candidates,
                                            mastery=mastery,
                                            source_metadata=metadata,
                                            recent={sid: recent.get(sid, set()) for sid in members}, excluded=excluded,
                                            evaluation_memo=evaluation_memo, _borrow_inputs=True)
        preview_entries = []
        for sid in members:
            preview_entries.extend(evaluated["pools"][sid])
            warnings.extend(evaluated["warnings"][sid])
        preview_entries = _common_entries(preview_entries, members)
        for row in rows:
            matching = [entry for entry in preview_entries if entry["key"] == row["knowledge_key"]]
            row["available_question_count"] = len({entry["candidate"]["question_id"] for entry in matching})
            row["eligible_member_ids"] = sorted({entry["student_id"] for entry in matching})
            row["target_difficulty"] = median(entry["target"]["target_difficulty"] for entry in matching) if matching else None
            if not matching:
                warnings.append("部分训练目标暂无符合原小问任务的核心题，将如实保留缺口，可补充题库或安排个人训练。")
        preview = _choose_practice_entries(preview_entries, config.question_count, config,
            pair_memo=evaluation_memo.setdefault("paper_pairs", {}) if evaluation_memo is not None else None)
        count = len(preview)
        if personal_coverage is not None:
            retained = {sid: {e["key"] for _, entries in preview for e in entries
                             if e["student_id"] == sid and _is_core(e)
                             and e.get("practice_purpose") == "remediation" and e["key"] in needs[sid]}
                        for sid in members}
            if any(len(retained[sid]) < GROUP_MIN_RETENTION * len(personal_coverage.get(sid, ()))
                   for sid in members):
                issues.append("共用卷未保留每位成员至少四分之三的个人补弱目标；建议个人训练。")
        if not count:
            issues.append("当前成员需求暂无适用题目，请补充题库或调整目标。")
        if any(row["sparse_member_count"] for row in rows):
            warnings.append("部分成员仅有一次清晰作答，证据较少，请核对名单。")
        if count < config.question_count:
            warnings.append("符合范围、适合难度及整卷限制的题目不足；正式草稿将如实列出缺口。")
        if any(entry["selection_kind"] == "supplement" for entry, _ in preview):
            warnings.append("范围内新练习不计作已证实的薄弱目标覆盖。")
        similarities = [_group_similarity(needs[left], needs[right])
                        for index, left in enumerate(members) for right in members[index + 1:]]
        group_id = ":".join((",".join(sorted(members)), ",".join(sorted(keys))))
        return {"group_id": group_id, "members": [
                    {"student_id": sid, "student_name": profiles[sid]["student_name"],
                     "student_code": profiles[sid]["student_code"], "class_id": profiles[sid]["class_id"],
                     "evidence_count": sum(needs[sid][key]["evidence_count"] for key in keys if key in needs[sid]),
                     "targets": [needs[sid][key] for key in keys if key in needs[sid]]}
                    for sid in sorted(members)], "targets": rows,
                "compatibility": round(min(similarities, default=0), 4),
                "ready": not issues, "issues": list(dict.fromkeys(issues)), "warnings": warnings,
                "available_question_count": count, "recent_excluded_count": len(removed),
                "reason": "组内成员共用一套题：每人能练到的补弱目标不少于单独出卷的四分之三，整卷至少 6 道；先覆盖尚未练到的成员失分内容，再增加练习。"}

    def create(
        self,
        *,
        request_token: str,
        diagnosis: Mapping[str, Any],
        config: PersonalizedRecommendationConfig,
        actor_ref: str,
        graded_activities: Sequence[Mapping[str, Any]] | None = None,
        completed_paper_instance_id: str | None = None,
        assembly_snapshot: Mapping[str, Any] | None = None,
        recent_handout_exports: Sequence[tuple[str, int]] = (),
    ) -> dict[str, Any]:
        token = _request_token(request_token)
        actor = _required_text(actor_ref, "actor_ref")
        if assembly_snapshot is not None:
            repeated = self._by_request_token(token)
            if repeated is not None:
                if repeated.get('config', {}).get('assembly_source') != dict(assembly_snapshot):
                    raise RecommendationRequestConflict('assembly request token was reused')
                repeated.pop('_request', None)
                return repeated
            with connect(self.db_path) as connection:
                connection.execute('BEGIN IMMEDIATE')
                same = connection.execute("SELECT r.draft_json FROM personalized_recommendation_drafts d JOIN personalized_recommendation_revisions r USING (draft_id, revision) WHERE d.assembly_revision=? AND d.assembly_class_ids=?",
                    (assembly_snapshot['revision'], _json(assembly_snapshot['class_ids']))).fetchone()
                if same is not None:
                    return self._assembly_reuse_receipt(connection, token, actor, assembly_snapshot, stored_json_text(same['draft_json']))
        normalized_diagnosis = _normalize_diagnosis(diagnosis)
        if graded_activities is None:
            graded_activities = diagnosis.get("_graded_activities")
        config = resolve_practice_scope(config, normalized_diagnosis, self.current_knowledge)
        existing = self._by_request_token(token)
        # An existing strict draft must still accept a replay of its original request.
        if existing is None or existing["_request"].get("config", {}).get("loss_step_matching") == "preferred":
            config = config.for_new_paper()
        request = {
            "diagnosis": {**normalized_diagnosis, "students": [
                {k: v for k, v in student.items() if k != "practice_evidence"}
                for student in normalized_diagnosis["students"]]},
            "config": config.to_dict(),
        }
        if assembly_snapshot is not None:
            request['assembly_snapshot'] = dict(assembly_snapshot)
        if graded_activities is not None:
            request["graded_activities"] = graded_activities
        if existing is not None:
            saved = existing.pop("_request")
            saved["config"] = {"recent_handout_days": 30, **saved["config"]}
            # Compare the saved request directly. Local generation has no
            # independent fingerprint or legacy hash variants.
            if not completed_paper_instance_id and any(saved.get(key) != value for key, value in request.items()):
                raise RecommendationRequestConflict("recommendation request token was reused")
            return existing

        if config.group_scope_keys:
            checked = self.chapter_groups(diagnosis=normalized_diagnosis, config=config,
                                          member_ids=[item["student_id"] for item in normalized_diagnosis["students"]],
                                          target_keys=config.target_keys, graded_activities=graded_activities,
                                          _selection_only=True)["selection"]
            if not checked or not checked["ready"]:
                raise ValueError("selected group no longer has compatible common targets")

        excluded = set()
        student_ids = tuple(str(item["student_id"]) for item in normalized_diagnosis["students"])
        recent_options = dict(
            diagnosis=normalized_diagnosis, graded_activities=graded_activities,
            recent_activity_count=config.recent_activity_count, purpose=config.purpose,
            completed_paper_instance_id=completed_paper_instance_id,
        )
        if assembly_snapshot is not None:
            recent, _ = self.assembly_recent(student_ids, **recent_options)
        else:
            recent = self._recent_question_ids(student_ids, **recent_options)
        recent_handout = (self._recent_handout_question_ids(student_ids, recent_handout_exports)
                          if config.recent_handout_days else {})
        recent_sources = {sid: ids | recent_handout.get(sid, set()) for sid, ids in recent.items()}
        candidate_scope = self._candidate_scope(normalized_diagnosis, config)
        snapshot = self._source_snapshot(
            question_ids=assembly_snapshot['question_ids'] if assembly_snapshot is not None else (),
            excluded_question_ids=excluded,
            knowledge_keys=candidate_scope,
            candidate_config=config,
            deferred_question_ids=(_recent_material_exclusions(recent_sources, shared=config.paper_mode == "shared")
                                   if assembly_snapshot is None else set()),
        )
        candidates, relations, _ = snapshot
        mastery = self._mastery_snapshot(normalized_diagnosis)
        request["recent_question_ids"] = {sid: sorted(ids) for sid, ids in recent_sources.items()}
        if assembly_snapshot is not None:
            self.validate_paper_questions(assembly_snapshot['question_ids'], request['config'])
            if any(q in ids for ids in recent.values() for q in assembly_snapshot['question_ids']):
                raise ValueError('班级卷含近期原题，请调整题目或近期排除次数。')
            draft = self._build_fixed_class_draft(normalized_diagnosis, config, candidates, assembly_snapshot)
        else:
            draft = self._build_draft(
                diagnosis=normalized_diagnosis, config=config, candidates=candidates,
                relations=relations, mastery=mastery, recent=recent, excluded_question_ids=excluded,
                graded_activities=graded_activities, recent_handout=recent_handout,
            )
        draft_id = secrets.token_hex(32)
        stored = {
            "draft_id": draft_id,
            "status": "draft",
            "revision": 1,
            "generated_at": self.clock().isoformat(),
            "needs_update": False,
            **draft,
            "history": [
                {
                    "action": "created",
                    "actor_ref": actor,
                    "reason": "教师生成个性化推荐草稿",
                    "revision": 1,
                }
            ],
        }
        encoded_request = _json(request)
        encoded_draft = _json(stored)
        with connect(self.db_path) as write_connection:
            write_connection.execute("BEGIN IMMEDIATE")
            if assembly_snapshot is not None:
                same = write_connection.execute("SELECT r.draft_json FROM personalized_recommendation_drafts d JOIN personalized_recommendation_revisions r USING (draft_id, revision) WHERE d.assembly_revision=? AND d.assembly_class_ids=?",
                    (assembly_snapshot['revision'], _json(assembly_snapshot['class_ids']))).fetchone()
                if same is not None:
                    return self._assembly_reuse_receipt(write_connection, token, actor, assembly_snapshot, stored_json_text(same['draft_json']))
            row = write_connection.execute(
                """
                SELECT d.request_json, r.draft_json
                FROM personalized_recommendation_drafts d
                JOIN personalized_recommendation_revisions r USING (draft_id, revision)
                WHERE request_token = ?
                """,
                (token,),
            ).fetchone()
            if row is not None:
                saved = load_stored_json(row["request_json"])
                if not completed_paper_instance_id and any(saved.get(key) != value for key, value in request.items() if key != "recent_question_ids"):
                    raise RecommendationRequestConflict(
                        "recommendation request token was reused"
                    )
                return load_stored_json(row["draft_json"])
            students_json = _json([
                {
                    "student_id": str(student.get("student_id") or ""),
                    "student_name": str(student.get("student_name") or ""),
                    "class_id": str(student.get("class_id") or ""),
                    "item_count": len(student.get("items") or []),
                    "estimated_minutes": student.get("estimated_minutes"),
                }
                for student in stored.get("students", [])
            ])
            write_connection.execute(
                """
                INSERT INTO personalized_recommendation_drafts (
                    draft_id, request_token, input_fingerprint,
                    result_version, engine_version, source_version,
                    request_json, assembly_revision, assembly_class_ids,
                    status, revision, created_by,
                    purpose, paper_mode, question_count, students_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', 1, ?, ?, ?, ?, ?)
                """,
                (
                    draft_id,
                    token,
                    "0" * 64,  # Unused legacy column.
                    draft_id,
                    "",
                    draft_id,
                    encode_stored_json(encoded_request),
                    (
                        None
                        if assembly_snapshot is None
                        else assembly_snapshot["revision"]
                    ),
                    (
                        None
                        if assembly_snapshot is None
                        else _json(assembly_snapshot["class_ids"])
                    ),
                    actor,
                    "handout" if getattr(config, "purpose", "") == "handout" else "training",
                    getattr(config, "paper_mode", None),
                    getattr(config, "question_count", None),
                    students_json,
                ),
            )
            write_connection.execute(
                "INSERT INTO personalized_recommendation_revisions (draft_id, revision, draft_json) VALUES (?, 1, ?)",
                (draft_id, encode_stored_json(encoded_draft)),
            )
            write_connection.execute(
                """
                INSERT INTO personalized_recommendation_events (
                    draft_id, request_token, command_hash, action,
                    actor_ref, reason, expected_revision,
                    resulting_revision, before_json, after_json
                ) VALUES (?, ?, ?, 'created', ?, ?, 0, 1, '{}', '{}')
                """,
                (
                    draft_id,
                    token,
                    "0" * 64,  # Unused legacy column.
                    actor,
                    "教师生成个性化推荐草稿",
                ),
            )
            write_connection.commit()
        return stored

    def resolve_target_names(
        self, target_names: Sequence[str]
    ) -> tuple[str, ...]:
        names = tuple(
            dict.fromkeys(
                str(value or "").strip()
                for value in target_names
                if str(value or "").strip()
            )
        )
        if not names:
            return ()
        result: list[str] = []
        for name in names:
            matches = self.current_knowledge.resolve(name)
            if not matches:
                raise ValueError(
                    f"training target is not uniquely governed: {name}"
                )
            for match in matches:
                if match.stable_key not in result:
                    result.append(match.stable_key)
        return tuple(result)

    def get(self, draft_id: str) -> dict[str, Any]:
        return self.read_saved_draft(self.db_path, draft_id)

    @staticmethod
    def read_saved_draft(db_path: Path, draft_id: str) -> dict[str, Any]:
        clean_id = _draft_id(draft_id)
        with connect(db_path) as connection:
            row = connection.execute(
                "SELECT r.draft_json, d.created_at FROM personalized_recommendation_drafts d JOIN personalized_recommendation_revisions r USING (draft_id, revision) WHERE d.draft_id=?",
                (clean_id,),
            ).fetchone()
            if row is None:
                raise RecommendationDraftNotFound(clean_id)
            result = load_stored_json(row["draft_json"])
            changed = bool(result.get("needs_update"))
            related = sorted({int(item["question_id"])
                              for student in result.get("students", ())
                              for item in student.get("items", ()) if item.get("question_id")})
            if row["created_at"]:
                for start in range(0, len(related), 64):
                    batch = related[start:start + 64]
                    marks = ",".join("?" for _ in batch)
                    changed = changed or bool(connection.execute(
                        f"SELECT 1 FROM questions WHERE id IN ({marks}) AND julianday(updated_at)>julianday(?) LIMIT 1",
                        (*batch, str(row["created_at"])),
                    ).fetchone())
            result.setdefault("generated_at", row["created_at"])
            result["needs_update"] = changed
        return result

    def ensure_current(self, draft_id: str) -> dict[str, Any]:
        """Read a saved draft by identity; updates never prevent continuation."""
        return self.get(draft_id)

    def edit(
        self,
        draft_id: str,
        command: RecommendationEditCommand,
    ) -> dict[str, Any]:
        clean_id = _draft_id(draft_id)
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT d.revision, d.status, d.paper_mode, d.request_json, r.draft_json
                FROM personalized_recommendation_drafts d
                JOIN personalized_recommendation_revisions r USING (draft_id, revision)
                WHERE d.draft_id = ?
                """,
                (clean_id,),
            ).fetchone()
            if row is None:
                raise RecommendationDraftNotFound(clean_id)
            current_revision = int(row["revision"])
            if int(command.expected_revision) != current_revision:
                raise RecommendationRevisionConflict(
                    command.expected_revision,
                    current_revision,
                )
            if str(row["status"]) != "draft":
                raise RecommendationEditInvalid(
                    "reviewed recommendation cannot be changed"
                )
            draft = load_stored_json(row["draft_json"])
            if (row["paper_mode"] or draft.get("config", {}).get("paper_mode")
                    or load_stored_json(row["request_json"]).get("config", {}).get("paper_mode")) == "shared":
                raise RecommendationEditInvalid(
                    "shared paper questions cannot be edited per student"
                )
            change = self._apply_edit(
                draft,
                draft_id=clean_id,
                stored_request=row["request_json"],
                command=command,
            )
            if change is None:
                return {**draft, "needs_update": True}
            before, after = change
            next_revision = current_revision + 1
            draft["revision"] = next_revision
            draft["history"].append(
                {
                    "action": _past_action(command.action),
                    "actor_ref": command.actor_ref.strip(),
                    "reason": command.reason.strip(),
                    "student_id": command.student_id.strip(),
                    "item_id": command.item_id.strip(),
                    "revision": next_revision,
                    "before_question_id": before.get("question_id"),
                    "after_question_id": after.get("question_id"),
                }
            )
            for field in ("result_version", "source_version", "engine_version"):
                draft.pop(field, None)
            encoded = _json(draft)
            connection.execute(
                "INSERT INTO personalized_recommendation_revisions (draft_id, revision, draft_json) VALUES (?, ?, ?)",
                (clean_id, next_revision, encode_stored_json(encoded)),
            )
            connection.execute(
                """
                UPDATE personalized_recommendation_drafts
                SET result_version = ?,
                    revision = ?,
                    updated_at = datetime('now','localtime'),
                    students_json = ?
                WHERE draft_id = ?
                """,
                (
                    clean_id,
                    next_revision,
                    _json([
                        {
                            "student_id": str(s.get("student_id") or ""),
                            "student_name": str(s.get("student_name") or ""),
                            "class_id": str(s.get("class_id") or ""),
                            "item_count": len(s.get("items") or []),
                            "estimated_minutes": s.get("estimated_minutes"),
                        }
                        for s in draft.get("students", [])
                    ]),
                    clean_id,
                ),
            )
            connection.execute(
                """
                INSERT INTO personalized_recommendation_events (
                    draft_id, request_token, command_hash, action,
                    actor_ref, reason, expected_revision,
                    resulting_revision, before_json, after_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clean_id,
                    command.request_token,
                    "0" * 64,  # Unused legacy column.
                    _past_action(command.action),
                    command.actor_ref.strip(),
                    command.reason.strip(),
                    current_revision,
                    next_revision,
                    _json(before),
                    _json(after),
                ),
            )
        return draft

    def _source_practice_metadata(self, diagnosis: Mapping[str, Any], *,
                                  include_solutions: bool = False) -> dict[int, dict[str, Any]]:
        """Keep frozen exam sources; current-bank reads only support compatibility inputs."""
        result: dict[int, dict[str, Any]] = {}
        ids: set[int] = set()
        frozen_needing_difficulty: set[int] = set()
        frozen = diagnosis.get("_exam_source_metadata") or {}
        for student in diagnosis.get("students", []):
            for point in student.get("weak_points", []):
                for ref in point.get("source_question_refs", []):
                    qid = int(ref.get("bank_question_id") or 0)
                    if qid <= 0:
                        continue
                    session, item = str(ref.get("session_id") or ""), str(ref.get("question_id") or "")
                    source = frozen.get(session, {}).get(item)
                    if source is not None:
                        result.setdefault(qid, {}).setdefault("exam_sources", {}).setdefault(session, {})[item] = source
                        if (_difficulty((ref.get("assessment") or {}).get("part_difficulty")) is None
                                and _aligned_exam_source(ref, source)):
                            frozen_needing_difficulty.add(qid)
                    elif not (ref.get("source_kind") in {"current_exam", "historical_exam"}
                              and (ref.get("assessment") or {}).get("evidence_version_id")):
                        ids.add(qid)
        ordered_ids = sorted(ids)
        if not (ordered_ids or frozen_needing_difficulty or include_solutions):
            return result
        facets_index = target_index(self.current_knowledge)
        from question_bank.solution_evidence.part_assessments import load_profiles
        for start in range(0, len(ordered_ids), 64):
            batch = ordered_ids[start:start + 64]
            marks = ",".join("?" for _ in batch)
            with connect(self.db_path) as conn:
                rows = conn.execute(f"SELECT * FROM questions WHERE id IN ({marks}) AND is_deleted=0", batch).fetchall()
                tags = conn.execute(f"SELECT question_id, tag_type, tag_value FROM question_tags WHERE question_id IN ({marks})", batch).fetchall()
                features = conn.execute(f"SELECT * FROM question_part_difficulty_features WHERE is_active=1 AND question_id IN ({marks})", batch).fetchall()
            profiles = load_profiles(self.db_path, batch, data_root=self.data_root)
            from question_bank.solution_evidence import SolutionEvidenceRepository
            evidence_repository = SolutionEvidenceRepository(self.db_path)

            for row in rows:
                qid = int(row["id"])
                values: dict[str, list[str]] = {}
                for tag in tags:
                    if int(tag["question_id"]) == qid:
                        values.setdefault(str(tag["tag_type"]), []).append(str(tag["tag_value"]))
                keys = sorted({identity.stable_key for kind in ("knowledge_point", "canonical_knowledge_id")
                               for value in values.get(kind, []) for identity in self.current_knowledge.resolve(value)})
                profile = profiles.get(qid) or {}
                source_parts = (profile.get("evidence") or {}).get("parts", []) if profile.get("available") else []
                source_version_id = str(profile.get("evidence_version_id") or "")
                if not source_parts:
                    latest = evidence_repository.latest(qid)
                    if latest and latest.get("status") in {"proposed", "approved"}:
                        source_parts = (latest.get("evidence") or {}).get("parts", [])
                        source_version_id = str(latest.get("evidence_version_id") or source_version_id)
                part_features = [feature for feature in features if feature["question_id"] == qid]
                result[qid] = {**result.get(qid, {}), "question_difficulty": _difficulty(row["difficulty"]), "direct_keys": keys,
                               "topic_keys": topic_keys(values.get("knowledge_point", []), self.current_knowledge, facets_index),
                               "question_type": str(row["question_type"] or ""),
                               "practice_tags": values,
                               "question_text": str(row["question_text"] or ""),
                               "secondary_type_keys": sorted(k for k in values.get("secondary_type", ()) if is_type_key(k)),
                               "difficulty_features": _active_difficulty_features(part_features),
                               "part_difficulties": {str(feature["part_id"]): difficulty for feature in part_features
                                                     if (difficulty := _difficulty(feature["formula_difficulty"])) is not None},
                               "parts": source_parts,
                               "evidence_version_id": source_version_id}
                if include_solutions:
                    result[qid]["solution_observable"] = _worked_solution(str(row["answer_text"] or ""))
        # Frozen exam sources keep their frozen links, but the bank question's
        # stem and secondary types are whole-question properties used by
        # type-mode matching and anchored similarity (§3.5).
        missing = sorted(qid for qid, item in result.items() if "question_text" not in item)
        for start in range(0, len(missing), 64):
            batch = missing[start:start + 64]
            marks = ",".join("?" for _ in batch)
            with connect(self.db_path) as conn:
                columns = "id, question_text, difficulty, answer_text" if include_solutions else "id, question_text, difficulty"
                texts = conn.execute(f"SELECT {columns} FROM questions WHERE id IN ({marks}) AND is_deleted=0", batch).fetchall()
                tags = conn.execute(f"SELECT question_id, tag_value FROM question_tags WHERE tag_type='secondary_type' AND question_id IN ({marks})", batch).fetchall()
            profiles = load_profiles(self.db_path, [qid for qid in batch if qid in frozen_needing_difficulty],
                                     data_root=self.data_root)
            secondary: dict[int, list[str]] = {}
            for tag in tags:
                value = str(tag["tag_value"])
                if is_type_key(value):
                    secondary.setdefault(int(tag["question_id"]), []).append(value)
            for row in texts:
                qid = int(row["id"])
                result[qid]["question_text"] = str(row["question_text"] or "")
                result[qid]["question_difficulty"] = _difficulty(row["difficulty"])
                profile = profiles.get(qid, {})
                if profile.get("available"):
                    result[qid]["part_difficulty_version_id"] = profile["evidence_version_id"]
                    result[qid]["part_difficulties"] = {str(part["part_id"]): difficulty for part in profile["parts"]
                                                       if (difficulty := _difficulty(part["difficulty"])) is not None}
                result[qid]["secondary_type_keys"] = sorted(secondary.get(qid, []))
                if include_solutions:
                    result[qid]["solution_observable"] = _worked_solution(str(row["answer_text"] or ""))
        return result

    def _links_for_metadata(
        self, metadata: Mapping[int, Mapping[str, Any]],
    ) -> dict[str, Any]:
        from question_bank.solution_evidence.knowledge_links import load_point_links
        version_ids = [
            str(item.get("evidence_version_id") or "")
            for item in metadata.values()
            if item.get("evidence_version_id")
        ]
        db_path = getattr(self, "db_path", None)
        if not version_ids or db_path is None:
            return {}
        return load_point_links(db_path, version_ids, self.current_knowledge.release_id)

    def _enrich_source_ref(
        self,
        ref: Mapping[str, Any],
        metadata: Mapping[int, Mapping[str, Any]],
        links_by_version: Mapping[str, Mapping[str, Sequence[Any]]] | None = None,
        part_cache: dict | None = None,
        *, copy_fields: bool = True,
    ) -> dict[str, Any]:
        # Internal selectors only read nested source fields. Public callers keep
        # independent copies; draft serialization also copies at its boundary.
        clone = deepcopy if copy_fields else lambda value: value
        if ref.get("source_kind") == "training":
            # Only the returned paper's frozen criteria describe this response.
            return clone(ref)
        source = metadata.get(int(ref.get("bank_question_id") or 0), {})
        ref = _exam_ref_with_difficulty(ref, source)
        assessment = ref.get("assessment") or {}
        frozen = _frozen_exam_source(ref, source)
        if frozen is not None or (ref.get("source_kind") in {"current_exam", "historical_exam"}
                                 and assessment.get("evidence_version_id")):
            # The same bank question and part id may recur in several exams.
            # Their frozen links and point meanings must never share the live
            # bank-part cache or be overwritten by today's source metadata.
            aligned = _aligned_exam_source(ref, frozen)
            enriched = deepcopy(ref) if copy_fields else dict(ref)
            enriched.update({key: clone(frozen[key]) if aligned and key in frozen else default
                for key, default in (("direct_keys", []), ("target_facets", []),
                    ("practice_observations_by_key", {}), ("direct_fine_terms", []))})
            enriched["task_evidence_version_matches"] = aligned
            enriched["source_alignment_reason"] = ("frozen_exam_source" if aligned else
                "frozen_source_missing" if frozen is None else "frozen_source_mismatch")
            enriched["question_text"] = source.get("question_text")
            enriched["secondary_type_keys"] = clone(source.get("secondary_type_keys") or [])
            return enriched
        enriched = {**(deepcopy(ref) if copy_fields else ref), **{key: clone(source[key]) for key in
                    ("direct_keys", "practice_tags", "question_type", "difficulty_features",
                     "question_text", "secondary_type_keys") if source.get(key)}}
        part_id = assessment.get("evidence_part_id") or assessment.get("part_id")
        cache_key = (int(ref.get("bank_question_id") or 0), str(part_id or ""))
        if part_cache is not None and cache_key in part_cache:
            enriched.update(clone(part_cache[cache_key]))
            if part_cache[cache_key]:
                enriched["task_evidence_version_matches"] = bool(assessment.get("evidence_version_id")) and (
                    str(assessment["evidence_version_id"]) == str(source.get("evidence_version_id") or ""))
            return enriched
        parts = [part for part in source.get("parts", []) if not part_id or part.get("part_id") == part_id]
        if parts:
            version_links = (
                (links_by_version or {}).get(str(source.get("evidence_version_id") or ""))
                if source.get("evidence_version_id")
                else None
            )
            part_metadata = _question_evidence_metadata(
                {"parts": parts}, self.current_knowledge,
                links=version_links)
            enriched["direct_keys"] = part_metadata["stable_keys"]
            enriched["practice_observations_by_key"] = part_metadata["practice_observations_by_key"]
            enriched["task_evidence_version_matches"] = bool(assessment.get("evidence_version_id")) and (
                str(assessment["evidence_version_id"]) == str(source.get("evidence_version_id") or ""))
            enriched["direct_fine_terms"] = sorted({term for observations in part_metadata["practice_observations_by_key"].values()
                                                     for part in observations for term in part.get("fine_terms", [])})
            facets = part_facets({"parts": source.get("parts", [])}, version_links, self.current_knowledge,
                                 target_index(self.current_knowledge), source.get("topic_keys", []))
            enriched["target_facets"] = [item for item in facets if not part_id or item["part_id"] == part_id]
        if part_cache is not None:
            part_cache[cache_key] = {key: enriched[key] for key in
                ("direct_keys", "practice_observations_by_key", "direct_fine_terms", "target_facets") if parts and key in enriched}
        return enriched

    def _candidate_entries(
        self, *, profile: Mapping[str, Any], targets: Sequence[Mapping[str, Any]],
        candidates: Sequence[dict[str, Any]], metadata: Mapping[int, Mapping[str, Any]],
        config: PersonalizedRecommendationConfig, supplement_keys: Sequence[str],
        recent: set[int], excluded: set[int],
        source_part_cache: dict | None = None,
        target_match_cache: dict | None = None,
        source_links: Mapping[str, Mapping[str, Sequence[Any]]] | None = None,
        eligibility_cache: dict | None = None,
        target_evaluation_cache: dict | None = None,
        target_identities: Sequence[tuple] | None = None,
        preference_cache: dict | None = None,
        fixed_candidate_inputs: dict | None = None,
        _borrow_inputs: bool = False,
        direct_only: bool = False,
        core_only: bool = False,
        assembly_window: str | None = None,
        step_facts: Mapping[int, tuple] | None = None,
        review_target_status: dict[str, dict[str, Any]] | None = None,
        gap_rejections: dict[tuple[str, int], str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Shared per-student evaluation for draft, group, teacher shortlist and edit."""
        compare_stems = (fixed_candidate_inputs or {}).get("compare_stems")
        if compare_stems is None:
            compare_stems = _stem_comparison()
            if fixed_candidate_inputs is not None:
                fixed_candidate_inputs["compare_stems"] = compare_stems
        eligibility_key = (id(candidates), config, frozenset(recent | excluded))
        eligible = eligibility_cache.get(eligibility_key) if eligibility_cache is not None else None
        if eligible is None:
            eligible = self._eligible_candidates(
                candidates, stage="direct", target_keys=(), maintenance=True, used=set(),
                recent=recent, excluded=excluded, config=config,
                allowed_keys=_allowed_keys_for_config(config, self.current_knowledge),
                paper_level_max=_paper_level_limit_for_volume(config.curriculum_volume_id))
            if eligibility_cache is not None:
                eligibility_cache[eligibility_key] = eligible
        entries, warnings = [], []
        scope = set(supplement_keys)
        supplement_scope = (set() if core_only else
                            {key for key in scope if is_training_target(key, self.current_knowledge, config.curriculum_volume_id)})
        ordered_supplement_scope = tuple(sorted(supplement_scope))
        index = target_index(self.current_knowledge)
        links = source_links if source_links is not None else self._links_for_metadata(metadata)
        auxiliary_plans = {}
        matched_ids, suitable_ids = set(), set()
        eligible_ids = frozenset(candidate["question_id"] for candidate in eligible)
        profile_key = (
            str(profile["student_id"])
            if target_evaluation_cache is not None else None
        )
        rate = _rate(profile.get("score_rate"))
        standing = profile.get("exam_standing_tier")
        foundation = standing == "support" or (rate is not None and rate <= .30)
        advanced = not foundation and (standing == "top" or (not standing and rate is not None and rate >= .80))
        individual_training = config.purpose == "training" and config.paper_mode == "individual" and config.remediation_only
        adapt_new_difficulty = individual_training and advanced and config.max_unmeasured_questions > 0
        high_consolidation = individual_training and config.max_consolidation_questions > 0
        for position, target in enumerate(targets):
            key = str(target.get("stable_key") or target.get("knowledge_key"))
            target_kind = target_kind_for_key(key, self.current_knowledge, config.curriculum_volume_id)
            layered_target = target_kind in {"type", "knowledge"}
            cache_key = ((id(candidates), id(metadata), profile_key,
                          target_identities[position] if target_identities is not None else id(target),
                          config.difficulty_max, config.loss_step_matching, tuple(supplement_keys), direct_only, core_only,
                          adapt_new_difficulty, high_consolidation, assembly_window)
                         if target_evaluation_cache is not None and gap_rejections is None
                         and not target.get("loss_step_keys") else None)
            cached = target_evaluation_cache.get(cache_key) if target_evaluation_cache is not None else None
            if cached is not None and (eligible_ids == cached["eligible_ids"] if advanced else eligible_ids <= cached["eligible_ids"]):
                # The sparse advanced window depends on the exact eligible set.
                # Shared mode removes the members' recent-original union. Keep
                # the original candidate order and recalculate warning counts.
                entries.extend(dict(cached["entries"][candidate["question_id"]]) for candidate in eligible
                               if candidate["question_id"] in cached["entries"])
                matched_ids.update(cached["matched_ids"] & eligible_ids)
                suitable_ids.update(cached["suitable_ids"] & eligible_ids)
                if review_target_status is not None:
                    review_target_status[key] = cached["review_status"]
                for warning in cached["warnings"]:
                    if warning not in warnings:
                        warnings.append(warning)
                continue
            target_start = len(entries)
            target_loss = None
            target_matched, target_suitable, target_warnings = set(), set(), []
            refs = [self._enrich_source_ref(r, metadata, links, source_part_cache,
                                           copy_fields=not _borrow_inputs)
                    for r in target.get("source_question_refs", [])]
            if any(r.get("source_alignment_reason") in {"frozen_source_missing", "frozen_source_mismatch"} for r in refs):
                warning = "部分历史作答缺少可对应的冻结来源，已保留整体表现；未借用题库最新步骤作精确补弱。"
                if warning not in warnings:
                    warnings.append(warning)
                target_warnings.append(warning)
            enriched = {**target, "stable_key": key, "source_question_refs": refs}
            if config.purpose == "training" and config.paper_mode == "individual":
                if priority := _practice_priority(enriched):
                    enriched["practice_priority"] = priority
            losses = _loss_refs(enriched)
            ref = (losses or refs or [{}])[0]
            valid_refs = _effective_target_refs(enriched)
            purpose = "remediation" if losses else "consolidation" if valid_refs else "new"
            if not losses:
                enriched.pop("loss_step_keys", None)
                enriched.pop("repeated_step_loss", None)
            lost_steps = frozenset(enriched.get("loss_step_keys", ()))
            allow_type_practice = (config.loss_step_matching == "preferred" and target_kind == "type"
                                   and purpose == "remediation")
            recent_sources = {int(r.get("bank_question_id") or 0) for r in refs} & recent if allow_type_practice else set()
            recent_reprints = [_reprint_texts(metadata[qid]) for qid in recent_sources
                               if metadata.get(qid, {}).get("solution_observable")]
            diagnostic = not (valid_refs or lost_steps) and _coarse_loss(enriched)
            enriched["diagnostic_check"] = diagnostic
            type_reference = (_type_reference_loss(losses, enriched.get("need_stats") or {}, stable=enriched.get("tier") == "stable")
                              if is_type_key(key) and losses else None)
            if type_reference is not None:
                reference_plans = _type_reference_plans(type_reference, enriched, config.difficulty_max, profile)
                plan = reference_plans[2]
                if plan is None and (lost_steps or assembly_window is not None):
                    plan = _difficulty_plan({}, profile.get("score_rate"), config.difficulty_max, enriched, profile)
                    reference_plans = {1: plan, 2: plan}
                if plan is None:
                    warning = "部分失分题型的参照题缺少可核对的原题难度，未用统一难度代替，已保留补弱缺口。"
                    if warning not in warnings:
                        warnings.append(warning)
                    continue
                ref = type_reference
                anchor_refs = [type_reference]
                task_target = {**enriched, "source_question_refs": anchor_refs}
            else:
                plan = _difficulty_plan({}, profile.get("score_rate"), config.difficulty_max, enriched, profile)
                anchor_refs = losses or refs
                task_target = enriched
            if high_consolidation and purpose == "consolidation" and enriched.get("tier") == "stable":
                plan = {**plan, "aim": plan["maximum"], "basis": plan["basis"] + "，掌握稳定，优先较高难度巩固"}
                anchor_refs = []
            if foundation:
                demonstrated = [d for r in valid_refs if float(r["score_awarded"]) >= .75 * float(r["full_score"])
                                and (d := _difficulty((r.get("assessment") or {}).get("part_difficulty") or r.get("question_difficulty"))) is not None]
                ceiling = min(config.difficulty_max, max(2.5, median(demonstrated) if demonstrated else 0.))
                baseline = plan["baseline_aim"] if plan.get("repeated_stall") else plan["aim"]
                aim = min(ceiling, max(1., min(2.5, baseline)))
                plan = {**plan, "minimum": 1., "maximum": ceiling, "aim": aim, "starter": min(aim, 1.5),
                        "consolidation": aim, "foundation_first": True,
                        "basis": "结合历史得分与本目标实际作答，优先单问基础题"}
                if plan.get("repeated_stall"):
                    plan = _scaffold_plan(plan)
                if type_reference is not None:
                    reference_plans = {1: plan, 2: plan}
            written_source = bool(type_reference and (_is_written_question(type_reference) or
                any(part.get("response_mode") == "process_required" for part in _loss_practice_parts(type_reference, key))))
            relaxed_loss_plan = None
            relaxed_loss_entries = []
            has_same_type_in_window = False
            if not foundation and purpose == "remediation" and is_type_key(key) and (failed_top := plan.get("failed_top")):
                relaxed_maximum = min(config.difficulty_max, failed_top + 1)
                if plan["maximum"] < relaxed_maximum:
                    relaxed_loss_plan = {**plan, "maximum": relaxed_maximum, "uncapped_maximum": failed_top + 1,
                                         "basis": plan["basis"] + "，常规窗口无候选，上限放宽至失分题难度 + 1 级"}
            easier_plan = None
            easier_entries = []
            lower_new_entries = []
            has_new_in_window = False
            if advanced and losses and plan.get("model_based") and not (plan.get("hard_loss") or plan.get("repeated_stall")):
                # The displayed probability uses the nearest whole difficulty level.
                levels = [n for n in range(1, 11) if .55 <= _estimated_success(plan, n) <= .90]
                if levels:
                    lo = max(1., levels[0] - .5)
                    hi = min(config.difficulty_max, math.nextafter(levels[-1] + .5, 0.))
                    if lo <= hi:
                        easier_plan = {**plan, "minimum": lo, "maximum": hi, "aim": min(hi, max(lo, plan["aim"])),
                                       "basis": "常规候选不足三题，按该目标模型预计做对可能性 55%–90% 补充"}
            elif (config.purpose == "handout" and allow_type_practice and type_reference is not None
                    and plan["model_based"] and plan["minimum"] > 1.0):
                easier_plan = {**plan, "minimum": max(1.0, plan["minimum"] - 1.0),
                               "basis": plan["basis"] + "，常规难度内无合适候选，下限放宽 1 级"}
            tasks = _training_tasks(task_target)
            local_tasks = _repeated_local_tasks(enriched) if not losses else []
            if local_tasks:
                tasks = local_tasks
                selected_local = True
            else:
                selected_local = False
            loss_parts = [(r, _loss_practice_parts(r, key)) for r in (anchor_refs if type_reference else losses)]
            source_practice_parts = [part for _, parts in loss_parts for part in parts]
            step_tasks = [task for task in tasks if task.get("basis") == "observed_step"]
            task_level = (_task_evidence_level(source_practice_parts)
                          if any(task["code"] == "point_task" for task in tasks) else "target_only")
            preference_refs = [(r, _training_tasks({"stable_key": key, "source_question_refs": [r]}))
                               for r in anchor_refs]
            preference_inputs = [
                (r, tasks, _json({
                    "direct_keys": r.get("direct_keys"), "practice_tags": r.get("practice_tags"),
                    "question_type": r.get("question_type"), "difficulty_features": r.get("difficulty_features", []),
                    "causes": [{"pattern": cause.get("pattern"), "pattern_status": cause.get("pattern_status")}
                               for cause in r.get("causes", [])],
                    }) if preference_cache is not None else None,
                 _json([{"code": task["code"], "response_modes": task.get("response_modes"), **({"goal": task["goal"]} if "goal" in task else {})}
                        for task in tasks]) if preference_cache is not None else None)
                for r, tasks in preference_refs]

            def preference(candidate):
                scores = []
                for ref, tasks, signature, task_signature in preference_inputs:
                    similarity = (compare_stems(str(ref.get("question_text") or ""),
                                                   str(candidate.get("question_text") or ""))
                                  if layered_target else 0.)
                    identity = (id(candidate), key, signature, task_signature, similarity)
                    if preference_cache is None:
                        score = _direct_preference(candidate, key, ref, tasks=tasks,
                                                   similarity=similarity)
                    else:
                        if identity not in preference_cache:
                            candidate_id = ("preference", id(candidate))
                            candidate_input = fixed_candidate_inputs.get(candidate_id) if fixed_candidate_inputs is not None else None
                            if candidate_input is None:
                                candidate_input = _preference_candidate_input(candidate)
                                if fixed_candidate_inputs is not None:
                                    fixed_candidate_inputs[candidate_id] = candidate_input
                            preference_cache[identity] = _fixed_preference(candidate_input, key, signature, task_signature, similarity)
                        score = preference_cache[identity]
                    scores.append(score)
                return max(scores, default=0.)
            sources = [part for r in anchor_refs for part in r.get("target_facets", [])]
            # A new exercise uses the selected target, never a fictional wrong answer.
            frozen_source = any((r.get("assessment") or {}).get("evidence_version_id") for r in anchor_refs)
            if not sources and key in index and not frozen_source:
                anchor = index[key]
                frozen_topics = {term for ref in anchor_refs if ref.get("source_kind") == "training"
                                 for part in _loss_practice_parts(ref, key) for point in part.get("evidence_points", ())
                                 for term in point.get("task_terms", ()) if index.get(term, {}).get("kind") == "topic"}
                sources = [{"direct_keys": [key], "skill_keys": [key] if key.startswith("sk_") else [],
                            "type_keys": [key] if is_type_key(key) else [],
                            "topic_keys": [key] if anchor["kind"] == "topic" else sorted(frozen_topics),
                            "section_keys": [anchor["section"]] if anchor["section"] else [],
                            "chapter_keys": [anchor["chapter"]] if anchor["chapter"] else []}]
            # Type targets anchor on the bank text of the student's source
            # questions and their secondary types (§3.5 匹配档位与锚定相似度).
            source_texts = tuple(str(r.get("question_text") or "") for r in anchor_refs
                                 if r.get("question_text")) if layered_target else ()
            source_secondary = tuple(sorted(
                {str(k) for r in anchor_refs for k in r.get("secondary_type_keys", ())
                 if is_type_key(k)})) if is_type_key(key) else ()
            selected_target = {**enriched, "target_difficulty": plan["aim"], "difficulty_plan": plan,
                               "overall_score_rate": _rate(profile.get("score_rate")), "training_tasks": tasks,
                               "target_kind": target_kind,
                               "mastery_level_label": plan.get("mastery_level_label"),
                               "repeated_stall": bool(plan.get("repeated_stall"))}
            if review_target_status is not None:
                review_target_status[key] = {field: selected_target[field] for field in ("mastery_level_label", "repeated_stall")}
            if type_reference is not None:
                selected_target["source_question_refs"] = [type_reference, *(r for r in refs if r != type_reference)]
            # Internal grouping borrows immutable inputs. Keep one target row
            # per difficulty plan instead of copying its evidence for every
            # accepted question. Public evaluation still owns its target dicts.
            selection_targets = {id(plan): selected_target}
            source_match_key = (key, tuple((str(part.get("part_id") or ""),
                *(tuple(part.get(field, ())) for field in ("direct_keys", "topic_keys", "section_keys", "chapter_keys")))
                for part in sources)), source_texts, source_secondary
            source_match_input = _match_facets_input(sources)
            location = index.get(key, {})
            # Match rows contain only the fixed question/source relationship.
            # Resolve the source signature once per target, not per question.
            match_rows = (target_match_cache.setdefault(("rows", id(candidates), source_match_key), {})
                          if target_match_cache is not None else None)
            pool_index = fixed_candidate_inputs if fixed_candidate_inputs is not None else {}

            if key not in pool_index.setdefault("singleton_types", {}):
                pool_index["singleton_types"][key] = singleton_type_sources(
                    self.db_path, self.current_knowledge, (key,)).get(key)
            singleton = pool_index["singleton_types"][key]

            def fixed_relationships():
                for candidate in eligible:
                    if singleton:
                        if config.loss_step_matching == "required" and purpose == "remediation":
                            continue
                        fallback = singleton_type_match(singleton, candidate)
                        if fallback:
                            yield candidate, True, fallback, 0.
                        continue
                    fact = (step_facts or {}).get(candidate["question_id"]) if lost_steps else None
                    if fact and fact[0] == key and key in candidate["stable_keys"] and (tagged := lost_steps & fact[1]):
                        confirmed = sorted(lost_steps & fact[2])
                        focus = frozenset(confirmed) or tagged
                        part = next((p for p in candidate.get("target_facets", ())
                                     if key in p.get("type_keys", ()) and not focus.isdisjoint(p.get("direct_keys", ()))), {})
                        names = {step: (node.display_name if (node := self.current_knowledge.node(step)) else step)
                                 for step in sorted(tagged)}
                        yield candidate, True, {
                            "match_level": 1, "match_label": "同题型",
                            "candidate_part_id": part.get("part_id"),
                            "matched_skill_keys": confirmed, "step_match_keys": confirmed,
                            "step_match_names": [names[step] for step in confirmed],
                            "step_tag_names": [name for step, name in names.items() if step not in confirmed],
                            "step_recovery": config.purpose == "training",
                        }, 0.
                        continue
                    if direct_only and key not in candidate["stable_keys"]:
                        continue
                    if layered_target and sources and candidate.get("target_facets"):
                        # A stem score can only promote a question within the same section.
                        facet_key = ("locations", id(candidate))
                        if facet_key not in pool_index:
                            facets = candidate["target_facets"]
                            pool_index[facet_key] = (
                                {k for part in facets for k in part.get("section_keys", ())},
                                {k for part in facets for k in (*part.get("type_keys", ()), *part.get("topic_keys", ()))},
                                set(candidate.get("secondary_type_keys", ())))
                        sections, direct_keys, secondary_keys = pool_index[facet_key]
                        if (key not in direct_keys and location.get("section") not in sections
                                and not (is_type_key(key) and (key in secondary_keys or direct_keys.intersection(source_secondary)))):
                            continue
                    similarity = (max((compare_stems(text, str(candidate.get("question_text") or ""))
                                       for text in source_texts), default=0.) if layered_target else 0.)
                    if sources and candidate.get("target_facets"):
                        qid = candidate["question_id"]
                        candidate_secondary = tuple(sorted(
                            {str(k) for k in candidate.get("secondary_type_keys", ())
                             if is_type_key(k)})) if is_type_key(key) else ()
                        row_key = (qid, similarity, candidate_secondary)
                        if match_rows is not None and row_key in match_rows:
                            direct, match = match_rows[row_key]
                        else:
                            if target_match_cache is None:
                                matches = [match_target(key, sources, [part], index,
                                                        similarity=similarity,
                                                        source_secondary=source_secondary,
                                                        candidate_secondary=candidate_secondary)
                                           for part in candidate["target_facets"]]
                                matches = [m for m in matches if m]
                            else:
                                candidate_id = ("facets", id(candidate))
                                candidate_input = fixed_candidate_inputs.get(candidate_id) if fixed_candidate_inputs is not None else None
                                if candidate_input is None:
                                    candidate_input = _match_facets_input(candidate["target_facets"])
                                    if fixed_candidate_inputs is not None:
                                        fixed_candidate_inputs[candidate_id] = candidate_input
                                matches = [json.loads(match) for match in _fixed_target_matches(key,
                                    source_match_input, candidate_input,
                                    location.get("section", ""), location.get("chapter", ""),
                                    similarity, source_secondary, candidate_secondary, target_kind)]
                            # Type targets: levels 1-3 are core hits; level 4 stays
                            # supplement only (§3.5). Skill targets keep 1-2 direct.
                            if layered_target:
                                direct_matches = [m for m in matches if m["match_level"] <= 3]
                            else:
                                direct_matches = [m for m in matches if m["match_level"] <= 2
                                                  and key in candidate["stable_keys"]]
                            direct = bool(direct_matches)
                            match = (min(direct_matches or matches, key=lambda m: (m["match_level"], not bool(m.get("matched_topic_keys")), m["candidate_part_id"]))
                                     if matches else None)
                            if match_rows is not None:
                                match_rows[row_key] = direct, match
                        if match is None:
                            continue
                    else:
                        # Class browsing may retain a same-target reference when
                        # an older snapshot lacks its frozen part. No step credit.
                        direct = key in candidate["stable_keys"] and (not frozen_source or assembly_window is not None)
                        if not direct and not supplement_scope.intersection(candidate["stable_keys"]):
                            continue
                        match = {"match_level": (1 if layered_target else 2) if direct else 4,
                                 "match_label": ("同知识点" if target_kind == "knowledge" else "同题型" if target_kind == "type" else "同技能练习") if direct else MATCH_LABELS[4]}
                        if direct and type_reference is not None:
                            match.update(match_level=1, match_label="同题型")
                    yield candidate, direct, match, similarity
            # Reuse only the grouping call's borrowed, fixed inputs.
            if target_match_cache is None or not _borrow_inputs or lost_steps:
                fixed_rows = fixed_relationships()
            else:
                candidate_row_key = ("candidate_rows", id(candidates), source_match_key,
                                     frozen_source, ordered_supplement_scope,
                                     type_reference is not None, direct_only, assembly_window is not None)
                retained_rows = target_match_cache.get(candidate_row_key)
                if retained_rows is not None and eligible_ids <= retained_rows[0]:
                    fixed_rows = retained_rows[1]
                else:
                    fixed_rows = tuple(fixed_relationships())
                    target_match_cache[candidate_row_key] = eligible_ids, fixed_rows
            for candidate, direct, match, similarity in fixed_rows:
                if candidate["question_id"] not in eligible_ids:
                    continue
                if direct_only and not direct:
                    continue
                if core_only and not direct:
                    continue
                if layered_target and not direct:
                    # Same-section-only rows belong to the teacher's assembly
                    # shortlist, never an automatically recommended paper.
                    continue
                if selected_local and not direct:
                    continue
                if diagnostic:
                    # A whole multipart total does not authorise targeted
                    # remediation. Only an independent short result can probe it.
                    parts = candidate.get("practice_observations_by_key", {}).get(match["matched_topic_keys"][0] if match.get("singleton_fallback") else key, ())
                    if (not direct or len(candidate.get("target_facets", ())) != 1
                            or candidate.get("criterion_point_count") != 1 or _is_written_question(candidate)
                            or not any(p.get("response_mode") in {"exact_objective", "short_answer_points"} for p in parts)):
                        continue
                if match.get("singleton_fallback"):
                    matched_key = match["matched_topic_keys"][0]
                elif direct:
                    matched_key = key
                else:
                    supplement_key = ("supplement", tuple(candidate["stable_keys"]), ordered_supplement_scope)
                    if target_match_cache is None:
                        matched_key = _matched_key(candidate["stable_keys"], ordered_supplement_scope)
                    else:
                        if supplement_key not in target_match_cache:
                            target_match_cache[supplement_key] = _matched_key(candidate["stable_keys"], ordered_supplement_scope)
                        matched_key = target_match_cache[supplement_key]
                target_matched.add(candidate["question_id"])
                candidate_plan = plan
                if direct and type_reference is not None:
                    if allow_type_practice and match["match_level"] != 1 and not match.get("singleton_fallback"):
                        continue
                    radius = 1 if abs(candidate["difficulty"] - plan["aim"]) <= 1 else 2
                    candidate_plan = reference_plans[radius]
                if not direct:
                    if matched_key not in auxiliary_plans:
                        point = next((p for p in profile.get("weak_points", []) if p.get("knowledge_key") == matched_key), {})
                        auxiliary_plans[matched_key] = _difficulty_plan({}, profile.get("score_rate"), config.difficulty_max,
                            {**point, "stable_key": matched_key, "source_question_refs": [self._enrich_source_ref(r, metadata, links, source_part_cache)
                             for r in point.get("source_question_refs", [])]}, profile)
                    candidate_plan = auxiliary_plans[matched_key]
                eligible_new = (adapt_new_difficulty and purpose == "new" and direct and key in candidate["stable_keys"]
                                and not (enriched.get("evidence_count", 0) and enriched.get("value", enriched.get("mastery")) is not None))
                if eligible_new and plan["minimum"] <= candidate["difficulty"] <= plan["maximum"]:
                    has_new_in_window = True
                difficulty = candidate["difficulty"]
                lower_new = eligible_new and difficulty < plan["minimum"]
                same_type = direct and key in candidate["stable_keys"] and match["match_level"] == 1
                if assembly_window is not None:
                    fit_weight = _class_fit_weight(candidate_plan, difficulty, assembly_window)
                    if not fit_weight:
                        if gap_rejections is not None:
                            gap_rejections[key, candidate["question_id"]] = "difficulty"
                        continue
                elif not lower_new and not candidate_plan["minimum"] <= difficulty <= candidate_plan["maximum"]:
                    if (easier_plan is not None and direct and key in candidate["stable_keys"]
                            and (not layered_target or match["match_level"] == 1)
                            and easier_plan["minimum"] <= difficulty <= easier_plan["maximum"]):
                        candidate_plan = easier_plan
                    elif (relaxed_loss_plan is not None and same_type
                          and plan["maximum"] < difficulty <= relaxed_loss_plan["maximum"]):
                        candidate_plan = relaxed_loss_plan
                    else:
                        if gap_rejections is not None and direct and is_type_key(key):
                            gap_rejections[key, candidate["question_id"]] = "difficulty"
                        continue
                # Per-student classification must not mutate the shared row.
                match = dict(match)
                # Task expansion cannot affect difficulty or warning counts.
                # Only accepted questions need full-response classification.
                if direct:
                    observations = candidate.get("practice_observations_by_key", {})
                    practice_keys = match["matched_topic_keys"] if match.get("singleton_fallback") else [key]
                    all_parts = [{**part, "task_context": candidate.get("question_text")}
                                 for target in practice_keys for part in observations.get(target, [])]
                    parts = [part for part in all_parts if not match.get("candidate_part_id") or part.get("part_id") == match["candidate_part_id"]]
                    specific_tasks = step_tasks or [task for task in tasks if task["code"] == "point_task"]
                    if not match.get('singleton_fallback') and specific_tasks and not match.get("step_match_keys") and not any(_practice_part_fits(part, specific_tasks) for part in parts):
                        qualified = {part["part_id"] for part in all_parts if _practice_part_fits(part, specific_tasks)}
                        alternatives = [match_target(key, sources, [facet], index, similarity=similarity,
                            source_secondary=source_secondary, candidate_secondary=candidate.get("secondary_type_keys", ()))
                            for facet in candidate.get("target_facets", ()) if facet.get("part_id") in qualified]
                        alternatives = [row for row in alternatives if row and row["match_level"] <= (1 if allow_type_practice else 3 if layered_target else 2)]
                        if alternatives:
                            match.update(min(alternatives, key=lambda row: (row["match_level"], not bool(row.get("matched_topic_keys")), row["candidate_part_id"])))
                            parts = [part for part in all_parts if part["part_id"] == match["candidate_part_id"]]
                    if selected_local and (candidate.get("criterion_point_count", 0) not in {1, 2}
                                           or not any(_practice_part_fits(part, tasks) for part in parts)):
                        continue
                    role = "step_practice"
                    if purpose == "remediation":
                        if recent_reprints:
                            reprint_texts = _reprint_texts(candidate)
                            if any(_same_reprint(reprint_texts, source) for source in recent_reprints):
                                if gap_rejections is not None and is_type_key(key):
                                    gap_rejections[key, candidate["question_id"]] = "recent"
                                continue
                        if match.get("singleton_fallback"):
                            role = "supplement"
                        elif match.get("step_match_keys"):
                            role = "step_practice"
                        elif match.get("step_tag_names"):
                            role = "type_practice"
                        elif any(task["code"] != "diagnostic_check" for task in tasks) and not any(_practice_part_fits(part, tasks) for part in parts):
                            if assembly_window is None and not (allow_type_practice and match["match_level"] == 1 and key in candidate["stable_keys"]):
                                continue
                            role = "type_practice"
                        elif task_level != "target_only":
                            solution = str(candidate.get("solution_observable") or "") if len(candidate.get("target_facets", [])) == 1 else ""
                            if any(_full_response_supported(part, tasks, source_practice_parts, solution=solution) for part in parts):
                                role = "full_response"
                    elif not tasks or any(_practice_part_fits(part, tasks) for part in parts):
                        role = "full_response"
                    evidence_level = task_level
                    if evidence_level == "observed_step" and not (step_tasks and any(_practice_part_fits(p, step_tasks) for p in parts)):
                        evidence_level = "observed_task"
                    if match.get("step_match_keys"):
                        evidence_level = "observed_step"
                    if match.get("singleton_fallback"):
                        role, evidence_level = "supplement", "target_only"
                    match.update(practice_role=role, task_evidence_level="target_only" if role == "type_practice" else evidence_level)
                if candidate_plan is not relaxed_loss_plan:
                    has_same_type_in_window = has_same_type_in_window or same_type
                    if not lower_new and candidate_plan is not easier_plan:
                        target_suitable.add(candidate["question_id"])
                if target_loss is None:
                    target_loss = max((1-float(r.get("score_awarded") or 0)/float(r["full_score"]) for r in losses), default=0.)
                if _borrow_inputs:
                    entry_target = selection_targets.get(id(candidate_plan))
                    if entry_target is None:
                        entry_target = {**selected_target, "target_difficulty": candidate_plan["aim"],
                                        "difficulty_plan": candidate_plan}
                        selection_targets[id(candidate_plan)] = entry_target
                else:
                    entry_target = {**selected_target, "target_difficulty": candidate_plan["aim"],
                                    "difficulty_plan": candidate_plan}
                if candidate_plan is relaxed_loss_plan:
                    destination = relaxed_loss_entries
                else:
                    destination = lower_new_entries if lower_new else easier_entries if candidate_plan is easier_plan else entries
                destination.append({"candidate": candidate, "key": key, **match,
                    **({"fit_weight": fit_weight} if assembly_window is not None else {}),
                    "local_practice": selected_local, "prefer_type_match": allow_type_practice, "written_source": written_source,
                    **({"reference_radius": radius, "reference_stem_similarity": similarity}
                       if direct and type_reference is not None else {}),
                    "target": entry_target,
                    "target_section": str(location.get("section") or ""),
                    "matched_key": matched_key, "selection_kind": "direct" if direct else "supplement",
                    "practice_purpose": purpose if direct else "new",
                    "difficulty_basis": candidate_plan["basis"], "evidence_confidence": candidate_plan["confidence"],
                    "student_id": str(profile["student_id"]), "distance": abs(candidate["difficulty"] - candidate_plan["aim"]),
                    "preference": similarity if type_reference is not None else preference(candidate),
                    "loss": target_loss})
            if len(target_suitable) < (3 if advanced else 1):
                entries.extend(easier_entries)
                target_suitable.update(entry["candidate"]["question_id"] for entry in easier_entries)
            if relaxed_loss_entries and not has_same_type_in_window:
                entries.extend(relaxed_loss_entries)
                target_suitable.update(entry["candidate"]["question_id"] for entry in relaxed_loss_entries)
            elif gap_rejections is not None:
                for entry in relaxed_loss_entries:
                    gap_rejections[key, entry["candidate"]["question_id"]] = "difficulty"
            if lower_new_entries and not has_new_in_window:
                levels = [entry["candidate"]["difficulty"] for entry in lower_new_entries]
                lower, upper = min(levels), max(levels)
                basis = (f"{plan['basis']}，当前筛选来源内的合格题均低于原下限 {plan['minimum']:.1f} 级，"
                         f"下限放宽至 {lower:.1f} 级，优先同目标中可用的较高难度题")
                relaxed = {**plan, "minimum": lower, "starter": upper, "aim": upper, "basis": basis}
                relaxed_target = {**selected_target, "target_difficulty": upper, "difficulty_plan": relaxed}
                for entry in lower_new_entries:
                    entries.append({**entry, "target": relaxed_target, "difficulty_basis": basis,
                                    "distance": upper - entry["candidate"]["difficulty"], "relaxed_new_difficulty": True})
                target_suitable.update(entry["candidate"]["question_id"] for entry in lower_new_entries)
            matched_ids.update(target_matched)
            suitable_ids.update(target_suitable)
            if cache_key is not None:
                target_evaluation_cache[cache_key] = {
                    "eligible_ids": eligible_ids, "matched_ids": target_matched,
                    "suitable_ids": target_suitable, "warnings": target_warnings,
                    "review_status": {field: selected_target[field] for field in ("mastery_level_label", "repeated_stall")},
                    "entries": {entry["candidate"]["question_id"]: entry for entry in entries[target_start:]}}
        # The class shortlist does not display per-student gap warnings.
        unlinked = (0 if core_only else _unlinked_loss_count(profile, scope, lambda r: self._enrich_source_ref(
            r, metadata, links, source_part_cache, copy_fields=not _borrow_inputs), resolver=self.current_knowledge))
        if unlinked:
            warnings.append(f"有 {unlinked} 处失分所在的判定点尚未关联技能，未计入补弱；可在题库“未挂技能”中补齐后重新生成。")
        if targets and not entries:
            warnings.append("当前目标没有同时符合范围、适合难度、近期原题和有效资料要求的题目。")
        if targets and len(suitable_ids) < config.question_count:
            recent_count = sum(c["question_id"] in recent | excluded for c in candidates)
            target_word = _target_word(targets)
            warnings.append(f"当前已具备有效训练资料的候选中：近期原题排除 {recent_count} 道；范围和难度上限检查后 {len(eligible)} 道；目标匹配后 {len(matched_ids)} 道；学生适合难度检查后 {len(suitable_ids)} 道。卷内同目标题量、相似题和解答题限制另行检查。")
        return entries, warnings

    def _candidate_scope(self, diagnosis: Mapping[str, Any], config: PersonalizedRecommendationConfig) -> tuple[str, ...]:
        relations = ({"relation_type": r.relation_type, "source_key": r.source_key, "target_key": r.target_key}
                     for r in self.current_knowledge.relations if r.relation_type == "parent")
        return _scope_leaves(config.scope_keys or config.group_scope_keys or config.target_keys,
                             diagnosis=diagnosis, relations=relations, resolver=self.current_knowledge,
                             volume_id=config.curriculum_volume_id)

    def evaluate_candidates(self, *, diagnosis: Mapping[str, Any], config: PersonalizedRecommendationConfig,
                            candidates: Sequence[dict[str, Any]] | None = None,
                            mastery: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
                            source_metadata: Mapping[int, Mapping[str, Any]] | None = None,
                            recent: Mapping[str, set[int]] | None = None,
                            excluded: set[int] | None = None,
                            graded_activities: Sequence[Mapping[str, Any]] | None = None,
                            evaluation_memo: dict | None = None,
                            direct_only: bool = False,
                            core_only: bool = False,
                            student_ids: frozenset[str] | None = None,
                            _borrow_inputs: bool = False,
                            _saved_step_needs: Mapping[str, Mapping[str, set[str]]] | None = None,
                            _assembly_window: str | None = None,
                            _explain_gaps: bool = False) -> dict[str, Any]:
        """One public read-only matching operation for all three selection flows."""
        config = resolve_practice_scope(config, diagnosis, self.current_knowledge)
        scope = self._candidate_scope(diagnosis, config)
        if recent is None:
            recent = self._recent_question_ids(tuple(str(p["student_id"]) for p in diagnosis["students"]), diagnosis=diagnosis, graded_activities=graded_activities, recent_activity_count=config.recent_activity_count, purpose=config.purpose)
        excluded = set(excluded or ())
        if config.paper_mode == "shared":
            excluded.update(q for ids in recent.values() for q in ids)
        metadata = source_metadata if source_metadata is not None else self._source_practice_metadata(
            diagnosis, include_solutions=config.loss_step_matching == "preferred")
        matching_keys = None
        secondary_targets = ()
        matching_texts = None
        source_secondary = set()
        if core_only and config.target_keys:
            if mastery is None:
                mastery = self._mastery_snapshot(diagnosis, target_keys=config.target_keys)
            # The shortlist keeps core matches only. Read their possible keys
            # before preparing evidence, while retaining the original scope.
            index = target_index(self.current_knowledge)
            selected = set(config.target_keys)
            sections = {index[key]["section"] for key in selected if key in index
                        and index[key].get("section")
                        and target_kind_for_key(key, self.current_knowledge, config.curriculum_volume_id) in {"type", "knowledge"}}
            matching_keys = selected | {key for key, node in index.items() if node.get("section") in sections}
            secondary_targets = tuple(key for key in selected if is_type_key(key))
            refs = [ref for (_, key), point in mastery.items() if key in selected
                    for ref in point.get("source_question_refs", ())]
            sources = [metadata.get(int(ref.get("bank_question_id") or 0), {}) for ref in refs]
            if secondary_targets:
                source_secondary = {key for source in [*refs, *sources]
                                    for key in source.get("secondary_type_keys", ()) if is_type_key(key)}
                matching_keys.update(source_secondary)
            matching_texts = tuple(sorted({str(source["question_text"]) for source in [*refs, *sources]
                                           if source.get("question_text")}))
        if candidates is None:
            candidates, _, _ = self._source_snapshot(knowledge_keys=scope, candidate_config=config,
                deferred_question_ids=excluded | _recent_material_exclusions(recent, shared=config.paper_mode == "shared"),
                matching_keys=matching_keys, secondary_targets=secondary_targets,
                source_texts=matching_texts, source_secondary_keys=source_secondary,
                include_relations=False)
        prepared_count = len(candidates)
        candidates = self._exam_reference_candidates(candidates)
        reference_reserved_count = prepared_count - len(candidates)
        if direct_only:
            selected = set(config.target_keys or scope)
            singletons = singleton_type_sources(self.db_path, self.current_knowledge, selected)
            candidates = tuple(candidate for candidate in candidates
                               if selected.intersection(candidate["stable_keys"])
                               or any(singleton_type_match(source, candidate) for source in singletons.values()))
        if mastery is None:
            mastery = self._mastery_snapshot(diagnosis)
        explicit = {key for key in (config.target_keys or scope)
                    if is_training_target(key, self.current_knowledge, config.curriculum_volume_id)}
        limited_personal = config.remediation_only and config.paper_mode == "individual" and bool(config.scope_keys or config.target_keys)
        if config.remediation_only and config.paper_mode == "individual" and config.scope_keys:
            explicit &= _scope_descendants(frozenset(config.scope_keys), self.current_knowledge)
            explicit = {key for key in explicit if is_training_target(key, self.current_knowledge, config.curriculum_volume_id)}
        # These computations depend on frozen source parts, not student scores.
        # Keep reuse within this evaluation so later source edits always reload.
        memo = evaluation_memo if evaluation_memo is not None else {}
        source_part_cache = memo.setdefault("source_parts", {})
        target_match_cache = memo.setdefault("target_matches", {})
        eligibility_cache = memo.setdefault("eligibility", {})
        target_evaluation_cache = memo.setdefault("target_evaluations", {}) if evaluation_memo is not None else None
        preference_cache = memo.setdefault("preferences", {})
        fixed_candidate_inputs = memo.setdefault("fixed_candidate_inputs", {})
        input_hashes = memo.get("group_input_values") if _borrow_inputs else None
        source_links = self._links_for_metadata(metadata)
        retained_mastery = memo.get("group_mastery_by_student") if input_hashes is not None else None
        if (retained_mastery is not None and retained_mastery[0] is mastery
                and retained_mastery[1] is self.current_knowledge
                and retained_mastery[2] == config.curriculum_volume_id):
            mastery_by_student = retained_mastery[3]
        else:
            mastery_by_student: dict[str, dict[str, Any]] = {}
            for (owner, key), value in mastery.items():
                if is_training_target(key, self.current_knowledge, config.curriculum_volume_id):
                    mastery_by_student.setdefault(owner, {})[key] = value
            if input_hashes is not None:
                memo["group_mastery_by_student"] = (
                    mastery, self.current_knowledge, config.curriculum_volume_id, mastery_by_student,
                )
        # Target rows derive from request-owned mastery and class totals.
        # Keep the source objects alive so their identities stay unique while
        # this request's evaluation cache keys reference them.
        target_sources = memo.setdefault("target_sources", [])
        default_targets = memo.setdefault("default_targets", {})
        pools, targets_by_student, warnings = {}, {}, {}
        gap_rejections = {}
        needs = {}
        step_stalls = {}
        if config.paper_mode == "individual" and config.loss_step_matching == "preferred":
            training = {}
            for (sid, key), target in mastery.items():
                if any(ref.get("source_kind") == "training" and ref.get("activity_id")
                       for ref in target.get("source_question_refs", ())):
                    training.setdefault(sid, {})[key] = target
            for profile in diagnosis["students"]:
                sid = str(profile["student_id"])
                if student_ids is not None and sid not in student_ids:
                    continue
                stalled = step_stalls.setdefault(sid, set())
                loss_types, skills = _personal_step_needs(profile, training.get(sid, {}), stalled_types=stalled)
                if _saved_step_needs and sid in _saved_step_needs:
                    skills = {**skills, **_saved_step_needs[sid]}
                    loss_types.update(skills)
                active_types = set()
                for typ in loss_types:
                    point = mastery_by_student.get(sid, {}).get(typ)
                    if point is not None and _loss_refs({**point, "source_question_refs": [
                        _exam_ref_with_difficulty(ref, metadata.get(int(ref.get("bank_question_id") or 0), {}))
                        for ref in point.get("source_question_refs", ())
                    ]}):
                        active_types.add(typ)
                skills = {typ: keys for typ, keys in skills.items() if typ in active_types}
                stalled.intersection_update(active_types)
                if skills:
                    needs[sid] = active_types, skills
        step_facts = self._step_candidate_facts(candidates, config.purpose, needs) if needs else {}
        class_totals = ({class_id: _type_class_totals(diagnosis, class_id) for class_id in
                         {str(p.get("class_id") or "") for p in diagnosis["students"]}} if any(is_type_key(key)
                        for values in mastery_by_student.values() for key in values if not explicit or key in explicit)
                        or any(is_type_key(key) for key in explicit) else None)
        for profile in diagnosis["students"]:
            sid = str(profile["student_id"])
            if student_ids is not None and sid not in student_ids:
                continue
            known = {key: (value if input_hashes is not None else dict(value)) if _borrow_inputs else deepcopy(value)
                     for key, value in mastery_by_student.get(sid, {}).items()
                     if (key in explicit if limited_personal else not explicit or key in explicit)}
            for key in sorted(explicit):
                if key not in known:
                    node = self.current_knowledge.node(key)
                    # One canonical row per explicit key: the request-local
                    # evaluation cache keys targets by source object identity.
                    known[key] = default_targets.setdefault(
                        key, {"stable_key": key, "display_name": node.display_name if node else key,
                              "source_question_refs": [], "value": None, "evidence_count": 0})
            targets = []
            target_identities = []
            for key in sorted(known):
                target = {**known[key], "target_kind": target_kind_for_key(key, self.current_knowledge, config.curriculum_volume_id),
                          "source_question_refs": [_exam_ref_with_difficulty(ref, metadata.get(int(ref.get("bank_question_id") or 0), {}))
                                                   for ref in known[key].get("source_question_refs", ())]}
                stats = (_type_need_stats(
                    target, class_totals[str(profile.get("class_id") or "")],
                    comparison_scope="full_class" if "_type_class_question_totals" in diagnosis else "selected_group")
                    if class_totals is not None and is_type_key(target.get("stable_key")) else None)
                if stats is not None:
                    target = {**target, "need_stats": stats}
                if lost_steps := needs.get(sid, (None, {}))[1].get(key):
                    target["loss_step_keys"] = sorted(lost_steps)
                if key in step_stalls.get(sid, ()):
                    target["repeated_step_loss"] = True
                if _repeated_stall(target):
                    target["repeated_stall"] = True
                targets.append(target)
                target_identities.append((sid, key, id(known[key]), id(stats)))
            target_sources.extend(known.values())
            target_sources.extend(targets)
            targets_by_student[sid] = targets
            target_status = {}
            pools[sid], warnings[sid] = self._candidate_entries(profile=profile, targets=targets, candidates=candidates,
                metadata=metadata, config=config, supplement_keys=scope or tuple(known),
                source_part_cache=source_part_cache, target_match_cache=target_match_cache,
                source_links=source_links, eligibility_cache=eligibility_cache,
                target_evaluation_cache=target_evaluation_cache,
                target_identities=target_identities,
                preference_cache=preference_cache,
                fixed_candidate_inputs=fixed_candidate_inputs,
                _borrow_inputs=_borrow_inputs,
                recent=recent.get(sid, set()), excluded=excluded, direct_only=direct_only, core_only=core_only,
                assembly_window=_assembly_window, step_facts=step_facts, review_target_status=target_status,
                gap_rejections=gap_rejections.setdefault(sid, {}) if _explain_gaps else None)
            for target in targets:
                target.update(target_status.get(target["stable_key"], {}))
        return {"pools": pools, "targets": targets_by_student, "warnings": warnings, "candidates": candidates,
                "step_needs": needs, "step_facts": step_facts, "gap_rejections": gap_rejections,
                "selection_summary": {"scope_candidate_count": prepared_count,
                                      "reference_reserved_count": reference_reserved_count}}

    def _handout_placements(self, items, candidates, config):
        if config.purpose != 'handout':
            return None
        if not config.curriculum_volume_id or not items:
            return {}
        by_id = {candidate['question_id']: candidate for candidate in candidates}
        primary = {int(item['question_id']): (item['matched_key'] if is_training_target(item.get('matched_key', ''), self.current_knowledge, config.curriculum_volume_id)
            else next((key for key in by_id.get(item['question_id'], {}).get('stable_keys', ())
                       if is_training_target(key, self.current_knowledge, config.curriculum_volume_id)), '')) for item in items}
        with sqlite3.connect(self.db_path.resolve().as_uri() + '?mode=ro', uri=True) as connection:
            connection.row_factory = sqlite3.Row
            skills = skill_placements(connection, set(primary.values()) - {''}, config.curriculum_volume_id)
            fallback = section_placements(connection, [qid for qid, key in primary.items() if not key], config.curriculum_volume_id)
        return {qid: skills.get(key) if key else fallback.get(qid) for qid, key in primary.items()}

    def _step_candidate_facts(self, candidates, purpose, needs):
        from question_bank.solution_evidence.part_assessments import observable_training_skills
        from question_bank.training_criteria.versioning import criterion_for_paper
        wanted = {}
        for _, skills in needs.values():
            for typ, keys in skills.items():
                wanted.setdefault(typ, set()).update(keys)
        facts = {}
        to_verify = {}
        for q in candidates:
            facets = q.get("target_facets", ())
            types = {key for part in facets for key in part.get("type_keys", ()) if is_type_key(key)}
            typ = next((key for key in q.get("practice_tags", {}).get("knowledge_point", ()) if is_type_key(key)),
                       next(iter(types)) if len(types) == 1 else "")
            part_keys = {key for part in facets if typ in part.get("type_keys", ()) for key in part.get("direct_keys", ())}
            direct = frozenset(wanted.get(typ, ())).intersection(part_keys.union(q.get("source_tag_keys", ())))
            qid = q["question_id"]
            if direct:
                facts[qid] = typ, direct, direct if purpose == "handout" else frozenset()
                if purpose == "training":
                    to_verify[qid] = q, direct
        if to_verify:
            ids = sorted(to_verify)
            loader = QuestionAnalysisInputLoader(db_path=self.db_path, data_root=self.data_root)
            criteria = TrainingCriterionModule(self.db_path, data_root=self.data_root)
            for i in range(0, len(ids), 24):
                questions = loader.load(ids[i:i+24], load_failures={})
                try:
                    workspaces = criteria.read_many(questions, verify_source=True)
                except (ValueError, KeyError, OSError):
                    workspaces = {}
                    for question in questions:
                        try:
                            workspaces.update(criteria.read_many([question], verify_source=True))
                        except (ValueError, KeyError, OSError):
                            continue
                for question in questions:
                    qid = question.question_id
                    q, direct = to_verify[qid]
                    version = criterion_for_paper(workspaces.get(qid, {}), q["criterion_version_id"],
                                                  question.criterion_source_content_hash)
                    if version:
                        typ = facts[qid][0]
                        keys = observable_training_skills(q.get("part_assessment") or {}, version["criteria"])
                        facts[qid] = typ, direct, frozenset(keys & direct)
        return facts

    def _step_seen_questions(self, profiles, session_ids, graded_activities):
        seen = {s["student_id"]: set() for s in profiles}
        sessions = {sid: set() for sid in seen}
        for p in profiles:
            sid = p["student_id"]
            for point in p.get("weak_points", ()):
                for ref in point.get("source_question_refs", ()):
                    if ref.get("bank_question_id"):
                        seen[sid].add(int(ref["bank_question_id"]))
                    if ref.get("session_id"):
                        sessions[sid].add(str(ref["session_id"]))
        for row in graded_activities or ():
            sid = str(row["student_id"])
            if sid in sessions:
                sessions[sid].add(str(row["session_id"]))
        with connect(self.db_path) as conn:
            links = {}
            for session, qid in conn.execute("SELECT grading_session_id,bank_question_id FROM grading_question_links "
                    "WHERE status='confirmed' AND grading_session_id IN (SELECT value FROM json_each(?))", (_json(session_ids),)):
                links.setdefault(str(session), set()).add(qid)
            for sid, exams in sessions.items():
                for session in exams:
                    seen[sid].update(links.get(session, ()))
            for sid, qid in conn.execute("SELECT p.student_id,i.bank_question_id FROM personalized_paper_instances p "
                    "JOIN personalized_paper_items i USING(paper_instance_id) WHERE p.frozen_at IS NOT NULL "
                    "AND p.student_id IN (SELECT value FROM json_each(?))", (_json(list(seen)),)):
                seen[str(sid)].add(qid)
            equivalents = same_question_ids(conn, set().union(*seen.values()), data_root=self.data_root, db_path=self.db_path)
        return {sid: ids.union(*(equivalents.get(q, ()) for q in ids)) for sid, ids in seen.items()}

    def _build_draft(
        self, *, diagnosis: dict[str, Any], config: PersonalizedRecommendationConfig,
        candidates: tuple[dict[str, Any], ...], relations: tuple[dict[str, Any], ...],
        mastery: dict[tuple[str, str], dict[str, Any]], recent: dict[str, set[int]],
        excluded_question_ids: set[int], graded_activities=None,
        recent_handout: Mapping[str, set[int]] | None = None,
    ) -> dict[str, Any]:
        profiles = diagnosis["students"]
        recent_handout = recent_handout or {}
        recent_sources = {str(p["student_id"]): recent.get(str(p["student_id"]), set())
                          | recent_handout.get(str(p["student_id"]), set()) for p in profiles}
        evaluated = self.evaluate_candidates(diagnosis=diagnosis, config=config, candidates=candidates,
                                            mastery=mastery, recent=recent_sources, excluded=excluded_question_ids,
                                            _borrow_inputs=True, _explain_gaps=config.purpose == "training")
        targets_by_student, pools, warnings_by_student = evaluated["targets"], evaluated["pools"], evaluated["warnings"]
        pair_memo = {}
        needs, facts = evaluated["step_needs"], evaluated["step_facts"]
        if needs:
            seen = self._step_seen_questions([p for p in profiles if p["student_id"] in needs],
                                             diagnosis["exam_scope"]["session_ids"], graded_activities)

        shared = _choose_practice_entries(_common_entries([entry for entries in pools.values() for entry in entries],
                                          [str(profile["student_id"]) for profile in profiles]), config.question_count, config, pair_memo=pair_memo) if config.paper_mode == "shared" else None
        students = []
        loss_by_student = {sid: [target for target in targets if _loss_refs(target)]
                           for sid, targets in targets_by_student.items()}
        gap_rows = None
        candidate_ids = {item["question_id"] for item in evaluated["candidates"]} if recent_handout else set()
        for profile in profiles:
            sid = str(profile["student_id"])
            adjustments = []
            loss_targets = loss_by_student[sid]
            loss_target_count = len(loss_targets)
            personal_rules = _personal_paper_rules(config, loss_target_count)
            selected = shared if shared is not None else _choose_practice_entries(
                pools[sid], config.question_count, personal_rules, selection_audit=adjustments, pair_memo=pair_memo)
            if sid in needs:
                selected = _step_preferred_selection(selected, pools[sid], profile, personal_rules, needs[sid],
                                                     facts, seen[sid], pair_memo, adjustments)
            items = []
            for order, (entry, group) in enumerate(selected, 1):
                beneficiaries = sorted({member["student_id"] for member in group})
                own = [member for member in group if member["student_id"] == sid]
                if own:
                    entry = _member_entries(own)[sid]
                item = _draft_item(entry["candidate"], stage="direct", slot=order, student_id=sid,
                                   target=entry["target"], matched_key=entry["matched_key"], maintenance=False,
                                   selection_kind=entry["selection_kind"], match_details=entry, practice_entries=own,
                                   profile=profile)
                item.update(item_order=order, beneficiary_student_ids=beneficiaries,
                            covered_loss_keys=sorted(_remediation_keys(own)))
                if shared is not None:
                    names = "、".join(str(member.get("student_name") or member["student_id"]) for member in profiles if str(member["student_id"]) in beneficiaries)
                    item["reason"] = (f"公共卷：本题主要对应 {names} 的训练需求。" if _is_core(entry)
                                      else f"公共卷：本题难度适合 {names}，用于范围内补充练习。") + item["reason"]
                items.append(item)
            _order_practice_items(items, self._handout_placements(items, candidates, config))
            if shared is not None and config.purpose == 'handout' and students:
                first = students[0]['items']
                own_by_id = {value['question_id']: value for value in items}
                items[:] = [own_by_id[value['question_id']] for value in first]
                for order, (value, original) in enumerate(zip(items, first), 1):
                    value.update(item_order=order, knowledge_section=deepcopy(original['knowledge_section']),
                                 primary_skill_name=original['primary_skill_name'],
                                 primary_target_label=original.get('primary_target_label', ''))
            missing = config.question_count - len(items)
            warnings = warnings_by_student[sid]
            if config.remediation_only and config.paper_mode == "individual":
                if config.max_unmeasured_questions:
                    limit = (f"最多 {config.max_unmeasured_questions} 道"
                             if config.max_unmeasured_questions < config.question_count else "")
                    warnings.append(f"本卷优先补弱，再安排{limit}未测目标新练习。新练习不计入失分需要覆盖。")
                if config.max_consolidation_questions:
                    limit = (f"最多 {config.max_consolidation_questions} 道"
                             if config.max_consolidation_questions < config.question_count else "")
                    warnings.append(f"新练习之后，剩余题位可安排{limit}巩固题。巩固题不计入失分需要覆盖。")
                if not (config.max_unmeasured_questions or config.max_consolidation_questions):
                    warnings.append("本卷只安排有有效失分依据的补弱题。题量不足保留缺口。")
                if any(item.get("target", {}).get("diagnostic_check") for item in items):
                    warnings.append("新练习名额中包含用于确认旧综合题失分环节的独立短题；诊断性新练习不计入补弱覆盖。")
                if not items:
                    warnings.append("当前范围暂无可直接补弱的可用题目；请核对失分依据与候选缺口。")
            if missing:
                target_word = _target_word(targets_by_student[sid])
                source_limit = "题目来源、" if config.source_years or config.source_exam_types or config.source_paper_ids else ""
                warnings.append(f"符合{source_limit}范围、适合难度、近期原题排除与整卷限制的题目不足；同{target_word}最多{personal_rules.max_questions_per_skill}道、解答题最多{config.max_written_questions}道，相似题受限，保留 {missing} 道缺口。")
            covered = {key for item in items for key in item["covered_loss_keys"]}
            missing_targets = [target for target in loss_targets if target["stable_key"] not in covered]
            uncovered = []
            for target in missing_targets:
                key = str(target["stable_key"])
                display = str(target.get("display_name") or key)
                had_candidate = any(
                    entry.get("key") == key and _is_core(entry)
                    and entry.get("practice_purpose") == "remediation"
                    for entry in pools[sid]
                )
                uncovered.append({"stable_key": key, "display_name": display,
                                  "reason": "capacity" if had_candidate else "no_candidate"})
            warnings.extend(_loss_coverage_warnings(uncovered))
            coverage = {"loss_target_count": loss_target_count,
                        "covered_count": loss_target_count - len(missing_targets),
                        "uncovered": uncovered}
            gap = {}
            graded_originals = set().union(*recent.values()) if shared is not None else recent.get(sid, set())
            handout_originals = (set().union(*recent_handout.values()) if shared is not None
                                 else recent_handout.get(sid, set()))
            handout_removed = (handout_originals & candidate_ids) - graded_originals - excluded_question_ids
            if config.purpose == "training" and (missing or missing_targets):
                if gap_rows is None:
                    from question_bank.services.question_projection import training_gap_candidates
                    from question_bank.services.question_read_service import _read_connection
                    type_keys = {t["stable_key"] for targets in loss_by_student.values() for t in targets
                                 if is_type_key(t["stable_key"])}
                    with _read_connection(self.db_path) as connection:
                        gap_rows = training_gap_candidates(connection, self.db_path, self.data_root, type_keys, config)
                relevant = {t["stable_key"] for t in (loss_targets if missing else missing_targets)
                            if is_type_key(t["stable_key"])}
                gap["gap_breakdown"] = _gap_breakdown(
                    [row for row in gap_rows if row["question_id"] not in handout_removed],
                    types=relevant, selections=[entry["candidate"] for entry, _ in selected],
                    pool=pools[sid], recent=graded_originals | excluded_question_ids,
                    rejections=evaluated["gap_rejections"].get(sid, {}), config=personal_rules,
                    allowed=_allowed_keys_for_config(config, self.current_knowledge), pair_memo=pair_memo)
            if handout_removed:
                gap.setdefault("gap_breakdown", {})["recent_handout"] = len(handout_removed)
            students.append({"student_id": sid, "student_code": str(profile.get("student_code") or ""),
                             "student_name": str(profile.get("student_name") or ""), "class_id": str(profile.get("class_id") or ""),
                             "selection_mode": "mastery_targeted", "targets": deepcopy(targets_by_student[sid]), "items": items,
                             "coverage": coverage, **gap, "estimated_minutes": 0,
                             "selection_adjustments": adjustments,
                             "shortages": ([{"stage": "direct", "requested_count": config.question_count,
                                             "selected_count": len(items), "missing_count": missing,
                                             "reason_code": "approved_candidate_shortage"}] if missing else []),
                             "warnings": list(dict.fromkeys(warnings))})
        draft = {"config": config.to_dict(), "students": students,
                 "group_basis": {"method": "whole_paper_member_coverage"} if shared is not None else None}
        _refresh_supplement_warnings(draft, PersonalizedRecommendationConfig(**_config_constructor(draft["config"])))
        return draft

    def _build_fixed_class_draft(self, diagnosis, config, candidates, snapshot):
        by_id = {q['question_id']: q for q in candidates}
        students = []
        for profile in diagnosis['students']:
            sid = str(profile['student_id'])
            items = []
            for order, qid in enumerate(snapshot['question_ids'], 1):
                candidate = by_id.get(qid)
                if candidate is None:
                    raise ValueError('组卷题目已不可用，请返回班级组卷调整。')
                fixed = _candidate_training_keys(candidate)
                key = next((k for k in candidate['stable_keys'] if k in fixed), candidate['stable_keys'][0] if candidate['stable_keys'] else '')
                target = {'stable_key': key, 'display_name': candidate['stable_names'].get(key, key), 'source_question_refs': [],
                          'target_kind': target_kind_for_key(key, self.current_knowledge, config.curriculum_volume_id)}
                item = _draft_item(candidate, stage='direct', slot=order, student_id=sid, target=target, matched_key=key, maintenance=False,
                    match_details={'practice_purpose': 'new'}, profile=profile)
                item.update(item_order=order, locked=True, reason='班级组卷 · 全班：教师固定选题，全部学生使用同一套题与题序。')
                items.append(item)
            students.append({'student_id': sid, 'student_code': profile.get('student_code', ''),
                'student_name': profile.get('student_name', ''), 'class_id': profile.get('class_id', ''),
                'selection_mode': 'teacher_fixed_class', 'targets': [], 'items': items, 'shortages': [], 'warnings': [],
                'estimated_minutes': sum(i.get('estimated_minutes') or 0 for i in items)})
        return {'config': {**config.to_dict(), 'assembly_source': dict(snapshot)}, 'students': students,
                'group_basis': {'method': 'teacher_fixed_class'}, 'warnings': []}

    def _exam_reference_candidates(self, candidates):
        from question_bank.services.exam_reference import automatic_candidate
        from question_bank.services.question_projection import exam_reference_assessments
        from question_bank.services.question_read_service import _read_connection
        ids = [int(candidate["question_id"]) for candidate in candidates
               if "exam_reference" not in candidate]
        assessments = {}
        if ids:
            with _read_connection(self.db_path) as conn:
                assessments = exam_reference_assessments(
                    conn, self.db_path, self.data_root, ids)
        result = []
        for candidate in candidates:
            assessment = candidate.get("exam_reference", assessments.get(int(candidate["question_id"])))
            if assessment is None or automatic_candidate(assessment):
                result.append({**candidate, "exam_reference": assessment})
        return tuple(result)

    def _eligible_candidates(
        self,
        candidates: Sequence[dict[str, Any]],
        *,
        stage: Stage,
        target_keys: tuple[str, ...],
        maintenance: bool,
        used: set[int],
        recent: set[int],
        excluded: set[int],
        config: PersonalizedRecommendationConfig,
        difficulty_targets: Mapping[str, float] | None = None,
        allowed_keys: frozenset[str] | None = None,
        paper_level_max: int | None = None,
        practice_tasks: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    ) -> list[dict[str, Any]]:
        center = float(config.difficulty_max)
        candidates = self._exam_reference_candidates(candidates)

        def aim_for(item: dict[str, Any]) -> float:
            if difficulty_targets is None:
                return center
            matched = _matched_key(item["stable_keys"], target_keys)
            return difficulty_targets.get(matched, center)

        result = []
        for candidate in candidates:
            question_id = int(candidate["question_id"])
            difficulty = candidate["difficulty"]
            if (
                question_id in used
                or question_id in recent
                or question_id in excluded
                or difficulty is None
                or not config.difficulty_min
                <= float(difficulty)
                <= config.difficulty_max
            ):
                continue
            if not _question_scope_allowed(candidate, config, allowed_keys, self.current_knowledge):
                continue
            if not maintenance and not set(candidate["stable_keys"]).intersection(
                target_keys
            ):
                continue
            if (
                not maintenance
                and difficulty_targets is not None
                and abs(float(difficulty) - aim_for(candidate)) > 1.0
            ):
                # 天花板：高出瞄准值太多的题不硬塞给薄弱学生，宁可如实报缺口。
                continue
            result.append(candidate)
        if maintenance:
            result.sort(key=lambda item: (*reference_priority(item), int(item["question_id"])))
            return result
        # 按目标分组后轮流取题：每个目标先各拿一道最接近瞄准难度的题，
        # 避免直接巩固被排名最靠前的细点独占。
        groups: dict[int, list[dict[str, Any]]] = {}
        for item in result:
            rank = _target_rank(item["stable_keys"], target_keys)
            groups.setdefault(rank, []).append(item)
        for group in groups.values():
            group.sort(
                key=lambda item: (
                    abs(float(item["difficulty"]) - aim_for(item)),
                    *reference_priority(item),
                    int(item["question_id"]),
                )
            )
        interleaved: list[dict[str, Any]] = []
        while True:
            progressed = False
            for rank in sorted(groups):
                group = groups[rank]
                if group:
                    interleaved.append(group.pop(0))
                    progressed = True
            if not progressed:
                break
        return interleaved

    def _source_snapshot(
        self, *, excluded_question_ids: set[int] | None = None,
        knowledge_keys: Sequence[str] = (),
        candidate_config: PersonalizedRecommendationConfig | None = None,
        question_ids: Sequence[int] = (),
        deferred_question_ids: set[int] | None = None,
        matching_keys: Sequence[str] | None = None,
        secondary_targets: Sequence[str] = (),
        source_texts: Sequence[str] | None = None,
        source_secondary_keys: Sequence[str] = (),
        include_relations: bool = True,
    ) -> tuple:
        from question_bank.services.question_projection import candidate_question_ids

        source_paper_groups: dict[str, str] = {}
        core_scope_keys = {}
        singletons = singleton_type_sources(self.db_path, self.current_knowledge, knowledge_keys)
        if singletons:
            # The projection is normally restricted to type keys. Widen just
            # these sections before SQL paging, then require the exact direct
            # topic in fixed_relationships. Progress and recent filters still apply.
            sections = {source[1] for source in singletons.values()}
            knowledge_keys = set(knowledge_keys) | {
                key for key, entry in target_index(self.current_knowledge).items()
                if entry.get("section") in sections}
        with connect(self.db_path) as connection:
            selected = candidate_question_ids(
                connection, self.db_path, self.data_root,
                knowledge_keys=knowledge_keys, config=candidate_config,
                resolver=self.current_knowledge, question_ids=question_ids,
                excluded=excluded_question_ids or set(), deferred=deferred_question_ids or set(),
                matching_keys=matching_keys, secondary_targets=secondary_targets, core_scope_keys=core_scope_keys,
            )
            if not singletons and source_texts is not None and candidate_config is not None:
                # Exact/secondary hits survive without a text comparison.
                # Nearby-section hits need the same stem threshold as matching.
                direct_keys = set(candidate_config.target_keys) | set(source_secondary_keys)
                nearby_ids = [qid for qid, deferred, keys, _, _ in selected
                              if not deferred and not direct_keys.intersection(keys)]
                near_matches = set()
                if nearby_ids:
                    rows = connection.execute(
                        "SELECT q.id,q.question_text,EXISTS (SELECT 1 FROM question_tags qt "
                        "WHERE qt.question_id=q.id AND qt.tag_type='secondary_type' "
                        "AND TRIM(qt.tag_value) IN (SELECT value FROM json_each(?))) "
                        "FROM questions q WHERE q.id IN (SELECT value FROM json_each(?))",
                        (json.dumps(sorted(secondary_targets)), json.dumps(nearby_ids)))
                    compare_stems = _stem_comparison()
                    near_matches = {int(qid) for qid, text, secondary in rows
                                    if secondary or any(compare_stems(source, str(text or ""))
                                                        >= TYPE_NEAR_MATCH_SIMILARITY for source in source_texts)}
                # Retain the original representative and candidate order.
                selected = [entry for entry in selected
                            if entry[1] or direct_keys.intersection(entry[2]) or entry[0] in near_matches]
            if (candidate_config is not None and candidate_config.purpose == "handout"
                    and candidate_config.paper_mode == "individual" and candidate_config.max_unmeasured_questions
                    and candidate_config.curriculum_volume_id):
                row = connection.execute(
                    "SELECT json_extract(profile, '$.merged_groups') FROM proj.volume_exam_profile WHERE volume_id=?",
                    (candidate_config.curriculum_volume_id,)).fetchone()
                for group in (json.loads(row[0] or "[]") if row else ()):
                    titles = [str(paper.get("title") or "").strip() for paper in group["papers"]]
                    titles = [title for title in titles if title]
                    if titles:
                        source_paper_groups.update(dict.fromkeys(titles, titles[0]))
        readable = [qid for qid, deferred, _, _, _ in selected if not deferred]
        if readable:
            candidates, relations, _ = self._load_candidate_materials(
                question_ids=readable, include_relations=include_relations)
        else:
            candidates, relations = (), self._candidate_relations() if include_relations else ()
        by_id = {item["question_id"]: item for item in candidates}
        for qid, _, _, source, floor in selected:
            item = by_id.get(qid)
            if item is None:
                continue
            item["effective_min_volume_order"] = floor
            if candidate_config is not None:
                item["training_target_keys"] = sorted(training_keys(
                    item["stable_keys"], self.current_knowledge, candidate_config.curriculum_volume_id))
                if qid in core_scope_keys:
                    item["core_scope_key"] = core_scope_keys[qid]
                if source is not None:
                    item["source_paper"], item["question_number"] = source
                if source_paper_groups:
                    title = str(item.get("source_paper") or "").strip()
                    item["source_paper_group"] = source_paper_groups.get(title, title)
        # Excluded originals need only their identity for the existing warning
        # counts. They cannot enter matching, printing or per-paper selection.
        result = tuple({"question_id": qid, "difficulty": None, "stable_keys": keys} if deferred else by_id[qid]
                       for qid, deferred, keys, _, _ in selected if deferred or qid in by_id)
        return result, relations, ""

    def _candidate_relations(self) -> tuple:
        return tuple({"relation_id": r.relation_key, "relation_key": r.relation_key,
                      "source_key": r.source_key, "target_key": r.target_key,
                      "relation_type": r.relation_type, "rationale": r.rationale,
                      "basis_kind": r.basis_kind, "strength": r.strength,
                      "evidence_source_ids": list(r.evidence_source_ids),
                      "source_locator": r.source_locator, "revision": 1}
                     for r in self.current_knowledge.relations)

    def _load_candidate_materials(
        self,
        *,
        question_ids: Sequence[int],
        eligible_out: dict | None = None,
        selection_keys_out: dict | None = None,
        include_relations: bool = True,
    ) -> tuple[
        tuple[dict[str, Any], ...],
        tuple[dict[str, Any], ...],
        str,
    ]:
        selected_ids = sorted(qid for qid in set(question_ids) if -(1 << 63) <= qid < (1 << 63))
        if not selected_ids:
            return (), self._candidate_relations() if include_relations else (), ""
        id_batches = [selected_ids[start:start + 64]
                      for start in range(0, len(selected_ids), 64)]
        rows, knowledge_rows, skill_rows, feature_rows = [], [], [], []
        evidence_rows, evidence_version_rows = [], []
        with connect(self.db_path) as connection:
            for ids in id_batches:
                marks = ",".join("?" for _ in ids)
                question_filter = f" AND q.id IN ({marks})"
                tag_filter = f" AND qt.question_id IN ({marks})"
                source_filter = f" AND question_id IN ({marks})"
                evidence_filter = f" AND e.question_id IN ({marks})"
                rows.extend(connection.execute(
                    """
                SELECT q.id, q.question_number, q.question_text, q.answer_text, q.image_paths, q.has_images,
                       q.question_type, q.difficulty, q.updated_at, COALESCE(v.version, 0) AS question_version,
                       p.title AS paper_title, p.grade AS paper_grade,
                       p.semester AS paper_semester
                FROM questions q
                LEFT JOIN papers p ON p.id = q.paper_id
                LEFT JOIN question_versions v ON v.question_id = q.id
                WHERE COALESCE(q.is_deleted, 0) = 0
                  AND COALESCE(p.import_status, '') <> 'deleted'
                    """ + question_filter + " ORDER BY q.id", ids,
                ).fetchall())
                knowledge_rows.extend(connection.execute(
                    """
                SELECT qt.question_id, qt.tag_value
                FROM question_tags qt
                WHERE qt.tag_type IN (
                    'knowledge_point', 'canonical_knowledge_id'
                )
                  AND TRIM(COALESCE(qt.tag_value, '')) <> ''
                    """ + tag_filter + " ORDER BY qt.question_id, qt.id", ids,
                ).fetchall())
                skill_rows.extend(connection.execute(
                    """
                SELECT qt.question_id, qt.tag_type, qt.tag_value
                FROM question_tags qt
                WHERE TRIM(COALESCE(qt.tag_value, '')) <> ''
                    """ + tag_filter + " ORDER BY qt.question_id, qt.id", ids,
                ).fetchall())
                feature_rows.extend(connection.execute(
                    "SELECT * FROM question_part_difficulty_features WHERE is_active=1"
                    + source_filter, ids,
                ).fetchall())
                # Cheap identity-only preselection includes every stored criterion
                # result. Readable saved evidence is included below; adopting
                # selected questions checks their current basis separately.
                if selection_keys_out is not None:
                    evidence_rows.extend(connection.execute(
                        "SELECT question_id, criteria_json FROM training_criterion_versions "
                        "WHERE status IN ('approved', 'proposed')" + source_filter, ids,
                    ).fetchall())
                # Stored evidence IDs may include the graph release, while criteria
                # embed the semantic version ID. Resolve that identity independently
                # of optional difficulty profiles, without borrowing another version.
                evidence_version_rows.extend(connection.execute(
                    """
                SELECT e.question_id, e.evidence_version_id,
                       e.evidence_semantic_version_id AS semantic_version_id
                FROM question_solution_evidence_versions e
                LEFT JOIN question_scope_summary s ON s.question_id=e.question_id
                WHERE e.status IN ('approved', 'proposed')
                    """ + evidence_filter + """
                ORDER BY COALESCE(e.graph_release_id = ?, 0) DESC,
                         COALESCE(e.evidence_version_id = s.evidence_version_id, 0) DESC,
                         e.created_at DESC, e.evidence_version_id DESC
                    """, (*ids, self.current_knowledge.release_id),
                ).fetchall())
        feature_by_question = {}
        for feature in feature_rows:
            feature_by_question.setdefault(int(feature["question_id"]), []).append(feature)
        stable_by_question: dict[int, list[dict[str, str]]] = {}
        source_ids = {int(row["id"]) for row in rows}
        from question_bank.solution_evidence.knowledge_links import load_point_links
        from question_bank.solution_evidence.part_assessments import (
            direct_targets,
            load_profiles,
        )
        profiles = {}
        profile_ids = sorted(source_ids)
        for start in range(0, len(profile_ids), 64):
            profiles.update(load_profiles(self.db_path, profile_ids[start:start + 64],
                                          verify_source=False, data_root=self.data_root))
        evidence_versions: dict[tuple[int, str], str] = {}
        for row in evidence_version_rows:
            if int(row["question_id"]) not in source_ids:
                continue
            for version_id in (row["evidence_version_id"], row["semantic_version_id"]):
                if version_id:
                    evidence_versions.setdefault((int(row["question_id"]), str(version_id)),
                                                 str(row["evidence_version_id"]))
        point_links = load_point_links(
            self.db_path,
            list(dict.fromkeys([*(evidence_versions.values() if selection_keys_out is not None else ()),
                *(str(profile["evidence_version_id"]) for profile in profiles.values()
                  if profile.get("evidence_version_id"))])),
            self.current_knowledge.release_id,
        )

        def links_for_evidence(question_id: int, evidence: Mapping[str, Any]) -> Mapping[str, Sequence[Any]] | None:
            version_id = evidence_versions.get((question_id, str(evidence.get("version_id") or "")))
            profile = profiles.get(question_id)
            if not version_id and profile and profile.get("available"):
                if evidence.get("parts") == profile["evidence"].get("parts"):
                    version_id = str(profile["evidence_version_id"])
            # Only evidence without a stored counterpart uses embedded legacy
            # links. An explicitly empty table mapping must stay empty.
            return point_links.get(version_id, {}) if version_id else None
        resolved_values: dict[str, tuple[Any, ...]] = {}
        for row in knowledge_rows:
            if int(row["question_id"]) not in source_ids:
                continue
            bucket = stable_by_question.setdefault(int(row["question_id"]), [])
            value = str(row["tag_value"])
            if value not in resolved_values:
                resolved_values[value] = self.current_knowledge.resolve(value)
            for resolved in resolved_values[value]:
                item = {
                    "stable_key": resolved.stable_key,
                    "display_name": resolved.display_name,
                }
                if item not in bucket:
                    bucket.append(item)
        if selection_keys_out is not None:
            evidence_keys: dict[int, set[str]] = {}
            for stored in evidence_rows:
                try:
                    evidence = load_stored_json(stored["criteria_json"]).get("solution_evidence") or {}
                    if not isinstance(evidence, Mapping):
                        continue
                    keys = _question_evidence_metadata(evidence, self.current_knowledge,
                        links=links_for_evidence(int(stored["question_id"]), evidence))["stable_keys"]
                    evidence_keys.setdefault(int(stored["question_id"]), set()).update(keys)
                except (ValueError, TypeError, AttributeError):
                    continue
            for qid in source_ids:
                selection_keys_out[qid] = sorted(
                    {item["stable_key"] for item in stable_by_question.get(qid, [])}
                    | {key for part in profiles.get(qid, {}).get("evidence", {}).get("parts", [])
                       for key in direct_targets(part, point_links.get(str(profiles[qid].get("evidence_version_id") or ""), {}))}
                    | evidence_keys.get(qid, set()))
        source_tag_keys = {question_id: sorted(item["stable_key"] for item in identities)
                           for question_id, identities in stable_by_question.items()}
        facets_index = target_index(self.current_knowledge)
        for question_id, profile in profiles.items():
            # Refined questions only target the knowledge directly demonstrated
            # by a small part. Prerequisites are not independent test targets.
            identities = []
            if profile["available"]:
                version_links = point_links.get(str(profile.get("evidence_version_id") or ""), {})
                for part in profile["evidence"]["parts"]:
                    for key in direct_targets(part, version_links):
                        for resolved in self.current_knowledge.resolve(key):
                            item = {"stable_key": resolved.stable_key, "display_name": resolved.display_name}
                            if item not in identities:
                                identities.append(item)
            stable_by_question[question_id] = identities
        skill_by_question: dict[int, dict[str, list[str]]] = {}
        for row in skill_rows:
            if int(row["question_id"]) not in source_ids:
                continue
            bucket = skill_by_question.setdefault(
                int(row["question_id"]), {}
            ).setdefault(str(row["tag_type"]), [])
            value = str(row["tag_value"]).strip()
            if value not in bucket:
                bucket.append(value)
        loader = QuestionAnalysisInputLoader(
            db_path=self.db_path,
            data_root=self.data_root,
        )
        criteria = TrainingCriterionModule(self.db_path, data_root=self.data_root)
        candidate_rows = {int(row["id"]): row for row in rows}
        candidate_ids = list(candidate_rows)
        from question_bank.services.error_pattern_service import (
            list_patterns,
            preferred_active_patterns,
        )
        from question_bank.services.file_cache import batch_file_reads, question_identity_map
        with batch_file_reads(self.data_root):
            with connect(self.db_path) as connection:
                patterns = list_patterns(connection, candidate_ids, include_predicted=True, statuses=("candidate", "confirmed"))
            candidates: list[dict[str, Any]] = []
            image_cache: dict[str, str] = {}
            # Drafts keep the full usable snapshot and their existing source versions.
            # Group previews can skip identity comparisons for ineligible questions.
            # Bound image memory and isolate bad sources as in the single reader.
            for start in range(0, len(candidate_ids), 64):
                with source_content_hash_reuse():
                    ids = candidate_ids[start:start + 64]
                    load_failures: dict[int, str] = {}
                    questions = loader.load(ids, load_failures=load_failures, verify_content=False,
                                            include_word_blocks=False, include_assets=False,
                                            include_image_content=False)
                    try:
                        workspaces = criteria.read_many(questions, profiles=profiles, include_history=False)
                    except (KeyError, OSError, ValueError):
                        workspaces = {}
                        for question in questions:
                            try:
                                workspaces[question.question_id] = criteria.read(question)
                            except (KeyError, OSError, ValueError):
                                continue
                    if selection_keys_out is None:
                        # Reading candidates needs only the criterion actually
                        # used below, not every historical evidence version.
                        needed_versions = set()
                        for question in questions:
                            workspace = workspaces.get(question.question_id)
                            usable = usable_training_criterion(workspace, verify_source=False) if workspace else None
                            criterion = usable.get("criteria") if usable else None
                            evidence = criterion.get("solution_evidence") if isinstance(criterion, Mapping) else None
                            if isinstance(evidence, Mapping):
                                version_id = evidence_versions.get((question.question_id, str(evidence.get("version_id") or "")))
                                if version_id and version_id not in point_links:
                                    needed_versions.add(version_id)
                        if needed_versions:
                            point_links.update(load_point_links(self.db_path, sorted(needed_versions),
                                                               self.current_knowledge.release_id))
                    for question in questions:
                        question_id = question.question_id
                        workspace = workspaces.get(question_id)
                        if workspace is None:
                            continue
                        row = candidate_rows[question_id]
                        # Answer diagrams cannot stand in for a figure referenced by
                        # the printed question. Keep incomplete sources out of practice.
                        identities = stable_by_question.get(question_id, [])
                        usable = usable_training_criterion(workspace, verify_source=False)
                        if usable is None:
                            continue
                        difficulty = _difficulty(row["difficulty"])
                        profile = profiles.get(question_id)
                        assessment = None
                        if profile and profile["available"]:
                            evidence_parts = {part["part_id"]: part for part in profile["evidence"]["parts"]}
                            parts = [
                                {**part, "label": evidence_parts[part["part_id"]].get("label") or part["part_id"],
                                 "direct_keys": list(direct_targets(
                                     evidence_parts[part["part_id"]],
                                     point_links.get(str(profile.get("evidence_version_id") or ""), {})))}
                                for part in profile["parts"]
                            ]
                            # A recommendation prints the whole question. Its hardest
                            # part must respect the student's difficulty ceiling.
                            if parts and not any(part["difficulty"] is None for part in parts):
                                difficulty = float(max(part["difficulty"] for part in parts))
                            elif any(part["difficulty"] is not None for part in parts):
                                continue
                            # else: 没有任何有效逐小问特征时回退到整题难度，
                            # parts 里的 None 让前端仍显示"需重评"。
                            assessment = {"profile_revision": profile["revision"],
                                          "evidence_version_id": profile["evidence_version_id"],
                                          "selection_basis": "hardest_part", "parts": parts}
                        criterion = usable.get("criteria")
                        evidence = criterion.get("solution_evidence") if isinstance(criterion, Mapping) else None
                        if not isinstance(evidence, Mapping) and profile and profile["available"]:
                            evidence = profile["evidence"]
                        version_links = links_for_evidence(question_id, evidence) if isinstance(evidence, Mapping) else None
                        metadata = (_question_evidence_metadata(evidence, self.current_knowledge,
                                                                links=version_links)
                                    if isinstance(evidence, Mapping) else {
                                        "stable_keys": [item["stable_key"] for item in identities],
                                        "required_keys": [item["stable_key"] for item in identities],
                                        "scope_complete": False, "response_modes_by_key": {}, "practice_observations_by_key": {}})
                        metadata["target_facets"] = part_facets(
                            evidence or {}, version_links, self.current_knowledge, facets_index,
                            [key for key in source_tag_keys.get(question_id, []) if facets_index.get(key, {}).get("kind") == "topic"])
                        # Whole-question topics still constrain what must have been
                        # taught. Do not assign them to individual parts or count them
                        # as direct targets when the refined evidence contains skills.
                        metadata["required_keys"] = sorted(set(metadata["required_keys"]) | {
                            key for key in source_tag_keys.get(question_id, [])
                            if facets_index.get(key, {}).get("kind") == "topic"
                        })
                        identities = [{"stable_key": key, "display_name": self.current_knowledge.node(key).display_name}
                                      for key in metadata["stable_keys"] if self.current_knowledge.node(key) is not None]
                        if not identities:
                            continue
                        points = (
                            criterion.get("points")
                            if isinstance(criterion, Mapping)
                            else None
                        )
                        stable_keys = [item["stable_key"] for item in identities]
                        skill_tags = skill_by_question.get(question_id, {})
                        method_tags = skill_tags.get("method", [])
                        model_tags = skill_tags.get("model", [])
                        candidates.append(
                            {
                                "question_id": question_id,
                                "question_number": str(
                                    row["question_number"] or question_id
                                ),
                                "question_type": str(row["question_type"] or ""),
                                "special_types": list(skill_tags.get("special_type", [])),
                                "practice_tags": skill_tags,
                                "secondary_type_keys": sorted(
                                    str(v) for v in skill_tags.get("secondary_type", ()) if is_type_key(v)),
                                "difficulty_features": _active_difficulty_features(feature_by_question.get(question_id, [])),
                                "error_patterns": preferred_active_patterns(patterns.get(question_id, [])),
                                "question_text": str(row["question_text"] or ""),
                                "solution_template": _practice_template(re.split(r"【解答】", str(row["answer_text"] or ""))[-1].split("【点评】")[0])
                                                     if "【解答】" in str(row["answer_text"] or "") else "",
                                "solution_observable": _worked_solution(str(row["answer_text"] or "")),
                                "image_identity": (),
                                "source_paper": str(row["paper_title"] or ""),
                                "paper_level_rank": _paper_level_rank(
                                    row["paper_grade"], row["paper_semester"]
                                ),
                                "difficulty": difficulty,
                                "part_assessment": assessment,
                                "stable_keys": stable_keys,
                                "training_target_keys": sorted(training_keys(stable_keys, self.current_knowledge, "")),
                                "target_facets": metadata["target_facets"],
                                "required_keys": metadata["required_keys"],
                                "supporting_keys": sorted(set(metadata.get("supporting_keys", [])) | {
                                    identity.stable_key for value in skill_tags.get("prerequisite", [])
                                    for identity in self.current_knowledge.resolve(value)}),
                                "scope_complete": metadata["scope_complete"],
                                "response_modes_by_key": metadata["response_modes_by_key"],
                                "practice_observations_by_key": metadata["practice_observations_by_key"],
                                "stable_names": {
                                    item["stable_key"]: item["display_name"]
                                    for item in identities
                                },
                                "text_fingerprint": _text_fingerprint(
                                    row["question_text"]
                                ),
                                "similarity_profile": _similarity_profile(
                                    difficulty=difficulty,
                                    stable_keys=stable_keys,
                                    method_tags=method_tags,
                                    model_tags=model_tags,
                                    thought_tags=skill_tags.get("thought", []),
                                ),
                                "criterion_version_id": str(usable["version_id"]),
                                "criterion_point_count": (
                                    len(points) if isinstance(points, list) else 0
                                ),
                                "source_tag_keys": source_tag_keys.get(question_id, []),
                            }
                        )
            # Only qualified candidates need readable source assets and image
            # identity metadata. Complete image bodies and Word blocks are
            # still loaded by the existing adoption/freeze/export paths.
            readable: set[int] = set()
            by_id = {item['question_id']: item for item in candidates}
            identity_cache = question_identity_map(self.data_root)
            source_versions = {
                qid: (candidate_rows[qid]['question_version'], candidate_rows[qid]['updated_at'])
                for qid in by_id
            }
            selected = []
            saved_sources = identity_cache.get_many(('practice-source-v1', qid) for qid in by_id)
            updated_sources = {}
            for qid, candidate in by_id.items():
                saved = saved_sources.get(('practice-source-v1', qid))
                # Owned source assets change through the writer, which advances
                # this question's revision. Older entries also stored an exact
                # key as the third member; their first two members are unchanged.
                if saved is not None and saved[0][:2] == source_versions[qid]:
                    candidate.update(saved[1])
                    readable.add(qid)
                else:
                    selected.append(qid)
            # Deduplication identities are already part of the saved source.
            # Compute them only for new or revised questions, not every read.
            with connect(self.db_path) as connection:
                exact_keys = stored_exact_keys(connection, selected, data_root=self.data_root) if selected else {}
            for start in range(0, len(selected), 64):
                metadata: dict[int, tuple] = {}
                loaded = loader.load(selected[start:start + 64], load_failures={}, verify_content=False,
                                     include_word_blocks=False, include_image_content=False,
                                     image_metadata_out=metadata)
                for question in loaded:
                    qid = question.question_id
                    images = metadata.get(qid, ())
                    if (re.search(r'如图|图中|图示', str(candidate_rows[qid]['question_text'] or ''))
                            and not any(image[0] == 'question' for image in images)):
                        continue
                    # The source loader already parsed these rich blocks. Build
                    # original identity here, then reuse the complete result by
                    # the existing question revision across pools and restarts.
                    source_identity = {
                        **question_identities(dict(candidate_rows[qid]), data_root=self.data_root,
                                              image_cache=image_cache, exact_key=exact_keys.get(qid)),
                        'image_identity': tuple(sorted(image[2] for image in images)),
                    }
                    by_id[qid].update(source_identity)
                    updated_sources['practice-source-v1', qid] = (source_versions[qid], source_identity)
                    readable.add(qid)
            identity_cache.put_many(updated_sources)
            candidates = [item for item in candidates if item['question_id'] in readable]
        relations = self._candidate_relations() if include_relations else ()
        if eligible_out is not None:
            # 筛选投影保留去重前的合格题，查询时才按范围与难度确定代表题。
            for candidate in candidates:
                eligible_out[int(candidate["question_id"])] = candidate
        distinct: dict[str, dict[str, Any]] = {}
        for candidate in sorted(candidates, key=lambda item: int(item["question_id"])):
            distinct.setdefault(candidate["duplicate_identity"], candidate)
        normalized_candidates = tuple(distinct.values())
        return normalized_candidates, relations, ""

    def _mastery_snapshot(
        self,
        diagnosis: dict[str, Any],
        calculated=None,
        *, target_keys: Sequence[str] = (),
    ) -> dict[tuple[str, str], dict[str, Any]]:
        calculator = CurrentMasteryCalculator(
            self.db_path,
            self.current_knowledge,
            clock=self.clock,
            data_root=self.data_root,
            semester_mastery=self.semester_mastery,
        )
        if calculated is None:
            calculated = (calculator.calculate(diagnosis, target_keys=frozenset(target_keys))
                          if target_keys else calculator.calculate(diagnosis))
        return self._prepare_mastery_snapshot(
            diagnosis, calculated, calculator, target_keys=target_keys)

    def _prepare_mastery_snapshot(self, diagnosis, calculated, calculator, *, target_keys=()):
        selected = frozenset(target_keys)
        snapshot = {
            identity: {
                **item.to_dict(),
                "stable_key": item.stable_key,
                "display_name": item.display_name,
                "target_kind": target_kind_for_key(item.stable_key, self.current_knowledge),
                "mode": "current",
                "status": item.status,
                "value": item.value,
                "evidence_count": item.evidence_count,
                "parameter_version": item.parameter_version,
                "source_question_refs": [],
                "explanations": (
                    [] if item.reason is None else [item.reason]
                ),
            }
            for identity, item in calculated.items() if not selected or identity[1] in selected
        }
        _apply_diagnosis_mastery(
            snapshot,
            diagnosis,
            resolver=self.current_knowledge, target_keys=selected,
        )
        session_times = diagnosis.get("_mastery_session_times") or {}
        for target in snapshot.values():
            for ref in target["source_question_refs"]:
                if not ref.get("occurred_at") and ref.get("session_id") and (at := session_times.get(str(ref["session_id"]))):
                    ref["occurred_at"] = at
        observed = calculator.training_observations(exclude_evidence_ids=frozenset(),
            allowed_student_ids=frozenset(str(p["student_id"]) for p in diagnosis["students"]),
            semester_session_ids=frozenset(map(int, diagnosis.get("exam_scope", {}).get("session_ids") or ())),
            curriculum_volume_id=(str(diagnosis.get("exam_scope", {}).get("curriculum_volume_id") or "")
                if diagnosis.get("exam_scope", {}).get("mode") == "semester" else None))
        for identity, records in observed.items():
            if identity not in snapshot:
                continue
            parts = {}
            for observation in records:
                part_id = observation.evidence_id.split(":target:")[0]
                part = parts.setdefault(part_id, {"achieved": 0., "total": 0., "record": observation, "points": []})
                part["achieved"] += observation.achieved_points
                part["total"] += observation.total_points
                part["points"].append({"point_id": observation.item_key[-1] if observation.item_key else observation.evidence_id,
                    "observed_step": observation.observed_step,
                    "achieved": observation.achieved_points / observation.total_points,
                    **({"learning_impact": observation.learning_impact} if observation.learning_impact else {})})
            for part_id, part in parts.items():
                observation = part["record"]
                snapshot[identity]["source_question_refs"].append({
                    "source_kind": "training", "activity_id": part_id, "observation_id": part_id,
                    "training_activity": str(observation.activity or part_id),
                    "training_type_keys": list(observation.type_keys),
                    "bank_question_id": observation.item_key[1] if observation.item_key else None,
                    "task_evidence_version_matches": bool(observation.practice_part),
                    "practice_observations_by_key": {identity[1]: [observation.practice_part]} if observation.practice_part else {},
                    "question_id": part_id, "occurred_at": observation.occurred_at.isoformat(),
                    "score_awarded": part["achieved"], "full_score": part["total"],
                    "assessment": {"eligible": True, "granularity": "part", "part_id": part_id,
                                   "point_observations": part["points"], "point_observations_available": True,
                                   "loss_scope": ("local_only" if any(p["achieved"] < 1 for p in part["points"])
                                       and all(p["achieved"] >= 1 or p.get("learning_impact") == "local" for p in part["points"])
                                       else "mixed" if any(p["achieved"] < 1 and p.get("learning_impact") == "local" for p in part["points"]) else "other"),
                                   "part_difficulty": observation.part_difficulty, "evidence_weight": 1.}})
        return snapshot

    def _recent_handout_question_ids(self, student_ids: tuple[str, ...],
                                     exports: Sequence[tuple[str, int]]) -> dict[str, set[int]]:
        if not exports or not student_ids:
            return {}
        from question_bank.services.question_read_service import _read_connection

        originals = {sid: set() for sid in student_ids}
        with _read_connection(self.db_path) as connection:
            rows = connection.execute("""
                SELECT r.draft_json FROM json_each(?) e
                JOIN personalized_recommendation_revisions r
                  ON r.draft_id = json_extract(e.value, '$[0]') AND r.revision = json_extract(e.value, '$[1]')
                """, (_json(sorted(set(exports))),))
            for row in rows:
                draft = load_stored_json(row[0])
                config = draft.get("config", {})
                if config.get("purpose") != "handout":
                    continue
                students = draft.get("students", ())
                shared = config.get("paper_mode") == "shared"
                for student in students:
                    sid = str(student["student_id"])
                    if sid in originals:
                        items = (students[0] if shared else student).get("items", ())
                        originals[sid].update(item["question_id"] for item in items if item.get("question_id"))
            return self._expand_originals(connection, originals)

    def _expand_originals(self, connection: sqlite3.Connection, originals: Mapping[str, set[int]]) -> dict[str, set[int]]:
        ids = set().union(*originals.values())
        same = same_question_ids(connection, ids, data_root=self.data_root, db_path=self.db_path) if ids else {}
        return {sid: used.union(*(same.get(qid, ()) for qid in used)) for sid, used in originals.items()}

    def _request_recent(self, request: Mapping[str, Any], student_ids: tuple[str, ...], *,
                        draft_id: str | None = None) -> dict[str, set[int]]:
        if "recent_question_ids" in request:
            return {sid: set(request["recent_question_ids"].get(sid, ())) for sid in student_ids}
        return self._recent_question_ids(student_ids, diagnosis=request["diagnosis"],
            graded_activities=request.get("graded_activities"), exclude_draft_id=draft_id,
            recent_activity_count=int(request["config"].get("recent_activity_count", 3)),
            purpose=request["config"].get("purpose", "training"))

    def _recent_question_ids(self, student_ids: tuple[str, ...], *,
                             recent_activity_count: int = 3,
                             purpose: Literal["training", "handout"] = "training",
                             diagnosis: Mapping[str, Any] | None = None,
                             graded_activities: Sequence[Mapping[str, Any]] | None = None,
                             completed_paper_instance_id: str | None = None,
                             exclude_draft_id: str | None = None,
                             _class_exam_ids: set[int] | None = None) -> dict[str, set[int]]:
        """Training merges graded exams/practices; handouts count graded exams only."""
        if not student_ids:
            return {}
        if recent_activity_count == 0:
            return {sid: set() for sid in student_ids}
        diagnosis = diagnosis or {}
        if graded_activities is None:
            graded_activities = diagnosis.get("_graded_activities")
        activities = {}
        def add(sid, identity, when, ids):
            sid = str(sid)
            if sid not in student_ids:
                return
            key = (sid, str(identity))
            try:
                date = datetime.fromisoformat(str(when).replace('Z', '+00:00'))
                if date.tzinfo is None:
                    from datetime import timezone
                    date = date.replace(tzinfo=timezone(timedelta(hours=8)))
                time = date.timestamp()
            except (TypeError, ValueError):
                time = 0.
            previous = activities.setdefault(key, {"time": time, "ids": set()})
            # Review/publication updates do not move an old activity forward.
            previous["time"] = min(previous["time"], time) if previous["time"] and time else previous["time"] or time
            previous["ids"].update(int(q) for q in ids if q)
        marks = ','.join('?' for _ in student_ids)
        with connect(self.db_path) as conn:
            exam_links = {}
            for row in conn.execute("SELECT grading_session_id,bank_question_id FROM grading_question_links WHERE status='confirmed'"):
                exam_links.setdefault(str(row["grading_session_id"]), set()).add(int(row["bank_question_id"]))
            for row in graded_activities or ():
                session = str(row["session_id"])
                add(row["student_id"], 'exam:'+session, row.get("occurred_at"), exam_links.get(session, ()))
            if graded_activities is None:
                # In-memory callers can supply their observed exam references.
                for student in diagnosis.get("students", []):
                    for point in student.get("weak_points", []):
                        for ref in point.get("source_question_refs", []):
                            session = str(ref.get("session_id") or '')
                            if session:
                                add(student["student_id"], 'exam:'+session,
                                    diagnosis.get("_mastery_session_times", {}).get(session, ref.get("occurred_at")),
                                    {*exam_links.get(session, ()), int(ref.get("bank_question_id") or 0)})
            paper_events = {}
            if purpose == "training" or _class_exam_ids is not None:
                rows = conn.execute(f"""SELECT e.student_id,
                    COALESCE((SELECT MIN(s.created_at) FROM training_submissions s
                              WHERE s.paper_instance_id=i.paper_instance_id AND s.student_id=e.student_id
                              AND s.status<>'cancelled'), e.occurred_at) AS occurred_at,
                    i.paper_instance_id,e.source_json
                    FROM training_evidence_records e JOIN personalized_paper_items i ON i.task_item_code=e.task_item_code
                    WHERE e.status='active' AND e.student_id IN ({marks})""", student_ids).fetchall()
                paper_items = {}
                for row in rows:
                    paper = row["paper_instance_id"]
                    if paper not in paper_items:
                        paper_items[paper] = [r[0] for r in conn.execute(
                            "SELECT bank_question_id FROM personalized_paper_items WHERE paper_instance_id=?", (paper,))]
                    source = json.loads(row["source_json"])
                    identity = 'exam:'+str(source["grading_session_id"]) if source.get("grading_session_id") else 'training:'+str(paper)
                    paper_events[(str(row["student_id"]), str(paper))] = identity
                    add(row["student_id"], identity, row["occurred_at"], paper_items[paper])
                # A completed marking counts even before the teacher publishes its
                # mastery evidence. A generated/exported but unmarked paper does not.
                for row in conn.execute(f"""SELECT DISTINCT s.student_id,s.paper_instance_id,s.created_at,i.bank_question_id
                    FROM training_submissions s
                    JOIN training_assessment_runs r ON r.submission_id=s.submission_id AND r.submission_revision=s.revision
                    JOIN personalized_paper_items i ON i.paper_instance_id=s.paper_instance_id
                    WHERE s.student_id IN ({marks}) AND s.status<>'cancelled'
                      AND r.status IN ('succeeded','manual_review')
                      AND EXISTS (SELECT 1 FROM training_question_results q WHERE q.run_id=r.run_id
                                  AND q.met_count+q.not_met_count>0)""", student_ids):
                    identity = paper_events.get((str(row['student_id']), str(row['paper_instance_id'])), 'training:'+str(row['paper_instance_id']))
                    add(row['student_id'], identity, row['created_at'], [row['bank_question_id']])
                # Legacy training counts only actual scored attempts, never exports.
                for row in conn.execute(f"""SELECT a.student_id,a.grading_session_id,a.created_at,i.variant_id,i.bank_question_id
                    FROM training_attempts a JOIN training_task_items i ON i.task_item_code=a.task_item_code
                    WHERE a.student_id IN ({marks}) AND a.score_awarded IS NOT NULL AND a.full_score>0""", student_ids):
                    identity = 'exam:'+str(row['grading_session_id']) if row['grading_session_id'] else 'legacy:'+str(row['variant_id'])
                    ids = [item[0] for item in conn.execute("SELECT bank_question_id FROM training_task_items WHERE variant_id=?", (row['variant_id'],))]
                    add(row['student_id'], identity, row['created_at'], ids)
            result = {}
            for sid in student_ids:
                # The training driving a new round occupies one window slot,
                # even when its original submission predates other activities.
                # It must already have a graded event; generated papers never
                # enter activities merely because an instance ID is supplied.
                completed_identity = paper_events.get(
                    (sid, str(completed_paper_instance_id)),
                    'training:'+str(completed_paper_instance_id),
                ) if purpose == "training" and completed_paper_instance_id else None
                events = sorted(((key, value) for key, value in activities.items() if key[0] == sid),
                                key=lambda pair: (pair[0][1] == completed_identity, pair[1]['time'], pair[0][1]), reverse=True)
                result[sid] = {qid for _, event in events[:recent_activity_count] for qid in event['ids']}
                if _class_exam_ids is not None:
                    # Personal practice must never push a formal exam out of
                    # the class exclusion window, including for handouts.
                    exams = [event for (_, identity), event in events if identity.startswith("exam:")]
                    for event in exams[:recent_activity_count]:
                        _class_exam_ids.update(event["ids"])
                        result[sid].update(event["ids"])
            if _class_exam_ids:
                _class_exam_ids.update(self._expand_originals(conn, {"exam": _class_exam_ids})["exam"])
            return self._expand_originals(conn, result)

    def assembly_recent(self, student_ids, **options):
        """Keep formal exams hard, count distinct learners after expanding reprints."""
        exam_ids: set[int] = set()
        recent = self._recent_question_ids(student_ids, _class_exam_ids=exam_ids, **options)
        counts = Counter(qid for ids in recent.values() for qid in ids)
        excluded = exam_ids | {qid for qid, count in counts.items() if 10 * count >= len(recent)}
        return {sid: ids & excluded for sid, ids in recent.items()}, counts

    def _assembly_reuse_receipt(self, connection, token, actor, snapshot, encoded_draft):
        result = json.loads(encoded_draft)
        used = connection.execute("""SELECT r.draft_json FROM personalized_recommendation_events e
            JOIN personalized_recommendation_revisions r ON r.draft_id=e.draft_id AND r.revision=e.resulting_revision
            WHERE e.request_token=? AND e.action='created'""", (token,)).fetchone()
        if used is not None and load_stored_json(used['draft_json']).get('config', {}).get('assembly_source') != dict(snapshot):
            raise RecommendationRequestConflict('assembly request token was reused')
        connection.execute("""INSERT OR IGNORE INTO personalized_recommendation_events
            (draft_id,request_token,command_hash,action,actor_ref,reason,expected_revision,resulting_revision,before_json,after_json)
            VALUES (?,?,?,'created',?,'复用同一班级组卷修订的训练草稿',0,?,'{}',?)""",
            (result['draft_id'],token,"0" * 64,actor,result['revision'],_json(snapshot)))
        return result

    def _by_request_token(self, token: str) -> dict[str, Any] | None:
        with connect(self.db_path) as connection:
            row = connection.execute(
                """
                SELECT d.request_json, r.draft_json
                FROM personalized_recommendation_drafts d
                JOIN personalized_recommendation_revisions r USING (draft_id, revision)
                WHERE request_token = ?
                UNION ALL
                SELECT d.request_json, r.draft_json FROM personalized_recommendation_drafts d
                JOIN personalized_recommendation_revisions r USING (draft_id, revision)
                JOIN personalized_recommendation_events e ON e.draft_id=d.draft_id
                WHERE e.request_token=? AND e.action='created'
                LIMIT 1
                """,
                (token, token),
            ).fetchone()
        if row is None:
            return None
        result = load_stored_json(row["draft_json"])
        result["_request"] = load_stored_json(row["request_json"])
        return result

    def _apply_edit(
        self,
        draft: dict[str, Any],
        *,
        draft_id: str,
        stored_request: str | bytes,
        command: RecommendationEditCommand,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        student = next(
            (
                item
                for item in draft["students"]
                if item["student_id"] == command.student_id.strip()
            ),
            None,
        )
        if student is None:
            raise RecommendationEditInvalid("student is not in the draft")
        item = next(
            (
                value
                for value in student["items"]
                if value["item_id"] == command.item_id.strip()
            ),
            None,
        )
        if item is None:
            raise RecommendationEditInvalid("item is not in the draft")
        before = deepcopy(item)
        if command.action in {"lock", "unlock"}:
            item["locked"] = command.action == "lock"
            return before, item
        if item["locked"]:
            action = "exclusion" if command.action == "exclude" else "replacement"
            raise RecommendationEditInvalid(f"locked item must be unlocked before {action}")

        config = PersonalizedRecommendationConfig(**_config_constructor(draft["config"]))
        kept = [value for value in student["items"] if value is not item]
        candidates = ()
        replacing = command.action == "replace"
        legacy_items = [value for value in kept if "covered_loss_keys" not in value] if student.get("coverage") else []
        if replacing or legacy_items or (config.purpose == "handout" and kept):
            from question_bank.services.question_read_service import QuestionBankSnapshotError

            request = load_stored_json(stored_request)
            source_config = PersonalizedRecommendationConfig(**_config_constructor(request["config"]))
            try:
                candidates, _, _ = self._source_snapshot(
                    knowledge_keys=self._candidate_scope(request["diagnosis"], source_config),
                    candidate_config=source_config, include_relations=False,
                )
            except QuestionBankSnapshotError:
                return None
            by_id = {candidate["question_id"]: candidate for candidate in candidates}
            if replacing and any(
                (candidate := by_id.get(value["question_id"])) is None
                or candidate["criterion_version_id"] != value["criterion_version_id"]
                for value in kept
            ):
                return None
            if legacy_items and not self._restore_coverage_keys(
                student, legacy_items, request, by_id, source_config, draft_id,
            ):
                return None

        if command.action == "exclude":
            student["items"].remove(item)
            _add_edit_shortage(student, str(item["stage"]))
            after = {
                "item_id": item["item_id"],
                "question_id": None,
                "excluded": True,
            }
        else:
            personal_rules = _personal_paper_rules(source_config, student.get("coverage", {}).get("loss_target_count", 0))
            replacement = self._replace_item(
                item, kept, by_id, request=request, config=personal_rules, draft_id=draft_id,
                command=command, next_revision=int(draft["revision"]) + 1,
            )
            student["items"][student["items"].index(item)] = replacement
            after = replacement
        _order_practice_items(student["items"], self._handout_placements(student["items"], candidates, config))
        _refresh_loss_coverage(student)
        _refresh_supplement_warnings(draft, config)
        return before, after

    def _restore_coverage_keys(self, student, legacy_items, request, by_id, config, draft_id) -> bool:
        # Older drafts kept only the aggregate and the card's main target.
        # Evaluate the saved targets against the kept questions for this edit.
        sid = str(student["student_id"])
        if any(
            (candidate := by_id.get(item["question_id"])) is None
            or candidate["criterion_version_id"] != item["criterion_version_id"]
            for item in legacy_items
        ):
            return False
        retained = tuple(by_id[item["question_id"]] for item in legacy_items)
        diagnosis = request["diagnosis"]
        profile = next(profile for profile in diagnosis["students"] if profile["student_id"] == sid)
        recent = self._request_recent(request, (sid,), draft_id=draft_id)
        entries, _ = self._candidate_entries(
            profile=profile, targets=student["targets"], candidates=retained,
            metadata=self._source_practice_metadata(diagnosis, include_solutions=config.loss_step_matching == "preferred"), config=config,
            supplement_keys=self._candidate_scope(diagnosis, config), recent=recent.get(sid, set()),
            excluded=set(), core_only=True,
        )
        for item in legacy_items:
            item["covered_loss_keys"] = sorted(_remediation_keys(
                entry for entry in entries if entry["candidate"]["question_id"] == item["question_id"]
            ))
        return True

    def _replace_item(self, item, kept, by_id, *, request, config, draft_id,
                      command: RecommendationEditCommand, next_revision: int) -> dict[str, Any]:
        sid = command.student_id.strip()
        source_profile = next(profile for profile in request["diagnosis"]["students"]
                              if profile["student_id"] == sid)
        recent = self._request_recent(request, (sid,), draft_id=draft_id)
        relations = tuple({"relation_type": relation.relation_type, "source_key": relation.source_key,
                           "target_key": relation.target_key} for relation in self.current_knowledge.relations)
        scope = _scope_leaves(config.group_scope_keys or config.scope_keys or config.target_keys,
                              diagnosis=request["diagnosis"], relations=relations,
                              resolver=self.current_knowledge, volume_id=config.curriculum_volume_id)
        metadata = self._source_practice_metadata(request["diagnosis"], include_solutions=config.loss_step_matching == "preferred")
        target_key = item["target"].get("stable_key")
        saved_steps = {target_key: set(item["target"]["loss_step_keys"])} if item["target"].get("loss_step_keys") else {}
        facts = self._step_candidate_facts(list(by_id.values()), config.purpose,
                                           {sid: (set(saved_steps), saved_steps)}) if saved_steps else {}
        entries, _ = self._candidate_entries(
            profile=source_profile, targets=(item["target"],), candidates=tuple(by_id.values()), step_facts=facts,
            metadata=metadata,
            config=config, supplement_keys=scope or (str(item["matched_key"]),),
            recent=recent.get(sid, set()), excluded=set(),
        )
        printed = [by_id[value["question_id"]] for value in kept]

        def allowed_purpose(entry):
            if item.get("local_practice"):
                return bool(entry.get("local_practice"))
            if not config.remediation_only or config.paper_mode == "shared":
                return True
            if item.get("practice_purpose") == "consolidation":
                return (_consolidation_entry(entry, config)
                        and sum(value.get("practice_purpose") == "consolidation"
                                for value in kept) < config.max_consolidation_questions)
            return ((_is_core(entry) and entry.get("practice_purpose") == "remediation")
                    or (item.get("practice_purpose") == "new" and _unmeasured_entry(entry)
                        and sum(value.get("practice_purpose") == "new"
                                for value in kept) < config.max_unmeasured_questions))

        eligible = [entry for entry in entries
                    if entry["candidate"]["question_id"] != item["question_id"]
                    and (item.get("selection_kind") == "supplement" or _is_core(entry))
                    and allowed_purpose(entry)
                    and _paper_diversity_allowed(entry["candidate"], printed, config)
                    and (command.replacement_question_id is None
                         or entry["candidate"]["question_id"] == command.replacement_question_id)]
        if not eligible:
            raise RecommendationEditInvalid("no approved replacement is available")
        if config.loss_step_matching == "preferred":
            eligible = [entry for entry in eligible if _matches_loss_step(entry)] or eligible
        selected = min(eligible, key=lambda entry: (not _is_core(entry), _type_match_priority(entry), entry.get("practice_role") == "type_practice", entry.get("match_level", 2),
                                                   *_entry_fit_rank(entry), entry["candidate"]["question_id"]))
        selected_for_slot = selected
        matched_entries = self.evaluate_candidates(
            diagnosis={**request["diagnosis"], "students": [source_profile]}, config=config,
            candidates=(selected["candidate"],), graded_activities=request.get("graded_activities"),
            recent=recent, source_metadata=metadata, _saved_step_needs={sid: saved_steps})["pools"].get(sid, [])
        if config.remediation_only and config.paper_mode == "individual":
            matched_entries = [entry for entry in matched_entries if allowed_purpose(entry)]
        if selected_for_slot.get("step_match_keys") or selected_for_slot["target"].get("repeated_stall"):
            matched_entries = [e for e in matched_entries if e["key"] != selected_for_slot["key"]] + [selected_for_slot]
        if matched_entries:
            selected = _member_entries(matched_entries)[sid]
        replacement = _draft_item(
            selected["candidate"], stage=item["stage"], slot=int(item["slot"]), student_id=sid,
            target=selected["target"], matched_key=selected["matched_key"], maintenance=False,
            selection_kind=selected["selection_kind"], match_details=selected, practice_entries=matched_entries,
            profile=source_profile,
        )
        replacement.update(
            beneficiary_student_ids=[sid], item_id=item["item_id"], item_order=item["item_order"],
            covered_loss_keys=sorted(_remediation_keys((*matched_entries, selected_for_slot))),
        )
        replacement["replacement_history"] = [
            *item.get("replacement_history", []),
            {
                "question_id": item["question_id"], "reason": command.reason.strip(),
                "actor_ref": command.actor_ref.strip(), "revision": next_revision,
            },
        ]
        return replacement


def _normalize_diagnosis(value: Mapping[str, Any]) -> dict[str, Any]:
    students = value.get("students")
    if not isinstance(students, list) or not students:
        raise ValueError("diagnosis must contain students")
    normalized_students: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in students:
        if not isinstance(raw, Mapping):
            raise ValueError("diagnosis student is invalid")
        student_id = _required_text(raw.get("student_id"), "student_id")
        if student_id in seen:
            raise ValueError("diagnosis contains duplicate students")
        seen.add(student_id)
        weak_points = raw.get("weak_points")
        normalized_students.append(
            {
                "student_id": student_id,
                "student_code": str(raw.get("student_code") or "").strip(),
                "student_name": str(raw.get("student_name") or "").strip(),
                "class_id": str(raw.get("class_id") or "").strip(),
                "score_rate": _rate(raw.get("score_rate")),
                "score_rate_source": str(raw.get("score_rate_source") or "none"),
                **({"practice_evidence": raw["practice_evidence"]} if isinstance(raw.get("practice_evidence"), Mapping) else {}),
                **({"exam_standing_tier": tier} if (tier := raw.get("exam_standing_tier")
                    or value.get("_exam_standing_tiers", {}).get(student_id)) else {}),
                "weak_points": [
                    dict(item)
                    for item in (
                        weak_points if isinstance(weak_points, list) else []
                    )
                    if isinstance(item, Mapping)
                ],
            }
        )
    exam_scope = value.get("exam_scope")
    return {
        "students": sorted(
            normalized_students, key=lambda item: item["student_id"]
        ),
        **({"scope": {"use_historical_fallback": bool(value["scope"]["use_historical_fallback"])}}
           if isinstance(value.get("scope"), Mapping) and "use_historical_fallback" in value["scope"] else {}),
        "knowledge_associations": [dict(item) for item in value.get("knowledge_associations", ())
                                   if isinstance(item, Mapping)],
        "exam_scope": (
            {
                "mode": str(exam_scope.get("mode") or ""),
                **({"curriculum_volume_id": str(exam_scope.get("curriculum_volume_id") or "")}
                   if exam_scope.get("mode") == "semester" else {}),
                "session_ids": sorted(
                    {
                        int(item)
                        for item in exam_scope.get("session_ids", [])
                        if int(item) > 0
                    }
                ),
            }
            if isinstance(exam_scope, Mapping)
            else {"mode": "", "session_ids": []}
        ),
        "_mastery_session_times": dict(
            value.get("_mastery_session_times")
            if isinstance(value.get("_mastery_session_times"), Mapping)
            else {}
        ),
        "_exam_source_metadata": dict(value.get("_exam_source_metadata"))
            if isinstance(value.get("_exam_source_metadata"), Mapping) else {},
        **({"_type_class_question_totals": deepcopy(value.get("_type_class_question_totals"))
            if isinstance(value.get("_type_class_question_totals"), Mapping) else {}}
           if "_type_class_question_totals" in value else {}),
        "knowledge_catalog": [
            dict(item)
            for item in (
                value.get("knowledge_catalog")
                if isinstance(value.get("knowledge_catalog"), list)
                else []
            )
            if isinstance(item, Mapping) and str(item.get("knowledge_key") or "").strip()
        ],
    }


def _group_needs(diagnosis: Mapping[str, Any], leaves: Sequence[str], *, cap: float = 8, resolver=None, volume_id="") -> dict[str, dict[str, dict[str, Any]]]:
    """Only supported direct losses form a need; absent/coarse evidence stays unknown."""
    allowed = set(leaves)
    targets = training_keys(leaves, resolver, volume_id)
    class_totals = {class_id: _type_class_totals(diagnosis, class_id) for class_id in
                    {str(p.get("class_id") or "") for p in diagnosis.get("students", [])}} if any(is_type_key(key) for key in targets) else {}
    result: dict[str, dict[str, dict[str, Any]]] = {}
    for student in diagnosis.get("students", []):
        needs: dict[str, dict[str, Any]] = {}
        for point in student.get("weak_points", []):
            key = str(point.get("knowledge_key") or "")
            value = _rate(point.get("mastery"))
            if key not in allowed or key not in targets or value is None or not point.get("evidence_count"):
                continue
            direct: dict[tuple[Any, ...], Mapping[str, Any]] = {}
            for ref in _loss_refs(point):
                assessment = ref.get("assessment") or {}
                if (assessment.get("granularity") not in {"part", "step"}
                        or assessment.get("eligible") is False
                        or float(assessment.get("evidence_weight", 1.0)) < .999
                        or float(ref.get("full_score") or 0) <= 0):
                    continue
                direct[(ref.get("session_id"), ref.get("question_id"), ref.get("bank_question_id"))] = ref
            losses = [ref for ref in direct.values() if float(ref.get("score_awarded") or 0) < float(ref["full_score"])]
            training_count = int(point.get("precise_training_evidence_count") or 0)
            if not losses:
                continue
            difficulties = [float(ref["assessment"]["part_difficulty"]) for ref in losses
                            if ref["assessment"].get("part_difficulty") is not None]
            levels = [standard_difficulty.difficulty_level(d) for d in difficulties]
            known_levels = [level for level in levels if level is not None]
            kind = ("basic" if any(level is not None and level <= 4 for level in levels)
                    else "application" if known_levels and len(known_levels) == len(losses) and min(known_levels) >= 7
                    else "unspecified")
            count = len(direct) + training_count
            reference_plan = None
            if is_type_key(key):
                stats = _type_need_stats(point, class_totals[str(student.get("class_id") or "")],
                    comparison_scope="full_class" if "_type_class_question_totals" in diagnosis else "selected_group") or {}
                reference_plan = _type_reference_plans(_type_reference_loss(losses, stats),
                                                       {**point, "need_stats": stats}, cap, student)[2]
            needs[key] = {"knowledge_key": key, "knowledge_point": str(point.get("knowledge_point") or key),
                          "target_kind": target_kind_for_key(key, resolver, volume_id),
                          "mastery": value, "score_rate": _rate(student.get("score_rate")), "evidence_count": count, "performance_kind": kind,
                          "weight": (1.0 - value) * (.75 + .25 * min(3, count) / 3),
                          "source_question_refs": deepcopy(point.get("source_question_refs", [])),
                          "difficulty_plan": reference_plan or _difficulty_plan({}, student.get("score_rate"), cap, point, student),
                          "difficulty_unknown": (reference_plan is None if is_type_key(key) else
                                                 any(ref["assessment"].get("part_difficulty") is None for ref in losses))}
        result[str(student["student_id"])] = needs
    return result


def _unlinked_loss_count(profile: Mapping[str, Any], scope_keys: set | frozenset | None = None,
                         enrich: Callable[[Mapping[str, Any]], Mapping[str, Any]] | None = None, *, resolver=None) -> int:
    """Distinct loss parts whose kp direct link has no direct skill link."""
    result = set()
    for point in profile.get("weak_points", []):
        key = str(point.get("knowledge_key") or point.get("stable_key") or "")
        if resolver is not None and is_training_target(key, resolver):
            continue
        if not key.startswith("kp_") or (scope_keys is not None and key not in scope_keys):
            continue
        for raw_ref in _loss_refs(point):
            ref = enrich(raw_ref) if enrich is not None else raw_ref
            part_id = str((ref.get("assessment") or {}).get("part_id") or "")
            facets = [facet for facet in ref.get("target_facets", ())
                      if str(facet.get("part_id") or "") == part_id
                      and key in (facet.get("direct_keys") or ())]
            if facets and all(not (facet.get("skill_keys") or ()) for facet in facets):
                result.add((str(ref.get("session_id") or ""),
                            str(ref.get("question_id") or ref.get("bank_question_id") or ""), part_id))
    return len(result)


def _students_compatible(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    """Shared skill needs with overlapping difficulty windows and bounded aim gap."""
    common = set(left) & set(right)
    if not common or len(common) / min(len(left), len(right)) < GROUP_MIN_SHARED_RATIO:
        return False
    for key in common:
        plans = [item[key].get("difficulty_plan") or _difficulty_plan(
            {}, item[key].get("score_rate"), 8, item[key]) for item in (left, right)]
        if max(p["minimum"] for p in plans) > min(p["maximum"] for p in plans):
            return False
        if abs(plans[0]["aim"] - plans[1]["aim"]) > GROUP_MAX_AIM_GAP:
            return False
    return True


def _group_similarity(left: Mapping[str, Any], right: Mapping[str, Any]) -> float:
    """Same-skill supported ranges determine homogeneity, not total exam marks."""
    common = set(left) & set(right)
    if not common:
        return 0.
    fits = []
    for key in common:
        plans = [item[key].get("difficulty_plan") or _difficulty_plan(
            {}, item[key].get("score_rate"), 8, item[key]) for item in (left, right)]
        low, high = max(p["minimum"] for p in plans), min(p["maximum"] for p in plans)
        if low > high:
            return 0.
        fits.append(1. - abs(plans[0]["aim"]-plans[1]["aim"])/8.)
    return min(fits)


def _quality_group_members(*, needs: Mapping[str, Mapping[str, Any]],
                           pools: Mapping[str, Sequence[dict[str, Any]]],
                           recent: Mapping[str, set[int]] | None,
                           config: PersonalizedRecommendationConfig,
                           personal_coverage: Mapping[str, set[str]] | None = None,
                           pair_memo: dict | None = None) -> list[tuple[str, ...]]:
    """Greedy groups whose shared paper keeps most of each member's solo coverage."""
    recent = recent or {}
    pair_memo = {} if pair_memo is None else pair_memo
    sids = sorted(sid for sid in needs if needs[sid])
    if not sids:
        return []
    min_questions = min(GROUP_MIN_QUESTIONS, config.question_count)

    def level(sid):
        return median((item.get("difficulty_plan") or _difficulty_plan(
            {}, item.get("score_rate"), 8, item))["aim"] for item in needs[sid].values())

    levels = {sid: level(sid) for sid in sids}
    need_keys = {sid: frozenset(needs[sid]) for sid in sids}
    # Dense question bits are a request-local matching table. Trials combine
    # integer masks instead of repeatedly walking full evidence dictionaries.
    question_ids = sorted({entry["candidate"]["question_id"]
                           for sid in sids for entry in pools.get(sid, ())})
    question_bits = {qid: 1 << index for index, qid in enumerate(question_ids)}
    key_masks, core_masks, indexed_entries, recent_masks = {}, {}, {}, {}
    for sid in sids:
        key_masks[sid], core_masks[sid], indexed_entries[sid] = {}, {}, {}
        for position, entry in enumerate(pools.get(sid, ())):
            qid, key = entry["candidate"]["question_id"], entry["key"]
            bit = question_bits[qid]
            key_masks[sid][key] = key_masks[sid].get(key, 0) | bit
            indexed_entries[sid].setdefault(bit, []).append((position, entry))
            if _is_core(entry) and entry.get("practice_purpose") == "remediation":
                core_masks[sid][key] = core_masks[sid].get(key, 0) | bit
        recent_masks[sid] = 0
        for qid in recent.get(sid, ()):
            recent_masks[sid] |= question_bits.get(qid, 0)
    pool_cache: dict[tuple[str, ...], tuple[frozenset[str], int]] = {}

    def shared_pool(members: tuple[str, ...]) -> tuple[frozenset[str], int]:
        if members not in pool_cache:
            keys = frozenset().union(*(need_keys[sid] for sid in members))
            pool = (1 << len(question_ids)) - 1
            for sid in members:
                eligible = 0
                for key in keys:
                    eligible |= key_masks[sid].get(key, 0)
                pool &= eligible & ~recent_masks[sid]
            pool_cache[members] = (keys, pool)
        return pool_cache[members]

    paper_cache: dict[tuple[str, ...], tuple[int, dict[str, set[str]]]] = {}

    def paper(members: Sequence[str]) -> tuple[int, dict[str, set[str]]]:
        members = tuple(sorted(members))
        if members not in paper_cache:
            keys, pool = shared_pool(members)
            bits, pending = [], pool
            while pending:
                bit = pending & -pending
                bits.append(bit)
                pending ^= bit
            entries = []
            for sid in members:
                rows = [row for bit in bits for row in indexed_entries[sid].get(bit, ()) if row[1]["key"] in keys]
                # Preserve the original target/question order, including ties
                # between duplicate identities and different practice reasons.
                entries.extend(row[1] for row in sorted(rows, key=lambda row: row[0]))
            chosen = _choose_practice_entries(
                _common_entries(entries, members), config.question_count,
                replace(config, paper_mode="shared", target_keys=tuple(sorted(keys))), pair_memo=pair_memo)
            hits = {sid: {entry["key"] for _, group in chosen for entry in group
                          if entry["student_id"] == sid and _is_core(entry)
                          and entry.get("practice_purpose") == "remediation"
                          and entry["key"] in needs[sid]} for sid in members}
            paper_cache[members] = (len(chosen), hits)
        return paper_cache[members]

    if personal_coverage is not None:
        solo = {sid: personal_coverage.get(sid, set()) for sid in sids}
    elif any(is_type_key(key) for points in needs.values() for key in points):
        # A one-member shared preview skips personal remediation exchanges.
        # Compare with the actual individual selector before retaining 3/4.
        solo = {}
        for sid in sids:
            chosen = _choose_practice_entries(pools.get(sid, ()), config.question_count,
                replace(config, paper_mode="individual", remediation_only=True), pair_memo=pair_memo)
            solo[sid] = {entry["key"] for _, group in chosen for entry in group
                         if entry["student_id"] == sid and _is_core(entry)
                         and entry.get("practice_purpose") == "remediation"
                         and entry["key"] in needs[sid]}
    else:
        solo = {sid: paper((sid,))[1][sid] for sid in sids}

    def viable(members: Sequence[str]) -> bool:
        _, pool = shared_pool(tuple(sorted(members)))
        if pool.bit_count() < min_questions:
            return False
        return all(sum(bool(core_masks[sid].get(key, 0) & pool) for key in needs[sid])
                   >= GROUP_MIN_RETENTION * len(solo[sid]) for sid in members)

    remaining = [sid for sid in sorted(sids, key=lambda sid: (levels[sid], sid)) if solo[sid]]
    groups = []
    while remaining:
        seed = remaining.pop(0)
        members = [seed]
        for sid in sorted(remaining, key=lambda t: (-len(need_keys[t] & need_keys[seed]),
                                                  abs(levels[t] - levels[seed]), t)):
            if not all(_students_compatible(needs[sid], needs[member]) for member in members):
                continue
            trial = (*members, sid)
            if not viable(trial):
                continue
            count, hits = paper(trial)
            if count >= min_questions and all(len(hits[m]) >= GROUP_MIN_RETENTION * len(solo[m])
                                              for m in trial):
                members.append(sid)
                remaining.remove(sid)
        if len(members) >= 2:
            groups.append(tuple(sorted(members)))
    return sorted(groups)


_LEADING_ENUM = re.compile(r"^\s*\d+\s*[.、．)]\s*")
_WHITESPACE = re.compile(r"[\s　]+")


def _text_fingerprint(text: object) -> str:
    """题干规范化指纹：去题号、去空白、小写化，识别跨试卷引用的同一题。"""
    value = _LEADING_ENUM.sub("", str(text or ""), count=1)
    return _WHITESPACE.sub("", value).casefold()


def _similarity_profile(
    *,
    difficulty: float | None,
    stable_keys: Sequence[str],
    method_tags: Sequence[str],
    model_tags: Sequence[str],
    thought_tags: Sequence[str] = (),
) -> dict[str, Any]:
    """候选题相似度画像，形状对齐考频服务的标签加权相似度口径。"""
    tags = [
        {"tag_type": "current_knowledge_key", "tag_value": key}
        for key in stable_keys
    ]
    tags.extend(
        {"tag_type": "method", "tag_value": value} for value in method_tags
    )
    tags.extend(
        {"tag_type": "model", "tag_value": value} for value in model_tags
    )
    tags.extend(
        {"tag_type": "thought", "tag_value": value} for value in thought_tags
    )
    return {"difficulty": difficulty, "tags": tags}


def _draft_item(
    candidate: Mapping[str, Any],
    *,
    stage: Stage,
    slot: int,
    student_id: str,
    target: Mapping[str, Any],
    matched_key: str,
    maintenance: bool,
    fallback: bool = False,
    enrichment: bool = False,
    practice_tasks: Sequence[Mapping[str, Any]] | None = None,
    selection_kind: Literal["direct", "supplement"] = "direct",
    match_details: Mapping[str, Any] | None = None,
    practice_entries: Sequence[Mapping[str, Any]] = (),
    profile: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    item_id = _hash_payload(
        {
            "student_id": student_id,
            "stage": stage,
            "slot": slot,
        }
    )[:20]
    relation = target.get("relation")
    matched_name = candidate["stable_names"].get(matched_key, matched_key)
    sources = _loss_refs(target)
    source = sources[0] if sources else {}
    question_number = str(source.get("question_id") or "未知")
    original = (source.get("assessment") or {}).get("part_difficulty")
    basis = "失分小问"
    if original is None:
        original = source.get("question_difficulty")
        basis = "原题整体"
    if (target.get("difficulty_plan") or {}).get("reference_difficulty") is not None:
        original = target["difficulty_plan"]["reference_difficulty"]
        basis = "参照原题"
    aim = target.get("target_difficulty")
    reason = (f"补充练习：选定范围内的 {matched_name}，按本次能力范围安排，不作为此知识点薄弱的证据。"
              if selection_kind == "supplement" else f"对应错题 {question_number} 的知识点，练习 {matched_name}。")
    purpose = (match_details or {}).get("practice_purpose", "remediation")
    if purpose == "new":
        reason = f"新练习：练习 {matched_name}，该目标暂无直接作答证据，不认定为薄弱。"
    elif purpose == "consolidation":
        reason = f"巩固练习：结合已有作答，练习 {matched_name}。"
    if practice_entries:
        reason = _practice_reason_summary(practice_entries)
    if match_details and match_details.get("match_level"):
        reason = f"第{match_details['match_level']}级·{match_details['match_label']}。" + reason
    if original is not None and aim is not None:
        plan = target.get("difficulty_plan") or {}
        score_basis = plan.get("basis") or ("结合整体成绩与该题失分" if target.get("overall_score_rate") is not None else "整体成绩缺失，仅依据该题作答")
        capped = plan.get("uncapped_maximum") is not None and float(plan["uncapped_maximum"]) > float(plan.get("maximum") or 0)
        reason += f" {basis}难度 {float(original):.1f} 级，{score_basis}，目标 {float(aim):.1f} 级；本题 {candidate['difficulty']} 级{'（受难度上限约束）' if capped else ''}。"
    elif aim is not None:
        reason += f" {(target.get('difficulty_plan') or {}).get('basis', '')}，目标难度 {float(aim):.1f} 级，本题 {candidate['difficulty']} 级。"
    tasks = [task for task in (practice_tasks if practice_tasks is not None else target.get("training_tasks") or [])
             if selection_kind == "direct" and (match_details or {}).get("practice_role") not in {"type_practice", "supplement"} and _practice_matches(
                 candidate, matched_key, [task], part_id=(match_details or {}).get("candidate_part_id"))]
    if tasks:
        reason += " 本题训练任务：" + "；".join(str(task["label"]) for task in tasks) + "。"
    if (match_details or {}).get("practice_role") == "step_practice" and not (match_details or {}).get("step_match_keys"):
        reason += (" 本题用于目标练习；原任务信息不足，完整任务覆盖待确认。"
                   if (match_details or {}).get("task_evidence_level") == "target_only" else
                   " 本题作为目标环节练习；未确认覆盖原小问的完整作答要求。")
    repeated_stall = bool(target.get("repeated_stall") or any(
        entry.get("target", {}).get("repeated_stall") for entry in practice_entries))
    if repeated_stall:
        reason += " 反复卡点 · 建议面批。优先安排步骤较短、拆解清晰的练习。"
    if source_count := (match_details or {}).get("variant_source_count"):
        reason += f" 此题型在本次合格候选中见于 {source_count} 个卷组，本题用于同型变式练习。"
    return {
        "item_id": item_id,
        "item_order": 0,
        "slot": slot,
        "question_id": int(candidate["question_id"]),
        "question_number": str(candidate["question_number"]),
        "question_text": str(candidate["question_text"]),
        "stage": stage,
        "selection_kind": selection_kind,
        **({key: deepcopy(match_details[key]) for key in (
            "match_level", "match_label", "matched_topic_keys", "matched_skill_keys", "source_part_id", "candidate_part_id",
            "task_evidence_level", "practice_purpose", "difficulty_basis", "evidence_confidence", "local_practice",
            "step_match_keys", "step_match_names", "step_tag_names",
        ) if key in match_details} if match_details else {}),
        "target": {
            key: deepcopy(value)
            for key, value in target.items()
            if key != "relation"
        },
        "matched_key": matched_key,
        "matched_name": candidate["stable_names"].get(
            matched_key, matched_key
        ),
        "relation": deepcopy(relation),
        "criterion_version_id": candidate["criterion_version_id"],
        "criterion_point_count": candidate["criterion_point_count"],
        "difficulty": candidate["difficulty"],
        "question_type": str(candidate.get("question_type") or ""),
        "estimated_minutes": _estimated_minutes(candidate, profile),
        "mastery_level_label": target.get("mastery_level_label"),
        "repeated_stall": repeated_stall,
        "practice_role": (match_details or {}).get("practice_role", "supplement"),
        "difficulty_band": _difficulty_band({"candidate": candidate, "target": target}),
        "part_assessment": deepcopy(candidate.get("part_assessment")),
        "exam_reference": deepcopy(candidate.get("exam_reference")),
        "practice_tasks": deepcopy(tasks),
        "response_modes": list(candidate.get("response_modes_by_key", {}).get(matched_key, [])),
        "source_paper": candidate["source_paper"],
        "reason": reason,
        "locked": False,
        "replacement_history": [],
    }


def _difficulty(value: object) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed) or not 1 <= parsed <= 10:
        return None
    # 原始小数难度原样保留；归入哪一档由 standard_difficulty.difficulty_level 决定。
    return parsed


def _rate(value: object) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return min(max(parsed, 0.0), 1.0)


def _target_rank(
    stable_keys: Sequence[str], target_keys: Sequence[str]
) -> int:
    positions = {
        value: index for index, value in enumerate(target_keys)
    }
    return min(
        (positions[value] for value in stable_keys if value in positions),
        default=len(positions),
    )


def _matched_key(
    stable_keys: Sequence[str], target_keys: Sequence[str]
) -> str:
    positions = {value: index for index, value in enumerate(target_keys)}
    matched = sorted(
        (value for value in stable_keys if value in positions),
        key=lambda value: (positions[value], value),
    )
    return matched[0] if matched else str(stable_keys[0])


def _refresh_loss_coverage(student: dict[str, Any]) -> None:
    coverage = student.get("coverage")
    if coverage is None:
        return
    old_reasons = {entry["stable_key"]: entry["reason"] for entry in coverage["uncovered"]}
    covered = {key for item in student["items"] for key in item["covered_loss_keys"]}
    loss_targets = [target for target in student["targets"] if _loss_refs(target)]
    uncovered = [
        {"stable_key": key, "display_name": str(target.get("display_name") or key),
         "reason": old_reasons.get(key, "capacity")}
        for target in loss_targets if (key := str(target["stable_key"])) not in covered
    ]
    student["coverage"] = {
        "loss_target_count": len(loss_targets), "covered_count": len(loss_targets) - len(uncovered),
        "uncovered": uncovered,
    }
    old_warnings = set(_loss_coverage_warnings(coverage["uncovered"]))
    student["warnings"] = [warning for warning in student["warnings"] if warning not in old_warnings]
    student["warnings"].extend(_loss_coverage_warnings(uncovered))


def _add_edit_shortage(student: dict[str, Any], stage: str) -> None:
    selected_count = sum(
        1 for item in student["items"] if item["stage"] == stage
    )
    shortage = next(
        (
            item
            for item in student["shortages"]
            if item["stage"] == stage
        ),
        None,
    )
    if shortage is None:
        student["shortages"].append(
            {
                "stage": stage,
                "requested_count": selected_count + 1,
                "selected_count": selected_count,
                "missing_count": 1,
                "reason_code": "teacher_excluded",
            }
        )
    else:
        shortage["selected_count"] = max(
            0, int(shortage["selected_count"]) - 1
        )
        shortage["missing_count"] += 1
        shortage["reason_code"] = "teacher_excluded"
    student["warnings"].append("教师排除了一道题，草稿保留空缺，不自动模糊补题。")
    student["warnings"] = list(dict.fromkeys(student["warnings"]))


def _config_constructor(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "purpose": value.get("purpose", "training"),
        "max_questions_per_skill": value.get("max_questions_per_skill", 1),
        "max_written_questions": value.get("max_written_questions", 2),
        "recent_activity_count": value.get("recent_activity_count", 3),
        "recent_handout_days": value.get("recent_handout_days", 30),
        "paper_mode": value.get("paper_mode", "individual"),
        "remediation_only": bool(value.get("remediation_only", False)),
        "max_unmeasured_questions": value.get("max_unmeasured_questions", 0),
        "max_consolidation_questions": value.get("max_consolidation_questions", 0),
        "question_count": value["question_count"],
        "expected_minutes": value.get("expected_minutes", 45),
        "difficulty_min": value.get("difficulty_min", 1),
        "difficulty_max": value.get("difficulty_max", 8),
        "target_keys": tuple(value.get("target_keys") or ()),
        "scope_keys": tuple(value.get("scope_keys") or ()),
        "exclude_current_exam_originals": bool(
            value.get("exclude_current_exam_originals", True)
        ),
        "curriculum_volume_id": str(
            value.get("curriculum_volume_id") or ""
        ),
        "group_scope_keys": tuple(value.get("group_scope_keys") or ()),
        "group_source_version": str(value.get("group_source_version") or ""),
        "training_intent": str(value.get("training_intent") or "remediation"),
        "teaching_progress_chapter_id": str(value.get("teaching_progress_chapter_id") or ""),
        "source_years": tuple(value.get("source_years") or ()),
        "source_exam_types": tuple(value.get("source_exam_types") or ()),
        "source_paper_ids": tuple(value.get("source_paper_ids") or ()),
        "loss_step_matching": value.get("loss_step_matching", "required"),
        "adaptive_training_quota": bool(value.get("adaptive_training_quota", False)),
        "inferred_progress": value.get("inferred_progress", ""),
    }


def _past_action(action: Action) -> str:
    return {
        "lock": "locked",
        "unlock": "unlocked",
        "exclude": "excluded",
        "replace": "replaced",
    }[action]


def _identity_keys(values: Sequence[str], *, field: str) -> tuple[str, ...]:
    normalized = tuple(
        dict.fromkeys(
            str(value or "").strip().casefold()
            for value in values
            if str(value or "").strip()
        )
    )
    if len(normalized) > 50:
        raise ValueError(f"{field} contains too many values")
    if any(
        not value.startswith(("kp_", "ki_", "sk_"))
        for value in normalized
    ):
        raise ValueError(f"{field} must use governed stable identities")
    return normalized


def _scope_leaves(
    scope_keys: Sequence[str],
    *,
    diagnosis: Mapping[str, Any],
    relations: Iterable[Mapping[str, Any]],
    resolver=None, volume_id="",
) -> tuple[str, ...]:
    if not scope_keys:
        return ()
    children: dict[str, list[str]] = {}

    def _add_child(parent: str, child: str) -> None:
        if not parent or not child or parent == child:
            return
        bucket = children.setdefault(parent, [])
        if child not in bucket:
            bucket.append(child)

    for relation in relations:
        if str(relation.get("relation_type") or "") != "parent":
            continue
        _add_child(str(relation.get("target_key") or ""), str(relation.get("source_key") or ""))
    catalog = diagnosis.get("knowledge_catalog")
    if isinstance(catalog, list):
        for item in catalog:
            if not isinstance(item, Mapping):
                continue
            _add_child(
                str(item.get("parent_knowledge_key") or "").strip().casefold(),
                str(item.get("knowledge_key") or "").strip().casefold(),
            )
    leaves: list[str] = []
    seen: set[str] = set()

    def walk(node: str, trail: frozenset[str]) -> None:
        if not node or node in trail:
            return
        if resolver is not None and target_kind_for_key(node, resolver, volume_id) != "skill" and is_training_target(node, resolver, volume_id):
            if node not in seen:
                seen.add(node)
                leaves.append(node)
            return
        kids = children.get(node, ())
        if not kids:
            if node not in seen:
                seen.add(node)
                leaves.append(node)
            return
        next_trail = trail | {node}
        for kid in kids:
            walk(kid, next_trail)

    for key in scope_keys:
        walk(str(key), frozenset())
    context_leaves = set(leaves)
    for edge in diagnosis.get("knowledge_associations", ()):
        skill = str(edge.get("skill_key") or "")
        if edge.get("topic_key") in context_leaves and edge.get("same_part_question_count", 0) > 0 and skill and skill not in seen and (resolver is None or is_training_target(skill, resolver, volume_id)):
            seen.add(skill)
            leaves.append(skill)
    return tuple(leaves)


def _apply_diagnosis_mastery(
    snapshot: dict[tuple[str, str], dict[str, Any]],
    diagnosis: Mapping[str, Any],
    *,
    resolver: CurrentKnowledgeResolver,
    target_keys: frozenset[str] = frozenset(),
) -> None:
    """Prefer mastery already shown on the diagnosis page over a second pass."""

    students = diagnosis.get("students")
    if not isinstance(students, list):
        return
    for profile in students:
        if not isinstance(profile, Mapping):
            continue
        student_id = str(profile.get("student_id") or "").strip()
        if not student_id:
            continue
        weak_points = profile.get("weak_points")
        if not isinstance(weak_points, list):
            continue
        for item in weak_points:
            if not isinstance(item, Mapping):
                continue
            if target_keys:
                raw_key = str(item.get("knowledge_key") or item.get("knowledge_point") or "").strip()
                node = resolver.node(raw_key)
                if node is not None and node.stable_key not in target_keys:
                    continue
            raw_value = item.get("mastery")
            if raw_value is None:
                continue
            try:
                value = float(raw_value)
                count = int(item.get("evidence_count") or 0)
            except (TypeError, ValueError):
                continue
            if count <= 0:
                continue
            raw_key = str(
                item.get("knowledge_key") or item.get("knowledge_point") or ""
            ).strip()
            if not raw_key:
                continue
            resolved = resolver.resolve(raw_key)
            keys = [match.stable_key for match in resolved]
            if not keys and raw_key.casefold().startswith(("kp_", "ki_", "sk_")):
                keys = [raw_key.casefold()]
            display = str(item.get("knowledge_point") or "").strip()
            for key in keys:
                if target_keys and key not in target_keys:
                    continue
                node = resolver.node(key)
                existing = snapshot.get((student_id, key), {})
                has_current = bool(existing) and existing.get("value") is not None
                frozen_current = item.get("parameter_version") == CURRENT_MASTERY_PARAMETERS.version
                snapshot[(student_id, key)] = {
                    **existing,
                    **({field: item.get(field) for field in (
                        "interval_low", "interval_high", "tier", "observation_count", "full_correct_count",
                        "recent_trend", "response_counts", "parameter_version", "logit_mean", "logit_sd", "difficulty_slope",
                        "reference_difficulty", "focus_priority", "reason",
                    )} if frozen_current and not has_current else {}),
                    "stable_key": key,
                    "display_name": (
                        node.display_name if node is not None else display or key
                    ),
                    "mode": "current",
                    "status": "available",
                    "value": existing["value"] if has_current else value,
                    "evidence_count": existing.get("evidence_count", count) if has_current else count,
                    "parameter_version": str(
                        existing.get("parameter_version") or item.get("parameter_version") or ""
                    ),
                    "source_question_refs": deepcopy(item.get("source_question_refs") or []),
                    "explanations": deepcopy(item.get("actionable_reasons") or []),
                    "actionable_reasons": deepcopy(item.get("actionable_reasons") or []),
                    "error_counts": deepcopy(item.get("error_counts") or {}),
                    "tag_context": deepcopy(item.get("tag_context") or {}),
                    "training_tasks": _training_tasks(item),
                }



def _request_token(value: object) -> str:
    token = str(value or "").strip().casefold()
    if len(token) != 32 or any(
        character not in "0123456789abcdef" for character in token
    ):
        raise ValueError("request_token must be 32 hexadecimal characters")
    return token


def _draft_id(value: object) -> str:
    draft_id = str(value or "").strip().casefold()
    if len(draft_id) != 64 or any(
        character not in "0123456789abcdef" for character in draft_id
    ):
        raise ValueError("draft_id must be a 64-character identifier")
    return draft_id


def _required_text(value: object, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} must not be blank")
    return text


def _hash_payload(value: object, *, _memo: dict | None = None) -> str:
    """Optional memo is only for read-only inputs within one grouping call."""
    stored = _memo.get(id(value)) if _memo is not None else None
    if stored is not None and stored[0] is value:
        return stored[1]
    fingerprint = canonical_hash(value)
    if _memo is not None:
        # Retention prevents an object's id from being reused during the call.
        _memo[id(value)] = (value, fingerprint)
    return fingerprint


__all__ = [
    "PersonalizedRecommendationConfig",
    "PersonalizedRecommendationError",
    "PersonalizedRecommendationModule",
    "RecommendationDraftNotFound",
    "RecommendationEditCommand",
    "RecommendationEditInvalid",
    "RecommendationRequestConflict",
    "RecommendationRevisionConflict",
    "RecommendationSourceChanged",
]
