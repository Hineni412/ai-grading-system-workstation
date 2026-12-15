"""解答题的精简版请求。候选只来自题目，运算判断只附在已核实的卷面步骤上。"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass

from backend.error_causes import MECHANISMS
from backend.scan_grading.scoring_prompt_rules import major_grading_rules
from question_bank.taxonomy.key_step_prerequisites import catalog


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


# 明确的任务和方法优先，其次只补直接先修。无关的题不为凑数附带操作。
_ANCHORS = (
    ("去分母", ("g7_upper_5_2_201",)),
    ("移项", ("g7_upper_5_2_202",)),
    ("去括号", ("g7_upper_3_2_202",)),
    ("合并同类项", ("g7_upper_3_2_201",)),
    ("解方程组|二元一次方程组|消元", (
        "g8_upper_5_2_201", "g8_upper_5_2_202", "g7_upper_5_2_202", "g7_upper_3_2_201",
        "g7_upper_3_2_202", "g8_upper_5_2_203")),
    ("解一元一次方程|解方程|化为标准形式", (
        "g7_upper_5_2_202", "g7_upper_3_2_201", "g7_upper_3_2_202", "g7_upper_5_1_201")),
    ("勾股", ("g8_upper_1_1_102", "g8_upper_1_1_101", "g8_upper_2_2_102")),
    ("全等", ("g7_lower_4_3_101", "g7_lower_4_3_201", "g7_lower_4_2_101")),
    ("二次根式|根式化简", ("g8_upper_2_3_102", "g8_upper_2_3_104", "g8_upper_2_3_105", "g8_upper_2_3_109")),
    ("平方根", ("g8_upper_2_2_101", "g8_upper_2_2_102", "g8_upper_2_2_103")),
    ("对称点|关于.{0,8}轴对称", ("g8_upper_3_3_201", "g8_upper_3_3_206")),
    ("两点.{0,5}距离|坐标.{0,8}距离", ("g8_upper_3_2_204",)),
    ("坐标", ("g8_upper_3_2_201",)),
    ("一次函数|待定系数", ("g8_upper_4_3_206", "g8_upper_4_1_202")),
    ("联立.{0,10}交点|交点.{0,10}联立", ("g8_upper_4_4_204",)),
)


@dataclass(frozen=True)
class CompactPlan:
    instructions: str
    guidance: str
    operations: tuple[str, ...]


def compact_plan(spec, tags=None):
    rubric = spec.rubric
    parts = rubric.get("parts") or []
    targets = [rubric.get("stem_summary"), rubric.get("task_requirements")]
    for p in parts:
        targets.extend([p.get("task_requirements"), p.get("part_label")])
        for step in p.get("steps") or []:
            targets.extend(step.get(k) for k in ("core_goal", "required_elements", "observable_evidence"))
    targets.extend((tags or {}).get(q) for q in spec.detail_question_ids or [spec.question_id])
    topic = "\n".join(str(t) for t in targets if t)
    names, graph, _ = catalog()
    anchors = dict.fromkeys(k for k, name in names.items() if k in topic or name in topic)
    if "坐标" in topic and "面积" in topic:
        anchors["sk_bnu24_math_g8_upper_3_3_203"] = None
    if "坐标" in topic and "中点" in topic:
        anchors["sk_bnu24_math_g8_upper_3_2_205"] = None
    # 混合题先各取一个直接目标，避免代入、消元挤掉函数和几何操作。
    groups = [codes for pattern, codes in _ANCHORS if re.search(pattern, topic)]
    for codes in groups:
        anchors["sk_bnu24_math_" + codes[0]] = None
    for codes in groups:
        anchors.update(dict.fromkeys("sk_bnu24_math_" + code for code in codes[1:]))
    keys = dict.fromkeys(key for key in anchors if key in names)
    for key in anchors:
        keys.update(dict.fromkeys(graph.get(key, ())))
    operations = tuple(keys)[:8]
    # 题型不明确时保留判分要求。示例和诊断提示按题选择。
    systems = any(p.get("equation_policy") for p in parts) or re.search("方程组|消元|联立|大括号", topic)
    visual = any(p.get("response_mode") == "visual_construction" for p in parts)
    instructions = major_grading_rules(
        probability=not topic or re.search("概率|树状图|等可能|随机", topic),
        visual=not topic or visual or re.search("作图|画图|画出|描点|列表|尺规", topic),
        roots=re.search("验根|增根|根式方程", topic), systems=not topic or systems, example=False,
    )
    guidance = [
        "common_part_rules、common_question_tags 适用各小问。analysis_equals_answer 为真时各问解析同本问答案。",
        "独立失分看相邻行、图记和所用条件，写清哪一项如何变化。沿用前错不重复诊断。",
        "独立失分的 mechanism 照抄一项，证据不足选「仅有错答，过程原因未明」，得分或沿用前错填 null。"
        + "、".join(MECHANISMS),
    ]
    if systems or re.search("移项|去分母|解方程", topic):
        guidance.append("区分移项未变号、去分母漏乘整数项、两式相减漏变号、去括号漏乘和合并系数错误。")
    if rubric.get("question_type") == "proof" or re.search("证明|求证|全等|勾股", topic):
        guidance.append("证明写明所用定理及缺少的前提，分类讨论点明漏掉的情况。")
    if operations:
        guidance.extend([
            "判分后另填每步 ops，沿用本步 student_evidence 和框。只标笔迹可定位的实际操作，每种一次，"
            "如 [\"1对\",\"2错\"]。对=本操作正确，错=独立错误，续=沿用前错，疑=可见但无法判断。"
            "无证据填 []。不得从得分、答案、先修关系推断，不改变给分、置信度或复核。",
            "候选 " + "、".join(f"{i}{names[k]}" for i, k in enumerate(operations, 1)),
        ])
    return CompactPlan(instructions, "\n".join(guidance), operations)


_STATES = {"对": "met", "错": "independent", "续": "carried", "疑": "uncertain"}


def retain_operations(steps, originals, operations):
    """诊断不影响分数。缺少笔迹、编号越界、同操作矛盾或与评分冲突时弃用。"""
    for step, raw in zip(steps, originals):
        codes = raw.get("ops")
        if (not isinstance(codes, list) or not step.get("student_evidence") or not step.get("evidence_box")
                or step.get("achievement") == "uncertain"
                or any(step.get(k) != raw.get(k) for k in ("part_id", "step_id"))):
            continue
        judgments = {}
        for code in codes:
            if not isinstance(code, str) or not re.fullmatch("[1-8][对错续疑]", code):
                continue
            number, state = int(code[0]), _STATES[code[1]]
            if number <= len(operations):
                judgments.setdefault(operations[number - 1], set()).add(state)
        checks = []
        for key, states in judgments.items():
            if len(states) != 1:
                continue
            state, = states
            carried = bool(step.get("carried_error_from"))
            if state == "independent" and (step["achievement"] != "none" or carried
                    or not step.get("missing_or_error") or step.get("learning_impact") == "unknown"):
                continue
            if (state == "carried") != carried and state != "uncertain":
                continue
            checks.append({"stable_key": key, "state": state})
        if checks:
            step["operation_checks"] = checks
