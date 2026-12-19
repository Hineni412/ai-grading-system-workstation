"""在题目候选以外，只根据可复算的书写核对动作。全部沿用六册已有关键步骤。"""
from __future__ import annotations

from math import isqrt
import re

from backend.cause_math import ELIMINATE, POWER, _clean, _NOT_WORK, _UNCONFIRMED, _terms, numeric_actions

LIKE_BASE = "sk_bnu24_math_g7_lower_1_1_201"
BINOMIAL = "sk_bnu24_math_g7_lower_1_3_202"
ROOT = "sk_bnu24_math_g8_upper_2_2_102"
REVERSE = "sk_bnu24_math_g8_lower_2_1_901"
DISCRIMINANT = "sk_bnu24_math_g9_upper_2_2_904"
TRIG = "sk_bnu24_math_g9_lower_1_1_902"
_SIGN = "符号与变向失误"
_RULE = "公式/运算法则错用"
_CALC = "常规计算/化简失误"
_CONCEPT = "概念/定理混淆或误用"


def _facts(work):
    """只匹配完整的等式或连续变形。返回技能、对错、可复核的偏差及相容机制。"""
    lines = [re.sub(r"^(?:解|所以|故|∴|∵|得)", "", line)
             for line in re.split(r"[，,。；;→:：]", work) if line]
    for line in lines:
        if m := re.fullmatch(r"([a-z])\^(\d{1,2})\*?\1\^(\d{1,2})=\1\^(\d{1,3})", line):
            a, b, c = map(int, m.groups()[1:])
            if a and b:
                yield LIKE_BASE, a + b == c, "同底数幂相乘时结果指数写错", (_RULE, _CALC)
        if m := re.fullmatch(r"\(([a-z])([+-])(\d{1,4})\)\^2=\1\^2([+-]\d{0,6}\*?[a-z])?\+(\d{1,8})", line):
            n = int(m[3])
            if n and int(m[5]) == n * n:
                if not m[4]:
                    yield BINOMIAL, False, "完全平方公式漏掉中间项", (_RULE, "漏项/漏乘/系数失误")
                elif m[4].replace("*", "") == f"{m[2]}{2*n}{m[1]}":
                    yield BINOMIAL, True, "", ()
        if m := re.fullmatch(r"√(\d{1,8})=(-?\d{1,5})", line):
            n, result = map(int, m.groups())
            if isqrt(n) ** 2 == n:
                negative = result < 0 and result * result == n
                pattern = "算术平方根取负值" if negative else "算术平方根求值错误"
                yield ROOT, isqrt(n) == result, pattern, (_SIGN, _CONCEPT, _RULE) if negative else (_CALC,)
        if m := re.fullmatch(r"(sin|cos|tan)(30|45|60)°=(1|1/2|√2/2|√3/2|√3/3|√3)", line):
            values = {"sin": ("1/2", "√2/2", "√3/2"), "cos": ("√3/2", "√2/2", "1/2"),
                      "tan": ("√3/3", "1", "√3")}
            value = values[m[1]][("30", "45", "60").index(m[2])]
            yield TRIG, value == m[3], "特殊角三角函数值用错", (_CONCEPT, _RULE)
    for prev, after in zip(lines, lines[1:]):
        m = re.fullmatch(r"-(\d{0,4})([a-z])([<>≤≥])(-?\d{1,7})", prev)
        out = re.fullmatch(r"([a-z])([<>≤≥])(-?\d{1,7})", after)
        if m and out and m[2] == out[1]:
            factor = -int(m[1] or 1)
            reverse = {"<": ">", ">": "<", "≤": "≥", "≥": "≤"}[m[3]]
            if factor and int(out[3]) * factor == int(m[4]) and out[2] in {m[3], reverse}:
                yield REVERSE, out[2] == reverse, "同除负数未改变不等号方向", (_SIGN, _RULE)
        m = re.fullmatch(r"[Δ△]([<>=])0", prev)
        out = re.fullmatch(r"(无实数?根|没有实数?根|有两个(?:不相等|相等)的?实数?根)", after)
        if m and out:
            expected = "<" if out[1].startswith(("无", "没有")) else ">" if "不相等" in out[1] else "="
            yield DISCRIMINANT, m[1] == expected, "判别式符号与实根情况对应错误", (_RULE, _CONCEPT)


