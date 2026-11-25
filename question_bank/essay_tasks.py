"""Teacher-facing classifications of the required deliverables in each essay part."""
from __future__ import annotations

import itertools
import json
import re
import unicodedata
from collections import defaultdict
from collections.abc import Mapping

GROUPS = {
    "直接运算": ("数值计算", "式的化简", "化简求值", "因式分解"),
    "代数求解": ("解方程", "解方程组", "解不等式", "解不等式组"),
    "证明与说理": ("几何证明", "代数证明", "判断并说明理由"),
    "作图": ("几何作图", "函数作图", "统计作图", "数轴表示"),
    "求量与求关系": ("几何求量", "求函数关系式", "求指定量"),
    "数据与探究": ("数据分析", "概率分析", "规律归纳", "提出猜想", "解释或比较方案"),
}
PARENT = {kind: group for group, kinds in GROUPS.items() for kind in kinds}
TOOLS = ("尺规", "仅用直尺", "仅用无刻度直尺", "未指定", "待核对")
OBJECTS = ("实数", "有理数", "二次根式", "整式", "分式")
PENDING = "待核对"


def catalog():
    return {"groups": GROUPS, "tools": TOOLS, "objects": OBJECTS}


def output_schema():
    def obj(props):
        return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    def enum(values):
        return {"type": "string", "enum": list(values)}
    task = obj({"kind": enum(PARENT), "tool": enum(("", *TOOLS)), "object": enum(("", *OBJECTS)),
                "grid": {"type": "boolean"}, "application": {"type": "boolean"}, "purpose": {"type": "string"}, "basis": {"type": "string"}})
    part = obj({"label": {"type": "string"}, "pending_reason": {"type": "string"},
                "tasks": {"type": "array", "items": task}})
    return {"type": "array", "items": part}


def _label(value):
    return re.sub(r"[\s第问()（）.．、]", "", unicodedata.normalize("NFKC", str(value or "")))


def part_layout(evidence):
    parts = evidence.get("parts", [])
    if any(not isinstance(p, Mapping) or not isinstance(p.get("part_id"), str) or not p["part_id"] for p in parts):
        return []
    layout = [(p["part_id"], p.get("label") or "整题") for p in parts]
    return layout if len(dict(layout)) == len(layout) else []


def _task(raw):
    if not isinstance(raw, Mapping) or not isinstance(raw.get("kind"), str) or raw["kind"] not in PARENT:
        raise ValueError("任务细类待核对")
    kind = raw["kind"]
    tool, obj = raw.get("tool", ""), raw.get("object", "")
    if tool not in ("", *TOOLS) or obj not in ("", *OBJECTS):
        raise ValueError("工具或运算对象待核对")
    if not all(isinstance(raw.get(key), bool) for key in ("grid", "application")):
        raise ValueError("格点或实际应用属性待核对")
    if kind != "几何作图" and (tool or raw["grid"]):
        raise ValueError("几何工具或格点须对应几何作图任务")
    basis = raw.get("basis")
    if not isinstance(basis, str) or not basis.strip():
        raise ValueError("缺少题面依据")
    purpose = raw.get("purpose", "")
    if not isinstance(purpose, str):
        raise ValueError("实际目的待核对")
    return dict(kind=kind, tool=tool or ("待核对" if kind == "几何作图" else ""),
                object=obj, grid=raw["grid"], application=raw["application"], purpose=purpose.strip() if raw["application"] else "", basis=basis.strip())


