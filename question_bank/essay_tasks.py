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


# 每项任务独立挂载。同一小问可同时要求作图、求量和证明。
TASK_REQUIREMENTS = {
    "数值计算": "核对运算顺序、符号与关键变形，简单算术可合并。",
    "式的化简": "核对关键恒等变形和化简成果。",
    "化简求值": "化简成果与代入求值分设两点。未先化简直接代入算对，仅给求值结果分。",
    "因式分解": "核对提取公因式或公式变形，并检查是否分解彻底。",
    "解方程": "核对去分母、移项等关键变形及所得解。",
    "解方程组": "专门求解时核对消元、回代或等价推导及各未知数的解。",
    "解不等式": "核对去分母、移项及乘除负数时的不等号方向。",
    "解不等式组": "核对各不等式求解和公共解集。",
    "几何证明": "交代必要辅助线，核对定理前提和推理链，显见等量过渡可略。",
    "代数证明": "核对适用条件、关键推理与结论，显见等量过渡可略。",
    "判断并说明理由": "判断结论和说理过程分开计分，判断优先给1分。",
    "几何作图": "按指定工具、必要作图痕迹、关键点和所需作图结论句判定。",
    "函数作图": "核对关键点、曲线或线段及端点空实心，列表不逐格拆点。",
    "统计作图": "核对刻度、标注及数据对应的图形，保留独立作图分。",
    "数轴表示": "核对数轴关键点、空实心标注和表示方向。",
    "几何求量": "核对几何依据和所求量。列对联立关系后常规计算可直接写解得。",
    "求函数关系式": "代点关系或联立正确后可直接写解得参数和解析式。题面要求时核对自变量取值范围。",
    "求指定量": "各独立待求量分别认定，同等地位的量等分，求解顺序不限。",
    "数据分析": "核对数据选取、统计量及其实际解释，等价展示和合理顺序均可。",
    "概率分析": "列表法与树状图等价、顺序不限。核对等可能性、完整样本空间与目标概率计算。",
    "规律归纳": "核对归纳依据与一般规律，允许等价表示。",
    "提出猜想": "核对猜想是否符合题设，只在题面要求时核查证明。",
    "解释或比较方案": "核对可行性，求最优时才比较。已知数量上限不等于求最值。",
}
CASE_RULE = "各合法分支独立设点给分，漏掉一支保留其余正确分支的分数，同等地位分支等分。"
APPLICATION_RULE = (
    "应用题单独认定建模与各待求量。列对方程组或一元一次不等式组可直接写解得，"
    "不查常规消元、回代、移项细节，题面明示过程时除外。"
)
ROOT_RULE = "分式方程、根式方程和需舍根的实际二次方程须验根或检验实际意义。漏验、未排增根或未舍不合题意解只扣1分。"


def task_requirements(tasks, *, cases=False, application=False):
    rules = []
    for task in tasks:
        kind = task["kind"]
        if application and kind in GROUPS["代数求解"] and task["application"]:
            rule = APPLICATION_RULE
        else:
            rule = TASK_REQUIREMENTS[kind]
        if kind == "几何作图" and task["tool"] not in {"未指定", "待核对"}:
            rule += f"题面指定{task['tool']}。"
        rules.append(f"{kind} · {rule}")
    if cases:
        rules.append(CASE_RULE)
    return list(dict.fromkeys(rules))


PROCESS_POINT_RULES = (
    "无原卷步骤约束时，过程题按推导顺序至少设两个可独立判定的数学成果。"
    "同一成果的移项、代换、化简合为一点，未要求化简时建式与等价简式只计一次。"
    "各独立所求（如最优方案和最优值）、必要分支与验根分开核对。"
    "题设的直接改写（如由中点得两段相等）写进所用定理的前提，不单设点，题面单独要求时除外。"
    "题面未限定方法时接受等价解法。专门解方程组时，表示未知数与代入同属消元，未限方法也接受加减消元，"
    "求出一个未知数、回代求另一个并写全解可分别认定。"
)


EXAM_TASK_RULES = (
    "只对 exam_source 的无原卷步骤分解答小问按下列实际阅卷尺度提取判定点，同问多任务叠加。"
    "依据题面在 essay_tasks 的 basis 标明所求是变量值、实际数量还是全部方案。\n"
    + "\n".join(f"{kind} · {rule}" for kind, rule in TASK_REQUIREMENTS.items())
    + "\n" + CASE_RULE + ROOT_RULE + "验根单独设点，勿在结果点重复要求。"
    "非应用的纯运算与专门求解保留关键过程，免设元和答句。"
    + APPLICATION_RULE + "应用建模优先于专门求解尺度。"
    "各待求量独立核对，消元、代入、回代可写入 full_answer，不作独立门槛。"
    "设元说明、答句由程序另查，不单列数学分，不并入列式和求值点。参考解答仍示范规范的设、答。"
    "自设变量说明含义即可，已给或跨问沿用免重设。只求字母的值无需答句。"
    "应用题算对结果后才查实际结论。列全整数方案可省略筛选，题面明确要求时除外。"
)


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
