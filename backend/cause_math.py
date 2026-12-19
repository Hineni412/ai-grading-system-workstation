"""Read the operation in saved work. Never infer a score or change the rubric."""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
from math import isqrt
import re

from backend.step_trace import ELIMINATE, METHODS, SUBSTITUTE, _UNCONFIRMED

BACK = "sk_bnu24_math_g8_upper_5_2_203"
METHOD_NAMES = {SUBSTITUTE: "代入消元", ELIMINATE: "加减消元"}
RADICAL = "sk_bnu24_math_g8_upper_2_3_102"
TRANSPOSE = "sk_bnu24_math_g7_upper_5_2_202"
EXPAND = "sk_bnu24_math_g7_upper_3_2_202"
ADD = "sk_bnu24_math_g7_upper_2_2_201"
SUBTRACT = "sk_bnu24_math_g7_upper_2_2_202"
MULTIPLY = "sk_bnu24_math_g7_upper_2_3_201"
DIVIDE = "sk_bnu24_math_g7_upper_2_3_202"
POWER = "sk_bnu24_math_g7_upper_2_4_201"
_EQUATION = r"(?:[①②③④⑤⑥]|\([1-6]\))"
_COMBINE = re.compile(
    rf"{_EQUATION}(?:\*?\d{{1,3}})?[+-](?:\d{{1,3}}\*?)?{_EQUATION}(?:\*\d{{1,3}})?"
    r"|两式(?:相加|相减|作和|作差)")
_ADD = re.compile(r"加减(?:法|消元)|两式[相作]?[加减差和]|相加|相减|倍乘|系数.{0,8}(?:相反|相消)|两式.{0,5}同乘")
_SUB = re.compile(
    rf"{_EQUATION}.{{0,6}}?[代带]入{_EQUATION}|代入(?:法|消元)"
    r"|(?:x=[^=。；,，]{0,20}y|y=[^=。；,，]{0,20}x)[^=。；]{0,16}[代带]入")
_NOT_WORK = re.compile(r"作答体现|评分要求|仅(?:有|写|写出|给出)?(?:结果|答案|结论)|"
                       r"(?:未|没有|并非|并未|不)(?:展示|作答|写出|代入|消元|用|使用|采用|按)|沿用前|跳步|应当|应该|建议")


def _clean(text):
    text = re.sub(r"\s+|\$|\\(?:left|right|,|;|!)", "", str(text or "")[:1500])
    text = re.sub(r"\\sqrt\{(\d{1,8})\}", r"√\1", text)
    return (text.replace("\\sqrt", "√").replace("\\times", "*").replace("\\cdot", "*")
            .replace("\\Rightarrow", "→").replace("\\rightarrow", "→")
            .translate(str.maketrans("（）：＝﹣−＋×·⇒", "():=--+**→")))


def _method_cues(text):
    found = set()
    if _ADD.search(text) or _COMBINE.search(text):
        found.add(ELIMINATE)
    if _SUB.search(text) and not re.search(r"回代|代回", text):
        found.add(SUBSTITUTE)
    return found


def _substitution_after_difference(work):
    """两式作差后仍有两个未知数，后续明确把含参表达式代入才是消元。"""
    combine = list(_COMBINE.finditer(work))
    if not combine or len(work) > 800:
        return False
    tail = work[combine[-1].end():]
    rows = re.split(r"[,，;；。→]+", tail)
    start = re.sub(r"^(?:可?得|:)+", "", rows[0])
    if start.count("=") != 1:
        return False
    sides = [_linear_side(side) for side in start.split("=")]
    if not all(sides):
        return False
    combined = _reduced_form(sides)
    if len(set(combined) - {""}) != 2:
        return False
    for pos, row in enumerate(rows):
        match = re.fullmatch(rf"(?:将|把|得|由.{{1,4}}得)?([a-z])=([0-9a-z+\-/]{{2,36}})({_EQUATION})?", row)
        if not match:
            continue
        var, expr, label = match.groups()
        terms = _fraction_terms(expr)
        variables = {x for x, _ in terms if x}
        if len(variables) != 1 or var in variables or var not in combined:
            continue
        # 所代的式子须能由作差结果整理出来，不能串用另一组等式。
        isolated = _reduced_form(([(var, 1)], terms))
        if combined != {x: n * combined[var] for x, n in isolated.items()}:
            continue
        rest = ",".join(rows[pos+1:])
        source = re.escape(var + "=" + expr)
        if label:
            source = f"(?:{source}|{re.escape(label)})"
        action = re.match(rf"(?:将|把)?{source}[代带]入(?:原式|{_EQUATION})(?:得|可得|,)+", rest)
        if not action:
            continue
        equation = rest[action.end():].split(",")[0]
        if equation.count("=") == 1 and set(re.findall("[a-z]", equation)) == variables:
            return True
    return False


