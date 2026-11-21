"""Read ordered question paragraphs inside the cropper's confirmed PDF regions."""
from __future__ import annotations

import re
from hashlib import sha256
import unicodedata
from statistics import median

import fitz


def _center(box):
    return (box.tl + box.br) / 2


def _padded(box, x, y):
    return fitz.Rect(box.x0 - x, box.y0 - y, box.x1 + x, box.y1 + y)


def _union(boxes):
    box = fitz.Rect(boxes[0])
    for other in boxes[1:]:
        box |= other
    return box


def _table_cells(page, region):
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
                    cells[int(number)] = _padded(fitz.Rect(answer), -.75, -.75)
            if cells:
                return cells
    words = page.get_text("words", clip=region)
    headers = [fitz.Rect(*w[:4]) for w in words if w[4].strip() == "题号"]
    answers = [fitz.Rect(*w[:4]) for w in words if w[4].strip() == "答案"]
    if not headers or not answers:
        return {}
    header = headers[0]
    columns = sorted(((_center(fitz.Rect(*w[:4])).x, w[4].strip()) for w in words
                      if w[4].strip().isdigit() and header.y0 <= (w[1]+w[3])/2 <= header.y1))
    cells = {}
    for i, (x, value) in enumerate(columns):
        previous = columns[i-1][0] if i else _center(header).x
        following = columns[i+1][0] if i+1 < len(columns) else x + x - previous
        # Exclude the table rules on column edges. Keep the full height of the answer row.
        cells[int(value)] = fitz.Rect((previous+x)/2+1, (header.y1+answers[0].y0)/2+.5,
                                      (x+following)/2-1, region.y1) & region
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


def _paragraphs(page, region, page_items, store_image, recognized, table_cell=False):
    from question_bank.document_pipeline.math_omml import RestrictedMathError, parse_restricted_latex
    chars = [c for c in page_items[0] if _center(c[0]) in region]
    graphics = [(r & region, kind) for r, kind in page_items[1] if r.intersects(region)
                and not (table_cell and ((kind == "frame" and r.contains(region))
                    or (r.width > region.width and r.height < 2)
                    or (r.width < 2 and (r.x0 < region.x0+1 or r.x1 > region.x1-1))))]
    words = []
    pictures = []
    recovered_cases = []
    unconfirmed_cases = []
    glyph_size = median([c[3] for c in chars if c[1].strip()] or [11])
    for rect, _ in list(graphics):
        if not _split_multiline_expression(rect, chars, glyph_size):
            continue
        recovered = _read_piecewise(rect, chars, graphics, region, glyph_size)
        if recovered is None:
            unconfirmed_cases.append(rect)
            continue
        clip, formula, baseline = recovered
        if formula is None:
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=clip, alpha=False)
            formula = f"[[IMAGE:{store_image(pix.tobytes('png'))}]]"
        recovered_cases.append(clip)
        words.append((clip, formula, baseline, glyph_size, False))
        chars = [c for c in chars if _center(c[0]) not in clip]
        graphics = [(r, k) for r, k in graphics if not clip.contains(r)]
    scan = not any(c[1].strip() for c in chars)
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
        if not text or (not scan and "$" not in text):
            continue
        grown = _padded(box, 2, 2) & region
        native = [c for c in chars if _center(c[0]) in grown]
        if not scan and (any(c[1] == "\ufffd" for c in native)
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
            if scan:
                pictures.append(grown)
            else:
                pictures.extend(_math_clips(page, grown, native, blanks, graphics))
            continue
        # Do not swallow a neighbouring diagram or a score outside the recognized block.
        chars = [c for c in chars if c not in native]
        graphics = [(r,k) for r,k in graphics if not grown.contains(r)]
        words.append((box, text, box.y0+min(10, box.height), 11, False))
    if scan and words:
        # A scanned page is a single raster. Its identified diagrams are retained separately.
        graphics = [(r,k) for r,k in graphics if not (k == "picture" and r.contains(region))]
    for rect, kind in graphics:
        formula = _simple_formula(rect, kind, chars)
        if formula and not any(other != rect and other.intersects(rect) for other, _ in graphics):
            used, item = formula
            chars = [c for c in chars if c not in used]
            words.append(item)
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
    illustrations = []
    split_expression = bool(unconfirmed_cases) or any(_split_multiline_expression(rect, chars, normal_size) for rect in merged)
    for rect in merged:
        near = _padded(rect, 1, 1)
        used = [c for c in chars if _center(c[0]) in near]
        chars = [c for c in chars if c not in used]
        box = _padded(_union([rect, *(c[0] for c in used)]), .7, .7) & region
        if box.is_empty:
            continue
        pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=box, alpha=False)
        extrema = pix.color_topusage()
        if extrema[0] == 1 and min(extrema[1]) > 245:
            continue
        marker = f"[[IMAGE:{store_image(pix.tobytes('png'))}]]"
        baseline = median(c[2] for c in used) if used else box.y1-2
        if box.height < 32:
            beside = [c for c in chars if c[1].strip() and c[3] >= normal_size*.85
                      and box.y0 <= c[2] <= box.y1+2
                      and min(abs(c[0].x1-box.x0),abs(c[0].x0-box.x1)) < normal_size*1.5]
            if beside:
                baseline = median(c[2] for c in beside)
        # Simple formulas can lie inside a larger residual expression or diagram.
        words = [item for item in words if not box.contains(item[0])]
        item = (box, marker, baseline, min(12, box.height), False)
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
    rows = []
    for item in sorted([*chars, *words], key=lambda v: (v[2], v[0].x0)):
        if not rows or item[2] - rows[-1][0][2] > max(2, item[3]*.25):
            rows.append([])
        rows[-1].append(item)
    return [{"text": text} for row in rows if (text := _line_text(row))], split_expression


