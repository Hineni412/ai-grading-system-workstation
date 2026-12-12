from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

from backend.scan_grading.answer_normalizer import match_numeric_variable_assignments

_RELATION_RE = re.compile(r"^\s*([A-Za-z0-9_\u0370-\u03ff∠△]+)\s*=\s*([A-Za-z0-9_\u0370-\u03ff∠△]+)\s*$")
_FRACTION_RE = re.compile(r"^\s*([+-]?\d+)\s*/\s*([+-]?\d+)\s*$")
_DECIMAL_RE = re.compile(r"^\s*[+-]?(?:\d+(?:\.\d*)?|\.\d+)%?\s*$")
_TEX_FRACTION_RE = re.compile(r"([+-]?)\\(?:[dt]?frac)\{([+-]?\d+)\}\{([+-]?\d+)\}")
_WIDTH_TRANSLATION = str.maketrans(
    {**{code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}, ord("−"): "-"}
)
_SYSTEM_ROWS = re.compile(r"\\\\|[,;]|\r?\n")
_SYSTEM_ASSIGNMENT = re.compile(r"([a-zA-Z])=([0-9a-zA-Z.+*/^(){}\\\-√π]+)")
MAX_ACCEPTED_FORMS = 3
SYSTEM_SOLUTION_FORMAT_RULE = (
    "方程组的解用大括号联立书写。有序数对不算达成该结果点；"
    "各变量和值均正确、仅漏写大括号时保留步骤分，表达不规范单扣1分。"
)


@dataclass(frozen=True)
class SystemSolution:
    assignments: tuple[tuple[str, str], ...]
    braced: bool

    def matches(self, other: SystemSolution) -> bool:
        def values(solution: SystemSolution) -> dict[str, Fraction | str]:
            return {
                variable: number if (number := _parse_number_like(expression)) is not None else expression
                for variable, expression in solution.assignments
            }

        return values(self) == values(other)

    def accepts_form(self, other: SystemSolution) -> bool:
        if not self.matches(other):
            return False
        standard = dict(self.assignments)
        for variable, expression in other.assignments:
            source = equivalent_form_key(standard[variable])
            candidate = equivalent_form_key(expression)
            if source != candidate and (("/" in source) == ("/" in candidate)):
                return False
        return True

    def as_latex(self) -> str:
        rows = r" \\ ".join(f"{variable}={expression}" for variable, expression in self.assignments)
        return rf"$\begin{{cases}} {rows} \end{{cases}}$"


def read_system_solution(value: Any, *, allow_unbraced: bool = False) -> SystemSolution | None:
    """Read a final system result with one explicit assignment per variable."""
    text = _undelimit_math(value)
    cases = re.fullmatch(r"\\begin\{cases\}(.*?)\\end\{cases\}", text, re.DOTALL)
    if cases:
        body = cases[1]
    elif text.startswith(r"\left\{") and text.endswith(r"\right."):
        body = text[len(r"\left\{"):-len(r"\right.")].strip()
        array = re.fullmatch(r"\\begin\{(?:array|aligned)\}(?:\{[lcr]+\})?(.*?)\\end\{(?:array|aligned)\}", body, re.DOTALL)
        if array:
            body = array[1]
    elif text.startswith("{") and text.endswith("}"):
        body = text[1:-1]
    elif allow_unbraced:
        body = text
    else:
        return None

    rows = [re.sub(r"\s+|&", "", row) for row in _SYSTEM_ROWS.split(body) if row.strip()]
    assignments = []
    for row in rows:
        match = _SYSTEM_ASSIGNMENT.fullmatch(row)
        if not match:
            return None
        assignments.append((match[1], match[2]))
    if len(assignments) < 2 or len({variable for variable, _ in assignments}) != len(assignments):
        return None
    return SystemSolution(tuple(assignments), braced=body != text)


def equivalent_form_key(value: Any) -> str:
    """Deduplicate differences in math delimiters, fullwidth punctuation and spacing."""
    system = read_system_solution(value)
    if system is not None:
        rows = [f"{variable}={equivalent_form_key(expression)}" for variable, expression in system.assignments]
        return "{" + ";".join(rows) + "}"
    text = _number_syntax(re.sub(r"\s+", "", _undelimit_math(value)))
    if _DECIMAL_RE.fullmatch(text):
        value = Decimal(text.removesuffix("%"))
        decimal = format(value, "f") if value else "0"
        if "." in decimal:
            decimal = decimal.rstrip("0").rstrip(".")
        return decimal + ("%" if text.endswith("%") else "")
    return text