def observed_method(ink):
    """只识别本框的消元动作。评分点、候选用词和最后的解不能证明解法。"""
    work = _clean(ink)
    if _NOT_WORK.search(work) or _UNCONFIRMED.search(work):
        return None
    shown = _method_cues(work)
    if not re.search(r"回代|代回", work) and _substitution_after_difference(work):
        return SUBSTITUTE
    # x=3-y, 2(3-y)+y=5。代入的表达式必须在下一式中可见，不能只是列出两个解。
    lines = re.split(r"[,，;；。→\n]+", str(ink))
    for a, b in zip(lines, lines[1:]):
        assigned = re.fullmatch(r"([a-z])=([0-9a-z*+\-]{2,36})", _clean(a))
        after = _clean(b)
        if not assigned or after.count("=") != 1 or assigned[1] in after:
            continue
        expr = assigned[2]
        if _terms(expr) and len(set(re.findall("[a-z]", expr))) == 1 and f"({expr})" in after:
            shown.add(SUBSTITUTE)
    if len(shown) != 1 or "=" not in work:
        return None
    # “用加减法，x=2，y=1”只声称了方法。没有两式运算或一元中间式就不能认定。
    without_results = re.sub(r"(?<![0-9a-z])[a-z]=[+-]?\d+(?:[./]\d+)?(?=$|[,，;；。\u4e00-\u9fff])", "", work)
    if "=" not in without_results and not _COMBINE.search(work) and not re.search(
            rf"{_EQUATION}.{{0,6}}?[代带]入{_EQUATION}", work):
        return None
    return next(iter(shown))


def resolve_method(target, goal, ink, reason, lost):
    """Return the evidenced method, the required one, or None for an open question."""
    goal, ink, reason = map(_clean, (goal, ink, reason))
    required = _method_cues(goal)
    if "代入" in goal and not re.search("回代|代回", goal):
        required.add(SUBSTITUTE)
    if len(required) != 1 or re.search("任选|任意方法|或用|均可|不限", goal):
        required.clear()
    shown = set()
    if not _NOT_WORK.search(ink) and not _UNCONFIRMED.search(ink):
        shown = _method_cues(ink)
    # Only a description of an actual error can corroborate a method.
    # Suggestions, instructions and omitted work aren't observations.
    if (lost and ink and not _UNCONFIRMED.search(reason) and not _NOT_WORK.search(reason)
            and not re.search(r"或|应|要求|未用|未按|未采用|没有用|改用|可用", reason)
            and re.search(r"错|误|漏|算成|写成|不对|有偏差|未变号", reason)):
        if ELIMINATE in _method_cues(reason) and re.search(r"相减|相加|倍乘|两式", reason):
            shown.add(ELIMINATE)
    if SUBSTITUTE in shown and re.search(r"同乘|作差|作和|两式[加减]|加减|相加|相减|加法|减法", ink):
        return None
    if len(shown) > 1 or required and (target not in required or shown and target not in shown):
        return None
    if shown:
        return next(iter(shown))
    if required:
        return target
    return None


_TERM = re.compile(r"([+-]?)(?:(\d{1,7})(?:\*?([a-z]))?|([a-z]))")


def _terms(expr):
    """A short sum of signed, integer linear terms. Reject partial parses."""
    parts = []
    pos = 0
    while pos < len(expr):
        match = _TERM.match(expr, pos)
        if not match or pos and not match[1]:
            return []
        parts.append((match[3] or match[4] or "", int(match[2] or 1) * (-1 if match[1] == "-" else 1)))
        pos = match.end()
    return parts


