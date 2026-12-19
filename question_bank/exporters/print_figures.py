"""Physical picture layout shared by the basket's editable Word and PDF exports."""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

from docx.oxml import parse_xml
from docx.oxml.ns import qn
from PIL import Image, UnidentifiedImageError

from question_bank.document_pipeline.word_renderer import asks_to_plot

from .figure_sizing import question_figure_scale
from .paper_pdf_exporter import _checked_image


@dataclass(frozen=True)
class OptionGrid:
    columns: int
    label_mm: float
    labels: list[str]
    # Stored asset reference and final dimensions in millimetres, in A-D order.
    pictures: list[tuple[str, float, float]]


def _remember(row, kind, width, height, scale, limit):
    if "_print_figures" in row:
        row["_print_figures"].append(dict(kind=kind, width_mm=width, height_mm=height,
                                           scale=scale, max_scale=limit))


def _separate_panels(asset):
    """Look for a broad internal gutter, with substantial drawing on both sides."""
    if asset is None:
        return False
    try:
        with Image.open(asset) as source:
            source.thumbnail((320, 320))
            gray = source.convert("L")
            if "A" in source.getbands():
                white = Image.new("L", source.size, 255)
                white.paste(gray, mask=source.getchannel("A"))
                gray = white
            ink = gray.point(lambda v: 255 if v < 212 else 0)
    except UnidentifiedImageError:
        return False
    for axis in ink.getprojection():
        pattern = bytes(axis).strip(b"\0")
        if len(pattern) < 60:
            continue
        for gap in re.finditer(b"\x00{5,}", pattern):
            if gap.end() - gap.start() >= len(pattern) * .025 and min(
                sum(pattern[:gap.start()]), sum(pattern[gap.end():])
            ) >= len(pattern) * .16:
                return True
    return False


def _large_diagram(stem, width, ratio, asset):
    # A full-width drawing can itself contain a row or two rows of diagrams.
    # Captions alone aren't enough: small figures in a series are often separate files.
    panels = set(re.findall(r"图\s*[（(]?([一二三四五六①-⑩\d])", stem))
    parts = set(re.findall(r"[（(]\s*([1-9])\s*[）)]", stem))
    plot = asks_to_plot(stem) or re.search(r"方格纸|网格中|坐标系中.{0,8}[画作描]", stem)
    return (width >= 95 and (len(panels) >= 2 or ratio >= 2.4 or plot)
            or width >= 115 and (ratio >= 1.55 or len(parts) >= 2)
            or width >= 85 and ratio >= .85 and _separate_panels(asset))


def figure_size(row, width, ratio, available, height, asset):
    """Return effective alignment and size. The drag scale is relative to automatic size."""
    settings = row["settings"]
    align = settings.get("position", "auto")
    large = _large_diagram(str(row.get("question_text") or ""), width, ratio, asset)
    if "[[IMAGE:question_bank/extracted_images/ai_figures/" in str(row.get("question_text") or ""):
        # The math renderer lays out ticks and point labels against a 400-unit canvas.
        # Keep them readable on paper, while respecting the same placement and drag limits.
        base = min(72, available * .9, 85 * ratio)
    elif large:
        base = min(width, available * .9, 85 * ratio)
    else:
        base = width * question_figure_scale(width, width / ratio, available, row)
    cap = min(available, height * .7 * ratio)
    if align == "beside":
        cap = min(cap, available * .45)
    base = min(base, cap)
    limit = min(160, math.ceil(100 * cap / base))
    scale = min(settings.get("scale", 100), limit)
    width = min(cap, base * scale / 100)
    if align == "auto":
        align = "center" if large or width > available * .45 else "beside"
    _remember(row, "figure", width, width / ratio, scale, limit)
    return align, width, width / ratio