def checked_work(ink):
    if not ink or len(ink) > 900 or _NOT_WORK.search(ink) or _UNCONFIRMED.search(ink):
        return {}
    work = _clean(ink.replace("\n", "，").replace("²", "^2").replace("³", "^3"))
    work = re.sub(r"\^\{(\d{1,3})\}", r"^\1", work)
    work = re.sub(r"\\(sin|cos|tan|Delta)(?![a-z])", r"\1", work).replace("Delta", "Δ")
    work = work.replace("<=", "≤").replace(">=", "≥").replace(r"^\circ", "°").replace(r"^{\circ}", "°")
    found = {}
    for key, correct, pattern, kinds in _facts(work):
        entry = ("met", "", ()) if correct else ("independent", pattern, kinds)
        found[key] = entry if found.get(key, entry) == entry else ("uncertain", "", ())
    return found


def _power_text(ink):
    work = _clean(ink.replace("²", "^2").replace("^{2}", "^2"))
    return re.sub(r"^[a-zA-Z](?:\^2)?=", "", work)


def signed_power(ink):
    """明确写出带符号的底数、指数和结果，才能同时核对符号范围与运算。"""
    return bool(re.fullmatch(r"(?:\(-[1-9]\d{0,5}\)|-[1-9]\d{0,5})\^2=-?\d{1,7}", _power_text(ink)))


def _missed_factor(work):
    """只核对同框明确引用的原式和倍乘式。两未知数和常数中恰有一项原样漏乘。"""
    line = r"([a-z0-9+*-]{3,60}=[+-]?\d{1,7})"
    match = re.search(r"(?:^|[,，;；])(?:解:?)?" + line + r"([①-⑥]|\([1-6]\))[,，;；]?\2\*([2-9]|[1-9]\d{1,2})"
                      + r"(?:可?得|→|:)?" + line + r"$", work)
    if not match:
        return False

    def terms(equation):
        left, right = equation.split("=")
        items = _terms(left)
        if len(items) != 2 or not all(x and n for x, n in items) or not int(right):
            return {}
        return {**dict(items), "": int(right)}

    before, after = terms(match[1]), terms(match[4])
    return (len(before) == 3 and before.keys() == after.keys()
            and sum(after[x] == n for x, n in before.items()) == 1
            and all(after[x] in (n, n * int(match[3])) for x, n in before.items()))


def source_error(step, arithmetic, facts, candidates):
    """后步引用只触发核对。错因必须由首步自身一处可复算的偏差证明。"""
    ink = str(step["student_evidence"])
    if (len(ink) > 900 or _NOT_WORK.search(ink) or _UNCONFIRMED.search(ink)
            or _UNCONFIRMED.search(str(step["missing_or_error"]))):
        return None
    errors = [(k, None, kinds) for k, (state, _, kinds) in facts.items() if state != "met"]
    for key, state in arithmetic.items():
        if state == "met":
            continue
        aspect = "计算乘方" if key == POWER and not signed_power(ink) else None
        errors.append((key, aspect, (_CALC, _SIGN) if state == "independent" else ()))
    if ELIMINATE in candidates and _missed_factor(_clean(ink.replace("\n", "，"))):
        errors.append((ELIMINATE, "对齐系数", ("漏项/漏乘/系数失误",)))
    if len(errors) == 1 and step.get("mechanism") in errors[0][2]:
        return errors[0][:2]
    return None


def checked_pattern(skill, kind, ink):
    if skill == POWER and numeric_actions(ink).get(POWER) == "independent":
        work = _power_text(ink)
        if m := re.fullmatch(r"\(-(\d{1,6})\)\^2=-(\d{1,7})", work):
            if int(m[1]) ** 2 == int(m[2]) > 0 and kind in {_SIGN, _RULE, _CALC}:
                return "负数的平方写成负数"
        if m := re.fullmatch(r"-(\d{1,6})\^2=(\d{1,7})", work):
            if int(m[1]) ** 2 == int(m[2]) > 0 and kind in {_SIGN, _RULE, _CALC}:
                return "把幂前的负号算入底数"
        return "平方求值错误" if kind == _CALC else ""
    if skill in {LIKE_BASE, BINOMIAL, ROOT, REVERSE, DISCRIMINANT, TRIG}:
        fact = checked_work(ink).get(skill)
        if fact and fact[0] == "independent" and kind in fact[2]:
            return fact[1]
    return ""
