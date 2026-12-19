"""Conservative, local equivalence classes for observed answers, never for scoring."""

import re
from collections import Counter, defaultdict
from fractions import Fraction
from math import isqrt

from materials import short

from backend.class_analysis import ClassAnalysisStateStore, _merge_overlapping
from backend.error_patterns import normalize_option_answer, normalize_wrong_answer

WIDTH = str.maketrans(
    {
        **{n: chr(n - 0xFEE0) for n in range(0xFF01, 0xFF5F)},
        "−": "-",
        "﹣": "-",
        "–": "-",
        "　": " ",
        "、": ",",
    }
)


def saved_groups(root, sid):
    state = ClassAnalysisStateStore(root / "reports").load(sid) or {}
    saved = (state.get("cause_analysis") or {}).get("questions") or {}
    return {
        qid: (question.get("result") or {}).get("answer_aliases") or []
        for qid, question in saved.items()
        if isinstance(question, dict) and isinstance(question.get("result"), dict)
    }


def spelling(raw):
    value = str(raw).translate(WIDTH).strip().strip("$")
    # Spaces between numbers may separate entries; never turn them into another number.
    value = re.sub(r"(?<!\d)\s+|\s+(?!\d)", "", re.sub(r"\s+", " ", value))
    value = re.sub(r"\\(?:d|t)?frac\{([+-]?\d+)\}\{(\d+)\}", r"\1/\2", value)
    value = re.sub(r"\\sqrt\{(\d+)\}", r"√\1", value)
    return value.replace(r"\pm", "±").replace("⁄", "/")


def scalar(value):
    while value.startswith("(") and value.endswith(")"):
        depth = 0
        for c in value[:-1]:
            depth += int(c == "(") - int(c == ")")
            if depth <= 0:
                break
        if depth != 1 or re.search("[,;和且]", value):
            break
        value = value[1:-1]
    if len(value) > 90:
        return value
    match = re.fullmatch(r"([+-]?)√\(?(\d+)\)?", value)
    if match and value.count("(") == value.count(")"):
        n = int(match[2])
        if isqrt(n) ** 2 == n:
            return str((-1 if match[1] == "-" else 1) * isqrt(n))
        return ("-" if match[1] == "-" else "") + "√" + str(n)
    if re.fullmatch(r"[+-]?(?:\d+(?:\.\d+)?|\d+/\d+|\.\d+)", value):
        try:
            return str(Fraction(value))
        except (ValueError, ZeroDivisionError):
            pass
    return value


def equivalent(raw):
    value = spelling(raw)
    tokens, start, depth = [], 0, 0
    for i, ch in enumerate(value):
        depth += int(ch in "([{") - int(ch in ")]}")
        if depth < 0:
            return value
        if depth == 0 and ch in ",;和且":
            tokens.append(value[start:i])
            start = i + 1
    tokens.append(value[start:])
    if depth or not all(tokens):
        return value
    assignments = [re.fullmatch(r"([a-zA-Z]\w*)=([^=]+)", token) for token in tokens]
    if all(assignments) and len({m[1] for m in assignments}) == len(tokens):
        return ",".join(sorted(f"{m[1]}={scalar(m[2])}" for m in assignments))
    # Explicit conjunctions are unordered. Bare, unlabelled comma lists may be coordinates.
    if len(tokens) > 1 and re.search("[且和]", value) and not re.search(r"[()\[\],]", value):
        return "且".join(sorted(map(scalar, tokens)))
    return scalar(value)


def alias_lookup(groups):
    sets = [
        {equivalent(x) for x in xs if isinstance(x, str) and x.strip()}
        for xs in groups
        if isinstance(xs, list)
    ]
    return {
        key: min(group) for group in _merge_overlapping([s for s in sets if len(s) > 1]) for key in group
    }


def distribution(q, rows, groups, materials, aliases, hints):
    choice = q["segment"] == "choice"
    lookup = {} if choice else alias_lookup(aliases)
    members, forms = defaultdict(set), defaultdict(Counter)
    for uid, (kind, raw) in rows.items():
        if kind:
            key = kind
        elif choice:
            key = normalize_option_answer(raw) or "无法辨认"
        else:
            base = equivalent(raw)
            key = lookup.get(base, base)
            forms[key][spelling(raw)] += 1
        members[key].add(uid)
    answers, other, small = [], set(), []
    compact = {"空白", "无法辨认", "未记录作答"}
    for key, ids in sorted(members.items(), key=lambda x: (-len(x[1]), x[0])):
        label = min(forms[key], key=lambda t: (-forms[key][t], len(t), t)) if forms[key] else key
        hint = hints.get(key) or hints.get(normalize_wrong_answer(label))
        entry = {
            "text": materials.math(label, answer=True),
            "group": groups(ids),
            "reason": materials.math(short(hint, 35)) if hint else "",
        }
        if key in compact:
            small.append(entry)
        else:
            if not choice and (len(ids) == 1 or len(answers) >= 5):
                other.update(ids)
                entry["folded"] = True
            answers.append(entry)
    q.update(answers=answers + small, compact=small, other=groups(other) if other else None)
    q["bars"] = [e for e in answers if not e.get("folded")]
    return members
