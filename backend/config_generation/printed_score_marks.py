"""Explicit marks from the original answer, separate from generated score weights."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from backend.document_parsing.calculation_section import EACH_QUESTION_SCORE
from backend.document_parsing.question_blocks import printed_question_scores, rich_text_for_model

_POINTS = r"(\d+(?:\.\d+)?)\s*分"
_BRACKETED_SCORE = re.compile(r"^[（(]\s*" + _POINTS + r"\s*[）)]\s*")
_PART_START = re.compile(
    r"(?m)^[ \t]*(?:【(?:答案|解析|解答|详解|分析)】[ \t]*)?[（(][ \t]*(\d{1,2})[ \t]*[）)]"
)
_PART_END_SCORE = re.compile(r"[（(]\s*" + _POINTS + r"\s*[）)][。.]?\s*$")
_STEP_MARK = re.compile(r"(?:[.…．·]{2,}\s*|(?P<bracket>[（(])\s*|\s+|^)" + _POINTS + r"[ \t]*[）)]?[。.]?$")


@dataclass(frozen=True)
class PrintedPart:
    total: float | None
    marks: tuple[float, ...]
    incremental: bool = False


def _numbered_parts(text: str) -> list[tuple[int, str]]:
    starts = list(_PART_START.finditer(text))
    return [(int(mark[1]), text[mark.end():starts[i + 1].start() if i + 1 < len(starts) else len(text)])
            for i, mark in enumerate(starts)]


def _record_mark(parts: dict[int, PrintedPart], index: int, score: PrintedPart, qid: str) -> None:
    prior = parts.get(index)
    if prior is not None:
        if (prior.total is not None and score.total is not None and prior.total != score.total
                or prior.marks and score.marks and prior.marks != score.marks):
            raise ValueError(f"{qid} 第（{index}）问有相互冲突的原卷标分。")
        score = PrintedPart(prior.total if prior.total is not None else score.total,
                            prior.marks or score.marks, prior.incremental or score.incremental)
    parts[index] = score


def printed_answer_text(block: dict[str, Any]) -> str:
    if block.get("answer_semantic_source") == "images":
        return ""
    answer = rich_text_for_model(block.get("answer_html") or block.get("answer_text"))
    analysis = rich_text_for_model(block.get("analysis_html") or block.get("analysis"))
    return "\n".join(dict.fromkeys(text for text in (answer, analysis) if text))


def read_printed_scores(block: dict[str, Any]) -> tuple[float | None, dict[int, PrintedPart]]:
    qid = block["question_id"]
    question_total = printed_question_scores([block]).get(qid)
    parts: dict[int, PrintedPart] = {}
    stem = str(block.get("question_text") or "")
    unit = EACH_QUESTION_SCORE.search(_PART_START.split(stem, maxsplit=1)[0])
    for index, segment in _numbered_parts(stem):
        if unit:
            _record_mark(parts, index, PrintedPart(float(unit[1] or unit[2]), ()), qid)
        mark = _BRACKETED_SCORE.match(segment.lstrip()) or _PART_END_SCORE.search(segment)
        if mark:
            _record_mark(parts, index, PrintedPart(float(mark[1]), ()), qid)
    text = printed_answer_text(block)
    text = re.sub(r"^\s*(?:【答案】\s*)?(?:" + re.escape(qid.removeprefix("Q")) + r"[.．、]\s*)?", "", text)
    heading = _BRACKETED_SCORE.match(text)
    if heading:
        answer_total = float(heading[1])
        if question_total is not None and question_total != answer_total:
            raise ValueError(f"{qid} 的试卷与参考答案标明了不同的总分。")
        question_total = question_total or answer_total
        text = text[heading.end():]

    for index, segment in _numbered_parts(text) or [(1, text)]:
        body = segment.lstrip()
        header = _BRACKETED_SCORE.match(body)
        if header:
            body = body[header.end():]
        found = [match for line in body.splitlines() if (match := _STEP_MARK.search(line))]
        marks = tuple(float(match[2]) for match in found)
        incremental = bool(marks) and all(match["bracket"] for match in found)
        score = PrintedPart(float(header[1]) if header else None, marks, incremental)
        if score.total is not None or score.marks:
            _record_mark(parts, index, score, qid)
    return question_total, parts


def resolve_printed_steps(
    part: PrintedPart, *, total: float | None, earlier_parts: float | None,
) -> tuple[float, ...]:
    """Convert incremental or cumulative marks when a printed budget verifies them."""
    marks = part.marks
    if not marks or total is None or any(mark <= 0 for mark in marks):
        return ()
    if abs(sum(marks) - total) < 1e-6:
        return marks
    if part.incremental:
        return ()
    # Many answer keys print accumulated points across the whole question.
    bases = (0.0,) if earlier_parts is None else (earlier_parts, 0.0)
    for base in dict.fromkeys(bases):
        if abs(marks[-1] - base - total) < 1e-6:
            differences = tuple(round(upper - lower, 6) for lower, upper in zip((base, *marks), marks))
            if all(value > 0 for value in differences):
                return differences
    return ()
