"""Shared numbering for a calculation section with no printed main number."""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import Decimal

from question_bank.parsers.paper_numbering import (
    MAIN_QUESTION_MARKER,
    PAREN_QUESTION_MARKER,
    line_marker_is_decimal_looking,
    looks_like_answer_section_heading,
)
from question_bank.parsers.type_detector import question_section_type

EACH_QUESTION_SCORE = re.compile(
    r"每\s*(?:小|道)?\s*(?:题|问)\s*(?:为|计)?\s*(\d+(?:\.\d+)?)\s*分"
    r"|(?<!\d)(\d+(?:\.\d+)?)\s*分\s*一\s*(?:小|道)?\s*(?:题|问)"
)
_PART_BREAK = re.compile(r"(?:[ \t　]{2,}|\t|(?<=[;；])\s*)(?=[（(]\s*\d{1,2}\s*[）)])")


def calculation_sections(lines: Sequence[str]) -> dict[int, list[int]]:
    """Index heading -> lines starting a part. Ordinary numbered stems take precedence."""
    sections = {}
    heading = None
    for index, line in enumerate(lines):
        text = line.strip()
        if looks_like_answer_section_heading(text):
            break
        kind = question_section_type(text)
        if kind is not None:
            heading = index if kind == "calculation" and not MAIN_QUESTION_MARKER.match(text) else None
        elif heading is not None:
            if MAIN_QUESTION_MARKER.match(text) and not line_marker_is_decimal_looking(text):
                sections.pop(heading, None)
                heading = None
            elif PAREN_QUESTION_MARKER.match(text):
                sections.setdefault(heading, []).append(index)
    return sections


def calculation_lines(text: str) -> list[str]:
    """Word tabs or alignment spaces can separate several parts in one paragraph."""
    return _PART_BREAK.sub("\n", text).splitlines()


def calculation_decimals(lines: Sequence[str]) -> set[int]:
    """A continuation such as 1.25x inside (1) must not take the next section's 1."""
    if not any(line_marker_is_decimal_looking(line) for line in lines):
        return set()
    found = set()
    for parts in calculation_sections(lines).values():
        for i in range(parts[0]+1, len(lines)):
            if question_section_type(lines[i]) is not None or looks_like_answer_section_heading(lines[i]):
                break
            if line_marker_is_decimal_looking(lines[i]):
                found.add(i)
    return found


def main_numbers(markers: Sequence[int | None]) -> list[int]:
    """None denotes one unnumbered parent. Keep gaps in the printed sequence visible."""
    result = []
    offset = 0
    previous = 0
    for index, marker in enumerate(markers):
        if marker is None:
            number = previous + 1
        else:
            if index and markers[index - 1] is None and marker + offset <= previous:
                offset = previous + 1 - marker
            number = marker + offset
        result.append(number)
        previous = number
    return result


def word_question_order(lines: Sequence[str], groups: dict[int, list[int]]) -> dict[int, tuple[int, int | None]]:
    """Map a Word paragraph to (parent number, original number) without editing the original."""
    if not groups:
        return {}
    markers = {}
    for i, line in enumerate(lines):
        if looks_like_answer_section_heading(line):
            break
        if i in groups:
            markers[i] = None
        elif (match := MAIN_QUESTION_MARKER.match(line)) and not line_marker_is_decimal_looking(line):
            markers[i] = int(match["number"])
    return {i: (number, original) for (i, original), number
            in zip(markers.items(), main_numbers(list(markers.values())))}


def calculation_total(heading: str, count: int) -> str:
    """A score per expression is never itself the score for the parent."""
    score = EACH_QUESTION_SCORE.search(heading)
    if score and count:
        return format((Decimal(score[1] or score[2]) * count).normalize(), "f")
    total = re.search(r"(?:满分|共计|共|[（(])\s*(\d+(?:\.\d+)?)\s*分", heading)
    return total[1] if total else ""
