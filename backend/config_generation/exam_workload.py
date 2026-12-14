"""Assign the paper budget before dividing any part between its grading steps."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from question_bank.essay_tasks import PARENT
from question_bank.services.standard_difficulty import feature_raw, formula_score
from question_bank.solution_evidence.plan_scoring import fit_plan_steps

from .integer_budget import OBJECTIVE_GROUPS, Share, apportion, goal_scores, plan_point_scores
from .score_policy import MAX_QUESTION_SCORE, _normalize_type


@dataclass(frozen=True)
class Workload:
    features: Sequence[Mapping[str, Any]] = ()
    tasks: Sequence[Mapping[str, Any]] = ()


def exam_workloads(items) -> dict[str, Workload]:
    return {item.source_question_ref: Workload(
        item.tag_analysis.get("part_features") or (), item.essay_tasks,
    ) for item in items}


def _part_work(question: dict, profile: Workload) -> list[Share]:
    kind = _normalize_type(question.get("question_type", ""))
    parts = question["parts"]
    features = {f["part_id"]: f for f in profile.features if f.get("part_id")}
    # A previous analysis may belong to a different split of the same question.
    ids = [p.get("evidence_part_id") or p["part_id"] for p in parts]
    if len(features) != len(profile.features) or len(features) != len(ids) or set(features) != set(ids):
        features = {}
    tasks = {t.get("label"): t.get("tasks") or () for t in profile.tasks}
    if len(tasks) != len(profile.tasks) or len(tasks) != len(parts):
        tasks = {}
    rows = []
    for part, pid in zip(parts, ids, strict=True):
        f = features.get(pid, {})
        level = formula_score(feature_raw(f)) if f.get("solo") else 5
        assigned = tasks.get(part.get("part_label") or part.get("label"), ())
        task = assigned[0] if len(assigned) == 1 else {}
        category = PARENT.get(task.get("kind"))
        application = f.get("context") == 1 or any(t.get("application") for t in assigned)
        mode = part.get("response_mode")
        routine = ""
        if kind in OBJECTIVE_GROUPS:
            weight = 3
        elif mode in {"exact_objective", "short_answer_points"}:
            weight = 3 + (level >= 6) + (level >= 8)
        elif mode == "visual_construction" or category == "作图":
            weight = 6 + (level >= 6)
        elif (not application and not f.get("cases") and
              (category in {"直接运算", "代数求解"} or
               (not assigned and kind == "calculation" and not f.get("context")))):
            # Repeated direct exercises stay comparable across split/merged headings.
            weight = 4 + (f.get("computation") == 2)
            routine = f"routine/{task.get('kind') or kind}/{weight}"
        else:
            weight = 4 + (level >= 4) + (level >= 6) + (level >= 8)
            weight += int(application or kind == "proof" or category == "证明与说理")
            weight += int(len(assigned) > 1 or f.get("cases") == 2)
        minimum = len(part["steps"])
        if part.get("requires_plan_enumeration"):
            minimum = min(minimum, 2)
        rows.append(Share(weight, minimum, MAX_QUESTION_SCORE, routine))
    return rows


def _question_weight(rows: list[Share]) -> float:
    # Direct exercises repeat the entire task. For related parts count
    # reading/setup (half a typical part) once, then each deliverable.
    total = sum(row.weight for row in rows)
    if all(row.group for row in rows):
        return total
    return (total + total / len(rows)) / 2


def _fixed(mark: float, minimum: int) -> int:
    if not float(mark).is_integer() or mark < minimum or mark > 100:
        raise ValueError("部分原卷标分无法保留为整数并给每个评分点正分，请在本场赋分核对。")
    return int(mark)


def _part_scores(plan: dict, work: list[Share], total: int) -> list[int]:
    marks = [p["fixed_score"] for p in plan["parts"]]
    if all(m is not None for m in marks):
        return apportion([Share(m, w.minimum) for m, w in zip(marks, work, strict=True)],
                         total, ordered=True)
    if not any(m is not None for m in marks):
        if plan["fixed_score"] is not None:
            work = [Share(w.weight, w.minimum, group=w.group) for w in work]
        return apportion(work, total)

    # A partially labelled parent retains known marks. If the complete paper
    # was scaled, distribute its rounding remainder together with the unknowns.
    parent = plan["fixed_score"]
    if parent is not None and parent != total:
        remaining = parent - sum(m for m in marks if m is not None)
        missing = sum(w.weight for m, w in zip(marks, work, strict=True) if m is None)
        return apportion([Share(m if m is not None else remaining * w.weight / missing, w.minimum)
                          for m, w in zip(marks, work, strict=True)], total)
    result = [_fixed(m, w.minimum) if m is not None else 0 for m, w in zip(marks, work, strict=True)]
    open_rows = [w for m, w in zip(marks, work, strict=True) if m is None]
    resolved = iter(apportion(open_rows, total - sum(result)))
    return [v or next(resolved) for v in result]


def _paper_scores(plans: list[dict], work: list[list[Share]]) -> list[list[int]]:
    complete = all(q["fixed_score"] is not None for q in plans)
    original = sum(q["fixed_score"] or 0 for q in plans)
    if not math.isfinite(original):
        raise ValueError("请核对原卷总分。")
    if complete and any(point["fixed_score"] is not None and len(part["points"]) > 1
                        for q in plans for part in q["parts"] for point in part["points"]):
        # 有原卷逐步分且全卷标分齐全时，整卷缩放会破坏已校验的步骤分。
        return [_part_scores(plan, rows, _fixed(plan["fixed_score"], sum(row.minimum for row in rows)))
                for plan, rows in zip(plans, work, strict=True)]
    keep_totals = complete and original == 100 and all(float(q["fixed_score"]).is_integer() for q in plans)
    # A question with repeated equal exercises participates as a group of
    # those exercises, even if the source was parsed as one parent.
    open_rows: list[Share] = []
    indexes: list[list[int]] = [[] for _ in plans]
    reserved = [0] * len(plans)
    for i, (q, rows) in enumerate(zip(plans, work, strict=True)):
        kind = _normalize_type(q["type"] or "")
        mark = q["fixed_score"]
        marks = [p["fixed_score"] for p in q["parts"]]
        floor = sum(w.minimum for w in rows)
        if mark is not None and (not complete or keep_totals):
            reserved[i] = _fixed(mark, floor)
            continue
        if complete:
            if marks[0] is not None and len(set(marks)) == 1:
                units = [Share(m, w.minimum) for m, w in zip(marks, rows, strict=True)]
            else:
                units = [Share(mark, floor)]
        elif any(m is not None for m in marks):
            reserved[i] = sum(_fixed(m, w.minimum) for m, w in zip(marks, rows, strict=True)
                              if m is not None)
            units = [w for m, w in zip(marks, rows, strict=True) if m is None]
        elif kind == "fill_blank" and len(rows) > 1:
            # Several independently answered blanks must not raise the
            # minimum of every single-blank item on the paper.
            units = [Share(_question_weight(rows), floor, MAX_QUESTION_SCORE, f"fill_blank/{len(rows)}")]
        elif kind in OBJECTIVE_GROUPS:
            units = [Share(3, floor, MAX_QUESTION_SCORE, kind)]
        elif rows[0].group and all(w.group == rows[0].group for w in rows):
            units = rows
        else:
            units = [Share(_question_weight(rows), floor, MAX_QUESTION_SCORE * len(rows))]
        indexes[i] = list(range(len(open_rows), len(open_rows) + len(units)))
        open_rows.extend(units)
    remaining = 100 - sum(reserved)
    assigned = apportion(open_rows, remaining, ordered=complete) if open_rows else []
    if sum(assigned) != remaining:
        raise ValueError("原卷分值无法配满 100 分。")
    scores = []
    for i, q in enumerate(plans):
        allocated = [assigned[j] for j in indexes[i]]
        if len(allocated) == len(work[i]) and not reserved[i]:
            scores.append(allocated)
        else:
            scores.append(_part_scores(q, work[i], reserved[i] + sum(allocated)))
    return scores


def integer_exam_steps(questions: list[dict], plans: list[dict],
                       profiles: Mapping[str, Workload]) -> list[list[list[int]]]:
    """Produce a complete proposal without changing the caller's working draft."""
    work = [_part_work(q, profiles.get(q["question_id"], Workload())) for q in questions]
    budgets = _paper_scores(plans, work)
    proposal = []
    for rubric, plan, scores in zip(questions, plans, budgets, strict=True):
        question = []
        for source, part, score in zip(rubric["parts"], plan["parts"], scores, strict=True):
            points = part["points"]
            marks = [p["fixed_score"] for p in points]
            if all(m is not None for m in marks):
                steps = apportion([Share(m, 1) for m in marks], score, ordered=True)
            else:
                fitted = fit_plan_steps(source, score)
                steps = plan_point_scores({**source, "steps": fitted}, score) or goal_scores(
                    [s.get("core_goal", "") for s in fitted], score,
                )
            question.append(steps)
        proposal.append(question)
    return proposal
