"""Display-only projection of saved review material."""

from __future__ import annotations

import re
from typing import Any

from lxml import html

from backend.config_workspace.sources import _structured_config_rich_text


_PARAGRAPH = re.compile(r"(?:<|&lt;)/?(?:p|div|br)(?:\s+[^<>\r\n]*?=[^<>\r\n]*?)?\s*/?(?:>|&gt;)", re.I)
_INLINE_STYLE = re.compile(r"(?:<|&lt;)/?(?:b|strong|em|i|span)(?:\s+[^<>\r\n]*?=[^<>\r\n]*?)?(?:>|&gt;)", re.I)
_PROTECTED_TEXT = re.compile(
    r"\$\$[\s\S]+?\$\$|\$[^$\n]+\$|\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\]"
    r"|<(sup|sub|table)(?:\s[^<>]*)?>[\s\S]*?</\1>", re.I,
)
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_LABEL = re.compile(r"[（(][ \t]*([1-9１-９]\d?)[ \t]*[）)]|([①-⑳])")
_BOUNDARY = re.compile(r"(?:[\n\t\u3000；;。:：]\s*| {2,})$")
_SCORE_ONLY = re.compile(r"\s*(?:[（(]\s*\d+(?:\.\d+)?\s*分\s*[）)]\s*)?")


def review_display_text(text: str) -> str:
    """Recognize saved formatting without interpreting it as arbitrary HTML."""
    return _INLINE_STYLE.sub("", _PARAGRAPH.sub("\n", text)).strip()


def _label_number(match: re.Match[str]) -> int:
    return int(match[1]) if match[1] else _CIRCLED.index(match[2]) + 1


def printed_part_number(label: str, index: int) -> int | None:
    """Use the printed number when the rubric identifies a simple subquestion."""
    text = re.sub(r"\s+", "", label)
    if not text or text in (f"第(P{index})问", f"第（P{index}）问"):
        return index
    text = re.sub(r"^(?:原题)?第|(?:小)?问$", "", text)
    match = _LABEL.fullmatch(text)
    if match:
        return _label_number(match)
    return int(text) if text.isdecimal() else None


def _part_ranges(text: str) -> dict[int, tuple[int, int]]:
    visible = _PROTECTED_TEXT.sub(lambda match: "\ufffc" * len(match[0]), text)
    markers: list[tuple[int, int, int, int]] = []
    for match in _LABEL.finditer(visible):
        prefix = visible[:match.start()]
        if prefix.strip() and not _BOUNDARY.search(prefix):
            continue
        number = _label_number(match)
        if markers and number == markers[-1][0] and _SCORE_ONLY.fullmatch(visible[markers[-1][3]:match.start()]):
            # Some exports include both a paragraph label and the printed label.
            markers[-1] = (number, markers[-1][1], match.start(), match.end())
        else:
            markers.append((number, match.start(), match.start(), match.end()))
    if not markers or [marker[0] for marker in markers] != list(range(1, len(markers) + 1)):
        return {}
    return {
        number: (start, markers[index + 1][1] if index + 1 < len(markers) else len(text))
        for index, (number, _, start, _) in enumerate(markers)
    } | {0: (0, markers[0][1])}


def _calculation_block(block: dict[str, Any], part: int) -> dict[str, Any] | None:
    if 'class="calculation-part"' not in (block.get("html") or ""):
        return None
    wrapper = html.fragment_fromstring(block["html"], create_parent=True)
    for group in wrapper.find_class("calculation-parts"):
        found = False
        for item in group.find_class("calculation-part"):
            labels = item.find_class("calculation-label")
            label = _LABEL.fullmatch(labels[0].text_content().strip()) if labels else None
            if label and _label_number(label) == part:
                found = True
            else:
                item.drop_tree()
        if found:
            return {**block, "text": wrapper.text_content(), "html": "".join(
                html.tostring(node, encoding="unicode") for node in wrapper
            )}
    return None


def _block_text(block: dict[str, Any], text: str) -> dict[str, Any]:
    if text == block["text"]:
        return block
    return {**block, **_structured_config_rich_text(text), "text": text, "html": ""}


def select_review_question_blocks(
    blocks: list[dict[str, Any]], part: int, *, part_count: int,
) -> list[dict[str, Any]]:
    """Keep the shared introduction and the selected, identifiable source part."""
    for block in blocks:
        if selected := _calculation_block(block, part):
            return [selected]

    visible = [review_display_text(block["text"]) for block in blocks]
    ranges = _part_ranges("\n".join(visible))
    if part not in ranges or (part_count > 1 and len(ranges) - 1 != part_count):
        return []
    result = []
    offset = 0
    for block, text in zip(blocks, visible, strict=True):
        for start, end in (ranges[0], ranges[part]):
            if offset < end and offset + len(text) > start:
                fragment = text[max(0, start - offset):end - offset].strip()
                if fragment:
                    result.append(_block_text(block, fragment))
        offset += len(text) + 1
    return result
