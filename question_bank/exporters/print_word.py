"""Editable Word editions of a saved paper. Word owns final line and page breaks."""

from __future__ import annotations

import io

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.image.image import Image
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from docx.text.paragraph import Paragraph

from .base_exporter import add_page_number_to_paragraph
from .paper_docx_exporter import _body_content_size, _section_index_label
from .paper_pdf_exporter import _checked_image
from .print_jobs import choice_rows
from .print_layout import (
    EDITIONS, MM, geometry, group_heading, header_info, paper_blocks, prepare_paper, student_fields,
)
from .print_word_blocks import word_element, write_content


def _text(p, value, size, *, bold=False, center=False, after=0, keep=True):
    fmt = p.paragraph_format
    fmt.keep_with_next = keep
    fmt.keep_together = True
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(after)
    fmt.line_spacing = 1.05
    p.alignment = 1 if center else 0
    run = p.add_run(value)
    run.bold = bold
    run.font.size = Pt(round(size * 2) / 2)
    if bold:
        run._r.rPr.get_or_add_rFonts().set(qn("w:eastAsia"), "黑体")
    return p


def _table(owner, rows, widths, *, grid=False):
    table = owner.add_table(rows=rows, cols=len(widths))
    table.autofit = False
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table._tbl.tblPr.find(qn("w:tblW")).set(qn("w:type"), "dxa")
    table._tbl.tblPr.find(qn("w:tblW")).set(qn("w:w"), str(round(sum(widths) * 20)))
    if grid:
        table.style = "Table Grid"
    for col, width in zip(table.columns, widths):
        col.width = Pt(width)
        for cell in col.cells:
            cell.width = Pt(width)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    for row in table.rows:
        row._tr.get_or_add_trPr().append(word_element("cantSplit"))
    return table


def _seal(section, page, spec):
    # A page-relative header table repeats on every sheet, outside both text columns.
    header = section.header
    table = header.add_table(rows=1, cols=2, width=Mm(18))
    table.autofit = False
    props = table._tbl.tblPr
    props.insert(0, word_element("tblpPr", vertAnchor="page", horzAnchor="page",
                                 tblpX=Mm(4).twips, tblpY=Mm(10).twips))
    border = word_element("tblBorders")
    border.append(word_element("right", val="dashed", sz=6, color="444444"))
    props.append(border)
    table.rows[0].height = Mm(page.height - 20)
    for i, label in enumerate((student_fields(spec), "密封线内请勿答题")):
        cell = table.cell(0, i)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        if i == 0:
            cell._tc.get_or_add_tcPr().append(word_element("textDirection", val="btLr"))
            _text(cell.paragraphs[0], label, 10, center=True, keep=False)
        else:
            p = _text(cell.paragraphs[0], "\n".join(label), 10, center=True, keep=False)
            p.paragraph_format.line_spacing = Mm(page.height * .09)


def _setup(document, page, title, spec, edition, fonts):
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE if page.width > page.height else WD_ORIENT.PORTRAIT
    section.page_width, section.page_height = Mm(page.width), Mm(page.height)
    section.left_margin, section.right_margin = Mm(page.margin + page.seal), Mm(page.margin)
    section.top_margin, section.bottom_margin = Mm(page.top), Mm(page.bottom)
    section.footer_distance = Mm(6)
    section.header_distance = Mm(4)
    props = section._sectPr
    cols = props.find(qn("w:cols"))
    cols.set(qn("w:num"), str(page.columns))
    cols.set(qn("w:space"), str(Mm(2 * page.margin).twips))
    grid = props.find(qn("w:docGrid"))
    if grid is not None:
        props.remove(grid)
    normal = document.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    normal.font.size = Pt(round(fonts[3] * 2) / 2)
    normal.paragraph_format.space_after = Pt(0)
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.line_spacing = 1.08
    if page.seal:
        _seal(section, page, spec)
    footers = [section.footer]
    if spec.get("page_identity"):
        # Keep the first-page name line below the title. Detached continuation
        # pages also identify their owner when the teacher prints the DOCX.
        section.different_first_page_header_footer = True
        _text(section.header.paragraphs[0], spec["fields"], 9, center=True)
        footers.append(section.first_page_footer)
    for part in footers:
        footer = part.paragraphs[0]
        footer.add_run(f"{title}    {EDITIONS[edition]}    ")
        add_page_number_to_paragraph(footer)
        for run in footer.runs:
            run.font.size = Pt(9)


