"""仅在判分完成后核对动作。输入是定位过的学生笔迹，不以题解、候选或分数填补跳步。"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from fractions import Fraction

from backend.cause_math import (
    ADD, DIVIDE, MULTIPLY, POWER, SUBTRACT, first_expansion, initial_equation, numeric_actions,
    ELIMINATE, EXPAND, METHODS, RADICAL, observed_method, root_action, verified_numbered_clear, verified_transformations,
)
from backend.error_causes import ambiguous_transposition
from backend.verified_operations import REVERSE, checked_work, signed_power, source_error
from question_bank.taxonomy.key_step_aspects import ASPECTS, REFINED, match_aspect
from question_bank.taxonomy.linked_operations import (
    FORMULA, GEOMETRY, RADICALS, RATIONALIZE, READ_POINT, SPECIFIC_FORMULAS, TOTAL, geometry_work, observed_work,
)
from question_bank.taxonomy.step_observation import shows_action

_STATES = {"对": "met", "错": "independent", "续": "carried", "疑": "uncertain"}
_MOVE = "sk_bnu24_math_g7_upper_5_2_202"
_CLEAR = "sk_bnu24_math_g7_upper_5_2_201"
_COLLECT = "sk_bnu24_math_g7_upper_3_2_201"
_SYSTEM = "sk_bnu24_math_g8_upper_5_2_981"
_LOSS_WORDS = re.compile("漏|错|误|不对|未|缺|遗漏|算成|反了|少乘|没有|不成立")
_SIGNS = {_MOVE, ADD, SUBTRACT}
COORD = READ_POINT
_CONSTRUCT = "sk_bnu24_math_g7_lower_5_2_201"
_PROBABILITY = "sk_bnu24_math_g7_lower_3_3_101"
_RELATION = "sk_bnu24_math_g7_lower_6_3_101"
_LINEAR_MODEL = "sk_bnu24_math_g8_upper_4_4_201"
_POINT_PARAMETER = "sk_bnu24_math_g8_upper_4_3_208"
_PYTHAGOREAN = "sk_bnu24_math_g8_upper_1_1_102"
_NUMBER = r"\d{1,10}(?:\.\d{1,8})?"
_VALUE = rf"[+-]?{_NUMBER}(?:/{_NUMBER})?"
_RESULT_ONLY = re.compile(
    rf"(?:答:?)?(?:[a-zA-Z]?[(]{_VALUE},{_VALUE}[)]|"
    rf"(?:(?:[a-zA-Z]|∠[A-Z]{{1,3}})=)?{_VALUE}°?(?:[,;][a-zA-Z]={_VALUE})*)[。.]?"
)
_LEG_SQUARED = rf"(?:{_NUMBER}|[a-zA-Z]{{1,2}}|\([a-zA-Z][+-]{_NUMBER}\))\^2"
_SQUARE_SUM = re.compile(rf"^[a-zA-Z]{{1,2}}\^2={_LEG_SQUARED}\+{_LEG_SQUARED}(?==)")
_LINEAR = re.compile(rf"([+-]?(?:{_NUMBER})?[a-zA-Z])([+-]{_NUMBER})?")
_CONST = re.compile(rf"([+-]?{_NUMBER})([+-]{_NUMBER})?")
_NO_ARCS = re.compile(r"(?:没有|缺少|缺失|未见|未留|未画|无|漏画).{0,10}(?:弧|作图痕迹)|(?:弧|痕迹).{0,4}(?:缺失|不清|不可见)")
_FUNCTION = re.compile(
    rf"(?<![a-zA-Z0-9])([a-zA-Z])(?:\(([a-zA-Z])\))?="
    rf"[+-]?(?:(?:{_NUMBER})(?:/{_NUMBER})?[×*]?)?([a-zA-Z])(?:[+-]{_NUMBER})?"
    r"(?=$|[,;。(\n\u4e00-\u9fff])"
)


def _normalize(text):
    text = unicodedata.normalize("NFKC", text.replace("²", "^2")).replace("−", "-")
    return re.sub(r"[ \t$]|\\(?:left|right|quad|,)", "", text)


def _equation(text):
    text = re.sub(r"^(?:解[:：]?|∴|所以|故|即|:)+", "", text)
    # 2x=14-6=20 中要分开核验移项和减法，不能用末尾的 20 反推符号。
    if text.count("=") == 2:
        term, calculation, result = text.split("=")
        if (_LINEAR.fullmatch(term) and (pair := _CONST.fullmatch(calculation))
                and pair[2] and re.fullmatch(rf"[+-]?{_NUMBER}", result)):
            text = term + "=" + calculation
    if text.count("=") != 1:
        return None
    sides = text.split("=")
    for a, b in (sides, sides[::-1]):
        if (term := _LINEAR.fullmatch(a)) and (value := _CONST.fullmatch(b)):
            return term[1], term[2], value[1], value[2]
    return None


def _lines(ink):
    lines = re.split(r"(?:\\(?:Rightarrow|rightarrow|implies)|[,;。⇒→\n]|解得|得|所以)+", ink)
    return [line for line in lines if line]


def _movement(ink):
    """只认相邻的 ax+b=c → ax=c-b；合并成错数时，无法判定学生实际用了哪个符号。"""
    equations = [_equation(line) for line in _lines(ink)]
    for a, b in zip(equations, equations[1:]):
        if not a or not b or a[0] != b[0] or not a[1] or not Fraction(a[1]) or a[3] or b[1]:
            continue
        if b[3]:
            if Fraction(a[2]) != Fraction(b[2]) or abs(Fraction(a[1])) != abs(Fraction(b[3])):
                continue
            return "met" if Fraction(a[1]) == -Fraction(b[3]) else "independent"
        if Fraction(a[2]) - Fraction(a[1]) == Fraction(b[2]):
            return "met"
        return "uncertain"
    return None


def _across_boxes(previous, step, ink):
    # 相同评分小问内，前一步最后一式与本步第一式恰好连续，且两端都能回看。
    if (not previous or not previous.get("part_id") or previous["part_id"] != step.get("part_id")
            or not previous.get("step_id") or previous["step_id"] == step.get("step_id")
            or previous.get("achievement") not in {"full", "equivalent", "none"} or previous.get("carried_error_from")
            or not previous.get("evidence_box") or not previous.get("student_evidence")):
        return None
    left = _lines(_normalize(str(previous["student_evidence"])))
    right = _lines(ink)
    if left and right:
        movement = _movement(left[-1] + "\n" + right[0])
        # 建模说明失分也可能已写出可用等式。此处只验两式间的正确变形，不追记前一步的错。
        if previous["achievement"] == "none" and (movement != "met" or step["achievement"] == "none"):
            return None
        return movement
    return None


def movement_in_work(ink):
    return _movement(_normalize(str(ink)))


def coordinate_order(ink):
    # 只有横纵各自的值与落笔有序数对均可辨时，才比较书写顺序。单个错答不够。
    ink = _normalize(ink)
    def value(name):
        return re.findall(rf"(?<![a-zA-Z0-9.+*/\-])(?:{name})[=:为]([+-]?{_NUMBER})(?![a-zA-Z.\d/+\-*×^])", ink)
    x, y = value("x|横坐标"), value("y|纵坐标")
    pairs = re.findall(rf"\(([+-]?{_NUMBER}),([+-]?{_NUMBER})\)", ink)
    if len(x) != 1 or len(y) != 1 or len(pairs) != 1:
        return None
    xy = (Fraction(x[0]), Fraction(y[0]))
    pair = tuple(map(Fraction, pairs[0]))
    if xy[0] == xy[1]:
        return None
    if pair == xy:
        return "met"
    return "independent" if pair == xy[::-1] else None


def _compatible(step, state):
    carried = bool(step.get("carried_error_from"))
    if state == "independent" and (step.get("achievement") != "none" or carried
                                   or not step.get("missing_or_error") or step.get("learning_impact") == "unknown"):
        return False
    return state == "uncertain" or (state == "carried") == carried


def operation_supported(key, state, ink):
    """新作答与历史记录核对同一段笔迹，不改写旧批注。"""
    if state not in ("met", "independent"):
        return True
    if key in (RADICAL, RADICALS):
        return root_action(ink, combine=key == RADICALS, state=state)
    if key == TOTAL:
        arithmetic = numeric_actions(ink)
        sums = {arithmetic[k] for k in (ADD, SUBTRACT) if k in arithmetic}
        return observed_work(key, ink) and (not sums or sums == {state})
    if key == RATIONALIZE:
        if not observed_work(key, ink):
            return False
        # 对明确写出的 a/√b = c√b/d 核对等式，别把随后一步的计算错归给有理化。
        value = re.sub(r"\s+|\$", "", ink).replace(r"\sqrt", "√")
        value = re.sub(r"√\{(\d+)\}", r"√\1", value)
        value = re.sub(r"\\frac\{([^{}]+)\}\{([^{}]+)\}", r"\1/\2", value)
        match = re.match(r"([+-]?\d{1,7})/√([1-9]\d{0,6})=([+-]?)(\d{0,7})√\2/([1-9]\d{0,6})(?=$|[=，,；;。])", value)
        if match:
            coefficient = int(match[3] + (match[4] or "1"))
            equal = int(match[1]) * int(match[5]) == coefficient * int(match[2])
            return equal == (state == "met")
        return True
    if key not in (GEOMETRY, COORD):
        return True
    order = coordinate_order(ink)
    if key == GEOMETRY:
        return observed_work(key, ink) and not (state == order == "independent")
    # 推导中列出 x、y 和坐标对，并不构成一次独立读图。确有颠倒时保留顺序失误。
    return order == state and (
        state == "independent" or not geometry_work(ink) or bool(re.search("读点|读图|描点|横纵顺序", ink)))


def _supported_operation(plan, step, key, ink):
    # 冻结的解题依据只负责选择候选。合问中仍须逐步核对学生实际使用的方法。
    part = step.get("part_id")
    scope = plan.anchored_steps.get((part, key))
    if scope and str(step.get("step_id")) not in scope:
        return False
    if not scope and key not in plan.by_part.get(part, ()) and any(k == key for _, k in plan.anchored_steps):
        return False
    return not scope or observed_work(key, ink)


def _aspect(key, action, ink):
    if key == _CONSTRUCT:
        # 同一框内可能同时有圆弧、交点、连线。按所报动作逐项核对，不能全归到圆弧上。
        target = match_aspect(key, action)
        if target in {"确定等距点或等半径", "作相交圆弧"}:
            if _NO_ARCS.search(ink):
                return None
            if target == "确定等距点或等半径":
                return target if re.search("等半径|相同半径|等距", ink) else None
            return target if "弧" in ink and re.search("交|相遇", ink) else None
        if target == "确定交点":
            return target if re.search("交点|交于|相交", ink) else None
        if target == "连接或作射线" and re.search("连接|连线|射线", ink):
            return target
        if target == "核对成图" and re.search("射线|直线|平分线|中垂线|平分[角∠]|连接|连线", ink):
            return "核对成图"
        return None
    return match_aspect(key, action)


def _has_substitution(ink):
    """代入后须留下含数值的参数关系。只列参数的最终取值不能证明做过代入。"""
    for expr in re.findall(r"[a-zA-Z0-9.+\-×*/()]{1,100}=[a-zA-Z0-9.+\-×*/()]{1,100}", ink):
        left, right = expr.split("=")
        if not all(re.search(r"[\da-zA-Z]", side) for side in (left, right)):
            continue
        if re.search(r"\d[×*]?[a-zA-Z]|[a-zA-Z][×*]\d|[a-zA-Z][+-]\d|\d[+-][a-zA-Z]", expr):
            return True
    return False


def _confirmed_action(plan, candidates, step, ink, actions):
    """只补能从学生作答本身核对的正确动作。目标或说明单独出现都不算证据。"""
    if step.get("achievement") not in {"full", "equivalent"} or step.get("carried_error_from"):
        return None
    goal = plan.goals.get((step.get("part_id"), step.get("step_id")), "")
    reason = str(step.get("reason") or "")
    if not goal or re.search("未见|未写|仅有答案|无法判断|猜测|存疑|抄题", reason + ink):
        return None
    if re.search("关系式|解析式|函数式|函数关系|一次函数|函数表达式", goal):
        for m in _FUNCTION.finditer(ink):
            if m[1] == m[3] or m[2] and m[2] != m[3]:
                continue
            if _LINEAR_MODEL in candidates:
                return _LINEAR_MODEL
            if _RELATION in candidates:
                return _RELATION
    if (_POINT_PARAMETER in candidates and re.search("参数|系数|待定|(?:求|确定|解).{0,5}[a-zA-Z]", goal)
            and re.search("代入|带入|代点|经过", ink + reason + " ".join(actions))
            and _has_substitution(ink)):
        return _POINT_PARAMETER
    # 不从复合步骤、先修关系或坐标结果反推中间操作。
    key = plan.index.match_action(ink, candidates)
    if (key and (key not in ASPECTS or key in REFINED) and key not in _SIGNS
            and key not in {COORD, _CLEAR, EXPAND, _SYSTEM, *METHODS}
            and plan.index.match_action(goal, candidates) == key):
        return key
    return None


def _diagnostic_state(key, state, step, aspect, verified, method, candidates, index, *, coded):
    """本问短码不要求本地重做一次数学判断。能证伪时仍阻止错记。"""
    if state not in {"met", "independent"}:
        return state
    if key in METHODS and aspect != "对齐系数" and key != method and (method or not coded):
        return "uncertain"
    transformation = key in {EXPAND, _CLEAR} or (key == _COLLECT and aspect == "合并系数")
    if transformation and key in verified and state == "independent":
        return "uncertain"
    if transformation and not coded and key not in verified and state == "met":
        return "uncertain"
    if state == "met" and step.get("achievement") == "none":
        note = str(step.get("missing_or_error") or "")
        if step.get("learning_impact") == "unknown" or not note:
            return "uncertain"
        for clause in re.split(r"[，,；;。]", note):
            if _LOSS_WORDS.search(clause) and index.match_action(clause, (key,)) == key:
                if not aspect or match_aspect(key, clause) in {None, aspect}:
                    return "uncertain"
        # 自由短名仍要有额外依据，不能凭宽泛的“计算错”推断另一个操作正确。
        if (not coded and key not in verified and key != method and key not in {_MOVE, COORD, _CONSTRUCT}
                and not index.match_action(str(step["student_evidence"]), (key,))
                and not index.match_action(note, tuple(c for c in candidates if c != key))):
            return "uncertain"
    return state


def _merge_checks(steps):
    """同小问同一动作只保留一个判断，保留其余证据出处。矛盾判断不计对错。"""
    groups = defaultdict(list)
    for step in steps:
        for field in ("operation_checks", "aspect_checks"):
            for check in step.pop(field, ()):
                identity = step.get("part_id"), field, check["stable_key"], check.get("aspect")
                groups[identity].append((step, check))
    for (_, field, _, _), group in groups.items():
        definitive = [(s, c) for s, c in group if c["state"] in {"met", "independent"}]
        step, check = (definitive or group)[0]
        kinds = {s.get("mechanism") for s, c in definitive if c["state"] == "independent"}
        if len({c["state"] for _, c in definitive}) > 1 or len(kinds) > 1:
            check["state"] = "uncertain"
            check.pop("pattern", None)
        if len(group) > 1:
            ids = dict.fromkeys(sid for s, c in group for sid in (c.get("previous_step_id"), s.get("step_id")) if sid)
            check["source_step_ids"] = list(ids)
        step.setdefault(field, []).append(check)


def _numeric_key(action, observed):
    """只在出现完整数值等式时跨出原题的候选范围。"""
    if re.fullmatch(r"(?:计算|求)?(?:负数的?)?(?:平方|乘方)(?:运算|计算)?", action):
        return POWER if POWER in observed else None
    match = re.fullmatch(r"(?:计算)?(?:整数|有理数|数值)?(加减|加|减|乘|除)(?:法|运算|计算)?", action)
    if match:
        options = {"加": {ADD}, "减": {SUBTRACT}, "加减": {ADD, SUBTRACT}, "乘": {MULTIPLY}, "除": {DIVIDE}}
        keys = options[match[1]].intersection(observed)
        if len(keys) == 1:
            return next(iter(keys))
    return None


def _across_books(index, action, step, ink, state):
    """非算式动作须在全册有效词表内唯一命中，且学生书写中有独立依据。"""
    if (state not in {"met", "independent"} or len(action) < 4 or step.get("carried_error_from")
            or step.get("learning_impact") == "unknown" or not re.search(r"[\u4e00-\u9fff]{2}", ink)
            or not re.search(r"[=<>∥⊥∠△≌∽°\d]", ink) or "sk_" in ink):
        return None
    key = index.match_action(action, tuple(index.names))
    if not key or not shows_action(index, key, ink):
        return None
    if state == "independent":
        reason = str(step.get("missing_or_error") or "")
        if (step.get("learning_impact") != "method" or re.search("正确|无误|可能|或是|存疑", reason)
                or not shows_action(index, key, reason)):
            return None
    return key


def retain_operations(steps, originals, plan, *, accept_ops=True, rubric=None, diagnostics=None):
    """优先匹配本问词表，算式能独立核验时可跨题型。细项不折算成整个技能的对错。"""
    sources = {(s.get("part_id"), s["carried_error_from"]) for s in steps if s.get("carried_error_from")}
    for step in steps:
        step.pop("operation_checks", None)
        step.pop("aspect_checks", None)
    for position, (step, raw) in enumerate(zip(steps, originals)):
        if (not isinstance(raw, dict) or not step.get("student_evidence") or not step.get("evidence_box")
                or step.get("achievement") not in {"full", "equivalent", "none"}
                or any(step.get(k) != raw.get(k) for k in ("part_id", "step_id"))):
            continue
        scoped = plan.choices_for(step.get("part_id"))
        candidates = plan.by_part.get(step.get("part_id"), plan.operations)
        ink = _normalize(str(step["student_evidence"]))
        goal = _normalize(plan.goals.get((step.get("part_id"), step.get("step_id")), ""))
        # 老记录可能把评分目标填在“作答体现”后。先扣除复述，余下笔迹单独核验。
        if goal and goal in ink and re.search(r"[\u4e00-\u9fff]", goal):
            ink = re.sub(r"^(?:有效|学生)?作答体现:?", "", ink.replace(goal, "")).strip('。:“”"')
        if not ink or re.fullmatch("无|未作答|空白|无有效作答|未写|未见", ink):
            continue
        explanation = " ".join(str(step.get(k) or "") for k in ("reason", "brief", "missing_or_error"))
        movement = _movement(ink) if _MOVE in candidates or (accept_ops and _MOVE in plan.index.names) else None
        if movement and _MOVE not in candidates:
            candidates = (*candidates, _MOVE)
        boundary = None
        if _MOVE in candidates and not movement and position and not step.get("carried_error_from"):
            previous = steps[position - 1]
            source = originals[position - 1]
            if isinstance(source, dict) and all(source.get(k) == previous.get(k) for k in ("part_id", "step_id")):
                boundary = _across_boxes(previous, step, ink)
                movement = boundary
        ambiguous = movement == "uncertain" or ambiguous_transposition(explanation)
        records = defaultdict(set)
        codes = raw.get("ops") if accept_ops else None
        verified = set()
        arithmetic = {}
        facts = {}
        expansion = None
        method = None
        if accept_ops:
            verified = verified_transformations(ink)
            if not step.get("carried_error_from"):
                arithmetic = numeric_actions(str(step["student_evidence"]))
                facts = checked_work(str(step["student_evidence"]))
                # 只核对列式。必须有实际平方和、后续运算及明确的局部失误，不能凭末尾边长反推。
                if (_PYTHAGOREAN in candidates and step.get("learning_impact") == "local"
                        and _SQUARE_SUM.match(ink) and re.match(r"勾股(?:定理)?(?:等式|列式)正确[，,。]", explanation.strip())):
                    verified.add(_PYTHAGOREAN)
                verified.update(k for k, v in facts.items() if v[0] == "met")
                verified.update(k for k, v in arithmetic.items() if v == "met")
                if position == 0 and rubric:
                    original = initial_equation(rubric, step.get("part_id"))
                    expansion = first_expansion(original, str(step["student_evidence"]))
                    if expansion == "met":
                        verified.add(EXPAND)
                    if expansion and EXPAND in plan.index.names and EXPAND not in candidates:
                        candidates = (*candidates, EXPAND)
            source = plan.first_equations.get(step.get("part_id"))
            if source and verified_numbered_clear(step["student_evidence"], source):
                verified.add(_CLEAR)
            if _SYSTEM in candidates or METHODS.intersection(candidates):
                # 仅在方程组小问内补入有笔迹支撑的实际消元法，绝不回落到“解方程组”。
                method = observed_method(str(step["student_evidence"]))
                alternatives = [k for k in sorted(METHODS) if k in plan.index.names and k not in candidates]
                candidates = (*candidates, *alternatives)
            candidates = (*candidates, *(k for k in sorted(verified) if k in plan.index.names and k not in candidates))
        proven = tuple(k for k in facts if k in plan.index.names)
        # 个别可复算的等式即使没有 ops 也能独立证明错误。只认本步唯一且与机制相符的错误。
        source_step = accept_ops and (step.get("part_id"), step.get("step_id")) in sources
        if (not source_step and not codes and step.get("achievement") == "none" and not step.get("carried_error_from")):
            wrong = [key for key in proven if facts[key][0] == "independent"]
            if len(wrong) == 1 and step.get("mechanism") in facts[wrong[0]][2]:
                records[wrong[0], None].add("independent")
        positive = []
        confirmed_positive = 0
        for i, code in enumerate(codes[:12] if isinstance(codes, list) else ()):
            if not isinstance(code, str) or not (match := re.fullmatch(r"([对错续疑])[:：\s]?([^:：]{1,20})", code.strip())):
                if diagnostics:
                    diagnostics.mark(position, i, "invalid")
                continue
            action = match[2].strip()
            state = _STATES[match[1]]
            choice = plan.choices.get(action)
            numeric = None
            if choice:
                # 只认发给本问的标准动作，不把事后补出的候选当成选码依据。
                if action not in scoped:
                    if diagnostics:
                        diagnostics.mark(position, i, "wrong_part")
                    continue
                key, action = choice
            elif len(action) < 2 or re.fullmatch(r"[a-zA-Z]\d*", action):
                if diagnostics:
                    diagnostics.mark(position, i, "unknown_code")
                continue
            if (choice or state == "independent") and _RESULT_ONLY.fullmatch(ink):
                if diagnostics:
                    diagnostics.mark(position, i, "result_only")
                continue
            if state == "met":
                positive.append(action)
            if not choice:
                checked = plan.index.match_action(action, proven) if proven else None
                if REVERSE in proven and re.fullmatch("同除负数|不等式变号|不等号变向", action):
                    checked = REVERSE
                numeric = _numeric_key(action, arithmetic)
                key = (numeric or checked or plan.index.match_action(action, candidates)
                       or _across_books(plan.index, action, step, ink, state))
            if not key or key == _SYSTEM or key not in plan.index.names:
                if diagnostics:
                    diagnostics.mark(position, i, "unmatched_name")
                continue
            if diagnostics:
                diagnostics.mark(position, i, "unconfirmed")
            if not _supported_operation(plan, step, key, ink):
                continue
            if (key in arithmetic and state in {"met", "independent"}
                    and state != arithmetic[key]):
                state = "uncertain"
            if key in facts and state in {"met", "independent"} and state != facts[key][0]:
                state = "uncertain"
            if key == EXPAND and expansion and expansion != "met" and state == "met":
                state = "uncertain"
            if not operation_supported(key, state, ink):
                if diagnostics and key in (GEOMETRY, COORD) and coordinate_order(ink):
                    diagnostics.mark(position, i, "conflict")
                continue
            if not choice and key == _POINT_PARAMETER and state == "met" and not _has_substitution(ink):
                continue
            if ambiguous and key in _SIGNS and state in {"met", "independent"}:
                state = "uncertain"
            if key == _MOVE and state in {"met", "independent"} and movement != state:
                if movement:
                    if diagnostics:
                        diagnostics.mark(position, i, "conflict")
                    continue
                if not choice and key not in verified and (ink.count("=") < 2 or "移项" not in explanation):
                    continue
                if (key in verified or not choice) and (key in verified) != (state == "met"):
                    state = "uncertain"
            if numeric == POWER:
                aspect = "计算乘方"
            elif choice and key in ASPECTS and key != _CONSTRUCT:
                aspect = action if len(match[2].strip()) > 1 else None
            else:
                aspect = _aspect(key, action, ink)
            if key in REFINED and key in facts:
                # 可复算的原式已有更精确的本地核验结果，保留原动作与偏差，不能另计细项。
                aspect = None
            elif key == POWER and key in arithmetic and signed_power(step["student_evidence"]):
                aspect = None
            elif key in ASPECTS and key not in REFINED and not aspect:
                continue
            if key == _CONSTRUCT and state == "independent" and _NO_ARCS.search(ink):
                continue
            if key == _PROBABILITY and aspect == "列全有利结果" and not re.search(
                    "有利|符合条件|满足条件|事件", action + explanation):
                continue
            state = _diagnostic_state(key, state, step, aspect, verified, method, candidates, plan.index,
                                      coded=bool(choice))
            # 明确做过两式加减才认消元。单纯倍乘对齐系数仍只是一项细分动作。
            if key == ELIMINATE and aspect == "加减消元" and method == ELIMINATE:
                aspect = None
            if diagnostics:
                if state == "uncertain":
                    diagnostics.mark(position, i, "conflict")
                elif not _compatible(step, state):
                    diagnostics.mark(position, i, "incompatible")
                else:
                    diagnostics.mark(position, i, "matched", key, aspect)
            records[key, aspect].add(state)
            confirmed_positive += int(state == "met")
        if movement and not step.get("carried_error_from"):
            records[_MOVE, None].add("uncertain" if ambiguous else movement)
        if confirmed := _confirmed_action(plan, candidates, step, ink, positive):
            if (_supported_operation(plan, step, confirmed, ink)
                    and operation_supported(confirmed, "met", ink)
                    and not any(key == confirmed for key, _ in records)):
                records[confirmed, None].add("met")
        if any(key in SPECIFIC_FORMULAS for key, _ in records):
            records.pop((FORMULA, None), None)
        # 同一笔迹同时报了新细项及其父码，只保存细项。矛盾时不能选一边计错。
        for key, aspect in tuple(records):
            if aspect and key in REFINED and (key, None) in records:
                records[key, aspect].update(records[key, None])
        for key in {k for k, aspect in records if aspect and k in REFINED}:
            records.pop((key, None), None)
        if records.get((_LINEAR_MODEL, None)) == {"met"} and records.get((_RELATION, None)) == {"met"}:
            # 同一笔迹的「列关系式」和「建立一次函数」只记更具体的一项。
            del records[_RELATION, None]
        # 将可核实的漏列单独定位，后续概率计算仍可标为沿用前错。
        if (_PROBABILITY in candidates and step.get("achievement") == "none"
                and re.search(r"漏[掉列计数写]|少列|未列全|遗漏|只列", explanation)
                and re.search("有利|符合条件|满足条件", explanation)
                and re.search(r"\([^)]+,[^)]+\)|\d+种", ink)):
            records[_PROBABILITY, "列全有利结果"].add("independent")
        # 已报错、存疑、错码或对错矛盾时不补。允许首步只报了另一项正确操作。
        if (source_step and _compatible(step, "independent") and not ambiguous
                and (codes is None or (isinstance(codes, list) and len(codes) == confirmed_positive))
                and all(states == {"met"} for states in records.values())):
            error = source_error(step, arithmetic, facts, candidates)
            if error and error[0] in plan.index.names and not any(k == error[0] for k, _ in records):
                records[error].add("independent")
        for (key, aspect), states in records.items():
            state = next(iter(states)) if len(states) == 1 else "uncertain"
            if not _compatible(step, state):
                continue
            check = {"stable_key": key, "state": state}
            # 只保存本地算式核验出的偏差，不从 AI 的文字中复制分类结果。
            if state == "independent" and key == EXPAND and expansion and expansion != "met":
                check["pattern"] = expansion
            if boundary and key == _MOVE:
                check["previous_step_id"] = steps[position - 1]["step_id"]
            if aspect:
                step.setdefault("aspect_checks", []).append(dict(check, aspect=aspect))
            else:
                step.setdefault("operation_checks", []).append(check)
    _merge_checks(steps)
