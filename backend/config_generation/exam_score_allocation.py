"""Allocate a fixed exam rubric, retaining explicit marks from its source."""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from typing import Any

from backend.equation_policy import point_role
from backend.llm.diagnostics import response_text
from backend.llm.policy import LLMRequestKind
from backend.llm.structured_output import INTEGER, NUMBER, array_of, object_schema, parse_strict_json, response_validator, strict_format

from question_bank.solution_evidence.plan_scoring import fit_plan_steps

from .exam_workload import Workload, integer_exam_steps
from .integer_budget import goal_scores, plan_point_scores
from .normalization import _ensure_solution_hard_rules
from .printed_score_marks import printed_answer_text
from .reference_context import complete_budget as _complete_budget, printed_budgets
from .score_policy import MAX_QUESTION_SCORE, OBJECTIVE_TYPES, _normalize_type, _respects_paper_score_quality


def request_exam_scores(adapter, model: str, plan: dict[str, Any], *, operation_id: str,
                        should_stop: Callable[[], bool]) -> dict[int, float]:
    request = {
        "input": [
            {"role": "system", "content": (
                "为这份已确定评分点的试卷配分。仅为 fixed_score 为空的评分点返回 id 和 score。"
                "每个评分点都必须有正分；fractional_scores 为 false 时使用正整数。"
                "遵守已锁定的整题、小问和评分点分数，逐层加总并严格等于全卷 total_score。"
                "若提供了原卷标分参考，优先沿用能明确对应的给分，累计分按相邻给分点的差值计入单步。"
                "同一小问内地位对称的并列待求量和分支等权等分，余分优先给建模、关键推理，"
                "如5分的列方程组、求甲、求乙应配3、1、1。验根、单步判断和最终结论优先各1分。"
                "有限方案逐项给1分，分值紧时按已合并的目标给分。不得因参考解答消元行数多而加权。"
                "用评分目标判断工作量；整卷自主配分时单题不超过 18 分，"
                "同类客观题等分，条件允许时选择和填空每题给 3 分，填空须介于选择分值和两倍之间，"
                "解答题不得低于客观题，独立评分点较多的解答题分值不得更低。"
            )},
            {"role": "user", "content": json.dumps(plan, ensure_ascii=False)},
        ],
        "text": {"format": strict_format("exam_step_scores", points=array_of(object_schema(id=INTEGER, score=NUMBER)))},
    }
    response = adapter.responses(request_kind=LLMRequestKind.CONFIG_GENERATION, model=model,
                                 operation_id=operation_id, request_id="exam_step_scores",
                                 kwargs=request, allow_retry=False, should_stop=should_stop)
    rows = parse_strict_json(response_text(response), response_validator(request))["points"]
    scores = {row["id"]: row["score"] for row in rows}
    if len(scores) != len(rows):
        raise ValueError("模型配分返回了重复的评分点编号。")
    return scores


def _sum_if_known(scores: list[float | None]) -> float | None:
    if any(score is None for score in scores):
        return None
    return round(sum(score for score in scores if score is not None), 6)


def _required_budget(minimum: float, target: float | None, label: str) -> float:
    if target is not None and minimum > target + 1e-6:
        raise ValueError(f"{label}的分值不足以让每个评分点获得正分。")
    return minimum if target is None else target


def _plan_limits(parts, budgets, total):
    """只有大题总分时，先为相邻小问留足必需的分值，再压缩方案点。"""
    limits = [budget for _, budget, _ in budgets]
    if total is not None:
        free = [i for i, limit in enumerate(limits) if limit is None]
        available = int(total - sum(v or 0 for v in limits))
        counts = {i: len(parts[i]["steps"]) for i in free}
        flexible = [i for i in free if parts[i].get("requires_plan_enumeration")]
        while flexible and sum(counts.values()) > available:
            i = max(flexible, key=counts.get)
            if counts[i] <= 2:
                break
            counts[i] -= 1
            limits[i] = counts[i]
    return limits