def _transpose(text):
    for left, right in zip(text, text[1:]):
        if left.count("=") != 1 or right.count("=") != 1:
            continue
        a, b, c, d = map(_terms, (*left.split("="), *right.split("=")))
        if not all((a, b, c, d)) or not any(x for x, _ in a + b):
            continue
        # Moving a term changes its side and its sign. Retain at least one
        # term on the same side so reversing the equation doesn't qualify.
        def opposite(terms):
            return [(x, -n) for x, n in terms]
        moved = Counter(a) - Counter(c) or Counter(b) - Counter(d)
        if (moved and (Counter(a) & Counter(c) or Counter(b) & Counter(d))
                and Counter(a + opposite(b)) == Counter(c + opposite(d))):
            return True
    return False


def _expansion(before):
    group = re.fullmatch(r"(.*?)([+-]?)(\d{0,5})\*?\(([^()]+)\)([+-].+)?", before)
    if not group:
        return None
    prefix, sign, factor, inner, suffix = group.groups()
    left, middle, right = _terms(prefix), _terms(inner), _terms(suffix or "")
    if (prefix and (not sign or not left)) or (suffix and not right) or len(middle) < 2:
        return None
    value = int(factor or 1) * (-1 if sign == "-" else 1)
    if value:
        return left + right, middle, value


def _expand(text):
    for line in text:
        if line.count("=") != 1:
            continue
        before, after = line.split("=")
        group = _expansion(before)
        if not group:
            continue
        outside, middle, value = group
        if Counter(outside + [(x, n * value) for x, n in middle]) == Counter(_terms(after)):
            return True
    return False


def initial_equation(rubric, part_id):
    """只用本小问明确指定的原方程。多问共用的题干必须能按编号一一切分。"""
    parts = rubric.get("parts") or []
    ids = [p.get("part_id") for p in parts]
    if not part_id or ids.count(part_id) != 1:
        return ""
    stem = parts[ids.index(part_id)].get("stem_summary")
    if not stem:
        stem = str(rubric.get("stem_summary") or "")
        if len(stem) > 32000:
            return ""
        if len(parts) > 1:
            pieces = re.split(r"[（(](\d{1,3})[）)]", stem)
            if len(pieces) != len(ids) * 2 + 1 or any(
                    not str(pid).endswith(f"(P{n})") for pid, n in zip(ids, pieces[1::2])):
                return ""
            stem = pieces[2 + 2 * ids.index(part_id)]
    text = _clean(stem) if len(stem) <= 500 else ""
    match = re.fullmatch(
        r"(?:解(?:下列)?(?:一元一次)?方程[:：]?)?([0-9a-z+*()=-]{5,140})"
        r"(?:[，,]写出(?:解题)?过程)?[。；;]?", text)
    if (match and match[1].count("=") == 1 and all(match[1].split("="))
            and "(" in match[1] and re.search("[a-z]", match[1])):
        return match[1]
    return ""


def first_expansion(equation, ink):
    """只认等号一侧保持不变、另一侧逐项展开的第一行，排除合步和另解。"""
    if not equation or _NOT_WORK.search(ink) or _UNCONFIRMED.search(ink):
        return None
    line = _clean(re.split(r"[\n，,；;。→]", ink.strip(), maxsplit=1)[0])
    line = re.sub(r"^(?:解[:：]?|去括号得|∴)", "", line)
    if line.count("=") != 1:
        return None
    changed = [(a, b) for a, b in zip(equation.split("="), line.split("=")) if a != b]
    if len(changed) != 1:
        return None
    old, new = changed[0]
    group = _expansion(old)
    actual = _terms(new)
    if not group or not actual:
        return None
    outside, terms, factor = group
    expected = Counter(outside + [(x, n * factor) for x, n in terms])
    seen = Counter(actual)
    if seen == expected:
        return "met"
    # 唯一一项保留原系数或漏变号，其余各项逐项完全吻合。
    missing, extra = expected - seen, seen - expected
    if sum(missing.values()) == sum(extra.values()) == 1:
        x, n = next(iter(extra))
        if factor < 0 and (x, -n) in missing and any((v, k * factor) == (x, -n) for v, k in terms):
            return "去括号时漏变号"
        if n and (x, n) in terms and (x, n * factor) in missing:
            return "去括号时漏乘括号内的项"
    return None


_INT = r"[+-]?[0-9]{1,7}"
_PAIR = re.compile(rf"({_INT}|\({_INT}\))([+*÷/-])([0-9]{{1,7}}|\({_INT}\))")
_SQUARE = re.compile(r"(-?[0-9]{1,6}|\(-?[0-9]{1,6}\))\^2")


