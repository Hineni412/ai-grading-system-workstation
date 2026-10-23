"""智学网 Excel 工作簿解析：识别「小题得分明细」与「客观题作答明细」两种表。

只解析单元格文本，不在这里做名单匹配与分值检查——那些属于 planning。
"""

from __future__ import annotations

import re
import csv
import io
import math
import unicodedata
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

_SHEET_NAME_IDENTITY = {"姓名", "学生姓名", "考生姓名", "学生", "名字"}
_EXAM_NO_HEADERS = {"准考证号", "考号", "考生号", "学籍号", "学号", "学生编号"}
_SUMMARY_HEADERS = {
    "得分": "total",
    "成绩": "total",
    "客观分": "objective",
    "主观分": "subjective",
    "总分": "total",
    "单选题": "single_choice_total",
    "多选题": "multi_choice_total",
    "填空题": "fill_total",
    "解答题": "solution_total",
    "客观题": "objective",
}
_KEY_ROW_MARKER = "客观题答案"
_ABSENT_MARKERS = {"缺考", "缺", "未考", "—", "-", "--", "/"}

_CLASS_HINT_RE = re.compile(r"(\d+)\s*班")
_SUB_COL_RE = re.compile(r"^(\d+)\s*[(（]\s*(\d+)\s*[)）]$")
_COMBINED_COL_RE = re.compile(r"^(\d+)\s*[-~～—–]+\s*(\d+)$")
_QUESTION_COL_RE = re.compile(r"^\d{1,3}$")
_OPTION_LETTERS_RE = re.compile(r"^[A-Fa-f]{1,6}$")
_STAT_LABEL_RE = re.compile(
    r"(?:全班|本班|班级|全年级|年级|全校|学校)?"
    r"(?:平均分?|均分|合计|总计|得分率|最高分|最低分|标准差|人数)"
    r"(?:[%％]|[（(][%％][)）])?"
)
_STAT_SCOPE_RE = re.compile(r"全年级|年级|全校|学校")
_STAT_MEAN_RE = re.compile(
    r"(?:全班|本班|班级|全年级|年级|全校|学校)?(?:平均分?|均分)(?:[%％]|[（(][%％][)）])?"
)
_STAT_RATE_RE = re.compile(
    r"(?:全班|本班|班级|全年级|年级|全校|学校)?得分率(?:[%％]|[（(][%％][)）])?"
)

_HEADER_SEARCH_ROWS = 80


@dataclass(frozen=True, slots=True)
class ParsedColumn:
    index: int
    header: str
    role: str  # identity|summary|question|sub|combined|unknown
    key: str = ""
    question_no: int | None = None
    sub_index: int | None = None
    combined_end: int | None = None


@dataclass(slots=True)
class ParsedRow:
    excel_row: int
    cells: dict[int, str]


@dataclass(slots=True, eq=False)
class ParsedSheet:
    name: str
    kind: str  # scores|options|unrecognized
    title: str = ""
    class_hint: str | None = None
    header_row: int = 0
    header_rows: int = 1
    columns: list[ParsedColumn] = field(default_factory=list)
    rows: list[ParsedRow] = field(default_factory=list)
    answer_key_row: int | None = None
    answer_key_cells: dict[int, str] = field(default_factory=dict)
    stat_rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    preview_rows: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class ParsedUpload:
    upload_id: str
    filename: str
    sheets: list[ParsedSheet]


