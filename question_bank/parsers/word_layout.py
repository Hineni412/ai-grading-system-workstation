"""Relate Word drawings to printed questions while preserving Word source text."""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import TYPE_CHECKING

from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE
from lxml.etree import tostring
from PIL import Image

from question_bank.parsers.paper_numbering import ANSWER_HEADING, IMAGE_MARKER, boundary_text, question_number_key
from question_bank.parsers.word_rich_content import _ILLUSTRATION_REFERENCE, rich_question_positions

if TYPE_CHECKING:
    import fitz

_MARKER = "https://word-layout.invalid/drawing/"
_PICTURE = "http://schemas.openxmlformats.org/drawingml/2006/picture"
_WORD_GROUP = "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"
_SHARED_FIGURE = re.compile(
    r"^第\s*(\d{1,3})\s*(?:题\s*)?[、,，和与及]\s*(?:第\s*)?(\d{1,3})\s*题\s*"
    r"(?:共用|共享)\s*(?:(?:同一[幅张]|[上下左右])\s*)?图",
    re.MULTILINE,
)


@dataclass(frozen=True)
class DrawingPosition:
    page: int
    box: fitz.Rect
    questions: tuple[tuple[str, str], ...]
    rendered: bytes | None = None


def drawing_id(drawing) -> str:
    properties = drawing.find(qn("wp:docPr"))
    return properties.get("id", "") if properties is not None else ""


def _available_drawing_ids(properties):
    used = {prop.get("id", "").lstrip("0") for prop in properties}
    return (number for number in map(str, count(1)) if number not in used)


def _make_drawing_ids_unique(document):
    # Assign IDs to occurrences in the import copy before extracting paragraph XML.
    properties = document.element.body.xpath(".//wp:docPr")
    available = _available_drawing_ids(properties)
    seen = set()
    for prop in properties:
        original = prop.get("id", "")
        if not original.isdecimal():
            continue
        number = original.lstrip("0")
        if number in seen:
            prop.set("id", next(available))
        seen.add(number)


def _transparent_drawing(document, original, drawing_number):
    # Word does not emit PDF links for groups. A transparent, non-wrapping
    # picture with the same anchor geometry carries their PDF annotation.
    anchor = deepcopy(original)
    anchor.set("allowOverlap", "1")
    anchor.set("behindDoc", "0")
    anchor.set("relativeHeight", "0")
    for child in list(anchor):
        if child.tag.rsplit("}", 1)[-1].startswith("wrap"):
            anchor.replace(child, OxmlElement("wp:wrapNone"))
            break
    extent = anchor.find(qn("wp:extent"))
    transparent = io.BytesIO()
    Image.new("RGBA", (2, 2)).save(transparent, format="PNG")
    transparent.seek(0)
    inline = document.part.new_pic_inline(transparent, int(extent.get("cx")), int(extent.get("cy")))
    anchor.replace(anchor.find(qn("a:graphic")), inline.find(qn("a:graphic")))
    props = anchor.find(qn("wp:docPr"))
    props.set("id", drawing_number)
    container = OxmlElement("w:drawing")
    container.append(anchor)
    in_run = next(node for node in original.iterancestors() if node.getparent().tag == qn("w:r"))
    in_run.addnext(container)
    return container, props


