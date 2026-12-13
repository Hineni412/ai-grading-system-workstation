"""Allocate a fixed exam rubric, retaining explicit marks from its source."""
from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Mapping
from typing import Any

from backend.llm.diagnostics import response_text
from backend.llm.policy import LLMRequestKind
from backend.llm.structured_output import INTEGER, NUMBER, array_of, object_schema, parse_strict_json, response_validator, strict_format

from .exam_workload import Workload, integer_exam_steps
from .normalization import _ensure_solution_hard_rules
from .printed_score_marks import printed_answer_text, read_printed_scores, resolve_printed_steps
from .score_policy import MAX_QUESTION_SCORE, OBJECTIVE_TYPES, _normalize_type, _respects_paper_score_quality

_PART_LABEL = re.compile(r"^[（(]\s*(\d+)\s*[）)]")


def request_exam_scores(adapter, model: str, plan: dict[str, Any], *, operation_id: str,
                        should_stop: Callable[[], bool]) -> dict[int, float]:
    request = {
        "input": [
            {"role": "system", "content": (
                "为这份已确定评分点的试卷配分。仅为 fixed_score 为空的评分点返回 id 和 score。"
                "每个评分点都必须有正分；fractional_scores 为 false 时使用正整数。"
                "遵守已锁定的整题、小问和评分点分数，逐层加总并严格等于全卷 total_score。"
                "若提供了原卷标分参考，优先沿用能明确对应的给分，累计分按相邻给分点的差值计入单步。"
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


def _complete_budget(scores: list[float | None], total: float | None, label: str) -> None:
    if total is None:
        return
    known = sum(score for score in scores if score is not None)
    missing = [i for i, score in enumerate(scores) if score is None]
    if not missing:
        if abs(known - total) > 1e-6:
            raise ValueError(f"{label}的已标分值与合计不一致。")
        return
    remaining = round(total - known, 6)
    if remaining <= 0:
        raise ValueError(f"{label}的原卷标分没有给其余评分点留出正分。")
    if len(missing) == 1:
        scores[missing[0]] = remaining


def _sum_if_known(scores: list[float | None]) -> float | None:
    if any(score is None for score in scores):
        return None
    return round(sum(score for score in scores if score is not None), 6)


def _required_budget(minimum: float, target: float | None, label: str) -> float:
    if target is not None and minimum > target + 1e-6:
        raise ValueError(f"{label}的分值不足以让每个评分点获得正分。")
    return minimum if target is None else target


def _question_plan(question: dict[str, Any], block: dict[str, Any], use_printed_scores: bool) -> dict[str, Any]:
    qid = question["question_id"]
    total, source_parts = read_printed_scores(block) if use_printed_scores else (None, {})
    parts = question.get("parts") or []
    if not parts or any(not part.get("steps") for part in parts):
        raise ValueError(f"{qid} 缺少可赋分的评分点。")
    if total is not None and (not math.isfinite(total) or total <= 0):
        raise ValueError(f"{qid} 的原卷整题分值须为正分。")
    numbers = []
    for index, part in enumerate(parts, 1):
        label = str(part.get("label") or part.get("part_label") or "")
        match = _PART_LABEL.match(label.strip())
        # Nested labels such as (2)① and (2)② can repeat. They need a
        # unique printed number only when we actually map printed part marks.
        numbers.append(int(match[1]) if source_parts and match else index)
    if len(set(numbers)) != len(numbers) or set(source_parts) - set(numbers):
        raise ValueError(f"{qid} 的原卷小问标分无法对应当前评分结构。")

    part_totals = []
    for number in numbers:
        marks = source_parts.get(number)
        part_total = marks.total if marks else None
        if marks and part_total is None and marks.incremental and all(value > 0 for value in marks.marks):
            part_total = sum(marks.marks)
        part_totals.append(part_total)
    if any(score is not None and (not math.isfinite(score) or score <= 0) for score in part_totals):
        raise ValueError(f"{qid} 的原卷小问分值须为正分。")
    _complete_budget(part_totals, total, f"{qid}各小问")
    planned_parts = []
    for part, number, part_total in zip(parts, numbers, part_totals, strict=True):
        earlier = _sum_if_known([part_totals[numbers.index(i)] if i in numbers else None for i in range(1, number)])
        source = source_parts.get(number)
        marks = resolve_printed_steps(source, total=part_total, earlier_parts=earlier) if source else ()
        if marks and len(marks) != len(part["steps"]):
            raise ValueError(f"{qid} 第（{number}）问的原卷计分步骤与评分点数不同，请核对分值。")
        fixed_steps: list[float | None] = list(marks) if marks else [None] * len(part["steps"])
        _complete_budget(fixed_steps, part_total, f"{qid} 第（{number}）问")
        planned_parts.append({
            "label": str(part.get("label") or part.get("part_label") or number),
            "fixed_score": part_total,
            "points": [{"goal": str(step.get("core_goal") or ""), "fixed_score": score}
                       for step, score in zip(part["steps"], fixed_steps, strict=True)],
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
        if sum(sum(map(sum, parts)) for parts in proposed) != 100:
            raise ValueError("自动配分合计须为 100 分。")
        _apply_steps(rubric, proposed, 100)
        return False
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

    _apply_steps(rubric, all_step_scores, total_score)
    return bool(open_points)


def _apply_steps(rubric: dict, all_step_scores: list[list[list[float]]], total_score: float) -> None:
    for question, parts in zip(rubric["questions"], all_step_scores, strict=True):
        for part, step_scores in zip(question["parts"], parts, strict=True):
            part["part_score"] = round(sum(step_scores), 6)
            for step, step_score in zip(part["steps"], step_scores, strict=True):
                step["step_score"] = step_score
        question["max_score"] = round(sum(part["part_score"] for part in question["parts"]), 6)
        _ensure_solution_hard_rules(question)
    rubric["total_score"] = total_score
