"""Read ordered question paragraphs inside the cropper's confirmed PDF regions."""
from __future__ import annotations

import io
import re
from hashlib import sha256
import unicodedata
from statistics import median

import fitz

from backend.document_parsing.pdf_document import open_pdf


PDF_CAPTION = re.compile(r"备用图(?:\s*\d+)?|第\s*\d+\s*题图(?:\s*\d+)?|图\s*\d+(?:[-－]\d+)?")
_ORIGINAL_PNG_ENCODER = "Original PDF material encoder"


def pdf_caption_boxes(page):
    """Locate standalone figure captions, including multiple labels on one line."""
    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            chars = [char for span in line["spans"] for char in span["chars"]]
            text = "".join(char["c"] for char in chars)
            if PDF_CAPTION.sub("", text).strip():
                continue
            for match in PDF_CAPTION.finditer(text):
                boxes = [fitz.Rect(char["bbox"]) * page.rotation_matrix
                         for char in chars[match.start():match.end()] if char["c"].strip()]
                yield re.sub(r"\s+", "", match[0]), _union(boxes)


def without_external_caption(clip, caption_boxes):
    """Keep an outside caption as text when only its top enters the figure crop."""
    bottom = min((box.y0 for box in caption_boxes
                  if clip.x0 <= _center(box).x <= clip.x1
                  and clip.y0 + clip.height * .84 < box.y0 < clip.y1), default=clip.y1)
    return fitz.Rect(clip.x0, clip.y0, clip.x1, bottom)


def add_scan_lines(path, layout):
    """Keep the physical text lines. A paragraph OCR box can span several numbered answers."""
    from question_bank.document_pipeline.adapters import MineruOcrAdapter
    reader = MineruOcrAdapter()
    with fitz.open(path) as document:
        for index, page in enumerate(document):
            if page.get_text().strip() or not page.get_image_info():
                continue
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
            lines = []
            for line in reader.recognize(pix.tobytes("png"), page_number=index+1):
                xs, ys = zip(*line.polygon)
                lines.append({"kind": "scan_line", "bbox": (min(xs), min(ys), max(xs), max(ys)),
                              "text": line.text, "confidence": line.confidence})
            if lines:
                layout.setdefault("pages", {})[index] = lines
                layout.setdefault("material_pages", {}).setdefault(index, []).extend(lines)


def _center(box):
    return (box.tl + box.br) / 2


def _padded(box, x, y):
    return fitz.Rect(box.x0 - x, box.y0 - y, box.x1 + x, box.y1 + y)


def _union(boxes):
    box = fitz.Rect(boxes[0])
    for other in boxes[1:]:
        box |= other
    return box


def _grayscale_samples(samples: memoryview) -> bytearray | None:
    """Keep one channel only when every rendered RGB pixel has equal channels."""
    gray = bytearray()
    block_size = 3 * 16 * 1024
    for offset in range(0, len(samples), block_size):
        pixels = bytes(samples[offset:offset + block_size])
        red = pixels[::3]
        if red != pixels[1::3] or red != pixels[2::3]:
            return None
        gray.extend(red)
    return gray


def _uniform_light(pixmap: fitz.Pixmap) -> bool:
    """Match the blank-crop rule without building the full color histogram."""
    samples = pixmap.samples_mv
    if not samples:
        return True
    color = bytes(samples[:pixmap.n])
    if min(color) <= 245:
        return False
    pattern = color * min(4096, pixmap.width * pixmap.height)
    for offset in range(0, len(samples), len(pattern)):
        block = bytes(samples[offset:offset + len(pattern)])
        if block != pattern[:len(block)]:
            return False
    return True


def _png_bytes(image, *, dpi=None):
    from PIL import Image, PngImagePlugin

    info = None
    if image.mode == "L":
        info = PngImagePlugin.PngInfo()
        info.add_text(_ORIGINAL_PNG_ENCODER, "PyMuPDF" if dpi is not None else "Pillow")
        colors = image.getcolors(2)
        if colors and all(level in (0, 255) for _, level in colors):
            image = image.convert("1", dither=Image.Dither.NONE)
    data = io.BytesIO()
    image.save(data, format="PNG", dpi=dpi, pnginfo=info)
    return data.getvalue()


def _material_png(pixmap: fitz.Pixmap) -> bytes:
    from PIL import Image

    gray = _grayscale_samples(pixmap.samples_mv)
    if gray is None:
        return pixmap.tobytes("png")
    with Image.frombuffer("L", (pixmap.width, pixmap.height), gray, "raw", "L", 0, 1) as image:
        return _png_bytes(image, dpi=(pixmap.xres, pixmap.yres))


def legacy_material_png_digest(content: bytes) -> str | None:
    """Recover the historical RGB PNG digest used by companion-paper deduplication."""
    if not content.startswith(b"\x89PNG\r\n\x1a\n") or _ORIGINAL_PNG_ENCODER.encode() + b"\0" not in content:
        return None
    from PIL import Image

    with Image.open(io.BytesIO(content)) as image:
        encoder = image.info.get(_ORIGINAL_PNG_ENCODER)
        if image.mode not in {"1", "L"} or encoder not in {"Pillow", "PyMuPDF"}:
            return None
        with image.convert("RGB") as rgb:
            if encoder == "Pillow":
                return sha256(_png_bytes(rgb)).hexdigest()
            if not (dpi := image.info.get("dpi")):
                return None
            pixmap = fitz.Pixmap(fitz.csRGB, rgb.width, rgb.height, rgb.tobytes(), False)
            pixmap.set_dpi(round(dpi[0]), round(dpi[1]))
            return sha256(pixmap.tobytes("png")).hexdigest()