def _option_tail(blocks, root):
    """Only replace an exact A. picture B. picture C. picture D. picture suffix.
    Accept split labels, several options per paragraph and table cells. Fall back
    intact for text, embedded formulas, cropped drawings or missing labels.
    """
    pieces = []
    originals = []
    for index in range(len(blocks) - 1, 0, -1):
        block = blocks[index]
        if not block.get("xml"):
            return None
        element = parse_xml(block["xml"])
        relationships = block.get("image_relationships") or {}
        tokens = []
        pictures = []
        for node in element.iter():
            if node.tag == qn("w:t"):
                tokens.append(node.text or "")
            elif node.tag in (qn("m:oMath"), qn("w:pict"), qn("w:object"), qn("w:sym"), qn("w:fldChar")):
                return None
            elif node.tag == qn("w:drawing"):
                blips = list(node.iter(qn("a:blip")))
                extent = node.find(".//" + qn("wp:extent"))
                crop = node.find(".//" + qn("a:srcRect"))
                if len(blips) != 1 or extent is None or (crop is not None and any(v != "0" for v in crop.attrib.values())):
                    return None
                transform = node.find(".//" + qn("a:xfrm"))
                if transform is not None and any(transform.get(k) not in (None, "0", "false")
                                                 for k in ("rot", "flipH", "flipV")):
                    return None
                asset = relationships.get(blips[0].get(qn("r:embed")))
                width = int(extent.get("cx", 0)) / 36000
                if not asset or width <= 0:
                    return None
                pictures.append((asset, width))
                tokens.append("@")
        raw = re.sub(r"\s", "", "".join(tokens))
        text = unicodedata.normalize("NFKC", raw)
        originals.insert(0, raw)
        if re.search(r"[^A-D.、)@]", text):
            return None
        pieces.insert(0, (text, pictures))
        if text.startswith("A"):
            break
    if not re.fullmatch("".join(c + r"[.、)]?@" for c in "ABCD"), "".join(t for t, _ in pieces)):
        return None
    drawings = [pair for _, group in pieces for pair in group]
    if len(drawings) != 4:
        return None
    options = []
    for asset, width in drawings:
        try:
            with Image.open(_checked_image(asset, root)) as image:
                if image.format not in {"PNG", "JPEG"}:
                    return None
                ratio = image.width / image.height
        except UnidentifiedImageError:
            return None
        # A common footprint keeps axes and geometric figures aligned. Long
        # scales and number lines need more horizontal room for their labels.
        options.append((asset, min(width, 29 * ratio, 60 if ratio >= 2.4 else 32), ratio))
    # Native review files are verified against the exact frozen question text,
    # including punctuation (Ａ．, A、, A. …).
    labels = "".join(originals).split("@")[:-1]
    return blocks[:-len(pieces)], options, labels


def option_grid(blocks, root, row, available, height, font_pt):
    if row["kind"] != "选择题":
        return blocks, None
    match = _option_tail(blocks, root)
    if match is None:
        return blocks, None
    stem, options, labels = match
    settings = row["settings"]
    label = max(8, font_pt * .71 + 1 if any(not text.isascii() for text in labels) else font_pt * .44 + 2)
    gap = label + 3
    widest = max(w for _, w, _ in options)
    tallest = max(w / ratio for _, w, ratio in options)
    fixed = settings.get("option_columns", 0)
    # A fixed column count defines the 100% footprint too. A user can always
    # shrink the result, even on the narrowest two-column sheet.
    def room(cols):
        return min((available / cols - gap) / widest, height * .7 / (4 / cols) / tallest)

    base = min(1., room(fixed or 1))
    limit = min(160, math.ceil(100 * room(fixed or 1) / base))
    scale = min(settings.get("option_scale", 100), limit)
    factor = base * scale / 100
    columns = fixed or next((c for c in (4, 2) if room(c) >= factor), 1)
    factor = min(factor, room(columns))
    pictures = [(asset, w * factor, w * factor / r) for asset, w, r in options]
    for _, width, h in pictures:
        _remember(row, "options", width, h, scale, limit)
    return stem, OptionGrid(columns, label, labels, pictures)


def figure_regions(page, regions, expected):
    """Match only planned question art to the actual printed image rectangles.

    Use the picture's upper edge and centre to locate its question, and
    check both physical dimensions before enabling a resize handle.
    """
    result = []
    if not any(expected.get(region["id"]) for region in regions):
        return result
    for image in page.get_image_info():
        left, top, right, bottom = image["bbox"]
        w, h = (right - left) * 25.4 / 72, (bottom - top) * 25.4 / 72
        x, y = 100 * left / page.rect.width, 100 * top / page.rect.height
        width, height = 100 * (right - left) / page.rect.width, 100 * (bottom - top) / page.rect.height
        for region in regions:
            qid = region["id"]
            if not (region["x"] <= x + width / 2 <= region["x"] + region["width"]
                    and y + height / 2 >= region["y"] - .25
                    and y <= region["y"] + region["height"] + .25):
                continue
            match = next((f for f in expected.get(qid, ())
                          if abs(f["width_mm"] - w) < .6 and abs(f["height_mm"] - h) < .6), None)
            if match:
                expected[qid].remove(match)
                result.append(dict(id=qid, x=x, y=y, width=width, height=height, **match))
                break
    return result