def _question_plan(question: dict[str, Any], block: dict[str, Any], use_printed_scores: bool) -> dict[str, Any]:
    qid = question["question_id"]
    parts = question.get("parts") or []
    if not parts or any(not part.get("steps") for part in parts):
        raise ValueError(f"{qid} 缺少可赋分的评分点。")
    total, budgets = printed_budgets(block, parts) if use_printed_scores else (
        None, [(i, None, ()) for i in range(1, len(parts) + 1)]
    )
    if total is not None and (not math.isfinite(total) or total <= 0):
        raise ValueError(f"{qid} 的原卷整题分值须为正分。")
    part_totals = [budget for _, budget, _ in budgets]
    if any(score is not None and (not math.isfinite(score) or score <= 0) for score in part_totals):
        raise ValueError(f"{qid} 的原卷小问分值须为正分。")
    limits = _plan_limits(parts, budgets, total)
    planned_parts = []
    for part, (number, part_total, marks), limit in zip(parts, budgets, limits, strict=True):
        steps = part["steps"] if marks else fit_plan_steps(part, limit)
        if marks and len(marks) != len(steps):
            raise ValueError(f"{qid} 第（{number}）问的原卷计分步骤与评分点数不同，请核对分值。")
        fixed_steps: list[float | None] = list(marks) if marks else [None] * len(steps)
        _complete_budget(fixed_steps, part_total, f"{qid} 第（{number}）问")
        planned_parts.append({
            "label": str(part.get("label") or part.get("part_label") or number),
            "fixed_score": part_total,
            "points": [{"goal": str(step.get("core_goal") or ""), "fixed_score": score}
                       for step, score in zip(steps, fixed_steps, strict=True)],
        })
    planned = {"question_id": qid, "type": question.get("question_type"),
               "fixed_score": total if total is not None else _sum_if_known(part_totals), "parts": planned_parts}
    if use_printed_scores:
        marked_lines = [line for line in printed_answer_text(block).splitlines() if "分" in line]
        if marked_lines:
            planned["original_marking_notes"] = "\n".join(marked_lines)[:700]
    return planned


def allocate_exam_scores(
    payload: dict[str, Any],
    blocks: list[dict[str, Any]],
    *,
    use_printed_scores: bool = False,
    request_scores: Callable[[dict[str, Any]], Mapping[int, float]] | None = None,
    profiles: Mapping[str, Workload] | None = None,
    reuse_receipt: bool = False,
) -> bool:
    """Validate the whole allocation before updating any rubric score."""
    rubric = payload["rubric"]
    questions = rubric["questions"]
    by_id = {block["question_id"]: block for block in blocks}
    if len(questions) != len(blocks) or {question["question_id"] for question in questions} != set(by_id):
        raise ValueError("配分的题号与拆题结果不一致。")
    if not questions:
        raise ValueError("至少需要一道已确认题目。")
    # Previous jobs must replay the exact plan their receipt was issued for.
    planned = [_question_plan(question, by_id[question["question_id"]], use_printed_scores or not reuse_receipt)
               for question in questions]
    if not reuse_receipt and (not use_printed_scores or not any(
        q["fixed_score"] is not None or any(p["fixed_score"] is not None for p in q["parts"])
        for q in planned
    )):
        proposed = integer_exam_steps(questions, planned, profiles or {})
        budget = sum(sum(map(sum, parts)) for parts in proposed)
        if budget != 100 and budget != _sum_if_known([q["fixed_score"] for q in planned]):
            raise ValueError("自动配分合计须与原卷合计或默认的 100 分一致。")
        _apply_steps(rubric, proposed, budget, plans=planned)
        return False
    # Known printed subtotals and a complete set of plan goals leave no
    # decision for a model. Keep any explicit printed step marks intact.
    for question, plan in zip(questions, planned, strict=True):
        for part, row in zip(question["parts"], plan["parts"], strict=True):
            if row["fixed_score"] is None or any(p["fixed_score"] is not None for p in row["points"]):
                continue
            fitted = fit_plan_steps(part, len(row["points"]))
            scores = plan_point_scores({**part, "steps": fitted}, row["fixed_score"])
            if scores:
                for point, score in zip(row["points"], scores, strict=True):
                    point["fixed_score"] = score
    original_totals = _sum_if_known([question["fixed_score"] for question in planned])
    total_score = original_totals if original_totals is not None else 100
    parts = [part for question in planned for part in question["parts"]]
    points = [point for part in parts for point in part["points"]]
    for i, point in enumerate(points, start=1):
        point["id"] = i
    open_points = {point["id"] for point in points if point["fixed_score"] is None}
    fixed_scores = [row["fixed_score"] for row in (*planned, *parts, *points)]
    wholly_automatic = all(score is None for score in fixed_scores)
    fractional = any(score is not None and not float(score).is_integer() for score in fixed_scores)
    minimum_point = 0.01 if fractional else 1
    minimum_totals = []
    for question in planned:
        budgets = [_required_budget(
            sum(point["fixed_score"] if point["fixed_score"] is not None else minimum_point for point in part["points"]),
            part["fixed_score"], f'{question["question_id"]} {part["label"]}',
        ) for part in question["parts"]]
        minimum_totals.append(_required_budget(sum(budgets), question["fixed_score"], question["question_id"]))
    _required_budget(sum(minimum_totals), total_score, "全卷")
    if wholly_automatic and len(questions) * MAX_QUESTION_SCORE < total_score:
        raise ValueError("试卷总分与自动配分的单题满分上限不相容。")
    model_scores = {}
    if open_points:
        if request_scores is None:
            raise ValueError("本次没有可用的模型配分，请在本场赋分核对。")
        model_scores = request_scores({"total_score": total_score, "fractional_scores": fractional,
                                       "wholly_automatic": wholly_automatic, "questions": planned})
        if any(type(key) is not int for key in model_scores) or set(model_scores) != open_points:
            raise ValueError("模型配分的评分点编号与待配分范围不一致。")
        if any(type(value) not in (float, int) or not math.isfinite(value) or value < minimum_point
               or (fractional and round(value, 2) != value)
               or (not fractional and not float(value).is_integer()) for value in model_scores.values()):
            raise ValueError("评分点须给正分，整分试卷采用正整数分。")

    question_scores = []
    all_step_scores = []
    for question in planned:
        scores_for_parts = []
        for part in question["parts"]:
            step_scores = [point["fixed_score"] if point["fixed_score"] is not None else model_scores[point["id"]]
                           for point in part["points"]]
            part_score = round(sum(step_scores), 6)
            _complete_budget(step_scores, part["fixed_score"], f'{question["question_id"]} {part["label"]}')
            scores_for_parts.append((part_score, step_scores))
        part_totals = [score for score, _ in scores_for_parts]
        _complete_budget(part_totals, question["fixed_score"], question["question_id"])
        question_scores.append(round(sum(part_totals), 6))
        all_step_scores.append([steps for _, steps in scores_for_parts])
    _complete_budget(question_scores, total_score, "全卷")

    if wholly_automatic:
        if any(score > MAX_QUESTION_SCORE for score in question_scores):
            raise ValueError(f"自动配分的单题满分须在 {MAX_QUESTION_SCORE} 分以内。")
        type_scores: dict[str, set[float]] = {}
        for question, score in zip(questions, question_scores, strict=True):
            kind = _normalize_type(str(question.get("question_type") or ""))
            if kind in OBJECTIVE_TYPES:
                type_scores.setdefault(kind, set()).add(score)
        if any(len(scores) > 1 for scores in type_scores.values()):
            raise ValueError("同类客观题的自动配分须一致。")
        if not _respects_paper_score_quality(questions, question_scores):
            raise ValueError("模型配分未满足选择、填空和解答题的分值顺序。")

    _apply_steps(rubric, all_step_scores, total_score, plans=planned)
    return bool(open_points)


