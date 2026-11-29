"""Question numbering, answer headings and numbered Word paragraph boundaries."""

from __future__ import annotations

import re
import textwrap
from typing import Any
from xml.etree import ElementTree


ANSWER_HEADING = re.compile(
    r"(?mi)^[ \t]*(?:"
    r"参考答案(?:[与和及]?(?:试题)?解析|及评分标准)?|答案[与和及]?解析|试题答案|试题解析|答案|解析|评分标准|answer(?: key|s)?|solutions?"
    # 带标题前缀的答案区标题：行首允许一段不含空白和标点的短前缀
    # （如“八年级数学”“深圳市2025年中考适应性考试数学”），
    # 行尾仍以参考答案/答案与解析/评分标准收尾。裸“答案”“解析”不接受前缀。
    r"|[^\s，。；：:,.!?？;、（）()【】\[\]<>《》]{1,30}(?:参考答案(?:[与和及]?(?:试题)?解析|及评分标准)?|答案[与和及]解析|评分标准)"
    r")[ \t]*[:：]?[ \t]*$"
)
_NUMBERED_LINE_PREFIX = r"(?m)^[ \t]*(?P<leading_images>(?:\[\[IMAGE:[^\r\n]+?\]\][ \t]*)*)"
# 行首题号标记；分隔符后紧跟数字的“小数外观”行（如“7.64的平方根”）
# 由 main_marker_starts_block 按编号连续性判定，这里不预先排除。
MAIN_QUESTION_MARKER = re.compile(
    _NUMBERED_LINE_PREFIX
    + r"(?:(?P<ordinal>第)|(?P<qprefix>[Qq]))?[ \t]*(?P<number>\d{1,3})[ \t]*"
    + r"(?(ordinal)[题題]|(?(qprefix)[:：.．、)]|[.．、]))[ \t]*"
)
PAREN_QUESTION_MARKER = re.compile(_NUMBERED_LINE_PREFIX + r"[（(][ \t]*(?P<number>\d{1,3})[ \t]*[）)][ \t]*")
IMAGE_MARKER = re.compile(
    r"\[\[IMAGE:(?P<path>[^\]|]+?)(?:\|caption=(?P<caption>[^\]]*))?\]\]"
)
_INLINE_MAIN_QUESTION_MARKER = re.compile(
    r"(?P<prefix>[。！？!?．.][ \t\r\n]*)"
    r"(?P<number>\d{1,2})[ \t]*[.．、](?![ \t]*\d)[ \t]*"
)


def question_number_key(printed_number: str) -> str:
    """Match printed numeric labels such as 01 and 1 without renaming the source question."""
    return str(int(printed_number)) if printed_number.isdecimal() else printed_number


def answer_table_entries(text: str) -> list[tuple[str, str, dict[str, int]]]:
    """Read explicit 题号/答案 row or column relationships, preserving cell markup."""
    from lxml import html as html_parser

    entries = []
    for table_index, table in enumerate(re.findall(r"<table\b[^>]*>.*?</table>", text, re.I | re.S)):
        root = html_parser.fromstring(table)
        rows = [row.xpath("./td|./th") for row in root.xpath(".//tr")]

        def plain(cell):
            return "".join(cell.itertext()).strip()

        def add(number_cell, answer_cell, row, column):
            number = plain(number_cell)
            value = (answer_cell.text or "") + "".join(
                html_parser.tostring(child, encoding="unicode") for child in answer_cell
            )
            if re.fullmatch(r"\d{1,2}", number) and int(number) > 0 and plain(answer_cell):
                entries.append((str(int(number)), value.strip(),
                                {"table": table_index + 1, "row": row + 1, "column": column + 1}))

        for row_index, row in enumerate(rows):
            if not row or plain(row[0]) != "题号":
                continue
            if len(row) == 2 and plain(row[1]) in {"答案", "参考答案", "标准答案"}:
                for index in range(row_index + 1, len(rows)):
                    if len(rows[index]) == 2:
                        add(rows[index][0], rows[index][1], index, 1)
            elif row_index + 1 < len(rows):
                answers = rows[row_index + 1]
                if len(answers) == len(row) and plain(answers[0]) in {"答案", "参考答案", "标准答案"}:
                    for column in range(1, len(row)):
                        add(row[column], answers[column], row_index + 1, column)
    return entries


