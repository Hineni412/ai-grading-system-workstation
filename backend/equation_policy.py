"""本场解答题的逐问作答要求。历史字段名保持兼容，题库证据不随本场配分修改。"""
from __future__ import annotations

import re
import unicodedata

from question_bank.essay_tasks import GROUPS, classify_parts, task_requirements
from question_bank.solution_evidence.plan_scoring import expand_listed_plans, plan_roles

POLICY_KINDS = ("application", "values", "plans", "system", "general")
FLAGS = ("require_setup", "require_conclusion", "require_calculation", "require_selection")


def valid_policy(value):
    return (
        isinstance(value, dict) and value.get("kind") in POLICY_KINDS
        and all(isinstance(value.get(key), bool) for key in FLAGS)
        and isinstance(value.get("require_verification", False), bool)
        and set(value) <= {"kind", *FLAGS, "require_verification"}
    )


def part_policy(rubric, question_id):
    """同一大题只有一个小问时也支持用大题号提交。"""
    if not isinstance(rubric, dict):
        return None
    for question in rubric.get("questions") or [rubric]:
        if not isinstance(question, dict):
            continue
        parts = question.get("parts") or []
        for part in parts:
            if not isinstance(part, dict):
                continue
            if part.get("part_id") != question_id and not (
                len(parts) == 1 and question.get("question_id") == question_id
            ):
                continue
            policy = part.get("equation_policy")
            if part.get("response_mode") == "process_required" and valid_policy(policy):
                return policy
    return None


def describe_policy(policy):
    lines = []
    if policy["require_setup"]:
        lines.append("自设未知数须说明含义，可不用“设”字，缺失扣1分，题面已给或跨问沿用免重设")
    if policy["require_conclusion"]:
        lines.append("仅算对结果后检查实际结论，可用“∴”“所以”“综上”，缺答或对象写反扣1分")
    else:
        lines.append("无需另写答句")
    lines.append("须展示关键求解过程" if policy["require_calculation"] else "常规联立求解可直接写解得")
    if policy.get("require_verification"):
        lines.append("须验根或检验实际意义，漏验或未舍去不合题意的根扣1分")
    if policy["kind"] == "plans" or policy["require_selection"]:
        lines.append("须说明整数方案筛选依据" if policy["require_selection"] else "列全整数方案即可省略筛选过程，若要求最优方案，仍须比较")
    return "。".join(lines) + "。"


def apply_policy(part, policy):
    part["equation_policy"] = policy
    part["require_final_answer"] = policy["require_conclusion"]
    # 与旧版“有最终答案即可”规则互斥，避免同一缺项扣两次。
    part["presentation_rules"] = [
        rule for rule in part.get("presentation_rules") or []
        if not isinstance(rule, dict) or rule.get("rule_id") != "final_answer_required"
    ]


def _compact(text):
    text = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"[\s$\\{}]", "", text).lower()


def _question_parts(text, count):
    if count == 1:
        return [text]
    marks = list(re.finditer(r"\((\d+)\)", text))
    if [int(m[1]) for m in marks] != list(range(1, count + 1)):
        return [""] * count
    return [text[m.end():marks[i+1].start() if i+1 < count else None] for i, m in enumerate(marks)]


def _asks_for_optimum(text):
    # “最多购进 5 件”是已给的上限，不等同于求最值。
    text = re.sub(r"最(?:多|少|低|高|大|小)(?:可|需|能|应|要|为|得|不超过|购进|购买|买|租用?|生产|安排|配备|有|至|是|达到?|花费){0,3}\d+", "", text)
    return bool(re.search(r"最(?:优|省|低|少|大|小|划算|便宜|多|佳|高)|哪.{0,8}更(?:省|低|划算|便宜)", text))


def asks_for_all_and_optimum(text):
    text = _compact(text)
    all_plans = re.search(
        r"(?:所有|全部|各种|有几种|多少种|列全|分别列出|一一列出|逐一列出|列出各种|列出不同)"
        r"[^。！？?;]{0,16}(?:方案|搭配|组合|安排|租法|买法|分法)", text
    )
    return bool(all_plans and _asks_for_optimum(text))


def enumeration_roles(part):
    policy = part.get("equation_policy") or {}
    if (part.get("response_mode") != "process_required" or not valid_policy(policy)
            or policy["kind"] != "plans"):
        return ()
    return plan_roles(step.get("core_goal") for step in part.get("steps") or [])