def _scan_paragraphs(page, region, records, store_image):
    """Preserve the original ink between corroborated prose lines, including unlabeled math and blanks."""
    from PIL import Image
    scale = 2
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=region, alpha=False)
    origin_x, origin_y = pix.x, pix.y
    size = (pix.width, pix.height)
    gray = _grayscale_samples(pix.samples_mv)
    if gray is None:
        image = Image.frombytes("RGB", size, pix.samples_mv)
    else:
        image = Image.frombuffer("L", size, gray, "raw", "L", 0, 1)
    del pix
    mask = (image if image.mode == "L" else image.convert("L")).point(lambda v: 255 if v < 230 else 0)
    prose = []
    def normalized(text):
        return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))

    readings = [(_record_box(page, r), normalized(r["text"])) for r in records
                if r["kind"] in {"text", "title"}]
    for record in records:
        if record["kind"] != "scan_line" or record["confidence"] < .97:
            continue
        text = record["text"].strip()
        # Symbols, Latin letters, quantities and formulas have no independent text layer.
        if not re.fullmatch(r"(?:\d+[.．、]\s*)?(?:[（(]\d+分[)）]\s*)?[\u4e00-\u9fff，。、：；！？「」“”【】（）\s]{2,}", text):
            continue
        box = _record_box(page, record)
        if not region.contains(box) or not any(box.intersects(other) and normalized(text) in words
                                               for other, words in readings):
            continue
        left, top, right, bottom = (_padded(box, 2, 1.5) * fitz.Matrix(scale,scale)).irect
        top, bottom = max(0,top-origin_y), min(image.height,bottom-origin_y)
        # A diagram, underline or formula beside the line belongs to the same strip.
        ink = mask.crop((0,top,image.width,bottom)).getbbox()
        if ink and ink[0] >= left-origin_x and ink[2] <= right-origin_x:
            if not (top and mask.crop((0,top-1,image.width,top)).getbbox()
                    or bottom < image.height and mask.crop((0,bottom,image.width,bottom+1)).getbbox()):
                prose.append((top,bottom,text))
    result = []
    def append_pixels(top, bottom):
        if top >= bottom:
            return
        ink = mask.crop((0,top,image.width,bottom)).getbbox()
        if ink:
            left,y0,right,y1 = ink
            clip = (max(0,left-2),max(top,top+y0-2),min(image.width,right+2),min(bottom,top+y1+2))
            with image.crop(clip) as crop:
                result.append({"text": f"[[IMAGE:{store_image(_png_bytes(crop))}]]"})
    end = 0
    for top,bottom,text in sorted(prose):
        if top < end:
            continue
        append_pixels(end, top)
        result.append({"text": text})
        end = bottom
    append_pixels(end, image.height)
    return result


def _record_box(page, record):
    x0,y0,x1,y1 = record["bbox"]
    return fitz.Rect(x0*page.rect.width,y0*page.rect.height,x1*page.rect.width,y1*page.rect.height)


def _table_cells(page, region, recognized):
    """Locate each numbered answer in the printed grid or an aligned borderless table."""
    for table in page.find_tables(clip=region).tables:
        for header, answers in zip(table.rows, table.rows[1:]):
            def label(cell):
                return page.get_textbox(fitz.Rect(cell)).strip() if cell else ""
            if label(header.cells[0]) != "题号" or label(answers.cells[0]) != "答案":
                continue
            cells = {}
            for heading, answer in zip(header.cells[1:], answers.cells[1:]):
                number = label(heading)
                if number.isdecimal() and answer:
                    cells[int(number)] = (_padded(fitz.Rect(answer), -.75, -.75), None)
            if cells:
                return cells
    words = page.get_text("words", clip=region)
    scanned = not words
    if scanned:
        words = [(*box, r["text"].strip()) for r in recognized if r["kind"] == "scan_line"
                 and r["confidence"] >= .88 and region.contains(box := _record_box(page,r))]
    headers = [fitz.Rect(*w[:4]) for w in words if w[4].strip() == "题号"]
    answers = [fitz.Rect(*w[:4]) for w in words if w[4].strip() == "答案"]
    if len(headers) != 1 or len(answers) != 1 or answers[0].y0 <= headers[0].y0:
        return {}
    header = headers[0]
    columns = sorted(((_center(fitz.Rect(*w[:4])).x, w[4].strip()) for w in words
                      if w[4].strip().isdigit() and header.y0 <= (w[1]+w[3])/2 <= header.y1))
    cells = {}
    if len({int(n) for _,n in columns}) != len(columns):
        return {}
    table_values = {}
    letter_sizes = []
    if scanned:
        from PIL import Image

        def ink_size(box):
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=box, colorspace=fitz.csGRAY)
            ink = Image.frombytes("L", (pix.width, pix.height), pix.samples).point(lambda v: 255 if v < 180 else 0).getbbox()
            return (ink[2]-ink[0], ink[3]-ink[1]) if ink else (0, 0)

        for word in words:
            if (re.fullmatch("[A-Ha-h]", word[4]) and answers[0].y0 <= (word[1]+word[3])/2 <= answers[0].y1):
                width, height = ink_size(fitz.Rect(*word[:4]))
                if width and height:
                    letter_sizes.append((width, height))
        for record in recognized:
            if record["kind"] != "table" or _center(_record_box(page, record)) not in region:
                continue
            rows = [[v.strip() for v in line.strip("|").split("|")] for line in record["text"].splitlines()]
            for k,row in enumerate(rows):
                if row[:1] == ["题号"]:
                    for values in rows[k+1:]:
                        if values[:1] == ["答案"] and len(row) == len(values):
                            table_values.update({int(n): v for n,v in zip(row[1:],values[1:]) if n.isdecimal()})
                            break
    for i, (x, value) in enumerate(columns):
        previous = columns[i-1][0] if i else _center(header).x
        following = columns[i+1][0] if i+1 < len(columns) else x + x - previous
        # Exclude the table rules on column edges. Keep the full height of the answer row.
        cell = fitz.Rect((previous+x)/2+1, (header.y1+answers[0].y0)/2+.5,
                         (x+following)/2-1, region.y1) & region
        answer_text = None
        if scanned:
            hits = [(fitz.Rect(*w[:4]),w[4]) for w in words if cell.contains(fitz.Rect(*w[:4]))
                    and answers[0].y0 <= (w[1]+w[3])/2 <= answers[0].y1]
            if len(hits) != 1 or not hits[0][1] or abs(_center(hits[0][0]).x-x) > cell.width*.32:
                continue
            glyph,reading = hits[0]
            if int(value) in table_values and table_values[int(value)] != reading:
                continue
            # A missing or covered cell must not inherit a neighbouring answer.
            width, height = ink_size(glyph)
            if not width or not height:
                continue
            if re.fullmatch("[A-Ha-h]", reading) and len(letter_sizes) >= 3:
                # Both OCR readings can still guess the same letter from half a glyph.
                if width < .66 * median(w for w, _ in letter_sizes) or height < .66 * median(h for _, h in letter_sizes):
                    continue
            if re.fullmatch("[A-Ha-h]",reading) and table_values.get(int(value)) == reading:
                answer_text = reading.upper()
            else:
                cell = _padded(glyph, 1.5, 1.5) & cell
        cells[int(value)] = cell, answer_text
    return cells