def numeric_actions(ink):
    """逐对核算明确写出的整数等式。仅凭结果、文字或平方和总数不推断中间运算。"""
    if len(ink) > 1000 or _NOT_WORK.search(ink) or _UNCONFIRMED.search(ink):
        return {}
    work = _clean(ink.replace("²", "^2").replace("^{2}", "^2").replace("\n", "，")).replace(r"\div", "÷")
    findings = {}

    def observe(key, correct):
        state = "met" if correct else "independent"
        findings[key] = state if findings.get(key, state) == state else "uncertain"

    for line in re.split(r"[，,。；;→:：]", work):
        chain = re.sub(r"^(?:解|所以|故|∴|∵|得)", "", line).split("=")
        for left, right in zip(chain, chain[1:]):
            pair = _PAIR.fullmatch(left)
            if pair and re.fullmatch(_INT, right):
                a, b = int(pair[1].strip("()")), int(pair[3].strip("()"))
                if pair[2] in "÷/":
                    if b:
                        observe(DIVIDE, a == int(right) * b)
                    continue
                key, value = {"+": (ADD, a + b), "-": (SUBTRACT, a - b), "*": (MULTIPLY, a * b)}[pair[2]]
                observe(key, value == int(right))
                continue
            bases, values = left.split("+"), right.split("+")
            if (1 <= len(bases) == len(values) <= 2 and all(_SQUARE.fullmatch(v) for v in bases)
                    and all(re.fullmatch(_INT, v) for v in values)):
                squares = [(-1 if v.startswith("-") else 1) * int(v[:-2].strip("()")) ** 2 for v in bases]
                # 两项交换书写顺序也等价，不能逐个判为算错。
                if sorted(squares) == sorted(map(int, values)):
                    observe(POWER, True)
                else:
                    for expected, r in zip(squares, values):
                        observe(POWER, expected == int(r))
    return findings


def _fraction_terms(side):
    """只接受有理系数的一次单项式和常数。不解释嵌套式子。"""
    result = []
    for chunk in re.findall(r"[+-]?[^+-]+", side):
        m = re.fullmatch(r"([+-]?)(\d{0,6})([a-z]?)(?:/(\d{1,6}))?", chunk)
        if not m or not (m[2] or m[3]) or not int(m[4] or 1):
            return []
        result.append((m[3], Fraction(int(m[2] or 1), int(m[4] or 1)) * (-1 if m[1] == "-" else 1)))
    return result if re.fullmatch(r"[+-]?[^+-]+(?:[+-][^+-]+)*", side) else []


_LINEAR_TERM = re.compile(
    r"([+-]?)(?:(\d{0,6})\(([a-z0-9+\-]{1,64})\)(?:/(\d{1,6}))?|"
    r"(\d{1,6}[a-z]?|[a-z])(?:/(\d{1,6}))?)"
)


def _linear_side(side):
    """解析整组分子或整数倍括号，拒绝嵌套、未知语法和不完整匹配。"""
    terms, pos = [], 0
    if len(side) > 140:
        return []
    while pos < len(side):
        item = _LINEAR_TERM.match(side, pos)
        if not item or (pos and not item[1]):
            return []
        group = _terms(item[3] or item[5])
        denom = int(item[4] or item[6] or 1)
        if not group or not denom or item[2] == "0":
            return []
        factor = Fraction(int(item[2] or 1), denom) * (-1 if item[1] == "-" else 1)
        terms.extend((x, n * factor) for x, n in group)
        pos = item.end()
    return terms


def _reduced_form(sides):
    sums = Counter()
    for sign, terms in zip((1, -1), sides):
        for x, n in terms:
            sums[x] += sign * n
    return {x: n for x, n in sums.items() if n}


def _group_cleared(before, after):
    a, b, c, d = map(_linear_side, (*before.split("="), *after.split("=")))
    if not all((a, b, c, d)) or not any(n.denominator > 1 for _, n in a+b):
        return False
    start, end = _reduced_form((a, b)), _reduced_form((c, d))
    # 必须保留全部变量且确实消去分母。孤立的最终解不能证明去分母过程。
    if not start or start.keys() != end.keys() or not any(start) or re.fullmatch(
            r"[a-z]=[+-]?\d+|[+-]?\d+=[a-z]", after):
        return False
    ratio = end[next(iter(start))] / start[next(iter(start))]
    return (ratio.denominator == 1 and abs(ratio) > 1
            and all(n * ratio == end[x] for x, n in start.items())
            and all((v * ratio).denominator == 1 for _, v in a+b))


