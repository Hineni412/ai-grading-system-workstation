from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from backend.document_parsing.question_blocks import rich_text_for_model

from .printed_score_marks import printed_answer_text, read_printed_scores, resolve_printed_steps

_IMAGE_MARKER = re.compile(r"\[\[IMAGE:[^\]]+\]\]", re.IGNORECASE)


def has_reference_material(block, images) -> bool:
    """用于保护参考解法，不决定评分点是否锁定。"""
    return bool(block.get("answer_confirmed") or block.get("_original_pdf_answer_crop")
                or block.get("answer_blocks") or block.get("rich_answer_blocks")
                or (images.get(block["question_id"]) or {}).get("answer") or build_reference_context(block)["text"])


def complete_budget(scores: list[float | None], total: float | None, label: str) -> None:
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


def printed_budgets(block, parts=None):
    """生成前、组装及配分共用同一小问编号与累计分校验。单个尾分只约束总分。"""
    qid = block["question_id"]
    total, sources = read_printed_scores(block)
    if parts is None:
        # 模型尚未返回小问布局，须把没有标分的后续小问也计入，不能把大题余额全给第一问。
        text = str(block.get("question_text") or "") + "\n" + printed_answer_text(block)
        labels = [int(n) for n in re.findall(r"(?m)^[ \t]*[（(](\d{1,2})[）)]", text)]
        numbers = list(range(1, max([1, *sources, *labels]) + 1))
    else:
        numbers = []
        for index, part in enumerate(parts, 1):
            label = str(part.get("label") or part.get("part_label") or "")
            match = re.match(r"^[（(]\s*(\d+)\s*[）)]", label.strip())
            numbers.append(int(match[1]) if sources and match else index)
        if len(set(numbers)) != len(numbers) or set(sources) - set(numbers):
            raise ValueError(f"{qid} 的原卷小问标分无法对应当前评分结构。")
    totals = []
    for number in numbers:
        source = sources.get(number)
        budget = source.total if source else None
        if source and budget is None and source.incremental and all(v > 0 for v in source.marks):
            budget = sum(source.marks)
        totals.append(budget)
    if parts is not None or sources:
        complete_budget(totals, total, f"{qid}各小问")
    by_number = dict(zip(numbers, totals, strict=True))
    rows = []
    for number, budget in by_number.items():
        earlier = [by_number.get(i) for i in range(1, number)]
        base = None if None in earlier else round(sum(earlier), 6)
        source = sources.get(number)
        marks = resolve_printed_steps(source, total=budget, earlier_parts=base) if source else ()
        rows.append((number, budget, marks if len(marks) > 1 else ()))
    return total, rows


def exam_marking_context(block):
    """只传分值约束，避免将文件或原始题块带入提示词。"""
    total, rows = printed_budgets(block)
    return {
        "total": total,
        "parts": [{"number": n, "total": budget, "step_count": len(steps)}
                  for n, budget, steps in rows if budget is not None or steps],
    }


def build_reference_context(config_question_block: Mapping[str, Any]) -> dict[str, Any]:
    """Build the single path-safe answer/analysis context sent to the model."""

    answer = _text(
        config_question_block,
        *("answer_text", "answer_html", "canonical_answer", "answer")
        if config_question_block.get("answer_confirmed")
        else ("answer_html", "answer_text", "canonical_answer", "answer"),
    )
    analysis = _text(config_question_block, "analysis_html", "analysis")
    segments = [
        {"kind": kind, "text": value}
        for kind, value in (("answer", answer), ("analysis", analysis))
        if value
    ]
    rich_blocks = [
        {"kind": item["kind"], "text": item["text"]}
        for item in segments
    ]
    combined = "\n\n".join(item["text"] for item in segments)
    teacher_confirmed = bool(config_question_block.get("answer_confirmed"))
    trust_level = (
        "teacher_confirmed"
        if combined and teacher_confirmed
        else "source_extracted"
        if combined
        else "absent"
    )
    source_kind = (
        "answer_and_analysis"
        if answer and analysis
        else "answer"
        if answer
        else "analysis"
        if analysis
        else "absent"
    )
    return {
        "text": combined,
        "source_segments": segments,
        "rich_blocks": rich_blocks,
        "trust_level": trust_level,
        "source_kind": source_kind,
    }


def _text(source: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = source.get(key)
        if value is None:
            continue
        cleaned = rich_text_for_model(_IMAGE_MARKER.sub("[图片]", str(value)))
        if cleaned:
            return cleaned
    return ""


__all__ = ["build_reference_context", "complete_budget", "exam_marking_context", "has_reference_material", "printed_budgets"]