def _header(document, draft, spec, page, edition, fonts, groups, total):
    width = page.column_width * MM
    title = draft.title or "数学试卷"
    document.core_properties.title = title
    _setup(document, page, title, spec, edition, fonts)
    if spec.get("page_header"):
        _text(document.sections[0].header.paragraphs[0], spec["page_header"], 9, center=True)
    label = title if edition == "student" else title + " · " + EDITIONS[edition]
    _text(document.add_paragraph(), label, fonts[0], bold=True, center=True, after=3)
    if draft.header_text:
        _text(document.add_paragraph(), draft.header_text, fonts[1], center=True, after=3)
    if edition == "sheet":
        table = _table(document, 1, [width * .66, width * .34])
        _text(table.cell(0, 0).paragraphs[0], "班级 ________   姓名 ________\n考号 ___________________", fonts[1])
        barcode = table.cell(0, 1)
        _text(barcode.paragraphs[0], "条形码粘贴区", 10, center=True)
        edges = word_element("tcBorders")
        for side in ("left", "right", "top", "bottom"):
            edges.append(word_element(side, val="dashed", sz=6))
        barcode._tc.get_or_add_tcPr().append(edges)
        table.rows[0].height = Pt(48)
        _text(document.add_paragraph(), "请用 2B 铅笔填涂选择题，其余题目在指定区域内作答。", 9)
    else:
        info = header_info(spec, total)
        if info:
            _text(document.add_paragraph(), info, fonts[1], center=True, after=4)
        if not page.seal and student_fields(spec):
            _text(document.add_paragraph(), student_fields(spec), fonts[1], center=True, after=5)
        if edition == "student" and groups[0][0] and not spec.get("answer_key"):
            labels = [_section_index_label(i) for i in range(len(groups))]
            # Avoid squeezing long custom section lists into a single row.
            per = max(3, int(width / 30) - 2)
            for offset in range(0, len(labels), per):
                row = ["题号", *labels[offset:offset + per]]
                if offset + per >= len(labels):
                    row.append("总分")
                grid = _table(document, 2, [width / len(row)] * len(row), grid=True)
                for index, value in enumerate(row):
                    _text(grid.cell(0, index).paragraphs[0], value, 9, center=True)
                    _text(grid.cell(1, index).paragraphs[0], "" if index else "得分", 9, center=True)
                for tr in grid.rows:
                    tr.height = Pt(17)
    if spec["notes"]:
        notes = _text(document.add_paragraph(), spec["notes"], 9.5)
        notes.paragraph_format.space_before = Pt(4)
    rule = _text(document.add_paragraph(), "", 3, after=12)
    rule.paragraph_format.line_spacing = Pt(5)
    borders = word_element("pBdr")
    borders.append(word_element("bottom", val="double", sz=6, color="222222", space=1))
    rule._p.get_or_add_pPr().append(borders)


def _heading(document, label, width, size, student):
    if student:
        table = _table(document, 2, [39, 39, width - 78])
        for i, text in enumerate(("得分", "评卷人")):
            for j in range(2):
                cell = table.cell(j, i)
                border = word_element("tcBorders")
                for edge in ("top", "left", "bottom", "right"):
                    border.append(word_element(edge, val="single", sz=4))
                cell._tc.get_or_add_tcPr().append(border)
                _text(cell.paragraphs[0], text if j == 0 else "", 9, center=True)
                table.rows[j].height = Pt(15)
        p = table.cell(0, 2).merge(table.cell(1, 2)).paragraphs[0]
        _text(document.add_paragraph(), "", 3).paragraph_format.line_spacing = Pt(9)
    else:
        p = document.add_paragraph()
    _text(p, label, size, bold=True, after=4)
    if not student:
        p.paragraph_format.space_before = Pt(8)
        p.paragraph_format.space_after = Pt(8)