def _linear_text(work):
    return re.sub(r"\\(?:d|t)?frac\{([0-9a-z+\-]{1,64})\}\{(\d{1,6})\}", r"(\1)/\2", _clean(work))


def verified_numbered_clear(ink, equation):
    """原式只能来自对应小问的题干。须明确引用①并写出变形后的等式。"""
    m = re.match(r"^(?:解:?)?由(?:①|\(1\))(?:可?得|去分母得?)[:，,]?([0-9a-z+\-()]+=[0-9a-z+\-()]+)(?:[，,；;。→]|$)", _clean(ink))
    return bool(m and equation and _cleared(_linear_text(equation), m[1]))


def _cleared(before, after):
    if "/" not in before or "/" in after or before.count("=") != 1 or after.count("=") != 1:
        return False
    if "(" in before or "(" in after:
        return _group_cleared(before, after)
    a, b, c, d = map(_fraction_terms, (*before.split("="), *after.split("=")))
    if not all((a, b, c, d)) or not any(x for x, _ in a + b) or not any(n.denominator > 1 for _, n in a + b):
        return False
    # 同一个非零整数倍，允许换序，拒绝只乘含分母的项。
    top = max(abs(n) for _, n in a + b)
    ratio = max(abs(n) for _, n in c + d) / top
    return ratio.denominator == 1 and ratio > 1 and any(
        all(Counter((x, n * k) for x, n in old) == Counter(new) for old, new in ((a, c), (b, d)))
        for k in (ratio, -ratio))


def _collected(before, after):
    old, new = _terms(before), _terms(after)
    if not new or len(new) >= len(old) or not any(x for x, _ in old):
        return False
    def coefficients(terms):
        result = Counter()
        for var, value in terms:
            result[var] += value
        return result
    return coefficients(old) == coefficients(new)


def verified_transformations(ink):
    """独立核对同一笔迹框内的中间式，不以整个评分点得分代替操作证据。"""
    text = _clean(str(ink).replace("\n", "，"))
    text = re.sub(r"\\(?:d|t)?frac\{([0-9a-z]{1,7})\}\{(\d{1,6})\}", r"\1/\2", text)
    text = _linear_text(text)
    lines = [s for s in re.split(r"[,，;；。→:]+", text) if s]
    result = set()
    lines_to_check = list(lines)
    if _transpose(lines):
        result.add(TRANSPOSE)
    for before, after in zip(lines, lines[1:]):
        if _cleared(before, after):
            result.add("sk_bnu24_math_g7_upper_5_2_201")
        if before.count("=") != 1 or after.count("=") != 1:
            continue
        # 两边只有一边变化，才把相邻方程当成单个恒等变形。
        left, right = before.split("="), after.split("=")
        for i in (0, 1):
            if left[i] == right[i] and left[1-i] != right[1-i]:
                lines_to_check.append(left[1-i] + "=" + right[1-i])
    if _expand(lines_to_check):
        result.add(EXPAND)
    if any(s.count("=") == 1 and _collected(*s.split("=")) for s in lines_to_check):
        result.add("sk_bnu24_math_g7_upper_3_2_201")
    return result


def _solved_line(text, expected=""):
    # One nontrivial linear equation and its verified solution, not a final
    # ordered pair. Never execute student input.
    match = re.match(r"[，,；;:。]*(?:可得|得到|得)?[:，,]?([0-9xy()+*=-]{3,80})"
                     r"[，,；;。→]*(?:解得|可得|得|所以|∴)?[:，,]?([xy])=(-?\d{1,6})(?![\d./xy+-])", text)
    if not match or match[1].count("=") != 1 or (expected and match[2] != expected):
        return False
    line = re.sub(r"(?<![0-9xy])\((-?\d{1,6})\)", r"\1", match[1]).replace("+-", "-").replace("--", "+")
    line = re.sub(r"(?<!\d)(\d{1,6})\*(-?\d{1,6})(?!\d)",
                  lambda m: str(int(m[1]) * int(m[2])), line).replace("+-", "-").replace("--", "+")
    a, b = map(_terms, line.split("="))
    if not a or not b or (len(a) + len(b) < 3 and
                          (expected or not any(x and abs(n) > 1 for x, n in a + b))):
        return False
    delta = a + [(x, -n) for x, n in b]
    return ({x for x, _ in delta if x} == {match[2]} and sum(n for x, n in delta if x) != 0
            and sum(n * (int(match[3]) if x else 1) for x, n in delta) == 0)