def _page_items(page):
    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
    chars = []
    for block in page.get_text("rawdict", flags=flags)["blocks"]:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                symbol_font = re.search(r"relation|symbol|mtextra|cmsy|cmex|wingdings", span["font"], re.I)
                for char in span["chars"]:
                    value = char["c"]
                    if symbol_font and value.isascii() and value.isalnum():
                        value = "\ufffd"   # Legacy symbol fonts use a Latin code for a mathematical glyph.
                    chars.append((fitz.Rect(char["bbox"]), value, char["origin"][1],
                                  span["size"], span["flags"] & 1))
    graphics = []
    for path in page.get_drawings():
        if all(color is None or min(color) > .97 for color in (path["color"], path["fill"])):
            continue
        rect = fitz.Rect(path["rect"])
        # A PDF line has a zero-height/width mathematical bbox even though it paints ink.
        pad = max(.3, (path["width"] or 0) / 2)
        items = path["items"]
        lines = [item for item in items if item[0] == "l"]
        kind = "graphic"
        if path["type"] == "s" and len(items) == 1 and items[0][0] == "re":
            kind = "frame"
        if path["type"] == "s" and len(lines) == len(items) and any(
                a[2] != b[1] for a, b in zip(lines, lines[1:])):
            # Printer registration marks and disjoint table rules can share one PDF path.
            for _, start, end in lines:
                graphics.append((_padded(fitz.Rect(start, end).normalize(), pad, pad), "graphic"))
            continue
        if len(items) == len(lines) == 1 and rect.height < .2:
            kind = "bar"
        elif len(items) == len(lines) and len(lines) >= 3:
            start, end = lines[-1][1:]
            if (abs(start.y-end.y) < .6 and end.x-start.x > 2
                    and abs(start.y-rect.y0) < 1 and lines[0][1].x < start.x
                    and any(p[2].y >= rect.y1-.5 for p in lines[:-1])):
                kind = "root"
        graphics.append((_padded(rect, pad, pad), kind))
    graphics.extend((fitz.Rect(info["bbox"]), "picture") for info in page.get_image_info())
    return chars, graphics


def _line_text(items):
    result = []
    right = None
    for box, value, _, size, _ in sorted(items, key=lambda item: item[0].x0):
        if right is not None and box.x0-right > max(2, size*.32):
            result.append(" ")
        result.append(value)
        right = box.x1
    return "".join(result).strip()


def _text_rows(items):
    rows = []
    for item in sorted(items, key=lambda v: (v[2], v[0].x0)):
        if not rows or item[2] - rows[-1][0][2] > max(2, item[3]*.25):
            rows.append([])
        rows[-1].append(item)
    return rows


def _formula_neighbor_rows(box, rows, size):
    """An adjacent value, operator or score can locate a formula independently of its subscripts."""
    matches = []
    for row in rows:
        axis = row[0][2] - size*.3
        if not box.y0-size*.1 <= axis <= box.y1+size*.1:
            continue
        visible = [item for item in row if item[1].strip()]
        left = [item for item in visible if item[0].x1 <= box.x0+1]
        right = [item for item in visible if item[0].x0 >= box.x1-1]
        for side, before in ((left, True), (right, False)):
            if not side:
                continue
            text = _line_text(side)
            gap = (box.x0-max(i[0].x1 for i in side) if before else min(i[0].x0 for i in side)-box.x1)
            # Teachers may tab the points to the opposite margin. Other operands
            # must actually adjoin the graphic, rather than belong to another column.
            score_only = re.fullmatch(r"[.．…⋯·\s]*(?:[（(]\s*)?\d+(?:[.．]\d+)?\s*分[）)]?", text)
            if not score_only and gap > 2.5*size:
                continue
            edge = (re.search(r"[=＝+＋−×÷<>≤≥≈]\s*$", text) if before
                    else re.match(r"[=＝+＋−×÷<>≤≥≈]", text))
            values = re.sub(r"[.．…⋯·\s]*\d+(?:[.．]\d+)?\s*分\s*$", "", text).strip(" 。.，,")
            numeric = re.fullmatch(r"(?:\$[^$]+\$|[+\-−]?\d[\d./／]*)", values)
            if edge or numeric or score_only:
                matches.append(row)
                break
    return matches


def _simple_formula(box, kind, chars):
    """Decode only an unambiguous single-line radicand or stacked pair of atoms."""
    if kind not in {"root", "bar"}:
        return None
    band = _padded(box, 0, 14 if kind == "bar" else 2)
    selected = [c for c in chars if _center(c[0]) in band and c[1].strip()]
    if not selected:
        return None
    if kind == "root":
        groups = [selected]
    else:
        mid = _center(box).y
        groups = [[c for c in selected if _center(c[0]).y < mid],
                  [c for c in selected if _center(c[0]).y >= mid]]
    if any(not g or max(c[2] for c in g)-min(c[2] for c in g) > 2 for g in groups):
        return None
    atoms = [_line_text(g) for g in groups]
    if not all(re.fullmatch(r"[-−+]?(?:[0-9]+(?:\.[0-9]+)?|[a-zA-Z])", a) for a in atoms):
        return None
    if any(c[0].x0 < box.x0-1.5 or c[0].x1 > box.x1+1.5 for c in selected):
        return None
    text = r"$\sqrt{"+atoms[0]+"}$" if kind == "root" else r"$\frac{"+atoms[0]+"}{"+atoms[1]+"}$"
    rect = _union([box, *(c[0] for c in selected)])
    return selected, (rect, text, box.y1 if kind == "root" else _center(box).y+3,
                      max(c[3] for c in selected), False)