def point_role(goal):
    """识别评分目标的数学作用。只把可辨认的结果当作答句检查依据。"""
    text = _compact(goal)
    if "确定最优结果" in text:
        return "result"
    if re.search(r"验根|检验(?:根|解|实际意义|是否|所得)|排除增根|舍去|舍根|去增根|检验$", text):
        return "verify"
    if re.search(r"建立方案约束|建模|数量关系|列式|列(?:出|写)?[^。]{0,16}(?:方程|不等式|关系式)|建立.*关系|代点|联立.*方程", text):
        return "model"
    if re.search(r"分类讨论|分支|第[一二三四五\d]+种情况|^情况[一二三四五\d]|^当.+时|^若.+则", text):
        return "branch"
    if re.search(r"证明|推理|论证|说明理由|比较各方案|关键变形|去分母|移项|列出可行方案|列全\d+种方案", text):
        return "reason"
    if re.search(r"判断(?:结论|正误|是否|结果)|^作出判断|^判断$", text):
        return "judgment"
    if re.search(r"写出(?:答句|结论|结果)|最终(?:结果|结论|答案)|最优(?:值|方案)|得出结论", text):
        return "result"
    if re.search(r"候选根|求(?:出|得)?(?:方程的?)?根|解出|求得|算得|求值|求(?:出|得|解)?(?:甲|乙|丙|丁|[a-z]|第|各|每)|解得|算出|计算结果|"
                 r"(?:求出?|计算|得到|确定|写出).*(?:量|数|价|费|长|宽|率|值|速度|时间|面积|距离|解)|^求.+的值|"
                 r"^(?:[a-z]|甲|乙|丙|丁)(?:=|的值|的?单价|的?数量)|得到[a-z]=", text):
        return "value"
    if re.search(r"消元|回代|代入求|关键推导", text):
        return "reason"
    return "other"


def _requires_verification(text, tasks, practical):
    if re.search(r"分式方程|根式方程|无理方程|验根|增根|舍根|检验实际意义|舍去.*(?:根|不合)|不合题意", text):
        return True
    if any(t["kind"] == "解方程" and t["object"] in {"分式", "二次根式"} for t in tasks):
        return True
    if re.search(r"(?:sqrt|√)[^=。]*[a-z][^。]*=|/[a-z][^。]*=", text):
        return True
    return practical and bool(re.search(r"一元二次方程|[a-z]\^?2[^。]*=", text)) and bool(
        re.search(r"舍|不符合|不满足|应为正|负根|[a-z](?:2)?=-", text))


def _infer_policy(tasks, stem, part, *, context):
    kinds = {t["kind"] for t in tasks}
    basis = " ".join(_compact(t["basis"]) for t in tasks)
    prompt = basis if not stem or "图像" in stem and "随附" in stem else stem
    goals = " ".join(_compact(p.target) for p in part.evidence_points)
    work = _compact(part.full_answer) + goals
    # 在去除公式括号前识别分母含未知数的分式方程，避免把常数分母也当作验根题。
    denominator = re.search(r"\\(?:d|t)?frac\s*\{[^{}]+\}\s*\{[^{}]*[a-z]", str(part.full_answer or ""))
    practical = any(t["application"] for t in tasks) if tasks else bool(
        context or re.search(r"票价|购买|购进|单价|租车|每件|每辆|每千克|实际费用", prompt)
    )
    system = "解方程组" in kinds or re.search(r"解(?:下列|如下|这个|该|二元一次)*方程组", prompt)
    algebra_only = re.search(
        r"(?:求|计算)(?:出|得)?(?:未知数|字母|变量)?[a-z](?:(?:和|与|及|、|,)[a-z])*(?:各自|分别)?的?值(?:[,.。;?!]|$)", prompt
    )
    plans = re.search(r"方案|搭配|最省|最少费用|费用最少|费用最低|最大利润|利润最大|整数解|整数组合|几种租", prompt)
    grouped_plans = plan_roles(p.target for p in part.evidence_points)
    if grouped_plans or asks_for_all_and_optimum(prompt) or plans and (practical or "解释或比较方案" in kinds):
        kind = "plans"
    elif system and not practical:
        kind = "system"
    elif algebra_only:
        kind = "values"
    elif practical:
        kind = "application"
    else:
        kind = "general"
    explicit_selection = re.search(r"(?:写出|展示|说明|证明).{0,12}(?:筛选|枚举|穷尽|无遗漏|没有其他|不重不漏)", prompt)
    general_reason = re.search(r"说明(?:理由|原因|依据)|解释为何", prompt)
    explicit = re.search(r"(?:写出|写明|给出|展示|保留|要求有)(?:完整|详细|具体)?(?:解方程组|解不等式组|求解|计算|消元|解题)?的?过程", prompt)
    direct = kinds.intersection((*GROUPS["直接运算"], *GROUPS["代数求解"]))
    dedicated = any(not t["application"] and t["kind"] in direct for t in tasks)
    return {
        "kind": kind,
        "require_setup": practical and kind != "values",
        "require_conclusion": practical and kind != "values",
        "require_calculation": bool(explicit or kind == "system" or dedicated),
        "require_selection": kind == "plans" and bool(explicit_selection or (general_reason and not _asks_for_optimum(prompt))),
        "require_verification": _requires_verification(prompt + work, tasks, practical) or bool(
            denominator and ("解方程" in kinds or "方程" in prompt)
        ),
    }


