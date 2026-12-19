"""解答题精简请求。只给本题动作候选，代码随本次请求解析，不参与评分。"""
from __future__ import annotations

import copy
import json
import re
from collections import Counter
from dataclasses import dataclass, field, replace

from backend.scan_grading.operation_labels import SHORT_LABELS
from backend.scan_grading.scoring_prompt_rules import MECHANISM_RULE, major_grading_rules
from question_bank.taxonomy.key_step_aspects import ASPECTS, REFINED
from question_bank.taxonomy.key_step_matching import StepIndex, public_index
from question_bank.taxonomy.linked_operations import FORMULA, SPECIFIC_FORMULAS


def _same(values):
    # JSON 的 false 和 0 在 Python 中相等，评分开关不能这样合并。
    return len({json.dumps(v, ensure_ascii=False, sort_keys=True) for v in values}) == 1


def compact_material(payload):
    """仅上提所有小问共享的完整字段。部分缺项、同义改写和个别例外一律原样保留。"""
    result = copy.deepcopy(payload)
    tags = result["question_tags"]
    if (len(tags) > 1 and set(tags) == set(result["detail_question_ids"])
            and "common_question_tags" not in result and _same(tags.values())):
        result["common_question_tags"] = next(iter(tags.values()))
        del result["question_tags"]

    rubric = result["rubric"]
    parts = rubric.get("parts") or []
    if len(parts) > 1 and "common_part_rules" not in rubric and all(isinstance(p, dict) for p in parts):
        for key in ("presentation_rules", "visual_requirements"):
            if all(key in p for p in parts) and _same(p[key] for p in parts):
                rubric.setdefault("common_part_rules", {})[key] = parts[0][key]
                for p in parts:
                    del p[key]

    answers = result["answer_key"]
    parts = answers.get("parts") or []
    if (parts and "analysis_equals_answer" not in answers
            and all(isinstance(p, dict) and p.get("answer") and _same([p["answer"], p.get("analysis")])
                    for p in parts)):
        answers["analysis_equals_answer"] = True
        for p in parts:
            del p["analysis"]
    return result


def _texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from _texts(item)
    elif isinstance(value, dict):
        for key in ("text", "basis", "label", "tasks", "goal", "target", "stable_key"):
            yield from _texts(value.get(key))


