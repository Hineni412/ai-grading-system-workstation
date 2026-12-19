"""Question-wide volume floors for the supplied problem and its solution."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping, Sequence
from functools import lru_cache
from typing import Any

from question_bank.services.exam_reference import is_entrance_paper
from question_bank.taxonomy.curriculum_catalog import (
    curriculum_knowledge_node,
    curriculum_volume,
    load_curriculum_catalog,
)

BEYOND_VOLUME_FIELD = "beyond_volume_solution"
PROGRESS_FLOOR_TAG = "teaching_progress_floor"
RELEASED = "released"
_MODEL_ORDERS = {
    "中点四边形模型": 4,
    "垂美四边形模型": 4,
    "半角模型": 4,
    "费马点模型": 4,
    "相似三角形模型": 5,
    "隐圆模型": 5,
    "瓜豆模型": 5,
    "胡不归模型": 5,
}
_TEXT_SIGNALS = (
    (4, re.compile(r"(?:三角形|的|利用|使用|根据|由)中位线|中位线定理")),
    (5, re.compile(r"∽|相似三角形|三角形相似|位似|一元二次方程|反比例函数")),
    (6, re.compile(r"二次函数|锐角三角函数|圆周角|切线长")),
)


@lru_cache(maxsize=1)
def volume_ids() -> tuple[str, ...]:
    return tuple(volume["id"] for volume in load_curriculum_catalog()["volumes"])


@lru_cache(maxsize=1)
def _scope_orders() -> dict[str, int]:
    orders = {}
    for volume in load_curriculum_catalog()["volumes"]:
        order = int(volume["order"])
        orders[volume["id"]] = order
        for chapter in volume["chapters"]:
            for key in (chapter["id"], chapter["knowledge_id"], *chapter["exam_scope_values"]):
                orders[key] = order
            for section in chapter["sections"]:
                orders[section["id"]] = orders[section["knowledge_id"]] = order
    return orders


def progress_volume_order(key: object) -> int | None:
    key = str(key or "").strip()
    if order := _scope_orders().get(key):
        return order
    node = curriculum_knowledge_node(key)
    return int(node["volume_order"]) if node else None


def normalize_beyond_volume(value: object, *, source_volume_id: str = "") -> dict[str, Any] | None:
    """Return a usable report, with an empty dict for an explicit null report."""
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        return None
    volume_id = value.get("required_min_volume_id")
    if volume_id not in volume_ids():
        return None
    if source_volume_id and (progress_volume_order(volume_id) or 0) <= (progress_volume_order(source_volume_id) or 0):
        return None
    concepts = value.get("concepts")
    reason = value.get("reason")
    return {
        "required_min_volume_id": volume_id,
        "concepts": list(dict.fromkeys(
            concept.strip()[:40] for concept in concepts if isinstance(concept, str) and concept.strip()
        ))[:4] if isinstance(concepts, list) else [],
        "reason": reason.strip()[:160] if isinstance(reason, str) else "",
    }


def save_progress_floor_tag(
    conn: sqlite3.Connection, question_id: int, source: str, value: str | Mapping[str, Any] | None,
    *, model_name: str | None = None,
) -> None:
    """Replace only one decision source inside the caller's write transaction."""
    if isinstance(value, Mapping):
        value = json.dumps(dict(value), ensure_ascii=False) if value else None
    previous = [row[0] for row in conn.execute(
        "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type=? AND source=?",
        (question_id, PROGRESS_FLOOR_TAG, source),
    )]
    if previous == ([value] if value is not None else []):
        return
    conn.execute(
        "DELETE FROM question_tags WHERE question_id=? AND tag_type=? AND source=?",
        (question_id, PROGRESS_FLOOR_TAG, source),
    )
    if value is not None:
        conn.execute(
            "INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) VALUES (?,?,?,?,?)",
            (question_id, PROGRESS_FLOOR_TAG, value, source, model_name),
        )