def _marked_pdf(document, drawings, composite=()) -> bytes:
    bank_root = Path(__file__).resolve().parents[1]
    bundled_pwsh = bank_root.parent / "runtime" / "powershell" / "pwsh.exe"
    pwsh = str(bundled_pwsh) if bundled_pwsh.is_file() else (
        shutil.which("pwsh") or r"C:\Program Files\PowerShell\7\pwsh.exe"
    )
    script = bank_root / "personalized_papers" / "office_to_pdf.ps1"
    with tempfile.TemporaryDirectory(prefix="word-exam-layout-") as workspace:
        docx = Path(workspace) / "source.docx"
        pdf = docx.with_suffix(".pdf")
        # Link annotations give each occurrence its own rectangle, even when
        # multiple occurrences reference the same image bytes.
        markers = []
        extra = []
        available = _available_drawing_ids(document.element.body.xpath(".//wp:docPr"))
        try:
            for key, node in drawings.items():
                if key in composite:
                    container, prop = _transparent_drawing(document, node, next(available))
                    extra.append(container)
                else:
                    prop = node.find(qn("wp:docPr"))
                link = OxmlElement("a:hlinkClick")
                link.set(qn("r:id"), document.part.relate_to(
                    _MARKER + key, RELATIONSHIP_TYPE.HYPERLINK, is_external=True,
                ))
                prop.insert(0, link)
                markers.append((prop, link))
            document.save(docx)
        finally:
            for prop, link in markers:
                prop.remove(link)
            for container in extra:
                container.getparent().remove(container)
        result = subprocess.run(
            [pwsh, "-NoLogo", "-NoProfile", "-File", str(script), "-WordOnly",
             "-InputPath", str(docx), "-OutputPath", str(pdf)],
            timeout=18, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return pdf.read_bytes() if result.returncode == 0 and pdf.is_file() else b""


def _question_areas(layout, pdf, answer_document):
    import fitz

    columns = defaultdict(list)
    questions = layout["question_marks"]
    answers = layout["answer_marks"]
    for section, marks in (("question", questions), ("answer", answers)):
        if answer_document:
            section = "question"
        for (page, column, top), qid, record in marks:
            columns[page, column].append((top, (section, qid.removeprefix("Q")), record))
    answer_start = layout["answer_start"]
    areas = defaultdict(list)
    column_starts = defaultdict(list)
    for (page, column), marks in columns.items():
        bounds = pdf[page].rect
        split = layout["crop_splits"].get(page)
        left = split if split is not None and column else bounds.x0
        right = split if split is not None and column == 0 else bounds.x1
        for i, (top, ref, record) in enumerate(marks):
            end = marks[i + 1][0] if i + 1 < len(marks) else bounds.y1
            if ref[0] == "question" and answer_start and answer_start[:2] == (page, column):
                end = min(end, answer_start[2])
            if end > top:
                areas[page].append((ref, fitz.Rect(left, top, right, end)))
                edge = layout["edges"].get((page, column, top), top)
                if (i == 0 and split is not None and edge < top
                        and _ILLUSTRATION_REFERENCE.search(layout["records"][record][2])):
                    column_starts[page].append((ref, fitz.Rect(left, edge, right, end), top))
    return areas, column_starts


def _owners(box, areas, column_starts=()):
    overlaps = [(ref, (box & area).get_area()) for ref, area in areas]
    overlaps = sorted(((ref, area) for ref, area in overlaps if area >= box.get_area() * 0.09),
                      key=lambda value: -value[1])
    if len(overlaps) == 1 and overlaps[0][1] >= box.get_area() * 0.94:
        return (overlaps[0][0],)
    if len(overlaps) == 2 and overlaps[0][0][0] == overlaps[1][0][0]:
        return tuple(sorted((ref for ref, _ in overlaps), key=lambda ref: int(ref[1])))
    # At a column's first question a side-by-side diagram may start slightly
    # above the printed number. Require the diagram to cross that line and
    # fit entirely below the confirmed cut, inside the referencing question.
    aligned = [ref for ref, extended, top in column_starts if box.y0 < top < box.y1 and extended.contains(box)]
    return tuple(aligned) if len(aligned) == 1 else ()


def _crop_composite(page, box, drawing, other_markers, text_lines):
    import fitz

    if any((other & box).get_area() > 2 for other in other_markers):
        return None
    text_in_drawing = "".join(node.text or "" for node in drawing.iter(qn("w:t"), qn("m:t")))
    text_in_drawing = "".join(text_in_drawing.split())
    for line, text in text_lines:
        if (line & box).get_area() > 2 and "".join(text.split()) not in text_in_drawing:
            return None
    pixmap = page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), clip=box, alpha=False)
    if all(low > 245 for low, _ in Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples).getextrema()):
        return None
    return pixmap.tobytes("png")


def read_drawing_positions(document, *, answer_document: bool) -> dict[str, DrawingPosition]:
    if os.name != "nt":
        return {}
    anchors = document.element.body.xpath(".//wp:anchor")
    if not anchors:
        return {}
    _make_drawing_ids_unique(document)
    drawings = {}
    composite = set()
    for node in anchors:
        key = drawing_id(node)
        prop = node.find(qn("wp:docPr"))
        graphic = node.find(".//" + qn("a:graphicData"))
        if (not key.isdecimal() or graphic is None
                or prop.find(qn("a:hlinkClick")) is not None
                or any(parent.tag.endswith("}Fallback") for parent in node.iterancestors())):
            continue
        if graphic.get("uri") != _PICTURE:
            wrapped_group = graphic.get("uri") == _WORD_GROUP and any(
                node.find(qn(wrap)) is not None for wrap in ("wp:wrapSquare", "wp:wrapTight")
            )
            if node.find(qn("wp:wrapNone")) is None and not wrapped_group:
                continue
            composite.add(key)
        drawings[key] = node
    if not drawings:
        return {}
    import fitz

    from backend.document_parsing.rubric_auto_cropper import locate_pdf_question_regions

    try:
        exported = _marked_pdf(document, drawings, composite)
        if not exported:
            return {}
        layout = locate_pdf_question_regions(exported, whole_document_is_answer=answer_document)
        with fitz.open(stream=exported, filetype="pdf") as pdf:
            areas, column_starts = _question_areas(layout, pdf, answer_document)
            positions = {}
            repeated = set()
            text_lines = defaultdict(list)
            for page_index, box, text in layout["records"]:
                text_lines[page_index].append((fitz.Rect(box), text))
            for page in pdf:
                markers = [link for link in page.get_links() if link.get("uri", "").startswith(_MARKER)]
                for link in markers:
                    key = link["uri"].removeprefix(_MARKER)
                    box = link["from"] & page.rect
                    if key not in drawings or box.is_empty or key in repeated:
                        continue
                    if key in positions:
                        del positions[key]
                        repeated.add(key)
                        continue
                    owners = _owners(box, areas[page.number], column_starts[page.number])
                    rendered = None
                    if key in composite and owners and box.get_area() < page.rect.get_area() * .6:
                        rendered = _crop_composite(page, box, drawings[key],
                            [other["from"] for other in markers if other is not link], text_lines[page.number])
                    if key not in composite or rendered:
                        positions[key] = DrawingPosition(page.number, box, owners, rendered)
            return positions
    except (OSError, ValueError, RuntimeError, AttributeError, StopIteration, subprocess.TimeoutExpired):
        return {}