def _bookmark(p, number, *, end=False):
    # A collapsed bookmark has no printed width. Use paper numbers, never bank IDs.
    key = 900000000 + number * 2 + int(end)
    name = ("End_" if end else "Question_") + str(number)
    index = len(p) if end else int(p.find(qn("w:pPr")) is not None)
    p.insert(index, word_element("bookmarkStart", id=key, name=name))
    p.insert(index + 1, word_element("bookmarkEnd", id=key))


def _option_table(document, grid, root, width, font):
    # Keep labels editable and vertically centred independently of picture height.
    label = grid.label_mm * MM
    widths = [label, width * MM / grid.columns - label] * grid.columns
    table = _table(document, 4 // grid.columns, widths)
    margins = word_element("tblCellMar")
    for side in ("left", "right", "top", "bottom"):
        margins.append(word_element(side, type="dxa", w=0))
    table._tbl.tblPr.append(margins)
    for i, (asset, w, h) in enumerate(grid.pictures):
        r, c = divmod(i, grid.columns)
        p = table.cell(r, c * 2).paragraphs[0]
        _text(p, grid.labels[i], font, center=True)
        drawing = table.cell(r, c * 2 + 1).paragraphs[0]
        drawing.paragraph_format.line_spacing = 1
        drawing.paragraph_format.space_before = Pt(3)
        drawing.paragraph_format.space_after = Pt(3)
        run = drawing.add_run()
        run.font.size = Pt(2)
        run.add_picture(str(_checked_image(asset, root)), width=Mm(w), height=Mm(h))


def _write_question(document, row, number, root, page, fonts, teacher):
    if row.get("_note"):
        _text(document.add_paragraph(), row["_note"], 9, after=2)
    start = _body_content_size(document)
    grid = write_content(document, row, number, root, page, fonts)
    if grid:
        _option_table(document, grid, root, page.column_width - 4, fonts[4])
    if teacher:
        write_content(document, row, number, root, page, fonts, answer=True)
    else:
        for _ in range(row["lines"]):
            # Each blank is a real paragraph. A teacher can type on or remove any line.
            blank = document.add_paragraph()
            blank.paragraph_format.line_spacing = Pt(row["space"] / row["lines"])
            blank.paragraph_format.widow_control = False
    blocks = document.element.body[start:_body_content_size(document)]
    paragraphs = [p for block in blocks for p in block.iter(qn("w:p"))]
    _bookmark(paragraphs[0], number)
    _bookmark(paragraphs[-1], number, end=True)
    if row.get("_task_code"):
        Paragraph(paragraphs[-1], document).add_run("任务题码：" + row["_task_code"]).font.hidden = True
    # Keep short questions with the answer area, allowing Word to split long ones.
    for p in paragraphs:
        Paragraph(p, document).paragraph_format.keep_with_next = True
    rows = blocks[-1].findall(qn("w:tr"))
    last = rows[-1] if rows else blocks[-1]
    for p in last.iter(qn("w:p")):
        fmt = Paragraph(p, document).paragraph_format
        fmt.keep_with_next = False
        fmt.space_after = Pt(10)


def _sheet_group(document, group, page, root):
    width = page.column_width * MM
    pos = 0
    while pos < len(group):
        number, row = group[pos]
        kind = row["kind"]
        if kind == "解答题":
            images = next((block["image_relationships"] for block in paper_blocks(row, root, editable=True)
                           if block.get("image_relationships")), {})
            box = _table(document, 1, [width * .55, width * .45] if images else [width])
            borders = word_element("tblBorders")
            for side in ("top", "right", "bottom", "left"):
                borders.append(word_element(side, val="single", sz=5))
            box._tbl.tblPr.append(borders)
            cell = box.cell(0, 0)
            label = f"{number}." + (f"（{row['score']:g}分）" if row["score"] else "")
            p = _text(cell.paragraphs[0], label, 11, bold=True, keep=False)
            _bookmark(p._p, number)
            p.paragraph_format.space_before = Pt(4)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.TOP
            height = max(92, row["space"] + 28)
            if images:
                path = str(_checked_image(next(iter(images.values())), root))
                image = Image.from_file(path)
                image_width = min(width * .38, 145 * row["settings"].get("scale", 100) / 100,
                                  min(150, height - 20) * image.px_width / image.px_height)
                p = box.cell(0, 1).paragraphs[0]
                p.alignment = 1
                p.add_run().add_picture(path, width=Pt(image_width))
            box.rows[0].height = Pt(height)
            if height > (page.height - page.top - page.bottom) * MM:
                props = box.rows[0]._tr.trPr
                props.remove(props.find(qn("w:cantSplit")))
            pos += 1
        else:
            choice = kind == "选择题"
            cols = max(1, int(width / (112 if choice else 170)))
            grid = _table(document, 1, [width / cols] * cols)
            for col in range(cols):
                if pos >= len(group) or group[pos][1]["kind"] != kind:
                    break
                n = group[pos][0]
                label = "□A  □B  □C  □D" if choice else "________________"
                p = _text(grid.cell(0, col).paragraphs[0], f"{n}.  {label}", 10, keep=False)
                _bookmark(p._p, n)
                pos += 1
            grid.rows[0].height = Pt(25 if choice else 36)
        spacer = _text(document.add_paragraph(), "", 3, keep=False)
        spacer.paragraph_format.line_spacing = Pt(6)
        _bookmark(spacer._p, number, end=True)


def word_document(draft, spec, questions, root, edition):
    document = Document()
    groups, rows = prepare_paper(draft, spec, questions)
    page = geometry(spec, edition)
    fonts = [value * .75 for value in spec["fonts"]]
    _header(document, draft, spec, page, edition, fonts, groups, sum(q["score"] for _, q in rows))
    if spec.get("page_identity"):
        document.paragraphs[-1].add_run(spec["page_identity"]).font.hidden = True
    _bookmark(document.paragraphs[-1]._p, 0, end=True)
    for index, (title, group) in enumerate(groups):
        if title:
            _heading(document, group_heading(index, title, group), page.column_width * MM, fonts[2],
                     edition == "student" and not spec.get("answer_key"))
        if edition == "sheet":
            _sheet_group(document, group, page, root)
        else:
            for numbers in choice_rows(group, spec):
                table = _table(document, 2, [page.column_width * MM / len(numbers)] * len(numbers), grid=True)
                for i, number in enumerate(numbers):
                    _text(table.cell(0, i).paragraphs[0], number, 9, center=True)
                table.rows[1].height = Mm(6)
            for number, row in group:
                _write_question(document, row, number, root, page, fonts, edition == "teacher")
    if spec.get("answer_key"):
        title = _text(document.add_paragraph(), "答案", fonts[0], bold=True, center=True, after=8)
        title.paragraph_format.page_break_before = True
        for index, (heading, group) in enumerate(groups):
            if heading:
                _text(document.add_paragraph(), f"{_section_index_label(index)}、{heading}答案", fonts[2], bold=True)
            for number, row in group:
                if row.get("_answer_key"):
                    write_content(document, row, number, root, page, fonts, answer=True)
    for index, node in enumerate(document.element.body.iter(qn("wp:docPr")), 1):
        node.set("id", str(index))
    return document


def compose_word(draft, spec, questions, root, edition):
    document = word_document(draft, spec, questions, root, edition)
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
