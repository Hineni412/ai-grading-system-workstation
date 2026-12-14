"""把原卷读到的应用题书写证据与数学步骤分开结算。"""
from __future__ import annotations

import re

from backend.equation_policy import enumeration_roles, part_policy, point_role
from backend.llm.structured_output import STRING, object_schema


def policies_for(spec):
    return {
        qid: policy for qid in spec.detail_question_ids or [spec.question_id]
        if (policy := part_policy(spec.rubric, qid))
    }


def needs_check(policy):
    return policy["require_setup"] or policy["require_conclusion"] or policy.get("require_verification", False)


def uses_checks(spec):
    return any(needs_check(p) for p in policies_for(spec).values())


def uses_verification(spec):
    return any(p.get("require_verification") for p in policies_for(spec).values())


def check_schema(*, with_verification=False):
    def status(*choices):
        return {"type": "string", "enum": [*choices, "unclear", "not_applicable"]}

    check = object_schema(
        setup=status("present", "missing"),
        setup_evidence=STRING,
        conclusion=status("present", "missing", "reversed"),
        conclusion_evidence=STRING,
        unit=status("correct", "wrong", "missing"),
        **({"verification": status("present", "missing", "invalid"), "verification_evidence": STRING}
           if with_verification else {}),
    )
    return {"anyOf": [check, {"type": "null"}]}


EQUATION_INSTRUCTIONS = """
对有 equation_policy 的小问，按本场逐问要求判分，优先于参考解答的详略和旧的过程措辞。
1. 逐问遵守题面指定解法，允许同一方法的等价写法。建模须列出题意对应的关系式或等价依据。只有最终结果且无有效过程，仍按仅答案规则，不能倒推列式。
2. require_calculation=false 时，列对方程组再直接写解得或写出对应正确值，给足相应求值分，顺序不限。
应用题列对一元一次不等式组、函数或几何题列对代点联立关系后也可直接写解得，常规消元、移项、回代细节均可略。不得据此免除专门考查的数学目标。
require_calculation=true 时按教师要求核对关键求解依据。require_selection=false 时，正确列全整数方案即可获得筛选与列全的相应分，不强求枚举过程。
require_selection=true 时核对筛选依据。题面另求最优方案时才核对比较依据。完整列出各方案的实际数量本身可作结论，不需要再抄一遍。
3. 数学得分与书写分开。设元表述、答句缺失或结尾将已正确求出的两对象写反都不要扣步骤分，score_awarded 仍报数学步骤和，程序另扣。
只有所求结果点已得分才检查实际结论。仅列式、未求对或只求对部分待求量，保留已得步骤分，conclusion 填 not_applicable。
若前面数学求解已错，结尾只沿用该错误不算写反，避免重复扣分。题目只求列全方案时，完整清单本身是有效作答，不套用仅答案上限。
"""

PLAN_INSTRUCTIONS = """
仅对标有 requires_plan_enumeration 的小问，逐项匹配学生写出的不同可行方案，接受等价列表、表格和任意顺序。
建立约束按本题建模点核对。每种方案按其对应评分点独立给分，student_evidence 单独摘录这一组。
明确列出的各组可行方案本身是有效过程，不能当成只写最优结果。同一方案重复出现只计一次。漏列、错列不影响已列对的不同方案，不得将列全作为逐项得分的前提。
列全分要求正确方案全部出现且无多余错误方案。重复项去重核对。仅在 require_selection 为真时另核对筛选依据。
若小问分值紧、同一点合并了多个目标，按本场合并后的整点核对全部目标，不虚增判定点。独立设点时，计算比较和最优结果分开核对。能比较但未写最优值，仍给已达成的比较分。已有有效过程、最优结果正确但缺比较，仍给结果分。
只写最终答案且无任何有效过程仍遵守仅答案上限。已经在数学结果点处理的缺项不再作为同一处缺答扣分。
直接列明实际对象与数量也可作结论。直接列举没有自设变量时免设元。不能以参考步骤的排列限制解法。
"""


def plan_conflicts(rubric, qid, assessments):
    """不从文字猜测方案对错，只标记已给的各项分数或证据明显互相矛盾的情况。"""
    parts = rubric.get("parts") or []
    for part in parts:
        if not part.get("requires_plan_enumeration"):
            continue
        if part.get("part_id") != qid and not (len(parts) == 1 and rubric.get("question_id") == qid):
            continue
        roles = enumeration_roles(part)
        if not roles:
            return ["方案评分点未能逐项对应，请核对部分分"]
        by_id = {s["step_id"]: s for s in assessments}
        options = []
        complete = 0
        for step, role in zip(part["steps"], roles, strict=True):
            row = by_id[step["step_id"]]
            if role == "option":
                options.append(row)
            elif role == "complete":
                complete = row["score_awarded"]
        credited = [re.sub(r"\s+", "", row["student_evidence"]) for row in options if row["score_awarded"]]
        issues = []
        if complete and len(credited) != len(options):
            issues.append("有方案未得分却给了列全分，请核对")
        if len(credited) != len(set(credited)):
            issues.append("多个方案引用了相同的笔迹，请核对是否重复计分")
        return issues
    return []


