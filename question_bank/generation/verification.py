"""Local comparison after the solver has returned its own answer."""
from fractions import Fraction
import re

from .weduboard import Verdict, safe_text


def _plain(text):
    text = text.strip().replace("−", "-").replace("＝", "=").replace("，", ",")
    if len(text) >= 2 and text.startswith("$") and text.endswith("$"):
        text = text.strip("$")
    if text.startswith(r"\(") and text.endswith(r"\)"):
        text = text[2:-2]
    return text.strip().removesuffix("。").strip()


def _number(text):
    # No evaluation of model expressions. Compare only bounded, exact rational values.
    if len(text) > 96:
        return None
    text = re.sub(r"\\(?:d|t)?frac\s*\{(-?\d+)\}\s*\{(\d+)\}", r"\1/\2", text)
    if not re.fullmatch(r"[+-]?(?:\d+/\d+|\d+(?:\.\d+)?|\.\d+)%?", text):
        return None
    try:
        return Fraction(text.removesuffix("%")) / (100 if text.endswith("%") else 1)
    except (ValueError, ZeroDivisionError):
        return None


def matches(question, solved):
    expected, actual = map(_plain, (question["answer"], solved))
    if not expected or not actual:
        return False
    if question["type"] in ("单选", "多选"):
        letters = re.sub(r"[,、\s]", "", actual.upper())
        return len(letters) == len(expected) and "".join(sorted(letters)) == expected
    if question["type"] == "判断":
        return actual.lower() in ({"正确", "对", "√", "true", "t"} if expected == "正确"
                                  else {"错误", "错", "×", "false", "f"})
    if expected == actual:
        return True
    left = re.fullmatch(r"(?:([a-zA-Z])\s*=\s*)?(.+)", expected)
    right = re.fullmatch(r"(?:([a-zA-Z])\s*=\s*)?(.+)", actual)
    if not left or not right or left[1] != right[1]:
        return False
    first, second = _number(left[2]), _number(right[2])
    return first is not None and first == second


def compare(question, raw):
    solution = Verdict.model_validate(raw)
    safe_text(solution.model_dump_json())
    agrees = matches(question, solution.blindAnswer)
    reasons = []
    if not solution.wellPosed:
        reasons.append("题目条件或答案唯一性需要核对")
    if not solution.scopeClean:
        reasons.append("可能涉及超纲内容")
    if not agrees:
        reasons.append("独立解答与参考答案不一致，或无法自动确认等价，请核对")
    return dict(verdict={**solution.model_dump(), "agrees": agrees,
                         "diagnosis": "。".join(filter(None, [*reasons, solution.diagnosis]))},
                passed=not reasons)