def compute_progress_floors(
    conn: sqlite3.Connection,
    texts: Mapping[int, tuple[str, str]],
    public_tags: Mapping[int, Sequence[Mapping[str, Any]]],
) -> dict[int, dict[str, Any]]:
    """Compute floors from the same committed source snapshot as the projection."""
    parameters = (json.dumps(list(texts)),)
    decisions: dict[int, dict[str, str]] = {}
    legacy_scopes: dict[int, int] = {}
    for qid, tag_type, source, value in conn.execute(
        "SELECT question_id,tag_type,source,tag_value FROM question_tags "
        "WHERE question_id IN (SELECT value FROM json_each(?)) AND tag_type IN "
        "(?, 'curriculum_section', 'exam_scope', 'knowledge_point', 'canonical_knowledge_id') ORDER BY id",
        (*parameters, PROGRESS_FLOOR_TAG),
    ):
        if tag_type == PROGRESS_FLOOR_TAG:
            decisions.setdefault(qid, {})[source] = value
        elif order := progress_volume_order(value):
            legacy_scopes[qid] = min(order, legacy_scopes.get(qid, order))

    result = {}
    for qid, grade, semester, title, exam_type, section_id in conn.execute(
        "SELECT q.id,p.grade,p.semester,p.title,p.exam_type,s.primary_section_id FROM questions q "
        "LEFT JOIN papers p ON p.id=q.paper_id LEFT JOIN question_scope_summary s ON s.question_id=q.id "
        "WHERE q.id IN (SELECT value FROM json_each(?))",
        parameters,
    ):
        if is_entrance_paper({"title": title, "exam_type": exam_type}):
            source_order = len(volume_ids())
        elif volume := curriculum_volume(grade=grade, semester=semester):
            source_order = int(volume["order"])
        else:
            source_order = progress_volume_order(section_id) or legacy_scopes.get(qid)
        result[qid] = _effective_floor(
            decisions.get(qid, {}), public_tags.get(qid, ()), *texts[qid], source_order,
        )
    return result


def _effective_floor(
    decisions: Mapping[str, str], tags: Sequence[Mapping[str, Any]],
    question: str, answer: str, source_order: int | None,
) -> dict[str, Any]:
    manual = decisions.get("manual")
    if manual == RELEASED:
        return _floor(1, "teacher", released=True)
    if manual in volume_ids():
        return _floor(progress_volume_order(manual) or 1, "teacher")
    ai_floor = None
    if stored := decisions.get("ai"):
        try:
            report = normalize_beyond_volume(json.loads(stored))
        except ValueError:
            report = None
        if report:
            evidence = [*report["concepts"]]
            if report["reason"]:
                evidence.append(report["reason"])
            ai_floor = _floor(progress_volume_order(report["required_min_volume_id"]) or 1, "ai", evidence)

    hits = [(order, f'模型标签：{tag["tag_value"]}') for tag in tags
            if tag.get("tag_type") == "model" and (order := _MODEL_ORDERS.get(tag["tag_value"]))]
    if source_order is not None:
        for location, text in (("题干", question), ("参考答案", answer)):
            for order, pattern in _TEXT_SIGNALS:
                if order > source_order:
                    hits.extend((order, f"{location}：{match}") for match in dict.fromkeys(pattern.findall(text)))
    # Automatic checks may raise the minimum, but only a teacher can waive a
    # stronger signal from the question, answer or model tags.
    if ai_floor and ai_floor["effective_min_volume_order"] >= max((order for order, _ in hits), default=1):
        return ai_floor
    if hits:
        return _floor(max(order for order, _ in hits), "local", [reason for _, reason in hits])
    return _floor(1)


def _floor(order: int, source: str | None = None, evidence: Sequence[str] = (),
           *, released: bool = False) -> dict[str, Any]:
    volume = load_curriculum_catalog()["volumes"][order - 1]
    return {
        "effective_min_volume_order": order,
        "effective_min_volume_id": volume["id"],
        "effective_min_volume_label": volume["label"],
        "source": source,
        "evidence": list(evidence),
        "released": released,
    }
