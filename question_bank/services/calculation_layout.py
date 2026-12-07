"""Read the display boundaries of a group of independent calculations.

The caller supplies a display copy of the stem. Native formula previews can
expose confirmed subquestion labels while preserving each expression. No result
from this module is used as a scoring or storage input.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass

from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from lxml import etree, html as lxml_html


_OBJECT = "\ufffc"
_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
_LABEL = re.compile(r"[（(][ \u3000]*(\d{1,2})[ \u3000]*[）)]|([" + _CIRCLED + "])")
_LEADING_NUMBER = re.compile(r"^\s*(?:第\s*)?\d{1,3}\s*(?:[.．、](?!\d)|题)\s*")
_SCORE = re.compile(
    r"[（(]\s*(?:本小题|本题|满分|每(?:小)?题|每(?:小)?问|共)?\s*\d+(?:\.\d+)?\s*分"
    r"(?:\s*[，,]\s*(?:共|总分)\s*\d+(?:\.\d+)?\s*分)?\s*[）)]"
)
_INSTRUCTION = re.compile(
    r"(?:请\s*)?(?:分别\s*)?(?:直接\s*)?(?:计算|化简(?:并求值)?|先化简[，,]\s*再求值"
    r"|求值|因式分解|分解因式|解(?:下列)?(?:方程|不等式)(?:组)?)"
    r"(?:\s*(?:下列|以下|下面)?\s*(?:各)?\s*(?:题|式|方程|不等式)(?:组)?)?"
    r"\s*[：:。]?"
)
_HAN = re.compile(r"[\u3400-\u9fff]")
_MATH = re.compile(r"[0-9０-９+−×÷=√^\ufffc]")
_UNSUPPORTED = re.compile(r"\[\[IMAGE:|<(?:table|img)\b", re.IGNORECASE)
_PLAIN_STYLE = re.compile(r"&lt;(/?(?:u|sup|sub))&gt;", re.IGNORECASE)
_STYLE_CONTENT = re.compile(r"<(u|sup|sub)>[\s\S]*?</\1>", re.IGNORECASE)
_INLINE_FORMULA = re.compile(r"\$\$[\s\S]+?\$\$|\$[^$\n]+?\$|\\\([\s\S]+?\\\)|\\\[[\s\S]+?\\\]")
_FORMULA_LABEL_AFTER_SEPARATOR = re.compile(r"\s*" + _LABEL.pattern)
_FORMULA_TOKEN = re.compile(r"\\(?:[A-Za-z]+|.)|[{}()（）\[\];；]")
_FORMULA_NESTING = {
    "(": 1, "（": 1, "[": 1, "{": 1, r"\left": 1, r"\begin": 1,
    ")": -1, "）": -1, "]": -1, "}": -1, r"\right": -1, r"\end": -1,
}
_WORD_NO_CONTENT = frozenset(map(qn, ("w:pPr", "w:proofErr", "w:bookmarkStart", "w:bookmarkEnd")))
_WORD_MATH = frozenset(map(qn, ("m:oMath", "m:oMathPara")))
CALCULATION_CSS = """
.calculation-parts{display:flex;flex-wrap:wrap;align-items:baseline;gap:.4em 1.25em;margin-block:.35em}
@media screen{.calculation-parts{overflow-x:auto}}
.calculation-part{display:grid;grid-template-columns:3.2em minmax(0,1fr);align-items:baseline;
  flex:1 0 max-content;min-inline-size:calc(50% - .625em);max-inline-size:100%}
.calculation-label{white-space:nowrap;font-variant-numeric:tabular-nums}
.calculation-body{min-width:0;white-space:pre-wrap;overflow-wrap:anywhere}
.calculation-body .qm{white-space:normal}
.calculation-body .qm--display,.calculation-body .katex-display,
.calculation-body .katex-display>.katex,.calculation-body .katex-display>.katex>.katex-html{
  display:inline;margin:0;text-align:start;white-space:normal}
