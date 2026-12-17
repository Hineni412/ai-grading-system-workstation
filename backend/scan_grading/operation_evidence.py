"""仅在判分完成后核对动作。输入是定位过的学生笔迹，不以题解、候选或分数填补跳步。"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from fractions import Fraction

from backend.cause_math import (
    ELIMINATE, EXPAND, METHODS, observed_method, verified_numbered_clear, verified_transformations,
)
from backend.error_causes import ambiguous_transposition
from question_bank.taxonomy.key_step_aspects import ASPECTS, match_aspect

_STATES = {"对": "met", "错": "independent", "续": "carried", "疑": "uncertain"}
_MOVE = "sk_bnu24_math_g7_upper_5_2_202"
_CLEAR = "sk_bnu24_math_g7_upper_5_2_201"
_COLLECT = "sk_bnu24_math_g7_upper_3_2_201"
_SYSTEM = "sk_bnu24_math_g8_upper_5_2_981"
_LOSS_WORDS = re.compile("漏|错|误|不对|未|缺|遗漏|算成|反了|少乘|没有|不成立")
_SIGNS = {_MOVE, "sk_bnu24_math_g7_upper_2_2_201", "sk_bnu24_math_g7_upper_2_2_202"}
_COORD = "sk_bnu24_math_g8_upper_3_2_201"
_CONSTRUCT = "sk_bnu24_math_g7_lower_5_2_201"
_PROBABILITY = "sk_bnu24_math_g7_lower_3_3_101"
_RELATION = "sk_bnu24_math_g7_lower_6_3_101"
_LINEAR_MODEL = "sk_bnu24_math_g8_upper_4_4_201"
_POINT_PARAMETER = "sk_bnu24_math_g8_upper_4_3_208"
_NUMBER = r"\d{1,10}(?:\.\d{1,8})?"
_LINEAR = re.compile(rf"([+-]?(?:{_NUMBER})?[a-zA-Z])([+-]{_NUMBER})?")
_CONST = re.compile(rf"([+-]?{_NUMBER})([+-]{_NUMBER})?")
_NO_ARCS = re.compile(r"(?:没有|缺少|缺失|未见|未留|未画|无|漏画).{0,10}(?:弧|作图痕迹)|(?:弧|痕迹).{0,4}(?:缺失|不清|不可见)")
_FUNCTION = re.compile(
    rf"(?<![a-zA-Z0-9])([a-zA-Z])(?:\(([a-zA-Z])\))?="
    rf"[+-]?(?:(?:{_NUMBER})(?:/{_NUMBER})?[×*]?)?([a-zA-Z])(?:[+-]{_NUMBER})?"
    r"(?=$|[,;。(\n\u4e00-\u9fff])"
)


def _normalize(text):
    text = unicodedata.normalize("NFKC", text).replace("−", "-")
    return re.sub(r"[ \t$]|\\(?:left|right|quad|,)", "", text)


def _equation(text):
    text = re.sub(r"^(?:解[:：]?|∴|所以|故|即|:)+", "", text)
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
        if not a or not b or a[0] != b[0] or not a[1] or a[3] or b[1]:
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


def _coordinate_order(ink):
    # 只有横纵各自的值与落笔有序数对均可辨时，才比较书写顺序。单个错答不够。
    x = re.findall(rf"(?:x|横坐标)[=:为]([+-]?{_NUMBER})(?![.\d/+\-])", ink)
    y = re.findall(rf"(?:y|纵坐标)[=:为]([+-]?{_NUMBER})(?![.\d/+\-])", ink)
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
    if (key and key not in ASPECTS and key not in _SIGNS
            and key not in {_COORD, _CLEAR, EXPAND, _SYSTEM, *METHODS}
            and plan.index.match_action(goal, candidates) == key):
        return key
    return None


def _diagnostic_state(key, state, step, aspect, verified, method, candidates, index):
    """动作名称只提名。算式、实际解法或本步扣分原因有矛盾时，不产生进退记录。"""
    if state not in {"met", "independent"}:
        return state
    if key in METHODS and aspect != "对齐系数" and key != method:
        return "uncertain"
    if key in {EXPAND, _CLEAR} or (key == _COLLECT and aspect == "合并系数"):
        if (state == "met") != (key in verified):
            return "uncertain"
    if state == "met" and step.get("achievement") == "none":
        note = str(step.get("missing_or_error") or "")
        if step.get("learning_impact") == "unknown" or not note:
            return "uncertain"
        for clause in re.split(r"[，,；;。]", note):
            if _LOSS_WORDS.search(clause) and index.match_action(clause, (key,)) == key:
                if not aspect or match_aspect(key, clause) in {None, aspect}:
                    return "uncertain"
        # 失分框里的成功操作须能单独印证。一个宽泛的“计算错”不能证明另一个操作正确。
        if (key not in verified and key != method and key not in {_MOVE, _COORD, _CONSTRUCT}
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
        if len({c["state"] for _, c in definitive}) > 1:
            check["state"] = "uncertain"
        if len(group) > 1:
            ids = dict.fromkeys(sid for s, c in group for sid in (c.get("previous_step_id"), s.get("step_id")) if sid)
            check["source_step_ids"] = list(ids)
        step.setdefault(field, []).append(check)


def retain_operations(steps, originals, plan, *, accept_ops=True):
    """动作简称只在本问词表内匹配。细项单独保存，不折算成整个技能的对错。"""
    for step in steps:
        step.pop("operation_checks", None)
        step.pop("aspect_checks", None)
    for position, (step, raw) in enumerate(zip(steps, originals)):
        if (not isinstance(raw, dict) or not step.get("student_evidence") or not step.get("evidence_box")
                or step.get("achievement") not in {"full", "equivalent", "none"}
                or any(step.get(k) != raw.get(k) for k in ("part_id", "step_id"))):
            continue
        candidates = plan.by_part.get(step.get("part_id"), plan.operations)
        ink = _normalize(str(step["student_evidence"]))
        goal = _normalize(plan.goals.get((step.get("part_id"), step.get("step_id")), ""))
        # 老记录可能把评分目标填在“作答体现”后。先扣除复述，余下笔迹单独核验。
        if goal and goal in ink and re.search(r"[\u4e00-\u9fff]", goal):
            ink = re.sub(r"^(?:有效|学生)?作答体现:?", "", ink.replace(goal, "")).strip('。:“”"')
        if not ink or re.fullmatch("无|未作答|空白|无有效作答|未写|未见", ink):
            continue
        explanation = " ".join(str(step.get(k) or "") for k in ("reason", "brief", "missing_or_error"))
        movement = _movement(ink) if _MOVE in candidates else None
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
        method = None
        if isinstance(codes, list) and codes:
            verified = verified_transformations(ink)
            source = plan.first_equations.get(step.get("part_id"))
            if source and verified_numbered_clear(step["student_evidence"], source):
                verified.add(_CLEAR)
            if _SYSTEM in candidates or METHODS.intersection(candidates):
                # 仅在方程组小问内补入有笔迹支撑的实际消元法，绝不回落到“解方程组”。
                method = observed_method(str(step["student_evidence"]))
                alternatives = [k for k in sorted(METHODS) if k in plan.index.names and k not in candidates]
                candidates = (*candidates, *alternatives)
            candidates = (*candidates, *(k for k in sorted(verified) if k in plan.index.names and k not in candidates))
        positive = []
        for code in codes[:12] if isinstance(codes, list) else ():
            if not isinstance(code, str) or not (match := re.fullmatch(r"([对错续疑])[:：\s]?([^:：]{2,20})", code.strip())):
                continue
            action = match[2].strip()
            state = _STATES[match[1]]
            if state == "met":
                positive.append(action)
            key = plan.index.match_action(action, candidates)
            if not key or key == _SYSTEM:
                continue
            if key == _COORD and state in {"met", "independent"} and _coordinate_order(ink) != state:
                continue
            if key == _POINT_PARAMETER and state == "met" and not _has_substitution(ink):
                continue
            if ambiguous and key in _SIGNS and state in {"met", "independent"}:
                state = "uncertain"
            if key == _MOVE and state in {"met", "independent"} and movement != state:
                if movement or (key not in verified and (ink.count("=") < 2 or "移项" not in explanation)):
                    continue
                if (key in verified) != (state == "met"):
                    state = "uncertain"
            aspect = _aspect(key, action, ink)
            if key in ASPECTS and not aspect:
                continue
            if key == _CONSTRUCT and state == "independent" and _NO_ARCS.search(ink):
                continue
            if key == _PROBABILITY and aspect == "列全有利结果" and not re.search(
                    "有利|符合条件|满足条件|事件", action + explanation):
                continue
            state = _diagnostic_state(key, state, step, aspect, verified, method, candidates, plan.index)
            # 明确做过两式加减才认消元。单纯倍乘对齐系数仍只是一项细分动作。
            if key == ELIMINATE and aspect == "加减消元":
                aspect = None
            records[key, aspect].add(state)
        if movement and not step.get("carried_error_from"):
            records[_MOVE, None].add("uncertain" if ambiguous else movement)
        if confirmed := _confirmed_action(plan, candidates, step, ink, positive):
            if (confirmed, None) not in records:
                records[confirmed, None].add("met")
        if records.get((_LINEAR_MODEL, None)) == {"met"} and records.get((_RELATION, None)) == {"met"}:
            # 同一笔迹的「列关系式」和「建立一次函数」只记更具体的一项。
            del records[_RELATION, None]
        # 将可核实的漏列单独定位，后续概率计算仍可标为沿用前错。
        if (_PROBABILITY in candidates and step.get("achievement") == "none"
                and re.search(r"漏[掉列计数写]|少列|未列全|遗漏|只列", explanation)
                and re.search("有利|符合条件|满足条件", explanation)
                and re.search(r"\([^)]+,[^)]+\)|\d+种", ink)):
            records[_PROBABILITY, "列全有利结果"].add("independent")
        for (key, aspect), states in records.items():
            state = next(iter(states)) if len(states) == 1 else "uncertain"
            if not _compatible(step, state):
                continue
            check = {"stable_key": key, "state": state}
            if boundary and key == _MOVE:
                check["previous_step_id"] = steps[position - 1]["step_id"]
            if aspect:
                step.setdefault("aspect_checks", []).append(dict(check, aspect=aspect))
            else:
                step.setdefault("operation_checks", []).append(check)
    _merge_checks(steps)