def _equations(target, text):
    if target == BACK:
        start = re.search(r"(?<![\dxy])([xy])=(-?\d{1,6})[，,；;]?(?:再)?(?:[代带]入|代回)"
                          rf"(?:原方程|原式|方程|式)?{_EQUATION}?", text)
        return bool(start and _solved_line(text[start.end():], "y" if start[1] == "x" else "x"))
    if target == ELIMINATE:
        action = _COMBINE.search(text)
    else:
        action = _SUB.search(text)
        if action and "代入" in action[0] and not action[0].endswith("法"):
            return _solved_line(re.sub(rf"^{_EQUATION}", "", text[action.end():]))
        return False
    return bool(action and _solved_line(text[action.end():]))


_ROOT_TERM = re.compile(r"([+-]?)(\d{0,6})\*?√(\d{1,7})(?=$|[+-])")


def _root_sum(expr):
    """Compare sums exactly by collecting coefficients of square-free roots."""
    if not expr:
        return None
    terms = Counter()
    pos = 0
    while pos < len(expr):
        m = _ROOT_TERM.match(expr, pos)
        if not m or pos and not m[1]:
            return None
        n, factor = int(m[3]), int(m[2] or 1)
        if n == 0:
            return None
        k = 2
        while k * k <= n:
            while n % (k * k) == 0:
                n //= k * k
                factor *= k
            k += 1
        terms[n] += -factor if m[1] == "-" else factor
        pos = m.end()
    return terms


def same_root_value(ink):
    """只核验整个等式中的单项根式，同号且根内因式相同才可比较系数。"""
    def term(expr):
        match = re.fullmatch(r"([+-]?)(?:(\d{1,6})\*?)?√(?:(\d{1,7})|\((\d{1,7})([a-z]{0,8})\))", expr)
        if match and int(match[2] or 1) and int(match[3] or match[4]):
            return match[1] == "-", int(match[2] or 1) ** 2 * int(match[3] or match[4]), match[5] or ""

    parts = re.sub(r"√\{(\d+[a-z]*)\}", r"√(\1)", _clean(ink)).split("=")
    if len(parts) != 2:
        return False
    left, right = map(term, parts)
    return left is not None and left == right