def _only_fraction_rule(page, clip, rule):
    """A residual ink strip can consist solely of the rule already transcribed in a fraction."""
    if not clip.intersects(rule) or clip.height > max(4, 3*rule.height):
        return False
    from PIL import Image
    pix = page.get_pixmap(matrix=fitz.Matrix(3, 3), clip=_padded(clip, .7, .7), colorspace=fitz.csGRAY, alpha=False)
    mask = Image.frombytes("L", (pix.width, pix.height), pix.samples).point(lambda v: 255 if v < 245 else 0)
    ink = mask.getbbox()
    if not ink:
        return False
    x0, y0, x1, y1 = ink
    painted = fitz.Rect(x0+pix.x, y0+pix.y, x1+pix.x, y1+pix.y) / 3
    return _padded(rule, .5, .5).contains(painted)


def _literal_chars(text):
    text = re.sub(r"\\(?:times|cdot)", "×", text).replace(r"\pm", "±")
    text = re.sub(r"\\(?:geq|ge)(?![a-zA-Z])", "≥", text)
    text = re.sub(r"\\(?:leq|le)(?![a-zA-Z])", "≤", text)
    text = re.sub(r"\\(?:neq|ne)(?![a-zA-Z])", "≠", text)
    text = unicodedata.normalize("NFKC", re.sub(r"\\[A-Za-z]+", "", text)).replace("−", "-")
    text = text.replace(">=", "≥").replace("<=", "≤")
    return "".join(re.findall(r"[\u4e00-\u9fffA-Za-z0-9+=±×<>≤≥≠\-]", text))


def _math_clips(page, box, chars, blanks, graphics):
    """Use visible line breaks and prose boundaries to keep a whole ambiguous expression together."""
    from itertools import groupby
    from PIL import Image
    scale = 2
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=box, colorspace=fitz.csGRAY, alpha=False)
    ink = Image.frombytes("L", (pix.width, pix.height), pix.samples).point(lambda v: 255 if v < 220 else 0)
    size = median([c[3] for c in chars if c[1].strip()] or [11])
    for occupied, scanlines in groupby(enumerate(ink.getprojection()[1]), key=lambda pair: bool(pair[1])):
        if not occupied:
            continue
        lines = [n for n, _ in scanlines]
        top, bottom = lines[0], lines[-1]+1
        row = [c for c in chars if top-2 <= _center(c[0]).y*scale-pix.y <= bottom+2]
        separators = [c[0] for c in row if c[3] >= size*.84 and
            re.fullmatch(r"[\u4e00-\u9fff，。；：、]", c[1])]
        separators.extend(r for r in blanks if top-size <= r.y0*scale-pix.y <= bottom+size)
        separators.sort(key=lambda r:r.x0)
        left = 0
        for right, following in [*((round(b.x0*scale)-pix.x, round(b.x1*scale)-pix.x) for b in separators),
                                 (ink.width, ink.width)]:
            if right-left > size*scale:
                area = ink.crop((left, top, right, bottom)).getbbox()
                if area:
                    x0, y0, x1, y1 = area
                    rect = fitz.Rect((pix.x+left+x0)/scale, (pix.y+top+y0)/scale,
                                     (pix.x+left+x1)/scale, (pix.y+top+y1)/scale)
                    group = [c for c in row if c[1].strip() and rect.x0-1 <= _center(c[0]).x <= rect.x1+1]
                    values = "".join(c[1] for c in group)
                    levels = [c[2] for c in group]
                    if ("\ufffd" in values or (levels and max(levels)-min(levels) > 2.5)
                            or any(r.intersects(rect) for r,_ in graphics)):
                        yield _padded(rect, .5, .5) & box
            left = max(left, following)


def _split_multiline_expression(box, chars, size):
    """Detect a detached left delimiter between an equals sign and two aligned branches."""
    if box.height < 1.7*size or box.width > size or box.width > .38*box.height:
        return False
    middle = _center(box).y
    if not any(value in {"=", "＝"} and 0 <= box.x0-r.x1 <= size
               and abs(_center(r).y-middle) < .5*size for r, value, *_ in chars):
        return False
    starts = [_center(r).y for r, value, *_ in chars
              if value.strip() and not re.search(r"[\u4e00-\u9fff]", value)
              and box.x1-.25*size <= r.x0 <= box.x1+.8*size
              and box.y0-.2*size <= _center(r).y <= box.y1+.2*size]
    return bool(starts and min(starts) < middle-.32*size and max(starts) > middle+.32*size)