CHECK_INSTRUCTIONS = """
逐问返回 equation_check。无相应要求、空白或仅答案情形填 null。其余从原图重新核对，不凭转写缺字推断漏写。
setup 对应 require_setup。自设变量时说明其意义即 present，无须有“设”字。直接用字母列式未定义为 missing。
题面已定义变量、合法解法未引入未知数或该问不要求设元时填 not_applicable。跨问沿用已定义的同一数量不重复要求设元。
conclusion 对应 require_conclusion。用“答”“∴”“所以”“综上”或直接写清对象与结果的完整结论均为 present。
只有变量数值且没有实际结论为 missing。数学求解正确但答句将两对象对调为 reversed。仅求 x、y 的值且无需答句时填 not_applicable。
unit 核对实际结论的单位，正确、错误、缺失、不适用分别用 correct、wrong、missing、not_applicable。
setup_evidence 和 conclusion_evidence 分别照录原卷设元与末答。missing 时引用开头列式或末行解等相邻笔迹，不能只写“未写”。
不适用时证据留空。不清楚或卷面不全均填 unclear 并转复核。"""

VERIFICATION_INSTRUCTIONS = """
require_verification=true 时核对验根、排除增根或检验实际意义，已从推导明确排除的不用重写。
有独立验根点时在该点按1分判定，verification 填 not_applicable。无独立点时数学分按已求出的候选根给，
verification 取 present（已检验）、missing（漏验）、invalid（未排除增根或不合题意的解）、unclear 或 not_applicable，
verification_evidence 照录验根或相邻候选根。程序只在已有求根成果且没有为此失分时另扣1分。未求出候选根时不扣。
"""

EXAMPLE_CHECK = dict(setup="present", setup_evidence="甲每件x元，乙每件y元",
                     conclusion="present", conclusion_evidence="∴甲每件8元，乙每件5元", unit="correct")


def _excerpt(check, key):
    value = check.get(key)
    return value.strip()[:500] if isinstance(value, str) else ""


def _contradicts_missing(key, evidence, observed):
    # 只识别与缺项断言冲突的明显笔迹。疑点留给教师，不能由转写反推学生漏写。
    for text in (evidence, observed):
        text = re.sub(r"[\s$]", "", str(text or ""))
        if key == "setup":
            if re.search(r"(?:设|令|记)[^。]{0,40}[a-zA-Z]|[a-zA-Z](?:表示|代表|为)[\u4e00-\u9fff]", text):
                return True
            if re.search(r"[\u4e00-\u9fff]{1,12}[a-zA-Z](?:元|张|个|件|人|辆|千克|米|本|小时)", text):
                return True
        elif key == "verification":
            if re.search(r"检验|验根|代回原方程|舍去|不合题意|是增根|不符合实际", text):
                return True
        else:
            if re.search(r"(?:甲|乙|丙|丁)[\u4e00-\u9fff]{0,8}(?:为|是|共|有|买|租|需)?\d+(?:元|件|人|辆|米|个|本)", text):
                return True
            for clause in re.split(r"答[:：]?|∴|所以|综上|\\therefore", text)[1:]:
                # “∴ x=8, y=5”仍然只给出了变量值。
                if re.search(r"[\u4e00-\u9fff]", re.sub(r"解得|可得|得|即|为|分别是", "", clause)):
                    return True
    return False


def _only_formula(evidence):
    """纯列式、变量值不能直接充当设元说明或应用结论的证据。"""
    text = re.sub(r"(?:解得|所以|得出|因此|可得|答|设|令|解|元|个|张|件|人|辆|千克|米|本|小时)", "", evidence)
    return bool(re.search(r"[=＝]", text) and not re.search(r"[\u4e00-\u9fff]", text))


_PLAN_OUTPUT = re.compile(r"(?:列全[^。；;]*?种(?:可行)?|列出(?:全部|所有)?可行|写出[^。；;]*?)方案(?!的?约束)")


def _result_earned(rubric_steps, assessments):
    """用步骤编号匹配得分，既不以总分推断结果正确，也不假定最后一步是求值。"""
    by_id = {row["step_id"]: row for row in assessments}
    roles = [(step["step_id"], point_role(step.get("core_goal"))) for step in rubric_steps]
    results = [sid for sid, role in roles if role in {"result", "value"}]
    if not results:
        results = [sid for sid, role in roles if role == "branch"]
    if not results:
        # 只要求列举时，方案清单就是所求结果。另有最优结果点时仍以上面的结果点为准。
        results = [
            step["step_id"] for step in rubric_steps
            if _PLAN_OUTPUT.search(re.sub(r"\s+", "", str(step.get("core_goal") or "")))
        ]
    if not results:
        return None
    matched = [by_id.get(sid, {}) for sid in results]
    if any(row.get("achievement") == "none" for row in matched):
        return False
    if any(row.get("achievement") not in {"full", "equivalent"} for row in matched):
        return None
    return all(row.get("score_awarded", 0) > 0 for row in matched)


