"""Integer point budgets. No model calls, rubric mutations or rounding per student."""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass

from backend.equation_policy import enumeration_roles, point_role

from .score_policy import OBJECTIVE_TYPES

OBJECTIVE_GROUPS = OBJECTIVE_TYPES | {"multi_choice", "direct_answer"}


def _objective(group: str) -> bool:
    return group in OBJECTIVE_GROUPS or group.startswith("fill_blank/")


@dataclass(frozen=True)
class Share:
    weight: float
    minimum: int
    maximum: int = 100
    group: str = ""


def _options(rows: list[Share], total: int, *, allow_remainder: bool) -> list[tuple[int, tuple[int, ...]]]:
    """Try equal marks first. A non-divisible group can differ by one point."""
    count = len(rows)
    low = max(row.minimum for row in rows)
    high = min(total // count, *(row.maximum for row in rows))
    if not allow_remainder or count == 1 or _objective(rows[0].group):
        return [(score * count, (score,) * count) for score in range(low, high + 1)]
    options = []
    for amount in range(max(sum(row.minimum for row in rows), (low - 1) * count + 1),
                        min(total, (high + 1) * count - 1) + 1):
        score, extra = divmod(amount, count)
        values = [max(score, row.minimum) for row in rows]
        left = extra - (sum(values) - score * count)
        for i, row in enumerate(rows):
            if left > 0 and values[i] == score and score < row.maximum:
                values[i] += 1
                left -= 1
        if left == 0 and all(v <= r.maximum for v, r in zip(values, rows, strict=True)):
            options.append((amount, tuple(values)))
    return options


def _search(rows: Sequence[Share], total: int, groups: list[list[int]], *,
            ordered: bool, strict: bool, allow_remainder: bool) -> list[int] | None:
    """Keep the cheapest prefix for each subtotal and still-relevant score bound."""
    weight = sum(row.weight for row in rows)
    ideals = [total * row.weight / weight for row in rows]
    states = {(0, 0): (0.0, ())}
    minimum_left = sum(row.minimum for row in rows)
    has_choice = any(row.group == "choice" for row in rows)
    for index, group in enumerate(groups):
        members = [rows[i] for i in group]
        minimum_left -= sum(row.minimum for row in members)
        kind = members[0].group
        options = _options(members, total - minimum_left, allow_remainder=allow_remainder)
        next_states = {}
        for amount, values in options:
            low, high = min(values), max(values)
            error = sum((v - ideals[i]) ** 2 for i, v in zip(group, values, strict=True))
            for (used, bound), (cost, path) in states.items():
                if used + amount + minimum_left > total:
                    continue
                if ordered:
                    if index and low < bound + int(strict):
                        continue
                    new_bound = high
                else:
                    if kind == "fill_blank" and has_choice and not bound <= low <= 2 * bound:
                        continue
                    if not _objective(kind) and low < bound:
                        continue
                    new_bound = max(bound, high) if _objective(kind) else bound
                key = (used + amount, new_bound)
                if key not in next_states or cost + error < next_states[key][0]:
                    next_states[key] = (cost + error, path + values)
        states = next_states
        if not states:
            return None
    best = min((v for (amount, _), v in states.items() if amount == total), default=None)
    if best is None:
        return None
    result = [0] * len(rows)
    for i, value in zip((i for group in groups for i in group), best[1], strict=True):
        result[i] = value
    return result


def apportion(rows: Sequence[Share], total: int, *, ordered: bool = False) -> list[int]:
    """Preserve printed order, same-type objectives and positive integer floors."""
    if (not rows or sum(row.minimum for row in rows) > total
            or any(row.minimum < 1 or row.minimum > row.maximum or not math.isfinite(row.weight)
                   or row.weight <= 0 for row in rows)):
        raise ValueError("分值不足以让每个评分点获得正分，请核对原卷标分和评分点。")
    if sum(row.maximum for row in rows) < total:
        raise ValueError("剩余分值超过各题可分配的上限，请在本场赋分核对。")
    if len(rows) == 1:
        return [total]
    grouped: dict[object, list[int]] = {}
    for i, row in enumerate(rows):
        key = row.weight if ordered else (row.group or i)
        grouped.setdefault(key, []).append(i)
    groups = list(grouped.values())
    if ordered:
        groups.sort(key=lambda g: rows[g[0]].weight)
    else:
        def priority(g: list[int]) -> int:
            kind = rows[g[0]].group
            return {"choice": 0, "fill_blank": 1}.get(kind, 2 if _objective(kind) else 3)
        groups.sort(key=priority)
    # Keep the usual three-point objective convention when feasible. On
    # short papers a three-unit task already rounds to four or more points:
    # let the whole paper scale together instead of inflating the few essays.
    standard = {"choice", "fill_blank"}
    if (not ordered and any(r.group in standard for r in rows)
            and any(not _objective(r.group) for r in rows)
            and 3 * total / sum(r.weight for r in rows) < 3.5
            and all(r.minimum <= 3 <= r.maximum for r in rows if r.group in standard)):
        pinned = [Share(3, 3, 3, r.group) if r.group in standard else r for r in rows]
        result = _search(pinned, total, groups, ordered=False, strict=False, allow_remainder=True)
        if result is not None:
            return result
    for allow_remainder in (False, True):
        for strict in ((True, False) if ordered else (False,)):
            result = _search(rows, total, groups, ordered=ordered, strict=strict,
                             allow_remainder=allow_remainder)
            if result is not None:
                return result
    # Grading-point floors can make even a one-point spread impossible.
    # Only inferred similarities are soft. Never relax source or objective rules.
    if not ordered and any(r.group.startswith("routine/") for r in rows):
        return apportion([Share(r.weight, r.minimum, r.maximum,
                                "" if r.group.startswith("routine/") else r.group) for r in rows], total)
    raise ValueError("同类客观题等分、原卷分值顺序和整数总分无法同时满足，请在本场赋分核对。")


def plan_point_scores(part: dict, total: float) -> list[int] | None:
    """每种方案同分，其余分值按建模、完整性、比较和结果的相对权重分配。"""
    if not part.get("requires_plan_enumeration"):
        return None
    roles = enumeration_roles(part)
    if not roles or not float(total).is_integer() or total < len(roles):
        return None
    if len(roles) == total:
        return [1] * len(roles)
    weights = {"model": 2, "complete": 2, "compare": 2, "result": 1}
    others = [role for role in roles if role != "option"]
    if not others:
        return None
    other = split_points([weights[r] for r in others], int(total) - roles.count("option"), [1] * len(others))
    scores = dict(zip(others, other, strict=True), option=1)
    return [scores[role] for role in roles]


def goal_scores(goals: Sequence[str], total: int) -> list[int]:
    """同一组待求量或平行分支先尝试等分，余分由建模和关键推理吸收。"""
    roles = [point_role(goal) for goal in goals]
    light = {"verify", "judgment", "result"}
    weights = {"model": 4, "reason": 3, "branch": 3, "value": 2}
    rows = []
    for goal, role in zip(goals, roles, strict=True):
        minor = role in light or re.match(r"设未知数|设变量|作答|写出答句|补写单位|规范书写", goal.strip())
        group = role if role in {"value", "branch"} else ""
        rows.append(Share(1 if minor else weights.get(role, 2), 1, 1 if minor else total, group))
    if all(row.maximum == 1 for row in rows):
        return split_points([1] * len(rows), total, [1] * len(rows))
    return apportion(rows, total)


def split_points(weights: list[float], total: int, floors: list[int]) -> list[int]:
    """Least squared deviation with a separate positive minimum for every step."""
    if sum(floors) > total:
        raise ValueError("本题分值不足以为每个评分点分配正分。")
    values = floors.copy()
    scale = total / sum(weights)
    for _ in range(total - sum(values)):
        i = max(range(len(values)), key=lambda j: weights[j] * scale - values[j])
        values[i] += 1
    return values