def accepted_equivalent_forms(canonical: Any, proposed: Any, *, expand: bool = True) -> list[str]:
    """Return alternatives only, with a separate standard answer."""
    canonical = str(canonical or "").strip()
    if not canonical:
        return []
    candidates = [canonical, *_string_list(proposed)]
    if expand:
        candidates.extend(expand_equivalent_forms(canonical))
    alternatives = filter_safe_equivalent_forms(canonical, candidates)[1:]
    return [
        system.as_latex() if (system := read_system_solution(form)) is not None else form
        for form in alternatives
    ]


def expand_equivalent_forms(answer: Any, *, max_forms: int = MAX_ACCEPTED_FORMS + 1) -> list[str]:
    """Generate safe, common equivalent forms for short math answers."""
    text = str(answer or "").strip()
    if not text:
        return []

    system = read_system_solution(text)
    if system is not None:
        return _dedupe([text, *_system_equivalent_forms(system)])[:max_forms]
    compact = equivalent_form_key(text)
    forms = [text, *_numeric_equivalent_forms(compact), *_relation_equivalent_forms(compact)]
    equation_match = re.fullmatch(r"([^=]+)=([^+=]+)\+([^+=]+)", compact)
    if equation_match:
        left, first, second = equation_match.groups()
        forms.append(f"{left}={second}+{first}")

    return _dedupe(forms)[:max_forms]


def merge_equivalent_forms(existing: Any, *answers: Any, max_forms: int = MAX_ACCEPTED_FORMS + 1) -> list[str]:
    forms: list[str] = []
    for existing_answer in _string_list(existing):
        forms.extend(expand_equivalent_forms(existing_answer, max_forms=max_forms))
    for answer in answers:
        forms.extend(expand_equivalent_forms(answer, max_forms=max_forms))
    canonical = next((answer for answer in answers if str(answer or "").strip()), None)
    if canonical is not None:
        forms = filter_safe_equivalent_forms(canonical, forms, max_forms=max_forms)
    return _dedupe(forms)[:max_forms]


def filter_safe_equivalent_forms(
    canonical_answer: Any, forms: Any, *, max_forms: int = MAX_ACCEPTED_FORMS + 1,
) -> list[str]:
    """Discard proposed forms that contradict a readable numeric answer."""
    canonical = str(canonical_answer or "").strip()
    values = _string_list(forms)
    if not canonical:
        return _dedupe(values)[:max_forms]

    canonical_number = _parse_number_like(canonical)
    canonical_system = read_system_solution(canonical)
    result: list[str] = []
    for text in values:
        if canonical_system is not None:
            candidate = read_system_solution(text)
            if candidate is None or not canonical_system.accepts_form(candidate):
                continue
        candidate_number = _parse_number_like(text)
        if canonical_number is not None and candidate_number is not None and candidate_number != canonical_number:
            continue
        if match_numeric_variable_assignments(text, canonical) is False:
            continue
        result.append(text)
    return _dedupe(result)[:max_forms]


def _system_equivalent_forms(system: SystemSolution) -> list[str]:
    assignments = system.assignments
    converted = []
    for variable, expression in assignments:
        number = _parse_number_like(expression)
        if number is not None and number.denominator != 1:
            if "/" in _number_syntax(expression):
                expression = _format_finite_decimal(number) or expression
            else:
                sign = "-" if number < 0 else ""
                expression = rf"{sign}\frac{{{abs(number.numerator)}}}{{{number.denominator}}}"
        converted.append((variable, expression))
    return [
        SystemSolution(rows, braced=True).as_latex()
        for rows in (assignments[::-1], tuple(converted), tuple(reversed(converted)))
    ]


def filter_fixed_answer_steps(steps: list[Any], canonical_answer: str = "") -> list[Any]:
    """Copy fixed-result steps with unambiguous contradictions removed."""
    filtered = []
    single_result = canonical_answer if len(steps) == 1 else ""
    for step in steps:
        if isinstance(step, dict) and step.get("answer_kind") != "conditions":
            rules = step.get("equivalent_rules")
            reference = step.get("answer_anchor") or single_result
            if isinstance(rules, list) and rules and reference:
                step = {**step, "equivalent_rules": filter_safe_equivalent_forms(
                    reference, rules, max_forms=len(rules),
                )}
        filtered.append(step)
    return filtered