def _read_piecewise(box, chars, graphics, region, size):
    """Recover aligned branches only when the source gives each branch its own complete condition."""
    eq = next(c for c in chars if c[1] in {"=", "＝"} and 0 <= box.x0-c[0].x1 <= size
              and abs(_center(c[0]).y-_center(box).y) < .5*size)
    right = min((c[0].x0 for c in chars if c[1].strip() and c[0].x0 >= box.x1
                 and abs(c[2]-eq[2]) < size*.22), default=region.x1)
    branch_chars = [c for c in chars if c[1].strip() and c[0].x0 >= box.x1-size*.25
                    and c[0].x1 <= right+1 and box.y0 <= c[2] <= box.y1+1]
    rows = []
    for c in sorted(branch_chars, key=lambda item: item[2]):
        if not rows or c[2]-rows[-1][0][2] > size*.22:
            rows.append([])
        rows[-1].append(c)
    if len(rows) < 2:
        return None
    branches = []
    for row in rows:
        row.sort(key=lambda item: item[0].x0)
        if abs(row[0][0].x0-box.x1) > size or any(
                b[0].x0-a[0].x1 > 2*size for a,b in zip(row, row[1:])):
            return None
        value = unicodedata.normalize("NFKC", "".join(c[1] for c in row)).replace("−", "-")
        value = value.replace(">=", "≥").replace("<=", "≤")
        match = re.fullmatch(r"(.+?)(\([^()]+(?:<=|>=|[<>=≤≥≠])[^()]+\))", value)
        if not match or "\ufffd" in value:
            return None
        branches.append(match[1] + " & " + match[2])
    clip = _padded(_union([box, *(c[0] for row in rows for c in row)]), .35, .35) & region
    # Drawn symbols and stacked glyphs in a branch require its exact original pixels.
    cells = {id(c) for row in rows for c in row}
    extra_ink = any(r != box and r.intersects(clip) for r, _ in graphics) or any(
        id(c) not in cells and c[1].strip() and _center(c[0]) in clip and c[2] <= clip.y1 for c in chars)
    formula = r"$\begin{cases}" + r" \\ ".join(branches) + r"\end{cases}$"
    if not extra_ink:
        from question_bank.document_pipeline.math_omml import RestrictedMathError, parse_restricted_latex
        try:
            parse_restricted_latex(formula)
        except RestrictedMathError:
            extra_ink = True
    return clip, None if extra_ink else formula, eq[2]


def _left_brace(page, box, size):
    """A printed left brace has a left-facing cusp and two ends curling to the right."""
    if not (box.height >= 1.7*size and 1 < box.width <= size and box.width < .38*box.height):
        return False
    from PIL import Image
    pix = page.get_pixmap(matrix=fitz.Matrix(4, 4), clip=box, colorspace=fitz.csGRAY, alpha=False)
    mask = Image.frombytes("L", (pix.width, pix.height), pix.samples).point(lambda v: 255 if v < 180 else 0)
    if not (ink := mask.getbbox()):
        return False
    mask = mask.crop(ink)
    def left(top, bottom):
        band = mask.crop((0, int(top*mask.height), mask.width, max(1, round(bottom*mask.height))))
        bounds = band.getbbox()
        return bounds[0] if bounds else None
    ends = [left(0, .08), left(.92, 1)]
    stems = [left(.16, .35), left(.65, .84)]
    shoulders = [left(.36, .44), left(.56, .64)]
    tip = left(.46, .54)
    # Parentheses curve continuously through the center, without an inset cusp.
    return (None not in [tip, *ends, *stems, *shoulders] and min(stems) > tip
            and min(shoulders) - tip >= max(1, mask.width * .12)
            and min(ends) > max(stems) and min(ends)-tip >= mask.width*.24)


def _brace_conditions(box, chars, size, region):
    """Bound the complete relation rows by the printed tips, independently of PDF stream order."""
    right = [c for c in chars if c[1].strip() and c[0].x0 >= box.x1-size*.3
             and box.y0-size*.65 <= _center(c[0]).y <= box.y1+size*.65]
    members = []
    for row in _text_rows(right):
        row.sort(key=lambda c: c[0].x0)
        if row[0][0].x0-box.x1 > size*1.4:
            continue
        run = []
        for cell in row:
            if run and (cell[0].x0-run[-1][0].x1 > size*1.6 or re.search(r"[\u4e00-\u9fff…⋯]", cell[1])):
                break
            run.append(cell)
        center = median(_center(c[0]).y for c in run)
        distance = min(center-box.y0, box.y1-center)
        if distance < -size*.23:
            continue
        if distance < size*.23 or not re.search(r"[=＝<>≤≥≠≈≡∥⊥]", _line_text(run)):
            return None
        members.extend(run)
    if len(_text_rows(members)) < 2:
        return None
    clip = _padded(_union([box, *(c[0] for c in members)]), .5, .5) & region
    return clip, None, median(c[2] for c in members)


def _subpart_regions(page, region, chars, records):
    """Find gutters on the printed page before neighbouring glyphs can grow into one image."""
    from PIL import Image
    from backend.document_parsing.question_blocks import source_subpart_starts

    native = [item for item in chars if item[1].strip() and _center(item[0]) in region]
    lines = []
    if native:
        rows = []
        for item in sorted(native, key=lambda c: (c[2], c[0].x0)):
            if not rows or item[2] - rows[-1][0][2] > .22 * item[3]:
                rows.append([])
            rows[-1].append(item)
        for row in rows:
            first = min(row, key=lambda c: c[0].x0)
            lines.append((first[0], _line_text(row)))
    else:
        lines = sorted(((_record_box(page, rec), rec["text"]) for rec in records
                        if rec["kind"] == "scan_line" and region.contains(_center(_record_box(page, rec)))),
                       key=lambda item: (_center(item[0]).y, item[0].x0))
    starts = source_subpart_starts(text for _, text in lines)
    if len(starts) < 2:
        return [(region, None)], []

    scale = 2
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=region, colorspace=fitz.csGRAY, alpha=False)
    img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    ink = img.point(lambda v: 255 if v < 230 else 0).getprojection()[1]
    cuts = [(region.y0, None)]
    conflicts = []
    for pos, (index, label) in enumerate(starts):
        box = lines[index][0]
        center = _center(box).y
        # An exponent or numerator is not a separate line of prose. Choose a gutter
        # between the headings' text lines, then preserve every pixel on either side.
        preceding = next((b for b, t in reversed(lines[:index])
                          if _center(b).y < center - .5 * box.height
                          and re.search(r"[\u4e00-\u9fff]", t)), None)
        if preceding is None:
            if not pos:
                cuts[0] = (region.y0, label)
                continue
            preceding = lines[starts[pos-1][0]][0]
        lower = max(cuts[-1][0], _center(preceding).y + .2 * preceding.height, center - 2 * box.height)
        upper = center - .2 * box.height
        target = (lower + upper) / 2
        gaps = [y for y in range(max(1, int(lower * scale) - pix.y + 1),
                                  min(len(ink)-1, int(upper * scale) - pix.y))
                if not ink[y] and not ink[y-1]]
        if gaps:
            y = min(gaps, key=lambda y: abs((pix.y+y)/scale-target))
            cuts.append(((pix.y+y)/scale, label))
        elif pos:
            conflicts.append((starts[pos-1][1], label))
    ends = [y for y, _ in cuts[1:]] + [region.y1]
    return [(fitz.Rect(region.x0, top, region.x1, bottom), label)
            for (top, label), bottom in zip(cuts, ends)], conflicts


