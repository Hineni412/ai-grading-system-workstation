from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.config_generation.contract import iter_effective_rubric_item_refs
from question_bank.database.schema import connect
from question_bank.question_types import (
    chapter_target_kind, is_training_target, question_type_key, target_kind_for_key, type_keys_active,
)
from question_bank.services.source_question_link_service import (
    SourceQuestionLinkService,
)


@dataclass(frozen=True, slots=True)
class ProjectedQuestionTags:
    item_ref: str
    parent_ref: str
    bank_question_id: int | None
    tags: Mapping[str, tuple[str, ...]]
    missing_reason: str = ""
    assessment: Mapping[str, Any] = field(default_factory=dict)
    # Frozen-snapshot steps: {"step_id","step_score","evidence_point_ids"} —
    # consumed with per-student step_assessments for §6.3 step-level mastery.
    steps: tuple[Mapping[str, Any], ...] = ()
    # step_id -> direct stable keys of the step's covered evidence points.
    step_targets: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    evidence_points: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    point_links: Mapping[str, tuple[Mapping[str, Any], ...]] = field(default_factory=dict)
    is_single_result: bool = False
    source_practice_metadata: Mapping[str, Any] = field(default_factory=dict)
    # 仅供批改在本问补短码，不作为诊断目标或学生作答证据。
    operation_keys: tuple[str, ...] = ()
    operation_anchors: tuple[str, ...] = ()
    # 仅修正动作诊断的位置，原快照、题型、计分和掌握度均沿用原关联。
    operation_moves: Mapping[str, str] = field(default_factory=dict)

    @property
    def is_graph_eligible(self) -> bool:
        return bool(self.bank_question_id and self.tags.get("knowledge_point"))


@dataclass(frozen=True, slots=True)
class QuestionTagProjection:
    items: tuple[ProjectedQuestionTags, ...]

    @property
    def total_items(self) -> int:
        return len(self.items)

    @property
    def covered_items(self) -> int:
        return sum(item.is_graph_eligible for item in self.items)

    @property
    def missing_items(self) -> dict[str, str]:
        return {
            item.item_ref: item.missing_reason
            for item in self.items
            if item.missing_reason
        }

    def context_by_item(self) -> dict[str, dict[str, list[Any]]]:
        context = {
            item.item_ref: {
                **{tag_type: list(values) for tag_type, values in item.tags.items()},
                **({"operation_keys": list(item.operation_keys)} if item.operation_keys else {}),
                **({"operation_anchors": list(item.operation_anchors)} if item.operation_anchors else {}),
            }
            for item in self.items
            if item.bank_question_id is not None and (item.tags or item.operation_keys)
        }
        return context


