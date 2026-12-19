"""Shared physical dimensions, order, numbering, scores and labels for paper downloads."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from question_bank.document_pipeline.legacy_exports import published_math_metadata
from question_bank.services.assembly_basket_state import SectionSpec
from question_bank.services.question_read_service import assembly_score

from .paper_docx_exporter import _canonical_type_group, _section_index_label
from .paper_pdf_exporter import _blocks, _groups

MM = 72 / 25.4
TILE_RESERVE_PT = 27
FORMATS = {
    "A4": (210, 297, 1), "A4x2": (297, 210, 2), "A3": (420, 297, 2),
    "B4": (250, 353, 1), "B4x2": (353, 250, 2), "8K": (390, 270, 2),
    "16K": (195, 270, 1), "B5": (176, 250, 1),
}

EDITIONS = {"sheet": "答题卡", "teacher": "教师版", "student": "学生版"}


@dataclass(frozen=True)
class PrintDraft:
    title: str
    header_text: str = ""
    layout_mode: str = "sequential"
    sections: Sequence[SectionSpec] = ()


@dataclass(frozen=True)
class PaperGeometry:
    width: int
    height: int
    columns: int
    seal: int
    margin: int
    top: int = 13
    bottom: int = 17

    @property
    def column_width(self):
        return (self.width - self.seal) / self.columns - self.margin * 2

    @property
    def tile_height(self):
        return self.height - self.top - self.bottom - TILE_RESERVE_PT / MM


def geometry(spec, edition):
    w, h, columns = FORMATS[spec["paper"]]
    seal = 24 if spec["seal"] and edition == "student" else 0
    # Scannable papers reserve the full stamp area before laying out any text.
    return PaperGeometry(w, h, columns, seal, 11 if columns == 2 else 14,
                         bottom=28 if spec.get("page_identity") else 17)


def header_info(spec, total):
    info = []
    if spec["duration"]:
        info.append(f"考试时间 {spec['duration']} 分钟")
    if total:
        info.append(f"满分 {total:g} 分")
    return "     ".join(info)


def student_fields(spec):
    if spec.get("page_identity"):
        return spec["fields"]
    fields = spec["fields"].strip()
    if "_" not in fields:
        fields = "     ".join(s + " __________" for s in fields.split())
    return fields


def group_heading(index, title, group):
    scores = [q["score"] for _, q in group]
    details = [f"共 {len(group)} 题"]
    if len(set(scores)) == 1 and scores[0]:
        details.append(f"每题 {scores[0]:g} 分")
    if sum(scores):
        details.append(f"共 {sum(scores):g} 分")
    return f"{_section_index_label(index)}、{title}（{'，'.join(details)}）"


def prepare_paper(draft, spec, questions):
    groups = _groups([dict(q) for q in questions], draft.layout_mode == "grouped_by_type",
                     draft.sections if draft.layout_mode == "sections" else None)
    rows = []
    for title, group in groups:
        for number, q in group:
            settings = spec["items"].get(str(q["id"]), {})
            q["settings"] = settings
            q["kind"] = _canonical_type_group(q.get("question_type"))
            score = settings.get("score")
            if score is None:
                score = q.get("score_value")
            q["score"] = score if score is not None else assembly_score(q.get("question_text")) or 0
            lines = settings.get("lines")
            if lines is None:
                lines = q.get("_answer_space_lines")
            if lines is None:
                lines = 8 if q["kind"] == "解答题" else 0
            if spec.get("answer_space_cap") is not None:
                lines = min(lines, spec["answer_space_cap"])
            q["lines"] = lines
            q["space"] = lines * 1.4 * spec["fonts"][3]
            rows.append((number, q))
        uniform = title and len({q["score"] for _, q in group}) == 1
        for _, q in group:
            q["show_score"] = bool(q["score"] and (not uniform or q["kind"] == "解答题"))
    return groups, rows


def paper_blocks(row, root, *, answer=False, editable=False):
    """Use the same original Word XML, image ownership and answer cleanup for both formats."""
    meta = row.get("_metadata") or published_math_metadata(
        int(row["id"]), data_root=root, question_text=str(row.get("question_text") or ""),
        answer_text=str(row.get("answer_text") or ""), source_file=row.get("source_file") if answer else None,
        question_number=str(row.get("question_number") or ""))
    return _blocks(row, meta, "answer_blocks" if answer else "question_blocks", root,
                   strip_echo=answer and row.get("_strip_echo", True), editable=editable,
                   fallback_sink=row.get("_fallbacks"))
