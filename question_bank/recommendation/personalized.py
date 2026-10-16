from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from statistics import median
from typing import Any, Literal

from integration.data_generation import commit_generation, data_version_token
from integration.result_cache import ResultCache, cache_values as _cache_values
from question_bank.current_knowledge import (
    CurrentKnowledgeResolver,
    CurrentKnowledgeUnavailable,
)
from question_bank.database.schema import connect
from question_bank.services.exam_reference import reference_priority
from question_bank.mastery.current import (
    CURRENT_MASTERY_PARAMETERS,
    CurrentMasteryCalculator,
)
from question_bank.mastery.model import sigmoid, week_of
from question_bank.question_types import (
    is_training_target,
    is_type_key,
    target_kind_for_key,
    training_keys,
)
from question_bank.recommendation.recommendation_engine import normalize_question_text, text_similarity
from question_bank.recommendation.target_matching import (
    MATCH_LABELS,
    _question_evidence_metadata,
    match_target,
    part_facets,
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
# Read-only _source_snapshot results, keyed on the question-bank commit
# generation + release + effective read constraints; pickle bytes with single-flight.
_SOURCE_SNAPSHOT_CACHE = ResultCache(limit=8)
_MASTERY_SNAPSHOT_CACHE = ResultCache(limit=2)
# Only the broad, per-student matching pass is reusable across paper quotas.
# Retain at most one serialized frame; selected papers and cards stay fresh.
_GROUP_MATCHING_CACHE = ResultCache(limit=1, max_bytes=64 * 1024 * 1024)
Stage = Literal["direct", "prerequisite", "transfer"]
Action = Literal["lock", "unlock", "exclude", "replace"]
_PRACTICE_TAG_KINDS = ("method", "model", "thought", "ability", "special_type")


@dataclass(frozen=True, slots=True)
class _MatchingCacheValue:
    value: tuple
    _value_hash: int = field(init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_value_hash", hash(self.value))

    def __hash__(self) -> int:
        return self._value_hash

    def __reduce__(self):
        return type(self), (self.value,)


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

    def __post_init__(self) -> None:
        if self.paper_mode not in {"individual", "shared"}:
            raise ValueError("paper_mode is invalid")
        if self.training_intent not in {"remediation", "challenge"}:
            raise ValueError("training_intent is invalid")
        if self.purpose not in {"training", "handout"}:
            raise ValueError("purpose is invalid")
        for field, minimum in (("question_count", 1), ("max_questions_per_skill", 1),
                               ("max_written_questions", 0), ("recent_activity_count", 0),
                               ("max_unmeasured_questions", 0), ("max_consolidation_questions", 0)):
            value = getattr(self, field)
            if isinstance(value, bool) or int(value) != value or value < minimum:
                raise ValueError(f"{field} must be an integer >= {minimum}")
            object.__setattr__(self, field, int(value))
        if self.purpose == "training" and not 8 <= self.question_count <= 12:
            raise ValueError("question_count must be between 8 and 12")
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

    def to_dict(self) -> dict[str, Any]:
        return {
            **{key: value for key, value in asdict(self).items()
               if key not in {"expected_minutes", "difficulty_min", "training_intent", "group_source_version"}},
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
    chapter_keys = [item["knowledge_id"] for item in volume["chapters"] if int(item["order"]) <= int(chapter["order"])]
    keys = frozenset(str(node["id"]) for node in eligible_curriculum_knowledge_nodes(volume["id"])
                     if node["volume_id"] != volume["id"] or any(
                         node["id"] == key or node["id"].startswith(key + "_") for key in chapter_keys))
    volume_keys = _allowed_keys_for_volume(config.curriculum_volume_id)
    return _include_published_skills(keys if volume_keys is None else keys.intersection(volume_keys), resolver)


def resolve_practice_scope(config: PersonalizedRecommendationConfig, diagnosis: Mapping[str, Any],
                           resolver: CurrentKnowledgeResolver) -> PersonalizedRecommendationConfig:
    """An explicit scope is a focused exercise; otherwise cover learned chapters."""
    if config.scope_keys or config.group_scope_keys or config.target_keys or not config.curriculum_volume_id:
        return config
    evidence_keys = {str(p['knowledge_key']) for student in diagnosis.get('students', ())
        for p in student.get('weak_points', ()) if p.get('source_question_refs') or p.get('evidence_count', 0) > 0}
    evidence_keys.update(r.target_key for r in resolver.relations
                         if r.relation_type == 'parent' and r.source_key in evidence_keys)
    volume = curriculum_volume(volume_id=config.curriculum_volume_id)
    # Evidence can contain thousands of skill observations. Reduce to chapters
    # before constructing a request config; its target limit is for UI input.
    observed_chapters = tuple(c['knowledge_id'] for c in volume['chapters'] if any(
        k == c['knowledge_id'] or k.startswith(c['knowledge_id'] + '_') for k in evidence_keys))
    progress = _progress_chapter(replace(config, target_keys=observed_chapters), resolver)
    if progress is None or progress[0]['id'] != config.curriculum_volume_id:
        raise ValueError('请选择已学到的章节，再生成综合训练')
    volume, chapter = progress
    return replace(config, teaching_progress_chapter_id=chapter['id'],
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


def _question_scope_allowed(candidate: Mapping[str, Any], config: PersonalizedRecommendationConfig,
                            allowed_keys: frozenset[str] | None,
                            resolver: CurrentKnowledgeResolver | None = None) -> bool:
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
        if not direct_scope.issubset(selected):
            return False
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
        failed = [p for p in known if float(observed[str(p["evidence_point_id"])].get("achieved", 1)) < 1]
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


def _training_tasks(evidence: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Translate attributable losses into practice requirements, not new diagnoses."""
    references = [ref for ref in evidence.get("source_question_refs", []) if isinstance(ref, Mapping)]
    current = [ref for ref in references if ref.get("source_kind") == "current_exam"]
    tasks: dict[str, dict[str, Any]] = {}
    for ref in current or references:
        assessment = ref.get("assessment") or {}
        if (assessment.get("eligible") is False or assessment.get("granularity") not in {"part", "step"}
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
        failed = [p for p in points if float(observed[str(p["evidence_point_id"])].get("achieved", 1)) < 1]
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
    return any(_practice_part_fits(part, tasks)
               for part in candidate.get("practice_observations_by_key", {}).get(key, [])
               if not part_id or part.get("part_id") == part_id)


def _candidate_part_observable(candidate: Mapping[str, Any], part: Mapping[str, Any]) -> str:
    text = str(part.get("part_observable") or part.get("observable") or "")
    if len(candidate.get("target_facets", [])) == 1:
        text += "；" + str(candidate.get("solution_observable") or "")
    return text


_RESPONSE_MODE_RANK = {"exact_objective": 0, "short_answer_points": 1, "process_required": 2}


def _full_response_supported(part: Mapping[str, Any], tasks: Sequence[Mapping[str, Any]],
                             source_parts: Sequence[Mapping[str, Any]], *, solution: str = "") -> bool:
    """Full coverage needs a candidate mode at least as demanding as every
    known source mode; an unknown source mode never proves full coverage."""
    observed = str(part.get("part_observable") or part.get("observable") or "") + "；" + solution
    if not source_parts or not _practice_part_fits({**part, "part_observable": observed}, tasks):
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


def _loss_refs(target: Mapping[str, Any]) -> list[dict[str, Any]]:
    all_refs = [ref for ref in target.get("source_question_refs", []) if isinstance(ref, Mapping)]
    has_current = any(ref.get("source_kind") == "current_exam" for ref in all_refs)
    refs = [dict(ref) for ref in _effective_target_refs(target)
            if float(ref["score_awarded"]) < float(ref["full_score"])]
    current = [ref for ref in refs if ref.get("source_kind") == "current_exam"]
    return current if has_current else refs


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


def _difficulty_plan(ref: Mapping[str, Any], score_rate: object, cap: int,
                     target: Mapping[str, Any] | None = None,
                     profile: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """One skill history, including successes; an explainable range, not probability.

    Each distinct part response contributes once. Median demonstrated levels
    keep an isolated trap from lowering a repeatedly demonstrated skill.
    """
    def observations(refs):
        unique = {}
        for row in _effective_target_refs({"source_question_refs": refs}):
            assessment = row.get("assessment") or {}
            if assessment.get("eligible") is False or float(assessment.get("evidence_weight", 1)) < .999:
                continue
            if assessment.get("granularity") not in {None, "part", "step"}:
                continue
            full = float(row.get("full_score") or 0)
            difficulty = _difficulty(assessment.get("part_difficulty") or row.get("question_difficulty"))
            if full <= 0 or difficulty is None:
                continue
            identity = (row.get("activity_id") or row.get("session_id"), row.get("bank_question_id") or row.get("question_id"),
                        assessment.get("part_id"), row.get("observation_id"))
            # Repeated tag references are the same response. Distinct scored
            # steps within one part form one observation, not several attempts.
            piece = (assessment.get("granularity") or "part", assessment.get("step_id") or row.get("step_id") or "")
            unique.setdefault(identity, {}).setdefault(piece, set()).add((difficulty, min(full, max(0., float(row.get("score_awarded") or 0))), full))
        result = []
        for pieces in unique.values():
            whole = [values for (kind, _), values in pieces.items() if kind == "part"]
            values = [sorted(rows)[0] for rows in whole or list(pieces.values())]
            result.append((max(v[0] for v in values), sum(v[1] for v in values)/sum(v[2] for v in values)))
        return result
    rows = observations((target or {}).get("source_question_refs", []) or ([ref] if ref else []))
    own_count = len(rows)
    correct_count = sum(rate >= 1.0 for _, rate in rows)
    failed = [difficulty for difficulty, rate in rows if rate < 1.]
    logit_mean = (target or {}).get("logit_mean")
    slope = (target or {}).get("difficulty_slope")
    has_student_evidence = any((point.get("evidence_count") or 0) > 0
                               for point in (profile or {}).get("weak_points", []))
    model_based = (isinstance(logit_mean, (int, float)) and math.isfinite(logit_mean)
                   and isinstance(slope, (int, float)) and slope > 0 and has_student_evidence)
    basis = "同技能多次作答（含正确与失分）" if own_count > 1 else "同技能一次作答，证据较少"
    if not rows:
        key = str((target or {}).get("stable_key") or (target or {}).get("knowledge_key") or "")
        chapter = "_".join(key.split("_")[:6]) if key.startswith(("sk_bnu", "kp_bnu")) else ""
        related = [r for point in (profile or {}).get("weak_points", [])
                   if chapter and str(point.get("knowledge_key") or point.get("stable_key") or "").replace("sk_", "kp_", 1).startswith(chapter.replace("sk_", "kp_", 1)+'_')
                   for r in point.get("source_question_refs", [])]
        rows = observations(related)
        basis = "目标暂无直接证据，相关章节作答辅助" if rows else "目标暂无直接证据，整体表现辅助"
    confidence = ("repeated" if own_count > 1 else "sparse" if own_count
                  else "auxiliary" if rows or _rate(score_rate) is not None else "unknown")
    if model_based:
        scale = 1. - float(CURRENT_MASTERY_PARAMETERS.slip)
        reference = float(CURRENT_MASTERY_PARAMETERS.reference_difficulty)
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
        if maximum < 2.0 and not failed:
            minimum = starter = aim = consolidation = 1.
            maximum = min(float(cap), 2.)
            basis += "，预计最基础的题做对把握也不高，先安排最基础题"
        elif failed:
            failed_top = max(failed)
            upper = min(float(cap), failed_top + 1)
            low_top = min(upper, max(min(float(cap), 2.0), failed_top - 1))
            maximum = min(upper, max(low_top, maximum))
            aim = consolidation = min(maximum, max(1.0, aim, maximum - 1.5))
            starter = max(1.0, aim - 1.0)
            minimum = max(1.0, maximum - 3.0)
            basis += "，补弱难度围绕本人该技能失分题难度上下 1 级"
        else:
            minimum = min(float(cap), max(1., minimum))
            starter = min(float(cap), max(1., starter))
            aim = consolidation = min(float(cap), max(1., aim))
            maximum = min(float(cap), max(1., maximum))
            if minimum > cap - 1:
                minimum = max(1., cap - 1.)
                starter = aim = consolidation = maximum = float(cap)
                basis += "，已到出卷难度上限"
        return {"level": "foundation" if aim < 3 else "developing" if aim < 6 else "secure",
                "readiness": target.get("value", target.get("mastery")), "basis": basis,
                "evidence_count": own_count, "correct_count": correct_count, "confidence": confidence,
                "baseline_aim": aim, "model_based": True,
                "logit_mean": float(logit_mean), "difficulty_slope": float(slope),
                "minimum": minimum, "starter": starter,
                "consolidation": consolidation, "maximum": maximum, "aim": aim}
    if rows:
        levels = [d if rate >= .75 else max(1., d-1) if rate >= .4 else max(1., d*.5) for d, rate in rows]
        aim = median(levels)
        readiness = sum(rate for _, rate in rows) / len(rows)
    else:
        rate = _rate(score_rate)
        aim = 2. if rate is None else 2. + 3. * rate
        readiness = rate
        if rate is None:
            basis = "暂无难度作答依据，仅提供范围内基础新练习"
    aim = min(float(cap), max(1., aim))
    maximum = min(float(cap), aim + 1)
    return {"level": "foundation" if aim < 3 else "developing" if aim < 6 else "secure",
            "readiness": readiness, "basis": basis, "evidence_count": own_count, "correct_count": correct_count,
            "confidence": confidence,
            "baseline_aim": aim,
            "minimum": max(1., aim-2), "starter": max(1., aim-1),
            "consolidation": aim, "maximum": maximum, "aim": aim}


def _loss_difficulty(ref: Mapping[str, Any], score_rate: object, cap: int) -> float | None:
    plan = _difficulty_plan(ref, score_rate, cap)
    return float(plan["aim"]) if plan else None


def _loss_difficulty_fits(candidate: Mapping[str, Any], ref: Mapping[str, Any], cap: int,
                          score_rate: object = None) -> bool:
    plan = _difficulty_plan(ref, score_rate, cap)
    level = standard_difficulty.difficulty_level(candidate.get("difficulty"))
    return bool(plan and level is not None
                and plan["minimum"] <= level <= plan["maximum"])


def _direct_fit(candidate: Mapping[str, Any], key: str, ref: Mapping[str, Any]) -> bool:
    # Same-skill short exercises can practise a component without certifying
    # complete written reasoning. The response role remains explicit below.
    return key in candidate.get("stable_keys", [])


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
    observed = {str(cause.get("pattern") or "") for cause in ref.get("causes", [])
                if cause.get("pattern_status") not in {"rejected", "merged"}}
    predicted = {str(pattern.get("pattern") or "") for pattern in candidate.get("error_patterns", [])}
    cause_fit = len((observed - {""}) & predicted)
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
              ("stable_keys", "practice_tags", "question_type", "error_patterns", "difficulty_features")
              if field in candidate}
    fields["similarity_profile"] = {"tags": (candidate.get("similarity_profile") or {}).get("tags", [])}
    fields["practice_observations_by_key"] = {
        key: [{"response_mode": part.get("response_mode")} for part in parts]
        for key, parts in candidate.get("practice_observations_by_key", {}).items()}
    return _json(fields)


_MATCH_FACET_FIELDS = ("direct_keys", "skill_keys", "type_keys", "topic_keys",
                       "section_keys", "chapter_keys")


def _match_facets_input(parts: Sequence[Mapping[str, Any]]) -> tuple:
    return tuple((str(part.get("part_id") or ""),
                  *(tuple(part.get(field, ())) for field in _MATCH_FACET_FIELDS)) for part in parts)


@lru_cache(maxsize=8192)
def _stem_similarity(source_text: str, candidate_text: str) -> float:
    """Dice similarity of template grams over two printed stems (§3.5 相近题)."""
    if not source_text or not candidate_text:
        return 0.0
    # similar_question_ranker -> target_matching reaches this module, and
    # chapter_exam_profile imports the ranker back; top-level imports cycle.
    from question_bank.services.chapter_exam_profile import _template_grams
    from question_bank.services.similar_question_ranker import dice
    return dice(_template_grams(source_text), _template_grams(candidate_text))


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


def paper_similarity_allowed(candidate: Mapping[str, Any], selected: Sequence[Mapping[str, Any]]) -> bool:
    """Compare question content only; candidate folding must not apply paper quotas."""
    template = _practice_template(str(candidate.get("question_text") or ""))
    stem = _practice_stem_literal(str(candidate.get("question_text") or ""))
    solution = normalize_question_text(_practice_literal(str(candidate.get("solution_observable") or "")))
    for other in selected:
        if same_question(candidate, other):
            return False
        other_stem = _practice_stem_literal(str(other.get("question_text") or ""))
        other_solution = normalize_question_text(_practice_literal(str(other.get("solution_observable") or "")))
        # Reprints imported as separate records may carry different picture
        # encodings or skill tags; matching stem and worked solution still repeat.
        if (min(len(stem), len(other_stem)) >= 20 and min(len(solution), len(other_solution)) >= 20
                and min(len(stem), len(other_stem)) >= .9 * max(len(stem), len(other_stem))
                and min(len(solution), len(other_solution)) >= .8 * max(len(solution), len(other_solution))
                and text_similarity(stem, other_stem) >= .95
                and text_similarity(solution, other_solution) >= .9):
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


def _practice_reason_summary(entries: Sequence[Mapping[str, Any]]) -> str:
    """Explain only this student's evaluated matches, deduplicated by target."""
    by_key = {}
    for entry in sorted(entries, key=lambda e: (not _is_core(e), e.get("practice_purpose") != "remediation", e["key"])):
        by_key.setdefault(entry["key"] if _is_core(entry) else entry["matched_key"], entry)
    reasons = []
    for key, entry in by_key.items():
        name = str(entry["candidate"].get("stable_names", {}).get(key)
                   or entry.get("target", {}).get("display_name") or key).split("｜")[-1].removeprefix("技能·")
        plan = entry.get("target", {}).get("difficulty_plan", {})
        count, correct = plan.get("evidence_count", 0), plan.get("correct_count", 0)
        purpose = entry.get("practice_purpose")
        if purpose == "new":
            detail = "暂无直接作答证据，按适合难度安排，不认定为薄弱"
            label = "新练习"
            if entry.get("target", {}).get("diagnostic_check"):
                label = "诊断性新练习"
                detail = "旧综合题只有总分，未定位具体失分环节；用可独立判定的短题确认，不认定为已知薄弱点"
        else:
            label = "补弱" if purpose == "remediation" else "巩固"
            detail = (f"{count}次有效作答中{correct}次满分、{count-correct}次失分" if count else "已有作答依据，暂无可用的难度作答统计")
            stats = entry.get("target", {}).get("need_stats") or {}
            if purpose == "remediation" and stats.get("stable"):
                class_txt = (f"{stats['class_rate']:.0%}"
                             if stats.get("class_rate") is not None else "未知")
                class_label = "全班" if stats.get("class_baseline_scope") == "full_class" else "选中群体"
                detail = (f"稳定失分：考{stats['attempted']}错{stats['lost']}，"
                          f"本人 {stats['rate']:.0%}，{class_label} {class_txt}；" + detail)
            if count == 1:
                detail += "，证据较少"
            if purpose == "consolidation" and count >= 2 and correct == count:
                detail += "，已多次答对，降低巩固优先级"
            mastery = _rate(entry.get("target", {}).get("value", entry.get("target", {}).get("mastery")))
            if purpose == "remediation" and mastery is not None and plan.get("reference_difficulty") is None:
                detail += f"；当前掌握度{mastery:.0%}，掌握度提高后降低补弱优先级"
            if plan.get("reference_difficulty") is not None:
                detail += "；" + plan["basis"]
                if plan.get("reference_class_rate") is not None:
                    class_label = "全班" if plan.get("class_baseline_scope") == "full_class" else "选中群体"
                    detail += f"；{class_label}在参照题上的加权得分率 {plan['reference_class_rate']:.0%}"
        if plan.get("logit_mean") is not None and plan.get("difficulty_slope"):
            candidate_difficulty = standard_difficulty.difficulty_level(entry["candidate"]["difficulty"])
            if candidate_difficulty is not None:
                scale = 1. - float(CURRENT_MASTERY_PARAMETERS.slip)
                reference = float(CURRENT_MASTERY_PARAMETERS.reference_difficulty)
                chance = scale * sigmoid(float(plan["logit_mean"]) - float(plan["difficulty_slope"])
                                         * (float(candidate_difficulty) - reference))
                detail += f"；按掌握度估计本题做对可能性约{round(100 * chance)}%"
        if purpose == "remediation":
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
        if ref.get("source_kind") == "training":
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


def _type_need_priority(stats: Mapping[str, Any]) -> float:
    """Stable loss first, then signed class gap, with points lost breaking ties."""
    return ((3.0 if stats.get("stable") else 0.0) + 1.0
            + float(stats.get("gap") or 0.0)
            + min(float(stats.get("points_lost") or 0.0) * 1e-6, 1e-4))


def _type_reference_loss(losses, stats):
    preferred = tuple(stats.get("reference_exam_key") or ())
    return next((ref for ref in losses if _exam_ref_key(ref) == preferred),
                losses[0] if losses else None)


def _type_reference_plan(ref, target, cap, radius):
    difficulty = _difficulty(ref.get("question_difficulty") or
                             (ref.get("assessment") or {}).get("part_difficulty")) if ref else None
    if difficulty is None:
        return None
    stats = target.get("need_stats") or {}
    basis = f"围绕本人失分参照题难度 {difficulty:g} 级，上下 {radius} 级"
    if radius == 2:
        basis += "；上下 1 级内可入卷候选不足时补充"
    return {"level": "foundation" if difficulty < 3 else "developing" if difficulty < 6 else "secure",
            "readiness": target.get("value", target.get("mastery")),
            "basis": basis, "evidence_count": stats.get("attempted", len(_effective_target_refs(target))),
            "correct_count": stats.get("attempted", 0) - stats.get("lost", 0),
            "confidence": "repeated" if stats.get("attempted", 0) > 1 else "sparse",
            "model_based": False, "reference_difficulty": difficulty,
            "reference_class_rate": stats.get("reference_class_rate"), "reference_radius": radius,
            "class_baseline_scope": stats.get("class_baseline_scope", "selected_group"),
            "minimum": max(1.0, difficulty - radius), "maximum": min(float(cap), difficulty + radius),
            "starter": max(1.0, difficulty - 1), "consolidation": difficulty,
            "baseline_aim": difficulty, "aim": difficulty}


def _entry_fit_rank(entry):
    if entry.get("reference_stem_similarity") is not None:
        return (entry.get("reference_radius", 1), -entry["reference_stem_similarity"], entry["distance"])
    return (0, entry["distance"], -entry["preference"])


def _match_layer_band(entry):
    radius = entry.get("reference_radius")
    if radius is not None:
        return entry.get("match_level", 4), radius
    if entry.get("target", {}).get("target_kind") == "knowledge":
        return entry.get("match_level", 4), 0
    return None


def _prefer_type_candidate_layers(groups):
    """Open a later target layer only when earlier candidates cannot enter."""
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
        return [group for group in groups if not later(group)]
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
            for need in _task_need_ids(entry, memo):
                priorities[need] = max(priorities.get(need, 0.), priority)
    return priorities


def _refresh_supplement_warnings(draft: dict[str, Any], config: PersonalizedRecommendationConfig) -> None:
    for student in draft["students"]:
        items = student["items"]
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
                  else (0, median(e["distance"] for e in group), -max(e["preference"] for e in group)),
                  group[0]["candidate"]["question_id"])
        if rank_memo is not None:
            rank_memo[id(group)] = static
    beneficiaries, practice_needs, no_core, repeated, match_level, fit, qid = static
    return (-len(beneficiaries - members), -sum(priorities.get(n, .5) for n in needs - covered),
            -len(needs - covered), no_core, repeated, -len(practice_needs - practiced),
            match_level, *fit, *reference_priority(group[0]["candidate"]), qid)


def _choose_practice_entries(entries: Sequence[dict[str, Any]], question_count: int,
                             config: PersonalizedRecommendationConfig | None = None, *,
                             selection_audit: list[dict[str, Any]] | None = None,
                             pair_memo: dict | None = None) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    pair_memo = {} if pair_memo is None else pair_memo
    rank_memo = {}
    groups = {}
    for entry in entries:
        groups.setdefault(entry["candidate"].get("duplicate_identity") or entry["candidate"]["question_id"], []).append(entry)
    personal_remediation = bool(config and config.remediation_only and config.paper_mode == "individual")
    consolidation_groups = {qid: group for qid, group in groups.items()
        if personal_remediation and config.max_consolidation_questions and config.purpose == 'handout'
        and any(_is_core(e) and e.get('practice_purpose') == 'consolidation' for e in group)
        and not any(_is_core(e) and e.get('practice_purpose') == 'remediation' for e in group)}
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
        usable = _prefer_type_candidate_layers(usable)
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
        selected = _improve_personal_selection(all_groups, selected, question_count, config, selection_audit, task_memo, pair_memo)
        practiced = {e.get("matched_key", e["key"]) for _, group in selected for e in group}
        added = 0
        while added < config.max_unmeasured_questions and len(selected) < question_count:
            printed = [entry["candidate"] for entry, _ in selected]
            quota_state = _paper_quota_state(printed, pair_memo)
            choices = [group for group in unmeasured_groups.values() if group
                       and any(e["key"] not in practiced for e in group)
                       and _paper_diversity_allowed(group[0]["candidate"], printed, config, pair_memo=pair_memo, quota_state=quota_state)]
            if not choices:
                break
            primer = added == 0 and min(config.max_unmeasured_questions, question_count - len(selected)) >= 2
            def new_rank(group):
                candidate = group[0]["candidate"]
                skills = set(_candidate_training_keys(candidate))
                new_keys = {e["key"] for e in group} - practiced
                novel_fraction = len(new_keys & skills) / len(skills) if skills else 1.
                distance = median(abs(float(candidate["difficulty"]) - float(
                    e.get("target", {}).get("difficulty_plan", {}).get("starter" if primer else "aim",
                        float(candidate["difficulty"]) - e["distance"]))) for e in group)
                return (not any(e.get("target", {}).get("diagnostic_check") for e in group),
                    -novel_fraction, -len(new_keys), _pattern_count(candidate, printed, pair_memo=pair_memo),
                    min(e.get("match_level", 4) for e in group), distance,
                    -max(e["preference"] for e in group), candidate["question_id"])
            group = min(choices, key=new_rank)
            best = min(group, key=lambda e: (e["distance"], -e["preference"], e["key"]))
            selected.append((best, group))
            practiced.update(e["key"] for e in group)
            unmeasured_groups.pop(best["candidate"].get("duplicate_identity") or best["candidate"]["question_id"])
            added += 1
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
                return (repeated_consolidation_only(group), -len(skills - practiced),
                    _pattern_count(group[0]['candidate'], printed, pair_memo=pair_memo), min(e.get('match_level', 4) for e in group),
                    median(e['distance'] for e in group), -max(e['preference'] for e in group), group[0]['candidate']['question_id'])
            group = min(choices, key=consolidation_rank)
            best = min((e for e in group if _is_core(e) and e.get('practice_purpose') == 'consolidation'),
                       key=lambda e: (e['distance'], -e['preference'], e['key']))
            selected.append((best, group))
            practiced.update(e.get('matched_key', e['key']) for e in group)
            consolidation_groups.pop(best['candidate'].get('duplicate_identity') or best['candidate']['question_id'])
            added += 1
    return selected


def _improve_personal_selection(groups, selected, question_count, config, audit, task_memo=None, pair_memo=None):
    """Bounded one/two-question exchanges; every move retains whole-paper rules."""
    task_memo = {} if task_memo is None else task_memo
    coverage = {qid: set().union(*(_task_need_ids(e, task_memo) for e in group
                      if _is_core(e) and e.get("practice_purpose") == "remediation"))
                for qid, group in groups.items()}
    full = {qid: set().union(*(_task_need_ids(e, task_memo) for e in group
                  if _is_core(e) and e.get("practice_purpose") == "remediation"
                  and e.get("practice_role") == "full_response"))
            for qid, group in groups.items()}
    priorities = _task_priorities(groups, task_memo)
    def identity(entry):
        return entry["candidate"].get("duplicate_identity") or entry["candidate"]["question_id"]
    def covered(paper, values):
        return set().union(*(values[identity(e)] for e, _ in paper)) if paper else set()
    @lru_cache(maxsize=8192)
    def quality_value(needs, complete):
        return (round(sum(priorities[n] for n in needs), 12),
                round(sum(priorities[n] for n in complete), 12), len(needs), len(complete))
    def quality(needs, complete):
        # Keep set iteration order because floating-point sums depend on it.
        return quality_value(tuple(needs), tuple(complete))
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
            layer_choices["preferred"] = {id(other) for other in _prefer_type_candidate_layers(usable)}
        return id(groups[qid]) in layer_choices["preferred"]
    representatives = {qid: min(group, key=lambda e: (not _is_core(e),
        e.get("practice_purpose") != "remediation", *_entry_fit_rank(e), e["student_id"], e["key"]))
        for qid, group in groups.items()}
    fit_ranks = {qid: _entry_fit_rank(entry) for qid, entry in representatives.items()}
    joint_checks = 0
    while True:
        current = covered(selected, coverage)
        current_full = covered(selected, full)
        current_quality = quality(current, current_full)
        current_section_excess = section_excess(selected)
        selected_ids = {identity(e) for e, _ in selected}
        best = None
        positions = list(range(len(selected))) + ([-1] if len(selected) < question_count else [])
        for position in positions:
            remaining = [value for i, value in enumerate(selected) if i != position]
            kept = covered(remaining, coverage)
            kept_full = covered(remaining, full)
            printed = [e["candidate"] for e, _ in remaining]
            quota_state = _paper_quota_state(printed, pair_memo) if pair_memo is not None else None
            layer_choices = {}
            section_counts, remediation_count = _remediation_section_counts(remaining)
            for qid, group in groups.items():
                if qid in selected_ids:
                    continue
                new_quality = quality(kept | coverage[qid], kept_full | full[qid])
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
                printed = [e["candidate"] for e, _ in remaining]
                quota_state = _paper_quota_state(printed, pair_memo) if pair_memo is not None else None
                layer_choices, extended_papers = {}, {}
                section_counts, remediation_count = _remediation_section_counts(remaining)
                for left, right in combinations(choices, 2):
                    if joint_checks >= 8000:
                        break
                    joint_checks += 1
                    new_quality = quality(kept | coverage[left] | coverage[right], kept_full | full[left] | full[right])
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
        _selection_only: bool = False, diagnosis_identity: object = None,
    ) -> dict[str, Any]:
        """Read-only preview using the same source and eligibility rules as drafts."""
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
        # Request-wide converted values; seeded here so the group-matching
        # signature reuses this diagnosis conversion instead of walking again.
        value_memo: dict = {}
        mastery = (self._mastery_snapshot(normalized, diagnosis_identity=diagnosis_identity)
                   if diagnosis_identity is not None else
                   self._mastery_snapshot(normalized, _value_memo=value_memo))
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
        # Cached input values retain their objects only within this request.
        evaluation_memo: dict = {"group_input_values": {},
                                 "cache_values_memo": value_memo}
        # Read question bodies whenever any member need could be served; a
        # coarse-only diagnosis needs no question pool.
        if need_sids or member_ids:
            candidates, relations, _ = self._source_snapshot(
                excluded_question_ids=excluded, knowledge_keys=leaves, candidate_config=config,
            )
            recent = self._recent_question_ids(tuple(str(student["student_id"]) for student in students), diagnosis=normalized, graded_activities=graded_activities, recent_activity_count=config.recent_activity_count, purpose=config.purpose)
        pools: dict[str, list[dict[str, Any]]] = {}
        if need_sids and not _selection_only:
            need_set = set(need_sids)
            pools = self._group_matching_pools(
                # Type priorities compare against the whole selected class,
                # including classmates who have no remediation need here.
                diagnosis=(normalized if typed_scope else
                           {**normalized, "students": [profile for profile in normalized["students"]
                                                       if str(profile["student_id"]) in need_set]}),
                config=replace(config, paper_mode="individual",
                               target_keys=tuple(sorted({key for sid in need_sids for key in needs[sid]}))),
                candidates=candidates, mastery=mastery, source_metadata=metadata,
                recent={sid: recent.get(sid, set()) for sid in need_sids},
                excluded=excluded, evaluation_memo=evaluation_memo)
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

    def _group_matching_pools(
        self, *, diagnosis: Mapping[str, Any], config: PersonalizedRecommendationConfig,
        candidates: Sequence[dict[str, Any]],
        mastery: Mapping[tuple[str, str], Mapping[str, Any]],
        source_metadata: Mapping[int, Mapping[str, Any]],
        recent: Mapping[str, set[int]], excluded: set[int], evaluation_memo: dict,
    ) -> dict[str, list[dict[str, Any]]]:
        """Reuse initial matching, never quota-sensitive selection or warnings."""
        constraints = asdict(config)
        for field in ("question_count", "max_questions_per_skill", "max_written_questions"):
            constraints.pop(field)
        # Metadata does not contain every live evidence-point link. The bank
        # generation and knowledge release also guard those lookup inputs.
        methods = (self.evaluate_candidates, self._candidate_entries)
        source_identity = (
            str(self.db_path.resolve()), str(self.data_root.resolve()),
            self.current_knowledge.release_id,
            data_version_token(
                self.db_path, "materials", "training_records", "training_ops"
            ) or commit_generation(self.db_path),
            tuple(id(getattr(method, "__func__", method)) for method in methods),
        )
        # Compare values, not pickle's object-alias layout: a snapshot restored
        # from its own cache must match an equal freshly constructed snapshot.
        # Convert each large input once per request: the memo keeps the
        # converted value of each top-level object, so a diagnosis that was
        # already converted for the mastery snapshot is not walked again.
        # tuple(per-part conversion) is value-identical to converting the
        # whole tuple (a tuple converts to the tuple of converted children).
        value_memo = evaluation_memo.setdefault("cache_values_memo", {})
        signature = tuple(
            _cache_values(part, _memo=value_memo)
            for part in (
                source_identity, diagnosis, constraints, candidates,
                [(owner, key, value) for (owner, key), value in sorted(mastery.items())],
                source_metadata,
                {sid: sorted(ids) for sid, ids in recent.items()},
                sorted(excluded),
            )
        )
        # The signature already contains each complete profile value. Borrow
        # those values only for this immutable grouping request, so matching
        # and cards do not traverse the same student again.
        profile_values = dict(signature[1])["students"]
        input_values = evaluation_memo.setdefault("group_input_values", {})
        for profile, value in zip(diagnosis["students"], profile_values, strict=True):
            input_values[id(profile)] = (profile, value)

        def compute():
            # The owner also needs its request-local values for cards;
            # only pools and target records enter the cross-request cache.
            memo = evaluation_memo
            memo.setdefault("group_input_values", {})
            result = self.evaluate_candidates(
                diagnosis=diagnosis, config=config, candidates=candidates, mastery=mastery,
                source_metadata=source_metadata, recent=recent, excluded=excluded,
                evaluation_memo=memo, _borrow_inputs=True,
            )
            return result["pools"], memo["target_evaluations"]

        pools, records = _GROUP_MATCHING_CACHE.get_or_compute(_MatchingCacheValue(signature), compute)
        # Pickle hits are independent objects. Restore this request's candidate
        # identities for pair selection and its target-record keys for cards.
        by_id = {candidate["question_id"]: candidate for candidate in candidates}
        for entries in pools.values():
            for entry in entries:
                entry["candidate"] = by_id[entry["candidate"]["question_id"]]
        target_cache = evaluation_memo.setdefault("target_evaluations", {})
        if target_cache is records:
            # A cache miss returns the owner's original memo. Candidate
            # filtering can change its identity keys, so rebuild into a new
            # mapping instead of extending the mapping being iterated.
            target_cache = {}
            evaluation_memo["target_evaluations"] = target_cache
        for key, record in records.items():
            for entry in record["entries"].values():
                entry["candidate"] = by_id[entry["candidate"]["question_id"]]
            target_cache[(id(candidates), id(source_metadata), *key[2:])] = record
        return pools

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
        request = {
            "diagnosis": normalized_diagnosis,
            "config": config.to_dict(),
        }
        if assembly_snapshot is not None:
            request['assembly_snapshot'] = dict(assembly_snapshot)
        if graded_activities is not None:
            request["graded_activities"] = graded_activities
        existing = self._by_request_token(token)
        if existing is not None:
            saved = existing.pop("_request")
            # Compare the saved request directly. Local generation has no
            # independent fingerprint or legacy hash variants.
            if any(saved.get(key) != value for key, value in request.items()):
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
        snapshot_generation = commit_generation(self.db_path)
        candidate_scope = self._candidate_scope(normalized_diagnosis, config)
        snapshot = self._source_snapshot(
            question_ids=assembly_snapshot['question_ids'] if assembly_snapshot is not None else (),
            excluded_question_ids=excluded,
            knowledge_keys=candidate_scope,
            candidate_config=config,
        )
        candidates, relations, _ = snapshot
        mastery = self._mastery_snapshot(normalized_diagnosis)
        recent = self._recent_question_ids(
            tuple(
                str(item["student_id"])
                for item in normalized_diagnosis["students"]
            ), diagnosis=normalized_diagnosis, graded_activities=graded_activities, recent_activity_count=config.recent_activity_count, purpose=config.purpose,
            completed_paper_instance_id=completed_paper_instance_id,
        )
        request["recent_question_ids"] = {sid: sorted(ids) for sid, ids in recent.items()}
        if assembly_snapshot is not None:
            self.validate_paper_questions(assembly_snapshot['question_ids'], request['config'])
            if any(q in ids for ids in recent.values() for q in assembly_snapshot['question_ids']):
                raise ValueError('班级卷含近期原题，请调整题目或近期排除次数。')
            draft = self._build_fixed_class_draft(normalized_diagnosis, config, candidates, assembly_snapshot)
        else:
            draft = self._build_draft(
                diagnosis=normalized_diagnosis, config=config, candidates=candidates,
                relations=relations, mastery=mastery, recent=recent, excluded_question_ids=excluded,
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
        # g0 is the generation the snapshot key was computed under; any
        # foreign commit before or during the draft write invalidates it.
        g0 = commit_generation(self.db_path)
        with connect(self.db_path) as write_connection:
            data_version_before = write_connection.execute(
                "PRAGMA data_version"
            ).fetchone()[0]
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
                if any(saved.get(key) != value for key, value in request.items() if key != "recent_question_ids"):
                    raise RecommendationRequestConflict(
                        "recommendation request token was reused"
                    )
                return load_stored_json(row["draft_json"])
            write_connection.execute(
                """
                INSERT INTO personalized_recommendation_drafts (
                    draft_id, request_token, input_fingerprint,
                    result_version, engine_version, source_version,
                    request_json, assembly_revision, assembly_class_ids,
                    status, revision, created_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', 1, ?)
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
            data_version_after = write_connection.execute(
                "PRAGMA data_version"
            ).fetchone()[0]
        g1 = commit_generation(self.db_path)
        # Re-store the snapshot under the new generation only when this call's
        # own commit is the only change: the snapshot key was built at g0,
        # no other writer touched the file during the transaction (our own
        # commit does not change this connection's data_version), and the
        # generation advanced by exactly one.
        if (
            snapshot_generation == g0
            and data_version_before == data_version_after
            and g1 == g0 + 1
        ):
            _SOURCE_SNAPSHOT_CACHE.put(
                self._source_snapshot_cache_key(
                    question_ids=assembly_snapshot['question_ids'] if assembly_snapshot is not None else (),
                    excluded_question_ids=excluded,
                    knowledge_keys=candidate_scope,
                    candidate_config=config,
                ),
                snapshot,
            )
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
        clean_id = _draft_id(draft_id)
        with connect(self.db_path) as connection:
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
            source_row = connection.execute(
                """
                SELECT request_json
                FROM personalized_recommendation_drafts
                WHERE draft_id = ?
                """,
                (clean_id,),
            ).fetchone()
        if source_row is None:
            raise RecommendationDraftNotFound(clean_id)
        source_request = load_stored_json(source_row["request_json"])
        if (
            source_request.get("config", {}).get("paper_mode") == "shared"
        ):
            raise RecommendationEditInvalid(
                "shared paper questions cannot be edited per student"
            )
        source_candidates, _source = (
            self._current_source_for_request(
                source_request,
                draft_id=clean_id,
            )
        )
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT d.*, r.draft_json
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
            request = load_stored_json(row["request_json"])
            draft = load_stored_json(row["draft_json"])
            before, after = self._apply_edit(
                draft,
                draft_id=clean_id,
                request=request,
                command=command,
                candidates=source_candidates,
            )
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
            cursor = connection.execute(
                """
                UPDATE personalized_recommendation_drafts
                SET result_version = ?,
                    revision = ?,
                    updated_at = datetime('now','localtime')
                WHERE draft_id = ? AND revision = ?
                """,
                (
                    clean_id,
                    next_revision,
                    clean_id,
                    current_revision,
                ),
            )
            if cursor.rowcount != 1:
                raise RecommendationRevisionConflict(
                    command.expected_revision,
                    current_revision + 1,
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

    def _current_source_for_request(
        self,
        request: Mapping[str, Any],
        *,
        draft_id: str | None = None,
    ) -> tuple[tuple[dict[str, Any], ...], str]:
        diagnosis = request["diagnosis"]
        config = request["config"]
        student_ids = tuple(
            str(item["student_id"])
            for item in diagnosis["students"]
        )
        excluded = set()
        candidate_config = PersonalizedRecommendationConfig(**_config_constructor(config))
        candidates, _relations, _ = self._source_snapshot(
            question_ids=request.get('assembly_snapshot', {}).get('question_ids', ()),
            excluded_question_ids=excluded,
            knowledge_keys=self._candidate_scope(diagnosis, candidate_config),
            candidate_config=candidate_config,
        )
        return candidates, ""

    def _source_practice_metadata(self, diagnosis: Mapping[str, Any]) -> dict[int, dict[str, Any]]:
        """Keep frozen exam sources; current-bank reads only support compatibility inputs."""
        result: dict[int, dict[str, Any]] = {}
        ids: set[int] = set()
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
                    elif not (ref.get("source_kind") in {"current_exam", "historical_exam"}
                              and (ref.get("assessment") or {}).get("evidence_version_id")):
                        ids.add(qid)
        ordered_ids = sorted(ids)
        if not ordered_ids:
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
                result[qid] = {**result.get(qid, {}), "question_difficulty": _difficulty(row["difficulty"]), "direct_keys": keys,
                               "topic_keys": topic_keys(values.get("knowledge_point", []), self.current_knowledge, facets_index),
                               "question_type": str(row["question_type"] or ""),
                               "practice_tags": values,
                               "question_text": str(row["question_text"] or ""),
                               "secondary_type_keys": sorted(k for k in values.get("secondary_type", ()) if is_type_key(k)),
                               "difficulty_features": _active_difficulty_features([f for f in features if f["question_id"] == qid]),
                               "parts": source_parts,
                               "evidence_version_id": source_version_id}
        # Frozen exam sources keep their frozen links, but the bank question's
        # stem and secondary types are whole-question properties used by
        # type-mode matching and anchored similarity (§3.5).
        missing = sorted(qid for qid, item in result.items() if "question_text" not in item)
        for start in range(0, len(missing), 64):
            batch = missing[start:start + 64]
            marks = ",".join("?" for _ in batch)
            with connect(self.db_path) as conn:
                texts = conn.execute(f"SELECT id, question_text FROM questions WHERE id IN ({marks}) AND is_deleted=0", batch).fetchall()
                tags = conn.execute(f"SELECT question_id, tag_value FROM question_tags WHERE tag_type='secondary_type' AND question_id IN ({marks})", batch).fetchall()
            secondary: dict[int, list[str]] = {}
            for tag in tags:
                value = str(tag["tag_value"])
                if is_type_key(value):
                    secondary.setdefault(int(tag["question_id"]), []).append(value)
            for row in texts:
                qid = int(row["id"])
                result[qid]["question_text"] = str(row["question_text"] or "")
                result[qid]["secondary_type_keys"] = sorted(secondary.get(qid, []))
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
        source = metadata.get(int(ref.get("bank_question_id") or 0), {})
        assessment = ref.get("assessment") or {}
        frozen = source.get("exam_sources", {}).get(str(ref.get("session_id") or ""), {}).get(str(ref.get("question_id") or ""))
        if frozen is not None or (ref.get("source_kind") in {"current_exam", "historical_exam"}
                                 and assessment.get("evidence_version_id")):
            # The same bank question and part id may recur in several exams.
            # Their frozen links and point meanings must never share the live
            # bank-part cache or be overwritten by today's source metadata.
            aligned = bool(frozen and assessment.get("evidence_version_id")
                and str(frozen.get("evidence_version_id")) == str(assessment["evidence_version_id"])
                and str(frozen.get("evidence_part_id") or "") == str(assessment.get("evidence_part_id") or assessment.get("part_id") or "")
                and str(frozen.get("bank_question_id")) == str(ref.get("bank_question_id")))
            enriched = deepcopy(ref) if copy_fields else dict(ref)
            enriched.update({key: clone(frozen[key]) if aligned and key in frozen else default
                for key, default in (("direct_keys", []), ("target_facets", []),
                    ("practice_observations_by_key", {}), ("direct_fine_terms", []))})
            enriched["task_evidence_version_matches"] = aligned
            enriched["source_alignment_reason"] = ("frozen_exam_source" if aligned else
                "frozen_source_missing" if frozen is None else "frozen_source_mismatch")
            enriched["question_text"] = source.get("question_text")
            enriched["secondary_type_keys"] = clone(source.get("secondary_type_keys") or [])
            if aligned and any(is_type_key(key) for key in (
                *(ref.get("direct_keys") or ()), *(enriched.get("direct_keys") or ()),
                *(source.get("direct_keys") or ()))) and enriched.get("question_difficulty") is None:
                enriched["question_difficulty"] = source.get("question_difficulty")
            return enriched
        enriched = {**(deepcopy(ref) if copy_fields else ref), **{key: clone(source[key]) for key in
                    ("question_difficulty", "direct_keys", "practice_tags", "question_type", "difficulty_features",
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
        preference_cache: dict | None = None,
        fixed_candidate_inputs: dict | None = None,
        _input_values: dict | None = None,
        _borrow_inputs: bool = False,
        direct_only: bool = False,
        core_only: bool = False,
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Shared per-student evaluation for draft, group, teacher shortlist and edit."""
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
        supplement_scope = {key for key in scope if is_training_target(key, self.current_knowledge, config.curriculum_volume_id)}
        ordered_supplement_scope = tuple(sorted(supplement_scope))
        index = target_index(self.current_knowledge)
        links = source_links if source_links is not None else self._links_for_metadata(metadata)
        auxiliary_plans = {}
        matched_ids, suitable_ids = set(), set()
        eligible_ids = frozenset(candidate["question_id"] for candidate in eligible)
        profile_values = (
            _MatchingCacheValue(_cache_values(profile, _memo=_input_values))
            if target_evaluation_cache is not None else None
        )
        for target in targets:
            key = str(target.get("stable_key") or target.get("knowledge_key"))
            target_kind = target_kind_for_key(key, self.current_knowledge, config.curriculum_volume_id)
            layered_target = target_kind in {"type", "knowledge"}
            cache_key = ((id(candidates), id(metadata), profile_values, _cache_values(target, _memo=_input_values),
                          config.difficulty_max, tuple(supplement_keys), direct_only, core_only)
                         if target_evaluation_cache is not None else None)
            cached = target_evaluation_cache.get(cache_key) if target_evaluation_cache is not None else None
            if cached is not None and eligible_ids <= cached["eligible_ids"]:
                # Shared mode removes the members' recent-original union. Keep
                # the original candidate order and recalculate warning counts.
                entries.extend(dict(cached["entries"][candidate["question_id"]]) for candidate in eligible
                               if candidate["question_id"] in cached["entries"])
                matched_ids.update(cached["matched_ids"] & eligible_ids)
                suitable_ids.update(cached["suitable_ids"] & eligible_ids)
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
            losses = _loss_refs(enriched)
            ref = (losses or refs or [{}])[0]
            valid_refs = _effective_target_refs(enriched)
            purpose = "remediation" if losses else "consolidation" if valid_refs else "new"
            diagnostic = not valid_refs and _coarse_loss(enriched)
            enriched["diagnostic_check"] = diagnostic
            type_reference = (_type_reference_loss(losses, enriched.get("need_stats") or {})
                              if is_type_key(key) and losses else None)
            if type_reference is not None:
                reference_plans = {radius: _type_reference_plan(type_reference, enriched, config.difficulty_max, radius)
                                   for radius in (1, 2)}
                plan = reference_plans[2]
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
            tasks = _training_tasks(task_target)
            loss_parts = [(r, _loss_practice_parts(r, key)) for r in (anchor_refs if type_reference else losses)]
            source_practice_parts = [part for _, parts in loss_parts for part in parts]
            task_level = _task_evidence_level(source_practice_parts)
            preference_refs = [(r, _training_tasks({"stable_key": key, "source_question_refs": [r]}))
                               for r in anchor_refs]
            preference_inputs = [
                (r, tasks, _json({
                    "direct_keys": r.get("direct_keys"), "practice_tags": r.get("practice_tags"),
                    "question_type": r.get("question_type"), "difficulty_features": r.get("difficulty_features", []),
                    "causes": [{"pattern": cause.get("pattern"), "pattern_status": cause.get("pattern_status")}
                               for cause in r.get("causes", [])],
                    }) if preference_cache is not None else None,
                 _json([{"code": task["code"], "response_modes": task.get("response_modes")}
                        for task in tasks]) if preference_cache is not None else None)
                for r, tasks in preference_refs]

            def preference(candidate):
                if type_reference is not None:
                    return _stem_similarity(str(type_reference.get("question_text") or ""),
                                            str(candidate.get("question_text") or ""))
                scores = []
                for ref, tasks, signature, task_signature in preference_inputs:
                    similarity = (_stem_similarity(str(ref.get("question_text") or ""),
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
            if not sources and key in index and not any(r.get("assessment", {}).get("evidence_version_id") for r in refs):
                anchor = index[key]
                sources = [{"direct_keys": [key], "skill_keys": [key] if key.startswith("sk_") else [],
                            "type_keys": [key] if is_type_key(key) else [],
                            "topic_keys": [key] if anchor["kind"] == "topic" else [],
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
                               "target_kind": target_kind}
            if type_reference is not None:
                selected_target["source_question_refs"] = [type_reference, *(r for r in refs if r is not type_reference)]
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
            frozen_source = any(r.get("assessment", {}).get("evidence_version_id") for r in refs)
            def fixed_relationships():
                for candidate in eligible:
                    similarity = (max((_stem_similarity(text, str(candidate.get("question_text") or ""))
                                       for text in source_texts), default=0.) if layered_target else 0.)
                    if direct_only and key not in candidate["stable_keys"]:
                        continue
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
                            match = (min(direct_matches or matches, key=lambda m: (m["match_level"], m["candidate_part_id"]))
                                     if matches else None)
                            if match_rows is not None:
                                match_rows[row_key] = direct, match
                        if match is None:
                            continue
                    else:
                        direct = key in candidate["stable_keys"] and not frozen_source
                        if not direct and not supplement_scope.intersection(candidate["stable_keys"]):
                            continue
                        match = {"match_level": (1 if layered_target else 2) if direct else 4,
                                 "match_label": ("同知识点" if target_kind == "knowledge" else "同题型" if target_kind == "type" else "同技能练习") if direct else MATCH_LABELS[4]}
                        if direct and type_reference is not None:
                            match.update(match_level=1, match_label="同题型")
                    yield candidate, direct, match, similarity
            # Reuse only the grouping call's borrowed, fixed inputs.
            if target_match_cache is None or not _borrow_inputs:
                fixed_rows = fixed_relationships()
            else:
                candidate_row_key = ("candidate_rows", id(candidates), source_match_key,
                                     frozen_source, ordered_supplement_scope,
                                     type_reference is not None, direct_only)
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
                if diagnostic:
                    # A whole multipart total does not authorise targeted
                    # remediation. Only an independent short result can probe it.
                    parts = candidate.get("practice_observations_by_key", {}).get(key, ())
                    if (not direct or len(candidate.get("target_facets", ())) != 1
                            or candidate.get("criterion_point_count") != 1 or _is_written_question(candidate)
                            or not any(p.get("response_mode") in {"exact_objective", "short_answer_points"} for p in parts)):
                        continue
                if direct:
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
                    radius = 1 if abs(candidate["difficulty"] - plan["aim"]) <= 1 else 2
                    candidate_plan = reference_plans[radius]
                if not direct:
                    if matched_key not in auxiliary_plans:
                        point = next((p for p in profile.get("weak_points", []) if p.get("knowledge_key") == matched_key), {})
                        auxiliary_plans[matched_key] = _difficulty_plan({}, profile.get("score_rate"), config.difficulty_max,
                            {**point, "stable_key": matched_key, "source_question_refs": [self._enrich_source_ref(r, metadata, links, source_part_cache)
                             for r in point.get("source_question_refs", [])]}, profile)
                    candidate_plan = auxiliary_plans[matched_key]
                if not candidate_plan["minimum"] <= candidate["difficulty"] <= candidate_plan["maximum"]:
                    continue
                # Per-student classification must not mutate the shared row.
                match = dict(match)
                # Task expansion cannot affect difficulty or warning counts.
                # Only accepted questions need full-response classification.
                if direct:
                    parts = [part for part in candidate.get("practice_observations_by_key", {}).get(key, [])
                             if not match.get("candidate_part_id") or part.get("part_id") == match["candidate_part_id"]]
                    if purpose == "remediation":
                        full_response = any(_full_response_supported(part, tasks, source_practice_parts,
                            solution=str(candidate.get("solution_observable") or "") if len(candidate.get("target_facets", [])) == 1 else "")
                            for part in parts)
                    else:
                        full_response = not tasks or any(_practice_part_fits(part, tasks) for part in parts)
                    match["practice_role"] = "full_response" if full_response else "step_practice"
                    match["task_evidence_level"] = task_level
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
                entries.append({"candidate": candidate, "key": key, **match,
                    **({"reference_radius": radius, "reference_stem_similarity": similarity}
                       if direct and type_reference is not None else {}),
                    "target": entry_target,
                    "target_section": str(location.get("section") or ""),
                    "matched_key": matched_key, "selection_kind": "direct" if direct else "supplement",
                    "practice_purpose": purpose if direct else "new",
                    "difficulty_basis": candidate_plan["basis"], "evidence_confidence": candidate_plan["confidence"],
                    "student_id": str(profile["student_id"]), "distance": abs(candidate["difficulty"] - candidate_plan["aim"]),
                    "preference": preference(candidate),
                    "loss": target_loss})
            matched_ids.update(target_matched)
            suitable_ids.update(target_suitable)
            if target_evaluation_cache is not None:
                target_evaluation_cache[cache_key] = {
                    "eligible_ids": eligible_ids, "matched_ids": target_matched,
                    "suitable_ids": target_suitable, "warnings": target_warnings,
                    "entries": {entry["candidate"]["question_id"]: entry for entry in entries[target_start:]}}
        unlinked = _unlinked_loss_count(profile, scope, lambda r: self._enrich_source_ref(
            r, metadata, links, source_part_cache, copy_fields=not _borrow_inputs), resolver=self.current_knowledge)
        if unlinked:
            warnings.append(f"有 {unlinked} 处失分所在的判定点尚未关联技能，未计入补弱；可在题库“未挂技能”中补齐后重新生成。")
        if targets and not entries:
            warnings.append("当前目标没有同时符合范围、适合难度、近期原题和有效资料要求的题目。")
        if targets and len(suitable_ids) < config.question_count:
            recent_count = sum(c["question_id"] in recent | excluded for c in candidates)
            target_word = _target_word(targets)
            warnings.append(f"当前已具备有效训练资料的候选中：近期原题排除 {recent_count} 道；范围和难度上限检查后 {len(eligible)} 道；目标匹配后 {len(matched_ids)} 道；学生适合难度检查后 {len(suitable_ids)} 道。卷内同{target_word}最多{config.max_questions_per_skill}道、相似题和解答题限制另行检查。")
        return entries, warnings

    def _candidate_scope(self, diagnosis: Mapping[str, Any], config: PersonalizedRecommendationConfig) -> tuple[str, ...]:
        relations = tuple({"relation_type": r.relation_type, "source_key": r.source_key, "target_key": r.target_key}
                          for r in self.current_knowledge.relations)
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
                            _borrow_inputs: bool = False,
                            diagnosis_identity: object = None) -> dict[str, Any]:
        """One public read-only matching operation for all three selection flows."""
        config = resolve_practice_scope(config, diagnosis, self.current_knowledge)
        scope = self._candidate_scope(diagnosis, config)
        if candidates is None:
            candidates, _, _ = self._source_snapshot(knowledge_keys=scope, candidate_config=config)
        candidates = self._exam_reference_candidates(candidates)
        if direct_only:
            selected = set(config.target_keys or scope)
            candidates = tuple(candidate for candidate in candidates
                               if selected.intersection(candidate["stable_keys"]))
        if mastery is None:
            if diagnosis_identity is not None:
                mastery = self._mastery_snapshot(
                    dict(diagnosis), diagnosis_identity=diagnosis_identity)
            else:
                # Convert the caller's diagnosis once per request; dict() makes
                # a new top object each call, so the copy cannot memo-hit, but
                # its converted value equals the caller object's.
                value_memo = (
                    evaluation_memo if evaluation_memo is not None else {}
                ).setdefault("cache_values_memo", {})
                mastery = self._mastery_snapshot(
                    dict(diagnosis),
                    _diagnosis_values=_cache_values(diagnosis, _memo=value_memo))
        if recent is None:
            recent = self._recent_question_ids(tuple(str(p["student_id"]) for p in diagnosis["students"]), diagnosis=diagnosis, graded_activities=graded_activities, recent_activity_count=config.recent_activity_count, purpose=config.purpose)
        excluded = set(excluded or ())
        if config.paper_mode == "shared":
            excluded.update(q for ids in recent.values() for q in ids)
        explicit = {key for key in (config.target_keys or scope)
                    if is_training_target(key, self.current_knowledge, config.curriculum_volume_id)}
        limited_personal = config.remediation_only and config.paper_mode == "individual" and bool(config.scope_keys or config.target_keys)
        if config.remediation_only and config.paper_mode == "individual" and config.scope_keys:
            explicit &= _scope_descendants(frozenset(config.scope_keys), self.current_knowledge)
            explicit = {key for key in explicit if is_training_target(key, self.current_knowledge, config.curriculum_volume_id)}
        metadata = source_metadata if source_metadata is not None else self._source_practice_metadata(diagnosis)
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
        pools, targets_by_student, warnings = {}, {}, {}
        class_totals = ({class_id: _type_class_totals(diagnosis, class_id) for class_id in
                         {str(p.get("class_id") or "") for p in diagnosis["students"]}} if any(is_type_key(key)
                        for values in mastery_by_student.values() for key in values if not explicit or key in explicit)
                        or any(is_type_key(key) for key in explicit) else None)
        for profile in diagnosis["students"]:
            sid = str(profile["student_id"])
            known = {key: (value if input_hashes is not None else dict(value)) if _borrow_inputs else deepcopy(value)
                     for key, value in mastery_by_student.get(sid, {}).items()
                     if (key in explicit if limited_personal else not explicit or key in explicit)}
            for key in sorted(explicit):
                node = self.current_knowledge.node(key)
                known.setdefault(key, {"stable_key": key, "display_name": node.display_name if node else key,
                                       "source_question_refs": [], "value": None, "evidence_count": 0})
            targets = [{**known[key], "target_kind": target_kind_for_key(key, self.current_knowledge, config.curriculum_volume_id)}
                       for key in sorted(known)]
            if class_totals is not None:
                targets = [
                    ({**target, "need_stats": stats}
                     if is_type_key(target.get("stable_key")) and (stats := _type_need_stats(
                         target, class_totals[str(profile.get("class_id") or "")],
                         comparison_scope="full_class" if "_type_class_question_totals" in diagnosis else "selected_group")) is not None
                     else target)
                    for target in targets
                ]
            targets_by_student[sid] = targets
            pools[sid], warnings[sid] = self._candidate_entries(profile=profile, targets=targets, candidates=candidates,
                metadata=metadata, config=config, supplement_keys=scope or tuple(known),
                source_part_cache=source_part_cache, target_match_cache=target_match_cache,
                source_links=source_links, eligibility_cache=eligibility_cache,
                target_evaluation_cache=target_evaluation_cache,
                preference_cache=preference_cache,
                fixed_candidate_inputs=fixed_candidate_inputs,
                _input_values=input_hashes,
                _borrow_inputs=_borrow_inputs,
                recent=recent.get(sid, set()), excluded=excluded, direct_only=direct_only, core_only=core_only)
        return {"pools": pools, "targets": targets_by_student, "warnings": warnings, "candidates": candidates}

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

    def _build_draft(
        self, *, diagnosis: dict[str, Any], config: PersonalizedRecommendationConfig,
        candidates: tuple[dict[str, Any], ...], relations: tuple[dict[str, Any], ...],
        mastery: dict[tuple[str, str], dict[str, Any]], recent: dict[str, set[int]],
        excluded_question_ids: set[int],
    ) -> dict[str, Any]:
        profiles = diagnosis["students"]
        evaluated = self.evaluate_candidates(diagnosis=diagnosis, config=config, candidates=candidates,
                                            mastery=mastery, recent=recent, excluded=excluded_question_ids,
                                            _borrow_inputs=True)
        targets_by_student, pools, warnings_by_student = evaluated["targets"], evaluated["pools"], evaluated["warnings"]
        pair_memo = {}

        shared = _choose_practice_entries(_common_entries([entry for entries in pools.values() for entry in entries],
                                          [str(profile["student_id"]) for profile in profiles]), config.question_count, config, pair_memo=pair_memo) if config.paper_mode == "shared" else None
        students = []
        for profile in profiles:
            sid = str(profile["student_id"])
            adjustments = []
            selected = shared if shared is not None else _choose_practice_entries(
                pools[sid], config.question_count, config, selection_audit=adjustments, pair_memo=pair_memo)
            items = []
            for order, (entry, group) in enumerate(selected, 1):
                beneficiaries = sorted({member["student_id"] for member in group})
                own = [member for member in group if member["student_id"] == sid]
                if own:
                    entry = _member_entries(own)[sid]
                item = _draft_item(entry["candidate"], stage="direct", slot=order, student_id=sid,
                                   target=entry["target"], matched_key=entry["matched_key"], maintenance=False,
                                   selection_kind=entry["selection_kind"], match_details=entry, practice_entries=own)
                item.update(item_order=order, beneficiary_student_ids=beneficiaries)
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
                warnings.append(f"本卷优先补弱，再安排最多 {config.max_unmeasured_questions} 道未测目标新练习；新练习不认定为薄弱，不计入失分需要覆盖。"
                                if config.max_unmeasured_questions else "本卷只安排有有效失分依据的补弱题；题量不足保留缺口。")
                if config.purpose == 'handout' and config.max_consolidation_questions:
                    warnings.append(f"新练习之后，再安排最多 {config.max_consolidation_questions} 道巩固题；巩固题不计入失分需要覆盖。")
                if any(item.get("target", {}).get("diagnostic_check") for item in items):
                    warnings.append("新练习名额中包含用于确认旧综合题失分环节的独立短题；诊断性新练习不计入补弱覆盖。")
                if not items:
                    warnings.append("当前范围暂无可直接补弱的可用题目；请核对失分依据与候选缺口。")
            if missing:
                target_word = _target_word(targets_by_student[sid])
                warnings.append(f"符合范围、适合难度、近期原题排除与整卷限制的题目不足；同{target_word}最多{config.max_questions_per_skill}道、解答题最多{config.max_written_questions}道，相似题受限，保留 {missing} 道缺口。")
            covered = {_loss_need_id(member) for _, group in selected for member in group
                       if _is_core(member) and member.get("practice_purpose") == "remediation" and member["student_id"] == sid}
            missing_targets = [target for target in targets_by_student[sid]
                               if _loss_refs(target) and not any(need[1] == target["stable_key"] for need in covered)]
            if missing_targets:
                names = "、".join(str(target.get("display_name") or target["stable_key"]) for target in missing_targets)
                missing_label = "失分题型" if any(is_type_key(t.get("stable_key")) for t in missing_targets) else "失分知识点"
                warnings.append(f"以下{missing_label}尚未获得直接练习或任务匹配练习：{names}。补充练习不计作这些目标的覆盖。")
            students.append({"student_id": sid, "student_code": str(profile.get("student_code") or ""),
                             "student_name": str(profile.get("student_name") or ""), "class_id": str(profile.get("class_id") or ""),
                             "selection_mode": "mastery_targeted", "targets": deepcopy(targets_by_student[sid]), "items": items,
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
                    match_details={'practice_purpose': 'new'})
                item.update(item_order=order, locked=True, reason='班级组卷 · 全班：教师固定选题，全部学生使用同一套题与题序。')
                items.append(item)
            students.append({'student_id': sid, 'student_code': profile.get('student_code', ''),
                'student_name': profile.get('student_name', ''), 'class_id': profile.get('class_id', ''),
                'selection_mode': 'teacher_fixed_class', 'targets': [], 'items': items, 'shortages': [], 'warnings': [],
                'estimated_minutes': sum(i.get('estimated_minutes') or 0 for i in items)})
        return {'config': {**config.to_dict(), 'assembly_source': dict(snapshot)}, 'students': students,
                'group_basis': {'method': 'teacher_fixed_class'}, 'warnings': []}

    def _exam_reference_candidates(self, candidates):
        from question_bank.services.question_read_service import QuestionBankReadService
        from question_bank.services.exam_reference import automatic_candidate
        refs = QuestionBankReadService(self.db_path, data_root=self.data_root).exam_references()
        result = []
        for candidate in candidates:
            assessment = refs.assess(int(candidate["question_id"]))
            if automatic_candidate(assessment):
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

    def _source_snapshot_cache_key(
        self,
        *,
        excluded_question_ids: set[int] | None,
        knowledge_keys: Sequence[str],
        candidate_config: PersonalizedRecommendationConfig | None,
        question_ids: Sequence[int] = (),
    ) -> tuple:
        version = data_version_token(self.db_path, 'materials')
        if question_ids:
            from integration.data_generation import question_version_state
            state = question_version_state(self.db_path)
            if state is not None:
                version = ('question-materials', state.materials_global,
                           tuple((int(qid), state.versions.get(int(qid), 0)) for qid in sorted(set(question_ids))))
        return (
            "source-snapshot",
            str(Path(self.db_path).resolve(strict=False)),
            str(Path(self.data_root).resolve(strict=False)),
            str(self.current_knowledge.release_id),
            # The snapshot reads only materials tables; the excluded ids it
            # consumes are already explicit inputs below.
            version or f"commits:{commit_generation(self.db_path)}",
            tuple(sorted(int(qid) for qid in (excluded_question_ids or ()))),
            tuple(sorted(str(item) for item in knowledge_keys)),
            tuple(sorted(set(question_ids))),
            # Target choice and paper settings do not affect this read when
            # the effective progress, scope and difficulty constraints agree.
            (
                candidate_config.difficulty_min, candidate_config.difficulty_max,
                tuple(sorted(candidate_config.scope_keys)),
                # A frozenset pickles in arbitrary order; the persisted pool
                # name would change every process. Sort for a stable key.
                tuple(sorted(allowed))
                if (allowed := _allowed_keys_for_config(
                    candidate_config, self.current_knowledge)) is not None else None,
                _progress_chapter(candidate_config, self.current_knowledge) is not None,
            )
            if candidate_config is not None
            else "",
        )

    def _source_snapshot(
        self,
        *,
        excluded_question_ids: set[int] | None = None,
        knowledge_keys: Sequence[str] = (),
        candidate_config: PersonalizedRecommendationConfig | None = None,
        question_ids: Sequence[int] = (),
    ) -> tuple[
        tuple[dict[str, Any], ...],
        tuple[dict[str, Any], ...],
        str,
    ]:
        key = self._source_snapshot_cache_key(
            excluded_question_ids=excluded_question_ids,
            knowledge_keys=knowledge_keys,
            candidate_config=candidate_config,
            question_ids=question_ids,
        )

        def compute() -> tuple:
            return self._source_snapshot_uncached(
                excluded_question_ids=excluded_question_ids,
                knowledge_keys=knowledge_keys,
                candidate_config=candidate_config,
                question_ids=question_ids,
            )

        def compute_stored(ids: Sequence[int] = (), eligible_out: dict | None = None) -> tuple:
            return self._source_snapshot_uncached(
                excluded_question_ids=excluded_question_ids,
                knowledge_keys=knowledge_keys,
                candidate_config=candidate_config,
                question_ids=ids,
                eligible_out=eligible_out,
            )

        produce = compute if question_ids else (
            lambda: _persistent_source_snapshot(self, key, compute, compute_stored)
        )
        return _SOURCE_SNAPSHOT_CACHE.get_or_compute(key, produce)

    def _source_snapshot_uncached(
        self,
        *,
        excluded_question_ids: set[int] | None = None,
        knowledge_keys: Sequence[str] = (),
        candidate_config: PersonalizedRecommendationConfig | None = None,
        question_ids: Sequence[int] = (),
        eligible_out: dict | None = None,
    ) -> tuple[
        tuple[dict[str, Any], ...],
        tuple[dict[str, Any], ...],
        str,
    ]:
        excluded_ids = excluded_question_ids or set()
        pool_keys = set(knowledge_keys)
        selected_ids = sorted(qid for qid in set(question_ids) if -(1 << 63) <= qid < (1 << 63))
        id_batches = [selected_ids[start:start + 64]
                      for start in range(0, len(selected_ids), 64)] if question_ids else [()]
        rows, knowledge_rows, skill_rows, feature_rows = [], [], [], []
        evidence_rows, evidence_version_rows = [], []
        with connect(self.db_path) as connection:
            for ids in id_batches:
                marks = ",".join("?" for _ in ids)
                question_filter = f" AND q.id IN ({marks})" if ids else ""
                tag_filter = f" AND qt.question_id IN ({marks})" if ids else ""
                source_filter = f" AND question_id IN ({marks})" if ids else ""
                evidence_filter = f" AND e.question_id IN ({marks})" if ids else ""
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
                if pool_keys:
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
                       json_extract(e.evidence_json, '$.version_id') AS semantic_version_id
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
            list(dict.fromkeys([*evidence_versions.values(),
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
        if pool_keys:
            # Stored identities cheaply narrow the pool. Full source checking
            # still runs for every retained question before it can be used.
            evidence_keys: dict[int, set[str]] = {}
            stored_evidence: dict[int, list[Mapping[str, Any]]] = {}
            for stored in evidence_rows:
                try:
                    payload = json.loads(stored["criteria_json"])
                    evidence = payload.get("solution_evidence") or {}
                    if not isinstance(evidence, Mapping):
                        continue
                    stored_evidence.setdefault(int(stored["question_id"]), []).append(evidence)
                    keys = _question_evidence_metadata(evidence, self.current_knowledge,
                        links=links_for_evidence(int(stored["question_id"]), evidence))["stable_keys"]
                    evidence_keys.setdefault(int(stored["question_id"]), set()).update(keys)
                except (ValueError, TypeError, AttributeError):
                    continue
            matching_ids = {
                question_id for question_id in source_ids - excluded_ids
                if pool_keys.intersection(
                    {item["stable_key"] for item in stable_by_question.get(question_id, [])}
                    | {key for part in profiles.get(question_id, {}).get("evidence", {}).get("parts", [])
                       for key in direct_targets(part, point_links.get(str(profiles[question_id].get("evidence_version_id") or ""), {}))}
                    | evidence_keys.get(question_id, set())
                )
            }
            source_ids = matching_ids
            rows = [row for row in rows if int(row["id"]) in matching_ids]
            profiles = {qid: profile for qid, profile in profiles.items() if qid in matching_ids}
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
        allowed = _allowed_keys_for_config(candidate_config, self.current_knowledge) if candidate_config else None

        def may_fit_before_asset_read(row: Mapping[str, Any]) -> bool:
            # This is a conservative read filter, never an eligibility decision.
            # Keep every possible stored criterion/profile interpretation. The
            # retained inputs still receive the original live source checks.
            # Keep rows in the source-version payload even when their assets
            # need not be opened, preserving old draft/source fingerprints.
            if candidate_config is None or not pool_keys:
                return True
            qid = int(row["id"])
            profile = profiles.get(qid, {})
            possible_difficulties = [_difficulty(row["difficulty"]),
                                     *(part.get("difficulty") for part in profile.get("parts", []))]
            if not any(value is not None and candidate_config.difficulty_min <= value <= candidate_config.difficulty_max
                       for value in possible_difficulties):
                return False
            whole_topics = [key for key in source_tag_keys.get(qid, [])
                            if facets_index.get(key, {}).get("kind") == "topic"]
            choices = list(stored_evidence.get(qid, []))
            if isinstance(profile.get("evidence"), Mapping):
                choices.append(profile["evidence"])
            fallback_keys = [item["stable_key"] for item in stable_by_question.get(qid, [])]
            fallback = {"stable_keys": fallback_keys, "required_keys": sorted(set(fallback_keys) | set(whole_topics)),
                        "scope_complete": False}
            if _question_scope_allowed(fallback, candidate_config, allowed, self.current_knowledge):
                return True
            for evidence in choices:
                links = links_for_evidence(qid, evidence)
                metadata = _question_evidence_metadata(evidence, self.current_knowledge, links=links)
                metadata["target_facets"] = part_facets(evidence, links, self.current_knowledge, facets_index, whole_topics)
                metadata["required_keys"] = sorted(set(metadata["required_keys"]) | set(whole_topics))
                if _question_scope_allowed(metadata, candidate_config, allowed, self.current_knowledge):
                    return True
            return False

        candidate_rows: dict[int, Any] = {}
        for row in rows:
            question_id = int(row["id"])
            if question_id in excluded_ids:
                continue
            if not may_fit_before_asset_read(row):
                continue
            candidate_rows[question_id] = row
        candidate_ids = list(candidate_rows)
        from question_bank.services.error_pattern_service import (
            list_patterns,
            preferred_active_patterns,
        )
        from question_bank.services.file_cache import batch_file_reads, question_identity_map
        with batch_file_reads(self.data_root):
            with connect(self.db_path) as connection:
                patterns = list_patterns(connection, candidate_ids, include_predicted=True, statuses=("candidate", "confirmed"))
                # Indexed exact keys are reused while each question's files are
                # unchanged; changed or unindexed questions are recomputed inside.
                exact_keys = stored_exact_keys(connection, candidate_ids, data_root=self.data_root)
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
                        context_keys = {key for part in metadata["target_facets"] for key in part["topic_keys"]}
                        if not identities or (pool_keys and not pool_keys.intersection(set(metadata["stable_keys"]) | context_keys)):
                            continue
                        points = (
                            criterion.get("points")
                            if isinstance(criterion, Mapping)
                            else None
                        )
                        if candidate_config is not None:
                            if (difficulty is None or not candidate_config.difficulty_min <= difficulty <= candidate_config.difficulty_max
                                    or not _question_scope_allowed(metadata, candidate_config, allowed, self.current_knowledge)):
                                continue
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
                                "solution_observable": re.split(r"【分析】|【解答】", str(row["answer_text"] or ""), maxsplit=1)[-1]
                                                       if any(mark in str(row["answer_text"] or "") for mark in ("【分析】", "【解答】")) else "",
                                "image_identity": (),
                                "source_paper": str(row["paper_title"] or ""),
                                "paper_level_rank": _paper_level_rank(
                                    row["paper_grade"], row["paper_semester"]
                                ),
                                "difficulty": difficulty,
                                "part_assessment": assessment,
                                "stable_keys": stable_keys,
                                "training_target_keys": sorted(training_keys(stable_keys, self.current_knowledge,
                                    candidate_config.curriculum_volume_id if candidate_config else "")),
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
                qid: (candidate_rows[qid]['question_version'], candidate_rows[qid]['updated_at'],
                      exact_keys.get(qid)) for qid in by_id
            }
            selected = []
            saved_sources = identity_cache.get_many(('practice-source-v1', qid) for qid in by_id)
            updated_sources = {}
            for qid, candidate in by_id.items():
                saved = saved_sources.get(('practice-source-v1', qid))
                if saved is not None and saved[0] == source_versions[qid]:
                    candidate.update(saved[1])
                    readable.add(qid)
                else:
                    selected.append(qid)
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
        relations = tuple(
            {
                "relation_id": relation.relation_key,
                "relation_key": relation.relation_key,
                "source_key": relation.source_key,
                "target_key": relation.target_key,
                "relation_type": relation.relation_type,
                "rationale": relation.rationale,
                "basis_kind": relation.basis_kind,
                "strength": relation.strength,
                "evidence_source_ids": list(
                    relation.evidence_source_ids
                ),
                "source_locator": relation.source_locator,
                "revision": 1,
            }
            for relation in self.current_knowledge.relations
        )
        if eligible_out is not None:
            # 去重前的全部合格候选按题入图，供持久化条目做按题增量合并。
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
        *,
        diagnosis_identity: object = None,
        _value_memo: dict | None = None,
        _diagnosis_values: object = None,
    ) -> dict[tuple[str, str], dict[str, Any]]:
        generation = (
            data_version_token(
                self.db_path, "materials", "training_records", "training_ops"
            ) or commit_generation(self.db_path)
        )
        calculator = CurrentMasteryCalculator(
            self.db_path,
            self.current_knowledge,
            clock=self.clock,
            data_root=self.data_root,
            semester_mastery=self.semester_mastery,
        )
        calculated = calculator.calculate(diagnosis)
        # Include the actual population-model output, not only the visible
        # students: a changed population may change their shared parameters.
        if diagnosis_identity is not None:
            # The caller's tag-profile key already pins the diagnosis contents,
            # replacing the deep conversion; the calculated items still pin the
            # calculator-side inputs (week, parameters, injected mastery).
            key = ("recommendation-mastery-v2", str(self.db_path.resolve()),
                   str(self.data_root.resolve()), self.current_knowledge.release_id,
                   generation, diagnosis_identity, str(week_of(self.clock())),
                   CURRENT_MASTERY_PARAMETERS.version, tuple(calculated.items()))
        else:
            diagnosis_values = (
                _diagnosis_values if _diagnosis_values is not None
                else _cache_values(diagnosis, _memo=_value_memo)
            )
            key = ("recommendation-mastery-v1", str(self.db_path.resolve()),
                   str(self.data_root.resolve()), self.current_knowledge.release_id,
                   generation, diagnosis_values, tuple(calculated.items()))
        return _MASTERY_SNAPSHOT_CACHE.get_or_compute(key, lambda: self._prepare_mastery_snapshot(
            diagnosis, calculated, calculator))

    def _prepare_mastery_snapshot(self, diagnosis, calculated, calculator):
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
            for identity, item in calculated.items()
        }
        _apply_diagnosis_mastery(
            snapshot,
            diagnosis,
            resolver=self.current_knowledge,
        )
        observed = calculator.training_observations(exclude_evidence_ids=frozenset(),
            allowed_student_ids=frozenset(str(p["student_id"]) for p in diagnosis["students"]),
            curriculum_volume_id=(str(diagnosis.get("exam_scope", {}).get("curriculum_volume_id") or "")
                if diagnosis.get("exam_scope", {}).get("mode") == "semester" else None))
        for identity, records in observed.items():
            parts = {}
            for observation in records:
                if observation.part_difficulty is None:
                    continue
                part_id = observation.evidence_id.split(":target:")[0]
                part = parts.setdefault(part_id, {"achieved": 0., "total": 0., "record": observation})
                part["achieved"] += observation.achieved_points
                part["total"] += observation.total_points
            if identity not in snapshot:
                continue
            for part_id, part in parts.items():
                observation = part["record"]
                snapshot[identity]["source_question_refs"].append({
                    "source_kind": "training", "activity_id": part_id, "observation_id": part_id,
                    "question_id": part_id, "occurred_at": observation.occurred_at.isoformat(),
                    "score_awarded": part["achieved"], "full_score": part["total"],
                    "assessment": {"eligible": True, "granularity": "part", "part_id": part_id,
                                   "part_difficulty": observation.part_difficulty, "evidence_weight": 1.}})
        return snapshot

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
                             exclude_draft_id: str | None = None) -> dict[str, set[int]]:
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
            if purpose == "training":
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
                                key=lambda pair: (pair[0][1] == completed_identity, pair[1]['time'], pair[0][1]), reverse=True)[:recent_activity_count]
                result[sid] = {qid for _, event in events for qid in event['ids']}
            ids = set().union(*result.values()) if result else set()
            if ids:
                same = same_question_ids(conn, ids, data_root=self.data_root)
                for sid, used in result.items():
                    merged = set(used)
                    for qid in used:
                        merged.update(same.get(qid, ()))
                    result[sid] = merged
        return result

    def current_exam_question_ids(self, diagnosis: Mapping[str, Any], *,
                                  graded_activities: Sequence[Mapping[str, Any]] | None = None,
                                  recent_activity_count: int = 3, purpose: str = "training") -> set[int]:
        """Compatibility name: shared union of the unified graded-activity window."""
        recent = self._recent_question_ids(tuple(str(p['student_id']) for p in diagnosis.get('students', [])), diagnosis=diagnosis, graded_activities=graded_activities, recent_activity_count=recent_activity_count, purpose=purpose)
        return {q for ids in recent.values() for q in ids}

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
        request: dict[str, Any],
        command: RecommendationEditCommand,
        candidates: Sequence[dict[str, Any]],
    ) -> tuple[dict[str, Any], dict[str, Any]]:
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
        if command.action == "lock":
            item["locked"] = True
        elif command.action == "unlock":
            item["locked"] = False
        elif command.action == "exclude":
            if item["locked"]:
                raise RecommendationEditInvalid(
                    "locked item must be unlocked before exclusion"
                )
            student["items"].remove(item)
            config = PersonalizedRecommendationConfig(**_config_constructor(draft['config']))
            _order_practice_items(student["items"], self._handout_placements(student['items'], candidates, config))
            _add_edit_shortage(student, str(item["stage"]))
            after = {
                "item_id": item["item_id"],
                "question_id": None,
                "excluded": True,
            }
            _refresh_supplement_warnings(draft, PersonalizedRecommendationConfig(**_config_constructor(draft["config"])))
            return before, after
        else:
            if item["locked"]:
                raise RecommendationEditInvalid(
                    "locked item must be unlocked before replacement"
                )
            config = PersonalizedRecommendationConfig(
                **_config_constructor(request["config"])
            )
            source_profile = next(profile for profile in request["diagnosis"]["students"]
                                  if profile["student_id"] == student["student_id"])
            relations = tuple({"relation_type": relation.relation_type, "source_key": relation.source_key,
                               "target_key": relation.target_key} for relation in self.current_knowledge.relations)
            scope = _scope_leaves(config.group_scope_keys or config.scope_keys or config.target_keys,
                                  diagnosis=request["diagnosis"], relations=relations,
                                  resolver=self.current_knowledge, volume_id=config.curriculum_volume_id)
            entries, _ = self._candidate_entries(
                profile=source_profile, targets=(item["target"],), candidates=candidates,
                metadata=self._source_practice_metadata(request["diagnosis"]),
                config=config, supplement_keys=scope or (str(item["matched_key"]),),
                recent=self._request_recent(request, (str(student["student_id"]),), draft_id=draft_id)
                           .get(str(student["student_id"]), set()),
                excluded=set())
            by_id = {candidate["question_id"]: candidate for candidate in candidates}
            printed = [by_id[value["question_id"]] for value in student["items"] if value is not item]
            def allowed_purpose(entry):
                if not config.remediation_only or config.paper_mode == 'shared':
                    return True
                if item.get('practice_purpose') == 'consolidation':
                    return (config.purpose == 'handout' and _is_core(entry)
                        and entry.get('practice_purpose') == 'consolidation'
                        and sum(value.get('practice_purpose') == 'consolidation'
                                for value in student['items'] if value is not item) < config.max_consolidation_questions)
                return ((_is_core(entry) and entry.get('practice_purpose') == 'remediation')
                    or (item.get('practice_purpose') == 'new' and _unmeasured_entry(entry)
                        and sum(value.get('practice_purpose') == 'new'
                                for value in student['items'] if value is not item) < config.max_unmeasured_questions))
            eligible = [entry for entry in entries
                        if entry["candidate"]["question_id"] != item["question_id"]
                        and (item.get("selection_kind") == "supplement" or _is_core(entry))
                        and allowed_purpose(entry)
                        and _paper_diversity_allowed(entry["candidate"], printed, config)
                        and (command.replacement_question_id is None
                             or entry["candidate"]["question_id"] == command.replacement_question_id)]
            if not eligible:
                raise RecommendationEditInvalid("no approved replacement is available")
            selected = min(eligible, key=lambda entry: (not _is_core(entry), entry.get("match_level", 2),
                                                       *_entry_fit_rank(entry), entry["candidate"]["question_id"]))
            matched_entries = self.evaluate_candidates(
                diagnosis={**request["diagnosis"], "students": [source_profile]}, config=config,
                candidates=(selected["candidate"],), graded_activities=request.get("graded_activities"),
                recent=self._request_recent(request, (str(student["student_id"]),), draft_id=draft_id))['pools'].get(str(student['student_id']), [])
            if matched_entries:
                if config.remediation_only and config.paper_mode == "individual":
                    matched_entries = [entry for entry in matched_entries if allowed_purpose(entry)]
            if matched_entries:
                selected = _member_entries(matched_entries)[str(student['student_id'])]
            replacement = _draft_item(
                selected["candidate"], stage=item["stage"], slot=int(item["slot"]), student_id=student["student_id"],
                target=selected["target"], matched_key=selected["matched_key"], maintenance=False,
                selection_kind=selected["selection_kind"], match_details=selected,
                practice_entries=matched_entries)
            replacement["beneficiary_student_ids"] = [student["student_id"]]
            replacement["item_id"] = item["item_id"]
            replacement["item_order"] = item["item_order"]
            # 保留原失分来源作为难度依据；补充／直接匹配说明随替换结果更新。
            replacement["replacement_history"] = [
                *item.get("replacement_history", []),
                {
                    "question_id": item["question_id"],
                    "reason": command.reason.strip(),
                    "actor_ref": command.actor_ref.strip(),
                    "revision": int(draft["revision"]) + 1,
                },
            ]
            student["items"][student["items"].index(item)] = replacement
            _order_practice_items(student["items"], self._handout_placements(student['items'], candidates, config))
            item = replacement
            _refresh_supplement_warnings(draft, PersonalizedRecommendationConfig(**_config_constructor(draft["config"])))
        after = deepcopy(item)
        return before, after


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
                reference_plan = _type_reference_plan(_type_reference_loss(losses, stats),
                                                     {**point, "need_stats": stats}, cap, 2)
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
        score_basis = (target.get("difficulty_plan") or {}).get("basis") or ("结合整体成绩与该题失分" if target.get("overall_score_rate") is not None else "整体成绩缺失，仅依据该题作答")
        reason += f" {basis}难度 {float(original):g} 级，{score_basis}，目标 {float(aim):.1f} 级；本题 {candidate['difficulty']} 级（受难度上限约束）。"
    elif aim is not None:
        reason += f" {(target.get('difficulty_plan') or {}).get('basis', '')}，目标难度 {float(aim):g} 级，本题 {candidate['difficulty']} 级。"
    tasks = [task for task in (practice_tasks if practice_tasks is not None else target.get("training_tasks") or [])
             if selection_kind == "direct" and _practice_matches(
                 candidate, matched_key, [task], part_id=(match_details or {}).get("candidate_part_id"))]
    if tasks:
        reason += " 本题训练任务：" + "；".join(str(task["label"]) for task in tasks) + "。"
    if (match_details or {}).get("practice_role") == "step_practice":
        reason += (" 本题用于目标练习；原任务信息不足，完整任务覆盖待确认。"
                   if (match_details or {}).get("task_evidence_level") == "target_only" else
                   " 本题作为目标环节练习；未确认覆盖原小问的完整作答要求。")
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
            "task_evidence_level", "practice_purpose", "difficulty_basis", "evidence_confidence"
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
        "practice_role": (match_details or {}).get("practice_role", "supplement"),
        "difficulty_band": _difficulty_band({"candidate": candidate, "target": target}),
        "part_assessment": deepcopy(candidate.get("part_assessment")),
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


def _relation_evidence(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "relation_id": str(value["relation_id"]),
        "relation_type": str(value["relation_type"]),
        "source_key": str(value["source_key"]),
        "target_key": str(value["target_key"]),
        "rationale": str(value["rationale"]),
        "revision": int(value["revision"]),
    }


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
    relations: Sequence[Mapping[str, Any]],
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
                node = resolver.node(key)
                existing = snapshot.get((student_id, key), {})
                has_current = bool(existing) and existing.get("value") is not None
                frozen_current = item.get("parameter_version") == CURRENT_MASTERY_PARAMETERS.version
                snapshot[(student_id, key)] = {
                    **existing,
                    **({field: item.get(field) for field in ("interval_low", "interval_high", "tier", "observation_count", "full_correct_count", "recent_trend", "parameter_version", "logit_mean", "logit_sd", "difficulty_slope")} if frozen_current and not has_current else {}),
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


def maintain_source_snapshots(db_path: Path, data_root: Path, *,
                              can_continue=lambda: True, dry_run: bool = False) -> dict:
    """Retain incrementally reusable pools; reclaim proven obsolete sources."""
    from integration.data_generation import question_version_state
    from integration.persistent_entries import persistent_entry_store

    root = Path(data_root).resolve(strict=False)
    state = question_version_state(db_path)

    def current(key, signature):
        if (state is None or not isinstance(key, tuple) or len(key) != 7
                or key[0] != "source-snapshot" or key[1] != str(root)):
            return None
        try:
            source = signature[0]
            if not isinstance(source, tuple):
                return None
            if source[0] == "dv":
                return False  # The current reader requires per-question versions.
            if source[0] == "qgv":
                # Per-question changes can be merged. Only a global revision
                # makes the captured pool unusable for incremental reuse.
                return int(source[1]) == state.materials_global
        except (IndexError, TypeError, ValueError):
            pass
        return None

    return persistent_entry_store(root / "cache" / "recommendation_pools",
        max_entries=16, max_bytes=512 * 1024 * 1024).maintain(
            current, can_continue=can_continue, dry_run=dry_run)


def _persistent_source_snapshot(module, key: tuple, compute, compute_stored=None) -> tuple:
    """Reuse one temporary pool by its read constraints and source revisions.

    持久化条目在按题版本可用时存 ``(result, eligible)``：result 是去重后的
    三元组，eligible 是去重前全部合格候选的 {题号: 条目}。按题版本变化只重算
    变化的题，未变题沿用存储条目，再按题号排序去重——与全量重算同序同结果。
    """
    from integration.data_generation import (
        LAST_INCREMENTAL,
        QuestionVersionState,
        database_change_stamp,
        data_versions,
        question_version_state,
    )
    from integration.persistent_entries import persistent_entry_store

    versions = data_versions(module.db_path)
    state = question_version_state(module.db_path) if versions is not None else None
    from question_bank.services.question_read_service import _skill_asset_manifest
    # Application asset writes advance materials versions. Ordinary reads
    # reuse those counters instead of walking all source directories.
    manifest = {} if versions is not None else _skill_asset_manifest(Path(module.data_root))
    if manifest is None:
        return compute()
    manifest_key = tuple(sorted(manifest.items()))
    pkey = tuple(part for index, part in enumerate(key) if index not in (1, 4))
    version_map = tuple(sorted((int(qid), int(ver)) for qid, ver in state.versions.items())) if state is not None else None
    if state is not None:
        changes = (("qgv", state.materials_global, version_map), manifest_key)
    elif versions is not None:
        # The snapshot reads only materials tables; excluded ids and scope are
        # already explicit key inputs.
        changes = (("dv", ("materials", versions.get("materials"))), manifest_key)
    else:
        changes = (database_change_stamp(module.db_path), manifest_key)
    store = persistent_entry_store(Path(module.data_root) / "cache" / "recommendation_pools",
                                   max_entries=16, max_bytes=512 * 1024 * 1024)
    captured: dict[str, Any] = {}

    def signature(stored):
        if stored == changes:
            return changes
        # 旧签名仍是同一请求的条目时，先取出再按题版本差分决定是否复用。
        if (state is not None and compute_stored is not None
                and isinstance(stored, tuple) and len(stored) == 2
                and isinstance(stored[0], tuple) and len(stored[0]) == 3
                and stored[0][0] == "qgv"):
            _, stored_global, stored_map = stored[0]
            captured["state"] = QuestionVersionState(
                int(stored_global), {int(qid): int(ver) for qid, ver in stored_map})
            return stored
        return None

    payload = store.get(pkey, signature)
    if isinstance(payload, tuple):
        cached_result = payload[0] if len(payload) == 2 else payload
        if isinstance(cached_result, tuple) and len(cached_result) == 3:
            cached_items = list(cached_result[0])
            if len(payload) == 2 and isinstance(payload[1], dict):
                cached_items.extend(payload[1].values())
            active_features: dict[int, list[Any]] = {}
            cached_ids = sorted({int(item["question_id"]) for item in cached_items})
            with connect(module.db_path) as connection:
                for start in range(0, len(cached_ids), 500):
                    batch = cached_ids[start:start + 500]
                    marks = ",".join("?" for _ in batch)
                    for row in connection.execute(
                        f"SELECT question_id,part_id,features_json FROM question_part_difficulty_features "
                        f"WHERE is_active=1 AND question_id IN ({marks})", batch):
                        active_features.setdefault(int(row["question_id"]), []).append(row)
            features = {qid: _active_difficulty_features(rows) for qid, rows in active_features.items()}
            for item in cached_items:
                item["difficulty_features"] = features.get(int(item["question_id"]), [])
    if isinstance(payload, tuple) and len(payload) == 3:
        # 旧版载荷：只有签名完全一致才能原样返回（此时不会走到这里）。
        return payload
    if (isinstance(payload, tuple) and len(payload) == 2
            and isinstance(payload[0], tuple) and len(payload[0]) == 3
            and isinstance(payload[1], dict)):
        result, stored_eligible = payload
        stored_state = captured.get("state")
        if stored_state is None:
            return result
        changed = state.changed_since(stored_state)
        if changed is not None:
            # None 分支意味着共享输入已变；按题变化走合并。
            if not changed:
                return result
            sub_eligible: dict[int, Any] = {}
            sub_result = compute_stored(tuple(sorted(changed)), sub_eligible)
            eligible = {qid: item for qid, item in stored_eligible.items()
                        if qid not in changed}
            eligible.update(sub_eligible)
            distinct: dict[str, dict[str, Any]] = {}
            for item in sorted(eligible.values(), key=lambda row: int(row["question_id"])):
                distinct.setdefault(item["duplicate_identity"], item)
            merged = (tuple(distinct.values()), sub_result[1], "")
            result = merged
            eligible_for_put = eligible
            # 计算期间又有写入则合并结果作废，按新状态全量重算。
            if question_version_state(module.db_path) != state:
                eligible_for_put = {}
                result = compute_stored((), eligible_for_put)
                LAST_INCREMENTAL["candidate_pool"] = {
                    "mode": "full",
                    "recomputed": frozenset(int(item["question_id"]) for item in result[0])}
            else:
                LAST_INCREMENTAL["candidate_pool"] = {
                    "mode": "incremental", "recomputed": frozenset(changed)}
        else:
            # 共享输入（全局版本）已变：全量重算，仍收集去重前条目以便下次增量。
            eligible_for_put = {}
            if compute_stored is not None:
                result = compute_stored((), eligible_for_put)
            else:
                result = compute()
            LAST_INCREMENTAL["candidate_pool"] = {
                "mode": "full",
                "recomputed": frozenset(int(item["question_id"]) for item in result[0])}
        # 落盘前仍按签名校验：期间变化则不保存（与既有口径一致）。
        after_manifest = {} if versions is not None else _skill_asset_manifest(Path(module.data_root))
        after_state = question_version_state(module.db_path)
        after_map = (tuple(sorted((int(qid), int(ver)) for qid, ver in after_state.versions.items()))
                     if after_state is not None else None)
        after = ((("qgv", after_state.materials_global, after_map),
                  tuple(sorted((after_manifest or {}).items())))
                 if after_state is not None else None)
        if after is not None and after == changes:
            store.put(pkey, changes, (result, eligible_for_put))
        return result
    eligible_out: dict[int, Any] = {}
    if compute_stored is not None and state is not None:
        result = compute_stored((), eligible_out)
        payload_out = (result, eligible_out)
    else:
        result = compute()
        payload_out = result
    LAST_INCREMENTAL["candidate_pool"] = {
        "mode": "full",
        "recomputed": frozenset(int(item["question_id"]) for item in result[0])}
    after_manifest = {} if versions is not None else _skill_asset_manifest(Path(module.data_root))
    if state is not None:
        after_state = question_version_state(module.db_path)
        after_map = (tuple(sorted((int(qid), int(ver)) for qid, ver in after_state.versions.items()))
                     if after_state is not None else None)
        after = ((("qgv", after_state.materials_global, after_map),
                  tuple(sorted((after_manifest or {}).items())))
                 if after_state is not None else None)
    elif versions is not None:
        after_versions = data_versions(module.db_path)
        after = (("dv", ("materials", after_versions.get("materials"))),
                 tuple(sorted((after_manifest or {}).items()))) if after_versions is not None else None
    else:
        after = (database_change_stamp(module.db_path),
                 tuple(sorted((after_manifest or {}).items())))
    if after is not None and after == changes:
        store.put(pkey, changes, payload_out)
    return result


def _day_clock(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("clock must include timezone")
    current = value.astimezone(UTC)
    return current.replace(hour=0, minute=0, second=0, microsecond=0)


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


def _hash_json(encoded: str) -> str:
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _hash_payload(value: object, *, _memo: dict | None = None) -> str:
    """Optional memo is only for read-only inputs within one grouping call."""
    stored = _memo.get(id(value)) if _memo is not None else None
    if stored is not None and stored[0] is value:
        return stored[1]
    fingerprint = _hash_json(_json(value))
    if _memo is not None:
        # Retention prevents an object's id from being reused during the call.
        _memo[id(value)] = (value, fingerprint)
    return fingerprint


def _json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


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