class QuestionTagProjectionService:
    def __init__(
        self,
        question_bank_db_path: str | Path,
        *,
        external_connection: sqlite3.Connection | None = None,
        data_root: Path | None = None,
    ) -> None:
        self.db_path = Path(question_bank_db_path)
        self.external_connection = external_connection
        self.data_root = Path(data_root) if data_root is not None else self.db_path.parent.parent

    def project_session(
        self,
        *,
        grading_session_id: str | int,
        rubric: Mapping[str, Any],
        include_assessment: bool = True,
        include_learning_features: bool = False,
    ) -> QuestionTagProjection:
        confirmed_links = {
            str(item["source_question_id"]): int(item["bank_question_id"])
            for item in SourceQuestionLinkService(
                self.db_path,
                external_connection=self.external_connection,
            ).list_links(grading_session_id)
            if item.get("status") == "confirmed"
        }
        item_refs = list(iter_effective_rubric_item_refs(rubric))
        bank_question_ids = {
            confirmed_links[parent_ref]
            for _item_ref, parent_ref, _question, _item in item_refs
            if parent_ref in confirmed_links
        }
        questions, tags_by_question = self._load_questions_and_tags(bank_question_ids)
        feature_difficulties = self._active_feature_difficulties(bank_question_ids) if include_assessment or include_learning_features else {}
        from question_bank.solution_evidence.evidence_snapshot import (
            load_snapshot,
            resolve_evidence_part_id,
            resolved_direct_keys,
        )
        snapshot = load_snapshot(
            self.data_root / "config" / "uploaded",
            grading_session_id,
        )
        snapshot_questions = (
            snapshot.get("questions") if isinstance(snapshot, Mapping) else {}
        )
        if include_learning_features and not include_assessment:
            # 肖像只依赖评分项、冻结小问对应关系和当前特征，不展开知识图谱与判定点。
            items = []
            for ref, parent, question, part in item_refs:
                qid = confirmed_links.get(parent)
                if not questions.get(qid):
                    continue
                frozen = snapshot_questions.get(parent) or {}
                pid = resolve_evidence_part_id(part, frozen, ref)
                features = _learning_features(feature_difficulties.get(qid, {}), frozen, pid, question)
                items.append(ProjectedQuestionTags(
                    item_ref=ref, parent_ref=parent, bank_question_id=qid,
                    tags=tags_by_question.get(qid, {}), assessment={"features": features},
                ))
            return QuestionTagProjection(items=tuple(items))
        resolver = self._knowledge_resolver()
        types_active = type_keys_active(resolver)
        type_by_question = {}
        if types_active:
            for question_id in bank_question_ids:
                key = question_type_key(tags_by_question.get(question_id, {}).get("knowledge_point", ()))
                if key and is_training_target(key, resolver):
                    type_by_question[question_id] = key
        current_profiles, current_links = self._current_target_links(
            bank_question_ids - type_by_question.keys(), resolver)

        projected: list[ProjectedQuestionTags] = []
        for item_ref, parent_ref, _question, _item in item_refs:
            bank_question_id = confirmed_links.get(parent_ref)
            tags = tags_by_question.get(bank_question_id, {}) if bank_question_id is not None else {}
            assessment: dict[str, Any] = {"granularity": "whole_question", "reason": "part_assessment_not_prepared"}
            step_point_map: dict[str, tuple[str, ...]] = {}
            item_step_payloads: tuple[dict[str, Any], ...] = ()
            evidence_points: dict[str, Mapping[str, Any]] = {}
            point_links: dict[str, tuple[Mapping[str, Any], ...]] = {}
            is_single_result = False
            source_practice_metadata: dict[str, Any] = {}
            operation_keys = ()
            anchors, moves = [], {}
            if bank_question_id is None:
                missing_reason = "missing_link"
            elif not questions.get(bank_question_id, False):
                missing_reason = "bank_question_missing"
                tags = {}
            elif not tags.get("knowledge_point"):
                missing_reason = "missing_knowledge_point"
            else:
                missing_reason = ""
            type_key = type_by_question.get(bank_question_id, "")
            snapshot_question = (
                snapshot_questions.get(parent_ref)
                if bank_question_id is not None
                else None
            )
            if (
                isinstance(snapshot_question, Mapping)
                and snapshot_question.get("usable")
            ):
                frozen_links = snapshot_question.get("links") or {}
                covered_ids, item_steps = _covered_point_ids(_item)
                if questions.get(bank_question_id) and resolver is not None:
                    operation_keys = _operation_keys(snapshot_question, _item, covered_ids, resolver,
                                                     single=len(_question.get("parts") or ()) == 1,
                                                     anchors=anchors, moves=moves)
                if type_key:
                    # 题型诊断使用整题归属，小问配题另读冻结的评分点关联。
                    snapshot_question = _type_overlaid_question(
                        snapshot_question, type_key
                    )
                else:
                    snapshot_question = _current_target_overlaid_question(
                        snapshot_question, current_profiles.get(bank_question_id),
                        current_links.get(bank_question_id, {}), resolver,
                    )
                targets = resolved_direct_keys(snapshot_question, covered_ids)
                tags = {**tags, "knowledge_point": targets}
                if not include_assessment:
                    projected.append(ProjectedQuestionTags(
                        item_ref=item_ref, parent_ref=parent_ref, bank_question_id=bank_question_id,
                        tags=tags, operation_keys=operation_keys, operation_anchors=tuple(anchors),
                        operation_moves=moves))
                    continue
                evidence_points = {
                    str(point.get("evidence_point_id")): point
                    for part in (snapshot_question.get("evidence") or {}).get("parts", ())
                    for point in part.get("evidence_points", ())
                }
                point_links = {str(pid): tuple(links) for pid, links in snapshot_question.get("links", {}).items()}
                step_point_map = {
                    str(step.get("step_id") or ""): resolved_direct_keys(
                        snapshot_question,
                        [str(pid) for pid in step.get("evidence_point_ids") or ()],
                    )
                    for step in item_steps
                    if str(step.get("step_id") or "")
                }
                item_part_id = str(
                    _item.get("part_id") or _question.get("question_id")
                )
                evidence_part_id = resolve_evidence_part_id(_item, snapshot_question, item_part_id)
                source_part = next((part for part in (snapshot_question.get("evidence") or {}).get("parts", ())
                                    if str(part.get("part_id") or "") == evidence_part_id), None)
                is_single_result = bool(source_part and len(item_steps) == 1 and len(covered_ids) == 1
                    and {str(point.get("evidence_point_id") or "") for point in source_part.get("evidence_points", ())}
                    == set(covered_ids))
                source_practice_metadata = _frozen_practice_metadata(
                    snapshot_question, evidence_part_id, covered_ids, resolver,
                    is_single_result=is_single_result, frozen_links=frozen_links)
                item_step_payloads = tuple(
                    {
                        "step_id": str(step.get("step_id") or ""),
                        "part_id": item_part_id,
                        "step_score": step.get("step_score"),
                        "evidence_point_ids": [
                            str(pid)
                            for pid in step.get("evidence_point_ids") or ()
                        ],
                    }
                    for step in item_steps
                )
                estimate = _snapshot_part_estimate(
                    snapshot_question,
                    evidence_part_id,
                    feature_difficulties.get(bank_question_id) or {},
                )
                missing_reason = (
                    "part_evidence_point_ids_missing"
                    if not covered_ids
                    else ("part_direct_knowledge_missing" if not targets else "")
                )
                assessment = {
                    "granularity": "part",
                    "part_id": item_part_id,
                    "evidence_part_id": evidence_part_id,
                    "evidence_version_id": snapshot_question.get(
                        "source_evidence_version_id"
                    ),
                    "part_difficulty": estimate.get("difficulty"),
                    "difficulty_source": estimate.get("source", "unknown"),
                    "difficulty_rationale": estimate.get("rationale", ""),
                    # Step contributions already allocate the step score per
                    # target; no extra 1/N split (§6.3).
                    "evidence_weight": 1.0,
                    "reason": missing_reason or "snapshot_evidence_point_attribution",
                }
            elif bank_question_id is not None and questions.get(bank_question_id):
                # 无快照的旧会话兜底：整题 knowledge_point 标签上溯到节键。
                fallback = (
                    (type_key,)
                    if type_key
                    else self._legacy_target_keys(tags.get("knowledge_point", ()), resolver,
                        current_profiles.get(bank_question_id), current_links.get(bank_question_id, {}))
                )
                if fallback:
                    tags = {**tags, "knowledge_point": fallback}
                    missing_reason = ""
                    assessment = {
                        "granularity": "whole_question",
                        "reason": "legacy_section_fallback",
                    }
            if include_learning_features:
                assessment["features"] = _learning_features(
                    feature_difficulties.get(bank_question_id, {}), snapshot_question or {},
                    assessment.get("evidence_part_id") or _item.get("part_id") or item_ref, _question,
                )
            projected.append(
                ProjectedQuestionTags(
                    item_ref=item_ref,
                    parent_ref=parent_ref,
                    bank_question_id=bank_question_id,
                    tags=tags,
                    missing_reason=missing_reason,
                    assessment=assessment,
                    step_targets=step_point_map,
                    steps=item_step_payloads,
                    evidence_points=evidence_points,
                    point_links=point_links,
                    is_single_result=is_single_result,
                    source_practice_metadata=source_practice_metadata,
                    operation_keys=operation_keys,
                    operation_anchors=tuple(anchors), operation_moves=moves,
                )
            )
        return QuestionTagProjection(tuple(projected))

    def _current_target_links(self, question_ids: set[int], resolver: Any) -> tuple[dict, dict]:
        if resolver is None or not question_ids:
            return {}, {}
        from question_bank.solution_evidence.knowledge_links import load_point_links
        from question_bank.solution_evidence.part_assessments import load_profiles, reading
        from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
        if not any(chapter_target_kind(resolver, volume["id"]) in {"knowledge", "mixed"}
                   for volume in load_curriculum_catalog()["volumes"]):
            return {}, {}
        with reading(self.db_path, self.external_connection) as connection:
            profiles = load_profiles(self.db_path, sorted(question_ids), connection=connection,
                                     data_root=self.data_root)
            links = load_point_links(self.db_path,
                [str(profile["evidence_version_id"]) for profile in profiles.values()],
                resolver.release_id, connection=connection)
        return profiles, {qid: links.get(str(profile["evidence_version_id"]), {})
                          for qid, profile in profiles.items()}

    def _knowledge_resolver(self) -> Any:
        try:
            from question_bank.current_knowledge import CurrentKnowledgeResolver

            return CurrentKnowledgeResolver.from_active_database(self.db_path)
        except Exception:
            return None

    def _legacy_target_keys(self, values, resolver, profile, links):
        keys = {identity.stable_key for value in values for identity in resolver.resolve(value)} if resolver else set()
        active = {link.stable_key for point_links in links.values() for link in point_links
                  if link.role == "direct" and link.resolution_status == "resolved" and link.weight > 0}
        if profile and profile.get("available"):
            keys.update(active)
        kinds = {target_kind_for_key(key, resolver) for key in keys}
        if kinds.intersection({"knowledge", "type"}):
            return tuple(sorted(key for key in keys if is_training_target(key, resolver)))
        return self._section_fallback_keys(values, resolver)

    def _section_fallback_keys(
        self,
        tag_values: tuple[str, ...],
        resolver: Any,
    ) -> tuple[str, ...]:
        """整题兜底：把 knowledge_point 标签值解析并上溯到节稳定键。"""
        keys: list[str] = []
        for value in tag_values:
            text = str(value or "").strip()
            if not text:
                continue
            if text.startswith(("sk_", "kp_")):
                keys.append(text)
                continue
            if resolver is None:
                continue
            try:
                resolved = resolver.resolve(text)
            except Exception:
                resolved = ()
            for target in resolved:
                key = str(getattr(target, "stable_key", "") or "")
                if key and key not in keys:
                    keys.append(key)
        if not keys:
            return ()
        from question_bank.solution_evidence.knowledge_links import (
            resolve_anchor_keys,
        )

        with connect(
            self.db_path,
            external_connection=self.external_connection,
        ) as conn:
            return tuple(
                resolve_anchor_keys(conn, keys)["sections"]
            )

    def _load_questions_and_tags(
        self,
        question_ids: set[int],
    ) -> tuple[dict[int, bool], dict[int, dict[str, tuple[str, ...]]]]:
        if not question_ids:
            return {}, {}
        placeholders = ", ".join("?" for _ in question_ids)
        ordered_ids = sorted(question_ids)
        with connect(
            self.db_path,
            external_connection=self.external_connection,
        ) as conn:
            question_rows = conn.execute(
                f"SELECT id, is_deleted FROM questions WHERE id IN ({placeholders})",
                ordered_ids,
            ).fetchall()
            tag_rows = conn.execute(
                f"""
                SELECT question_id, tag_type, tag_value
                FROM question_tags
                WHERE question_id IN ({placeholders})
                ORDER BY id
                """,
                ordered_ids,
            ).fetchall()

        questions = {
            int(row["id"]): not bool(row["is_deleted"])
            for row in question_rows
        }
        mutable_tags: dict[int, dict[str, list[str]]] = {}
        for row in tag_rows:
            question_id = int(row["question_id"])
            tag_type = str(row["tag_type"] or "").strip()
            tag_value = str(row["tag_value"] or "").strip()
            if not tag_type or not tag_value:
                continue
            values = mutable_tags.setdefault(question_id, {}).setdefault(tag_type, [])
            if tag_value not in values:
                values.append(tag_value)
        tags_by_question = {
            question_id: {
                tag_type: tuple(values)
                for tag_type, values in tags.items()
            }
            for question_id, tags in mutable_tags.items()
        }
        return questions, tags_by_question

    def _active_feature_difficulties(
        self,
        question_ids: set[int],
    ) -> dict[int, dict[str, dict[str, Any]]]:
        """当前有效的逐小问公式难度，按 (question_id, part_id) 组织。"""
        if not question_ids:
            return {}
        placeholders = ", ".join("?" for _ in question_ids)
        with connect(
            self.db_path,
            external_connection=self.external_connection,
        ) as conn:
            if conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' "
                "AND name='question_part_difficulty_features'"
            ).fetchone() is None:
                return {}
            rows = conn.execute(
                f"""
                SELECT question_id, part_id, features_json, formula_difficulty
                FROM question_part_difficulty_features
                WHERE is_active = 1 AND question_id IN ({placeholders})
                """,
                sorted(question_ids),
            ).fetchall()
        result: dict[int, dict[str, dict[str, Any]]] = {}
        for row in rows:
            try:
                payload = json.loads(str(row["features_json"] or "{}"))
            except (TypeError, ValueError):
                payload = {}
            result.setdefault(int(row["question_id"]), {})[str(row["part_id"])] = {
                "difficulty": row["formula_difficulty"],
                "features": {key: payload[key] for key in ("computation", "reasoning", "cases", "context", "solo",
                                                          "hidden", "trap", "knowledge", "param_dynamic")
                             if isinstance(payload, Mapping) and key in payload},
                "rationale": str(payload.get("evidence") or "")
                if isinstance(payload, Mapping) else "",
            }
        return result


