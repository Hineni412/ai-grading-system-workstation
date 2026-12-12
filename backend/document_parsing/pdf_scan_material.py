"""Editable source material for scanned exam questions."""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Callable, Sequence
from typing import Any

import fitz
from PIL import Image, ImageDraw

from question_bank.document_pipeline.math_omml import RestrictedMathError, parse_restricted_latex


MAX_SCAN_DRAFT = 24_000
_FIGURE = re.compile(r"\[\[图([1-9]\d*)\]\]")
_TABLE_RULE = re.compile(r":?-{3,}:?")
_MATH = re.compile(r"\$([^$\n]+)\$")
_MATH_CELL = re.compile(r"[\dA-Za-z.+\-−×÷=<>≤≥≠±() /^_{}]+")
_CELL_DIVIDER = re.compile(r"\$[^$]*\$|\\\||\|")
_SUPER_DIGITS = "⁰¹²³⁴⁵⁶⁷⁸⁹"
_SUB_DIGITS = "₀₁₂₃₄₅₆₇₈₉"
_SCRIPT_DIGITS = re.compile(f"[{_SUPER_DIGITS}]+|[{_SUB_DIGITS}]+")


def _script_notation(text: str) -> str:
    return _SCRIPT_DIGITS.sub(
        lambda match: ("^" if match[0][0] in _SUPER_DIGITS else "_") + "{" +
        unicodedata.normalize("NFKC", match[0]) + "}", text,
    )


def _match_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", _script_notation(html.unescape(text))).replace("−", "-")
    text = re.sub(r"\\(?:begin|end)\{[^}]+\}", "", text)
    text = re.sub(r"\\(?:left|right|frac|text|mathrm)\b", "", text)
    return "".join(re.findall(r"[\w.^+\-×÷<>≤≥≠±√=]", text))


def _bounds(page: fitz.Page, record: dict[str, Any]) -> fitz.Rect:
    x0, y0, x1, y1 = record["bbox"]
    return fitz.Rect(x0 * page.rect.width, y0 * page.rect.height,
                     x1 * page.rect.width, y1 * page.rect.height)


def draft_cell_text(value: str) -> str:
    value = html.unescape(value.strip())
    if not value or "$" in value:
        return value
    math = unicodedata.normalize("NFKC", _script_notation(value))
    if _MATH_CELL.fullmatch(math) and re.search(r"(?<=[\w}])\s*[+\-−×÷=<>≤≥≠±/^_]\s*[\w{]", math):
        return f"${math}$"
    return value


def draft_table_rows(lines: Sequence[str]) -> list[list[str]]:
    rows = []
    for line in lines:
        value = line[1:-1]
        start = 0
        cells = []
        for match in _CELL_DIVIDER.finditer(value):
            if match.group() == "|":
                cells.append(draft_cell_text(value[start:match.start()]))
                start = match.end()
        cells.append(draft_cell_text(value[start:]))
        rows.append(cells)
    return [row for row in rows if not all(_TABLE_RULE.fullmatch(cell) for cell in row)]


def compile_scan_draft(draft: str, figures: Sequence[str], *, strict: bool) -> list[dict[str, str]]:
    """Compile text, TeX and table rows without accepting raw HTML or image paths."""
    if not draft.strip() or len(draft) > MAX_SCAN_DRAFT:
        raise ValueError("请填写完整题面，并缩短过长的内容。")
    if re.search(r"\[\[(?:IMAGE|FIG):", draft, re.I):
        raise ValueError("请使用题面已有的图号标记。")
    matches = [int(mark[1]) for mark in _FIGURE.finditer(draft)]
    if matches != sorted(set(matches)) or any(number > len(figures) for number in matches):
        raise ValueError("请保留原有图号，按原顺序填写，同一图号只填一次。")
    paragraphs: list[dict[str, str]] = []
    table_lines: list[str] = []

    def checked(text: str) -> str:
        if strict:
            formulas = list(_MATH.finditer(text))
            try:
                if text.count("$") != len(formulas) * 2:
                    raise RestrictedMathError("unpaired math")
                for formula in formulas:
                    parse_restricted_latex(formula[1])
            except RestrictedMathError as exc:
                raise ValueError("有公式无法排版。请核对公式内容，并用一对 $ 包住每个公式。") from exc
        return _FIGURE.sub(lambda mark: f"[[IMAGE:{figures[int(mark[1])-1]}]]", html.escape(text, quote=False))

    def flush_table() -> None:
        if not table_lines:
            return
        rows = draft_table_rows(table_lines)
        if not rows or len(rows[0]) < 2 or any(len(row) != len(rows[0]) for row in rows):
            if strict:
                raise ValueError("表格各行的列数应相同。请用 | 分隔每个单元格。")
            paragraphs.extend({"text": checked(line)} for line in table_lines)
        else:
            rendered = ["<tr><td>" + "</td><td>".join(checked(cell) for cell in row) + "</td></tr>" for row in rows]
            paragraphs.append({"text": "<table>" + "".join(rendered) + "</table>"})
        table_lines.clear()

    for line in draft.splitlines():
        value = line.strip()
        if value.startswith("|") and value.endswith("|"):
            table_lines.append(value)
            continue
        flush_table()
        if value:
            paragraphs.append({"text": checked(value)})
    flush_table()
    return paragraphs