def classify_parts(layout, incoming, *, previous=(), source, batch=""):
    """Resolve original part labels without moving a task onto an adjacent part."""
    old = {p["part_id"]: p for p in previous}
    by_id = dict(layout)
    labels = defaultdict(list)
    for pid, label in layout:
        labels[_label(label)].append(pid)
    rows = defaultdict(list)
    unplaced = False
    for raw in incoming:
        if not isinstance(raw, Mapping):
            unplaced = True
            continue
        label = _label(raw.get("label"))
        pid = raw.get("part_id")
        if pid is None:
            matches = labels.get(label, [])
            if len(layout) == 1 and label in ("", "整题", "1"):
                matches = [layout[0][0]]
            pid = matches[0] if len(matches) == 1 else None
        if not isinstance(pid, str) or pid not in by_id or (raw.get("part_id") and label and label != _label(by_id[pid])):
            unplaced = True
        else:
            rows[pid].append(raw)
    result = []
    for pid, label in layout:
        kept = old.get(pid)
        if kept and (not rows[pid] or source != "manual" and
                     (kept["source"] == "manual" or not kept["pending_reason"])):
            result.append(dict(kept))
            continue
        tasks = []
        reason = "小问未归类"
        if len(rows[pid]) == 1:
            raw = rows[pid][0]
            reason = str(raw.get("pending_reason") or "")
            for task in raw.get("tasks", []) if isinstance(raw.get("tasks"), list) else []:
                try:
                    tasks.append(_task(task))
                except ValueError as exc:
                    if source == "manual":
                        raise
                    reason = str(exc)
            if not tasks:
                reason = reason or "小问未归类"
            if kept and source != "manual" and kept["tasks"] and reason:
                for prior in kept["tasks"]:
                    if prior not in tasks:
                        tasks.append(prior)
        elif len(rows[pid]) > 1:
            reason = "小问位置重复"
        if source == "manual" and len(rows[pid]) > 1:
            raise ValueError(reason)
        result.append(dict(part_id=pid, label=label, tasks=tasks, pending_reason=reason,
                           source=source if rows[pid] else "", batch=batch if rows[pid] else ""))
    if unplaced:
        if source == "manual":
            raise ValueError("小问已变化，请重新打开题目")
        for part in result:
            prior = old.get(part["part_id"])
            if part["source"] != "manual" and (prior is None or prior["pending_reason"]):
                part["pending_reason"] = part["pending_reason"] or "有任务无法对应原小问"
    return result


def task_terms(task):
    kind = task["kind"]
    group = PARENT[kind]
    categories = [kind, group]
    if group in ("直接运算", "代数求解"):
        categories.append("运算与求解")
    if task["application"]:
        categories.append("实际应用")
    qualifiers = []
    if task["object"]:
        qualifiers.append(task["object"])
    if task["grid"]:
        qualifiers.append("格点")
    tools = [""]
    if task["tool"]:
        tools.append(task["tool"])
        if task["tool"] == "仅用无刻度直尺":
            tools.append("仅用直尺")
    return {"|".join(filter(None, (category, tool, *extra)))
            for category in categories for tool in tools for size in range(len(qualifiers) + 1)
            for extra in itertools.combinations(qualifiers, size)}


def describe(parts):
    hits = defaultdict(list)
    shared = None
    kinds = []
    incomplete = any(p["pending_reason"] for p in parts)
    for part in parts:
        for task in part["tasks"]:
            terms = task_terms(task)
            for term in terms:
                if part["label"] not in hits[term]:
                    hits[term].append(part["label"])
            shared = terms.copy() if shared is None else shared & terms
            label = task["kind"]
            if label == "几何作图" and task["tool"] not in ("待核对", "未指定", ""):
                label = f'{task["tool"]}作图'
            if label not in kinds:
                kinds.append(label)
    whole = set() if incomplete else (shared or set())
    if "实际应用" in whole:
        practical = [t for p in parts for t in p["tasks"]]
        purposes = {t.get("purpose", "") for t in practical}
        if len(practical) > 1 and (len(purposes) != 1 or "" in purposes):
            whole = {term for term in whole if term.split("|")[0] != "实际应用"}
    if "实际应用" in hits:
        operations = {"运算与求解", "直接运算", "代数求解", *GROUPS["直接运算"], *GROUPS["代数求解"]}
        whole = {term for term in whole if term.split("|")[0] not in operations}
    title = "＋".join(kinds)
    if "实际应用" in whole:
        title = "实际应用" + (f" · {title}" if title else "")
    elif "数值计算" in whole:
        title = "纯计算"
    elif "直接运算" in whole and len(kinds) > 1:
        title = f"纯运算 · {title}"
    elif "几何证明" in whole:
        title = "纯几何证明"
    elif "几何作图" in whole:
        title = f"纯几何作图 · {title}" if title != "几何作图" else "纯几何作图"
    if incomplete:
        title = f"{title} · 部分待核对" if title else PENDING
    return title, hits, whole


def packed(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