def _rule_text(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if not key.endswith("_base64"):
                yield from _rule_text(child)
    elif isinstance(value, (tuple, list)):
        for child in value:
            yield from _rule_text(child)
    elif isinstance(value, str):
        yield value


def _question_evidence(spec, tags):
    """显式小问目标优先。题干、方法和参考解析用于补充，学生笔迹和错因标签不参与选词。"""
    def fields(part_id, priority, record, keys):
        for key in keys:
            for text in _texts(record.get(key)):
                yield part_id, priority, text

    for part in spec.rubric.get("parts") or ():
        pid = str(part.get("part_id") or "")
        for step in part.get("steps") or ():
            yield from fields(pid, 16, step, ("core_goal", "measured_skills"))
            yield from fields(pid, 12, step, ("required_elements", "observable_evidence"))
        yield from fields(pid, 14, part, ("task_requirements", "part_label", "stem_summary"))
    yield from fields("", 10, spec.rubric, ("stem_summary", "task_requirements", "question_text"))
    for qid in spec.detail_question_ids or [spec.question_id]:
        yield from fields(qid, 6, (tags or {}).get(qid) or {}, ("sub_skill", "method", "knowledge_point", "model"))
    for part in spec.answer_key.get("parts") or ():
        yield from fields(str(part.get("part_id") or ""), 4, part, ("analysis", "step_milestones"))
    yield from fields("", 4, spec.answer_key, ("analysis", "step_milestones"))


@dataclass(frozen=True)
class CompactPlan:
    instructions: str
    guidance: str
    operations: tuple[str, ...]
    by_part: dict[str, tuple[str, ...]]
    goals: dict[tuple[str, str], str]
    index: StepIndex
    first_equations: dict[str, str]
    choices: dict[str, tuple[str, str]] = field(default_factory=dict)
    extra_part: str = ""
    # 分配短码的范围和本地自由短名的匹配范围分开保存。
    offered: dict[str, frozenset[str]] = field(default_factory=dict)
    compact_scope: bool = False
    brief_actions: bool = False
    # 本问直接关联且有独立解题依据的步骤。合问时保留原分段边界。
    anchored_steps: dict[tuple[str, str], frozenset[str]] = field(default_factory=dict)

    def choices_for(self, part):
        keys = self.offered.get(part, ())
        return {code: pair for code, pair in self.choices.items() if pair[0] in keys}


def _options(plan, key, letter, *, expand=False):
    if key == "sk_bnu24_math_g8_upper_5_2_981":
        return {}
    items = ASPECTS.get(key, ()) if expand or key not in REFINED else ()
    options = {letter + str(i): (key, name) for i, (name, _) in enumerate(items, 1)}
    if not options:
        options = {letter: (key, plan.index.names[key])}
    if any(not name or len(name) > 32 or re.search(r"[\r\n|｜]", name) for _, name in options.values()):
        return {}
    return options


_BRIEF_LABELS = {
    "三角形内角和与锐角互余": "三角形角和及互余",
    "按对应顺序列比例": "列对应边比",
    "切线垂直于过切点的半径": "切线⊥切点半径",
}
_SHORTER_LABELS = {
    **_BRIEF_LABELS,
    "实际问题建立直角三角形模型": "实际问题建直角三角形",
    "根式化简（提取平方因子）": "根式提取平方因子",
    "判断平方根个数与取值": "平方根个数及值",
    "求整数部分与小数部分": "求整数与小数部分",
    "根式混合运算": "汇总各项求值",
}


def _labels(options, *, brief=False, shorter=False):
    # 只改发给模型的名称。解析仍用完整标准名，细项不替换成上位技能。
    labels = []
    for code, (key, name) in options.items():
        if len(code) == 1:
            name = SHORT_LABELS.get(key.removeprefix("sk_bnu24_math_"), name)
        names = _SHORTER_LABELS if shorter else _BRIEF_LABELS
        labels.append(f"{code}={names.get(name, name) if brief else name}")
    return "｜".join(labels)


def _part_label(plan, part):
    match = re.search(r"(?:^|\()(P\d{1,3})\)?$", part)
    return match[1] if match else f"第{list(plan.by_part).index(part) + 1}问"


def _part_codes(plan, eligible):
    # 同一字母下的细项总是同时分配。仅列字母，不重复动作名。
    if len(eligible) < 2:
        return ""
    groups = {}
    for part in eligible:
        letters = "".join(dict.fromkeys(code[0] for code in plan.choices_for(part)))
        groups.setdefault(letters or "-", []).append(_part_label(plan, part))
    if len(groups) == 1:
        return ""
    prefix = "限" if plan.compact_scope else "各问限用（含细项）"
    return prefix + " ".join(f"{','.join(parts)}:{codes}" for codes, parts in groups.items())


def _action_lines(plan, eligible):
    if not plan.choices:
        return []
    scope = _part_codes(plan, eligible)
    extra = {c: v for c, v in plan.choices.items() if c.startswith("I")}
    label = _labels(extra, brief=plan.compact_scope, shorter=plan.brief_actions)
    exclusive = False
    if plan.compact_scope and plan.extra_part and scope:
        # 共同部分完全相同时，用小问专用标记即可，避免为一个字母重列所有小问。
        if len(extra) == 1 and len({plan.offered[q] - {k for k, _ in extra.values()} for q in eligible}) == 1:
            label = _part_label(plan, plan.extra_part) + "专用:" + label
            scope = ""
            exclusive = True
    elif not plan.compact_scope and label and plan.extra_part:
        label = _part_label(plan, plan.extra_part) + ":" + label
        exclusive = True
    shared = {c: v for c, v in plan.choices.items() if not exclusive or c not in extra}
    labels = _labels(shared, brief=plan.compact_scope, shorter=plan.brief_actions)
    if exclusive:
        labels = "｜".join(filter(None, (labels, label)))
    if plan.compact_scope:
        return ["本题动作 " + (scope + "｜" if scope else "") + labels]
    return [s for s in (scope, "本题动作 " + labels) if s]


def _fill_direct(plan, eligible, tags, evidence, spec):
    """保留原短码和细项，再给有本步依据的直接动作补位。全题合计限增 24 字。"""
    lines = _action_lines(plan, eligible)
    # 新增的换行计入预算，合并原有提示行也不借用省下的换行。
    original_lines = len(lines)
    limit = sum(map(len, lines)) + 24

    def fits(rows):
        return sum(map(len, rows)) + max(0, len(rows) - original_lines) <= limit

    original = len(plan.choices)
    for part in eligible:
        for key in (tags or {}).get(part, {}).get("operation_keys", ()):
            if key not in plan.index.names or key in plan.offered[part]:
                continue
            shared = {c[0]: k for c, (k, _) in plan.choices.items()}
            choices = plan.choices.copy()
            extra_part = plan.extra_part
            if key not in shared.values():
                if len(choices) > original:
                    continue
                letter = next((s for s in "ABCDEFGHI" if s not in shared), "")
                if not letter or not (options := _options(plan, key, letter)):
                    continue
                choices.update(options)
                if letter == "I":
                    extra_part = part
            elif shared.get("I") == key:
                # 同一直接动作也适用于另一问时，改用各问限用表说明范围。
                extra_part = ""
            keys = tuple(dict.fromkeys((*plan.by_part[part], key)))
            offered = {**plan.offered, part: plan.offered[part] | {key}}
            trial = replace(plan, by_part={**plan.by_part, part: keys}, choices=choices, offered=offered,
                            extra_part=extra_part)
            updated = _action_lines(trial, eligible)
            if fits(updated):
                plan, lines = trial, updated
    # 细分只替换本字母，绝不挤出其他父项。挤不下时仍可用父码或明确的动作短名。
    for code, (key, _) in tuple(plan.choices.items()):
        if key not in REFINED or len(code) != 1:
            continue
        phrases = [s for q, _, s in evidence if (q and key in plan.offered.get(q, ()))
                   or (not q and len(plan.by_part) == 1)]
        # 没有细分目标的关联、先修和通用标签只显示父码。
        hits = {name for name, pattern in ASPECTS[key] if any(pattern.search(s) for s in phrases)}
        if not hits:
            continue
        expanded = _options(plan, key, code, expand=True)
        if len(expanded) > 3:
            # 等腰相关定理较多，保留父码容纳未点名的其他定理。
            expanded = {code: plan.choices[code], **{c: pair for c, pair in expanded.items() if pair[1] in hits}}
        choices = {}
        for letter, value in plan.choices.items():
            choices.update(expanded if letter == code else {letter: value})
        trial = replace(plan, choices=choices)
        updated = _action_lines(trial, eligible)
        if fits(updated):
            plan, lines = trial, updated
    # 原分配可能优先照顾了前一问。只从剩余直接关联中选择，不用推测的先修扩展。
    def append_choice(plan, part, key, *, allow_j):
        taken = {c[0] for c in plan.choices}
        inline = len({plan.offered[q] for q in eligible}) == 1 and len(eligible) > 1
        letters = "IABCDEFGH" if inline else "ABCDEFGHI"
        if allow_j:
            letters += "J"
        letter = next((s for s in letters if s not in taken), "")
        if not letter or not (options := _options(plan, key, letter)):
            return None
        keys = tuple(dict.fromkeys((*plan.by_part[part], key)))
        trial = replace(plan, choices={**plan.choices, **options}, compact_scope=True, brief_actions=allow_j,
                        by_part={**plan.by_part, part: keys},
                        offered={**plan.offered, part: plan.offered[part] | {key}},
                        extra_part=part if letter == "I" else plan.extra_part)
        rows = _action_lines(trial, eligible)
        return (trial, rows) if fits(rows) else None

    for part, key in _supported_missing(plan, eligible, tags, evidence, spec):
        if added := append_choice(plan, part, key, allow_j=False):
            plan, lines = added
            break
    # 不改变前面分配的字母。只为冻结判定点和原步骤均对得上的动作使用剩余位置。
    for part in eligible:
        for key in (tags or {}).get(part, {}).get("operation_keys", ()):
            if (part, key) not in plan.anchored_steps or key in plan.offered[part]:
                continue
            if key == FORMULA and SPECIFIC_FORMULAS <= plan.offered[part]:
                continue
            if any(k == key for k, _ in plan.choices.values()):
                continue
            if added := append_choice(plan, part, key, allow_j=True):
                plan, lines = added
    return plan, lines


def _choices(plan, parts=None):
    """A–H 只指本题。复合技能按已有细项编码，避免把部分证据算到整个技能。"""
    choices = {}
    budget = 144
    parts = plan.by_part if parts is None else parts
    for letter, key in zip("ABCDEFGH", plan.operations):
        if not any(key in keys for keys in parts.values()):
            continue
        options = _options(plan, key, letter)
        cost = len(_labels(options)) + 1
        if options and cost <= budget:
            choices.update(options)
            budget -= cost
    return choices


def _extra_choice(plan, parts, shared):
    """保留共享短码，按小问第一、第二候选的顺序查漏。整道大题至多补一项。"""
    visible = {key for key, _ in shared.values()}
    parts = {q: [k for k in keys if _options(plan, k, "I")] for q, keys in parts.items()}
    frequency = Counter(key for keys in parts.values() for key in keys)
    for rank in (0, 1):
        for part, keys in parts.items():
            if rank >= len(keys):
                continue
            key = keys[rank]
            if key in visible or frequency[key] != 1:
                continue
            options = _options(plan, key, "I")
            label = _part_label(plan, part)
            text = label + ":" + _labels(options)
            if options and len(text) + 1 <= 24:
                return part, options
    return "", {}


def _first_equations(rubric, parts):
    """只接受编号与小问一一对应的原题方程组，不猜题序，不使用参考答案。"""
    stem = str(rubric.get("stem_summary") or "")
    if len(stem) > 32000 or "cases" not in stem:
        return {}
    systems = re.findall(
        r"[（(](\d{1,3})[）)]\s*\$?\\begin\{cases\}(.{1,500}?)\\end\{cases\}", stem, re.S)
    if len(systems) != len(parts) or len({n for n, _ in systems}) != len(parts):
        return {}
    result = {}
    for part, (number, system) in zip(parts, systems):
        pid = str(part.get("part_id") or "")
        if not pid.endswith(f"(P{number})") or system.count(r"\\") != 1:
            return {}
        first = system.split(r"\\")[0].strip()
        if len(first) <= 180 and first.count("=") == 1 and ("/" in first or "frac" in first):
            result[pid] = first
    return result


def _positive(text):
    return not re.search("不得|不能|不可(?!能)|不应|错误|禁止|无需|不允许|不接受", text)


def _supplement_texts(spec, part_id):
    """只补本问明确给出的等价解法或推理依据，不把先修和别问的解法带进来。"""
    for data, rows, fields in ((spec.rubric, "steps", ("equivalent_rules",)),
                               (spec.answer_key, "step_milestones", ("justification", "equivalent_rules"))):
        for part in data.get("parts") or ():
            if part.get("part_id") != part_id:
                continue
            for row in part.get(rows) or ():
                if not isinstance(row, dict):
                    continue
                for field in fields:
                    for text in _texts(row.get(field)):
                        if _positive(text):
                            yield text


def _supplement(spec, part_id, index):
    evidence = [(part_id, 4, text) for text in _supplement_texts(spec, part_id)]
    return index.select(evidence, direct_only=True)[:2] if evidence else ()


def _supported_missing(plan, eligible, tags, evidence, spec):
    allocated = {key for key, _ in plan.choices.values()}
    secondary = []
    for part in eligible:
        missing = [k for k in (tags or {}).get(part, {}).get("operation_keys", ())
                   if k in plan.index.names and k not in allocated]
        if not missing:
            continue
        goals = [s for q, priority, s in evidence if q == part and priority >= 12 and _positive(s)]
        reasons = list(_supplement_texts(spec, part))
        targets, hints = plan.index.linked_hints(missing, goals, reasons)
        for key in missing:
            if key in targets or key in plan.by_part[part]:
                yield part, key
            elif key in hints:
                secondary.append((part, key))
    yield from secondary


def operation_plan(spec, tags=None, *, index: StepIndex | None = None, evidence=None):
    rubric = spec.rubric
    parts = rubric.get("parts") or []
    if evidence is None:
        evidence = list(_question_evidence(spec, tags))
    index = index or public_index()
    operations = index.select(evidence)
    by_part = {
        q: index.select(row for row in evidence if row[0] == q or (not row[0] and len(spec.detail_question_ids) == 1))
        for q in spec.detail_question_ids
    }
    goals = {(part.get("part_id"), step.get("step_id")): str(step.get("core_goal") or "")
             for part in parts for step in part.get("steps") or ()}
    anchored = {}
    for part in parts:
        q = part.get("part_id")
        local = (tags or {}).get(q, {})
        points = {str(p): str(s["step_id"]) for s in part.get("steps") or () if s.get("step_id")
                  for p in s.get("evidence_point_ids") or ()}
        for anchor in local.get("operation_anchors", ()):
            key, _, point = anchor.partition(":")
            if key in index.names and key in local.get("operation_keys", ()) and point in points:
                anchored.setdefault((q, key), set()).add(points[point])
    return CompactPlan("", "", operations, by_part, goals, index, _first_equations(rubric, parts),
                       anchored_steps={k: frozenset(v) for k, v in anchored.items()})


def compact_plan(spec, tags=None, *, index: StepIndex | None = None, with_ops=True, action_parts=None):
    rubric = spec.rubric
    parts = rubric.get("parts") or []
    evidence = list(_question_evidence(spec, tags))
    topic = "\n".join(text for _, priority, text in evidence if priority >= 6 and text)
    plan = operation_plan(spec, tags, index=index, evidence=evidence)
    # 短标签可能只写“计算”。题型相关规则也要核对题面、评分要求和参考解法。
    material = "\n".join(_rule_text([topic, rubric, spec.answer_key]))
    systems = any(p.get("equation_policy") for p in parts) or re.search(
        r"方程组|消元|联立|大括号|代入法|加减法|cases|aligned", material)
    visual = any(p.get("response_mode") == "visual_construction" for p in parts)
    instructions = major_grading_rules(
        probability=not topic or re.search("概率|树状图|等可能|随机", material),
        visual=not topic or visual or re.search("作图|画图|画出|描点|列表|尺规", material),
        roots=re.search("验根|增根|根式方程|无理方程", material), systems=not topic or systems, example=False,
        compact=True,
    )
    guidance = [
        "common_part_rules、common_question_tags 各问共用。analysis_equals_answer 为真即解析同答案。",
        "遵守指定方法，保留前后式或图记。",
        MECHANISM_RULE,
    ]
    if systems or re.search("移项|去分母|解方程", topic):
        guidance.append("区分移项、去分母漏乘、两式相减。移项与有理数加减无法区分时标疑。先作差再代入时照录中间式、式号、代入对象及消元所得式，保留原卷引用的方程编号。")
    if re.search("坐标|描点|读点", topic):
        guidance.append("坐标值有误不推断横纵颠倒。")
    if visual:
        guidance.append("分别记录可见圆弧、交点和成图，成图不能证明作图过程。")
    if re.search("概率|等可能|树状图", topic):
        guidance.append("区分列全样本空间、筛选有利结果和计算比值，注明具体漏项。")
    if rubric.get("question_type") == "proof" or re.search("证明|求证|全等|勾股", topic):
        guidance.append("证明写明所用定理及缺少的前提，分类讨论点明漏掉的情况。")
    choices, extra_part = {}, ""
    if with_ops:
        guidance.append(
            "判分后填 ops，不影响评分、置信度和复核。仅据本步笔迹标实际动作，含做对的基础运算。"
            "对=正确，错=独立首错，续=前错延续，疑=存疑。标续时核对源步，有据就在源步标错，不从后果倒推。"
            "先查本问候选，动作相同必须用码（如错A、对B1），错法写入reason。确无匹配才用动作短名。无据、仅结论或仅判结果填[]。不得强配。")
        eligible = {q: keys for q, keys in plan.by_part.items() if action_parts is None or q in action_parts}
        choices = _choices(plan, eligible)
        extra_part, extra = _extra_choice(plan, eligible, choices)
        # 先保留原有分配（包括小问专用的 I），再用剩余空间补空问。只判结果的问不参与。
        supplements = {q: found for q, keys in eligible.items()
                       if not any(_options(plan, key, "I") for key in keys)
                       and (found := _supplement(spec, q, plan.index))}
        if supplements:
            eligible.update(supplements)
            added = (key for keys in supplements.values() for key in keys)
            operations = tuple(dict.fromkeys((*plan.operations, *added)))[:8]
            plan = replace(plan, by_part={**plan.by_part, **supplements}, operations=operations)
            extended = _choices(plan, eligible)
            if choices.items() <= extended.items():
                choices = extended
            if not extra:
                extra_part, extra = _extra_choice(plan, eligible, choices)
        shared = {k for k, _ in choices.values()}
        offered = {q: frozenset(shared.intersection(keys)) for q, keys in eligible.items()}
        if extra:
            offered[extra_part] |= {k for k, _ in extra.values()}
        choices.update(extra)
        plan = replace(plan, choices=choices, extra_part=extra_part, offered=offered)
        plan, lines = _fill_direct(plan, eligible, tags, evidence, spec)
        guidance.extend(lines)
    return replace(plan, instructions=instructions, guidance="\n".join(guidance))