def normalize_name(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def class_digits(value: Any) -> str | None:
    """Extract the class number from '9', '9班', '八年级9班', '八(9)班'."""
    text = str(value or "").strip()
    if not text:
        return None
    match = re.search(r"(?:\(|（)?(\d+)(?:\)|）)?\s*班", text)
    if match is None:
        match = re.search(r"(\d+)\s*$", text)
    return match.group(1) if match else None


def parse_score(value: Any) -> float | None:
    """Numeric score or None for blank/absent markers."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    text = str(value).strip()
    if not text or text in _ABSENT_MARKERS:
        return None
    try:
        result = float(text)
        return result if math.isfinite(result) else None
    except ValueError:
        return None


def is_absent_marker(value: Any) -> bool:
    return str(value or "").strip() in _ABSENT_MARKERS


def normalize_option_letters(value: Any) -> str | None:
    text = str(value or "").strip().upper()
    if not text:
        return None
    if not _OPTION_LETTERS_RE.fullmatch(text):
        return None
    return "".join(sorted(set(text)))


def _classify_column(header: str) -> ParsedColumn:
    clean = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(header or "")))
    if not clean:
        return ParsedColumn(0, header, "unknown")
    if clean in _SHEET_NAME_IDENTITY:
        return ParsedColumn(0, clean, "identity", key="name")
    if clean in _EXAM_NO_HEADERS:
        return ParsedColumn(0, clean, "identity", key="exam_no")
    if clean in {"班级", "班别", "行政班", "教学班"}:
        return ParsedColumn(0, clean, "identity", key="class")
    if clean in {'科目', '学科'}:
        return ParsedColumn(0, clean, 'identity', key='subject')
    if clean in {'卷别', '试卷类型', '试卷版本', '场次'}:
        return ParsedColumn(0, clean, 'identity', key='version')
    if clean in ("序号", "座号"):
        return ParsedColumn(0, clean, "identity", key="other")
    clean = re.sub(r"(?:得分|分数|成绩)$", "", clean) or clean
    if clean in {'总', '总计'}:
        clean = '总分'
    summary_key = _SUMMARY_HEADERS.get(clean)
    if summary_key is not None:
        return ParsedColumn(0, clean, "summary", key=summary_key)
    if any(
        token in clean
        for token in ("排名", "名次", "占比", "得分率", "学情", "均分")
    ):
        return ParsedColumn(0, clean, "summary", key="other")
    clean = re.sub(r"^(?:第|Q|q|题号)", "", clean)
    clean = re.sub(r"题", "", clean).replace("至", "-").replace("到", "-")
    clean = re.sub(r"\(P(\d+)\)", r"(\1)", clean, flags=re.I)
    if _QUESTION_COL_RE.fullmatch(clean):
        return ParsedColumn(0, clean, "question", question_no=int(clean))
    sub = _SUB_COL_RE.match(clean)
    if sub is not None:
        return ParsedColumn(
            0,
            clean,
            "sub",
            question_no=int(sub.group(1)),
            sub_index=int(sub.group(2)),
        )
    combined = _COMBINED_COL_RE.match(clean)
    if combined is not None and int(combined.group(1)) < int(combined.group(2)):
        return ParsedColumn(
            0,
            clean,
            "combined",
            question_no=int(combined.group(1)),
            combined_end=int(combined.group(2)),
        )
    return ParsedColumn(0, clean, "unknown")


def _row_texts(row: tuple[Any, ...]) -> list[str]:
    return [str(int(cell)) if isinstance(cell, float) and math.isfinite(cell) and cell.is_integer()
            else str(cell).strip() if cell is not None else "" for cell in row]


def _pivot_long(columns: list[ParsedColumn], rows: list[ParsedRow], question_index: int,
                score_index: int) -> tuple[list[ParsedColumn], list[ParsedRow]]:
    """Reshape observations without guessing scores or resolving conflicting repeats."""
    identities = [c for c in columns if c.role == "identity" and c.header not in {"序号", "座号"}]
    question_headers = list(dict.fromkeys(row.cells.get(question_index, "") for row in rows))
    output_columns = identities + [replace(_classify_column(h), index=len(columns) + i, header=h)
                                   for i, h in enumerate(question_headers)]
    question_columns = {c.header: c.index for c in output_columns[len(identities):]}
    grouped: dict[tuple[str, ...], ParsedRow] = {}
    for row in rows:
        key = tuple(row.cells.get(c.index, "") for c in identities)
        result = grouped.setdefault(key, ParsedRow(row.excel_row, {c.index: row.cells.get(c.index, "") for c in identities}))
        index = question_columns[row.cells.get(question_index, "")]
        value = row.cells.get(score_index, "")
        if index in result.cells and result.cells[index] != value:
            raise ValueError(f"第 {row.excel_row} 行与前面的同一学生、同一题得分冲突，请保留正确的一条")
        result.cells[index] = value
    return output_columns, list(grouped.values())


def _find_header(rows: list[tuple[int, list[str]]]) -> int:
    for index, (_excel_row, texts) in enumerate(rows[:_HEADER_SEARCH_ROWS]):
        if any(_classify_column(text).key in {"name", "exam_no"} for text in texts):
            return index
    return -1


def _first_text(texts: list[str]) -> str:
    for text in texts:
        if text:
            return text
    return ""


def parse_sheet(name: str, raw_rows: list[tuple[int, list[str]]], mapping: dict[str, Any] | None = None) -> ParsedSheet:
    mapping = mapping or {}
    sample = [{"row": row, "cells": cells} for row, cells in raw_rows[:80]]
    if mapping.get("ignore"):
        return ParsedSheet(name=name, kind="unrecognized", preview_rows=sample)
    header_index = next((i for i, (row, _) in enumerate(raw_rows)
                         if row == mapping.get("header_row")), _find_header(raw_rows))
    if header_index < 0:
        return ParsedSheet(name=name, kind="unrecognized", preview_rows=sample)
    header_excel_row, header_texts = raw_rows[header_index]
    header_texts = list(header_texts)
    depth = max(1, min(4, int(mapping.get("header_rows") or 1)))
    if not mapping.get("header_rows") and header_index + 1 < len(raw_rows):
        next_texts = raw_rows[header_index + 1][1]
        if any(re.fullmatch(r"[(（]\d+[)）]", cell) for cell in next_texts):
            depth = 2
    for _, lower in raw_rows[header_index + 1:header_index + depth]:
        parent = ""
        for i, value in enumerate(lower):
            if i >= len(header_texts):
                header_texts.append("")
            if header_texts[i]:
                parent = header_texts[i]
            if value:
                combined = f"{parent}{value}" if re.fullmatch(r"[(（]\d+[)）]", value) else value
                if _classify_column(header_texts[i]).role != "identity":
                    header_texts[i] = combined
    for key, value in (mapping.get("columns") or {}).items():
        index = int(key)
        if 0 <= index < len(header_texts):
            header_texts[index] = str(value)
    title = ""
    for _excel_row, texts in raw_rows[:header_index]:
        first = _first_text(texts)
        if first:
            title = first
            break
    hint_match = _CLASS_HINT_RE.search(title)
    columns: list[ParsedColumn] = []
    for index, header in enumerate(header_texts):
        column = _classify_column(header)
        columns.append(
            ParsedColumn(
                index=index,
                header=header,
                role=column.role,
                key=column.key,
                question_no=column.question_no,
                sub_index=column.sub_index,
                combined_end=column.combined_end,
            )
        )
    data_rows = [
        ParsedRow(excel_row=excel_row, cells={i: t for i, t in enumerate(texts) if t != ""})
        for excel_row, texts in raw_rows[header_index + depth :]
        if any(texts)
    ]
    answer_key_row: int | None = None
    answer_key_cells: dict[int, str] = {}
    for row in data_rows:
        if _first_text(
            [row.cells.get(index, "") for index in range(len(header_texts))]
        ) == _KEY_ROW_MARKER:
            answer_key_row = row.excel_row
            answer_key_cells = dict(row.cells)
            break
    kind = str(mapping.get("kind") or ("options" if answer_key_row is not None else "scores"))
    identity_indexes = [col.index for col in columns if col.role == "identity"]
    first_score_index = min(
        (col.index for col in columns if col.role in {"question", "sub", "combined"}),
        default=len(header_texts),
    )
    label_indexes = sorted(
        set(range(min(first_score_index, len(header_texts))))
        | {index for index in identity_indexes if index < len(header_texts)}
    )
    stat_rows: dict[str, dict[str, Any]] = {}
    rows: list[ParsedRow] = []
    for row in data_rows:
        if row.excel_row == answer_key_row:
            continue
        label = ""
        for index in label_indexes:
            label = re.sub(
                r"\s+", "", unicodedata.normalize("NFKC", row.cells.get(index, ""))
            )
            if label:
                break
        if label and _STAT_LABEL_RE.fullmatch(label):
            metric = (
                "mean" if _STAT_MEAN_RE.fullmatch(label)
                else "rate" if _STAT_RATE_RE.fullmatch(label)
                else None
            )
            if metric is not None:
                key = f"{'grade' if _STAT_SCOPE_RE.search(label) else 'class'}:{metric}"
                if key not in stat_rows:
                    percent = "%" in label or any(
                        (value := parse_score(str(cell).rstrip("%％")))
                        is not None and value > 1
                        for cell in row.cells.values()
                    )
                    stat_rows[key] = {"cells": row.cells, "percent": percent}
            continue
        rows.append(row)
    filters = {int(key): str(value).strip() for key, value in (mapping.get('filters') or {}).items() if str(value).strip()}
    rows = [row for row in rows if all(row.cells.get(index, '').strip() == value for index, value in filters.items())]
    warnings = []
    for col in columns:
        if col.key in {'subject', 'version'}:
            values = {row.cells.get(col.index, '') for row in rows} - {''}
            if len(values) > 1:
                warnings.append(f'{col.header}含多个值（{"、".join(sorted(values))}），请在列筛选中指定本次科目或卷别')
    long_question = next((i for i, h in enumerate(header_texts) if h in {"题号", "小题号", "试题号"}), None)
    long_score = next((i for i, h in enumerate(header_texts) if h in {"得分", "分数", "成绩", "作答", "学生答案"}), None)
    if long_question is not None and long_score is not None:
        columns, rows = _pivot_long(columns, rows, long_question, long_score)
    if not any(col.role in {"question", "sub", "combined"} or col.key.endswith("_total") for col in columns):
        kind = "unrecognized"
    return ParsedSheet(
        name=name,
        kind=kind,
        title=title,
        class_hint=hint_match.group(1) if hint_match else None,
        header_row=header_excel_row,
        header_rows=depth,
        columns=columns,
        rows=rows,
        answer_key_row=answer_key_row,
        answer_key_cells=answer_key_cells,
        stat_rows=stat_rows,
        preview_rows=sample,
        warnings=warnings,
    )


def parse_upload(upload_id: str, filename: str, path: Path, mappings: dict[str, Any] | None = None) -> ParsedUpload:
    mappings = mappings or {}
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        content = path.read_bytes()
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = content.decode("gb18030")
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        rows = [(i, _row_texts(tuple(row))) for i, row in enumerate(csv.reader(io.StringIO(text), dialect), 1)]
        return ParsedUpload(upload_id, filename, [parse_sheet("CSV", rows, mappings.get("CSV"))])
    if suffix == ".xls":
        try:
            import xlrd
        except ImportError as exc:
            raise ValueError("本机缺少旧版 Excel 读取组件，请将文件另存为 .xlsx 或 .csv") from exc
        workbook = xlrd.open_workbook(file_contents=path.read_bytes(), on_demand=True)
        try:
            sheets = [parse_sheet(sheet.name, [(i + 1, _row_texts(tuple(sheet.row_values(i))))
                      for i in range(sheet.nrows)], mappings.get(sheet.name)) for sheet in workbook.sheets()]
            return ParsedUpload(upload_id, filename, sheets)
        finally:
            workbook.release_resources()
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheets: list[ParsedSheet] = []
        for sheet_name in workbook.sheetnames:
            sheet = workbook[sheet_name]
            sheet.reset_dimensions()
            raw_rows: list[tuple[int, list[str]]] = [
                (index, _row_texts(row))
                for index, row in enumerate(sheet.iter_rows(values_only=True), start=1)
            ]
            sheets.append(parse_sheet(str(sheet_name), raw_rows, mappings.get(str(sheet_name))))
        return ParsedUpload(upload_id=upload_id, filename=filename, sheets=sheets)
    finally:
        workbook.close()


def sheet_inventory(sheets: list[ParsedSheet]) -> list[dict[str, Any]]:
    return [
        {
            "name": sheet.name,
            "kind": sheet.kind,
            "class_hint": sheet.class_hint,
            "row_count": len(sheet.rows),
            "header_row": sheet.header_row,
            "header_rows": sheet.header_rows,
            "columns": [{"index": c.index, "header": c.header, "role": c.role, "key": c.key} for c in sheet.columns],
            "preview_rows": sheet.preview_rows,
        }
        for sheet in sheets
    ]
