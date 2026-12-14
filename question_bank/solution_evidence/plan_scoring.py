"""有限方案枚举与最优化共用的判定点约定，独立于具体模型、章节和题号。"""
from __future__ import annotations

import re
import unicodedata


PLAN_GENERATION = """
同一小问要求列出所有有限可行方案并选最优时，用 process_required。先独立求解并核对方案总数。
对可逐项列举的题，依次用下列文字开头写 target，后接本题具体数学要求，不能只给标题。
①“建立方案约束”写实际数量关系或等价建模依据。题面允许时，可从完整有效的直接列举认定建模。
②每个互不相同的可行方案各设一个“列出可行方案”点，写出该方案的具体数量组合，每个 answer_anchor 对应一组。
各方案顺序不限、互不依赖，不能将全部方案打包成一个点或要求学生重复列中间变量取值。
③“列全N种方案”中的 N 换成实际阿拉伯数字，去重后核对无遗漏、无错误方案。题面明确要求说明筛选时才核对筛选依据。
④“比较各方案”核对计算和比较或等价最优性依据。⑤“确定最优结果”单列题目所求最优值或方案。
已给正确最优结果但比较不足时，保留独立结果点。以上不输出分数。仅列举、从已知选项中择优、连续最值题不套用此结构。
设方案数为N，分值充足（至少N+4分）时完整拆出以上N+4点，各方案等分。
分值偏紧也按上述前缀列明所有独立成果，程序依本场实际分值合并比较与结果或相邻方案。
若给出硬性 max_points 上限，允许在同一点用“；”串联上述完整目标，保留每种方案的具体数量及前缀。
"""


def plan_roles(goals):
    """合并后仍按原来各独立目标校验方案总数，返回与实际评分点一一对应的角色。"""
    groups = [re.split(r"[；;]\s*(?=建立方案约束|列出可行方案|列全\d+种方案|比较各方案|确定最优结果)", str(goal))
              for goal in goals]
    roles = _individual_roles(goal for group in groups for goal in group)
    if not roles:
        return ()
    result = []
    start = 0
    for group in groups:
        end = start + len(group)
        result.append(roles[end - 1])
        start = end
    return tuple(result)


def _individual_roles(goals):
    roles, options, count = [], set(), None
    for goal in goals:
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(goal or "")))
        if text.startswith("建立方案约束"):
            roles.append("model")
        elif text.startswith("列出可行方案"):
            option = text[len("列出可行方案"):].lstrip(":,、")
            if not option or option in options:
                return ()
            options.add(option)
            roles.append("option")
        elif match := re.match(r"列全([1-9]\d?)种方案", text):
            count = int(match[1])
            roles.append("complete")
        elif text.startswith("比较各方案"):
            roles.append("compare")
        elif text.startswith("确定最优结果"):
            roles.append("result")
        else:
            return ()
    if len(options) < 2 or count != len(options) or any(roles.count(r) != 1 for r in ("model", "complete", "compare", "result")):
        return ()
    return tuple(roles)


def expand_listed_plans(steps):
    """只拆能从一个旧评分点逐项读出的明确清单，不从约束猜方案。"""
    if plan_roles(s.get("core_goal") for s in steps):
        return steps
    result = []
    for step in steps:
        goal = step.get("core_goal", "")
        if not re.search(r"列出|列全|所有方案|全部方案|可行方案", goal):
            result.append(step)
            continue
        text = "；".join([goal, *step.get("required_elements", [])])
        # 明确写出的数量对或甲乙组合，须与原解声明的方案数完全一致。
        count = re.search(r"([2-9]\d?|[二三四五六七八九十])种(?:可行|不同)?方案", text)
        if not count:
            result.append(step)
            continue
        expected = int(count[1]) if count[1].isdigit() else "零一二三四五六七八九十".index(count[1])
        options = list(dict.fromkeys(re.findall(
            r"甲\s*\d+\s*[\u4e00-\u9fff]?[、，, ]*乙\s*\d+[辆件人盒个本台套张]?|"
            r"[（(]\s*\d+\s*[,，]\s*\d+\s*[)）]", text,
        )))
        if len(options) != expected or len({re.sub(r"\s+", "", v) for v in options}) != expected:
            result.append(step)
            continue
        for i, option in enumerate(options, 1):
            result.append({**step, "step_id": f"{step['step_id']}-option-{i}",
                           "core_goal": f"列出可行方案 {option}", "required_elements": [option],
                           "deduction_rules": [], "counterexamples": [], "equivalent_rules": []})
        result.append({**step, "core_goal": f"列全{expected}种方案"})
    return result if plan_roles(s["core_goal"] for s in result) else steps


def combine_steps(steps):
    """合并本场判定点，保留答案侧锚点及其对应的全部原证据编号。"""
    if len(steps) == 1:
        return steps[0]
    combined = dict(steps[0])
    combined["core_goal"] = "；".join(step["core_goal"] for step in steps)
    for key in ("required_elements", "deduction_rules", "equivalent_rules", "counterexamples", "evidence_point_ids"):
        values = [v for step in steps for v in step.get(key) or ()]
        if values:
            combined[key] = list(dict.fromkeys(values))
    return combined


def fit_plan_steps(part, total):
    """先合并比较与最优，再合并列全；仍不足才将方案均匀分组。"""
    steps = part["steps"]
    if not part.get("requires_plan_enumeration") or not total or total < 1 or len(steps) <= total:
        return steps
    limit = int(total)
    if limit == 1:
        return [combine_steps(steps)]
    roles = plan_roles(s.get("core_goal") for s in steps)
    if roles and roles[0] == "model" and roles[-1] == "result":
        count = roles.count("option")
        if limit == count + 3 and roles[-2:] == ("compare", "result"):
            return [*steps[:-2], combine_steps(steps[-2:])]
        if limit == 2:
            return [combine_steps(steps[:count+1]), combine_steps(steps[count+1:])]
        if count >= limit - 2 and roles[1:count+1] == ("option",) * count:
            return [steps[0], *_group_steps(steps[1:count+1], limit - 2), combine_steps(steps[count+1:])]
    # 旧题没有标准前缀时仍须保留全部数学目标。
    return _group_steps(steps, limit)


def _group_steps(steps, count):
    return [combine_steps(steps[i * len(steps) // count:(i + 1) * len(steps) // count])
            for i in range(count)]