def _numeric_equivalent_forms(text: str) -> list[str]:
    fraction = _parse_number_like(text)
    if fraction is None:
        return []

    forms = [_format_fraction(fraction)]
    finite_decimal = _format_finite_decimal(fraction)
    if finite_decimal is not None:
        forms.append(finite_decimal)

    percent = _format_percent(fraction)
    if percent is not None and _should_emit_percent_variant(text, fraction):
        forms.append(percent)

    return forms


def _relation_equivalent_forms(text: str) -> list[str]:
    match = _RELATION_RE.match(text)
    if not match:
        return []

    left = match.group(1)
    right = match.group(2)
    forms = [
        f"{left}={right}",
        f"{right}={left}",
    ]

    left_reversed = _reverse_segment_name(left)
    right_reversed = _reverse_segment_name(right)
    if left_reversed or right_reversed:
        left_forms = [left]
        right_forms = [right]
        if left_reversed:
            left_forms.append(left_reversed)
        if right_reversed:
            right_forms.append(right_reversed)
        for lval in left_forms:
            for rval in right_forms:
                forms.append(f"{lval}={rval}")
                forms.append(f"{rval}={lval}")

    return forms


def _parse_number_like(text: str) -> Fraction | None:
    normalized = _number_syntax(_undelimit_math(text))
    if not _DECIMAL_RE.match(normalized) and not _FRACTION_RE.match(normalized):
        return None

    try:
        fraction_match = _FRACTION_RE.match(normalized)
        if fraction_match:
            denominator = int(fraction_match.group(2))
            if denominator == 0:
                return None
            return Fraction(int(fraction_match.group(1)), denominator)

        if normalized.endswith("%"):
            return Fraction(Decimal(normalized[:-1].strip())) / 100
        return Fraction(Decimal(normalized))
    except (InvalidOperation, ValueError, ZeroDivisionError):
        return None


def _format_fraction(value: Fraction) -> str:
    if value.denominator == 1:
        return str(value.numerator)
    return f"{value.numerator}/{value.denominator}"


def _format_finite_decimal(value: Fraction) -> str | None:
    denominator = abs(value.denominator)
    while denominator % 2 == 0 and denominator > 1:
        denominator //= 2
    while denominator % 5 == 0 and denominator > 1:
        denominator //= 5
    if denominator != 1:
        return None

    decimal_value = Decimal(value.numerator) / Decimal(value.denominator)
    text = format(decimal_value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _format_percent(value: Fraction) -> str | None:
    percent_value = value * 100
    decimal = _format_finite_decimal(percent_value)
    if decimal is None:
        return None
    return f"{decimal}%"


def _should_emit_percent_variant(text: str, value: Fraction) -> bool:
    if "%" in text:
        return True
    compact = text.strip()
    if "/" in compact and abs(value) <= 1:
        return True
    if "." in compact and abs(value) <= 1:
        return True
    return False


def _reverse_segment_name(text: str) -> str | None:
    if re.fullmatch(r"[A-Za-z]{2}", text):
        return text[::-1]
    return None


def _undelimit_math(value: Any) -> str:
    text = str(value or "").strip().translate(_WIDTH_TRANSLATION)
    for left, right in ((r"\(", r"\)"), (r"\[", r"\]"), ("$$", "$$"), ("$", "$")):
        if text.startswith(left) and text.endswith(right) and len(text) > len(left) + len(right):
            return text[len(left):-len(right)].strip()
    return text


def _number_syntax(text: str) -> str:
    fraction = _TEX_FRACTION_RE.fullmatch(text)
    if fraction:
        negative = (fraction[1] == "-") != fraction[2].startswith("-")
        sign = "-" if negative else ""
        return f"{sign}{fraction[2].lstrip('+-')}/{fraction[3]}"
    return text


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        return [part.strip() for part in value.replace("；", ";").split(";") if part.strip()]
    return [str(value).strip()] if str(value).strip() else []


def _dedupe(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        key = equivalent_form_key(text)
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result