def read_pdf_material(pdf, blocks, role, save_image, *, table_numbers=(), recognized=None):
    """Populate the same ordered paragraph/inline-image representation used by Word."""
    pages = {}
    tables = {}
    with fitz.open(stream=pdf, filetype="pdf") as document:
        for block in blocks:
            qid = block["question_id"]
            number = int(qid[1:])
            parts = []
            paths_by_digest = {}

            def store(content):
                digest = sha256(content).digest()
                if digest not in paths_by_digest:
                    paths_by_digest[digest] = str(save_image(qid, role, len(paths_by_digest)+1, content))
                return paths_by_digest[digest]

            for item in block.get("pdf_regions", {}).get(role, ()):
                index = item["page"]-1
                page = document[index]
                region = fitz.Rect(item["bbox"])
                if number in table_numbers:
                    table_key = (index, tuple(region))
                    if table_key not in tables:
                        tables[table_key] = _table_cells(page, region)
                    cell = tables[table_key].get(number)
                    if cell is None:
                        block.setdefault("pdf_layout_issues", []).append(f"第 {number} 题答案表无法定位到单元格。")
                        continue
                    if role == "answer" and len(block["pdf_regions"][role]) == 1:
                        # Relative to the original review crop, including its printed number row.
                        block["pdf_answer_cell"] = [(cell.x0-region.x0)/region.width,
                            (cell.y0-region.y0)/region.height, (cell.x1-region.x0)/region.width,
                            (cell.y1-region.y0)/region.height]
                    region = cell
                if index not in pages:
                    pages[index] = _page_items(page)
                paragraphs, split_expression = _paragraphs(
                    page, region, pages[index], store, (recognized or {}).get(index, ()),
                    table_cell=number in table_numbers)
                parts.extend(paragraphs)
                if split_expression:
                    side = "题面" if role == "question" else "答案"
                    block.setdefault("pdf_layout_issues", []).append(
                        f"第 {number} 题{side}第 {index+1} 页有多行公式的括号与条件分开，请核对原页。")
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