def _learning_features(features, frozen, part_id, question):
    if frozen.get("usable"):
        if _snapshot_part_estimate(frozen, part_id, features).get("source") != "formula":
            return {}
    elif len(features) == 1 and len(question.get("parts") or ()) <= 1:
        # 只有单评分项题目允许整题编号与唯一一行小问特征不同。
        return next(iter(features.values()))["features"]
    return features.get(part_id, {}).get("features", {})


def _type_overlaid_question(
    snapshot_question: Mapping[str, Any],
    type_key: str,
) -> dict[str, Any]:
    """Snapshot-question copy whose every evidence point has ``type_key`` as
    its sole ``direct`` link; non-direct links are kept unchanged."""
    evidence = snapshot_question.get("evidence") or {}
    links = snapshot_question.get("links") or {}
    ordered_ids = [
        str(pid)
        for pid in dict.fromkeys(
            [
                point.get("evidence_point_id")
                for part in evidence.get("parts", ())
                for point in part.get("evidence_points", ())
            ]
            + list(links)
        )
        if str(pid or "")
    ]
    overlaid: dict[str, list[Mapping[str, Any]]] = {}
    for pid in ordered_ids:
        kept = [
            dict(link)
            for link in links.get(pid, ()) or ()
            if isinstance(link, Mapping)
            and str(link.get("role") or "") != "direct"
        ]
        kept.append(
            {
                "stable_key": type_key,
                "term_id": type_key,
                "role": "direct",
                "resolution_status": "resolved",
                "weight": 1.0,
                "source_kind": "question_type_overlay",
            }
        )
        overlaid[pid] = kept
    return {**snapshot_question, "links": overlaid}



