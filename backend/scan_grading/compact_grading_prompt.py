"""解答题精简请求。词表只在本地解析作答时使用，候选不进入评分上下文。"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass

from backend.scan_grading.scoring_prompt_rules import MECHANISM_RULE, major_grading_rules
from question_bank.taxonomy.key_step_matching import StepIndex, public_index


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
    return CompactPlan("", "", operations, by_part, goals, index, _first_equations(rubric, parts))


def compact_plan(spec, tags=None, *, index: StepIndex | None = None, with_ops=True):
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
    if with_ops:
        guidance.append(
            "判分完成后再填 ops，不改分数、置信度或复核决定。仅记本步笔迹能定位的动作，按实际解法，"
            "包括失分前已做对的中间操作。每项用状态字加动作名，如「对去括号」「错移项」。"
            "对=正确，错=首次独立错误，续=前错延续，疑=存疑。无据、仅有结论或仅判结果的小问填[]。"
            "不从参考解、评分目标或最终答案倒推。")
    return CompactPlan(instructions, "\n".join(guidance), plan.operations, plan.by_part, plan.goals, plan.index,
                       plan.first_equations)