def boundary_text(text: str) -> str:
    """Ignore display wrappers and image markers when locating a paragraph label."""
    return re.sub(r"</?(?:p|span|b|strong|i|em|u|table|tbody|tr|td)\b[^>]*>", "", IMAGE_MARKER.sub("", text), flags=re.I).strip()


def split_consecutive_inline_main_questions(
    text: str,
    *,
    current_number: int,
    following_number: int | None,
) -> tuple[list[str], int]:
    split_offsets: list[int] = []
    expected_number = current_number + 1
    marker_text = IMAGE_MARKER.sub(lambda match: " " * len(match.group(0)), text)
    for marker in _INLINE_MAIN_QUESTION_MARKER.finditer(marker_text):
        marker_number = int(marker.group("number"))
        if marker_number != expected_number:
            continue
        split_offsets.append(marker.start("number"))
        expected_number += 1
    if not split_offsets or expected_number != following_number:
        return [text], current_number
    boundaries = [0, *split_offsets, len(text)]
    return (
        [
            text[start:end].strip()
            for start, end in zip(boundaries, boundaries[1:])
            if text[start:end].strip()
        ],
        expected_number - 1,
    )


def main_marker_is_decimal(match: re.Match[str]) -> bool:
    """True when the character right after the marker's delimiter is a digit.

    "7.64的平方根" looks like a decimal, not like a question number; "7. 64"
    (space after the dot) is a normal marker.
    """
    source = match.string
    position = match.end("number")
    while source[position : position + 1] in (" ", "\t"):
        position += 1
    if source[position : position + 1] not in (".", "．", "、"):
        return False
    return source[position + 1 : position + 2].isdigit()


def decimal_marker_continues(number: int, previous: int | None) -> bool:
    return number == 1 if previous is None else number == previous + 1


def main_marker_starts_block(match: re.Match[str], previous: int | None) -> bool:
    """Whether a MAIN_QUESTION_MARKER match may start a new numbered block.

    ``previous`` is the last accepted number in this section (None before the
    first).  Decimal-looking matches must continue the numbering exactly so a
    stray "102.56" in the answer area cannot swallow later questions; other
    markers keep the usual strictly-increasing rule (gaps allowed).
    """
    number = int(match.group("number"))
    if main_marker_is_decimal(match):
        return decimal_marker_continues(number, previous)
    return previous is None or number > previous


def line_marker_is_decimal_looking(line: str) -> bool:
    """True when a leading "N."/"N．"/"N、" marker is followed by a digit."""
    value = str(line or "")
    match = re.match(r"^[ \t]*\d{1,3}[ \t]*[.．、]", value)
    return match is not None and value[match.end() : match.end() + 1].isdigit()


def has_sequential_main_marker(texts) -> bool:
    """True when the lines hold a marker that could start a numbered block."""
    return any(
        (marker := MAIN_QUESTION_MARKER.match(text)) is not None
        and main_marker_starts_block(marker, None)
        for text in texts
    )


def extract_question_marker_number(line: str) -> int | None:
    value = str(line or "").strip()
    if not value:
        return None
    for pattern in [
        r"^(?:Q|q)\s*(\d{1,2})(?:\b|[\s:：.．、)])",
        r"^第\s*(\d{1,2})\s*[题題]",
        r"^(\d{1,2})\s*[.．、)]",
    ]:
        match = re.match(pattern, value)
        if match and 1 <= int(match.group(1)) <= 99:
            return int(match.group(1))
    return None


def split_answer_text(text: str) -> tuple[str, str]:
    cleaned = textwrap.dedent(str(text or "")).strip()
    heading = ANSWER_HEADING.search(cleaned)
    if heading is None:
        return cleaned, ""
    return cleaned[: heading.start()].strip(), cleaned[heading.end() :].strip()


def looks_like_answer_section_heading(line: str) -> bool:
    value = str(line or "").strip()
    if not value:
        return False
    return ANSWER_HEADING.fullmatch(value) is not None


def next_leading_main_question_number(
    texts: list[str], *, after_index: int, previous: int | None = None
) -> int | None:
    for text in texts[after_index + 1 :]:
        if looks_like_answer_section_heading(text):
            return None
        number = extract_question_marker_number(text)
        if number is None:
            continue
        if line_marker_is_decimal_looking(text) and not decimal_marker_continues(
            number, previous
        ):
            continue
        return number
    return None