def _paragraphs(page, region, page_items, store_image, recognized, table_cell=False, *, keep_complete_on_conflict=False):
    bands, conflicts = ([(region, None)], []) if table_cell else _subpart_regions(page, region, page_items[0], recognized)
    if conflicts and keep_complete_on_conflict:
        return [], False, conflicts
    result = []
    split_expression = False
    for band, label in bands:
        items, split = _paragraphs_in_region(page, band, page_items, store_image, recognized, table_cell)
        if label and items and not any(c[1].strip() and _center(c[0]) in band for c in page_items[0]):
            # Raster formulas carry their original ink. Give their attachment a text owner, too.
            if not re.match(rf"^[（(]\s*{label}\s*[)）]", items[0]["text"]):
                items[0]["text"] = f"（{label}）" + items[0]["text"]
        result.extend(items)
        split_expression |= split
    return result, split_expression, conflicts


def _paragraphs_in_region(page, region, page_items, store_image, recognized, table_cell):
    from question_bank.document_pipeline.math_omml import RestrictedMathError, parse_restricted_latex
    chars = [c for c in page_items[0] if _center(c[0]) in region]
    if not any(c[1].strip() for c in chars):
        return _scan_paragraphs(page, region, recognized, store_image), False
    graphics = [(r & region, kind) for r, kind in page_items[1] if r.intersects(region)
                and not (table_cell and ((kind == "frame" and r.contains(region))
                    or (r.width > region.width and r.height < 2)
                    or (r.width < 2 and (r.x0 < region.x0+1 or r.x1 > region.x1-1))))]
    words = []
    pictures = []
    recovered_cases = []
    unconfirmed_cases = []
    split_expression = False
    issue_areas = []
    formula_components = []
    glyph_size = median([c[3] for c in chars if c[1].strip()] or [11])
    literal_braces = [c[0] for c in chars if c[1] == "{" and c[0].height >= 1.7*glyph_size]
    for rect in [*(r for r, _ in graphics), *literal_braces]:
        piecewise = _split_multiline_expression(rect, chars, glyph_size)
        if piecewise:
            recovered = _read_piecewise(rect, chars, graphics, region, glyph_size)
        elif rect in literal_braces or _left_brace(page, rect, glyph_size):
            recovered = _brace_conditions(rect, chars, glyph_size, region)
        else:
            continue
        if recovered is None:
            unconfirmed_cases.append(rect)
            if piecewise:
                split_expression = True
            else:
                issue_areas.append((rect, "无法确定多行公式的大括号包含哪些条件"))
            continue
        clip, formula, baseline = recovered
        if formula is None:
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=clip, alpha=False)
            formula = f"[[IMAGE:{store_image(_material_png(pix))}]]"
        recovered_cases.append(clip)
        words.append((clip, formula, baseline, glyph_size, False))
        chars = [c for c in chars if _center(c[0]) not in clip]
        graphics = [(r, k) for r, k in graphics if not clip.contains(r)]
    blanks = []
    for rect, kind in graphics:
        space_width = sum(max(0, min(c[0].x1,rect.x1)-max(c[0].x0,rect.x0)) for c in chars
                          if c[1].isspace() and abs(c[2]-rect.y0) < 5) if kind == "bar" else 0
        if (kind == "bar" and rect.width >= 14 and space_width >= rect.width*.6
                and not any(c[1].strip() and _center(c[0]) in _padded(rect, 0, 10) for c in chars)):
            blanks.append(rect)
            words.append((rect, "____", rect.y0-1, 11, False))
    graphics = [(r,k) for r,k in graphics if r not in blanks]
    for record in recognized:
        x0, y0, x1, y1 = record["bbox"]
        box = fitz.Rect(x0*page.rect.width, y0*page.rect.height, x1*page.rect.width, y1*page.rect.height)
        if not region.contains(_center(box)) or (box & region).get_area() < box.get_area()*.94:
            continue
        if any(box.intersects(clip) for clip in (*recovered_cases, *unconfirmed_cases)):
            continue
        if record["kind"] == "image":
            pictures.append(box & region)
            continue
        text = record["text"].strip()
        if not text or "$" not in text:
            continue
        grown = _padded(box, 2, 2) & region
        native = [c for c in chars if _center(c[0]) in grown]
        if (any(c[1] == "\ufffd" for c in native)
                or _literal_chars(text) != _literal_chars("".join(c[1] for c in native))):
            pictures.extend(_math_clips(page, grown, native, blanks, graphics))
            continue
        if any(grown.intersects(r) for r in blanks):
            continue
        inside = [kind for r, kind in graphics if grown.contains(r)]
        if inside.count("root") > text.count(r"\sqrt"):
            continue
        if any(kind == "picture" and grown.contains(r) for r, kind in graphics):
            continue
        text = re.sub(r"\$\$([^$]+)\$\$", r"$\1$", text)
        try:
            for formula in re.findall(r"\$([^$]+)\$", text):
                parse_restricted_latex(formula)
        except RestrictedMathError:
            pictures.extend(_math_clips(page, grown, native, blanks, graphics))
            continue
        # Do not swallow a neighbouring diagram or a score outside the recognized block.
        chars = [c for c in chars if c not in native]
        graphics = [(r,k) for r,k in graphics if not grown.contains(r)]
        words.append((box, text, box.y0+min(10, box.height), 11, False))
    for rect, kind in graphics:
        formula = _simple_formula(rect, kind, chars)
        if formula and not any(other != rect and other.intersects(rect) for other, _ in graphics):
            used, item = formula
            chars = [c for c in chars if c not in used]
            words.append(item)
            formula_components.append((item, kind, [rect, *(c[0] for c in used)]))
        else:
            # A bar with stacked type must keep both sides if the expression is complex.
            if kind == "bar" and rect.width < 110:
                near = [c[0] for c in chars if c[1].strip() and _center(c[0]) in _padded(rect, 0, 10)]
                if any(_center(b).y < rect.y0 for b in near) and any(_center(b).y > rect.y1 for b in near):
                    rect = _union([rect, *near])
            pictures.append(rect)
    normal_size = median([c[3] for c in chars if c[1].strip()] or [11])
    for box, value, _, size, raised in chars:
        if (value == "\ufffd" or any("\ue000" <= c <= "\uf8ff" for c in value)
                or (value.strip() and size < normal_size*.82)):
            pictures.append(box)
    # A vector glyph, subscript or fraction is meaningful together with its operands.
    # Keep that expression in one clip when its LaTeX cannot be verified.
    for i, rect in enumerate(pictures):
        if rect.height > normal_size*2.1:
            continue
        band = _padded(rect, 0, normal_size*.35)
        neighbors = [c[0] for c in chars if band.y0 <= _center(c[0]).y <= band.y1
                     and (re.fullmatch(r"[a-zA-Z0-9\u2100-\u22ff\U0001d400-\U0001d7ff+\-＝=/′'°²³()（）]", c[1])
                          or (c[3] < normal_size*.8 and c[1].strip()))]
        while True:
            around = _padded(rect, normal_size*.42, 1)
            expanded = _union([rect, *(b for b in neighbors if around.intersects(b))])
            if expanded == rect:
                break
            rect = expanded
        pictures[i] = rect
    # Join touching ink (axes, arrowheads, vector glyphs) before assigning diagram labels.
    merged = []
    for rect in pictures:
        while True:
            adjacent = [b for b in merged if _padded(rect, 2, 1).intersects(b)]
            if not adjacent:
                break
            merged = [b for b in merged if b not in adjacent]
            rect = _union([rect, *adjacent])
        merged.append(rect)
    # The font box can be taller than the printed numerator. Track each original
    # bar and its own glyphs; a second, equal fraction elsewhere has different pieces.
    for item, kind, pieces in formula_components:
        if kind == "bar":
            merged = [clip for clip in merged if not _only_fraction_rule(page, clip, pieces[0])]
        owners = [(i, sum(_center(piece) in _padded(clip, .7, .7) for piece in pieces))
                  for i, clip in enumerate(merged) if clip.intersects(item[0])]
        owners = [(i, count) for i, count in owners if count]
        if len(owners) == 1:
            i, count = owners[0]
            clip = merged[i]
            complete = clip | item[0]
            if count == len(pieces):
                merged[i] = complete
                continue
            # An options row can cut between numerator and denominator. The
            # printed bar and an operand identify that occurrence. A radical
            # or other graphic contained in one operand also belongs to it.
            bar = pieces[0]
            operand_graphic = (count == 1 and _padded(item[0], 1, normal_size * .2).contains(clip)
                               and (clip.y1 <= bar.y0 or clip.y0 >= bar.y1))
            if (kind == "bar" and ((count > 1 and _center(bar) in clip) or operand_graphic)
                    and region.contains(complete)
                    and not any(c is not item and c[1].strip() and _center(c[0]) in complete
                                and _center(c[0]) not in clip for c in (*chars, *words))
                    and not any(j != i and complete.intersects(other) for j, other in enumerate(merged))):
                merged[i] = complete
                continue
        if owners:
            issue_areas.append((item[0], "无法确定公式图是否已包含旁边的数式"))
    picture_items = []
    captions = None
    split_expression |= any(_split_multiline_expression(rect, chars, normal_size) for rect in merged)
    for rect in merged:
        near = _padded(rect, 1, 1)
        used = [c for c in chars if _center(c[0]) in near]
        box = _padded(_union([rect, *(c[0] for c in used)]), .7, .7) & region
        if box.is_empty:
            continue
        if min(box.width, box.height) > normal_size * 2.4:
            if captions is None:
                captions = [bounds for _, bounds in pdf_caption_boxes(page)]
            trimmed = without_external_caption(box, captions)
            if trimmed != box:
                box = trimmed
                used = [c for c in used if _center(c[0]) in box]
        chars = [c for c in chars if c not in used]
        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=box, alpha=False)
        if _uniform_light(pix):
            continue
        marker = f"[[IMAGE:{store_image(_material_png(pix))}]]"
        baseline = median(c[2] for c in used) if used else box.y1-2
        if box.height < 32:
            beside = [c for c in chars if c[1].strip() and c[3] >= normal_size*.85
                      and box.y0 <= c[2] <= box.y1+2
                      and min(abs(c[0].x1-box.x0),abs(c[0].x0-box.x1)) < normal_size*1.5]
            if beside:
                baseline = median(c[2] for c in beside)
        # Simple formulas can lie inside a larger residual expression or diagram.
        words = [item for item in words if not box.contains(item[0])]
        picture_items.append((box, marker, baseline, min(12, box.height), False))
    # Use complete values (including already reconstructed fractions) as well
    # as ordinary text. A subscript/denominator baseline is not a reading line.
    text_rows = _text_rows([*chars, *words])
    uncertain = set()
    illustrations = []
    for item in picture_items:
        box, marker, baseline, size, raised = item
        matches = _formula_neighbor_rows(box, text_rows, normal_size)
        if len(matches) == 1:
            words.append((box, marker, matches[0][0][2], size, raised))
        else:
            if matches:
                uncertain.add(id(matches[0][0]))
            if box.height > normal_size*2.4 and box.width > normal_size*2.4:
                illustrations.append(item)
            else:
                words.append(item)
    # Diagrams on the same printed row may have different heights and label baselines.
    # Read that row from left to right, preserving each figure's caption below it.
    figure_rows = []
    for item in sorted(illustrations, key=lambda v: (v[0].y0, v[0].x0)):
        box = item[0]
        for row in figure_rows:
            if all(min(box.y1, other.y1) - max(box.y0, other.y0) > .65*min(box.height, other.height)
                   and (box.x0 >= other.x1 or box.x1 <= other.x0) for other, *_ in row):
                row.append(item)
                break
        else:
            figure_rows.append([item])
    for row in figure_rows:
        baseline = median(item[2] for item in row)
        words.extend((box, marker, baseline, size, raised) for box, marker, _, size, raised in row)
    paragraphs = []
    for row in _text_rows([*chars, *words]):
        if text := _line_text(row):
            paragraph = {"text": text}
            if any(id(item) in uncertain for item in row):
                paragraph["uncertain_formula_order"] = True
            paragraphs.append(paragraph)
    for area, reason in issue_areas:
        if paragraphs:
            rows = [r for r in _text_rows([*chars, *words]) if _line_text(r)]
            closest = min(range(len(rows)), key=lambda i: abs(rows[i][0][2]-_center(area).y))
            paragraphs[closest].setdefault("formula_issues", []).append(reason)
    return paragraphs, split_expression