def _compact_routine_steps(part, policy, tasks):
    """把旧解析的书写与常规消元证据挂回对应数学成果，不要求照抄这些行。"""
    steps = part.get("steps") or []
    skip_work = (not policy["require_calculation"] and (
        policy["kind"] in {"application", "plans", "values"} or
        any(t["kind"] in {"求函数关系式", "几何求量"} for t in tasks)
    ))
    omitted = []
    for i, step in enumerate(steps):
        goal = _compact(step["core_goal"])
        writing = (policy["require_setup"] and re.match(r"^(?:设元|设未知数|设变量|说明未知数含义)", goal)
                   or policy["require_conclusion"] and re.match(r"^(?:写出?|补写)?(?:答句|作答|实际结论)", goal))
        routine = skip_work and re.search(r"消元|回代|移项|代入消去|解(?:一元一次)?(?:方程组|不等式组)的?过程", goal)
        if (writing or routine) and point_role(goal) not in {"value", "model", "result", "verify", "branch"}:
            omitted.append(i)
    if not omitted or len(steps) - len(omitted) < 2:
        return
    grouped = {i: [step] for i, step in enumerate(steps) if i not in omitted}
    for i in omitted:
        target = next((j for j in grouped if j > i), max(grouped))
        grouped[target].append(steps[i])
    part["steps"] = [
        {**group[0], "evidence_point_ids": list(dict.fromkeys(
            pid for step in group for pid in step.get("evidence_point_ids", ())
        ))}
        for group in grouped.values()
    ]


def configure_equation_parts(structure, items, blocks, images, *, import_mode=False):
    """只投影到新组装的本场评分配置。原卷的有效步骤分逐问优先。"""
    from backend.config_generation.reference_context import printed_budgets

    if import_mode:
        return
    by_ref = {item.source_question_ref: item for item in items}
    by_id = {block["question_id"]: block for block in blocks}
    for question in structure["rubric"]["questions"]:
        ref = question["question_id"]
        if ref not in by_id or ref not in by_ref or question.get("question_type") not in {"calculation", "comprehensive", "proof"}:
            continue
        item = by_ref[ref]
        block = by_id[ref]
        evidence = {p.part_id: p for p in item.solution_evidence.parts}
        layout = [(pid, p.label or "整题") for pid, p in evidence.items()]
        tasks = {t["part_id"]: t["tasks"] for t in classify_parts(layout, item.essay_tasks or (), source="model")}
        features = {f.get("part_id"): f for f in item.tag_analysis.get("part_features") or [] if isinstance(f, dict)}
        parts = question.get("parts") or []
        stem = next((block[key] for key in ("question_text", "text", "content", "stem") if block.get(key)), "")
        stems = _question_parts(_compact(stem), len(parts))
        _, budgets = printed_budgets(block, parts)
        for part, part_stem, (_, _, marks) in zip(parts, stems, budgets, strict=True):
            mode = part.get("response_mode")
            if marks or mode not in {"process_required", "visual_construction"}:
                continue
            pid = part.get("evidence_part_id") or part.get("part_id")
            if pid not in evidence and len(parts) == len(evidence) == 1:
                pid = next(iter(evidence))
            if pid not in evidence:
                continue
            assigned = tasks[pid]
            feature = features.get(pid, {})
            policy = _infer_policy(assigned, part_stem, evidence[pid], context=feature.get("context") == 1)
            part["task_requirements"] = task_requirements(
                assigned, cases=(feature.get("cases") or 0) >= 1,
                application=policy["kind"] in {"application", "plans", "values"},
            )
            if mode != "process_required":
                continue
            apply_policy(part, policy)
            _compact_routine_steps(part, policy, assigned)
            part.pop("requires_plan_enumeration", None)
            basis = "".join(t["basis"] for t in assigned)
            if policy["kind"] == "plans" and (enumeration_roles(part) or asks_for_all_and_optimum(
                    part_stem if part_stem and "随附" not in part_stem else basis)):
                part["requires_plan_enumeration"] = True
                part["steps"] = expand_listed_plans(part["steps"])