def assess_writing(policy, detail, score, *, rubric_steps=()):
    """只采纳明确且有笔迹依据的缺项。缺字段或存疑时保留候选分。"""
    raw = detail.pop("equation_check", None)
    check = raw if isinstance(raw, dict) else {}
    reasons, review = [], []
    steps = detail.get("step_assessments") or []
    lost = " ".join(
        f"{step.get('missing_or_error') or ''} {step.get('reason') or ''}"
        for step in steps if step.get("achievement") in {"none", "uncertain"} and not step.get("score_awarded")
    )
    if (not policy["require_calculation"] and re.search(
            r"(?:未|没|缺|省略|跳过|无).{0,12}(?:消元|回代|移项过程|代入过程|求解过程|解方程组的?过程|运算过程)", lost)
            or policy["kind"] == "plans" and not policy["require_selection"]
            and re.search(r"(?:未|没|缺|省略|无).{0,12}(?:筛选|枚举|穷尽|逐一试|逐个试)", lost)):
        review.append("有步骤可能因省略允许简写的过程失分，请核对")
    if re.search(r"(?:未写|没写|缺少|未见|漏写)[“‘「]?(?:设字|答字|设元|答句|答[”’」]字|设[”’」]字)", lost):
        review.append("数学步骤可能因设元或答句失分，请核对是否重复扣分")
    if not needs_check(policy) or score <= 0:
        return 0, [], review

    earned = _result_earned(rubric_steps, steps)
    verification_point = any(point_role(step.get("core_goal")) == "verify" for step in rubric_steps)
    record = {}
    for key, label, duplicate in (
        ("setup", "设元", r"未设|没有设|漏设|缺少设|设元|未说明.*(?:未知|变量)|未知数.*含义"),
        ("conclusion", "答句", r"未写答|缺答|答句|对象写反|未写.*结论"),
        ("verification", "验根", r"检验|验根|增根|舍根|未舍|不合题意|实际意义"),
    ):
        if not policy.get("require_" + key) or key == "verification" and verification_point:
            continue
        if key != "setup" and earned is False:
            record[key] = "not_applicable"
            continue
        state = _excerpt(check, key)
        evidence = _excerpt(check, key + "_evidence")
        record[key] = state
        record[key + "_evidence"] = evidence
        if key == "setup" and state == "not_applicable":
            continue
        valid = {"present", "missing"}
        if key == "conclusion":
            valid.add("reversed")
        elif key == "verification":
            valid.add("invalid")
        if (not evidence or state not in valid or re.search(r"不清|模糊|无法辨认|难以辨认", evidence) or re.fullmatch(
                r"(?:未写|未见|无|没有|缺少|未作答|没写|看不清|未说明|未设)(?:设元|未知数|答句|答|结论|变量含义)?[。.]?", evidence)):
            record[key] = "unclear"
            review.append(f"{label}证据不足，请核对原卷")
            continue
        if key != "verification" and state in {"present", "reversed"} and _only_formula(evidence):
            record[key] = "unclear"
            review.append(f"{label}摘录只有算式或变量值，请核对原卷")
            continue
        if state == "present":
            continue
        if state in {"missing", "invalid"} and _contradicts_missing(key, evidence, detail.get("observed_answer")):
            record[key] = "unclear"
            review.append(f"{label}判为缺失，但摘录中可能已有相应表述，请核对原卷")
            continue
        if re.search(duplicate, lost):
            review.append(f"{label}可能已在数学步骤扣分，请核对")
            continue
        if key != "setup" and earned is not True:
            record[key] = "unclear"
            review.append(f"无法确认求值或结果步骤已得分，暂不扣{label}分")
            continue
        if state == "reversed":
            reasons.append("计算正确但答句中两个对象写反")
            review.append("请核对答句与求解结果的对应")
        elif key == "setup":
            reasons.append("未说明自设未知数的含义")
        elif key == "verification":
            reasons.append("未验根或未排除不合题意的解")
        else:
            reasons.append("未写出题目所求的实际结论")
    if policy["require_conclusion"] and record.get("conclusion") == "present":
        record["unit"] = _excerpt(check, "unit")
        if record["unit"] not in {"correct", "not_applicable"}:
            review.append("答句单位缺失、有误或看不清，请核对")
    amount = min(len(reasons), max(0, int(score)))
    record["deduction"] = amount
    detail["equation_check"] = record
    return amount, reasons, review