def _shared_figure_pairs(paragraphs, starts):
    pairs = set()
    section = "question"
    for paragraph in paragraphs:
        visible = boundary_text(str(paragraph.get("text") or ""))
        if ANSWER_HEADING.fullmatch(visible):
            section = "answer"
        for match in _SHARED_FIGURE.finditer(visible):
            refs = tuple(sorted(((section, question_number_key(n)) for n in match.groups()),
                                key=lambda ref: int(ref[1])))
            if refs[0] != refs[1] and all(ref in starts for ref in refs):
                pairs.add(refs)
    return pairs


def apply_drawing_positions(paragraphs, drawings):
    boundaries = rich_question_positions(paragraphs)
    starts = {ref: index for index, ref in boundaries.items()}
    shared_figures = _shared_figure_pairs(paragraphs, starts)
    placed = defaultdict(list)
    result = []
    source_ref = None
    for index, original in enumerate(paragraphs):
        paragraph = {key: value for key, value in original.items() if key != "word_drawing_indexes"}
        source_ref = boundaries.get(index, source_ref)
        if not original.get("word_drawing_indexes"):
            result.append(paragraph)
            continue
        paths = [match["path"] for match in IMAGE_MARKER.finditer(paragraph["text"])]
        handled = set()
        remove = set()
        confirmed = set()
        for key, indexes in original["word_drawing_indexes"].items():
            drawing = drawings[key]
            refs = drawing.questions
            indicated = set(refs or (source_ref,))
            shared = [pair for pair in shared_figures if indicated.issubset(pair)]
            if len(shared) > 1:
                continue
            if shared:
                refs = shared[0]
            if (len(indexes) != 1 or not refs or any(ref not in starts for ref in refs)
                    or (source_ref and source_ref[0] != refs[0][0])):
                continue
            occurrence, = indexes
            path = paths[occurrence]
            if refs == (source_ref,):
                # Keep a picture inside its original equation, option or
                # paragraph. Only prevent the boundary heuristic moving it.
                confirmed.add(occurrence)
                if drawing.rendered:
                    handled.add(key)
                continue
            handled.add(key)
            remove.add(occurrence)
            record = {"text": f"[[IMAGE:{path}]]", "images_in_text_order": True}
            if len(refs) == 2:
                record["word_layout_candidates"] = {
                    "path": path, "previous_question_id": f"Q{refs[0][1]}", "next_question_id": f"Q{refs[1][1]}",
                    "source_section": refs[0][0],
                }
                if shared:
                    record["word_layout_candidates"]["shared_in_source"] = True
            elif source_ref != refs[0]:
                record["placement_note"] = f"配图已按 Word 页面上的位置归入第 {refs[0][1]} 题。"
            placed[starts[refs[0]]].append((drawing.page, drawing.box.y0, drawing.box.x0, record))
        if handled and paragraph.get("xml"):
            root = parse_xml(paragraph["xml"])
            for node in root.xpath(".//wp:anchor"):
                if drawing_id(node) in handled:
                    node.getparent().remove(node)
            paragraph["xml"] = tostring(root, encoding="unicode")
        if remove or confirmed:
            if remove:
                positions = iter(range(len(paths)))
                paragraph["text"] = IMAGE_MARKER.sub(lambda match: "" if next(positions) in remove else match[0],
                                                      paragraph["text"]).strip()
            remaining = [i for i in range(len(paths)) if i not in remove]
            old_floating = set(paragraph.get("floating_image_indexes", ())) - confirmed
            paragraph["floating_image_indexes"] = [new for new, old in enumerate(remaining) if old in old_floating]
            paragraph["floating_image_paths"] = list(dict.fromkeys(paths[old] for old in remaining if old in old_floating))
            remaining_paths = {paths[i] for i in remaining}
            paragraph["image_relationships"] = {key: path for key, path in paragraph["image_relationships"].items()
                                                if path in remaining_paths}
        result.append(paragraph)
    return [record for i, paragraph in enumerate(result)
            for record in (paragraph, *(row[3] for row in sorted(placed[i], key=lambda row: row[:3])))
            if record.get("text")]