def _current_target_overlaid_question(snapshot_question, profile, current_links, resolver):
    """Reattribute matching frozen points without changing their obligations."""
    frozen = snapshot_question.get("evidence") or {}
    frozen_points = {str(point.get("evidence_point_id")): point
                     for part in frozen.get("parts", ()) for point in part.get("evidence_points", ())}
    active_points = {str(point.get("evidence_point_id")): point
                     for part in (profile or {}).get("evidence", {}).get("parts", ())
                     for point in part.get("evidence_points", ())}
    aligned = bool(profile and profile.get("available")
                   and set(frozen_points) == set(active_points))
    fields = ("target", "observable_evidence", "equivalent_rules", "counterexamples", "depends_on")
    aligned = aligned and all(all(point.get(field) == active_points[pid].get(field)
                                  for field in fields) for pid, point in frozen_points.items())
    result = {}
    for pid, frozen_links in (snapshot_question.get("links") or {}).items():
        direct = [link for link in frozen_links if link.get("role") == "direct"]
        active = current_links.get(str(pid), ()) if aligned else ()
        kinds = {target_kind_for_key(link.stable_key, resolver) for link in active
                 if link.role == "direct"}
        kinds.update(target_kind_for_key(link.get("stable_key"), resolver) for link in direct)
        if not kinds.intersection({"knowledge", "type"}):
            result[str(pid)] = list(frozen_links)
            continue
        kept = [dict(link) for link in frozen_links if link.get("role") != "direct"]
        if aligned and "knowledge" in kinds:
            kept.extend({"stable_key": link.stable_key, "term_id": link.term_id,
                         "role": "direct", "resolution_status": "resolved", "weight": link.weight,
                         "source_kind": "current_knowledge_overlay"}
                        for link in active if link.role == "direct" and link.resolution_status == "resolved"
                        and link.weight > 0 and is_training_target(link.stable_key, resolver))
        else:
            kept.extend(dict(link) for link in direct
                        if is_training_target(link.get("stable_key"), resolver))
        result[str(pid)] = kept
    if aligned:
        for pid in frozen_points.keys() - result.keys():
            result[pid] = [{"stable_key": link.stable_key, "term_id": link.term_id,
                            "role": "direct", "resolution_status": "resolved", "weight": link.weight,
                            "source_kind": "current_knowledge_overlay"}
                           for link in current_links.get(pid, ()) if link.role == "direct"
                           and link.resolution_status == "resolved" and link.weight > 0
                           and is_training_target(link.stable_key, resolver)]
    return {**snapshot_question, "links": result}