def split_inline_main_question_paragraphs(
    rich_paragraphs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    current_number: int | None = None
    in_answer_section = False
    plain_paragraphs = [
        boundary_text(
            IMAGE_MARKER.sub("", str(paragraph.get("text") or ""))
        ).strip()
        for paragraph in rich_paragraphs
    ]
    for index, paragraph in enumerate(rich_paragraphs):
        text = str(paragraph.get("text") or "").strip()
        plain_text = plain_paragraphs[index]
        if looks_like_answer_section_heading(plain_text):
            in_answer_section = True
        if in_answer_section or not text:
            normalized.append(paragraph)
            continue
        leading_number = extract_question_marker_number(plain_text)
        if leading_number is not None and (
            not line_marker_is_decimal_looking(plain_text)
            or decimal_marker_continues(leading_number, current_number)
        ):
            current_number = leading_number
        if current_number is None:
            normalized.append(paragraph)
            continue
        segments, final_number = split_consecutive_inline_main_questions(
            (text if paragraph.get("images_in_text_order") else IMAGE_MARKER.sub("", text)).strip(),
            current_number=current_number,
            following_number=next_leading_main_question_number(
                plain_paragraphs, after_index=index, previous=current_number
            ),
        )
        if len(segments) == 1:
            normalized.append(paragraph)
            continue
        if not paragraph.get("images_in_text_order"):
            segments = _attach_inline_images_to_source_segments(
                paragraph,
                segments=segments,
                current_number=current_number,
                final_number=final_number,
            )
        for segment in segments:
            paths = {m.group("path") for m in IMAGE_MARKER.finditer(segment)}
            normalized.append({
                **paragraph,
                "text": segment,
                # The original XML contains all questions in this paragraph.
                # Reusing it would reintroduce the other question on export.
                "xml": "",
                "image_relationships": {key: path for key, path in (paragraph.get("image_relationships") or {}).items() if path in paths},
                "floating_image_paths": [path for path in paragraph.get("floating_image_paths", []) if path in paths],
            })
        current_number = final_number
    return normalized


def _attach_inline_images_to_source_segments(
    paragraph: dict[str, Any],
    *,
    segments: list[str],
    current_number: int,
    final_number: int,
) -> list[str]:
    fallback_paths = list(dict.fromkeys(m.group("path") for m in IMAGE_MARKER.finditer(str(paragraph.get("text") or ""))))

    def attach_to_last(paths: list[str]) -> list[str]:
        assigned = list(segments)
        for path in paths:
            assigned[-1] = f"{assigned[-1].rstrip()}\n[[IMAGE:{path}]]"
        return assigned

    relationships = paragraph.get("image_relationships")
    raw_xml = str(paragraph.get("xml") or "")
    if not isinstance(relationships, dict) or not relationships or not raw_xml:
        return attach_to_last(fallback_paths)
    try:
        root = ElementTree.fromstring(raw_xml)
    except ElementTree.ParseError:
        return attach_to_last(fallback_paths)

    text_parts: list[str] = []
    positioned_images: list[tuple[int, str]] = []
    text_length = 0
    for element in root.iter():
        local_name = str(element.tag).split("}")[-1]
        if local_name == "t":
            value = str(element.text or "")
            text_parts.append(value)
            text_length += len(value)
            continue
        if local_name != "blip":
            continue
        relationship_id = next(
            (
                str(value)
                for key, value in element.attrib.items()
                if str(key).split("}")[-1] == "embed"
            ),
            "",
        )
        image_path = str(relationships.get(relationship_id) or "").strip()
        if image_path:
            positioned_images.append((text_length, image_path))
    if not positioned_images:
        return attach_to_last(fallback_paths)

    source_text = "".join(text_parts)
    expected_number = current_number + 1
    split_offsets: list[int] = []
    for marker in _INLINE_MAIN_QUESTION_MARKER.finditer(source_text):
        marker_number = int(marker.group("number"))
        if marker_number != expected_number:
            continue
        split_offsets.append(marker.start("number"))
        expected_number += 1
        if marker_number == final_number:
            break
    if len(split_offsets) != len(segments) - 1:
        return attach_to_last(fallback_paths)

    assigned = list(segments)
    positioned_paths: set[str] = set()
    for image_offset, image_path in positioned_images:
        segment_index = sum(image_offset >= offset for offset in split_offsets)
        assigned[segment_index] = (
            f"{assigned[segment_index].rstrip()}\n[[IMAGE:{image_path}]]"
        )
        positioned_paths.add(image_path)
    for image_path in fallback_paths:
        if image_path not in positioned_paths:
            assigned[-1] = f"{assigned[-1].rstrip()}\n[[IMAGE:{image_path}]]"
    return assigned