def _balance_goals(part, scores):
    """模型分配仍遵守并列成果等分及专项1分，绝不改动原卷步骤分。"""
    if not all(float(v).is_integer() for v in scores):
        return scores
    goals = [s.get("core_goal", "") for s in part["steps"]]
    roles = [point_role(goal) for goal in goals]
    for role in ("branch", "value", "verify", "judgment", "result"):
        values = [s for s, r in zip(scores, roles, strict=True) if r == role]
        if len(set(values)) > 1 or (role in {"verify", "judgment", "result"} and any(v > 1 for v in values)):
            return goal_scores(goals, int(sum(scores)))
    return scores


def _apply_steps(rubric: dict, all_step_scores: list[list[list[float]]], total_score: float, *, plans) -> None:
    for i, (question, parts) in enumerate(zip(rubric["questions"], all_step_scores, strict=True)):
        for j, (part, step_scores) in enumerate(zip(question["parts"], parts, strict=True)):
            part["part_score"] = round(sum(step_scores), 6)
            if len(step_scores) != len(part["steps"]):
                part["steps"] = fit_plan_steps(part, len(step_scores))
            if all(p["fixed_score"] is None for p in plans[i]["parts"][j]["points"]):
                step_scores = plan_point_scores(part, part["part_score"]) or _balance_goals(part, step_scores)
            for step, step_score in zip(part["steps"], step_scores, strict=True):
                step["step_score"] = step_score
        question["max_score"] = round(sum(part["part_score"] for part in question["parts"]), 6)
        _ensure_solution_hard_rules(question)
    rubric["total_score"] = total_score