def _operation_keys(snapshot, item, covered, resolver, *, single, anchors=None, moves=None):
    """旧细则可能合问。只读明确覆盖的判定点，按评分顺序保留唯一、有效的直接技能。"""
    from question_bank.solution_evidence.evidence_snapshot import resolve_evidence_part_id
    from question_bank.taxonomy.linked_operations import (
        RATIONALIZE, point_basis, rationalization_source, supports_link,
    )

    parts = (snapshot.get("evidence") or {}).get("parts", ())
    pid = resolve_evidence_part_id(item, snapshot)
    scoped = [p for p in parts if str(p.get("part_id")) == pid]
    if not scoped and not single:
        return ()
    allowed = {}
    for part in scoped or parts:
        group = {str(pt.get("evidence_point_id")): pt for pt in part.get("evidence_points", ())
                 if str(pt.get("evidence_point_id")) in covered}
        allowed.update(dict.fromkeys(group, group))
    links = snapshot.get("links") or {}
    result = {}
    for point in covered:
        if point not in allowed:
            continue
        keys = {key for row in links.get(point, ())
                if row.get("role") == "direct" and row.get("resolution_status") == "resolved"
                and float(row.get("weight") or 0) > 0
                and (key := str(row.get("stable_key") or row.get("term_id") or "")).startswith("sk_")}
        if len(keys) == 1:
            key = next(iter(keys))
            if resolver.node(key):
                result[key] = None
                group = allowed[point]
                source = point
                if key == RATIONALIZE and (prior := rationalization_source(group[point], group)):
                    source = prior
                    if moves is not None:
                        moves[point] = prior
                if anchors is not None and supports_link(key, point_basis(group[source])):
                    anchors.append(f"{key}:{source}")
    return tuple(result)