def root_action(ink, *, combine, state):
    """只核对相邻两行的实际变形，防止把整式后面的错算归给前面的正确动作。"""
    text = _clean(ink.replace("\n", "，"))
    if _NOT_WORK.search(text) or _UNCONFIRMED.search(text):
        return False
    states = set()
    for line in re.split(r"[，,。；;:→]|[\u4e00-\u9fff]+", text):
        chain = line.split("=")
        for before, after in zip(chain, chain[1:]):
            lhs, rhs = _root_sum(before), Counter() if after == "0" else _root_sum(after)
            if lhs is None or rhs is None:
                continue
            left, right = list(_ROOT_TERM.finditer(before)), list(_ROOT_TERM.finditer(after))
            if combine:
                # 要看见同类项和合并后的系数。仅出现两个不同根号不能证明做过合并。
                if len(left) == len({t[3] for t in left}) or len(right) >= len(left):
                    continue
                states.add("met" if lhs == rhs else "independent")
            elif len(left) == len(right) and (len(left) == 1 or lhs == rhs):
                for a, b in zip(left, right):
                    n, m = int(a[3]), int(b[3])
                    if n > m > 1 and n % m == 0 and isqrt(n // m) ** 2 == n // m:
                        if len(left) > 1 and _root_sum(a[0]) != _root_sum(b[0]):
                            continue
                        states.add("met" if _root_sum(a[0]) == _root_sum(b[0]) else "independent")
    return states == {state}


def _radical(lines):
    for line in lines:
        steps = line.split("=")
        for before, after in zip(steps, steps[1:]):
            first, second = _root_sum(before), _root_sum(after)
            if first is not None and second is not None and first != second:
                continue
            for l in _ROOT_TERM.finditer(before):
                if l.start() and not l[1]:
                    continue
                for r in _ROOT_TERM.finditer(after):
                    if r.start() and not r[1] or (l[1] == "-") != (r[1] == "-"):
                        continue
                    a, b = int(l[3]), int(r[3])
                    p, q = int(l[2] or 1), int(r[2] or 1)
                    if (a > b > 1 and q > p > 0 and a % b == 0
                            and isqrt(a // b) ** 2 == a // b and p * p * a == q * q * b):
                        return True
    return False


def proven_completion(target, raw, step):
    """Recover a saved full step only when the actual transformation is present."""
    if (target not in {BACK, RADICAL, TRANSPOSE, EXPAND, *METHODS}
            or (raw.get("achievement") != "full" and not (target in METHODS and raw.get("achievement") == "equivalent"))
            or raw.get("score_awarded") != step.get("max_score") or not step.get("max_score")
            or raw.get("need_review") or raw.get("needs_human_review") or raw.get("carried_error_from")):
        return False
    text = _clean(raw.get("student_evidence"))
    if not text or _NOT_WORK.search(text) or _UNCONFIRMED.search(text):
        return False
    if target in METHODS or target == BACK:
        return _equations(target, text)
    lines = re.split(r"[，,。；;:→]|[\u4e00-\u9fff]+", text)
    return {RADICAL: _radical, TRANSPOSE: _transpose, EXPAND: _expand}[target](lines)


def specific_error(skill, kind, ink, note):
    """Match a single action and deviation, never a class-wide AI title."""
    why, work = _clean(note), _clean(ink)
    if (not work or not why or _UNCONFIRMED.search(why) or _UNCONFIRMED.search(work)
            or re.search(r"或|建议|应当|别忘|并没|未发生|无此|不是|未出现|没有漏|不要", why)):
        return ""
    sign = kind == "符号与变向失误"
    missing = kind == "漏项/漏乘/系数失误"
    if (skill in (ADD, SUBTRACT, MULTIPLY, DIVIDE) and kind == "常规计算/化简失误"
            and numeric_actions(ink).get(skill) == "independent"):
        return {ADD: "加法求和错误", SUBTRACT: "减法求差错误",
                MULTIPLY: "乘法求积错误", DIVIDE: "除法求商错误"}[skill]
    missed_sign = re.search(r"(漏|未|忘记|没有|没)(?:逐项|全部|正确)?变号|漏(?:掉|写|了)?负号|符号未变", why)
    if skill == ELIMINATE and "-" in work:
        subtract = "相减" in why and not re.search(r"相加|代入|移项|去括号", why)
        negative = re.search(r"乘.{0,5}负数|倍乘.{0,3}负", why)
        if sign and negative and not subtract and missed_sign:
            return "倍乘负数时漏变号"
        if sign and subtract and not negative:
            if missed_sign:
                return "两式相减时漏变号"
            if re.search(r"符号错|符号有误|符号处理|写成|算错|错误|算成|负负", why):
                return "两式相减时符号处理错误"
        if missing and "漏乘" in why and re.search("倍乘|同乘|扩大", why):
            return "倍乘方程时漏乘项"
    if skill in {EXPAND, "sk_bnu24_math_g8_upper_2_3_109"} and "去括号" in why:
        if sign and "-" in work and missed_sign:
            return "去括号时漏变号"
        if missing and "漏乘" in why and re.search(r"\d\*?\(", work):
            return "去括号时漏乘括号内的项"
    if skill == "sk_bnu24_math_g8_upper_2_3_107" and kind == "公式/运算法则错用":
        if ("完全平方" in why and re.search(r"漏|少写|没有写|未写", why)
                and re.search(r"中间项|交叉项|二倍积|2[×*]?ab", why)):
            return "完全平方公式漏掉中间项"
    if skill == BACK and "回代" in why:
        if kind == "代入/回代失误" and re.search(r"代错方程|代入了错误的方程", why):
            return "回代时选错方程"
        if sign and re.search("漏掉负号|漏写负号|漏负号", why):
            return "回代时漏写负号"
    if skill == SUBSTITUTE and missing and re.search("代入.{0,12}漏乘|漏乘.{0,6}系数", why):
        return "代入消元时漏乘系数"
    return ""
