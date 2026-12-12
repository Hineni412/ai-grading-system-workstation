"""跨题标准错因。只有主动审核发布能增补词表，批改和归并只读。"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from backend.error_causes import CAUSE_KIND_CATEGORIES

LOGGER = logging.getLogger(__name__)
_ID = re.compile(r"SC_[A-Z0-9_]{2,40}")
_KINDS = {category: kind for kind, categories in CAUSE_KIND_CATEGORIES.items()
          if kind != "response_state" for category in categories}


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or not value.isprintable():
        raise ValueError("标准错因字段为空、过长或含控制字符")
    return value.strip()


def _strings(values: Any) -> list[str]:
    if not isinstance(values, list):
        raise ValueError("错因别名和适用范围必须是列表")
    return sorted({_text(item, 120) for item in values})


def validate_catalog(rows: list[dict], *, allow_unscoped: bool = False) -> dict[str, dict]:
    catalog = {}
    names = {}
    for row in rows:
        code = _text(row.get("id"), 43)
        if not _ID.fullmatch(code) or code in catalog:
            raise ValueError("标准错因编号无效或重复")
        category = row.get("category")
        if category not in _KINDS:
            raise ValueError("只收录确定的数学或过程错因")
        name = _text(row.get("name"), 40)
        targets = _strings(row.get("targets", []))
        if (not targets and not allow_unscoped) or ("*" in targets and targets != ["*"]):
            raise ValueError("适用范围应为判定点、知识点、题型的稳定键或单独的 *")
        aliases = _strings(row.get("aliases", []))
        for label in [name, *aliases]:
            if _ID.fullmatch(label) or names.setdefault((category, label), code) != code:
                raise ValueError("同一大类的规范名或别名存在歧义")
        catalog[code] = {
            "id": code, "name": name, "category": category, "kind": _KINDS[category],
            "definition": _text(row.get("definition"), 240),
            "exclusions": _text(row["exclusions"], 240) if row.get("exclusions") else "",
            "aliases": aliases, "targets": targets,
        }
    return catalog


def read_catalog(conn: sqlite3.Connection) -> dict[str, dict]:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='standard_causes'").fetchone():
        return {}
    return validate_catalog([
        {"id": code, "name": name, "category": category, "definition": definition,
         "exclusions": exclusions, "aliases": json.loads(aliases), "targets": json.loads(targets)}
        for code, name, category, definition, exclusions, aliases, targets in conn.execute(
            "SELECT cause_id,name,category,definition,exclusions,aliases_json,targets_json FROM standard_causes")
    ])


def load_catalog(path: Path | None) -> dict[str, dict]:
    if not path or not Path(path).is_file():
        return {}
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            return read_catalog(conn)
    except (sqlite3.Error, TypeError, ValueError):
        LOGGER.warning("标准错因库暂不可用，保留原批改和归并流程")
        return {}


def candidates_for_item(item: Any, catalog: dict[str, dict]) -> list[dict]:
    """冻结的步骤归属优先，其次按本小问的知识点或题型召回，最后补通用项。"""
    by_step = item.cause_step_targets or item.step_targets
    topic = set(item.tags.get("knowledge_point", ()))
    topic.update(key for keys in item.step_targets.values() for key in keys)
    ranked = []
    for row in catalog.values():
        targets = set(row["targets"])
        steps = sorted(step for step, keys in by_step.items() if targets.intersection(keys))
        if not steps and not targets.intersection(topic) and "*" not in targets:
            continue
        priority = 0 if steps else 2 if "*" in targets else 1
        entry = {key: value for key, value in row.items() if key != "targets"}
        if steps:
            entry["step_ids"] = steps
        ranked.append((priority, row["id"], entry))
    return [row for _, _, row in sorted(ranked)[:5]]


def projected_candidates(projection: Any, catalog: dict[str, dict]) -> dict[str, list[dict]]:
    return {item.item_ref: choices for item in projection.items
            if (choices := candidates_for_item(item, catalog))}


def session_candidates(path: Path | None, session_id: int, rubric: dict) -> dict[str, list[dict]]:
    catalog = load_catalog(path)
    if not catalog:
        return {}
    from integration.question_tag_projection_service import QuestionTagProjectionService

    try:
        projection = QuestionTagProjectionService(path).project_session(
            grading_session_id=session_id, rubric=rubric)
        return projected_candidates(projection, catalog)
    except Exception:
        LOGGER.warning("本场错因候选读取失败，保留原整理流程")
        return {}


def retain_step_selections(steps: list[dict], raw: list[dict], options: list[dict]) -> None:
    """在评分校验之后附加标记。缺失、越界或不确定的建议都不影响得分。"""
    by_id = {row["id"]: row for row in options}
    for step, source in zip(steps, raw):
        code = source.get("standard_cause_id")
        row = by_id.get(code) if isinstance(code, str) else None
        if (row and step.get("achievement") == "none" and not step.get("carried_error_from")
                and step.get("learning_impact") != "unknown"
                and step.get("missing_or_error") and step.get("student_evidence")
                and (not row.get("step_ids") or step.get("step_id") in row["step_ids"])):
            step["standard_cause_id"] = code


def resolve_name(rows: list[dict], category: str, label: str) -> dict | None:
    """只匹配审核过的编号、规范名和别名，禁止跨大类猜测。"""
    matches = [row for row in rows if row["category"] == category and (
        label in (row["id"], row["name"]) or label in row.get("aliases", []))]
    return matches[0] if len(matches) == 1 else None


def is_code(text: str) -> bool:
    return bool(_ID.fullmatch(text))


def match_predictions(patterns, catalog, keys):
    """配题时只解释题库确实预测过的错法，不把可选词条当成该题的预测。"""
    if not catalog:
        return patterns
    from backend.error_causes import normalize_cause_category

    result = []
    for pattern in patterns:
        scope = {*(keys or ()), pattern.get("skill_key"), "*"}
        choices = [row for row in catalog.values() if scope.intersection(row["targets"])]
        row = resolve_name(choices, normalize_cause_category(pattern.get("category")), pattern.get("pattern"))
        result.append({**pattern, "standard_cause_id": row["id"]} if row else pattern)
    return result


def partition_evidence(source: dict) -> tuple[list[dict], dict]:
    """按独立步骤复用批改选中的标准项。保留原证据编号，整题引用不能覆盖已拆出的步骤。"""
    candidates = {row["id"]: row for row in source.get("standard_causes", [])}
    local, pending = [], []
    for evidence in source["evidence"]:
        steps = evidence.get("failed_steps")
        if not steps or evidence.get("teacher_confirmed"):
            pending.append(evidence)
            continue
        remaining = []
        for step in steps:
            row = candidates.get(step.get("standard_cause_id"))
            if (not row or step.get("achievement") != "none" or not step.get("student_evidence")
                    or not step.get("missing_or_error") or step.get("carried_error_from")
                    or (row.get("step_ids") and step.get("step_id") not in row["step_ids"])):
                remaining.append(step)
                continue
            local.append({"kind": row["kind"], "category": row["category"], "reason": row["name"],
                          "manifestation": step["missing_or_error"], "source_question_id": None,
                          "evidence_ids": [step["id"]]})
        if remaining:
            pending.append({**evidence, "failed_steps": remaining})
    return local, {**source, "evidence": pending}


def combine_classifications(plan: dict, payload: dict) -> dict:
    """部分命中时模型只拥有剩余单元，忽略它对未发送编号的猜测。"""
    local = plan.get("local_groups")
    if not local:
        return payload
    partial_parents = {key.split(".")[0] for group in local for key in group["evidence_ids"]}
    allowed = {}
    for item in plan["pending_source"]["evidence"]:
        units = [step["id"] for step in item.get("failed_steps", [])]
        allowed[item["id"]] = units if item["id"] in partial_parents else [item["id"]]
        allowed.update({key: [key] for key in units})

    def valid(ids):
        return [unit for key in ids if isinstance(key, str) for unit in allowed.get(key, [])]

    groups = [{**group, "evidence_ids": refs} for group in payload["groups"]
              if (refs := valid(group["evidence_ids"]))]
    positive = valid(payload.get("positive_ids", []))
    uncertain = valid(payload.get("uncertain_ids", []))
    if not (groups or positive or uncertain):
        raise ValueError("no usable pending evidence")
    return {**payload, "groups": local + groups, "positive_ids": positive, "uncertain_ids": uncertain}
