"""Keep imported paragraphs, editable OMML, tables and drawings inside a Word column."""

from __future__ import annotations

import io
import re
from functools import partial

from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from docx.text.paragraph import Paragraph
from PIL import Image, UnidentifiedImageError

from question_bank.document_pipeline.word_renderer import (
    SharedWordQuestionRenderer,
    WordStyleProfile,
    _build_borderless_layout_table,
    reflow_word_calculation,
)

from .paper_docx_exporter import _body_content_size
from .paper_pdf_exporter import _checked_image
from .print_figures import figure_size, option_grid
from .print_layout import MM, paper_blocks

_OPTION = re.compile(r"^\s*[A-HＡ-Ｈ][.．、)）]")


def word_element(tag, **attrs):
    node = OxmlElement("w:" + tag)
    for key, value in attrs.items():
        node.set(qn("w:" + key), str(value))
    return node


def _set_size(run, pt):
    props = run.find(qn("w:rPr"))
    if props is None:
        props = word_element("rPr")
        # Math run properties precede the Word formatting properties.
        run.insert(int(run.find(qn("m:rPr")) is not None), props)
    for tag in ("sz", "szCs"):
        size = props.find(qn("w:" + tag))
        if size is None:
            size = word_element(tag)
            props.append(size)
        size.set(qn("w:val"), str(round(pt * 2)))


def _inline(drawing):
    # The original document may have anchored a picture relative to an entire
    # page. Word must reflow it relative to our column, including in narrow cells.
    anchor = drawing.find(qn("wp:anchor"))
    if anchor is None:
        return
    inline = OxmlElement("wp:inline")
    for tag in ("wp:extent", "wp:effectExtent", "wp:docPr", "wp:cNvGraphicFramePr", "a:graphic"):
        element = anchor.find(qn(tag))
        if element is not None:
            inline.append(element)
    drawing.replace(anchor, inline)


def _size_picture(drawing, max_mm, height_mm, question=None, document=None):
    extent = drawing.find(".//" + qn("wp:extent"))
    if extent is None:
        return "center", 0
    width, height = (int(extent.get(dim)) / 36000 for dim in ("cx", "cy"))
    if min(width, height) <= 0:
        raise ValueError("题图尺寸无效")
    position = "beside"
    if question:
        ratio = width / height
        data = None
        blip = drawing.find(".//" + qn("a:blip"))
        crop = drawing.find(".//" + qn("a:srcRect"))
        if blip is not None and (crop is None or all(v == "0" for v in crop.attrib.values())):
            asset = document.part.related_parts.get(blip.get(qn("r:embed")))
            if asset is not None:
                data = io.BytesIO(asset.blob)
                try:
                    with Image.open(data) as source:
                        ratio = source.width / source.height
                except UnidentifiedImageError:
                    data = None  # Vector art retains the original Word proportions.
        position, width, height = figure_size(question, width, ratio, max_mm, height_mm, data)
    else:
        factor = min(1., max_mm / width, height_mm / height)
        width, height = width * factor, height * factor
    for node in [extent, *drawing.findall(".//" + qn("pic:pic") + "/" + qn("pic:spPr")
                                          + "/" + qn("a:xfrm") + "/" + qn("a:ext"))]:
        node.set("cx", str(round(width * 36000)))
        node.set("cy", str(round(height * 36000)))
    return position, width


def _fit_table(table, width):
    """Scale the original column ratios and merged cells, in twentieths of a point."""
    props = table.find(qn("w:tblPr"))
    if props is None:
        props = word_element("tblPr")
        table.insert(0, props)
    for tag in ("tblW", "tblInd", "tblpPr", "tblLayout"):
        for old in props.findall(qn("w:" + tag)):
            props.remove(old)
    props.append(word_element("tblW", w=width, type="dxa"))
    props.append(word_element("tblLayout", type="fixed"))
    cols = table.findall(qn("w:tblGrid") + "/" + qn("w:gridCol"))
    weights = [max(1, int(c.get(qn("w:w"), 1))) for c in cols]
    total = sum(weights)
    sizes = [round(width * w / total) for w in weights]
    for col, size in zip(cols, sizes):
        col.set(qn("w:w"), str(size))
    for row in table.findall(qn("w:tr")):
        cells = row.findall(qn("w:tc"))
        offset = 0
        for cell in cells:
            tc = cell.get_or_add_tcPr()
            span = tc.find(qn("w:gridSpan"))
            count = int(span.get(qn("w:val"))) if span is not None else 1
            cell_width = sum(sizes[offset:offset + count]) or width // len(cells)
            offset += count
            tcw = tc.get_or_add_tcW()
            tcw.set(qn("w:type"), "dxa")
            tcw.set(qn("w:w"), str(cell_width))
            usable = max(80, cell_width - 225)
            for nested in cell.findall(qn("w:tbl")):
                _fit_table(nested, usable)
            for p in cell.findall(qn("w:p")):
                pictures = list(p.iter(qn("w:drawing")))
                for drawing in pictures:
                    _size_picture(drawing, usable / (20 * MM * len(pictures)), 95)


def _text(p):
    return "".join(t.text or "" for t in p.iter(qn("w:t")))