def scan_question_draft(
    page: fitz.Page,
    region: fitz.Rect,
    records: Sequence[dict[str, Any]],
    store_image: Callable[[bytes], str],
    figures: list[str],
) -> tuple[list[str], list[str]]:
    """Use local layout recognition for content and line OCR to check transcriptions."""
    lines, issues = [], []
    detected = [(_bounds(page, record), record) for record in records]
    corroboration = [(box, record["text"]) for box, record in detected
                     if record["kind"] == "scan_line" and record.get("confidence", 0) >= .96
                     and region.contains(box)]
    primary = [(box, record) for box, record in detected
               if record["kind"] in {"text", "title", "table", "image"} and region.contains(box)]
    # Tables sometimes have a second layout record for text inside their cells.
    tables = [box for box, record in primary if record["kind"] == "table"]
    primary = [(box, record) for box, record in primary
               if record["kind"] == "table" or not any(table.contains(box) for table in tables)]
    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=region, colorspace=fitz.csGRAY, alpha=False)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    uncovered = image.point(lambda value: 255 if value < 150 else 0)
    cover = ImageDraw.Draw(uncovered)
    visited: list[fitz.Rect] = []
    for box, record in sorted(primary, key=lambda entry: (entry[0].y0, entry[0].x0)):
        if any((other & box).get_area() > min(other.get_area(), box.get_area()) * .2 for other in visited):
            issues.append("有识别区域重叠，请对照原图核对图文位置。")
            continue
        text = re.sub(r"\$\$([^$]+)\$\$", lambda m: "$" + " ".join(m[1].split()) + "$", record["text"]).strip()
        if record["kind"] == "image":
            if any((area & box).get_area() > .8 * area.get_area() and _match_text(value)
                   for area, value in corroboration):
                issues.append("有图文混合区域，请确认该处是题图还是要录入的内容。")
            picture = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=box, alpha=False)
            figures.append(store_image(picture.tobytes("png")))
            text = f"[[图{len(figures)}]]"
        elif text:
            inside = [area for area in corroboration if (area[0] & box).get_area() >= .86 * area[0].get_area()]
            comparison = "".join(_match_text(value) for _, value in sorted(inside, key=lambda v: (v[0].y0, v[0].x0)))
            if record["kind"] == "table":
                rows = draft_table_rows([line.strip() for line in text.splitlines()
                                    if line.strip().startswith("|") and line.strip().endswith("|")])
                original = "".join(_match_text(cell) for row in rows for cell in row)
                rectangular = rows and len(rows[0]) >= 2 and all(len(row) == len(rows[0]) for row in rows)
                if rectangular:
                    text = "\n".join("| " + " | ".join(row) + " |" for row in rows)
                if not rectangular or not original or original != comparison:
                    issues.append("请核对表格的行列和单元格内容。")
            else:
                text = "\n".join(draft_cell_text(line) for line in text.splitlines())
                math_outside_markup = re.search(r"[=<>≤≥≠±√⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉]", _MATH.sub("", text))
                stacked_math = re.search(r"\\(?:frac|sqrt|begin)\b", text)
                if math_outside_markup or stacked_math or not comparison or comparison != _match_text(text):
                    issues.append("请核对公式和文字是否与原图一致。" if "$" in text else "请核对有疑点的文字。")
        if not text:
            continue
        visited.append(box)
        lines.append(text)
        cover.rectangle((int(box.x0 * 2) - pix.x - 2, int(box.y0 * 2) - pix.y - 2,
                         int(box.x1 * 2) - pix.x + 2, int(box.y1 * 2) - pix.y + 2), fill=0)
    if uncovered.histogram()[255] > 12:
        issues.append("原图还有未覆盖的内容，请补录后保存。")
    if not lines:
        lines = [value for _, value in sorted(corroboration, key=lambda entry: (entry[0].y0, entry[0].x0))]
        issues.append("未能完整识别本题，请对照原图补录。")
    return lines, list(dict.fromkeys(issues))