"""


@dataclass(frozen=True)
class CalculationPart:
    label: str
    body: str


@dataclass(frozen=True)
class CalculationLayout:
    heading: str
    parts: tuple[CalculationPart, ...]


@dataclass(frozen=True)
class _Piece:
    text: str
    node: etree._Element | None = None
    formula_text: str = ""


def _stem_start(text: str) -> str:
    return _LEADING_NUMBER.sub("", _SCORE.sub("", text.strip(), count=1), count=1).lstrip()


def has_calculation_heading_or_number(text: str) -> bool:
    start = _stem_start(text[:160])
    return bool(_LABEL.match(start) or _INSTRUCTION.match(start)) and not _UNSUPPORTED.search(text)


def _is_boundary(text: str, start: int) -> bool:
    before = text[:start]
    prefix = before.rstrip()
    return (
        not prefix
        or len(before) - len(prefix) >= 2
        or before[-1:] in ("\n", "\r", "\t", "\u3000")
        or prefix[-1:] in ("；", ";", "。")
    )


def _bounds(text: str, *, selected_parts: bool = False) -> tuple[slice, list[tuple[str, slice]]] | None:
    first = _LABEL.search(text)
    if first is None:
        return None
    heading = _stem_start(text[:first.start()])
    if heading and not _INSTRUCTION.fullmatch(heading.rstrip()):
        return None
    matches = [first, *(match for match in _LABEL.finditer(text, first.end())
                        if _is_boundary(text, match.start()))]
    numbers = [int(match[1]) if match[1] else _CIRCLED.index(match[2]) + 1 for match in matches]
    if selected_parts:
        if numbers[0] < 1 or numbers != sorted(set(numbers)):
            return None
    elif len(numbers) < 2 or numbers != list(range(1, len(numbers) + 1)):
        return None
    parts = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[start:end]
        visible = _INSTRUCTION.sub("", body.strip(), count=1)
        if _HAN.search(visible) or not _MATH.search(visible):
            return None
        start += len(body) - len(body.lstrip())
        end -= len(body) - len(body.rstrip())
        parts.append((re.sub(r"\s+", "", match[0]), slice(start, end)))
    prompt = text[:first.start()].rstrip()
    return slice(len(prompt) - len(prompt.lstrip()), len(prompt)), parts


def calculation_text_lines(value: str, *, first_part_only: bool = False) -> list[str] | None:
    """Give text-only consumers one full subquestion per line."""
    if not has_calculation_heading_or_number(value):
        return None
    # Mask delimited TeX and formatting tags with the same number of characters
    # so that its parentheses never become subquestion markers.
    visible = _INLINE_FORMULA.sub(lambda m: _OBJECT * len(m[0]), value)
    visible = _STYLE_CONTENT.sub(lambda m: _OBJECT * len(m[0]), visible)
    bounds = _bounds(visible)
    if bounds is None:
        return None
    heading, parts = bounds
    prompt = _LEADING_NUMBER.sub("", value[heading], count=1).strip()
    lines = [prompt] if prompt else []
    lines.extend(f"{label} {value[span].strip()}" for label, span in (parts[:1] if first_part_only else parts))
    return lines


def _layout(
    pieces: Sequence[_Piece], render: Callable[[list[tuple[_Piece, str]]], str], *,
    drop_heading_number: bool = False,
    selected_parts: bool = False,
) -> CalculationLayout | None:
    visible = "".join(piece.text for piece in pieces)
    bounds = _bounds(visible, selected_parts=selected_parts)
    if bounds is None:
        return None
    heading, parts = bounds
    offsets = []
    offset = 0
    for piece in pieces:
        offsets.append(offset)
        offset += len(piece.text)

    def select(span: slice) -> list[tuple[_Piece, str]]:
        return [(piece, piece.text[max(0, span.start - offset):span.stop - offset])
                for offset, piece in zip(offsets, pieces, strict=True)
                if offset < span.stop and offset + len(piece.text) > span.start]

    laid_out = tuple(CalculationPart(label, render(select(span))) for label, span in parts)
    if drop_heading_number and (number := _LEADING_NUMBER.match(visible[heading])):
        heading = slice(heading.start + number.end(), heading.stop)
    return CalculationLayout(render(select(heading)) if heading.start < heading.stop else "", laid_out)


def _numbered_formula_parts(value: str) -> list[tuple[str, str]]:
    value = value.lstrip()
    first = _LABEL.match(value)
    if first is None:
        return []
    labels = [first]
    depth = 0
    for token in _FORMULA_TOKEN.finditer(value, first.end()):
        depth += _FORMULA_NESTING.get(token[0], 0)
        if depth == 0 and token[0] in (";", "；"):
            label = _FORMULA_LABEL_AFTER_SEPARATOR.match(value, token.end())
            if label is not None:
                labels.append(label)
    ends = [label.start() for label in labels[1:]] + [len(value)]
    return [(re.sub(r"\s+", "", label[0]), value[label.end():end].strip())
            for label, end in zip(labels, ends, strict=True)]


def _expose_formula_labels(piece: _Piece) -> list[_Piece]:
    node = piece.node
    if node is None or len(node) or not (latex := node.get("data-latex")):
        return [piece]
    formulas = _numbered_formula_parts(latex)
    if not formulas:
        return [piece]
    # Both representations must agree before moving a label out of the formula.
    plain = _numbered_formula_parts(piece.formula_text)
    if [label for label, _ in formulas] != [label for label, _ in plain]:
        return [piece]
    result = []
    for (label, formula), (_, text) in zip(formulas, plain, strict=True):
        if not formula.strip(";； ") or not text.strip(";； "):
            return [piece]
        span = etree.Element(node.tag, {**node.attrib, "data-latex": formula})
        span.text = text
        if result:
            result.append(_Piece("\n"))
        result.extend((_Piece(label), _Piece(_OBJECT, span, text)))
    return result


def calculation_html(
    blocks: Sequence[Mapping[str, object]], *,
    render_text: Callable[[str], str] = html.escape,
) -> str:
    """Reflow projected HTML, preserving math spans and inline formatting."""
    text = "\n".join(str(block.get("text") or "") for block in blocks)
    if not has_calculation_heading_or_number(text) or any(block.get("asset_urls") for block in blocks):
        return ""
    pieces: list[_Piece] = []

    def walk(node: etree._Element) -> None:
        if node.text:
            pieces.append(_Piece(node.text))
        for child in node:
            if child.tag in ("p", "div", "br"):
                pieces.append(_Piece("\n"))
                if child.tag != "br":
                    walk(child)
                    pieces.append(_Piece("\n"))
            elif child.tag in ("span", "sup", "sub", "u", "b", "strong", "em"):
                if child.get("data-latex") or child.tag in ("sup", "sub", "u"):
                    pieces.append(_Piece(_OBJECT, child, child.text_content()))
                else:
                    walk(child)
            else:
                raise ValueError("Unsupported calculation markup")
            if child.tail:
                pieces.append(_Piece(child.tail))

    def render(selected: list[tuple[_Piece, str]]) -> str:
        return "".join(lxml_html.tostring(piece.node, encoding="unicode", with_tail=False)
                       if piece.node is not None else render_text(piece.formula_text or text)
                       for piece, text in selected)

    try:
        for block in blocks:
            markup = str(block.get("html") or "")
            if not markup:
                value = str(block.get("text") or "")
                # Protect delimited formulas in old text-only stems as well.
                start = 0
                for match in _INLINE_FORMULA.finditer(value):
                    walk(lxml_html.fragment_fromstring(
                        _PLAIN_STYLE.sub(r"<\1>", html.escape(value[start:match.start()])), create_parent=True))
                    pieces.append(_Piece(_OBJECT, formula_text=match[0]))
                    start = match.end()
                markup = _PLAIN_STYLE.sub(r"<\1>", html.escape(value[start:]))
            walk(lxml_html.fragment_fromstring(markup, create_parent=True))
            pieces.append(_Piece("\n"))
    except (ValueError, etree.ParserError):
        return ""
    layout = _layout(pieces, render, drop_heading_number=True)
    expanded = [item for piece in pieces for item in _expose_formula_labels(piece)]
    if len(expanded) > len(pieces):
        with_labels = _layout(expanded, render, drop_heading_number=True)
        if with_labels is not None and (layout is None or len(with_labels.parts) > len(layout.parts)):
            layout = with_labels
    if layout is None:
        return ""
    return (
        (f'<div class="calculation-heading">{layout.heading}</div>' if layout.heading else "")
        + '<div class="calculation-parts">' + "".join(
            '<div class="calculation-part">'
            f'<span class="calculation-label">{html.escape(part.label)}</span>'
            f'<div class="calculation-body">{part.body}</div></div>' for part in layout.parts)
        + "</div>"
    )


def layout_calculation_preview(blocks: list[dict]) -> list[dict]:
    rendered = calculation_html(blocks)
    if not rendered:
        return blocks
    return [{**blocks[0], "text": "\n".join(str(block["text"]) for block in blocks),
             "html": rendered, "segments": [], "rows": []}]


def reflow_calculation_markup(markup: str) -> str:
    if "calculation-parts" in markup or _UNSUPPORTED.search(markup):
        return markup
    lines = re.sub(r"<(?:br\b[^>]*|/p|/div)>", "\n", markup, flags=re.IGNORECASE)
    text = html.unescape(re.sub(r"<[^>]+>", "", lines))
    return calculation_html(({"text": text, "html": markup},)) or markup


def word_calculation_width(element: etree._Element) -> float:
    """Estimate the width in em of the editable Word expression."""
    if not isinstance(element.tag, str):
        return 0
    name = etree.QName(element).localname
    if name == "t":
        return sum(1 if unicodedata.east_asian_width(char) in ("W", "F") else 0.7
                   for char in element.text or "")
    if name.endswith("Pr"):
        return 0
    if name in {"sSub", "sSup", "sSubSup", "sPre"}:
        base = next((child for child in element if child.tag == qn("m:e")), None)
        scripts = max((word_calculation_width(child) for child in element if child is not base), default=0)
        return (word_calculation_width(base) if base is not None else 0) + 0.75 * scripts
    widths = [word_calculation_width(child) for child in element]
    if name == "f":
        fraction_type = element.find(f"{qn('m:fPr')}/{qn('m:type')}")
        if fraction_type is not None and fraction_type.get(qn("m:val")) in {"lin", "skw"}:
            return sum(widths) + 0.7
        return max(widths, default=0) + 0.4
    if name in {"eqArr", "m", "limLow", "limUpp"}:
        return max(widths, default=0)
    if name == "mr":
        return sum(widths) + max(0, len(widths) - 1)
    return sum(widths) + {"rad": 1, "d": 1.4, "nary": 1.2}.get(name, 0)


def calculation_word_layout(
    blocks: Sequence[Mapping[str, object]], *, selected_parts: bool = False,
) -> CalculationLayout | None:
    """Split copied Word paragraphs while retaining native equation elements."""
    source = "\n".join(str(block.get("text") or "") for block in blocks)
    if source.strip() and not has_calculation_heading_or_number(source):
        return None
    pieces: list[_Piece] = []
    try:
        for block in blocks:
            xml = str(block.get("xml") or "").strip()
            if not xml:
                if str(block.get("text") or "").strip():
                    return None
                continue
            paragraph = parse_xml(xml)
            if paragraph.tag != qn("w:p"):
                return None
            for child in paragraph:
                if child.tag in _WORD_NO_CONTENT:
                    continue
                if child.tag in _WORD_MATH:
                    pieces.append(_Piece(_OBJECT, child))
                    continue
                if child.tag != qn("w:r"):
                    return None
                properties = child.find(qn("w:rPr"))
                for node in child:
                    if node.tag == qn("w:rPr"):
                        continue
                    if node.tag in (qn("w:br"), qn("w:cr"), qn("w:tab")):
                        pieces.append(_Piece("\t" if node.tag == qn("w:tab") else "\n"))
                    elif node.tag == qn("w:t") or node.tag in _WORD_MATH:
                        run = OxmlElement("w:r")
                        if properties is not None:
                            run.append(deepcopy(properties))
                        run.append(deepcopy(node))
                        if node.tag == qn("w:t"):
                            pieces.append(_Piece(node.text or "", run))
                        else:
                            pieces.append(_Piece(_OBJECT, run))
                    else:
                        return None
            pieces.append(_Piece("\n"))
    except (ValueError, etree.XMLSyntaxError):
        return None

    def render(selected: list[tuple[_Piece, str]]) -> str:
        paragraph = OxmlElement("w:p")
        for piece, text in selected:
            if text == _OBJECT and piece.node is not None:
                paragraph.append(deepcopy(piece.node))
                continue
            run = deepcopy(piece.node) if piece.node is not None else OxmlElement("w:r")
            node = run.find(qn("w:t"))
            if node is None:
                node = OxmlElement("w:t")
                run.append(node)
            node.set(qn("xml:space"), "preserve")
            node.text = text.replace("\n", " ").replace("\r", " ").replace("\t", " ")
            paragraph.append(run)
        return paragraph.xml

    return _layout(pieces, render, drop_heading_number=True, selected_parts=selected_parts)