def _position_figures(document, blocks, row, page, answer):
    height = (page.height - page.top - page.bottom) * .7
    available = page.column_width - 4  # 2 mm on each side, as in the PDF
    for block in blocks:
        for drawing in list(block.iter(qn("w:drawing"))):
            _inline(drawing)
        if block.tag == qn("w:tbl"):
            _fit_table(block, round(page.column_width * MM * 20))
            continue
        if block.tag != qn("w:p"):
            continue
        pictures = list(block.iter(qn("w:drawing")))
        for drawing in pictures:
            extent = drawing.find(".//" + qn("wp:extent"))
            # Preserve mathematical symbols and option illustrations in place.
            if (extent is None or _OPTION.match(_text(block)) or len(pictures) > 1
                    or (int(extent.get("cy")) < 8 * 36000 and _text(block).strip())):
                _size_picture(drawing, available / len(pictures), height)
                continue
            picture = word_element("p")
            picture.append(word_element("pPr"))
            run = word_element("r")
            picture.append(run)
            run.append(drawing)
            has_text = bool(_text(block).strip()) or block.find(".//" + qn("m:oMath")) is not None
            previous = block if has_text else block.getprevious()
            can_pair = (previous is not None and previous.tag == qn("w:p")
                        and (has_text or previous in blocks) and not _OPTION.match(_text(previous))
                        and not list(previous.iter(qn("w:drawing"))) and len(_text(previous)) < 350)
            if answer:
                position, width = _size_picture(drawing, available * .45 if can_pair else available, height)
            else:
                position, width = _size_picture(drawing, available, page.tile_height, row, document)
            picture[0].append(word_element("jc", val="center" if position == "beside" else position))
            if can_pair and position == "beside":
                total = round(page.column_width * MM * 20)
                right = round((width + 2) * MM * 20)
                # Both cells remain editable and move together on a page break.
                parent = previous.getparent()
                index = parent.index(previous)
                table = _build_borderless_layout_table(columns=((previous,), (picture,)),
                                                       widths=(total - right, right))
                parent.insert(index, table)
            else:
                block.addnext(picture)
            if not has_text:
                block.getparent().remove(block)


def _format_paragraph(p, document, fonts, answer, prefix, compact):
    props = p.get_or_add_pPr()
    for tag in ("pageBreakBefore", "sectPr", "numPr", "contextualSpacing"):
        for child in props.findall(qn("w:" + tag)):
            props.remove(child)
    paragraph = Paragraph(p, document)
    fmt = paragraph.paragraph_format
    fmt.space_before = Pt(3 if answer or compact else 4)
    fmt.space_after = Pt(3 if compact else 4)
    fmt.keep_together = True
    fmt.line_spacing = 1.12 if compact else 1.25
    if not _text(p).strip() and p.find(".//" + qn("w:drawing")) is not None:
        # Word's multiple spacing also multiplies the height of a large image.
        fmt.line_spacing = 1
    if p.getparent().tag == qn("w:body"):
        if not fmt.left_indent:
            fmt.left_indent = Mm(2)
        fmt.right_indent = Mm(2)
    if answer:
        props.append(word_element("shd", fill="F2F2F2", val="clear"))
    size = fonts[5] if answer else fonts[4] if _OPTION.match(_text(p)) else fonts[3]
    for tag in ("w:r", "m:r"):
        for run in p.iter(qn(tag)):
            _set_size(run, size)
    if _text(p).startswith(prefix) and paragraph.runs:
        paragraph.runs[0].bold = True


def write_content(document, row, number, root, page, fonts, *, answer=False):
    blocks = paper_blocks(row, root, answer=answer, editable=True)
    grid = None
    if not answer:
        blocks, grid = option_grid(blocks, root, row, page.column_width - 4, page.tile_height, fonts[4])
    style = WordStyleProfile(body_size_pt=fonts[5 if answer else 3],
                             content_width_dxa=round(page.column_width * MM * 20))
    renderer = SharedWordQuestionRenderer(style=style, asset_resolver=partial(_checked_image, data_root=root))
    label = row.get("_display_number", number)
    prefix = "【答案与解析】" if answer and not row.get("_answer_key") else f"{label}. "
    if not answer and row["show_score"]:
        prefix += f"（{row['score']:g}分）"
    start = _body_content_size(document)
    rendered = renderer.add_rich_blocks(document, blocks, inline_prefix=prefix, align_standalone_images_right=False)
    if not rendered.appended:
        raise ValueError("无法还原题目正文或配图")
    body = document.element.body
    if not answer:
        reflow_word_calculation(body[start:_body_content_size(document)], stem=row["question_text"],
                                inline_prefix=prefix, style=style)
    elif row.get("knowledge"):
        document.add_paragraph("【知识点】" + row["knowledge"])
    _position_figures(document, body[start:_body_content_size(document)], row, page, answer)
    content = body[start:_body_content_size(document)]
    compact = not answer and len(content) >= 8 and any(
        int(e.get("cx", 0)) >= 95 * 36000 for block in content for e in block.iter(qn("wp:extent")))
    for block in content:
        for p in block.iter(qn("w:p")):
            _format_paragraph(p, document, fonts, answer, prefix, compact)
    return grid