def read_pdf_material(pdf: bytes | fitz.Document, blocks, role, save_image, *, table_numbers=(),
                      recognized=None, complete_answer_crops=()):
    """Populate the same ordered paragraph/inline-image representation used by Word."""
    pages = {}
    tables = {}
    with open_pdf(pdf) as document:
        for block in blocks:
            qid = block["question_id"]
            number = int(qid[1:])
            parts = []
            paths_by_digest = {}
            can_keep_complete_answer = role == "answer" and qid in complete_answer_crops
            use_complete_answer = False

            def store(content):
                digest = sha256(content).digest()
                if digest not in paths_by_digest:
                    paths_by_digest[digest] = str(save_image(qid, role, len(paths_by_digest)+1, content))
                return paths_by_digest[digest]

            for item in block.get("pdf_regions", {}).get(role, ()):
                index = item["page"]-1
                page = document[index]
                region = fitz.Rect(item["bbox"])
                records = (recognized or {}).get(index, ())
                answer_text = None
                if number in table_numbers:
                    table_key = (index, tuple(region))
                    if table_key not in tables:
                        tables[table_key] = _table_cells(page, region, records)
                    located = tables[table_key].get(number)
                    if located is None:
                        block.setdefault("pdf_layout_issues", []).append(f"第 {number} 题答案表无法定位到单元格或格内字迹不完整（第 {index+1} 页）。")
                        continue
                    cell, answer_text = located
                    if role == "answer" and len(block["pdf_regions"][role]) == 1:
                        # Relative to the original review crop, including its printed number row.
                        block["pdf_answer_cell"] = [(cell.x0-region.x0)/region.width,
                            (cell.y0-region.y0)/region.height, (cell.x1-region.x0)/region.width,
                            (cell.y1-region.y0)/region.height]
                    region = cell
                if answer_text is not None:
                    parts.append({"text": answer_text})
                    continue
                if index not in pages:
                    pages[index] = _page_items(page)
                paragraphs, split_expression, conflicts = _paragraphs(
                    page, region, pages[index], store, records,
                    table_cell=number in table_numbers, keep_complete_on_conflict=can_keep_complete_answer)
                if can_keep_complete_answer and conflicts:
                    use_complete_answer = True
                    break
                for paragraph in paragraphs:
                    parts.append(paragraph)
                    from backend.document_parsing.question_blocks import flag_material_order
                    for issue in paragraph.pop("formula_issues", ()):
                        flag_material_order(block, role, (p["text"] for p in parts), page=index+1, reason=issue)
                    if paragraph.pop("uncertain_formula_order", False):
                        flag_material_order(block, role, (p["text"] for p in parts), page=index+1)
                if conflicts:
                    from backend.document_parsing.question_blocks import flag_subpart_boundary
                    for left, right in conflicts:
                        flag_subpart_boundary(block, role, left, right, page=index+1)
                if split_expression:
                    side = "题面" if role == "question" else "答案"
                    block.setdefault("pdf_layout_issues", []).append(
                        f"第 {number} 题{side}第 {index+1} 页有多行公式的括号与条件分开，请核对原页。")
            if use_complete_answer:
                for key in ("answer_text", "answer_html", "answer_blocks", "canonical_answer", "analysis", "analysis_html"):
                    block.pop(key, None)
                block.update(answer_semantic_source="images", local_answer_trusted=False, needs_review=True)
                block.setdefault("parse_warnings", []).append(
                    f"第 {number} 题有小问的公式或配图贴得很近，分析时使用本题的完整答案图。")
                continue
            if not parts:
                if block.get("pdf_regions", {}).get(role):
                    block.setdefault("pdf_layout_issues", []).append(f"第 {number} 题的{('题面' if role == 'question' else '答案')}未提取到内容。")
                continue
            # The stable question number is a separate field. A decimal answer may start with the same digits.
            parts[0]["text"] = re.sub(
                rf"^\s*{number}\s*(?:[、]|[.．](?!\d)|[.．](?=\d+[.．]\d))\s*",
                "", parts[0]["text"], count=1)
            parts = [p for p in parts if p["text"]]
            value = "\n".join(part["text"] for part in parts)
            block.update({role+"_text": value, role+"_html": value, role+"_blocks": parts,
                          ("semantic_source" if role == "question" else "answer_semantic_source"): "text"})
            block.setdefault("pdf_material_roles", []).append(role)
            if role == "question":
                from backend.document_parsing.question_blocks import apply_printed_section_score
                apply_printed_section_score(block, block.get("section_item_points", ""))
                block["image_paths"] = list(dict.fromkeys(re.findall(r"\[\[IMAGE:([^\]]+)\]\]", value)))