def _covered_point_ids(
    item: Mapping[str, Any],
) -> tuple[list[str], list[Mapping[str, Any]]]:
    """(covered evidence point ids, steps) for one rubric item.

    ``uncovered_evidence_point_ids`` on an ``allow_alternative_methods`` part
    removes points from coverage; a point id may not appear in two steps.
    """
    steps = [
        step
        for step in item.get("steps") or []
        if isinstance(step, Mapping)
    ]
    uncovered = {
        str(pid)
        for pid in item.get("uncovered_evidence_point_ids") or ()
    }
    covered: list[str] = []
    for step in steps:
        for raw in step.get("evidence_point_ids") or ():
            point_id = str(raw)
            if point_id and point_id not in uncovered and point_id not in covered:
                covered.append(point_id)
    return covered, steps


def _frozen_practice_metadata(snapshot_question: Mapping[str, Any], part_id: str,
                              covered_ids: list[str], resolver: Any, *,
                              is_single_result: bool,
                              frozen_links: Mapping[str, Any]) -> dict[str, Any]:
    """Reuse matching helpers with this exam's frozen points and links only."""
    if resolver is None or not snapshot_question.get("source_evidence_version_id"):
        return {}
    from question_bank.recommendation.target_matching import (
        _question_evidence_metadata, part_facets, target_index,
    )
    from question_bank.solution_evidence.knowledge_links import KnowledgeLink
    parts = [{**part, "evidence_points": [point for point in part.get("evidence_points", ())
              if str(point.get("evidence_point_id") or "") in covered_ids]}
             for part in (snapshot_question.get("evidence") or {}).get("parts", ())
             if str(part.get("part_id") or "") == part_id]
    links = {str(pid): tuple(KnowledgeLink(
        term_id=str(link.get("term_id") or ""), stable_key=str(link.get("stable_key") or ""),
        role=str(link.get("role") or ""), weight=float(link.get("weight") or 0),
        resolution_status=str(link.get("resolution_status") or ""))
        for link in values if float(link.get("weight") or 0) > 0)
        for pid, values in (snapshot_question.get("links") or {}).items() if str(pid) in covered_ids}
    metadata = _question_evidence_metadata({"parts": parts}, resolver, links)
    frozen_step_keys = {}
    for part in parts:
        for point in part["evidence_points"]:
            point_id = str(point["evidence_point_id"])
            keys = {
                identity.stable_key
                for link in frozen_links.get(point_id, ())
                if link.get("role") == "direct" and link.get("resolution_status") == "resolved"
                and float(link.get("weight") or 0) > 0
                if str(raw_key := link.get("stable_key") or link.get("term_id") or "").startswith("sk_")
                for identity in resolver.resolve(raw_key)
                if identity.stable_key.startswith("sk_")
            }
            if keys:
                frozen_step_keys[point_id] = sorted(keys)
    return {"bank_question_id": snapshot_question.get("bank_question_id"),
            "evidence_version_id": snapshot_question["source_evidence_version_id"],
            "evidence_part_id": part_id, "is_single_result": is_single_result,
            "frozen_step_keys": frozen_step_keys,
            "direct_keys": metadata["stable_keys"],
            "practice_observations_by_key": metadata["practice_observations_by_key"],
            "direct_fine_terms": sorted({term for observations in metadata["practice_observations_by_key"].values()
                                         for part in observations for term in part["fine_terms"]}),
            "target_facets": part_facets({"parts": parts}, links, resolver, target_index(resolver))}


def _snapshot_part_estimate(
    snapshot_question: Mapping[str, Any],
    part_id: str,
    features: Mapping[str, Mapping[str, Any]],
) -> Mapping[str, Any]:
    """历史考试的小问难度读当前公式分，不写回已冻结的快照。

    只有当该题当前有效的特征 part_id 集合与快照证据的 part_id 集合
    完全一致时才采用公式难度；否则按未知处理。
    """
    evidence_part_ids = {
        str(part.get("part_id") or "")
        for part in (snapshot_question.get("evidence") or {}).get("parts", ())
        if isinstance(part, Mapping)
    }
    if features and set(features) == evidence_part_ids:
        feature = features.get(part_id)
        if feature is not None:
            return {
                "difficulty": feature.get("difficulty"),
                "source": "formula",
                "rationale": str(feature.get("rationale") or ""),
            }
    return {"difficulty": None, "source": "unknown", "rationale": ""}


__all__ = [
    "ProjectedQuestionTags",
    "QuestionTagProjection",
    "QuestionTagProjectionService",
]
