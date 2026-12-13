import io
import math
import os
import re
import unicodedata
from collections import Counter, defaultdict
from itertools import groupby

import fitz  # PyMuPDF — module-level so helper functions can reference it
from PIL import Image

from backend.document_parsing.calculation_section import (
    calculation_decimals, calculation_sections, calculation_total, main_numbers,
)
from backend.document_parsing.pdf_document import open_pdf
from question_bank.parsers.paper_numbering import (
    ANSWER_HEADING,
    MAIN_QUESTION_MARKER,
    PAREN_QUESTION_MARKER,
    line_marker_is_decimal_looking,
    looks_like_answer_section_heading,
)


def convert_docx_to_pdf_images(docx_bytes: bytes) -> list[bytes]:
    """
    Converts a DOCX to PDF, and then renders each page as a JPEG image.
    Returns a list of JPEG image bytes (one for each page).
    """
    try:
        import win32com.client
    except ImportError:
        raise ImportError("win32com is not installed, cannot convert DOCX to PDF on Windows.")
    try:
        import fitz
    except ImportError:
        raise ImportError("PyMuPDF (fitz) is not installed, cannot read PDF.")

    import tempfile
    from pathlib import Path
    
    project_temp = Path(__file__).resolve().parents[2] / "user_data" / "temp"
    project_temp.mkdir(parents=True, exist_ok=True)
    
    from contextlib import ExitStack as _StorageExitStack
    from pathlib import Path as _StoragePath
    from backend.files.storage_ledger import track_storage_files
    with _StorageExitStack() as _storage_lifecycle_29:
        with tempfile.TemporaryDirectory(dir=str(project_temp)) as tmpdir:
            _storage_lifecycle_29.enter_context(track_storage_files(_StoragePath(tmpdir)))
            docx_path = os.path.join(tmpdir, "temp.docx")
            pdf_path = os.path.join(tmpdir, "temp.pdf")

            with open(docx_path, "wb") as f:
                f.write(docx_bytes)

            import subprocess
        
            ps_script = os.path.join(str(Path(__file__).resolve().parents[2]), "docx2pdf.ps1")
            if not os.path.exists(ps_script):
                raise RuntimeError(f"Missing conversion script: {ps_script}")
            
            cmd = [
                "powershell",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                ps_script,
                "-InputPath",
                os.path.abspath(docx_path),
                "-OutputPath",
                os.path.abspath(pdf_path)
            ]
        
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    check=True,
                    creationflags=subprocess.CREATE_NO_WINDOW
                )
            except subprocess.CalledProcessError as e:
                raise RuntimeError(f"Word to PDF conversion failed via PowerShell. Exit code {e.returncode}.\nStdout: {e.stdout}\nStderr: {e.stderr}")

            if not os.path.exists(pdf_path):
                raise RuntimeError(f"PDF was not created at {pdf_path}")

            # Parse PDF
            doc = fitz.open(pdf_path)
            image_blobs = []
        
            try:
                for page_idx in range(len(doc)):
                    page = doc[page_idx]
                    pix = page.get_pixmap(matrix=fitz.Matrix(1.2, 1.2), alpha=False)
                    img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
                
                    buffer = io.BytesIO()
                    img.save(buffer, format="JPEG", quality=75)
                    image_blobs.append(buffer.getvalue())
            finally:
                doc.close()

    return image_blobs

def extract_pdf_images(pdf_bytes: bytes | fitz.Document) -> list[bytes]:
    image_blobs = []
    with open_pdf(pdf_bytes) as doc:
        for page_idx in range(len(doc)):
            page = doc[page_idx]
            pix = page.get_pixmap(matrix=fitz.Matrix(1.2, 1.2), alpha=False)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            buffer = io.BytesIO()
            img.save(buffer, format="JPEG", quality=75)
            image_blobs.append(buffer.getvalue())
    return image_blobs

# ---------------------------------------------------------------------------
# Plan B: per-question bbox cropping  (question + answer/solution)
# ---------------------------------------------------------------------------

def _stack_images(images: list["Image.Image"], bg: tuple = (255, 255, 255)) -> "Image.Image":
    """Stack PIL images vertically."""
    if not images:
        return Image.new("RGB", (1, 1), bg)
    if len(images) == 1:
        return images[0]
    total_h = sum(im.height for im in images)
    total_w = max(im.width for im in images)
    canvas = Image.new("RGB", (total_w, total_h), bg)
    y = 0
    for im in images:
        canvas.paste(im, (0, y))
        y += im.height
    return canvas


_ROW_NUMBER = re.compile(r"(?<!\S)(?:第\s*\d{1,3}\s*[题題]|\d{1,3}\s*[.．、])")
_GRID_NUMBER = re.compile(r"[（(]\s*(\d{1,2})\s*[）)]")
_GRID_ANSWER_NUMBERING_ISSUE = "试卷分节重新编号，答案未覆盖对应的连续题号，请核对答案归属。"
_SECTION_COUNT = re.compile(r"(?:共|计)\s*([0-9]+|[一二两三四五六七八九十百]+)\s*(?:道|个)?\s*(?:小)?题")
_FOLIO = re.compile(
    r"(?P<title>[\w·-]{0,32}?)(?:第(?P<cn>\d{1,3})[页頁](?:[(/,，]?共(?P<cn_total>\d{1,3})[页頁]\)?)?"
    r"|page(?P<en>\d{1,3})(?:(?:of|/)(?P<en_total>\d{1,3}))?)"
    r"|(?P<bare>\d{1,3})(?:/\d{1,3})?|[-–—](?P<dash>\d{1,3})[-–—]", re.I)


def _page_footers(records, sizes):
    """Recognize printed folios, including adjacent runs and alternating margins."""
    candidates = []
    by_page = defaultdict(list)
    for index, (pg, box, text) in enumerate(records):
        if text and box[1] >= sizes[pg][1] * .7:
            by_page[pg].append((box, index))
    for pg, entries in by_page.items():
        rows = []
        for box, i in sorted(entries, key=lambda item: (item[0][1], item[0][0])):
            mid = (box[1] + box[3]) / 2
            if not rows or abs(mid - rows[-1][0]) > (box[3] - box[1]) * .35:
                rows.append((mid, []))
            rows[-1][1].append((box, i))
        for mid, row in rows:
            fragments = []
            for box, i in sorted(row):
                if not fragments or box[0] - fragments[-1][-1][0][2] > (box[3] - box[1]) * 2:
                    fragments.append([])
                fragments[-1].append((box, i))
            for fragment in fragments:
                indexes = [i for _, i in fragment]
                value = "".join(records[i][2] for i in indexes)
                value = "".join(unicodedata.normalize("NFKC", value).split()).casefold()
                match = _FOLIO.fullmatch(value)
                if not match:
                    continue
                group = next(key for key in ("cn", "en", "bare", "dash") if match[key])
                number = int(match[group])
                if number:
                    template = value[:match.start(group)] + "#" + value[match.end(group):]
                    total = int(match["cn_total"] or match["en_total"] or 0)
                    labelled = group in ("cn", "en")
                    if match["title"] and not total:
                        continue  # Running prose such as “请读第2页”.
                    explicit = labelled and (not match["title"] or (number == pg+1 and total == len(sizes)))
                    centre = (fragment[0][0][0] + fragment[-1][0][2]) / (2 * sizes[pg][0])
                    candidates.append((pg, mid / sizes[pg][1], centre, template, number-pg, indexes, explicit))
    footers = {}
    for pg, y, x, template, offset, indexes, explicit in candidates:
        # A lone denominator, graph label, or instruction referring to a page
        # is not a folio. Unlabelled or titled sequences need another page.
        corroborated = any(p != pg and t == template and o == offset and abs(v-y) <= .035
                           and min(abs(x-u), abs(1-x-u)) <= .06 for p, v, u, t, o, _, _ in candidates)
        if (explicit or corroborated) and (pg not in footers or y > footers[pg][0]):
            footers[pg] = (y, indexes)
    return {pg: indexes for pg, (_, indexes) in footers.items()}


def _printed_trim(mask):
    """Infer finished paper only from four aligned crop marks and otherwise blank margins."""
    import cv2
    import numpy as np
    pixels = np.asarray(mask, dtype=np.uint8)
    height, width = pixels.shape
    count, labels, stats, _ = cv2.connectedComponentsWithStats(pixels)
    corners = {}
    for label in range(1, count):
        x, y, w, h, area = map(int, stats[label])
        if not (10 <= w <= width*.1 and 10 <= h <= height*.1 and .55 <= w/h <= 1.8
                and area < w*h*.22):
            continue
        right, bottom = x+w/2 > width/2, y+h/2 > height/2
        if (width-x if right else x+w) > width*.15 or (height-y if bottom else y+h) > height*.15:
            continue
        component = labels[y:y+h, x:x+w] == label
        if component.sum(axis=0).max() < h*.55 or component.sum(axis=1).max() < w*.55:
            continue
        if (right,bottom) in corners:
            return None
        corners[right,bottom] = (x,y,w,h,label)
    if len(corners) != 4:
        return None
    tl, tr, bl, br = (corners[key] for key in ((False,False),(True,False),(False,True),(True,True)))
    if any(abs(a-b) > 3 for a,b in ((tl[0],bl[0]),(tr[0],br[0]),(tl[1],tr[1]),(bl[1],br[1]))):
        return None
    left, top = min(tl[0]+tl[2],bl[0]+bl[2]), min(tl[1]+tl[3],tr[1]+tr[3])
    right, bottom = max(tr[0],br[0]), max(bl[1],br[1])
    outside = pixels.copy()
    outside[top:bottom,left:right] = 0
    for x,y,w,h,label in corners.values():
        outside[y:y+h,x:x+w][labels[y:y+h,x:x+w] == label] = 0
    if outside.any():
        return None
    return fitz.Rect(left/2,top/2,right/2,bottom/2)


def _body_above_footer(page, mask, footer, lines, figures):
    """Return a cut only when every other stroke and figure ends above it."""
    bounds = page.rect
    if not page.rotation:
        offset = page.cropbox_position
        trim = (page.trimbox - (offset.x, offset.y, offset.x, offset.y)) & bounds
        if trim != bounds and not trim.is_empty and all(trim.contains(fitz.Rect(b)) for b in [*footer, *lines, *figures]):
            bounds = trim
        else:
            trim = _printed_trim(mask)
            if trim and all(trim.contains(fitz.Rect(b)) for b in [*footer, *lines]):
                # The outside ink has already been accounted for as the four crop marks.
                # Some publishers encode each mark as a separate, small vector drawing.
                inside = [b for b in figures if trim.intersects(fitz.Rect(b))]
                if all(trim.contains(fitz.Rect(b)) for b in inside):
                    bounds, figures = trim, inside
    scale = fitz.Matrix(2, 2)
    area = (bounds * scale).irect
    body_ink = mask.crop(tuple(area))
    raster = bool(page.get_images()) and not page.get_text().strip()
    for box in footer:
        rect = (fitz.Rect(box) * scale).irect
        # OCR boxes can end one pixel inside a printed glyph. Only erase connected
        # glyphs rooted inside the folio, never an adjacent score or a long figure.
        if raster:
            import cv2
            import numpy as np
            pad = max(2, math.ceil(rect.height*.28))
            window = (rect + (-pad,-pad,pad,pad)) & area
            ink = np.array(mask.crop(tuple(window)))
            count, labels, stats, _ = cv2.connectedComponentsWithStats(ink)
            for label in range(1,count):
                x,y,w,h,_ = map(int, stats[label])
                glyph = fitz.IRect(window.x0+x,window.y0+y,window.x0+x+w,window.y0+y+h)
                if (rect.contains((glyph.tl+glyph.br)/2) and h <= rect.height+pad
                        and (glyph & rect).get_area() >= .65*glyph.get_area()
                        and 0 < x and x+w < ink.shape[1] and 0 < y and y+h < ink.shape[0]):
                    local = Image.fromarray((labels[y:y+h,x:x+w] == label).astype("uint8")*255)
                    body_ink.paste(0, (glyph.x0-area.x0,glyph.y0-area.y0), local)
        body_ink.paste(0, (rect.x0-area.x0, rect.y0-area.y0, rect.x1-area.x0, rect.y1-area.y0))
    ink = body_ink.getbbox()
    last = (area.y0 + ink[3]) / 2 if ink else bounds.y0
    # Some producers leave invisible text boxes below the folio.
    visible_lines = [b for b in lines if b[3] > last and not (clip := (fitz.Rect(b) * scale).irect & area).is_empty
                     and mask.crop(tuple(clip)).getbbox()]
    last = max([last, *(min(b[3], bounds.y1) for b in [*visible_lines, *figures]
                       if b[0] < bounds.x1 and b[2] > bounds.x0 and b[1] < bounds.y1)])
    top = min(b[1] for b in footer)
    if top - last < 1:
        return None
    return (bounds.x0, bounds.y0, bounds.x1, (last + top) / 2)


def _printed_count(value):
    if value.isdecimal():
        return int(value)
    digits = {c: n for n, c in enumerate("零一二三四五六七八九")}
    digits["两"] = 2
    total = digit = 0
    for char in value:
        if char in "十百":
            total += (digit or 1) * (10 if char == "十" else 100)
            digit = 0
        else:
            digit = digits[char]
    return total + digit


def _native_lines(page, answer_page):
    # Some publishers put several numbered answers in one PDF text run.
    # Character boxes preserve the actual horizontal starts even with proportional fonts.
    flags = fitz.TEXTFLAGS_RAWDICT & ~fitz.TEXT_PRESERVE_IMAGES
    native = [line for block in page.get_text("rawdict", flags=flags)["blocks"] for line in block.get("lines", ())]
    heading_y = min((line["bbox"][1] for line in native if looks_like_answer_section_heading(
        "".join(c["c"] for span in line["spans"] for c in span["chars"]).strip())), default=math.inf)
    from question_bank.parsers.type_detector import question_section_type
    sections = sorted((line["bbox"][1], value) for line in native
                      if (value := "".join(c["c"] for span in line["spans"] for c in span["chars"]).strip())
                      and question_section_type(value) is not None)
    grids = [(y, sections[i+1][0] if i+1 < len(sections) else heading_y)
             for i, (y, title) in enumerate(sections) if question_section_type(title) == "calculation"]
    for line in native:
        chars = [char for span in line["spans"] for char in span["chars"]]
        value = "".join(char["c"] for char in chars)
        y = line["bbox"][1]
        in_grid = not answer_page and any(start < y < end for start, end in grids)
        if not in_grid and not answer_page and y <= heading_y:
            yield tuple(line["bbox"]), value.strip()
            continue
        starts = [0]
        glyphs = [char["bbox"] for char in chars for _ in char["c"]]
        if in_grid:
            for mark in _GRID_NUMBER.finditer(value):
                previous = len(value[:mark.start()].rstrip()) - 1
                if previous >= 0 and glyphs[mark.start()][0] - glyphs[previous][2] >= 12:
                    starts.append(mark.start())
        else:
            marks = list(_ROW_NUMBER.finditer(value)) if _ROW_NUMBER.match(value.lstrip()) else []
            for previous, current in zip(marks, marks[1:]):
                prior = int(re.search(r"\d+", previous.group()).group())
                number = int(re.search(r"\d+", current.group()).group())
                if number == prior + 1 and value[previous.end():current.start()].strip():
                    starts.append(current.start())
        if len(starts) == 1:
            yield tuple(line["bbox"]), value.strip()
            continue
        # Match offsets refer to Unicode characters, including multi-codepoint glyphs.
        for start, stop in zip(starts, starts[1:] + [len(value)]):
            indices = [i for i in range(start, stop) if not value[i].isspace()]
            if indices:
                box = fitz.Rect(glyphs[indices[0]])
                for i in indices[1:]:
                    box |= glyphs[i]
                yield tuple(box), value[start:stop].strip()


def _answer_rows(records, raw, answer_heading, whole_document_is_answer):
    """Consecutive numbers on one baseline are row entries, not page columns."""
    by_page = defaultdict(list)
    for index, number in raw:
        page, box, _ = records[index]
        if whole_document_is_answer or (answer_heading and (page, box[1]) > answer_heading):
            by_page[page].append((box, number, index))
    rows = []
    for entries in by_page.values():
        baselines = []
        for box, number, index in sorted(entries, key=lambda item: (item[0][1], item[0][0])):
            if not baselines or abs(box[1] - baselines[-1][0][0][1]) > (box[3] - box[1]) * .45:
                baselines.append([])
            baselines[-1].append((box, number, index))
        for row in baselines:
            row.sort(key=lambda item: item[0][0])
            if len(row) > 1 and all(b[1] == a[1] + 1 and b[0][0] >= a[0][2] - 1
                                   for a, b in zip(row, row[1:])):
                rows.append([index for _, _, index in row])
    return rows


def _calculation_rows(records, ordered):
    """Keep cells for formula reading, independently of the number of parent questions."""
    groups = {}
    for heading, indices in calculation_sections([records[i][2] for i in ordered]).items():
        rows = []
        for index in indices:
            i = ordered[index]
            page, box, _ = records[i]
            if (not rows or records[rows[-1][0]][0] != page
                    or abs(box[1] - records[rows[-1][0]][1][1]) > (box[3] - box[1]) * .65):
                rows.append([])
            rows[-1].append(i)
        for row in rows:
            row.sort(key=lambda i: records[i][1][0])
        groups[ordered[heading]] = rows
    return groups


def _recover_answer_markers(records, raw, question_marks, answer_marks, position):
    """Recover a unique missing answer aligned with both neighbouring answers."""
    expected = {qid for _, qid, _ in question_marks}
    by_number = defaultdict(list)
    for index, number in raw:
        page, box, text = records[index]
        if not line_marker_is_decimal_looking(text) and re.search(
            r"[\u4e00-\u9fff]", MAIN_QUESTION_MARKER.sub("", text, count=1)
        ):
            by_number[number].append((position(page, box), f"Q{number}", index))
    recovered = []
    for left, right in zip(answer_marks, answer_marks[1:]):
        missing = int(left[1][1:]) + 1
        if right[1] != f"Q{missing + 1}" or f"Q{missing}" not in expected or left[0][0] == right[0][0]:
            continue
        margins = (records[left[2]][1][0], records[right[2]][1][0])
        matches = [mark for mark in by_number[missing] if left[0] < mark[0] < right[0]
                   and all(abs(records[mark[2]][1][0] - margin) <= 12 for margin in margins)]
        if len(matches) == 1:
            recovered.extend(matches)
    return sorted([*answer_marks, *recovered])


def _clear_divider(mask, area, target, objects, *, horizontal=True, unique=False):
    """Find a continuous white band that also clears the bounds of embedded figures."""
    axis = 1 if horizontal else 0
    rect = [max(0, math.ceil(area[0] * 2)), max(0, math.ceil(area[1] * 2)),
            min(mask.width, math.floor(area[2] * 2)), min(mask.height, math.floor(area[3] * 2))]
    if rect[2] <= rect[0] or rect[3] <= rect[1]:
        return None
    occupied = bytearray(mask.crop(rect).getprojection()[axis])
    for box in objects:
        other = 1 - axis
        if box[other + 2] <= area[other] or box[other] >= area[other + 2]:
            continue
        first = max(0, math.floor(box[axis] * 2) - rect[axis])
        last = min(len(occupied), math.ceil(box[axis + 2] * 2) - rect[axis])
        if last > first:
            occupied[first:last] = b"\x01" * (last - first)
    gaps = []
    for used, run in groupby(enumerate(occupied), key=lambda item: item[1]):
        if not used:
            positions = [index for index, _ in run]
            if len(positions) >= 2:
                # Integer raster boundary with at least one clear pixel on either side.
                centre = (rect[axis] + positions[0] + len(positions) // 2) / 2
                gaps.append((len(positions), -abs(centre - target), centre))
    if not gaps or (unique and len(gaps) > 1):
        return None
    return max(gaps)[2]


def _answer_table_regions(records, sizes, splits, answer_start, whole_document_is_answer):
    """答案区里的“题号/答案”表格：[(page_idx, clip_bbox, [numbers])]。

    两种记录形态：MinerU 布局里整表是一条 markdown 记录；
    文字层 PDF 里每个单元格是一条行记录，需按行高对齐拼行。
    没有答案区且整篇不是答案文件时，题号表可能是试卷自带的
    空白答题表，不能当答案裁图。
    """
    if answer_start is None and not whole_document_is_answer:
        return
    for pg, box, value in records:
        col = int(pg in splits and box[0] >= splits[pg])
        left = splits[pg] if col else 0
        right = splits[pg] if pg in splits and not col else sizes[pg][0]
        if answer_start is not None and (pg, col, box[1]) < answer_start:
            continue
        text = str(value or "").strip()
        if "题号" not in text:
            continue
        if "|" in text:
            row_line = next(
                (line for line in text.splitlines() if "题号" in line),
                "",
            )
            numbers = [
                int(cell) for cell in re.findall(r"\d{1,3}", row_line)
            ]
            if not numbers or "答案" not in text:
                continue
            regions_clip = box
        else:
            if not re.match(r"^题\s*号", text):
                continue
            row_mates = [
                (b, v) for p, b, v in records
                if p == pg and b != box and left <= b[0] < right
                and box[1] <= (b[1] + b[3]) / 2 <= box[3]
            ]
            numbers = [
                int(found)
                for found in re.findall(
                    r"\d{1,3}", re.sub(r"^题\s*号", "", text)
                )
            ]
            numbers += [
                int(v.strip())
                for _b, v in row_mates
                if re.fullmatch(r"\d{1,3}", v.strip())
            ]
            if not numbers:
                continue
            below = [
                b for p, b, v in records
                if p == pg and left <= b[0] < right and b[1] > box[3]
                and re.match(r"^答\s*案", str(v).strip())
            ]
            if not below:
                continue
            answer_box = min(below, key=lambda b: b[1])
            bottom = max(
                b[3] for p, b, v in records
                if p == pg and left <= b[0] < right
                and answer_box[1] <= (b[1] + b[3]) / 2 <= answer_box[3]
            )
            regions_clip = (left, box[1], right, bottom)
        yield pg, regions_clip, numbers


def _pdf_cut_boundaries(pdf_bytes, records, rows, stops, splits, tables, footers, question_rows=()):
    """One pixel-checked edge per landmark, shared by both adjoining regions."""
    edges, cells, table_regions, issues = {}, {}, [], []
    body_bounds = {}
    crop_splits = splits.copy()
    by_page = defaultdict(list)
    for index, label in stops.items():
        by_page[records[index][0]].append((index, label))
    for pg, _, _ in tables:
        by_page.setdefault(pg, [])
    for pg in splits.keys() | footers.keys():
        by_page.setdefault(pg, [])
    question_markers = {i for row in question_rows for i in row}
    rows = [*question_rows, *rows]
    compact = {i for row in rows for i in row}
    with open_pdf(pdf_bytes) as doc:
        for pg, landmarks in by_page.items():
            page = doc[pg]
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), colorspace=fitz.csGRAY, alpha=False)
            mask = Image.frombytes("L", (pix.width, pix.height), pix.samples).point(
                lambda gray: 255 if gray < 248 else 0)
            width, height = page.rect.width, page.rect.height
            # On a scan the full-page image is the paper itself. Smaller embedded
            # figures keep their interior whitespace, including gaps between curves.
            page_interior = fitz.Rect(width * .06, height * .06, width * .94, height * .94)
            figures = [im["bbox"] for im in page.get_image_info()
                       if not fitz.Rect(im["bbox"]).contains(page_interior)]
            for drawing in page.get_drawings():
                rect = drawing["rect"]
                paints = [drawing[key] for key in ("color", "fill") if drawing.get(key)]
                if rect and not rect.contains(page_interior) and any(min(rgb) < .97 for rgb in paints):
                    figures.append(rect)
            if pg in footers:
                page_lines = [box for p, box, text in records if p == pg and text]
                body = _body_above_footer(page, mask, footers[pg], page_lines, figures)
                if body is None:
                    issues.append(f"第 {pg+1} 页的页脚与题面、配图或分值之间无法确认安全裁线，请核对原页。")
                else:
                    body_bounds[pg] = body
                    height = body[3]
            if pg in splits:
                # Text order suggests a gutter. A picture can extend past the
                # ends of the printed lines; find the physical gutter independently.
                middle = splits[pg]
                anchors = [records[i][1] for i, label in landmarks if label.startswith("第") and i not in compact]
                left_end = max((b[2] for b in anchors if b[0] < middle), default=middle-width*.08)
                right_start = min((b[0] for b in anchors if b[0] >= middle), default=middle+width*.08)
                body_top = min((b[1] for b in anchors), default=0)
                measured = _clear_divider(mask, (left_end, body_top, right_start, height),
                                          middle, figures, horizontal=False, unique=True)
                if measured is None:
                    issues.append(f"第 {pg+1} 页的分栏之间没有唯一可确认的空白，无法确定两侧内容归属。")
                else:
                    crop_splits[pg] = measured
            limits = (0, crop_splits[pg], width) if pg in splits else (0, width)
            for col, (left, right) in enumerate(zip(limits, limits[1:])):
                local = [(records[i][1], i, label) for i, label in landmarks
                         if int(pg in splits and records[i][1][0] >= splits[pg]) == col]
                local.sort(key=lambda item: (item[0][1], item[0][0]))
                lines = [box for p, box, text in records if p == pg and text and left <= box[0] < right]
                previous = ""
                for box, index, label in local:
                    if index not in compact:
                        line_height = max(1, box[3] - box[1])
                        # The first line can include raised formulas. Text aligned
                        # with the anchor belongs below the cut; the preceding
                        # baseline bounds the search from above.
                        row_mid = (box[1] + box[3]) / 2
                        aligned = [b for b in lines if b[1] <= row_mid < b[3]]
                        upper = min(b[1] + (b[3] - b[1]) * .22 for b in [box, *aligned])
                        # Only text at the marker margin establishes a previous
                        # baseline. An elevated numerator to its right may already
                        # belong to the new question.
                        preceding = [(b[1] + b[3]) / 2 for b in lines
                                     if b[0] <= box[0] + line_height and b[2] >= box[0]
                                     and (b[1] + b[3]) / 2 < upper - line_height * .35]
                        lower = max(0, box[1] - line_height * 1.5, max(preceding, default=0))
                        edge = _clear_divider(mask, (left, lower, right, upper), box[1], figures)
                        if edge is None:
                            if box[1] <= 1 and not previous:
                                edge = 0
                            else:
                                location = f"{previous}与{label}之间" if previous else f"{label}上方"
                                issues.append(f"第 {pg+1} 页，{location}找不到安全裁线，可能切断文字、公式或配图。请核对原页。")
                                edge = box[1]  # Preview only; the issue blocks analysis.
                        edges[pg, col, box[1]] = edge
                    previous = label

            # Compact rows are bounded by neighbouring baselines, not by
            # the number's height. Share the same divider across each pair of rows.
            for row in (row for row in rows if records[row[0]][0] == pg):
                boxes = [records[i][1] for i in row]
                first = boxes[0]
                is_question = row[0] in question_markers
                side = "试卷" if is_question else "答案"
                column = int(pg in splits and first[0] >= splits[pg])
                left_limit, right_limit = limits[column:column+2]
                if any(b[0] >= right_limit for b in boxes):
                    issues.append(f"{side}第 {pg+1} 页的横排题号跨越已识别的分栏，请核对归属。")
                    right_limit = width
                fence_mids = [(records[i][1][1] + records[i][1][3]) / 2 for i, _ in landmarks
                              if left_limit <= records[i][1][0] < right_limit]
                mid = (first[1] + first[3]) / 2
                h = max(b[3] - b[1] for b in boxes)
                before = max((y for y in fence_mids if y < mid - h / 2), default=0)
                after = min((y for y in fence_mids if y > mid + h / 2), default=height)
                start = (before + mid) / 2 if is_question else max(before, mid - 2 * h)
                left = max(left_limit, first[0] - 2)
                top = _clear_divider(mask, (left, start, right_limit, mid), (start + mid) / 2, figures)
                bottom = height if after == height else _clear_divider(
                    mask, (left, mid, right_limit, after), (mid + after) / 2, figures)
                if top is None or bottom is None:
                    issues.append(f"{side}第 {pg+1} 页的横排内容之间没有可确认的分隔，请核对题区。")
                top = top if top is not None else first[1]
                bottom = bottom if bottom is not None else after
                dividers = [left]
                for prior, current in zip(boxes, boxes[1:]):
                    start_x = max(prior[2] - 1, current[0] - 2 * h)
                    x = _clear_divider(mask, (start_x, top, current[0], bottom),
                                       current[0], figures, horizontal=False)
                    if x is None:
                        issues.append(f"{side}第 {pg+1} 页的横排内容左右相连，请核对题区。")
                    dividers.append(x if x is not None else current[0])
                dividers.append(right_limit)
                for i, x0, x1 in zip(row, dividers, dividers[1:]):
                    box = records[i][1]
                    edges[pg, int(pg in splits and box[0] >= splits[pg]), box[1]] = top
                    cells[i] = (x0, top, x1, bottom)
            for table_page, (left, top, right, bottom), numbers in tables:
                if table_page != pg:
                    continue
                if pg in splits and left == splits[pg]:
                    left = crop_splits[pg]
                if pg in splits and right == splits[pg]:
                    right = crop_splits[pg]
                mids = [(b[1] + b[3]) / 2 for p, b, text in records
                        if p == pg and text and left <= b[0] < right]
                extent = max(1, bottom - top)
                before = max((y for y in mids if y < top), default=0)
                after = min((y for y in mids if y > bottom), default=height)
                y0 = _clear_divider(mask, (left, max(before, top-extent), right, top), top, figures)
                y1 = _clear_divider(mask, (left, bottom, right, min(after, bottom+extent)), bottom, figures)
                if y0 is None or y1 is None:
                    issues.append(f"答案第 {pg+1} 页的题号答案表边界不清，请核对表格。")
                table_regions.append((pg, (left, y0 if y0 is not None else top, right,
                                           y1 if y1 is not None else bottom), numbers))
    return edges, cells, table_regions, crop_splits, body_bounds, issues


def locate_pdf_question_regions(pdf_bytes: bytes | fitz.Document, *, layout_pages: dict | None = None,
                                whole_document_is_answer: bool = False,
                                original_pdf: bytes | fitz.Document | None = None) -> dict:
    """Locate once; text ownership and pixel crops use these same page positions."""
    from question_bank.parsers.type_detector import question_section_type, validate_section_numbering

    records, sizes = [], []
    answer_page = whole_document_is_answer
    with open_pdf(pdf_bytes) as doc:
        for pg, page in enumerate(doc):
            first_record = len(records)
            sizes.append((page.rect.width, page.rect.height))
            supplied = (layout_pages or {}).get(pg, (layout_pages or {}).get(str(pg)))
            native = [(pg, box, text) for box, text in _native_lines(page, answer_page)]
            if supplied and (answer_page or not _calculation_rows(native, sorted(
                    range(len(native)), key=lambda i: native[i][1][1]))):
                for item in supplied:
                    box = tuple(float(v) for v in item.get("bbox", ()))
                    if len(box) != 4:
                        continue
                    if max(box) <= 1.01:
                        box = (box[0]*page.rect.width, box[1]*page.rect.height,
                               box[2]*page.rect.width, box[3]*page.rect.height)
                    records.append((pg, box, str(item.get("text") or "").strip()))
            else:
                records.extend(native)
            answer_page = answer_page or any(looks_like_answer_section_heading(value)
                                             for _, _, value in records[first_record:])
    footer_indices = _page_footers(records, sizes)
    footers = {pg: [records[i][1] for i in indices] for pg, indices in footer_indices.items()}
    excluded = {i for indices in footer_indices.values() for i in indices}
    records = [record for i, record in enumerate(records) if i not in excluded]
    decimals = set()
    if not whole_document_is_answer:
        top_down = sorted(range(len(records)), key=lambda i: (records[i][0], records[i][1][1]))
        decimals = {top_down[i] for i in calculation_decimals([records[j][2] for j in top_down])}
    raw = [(index, int(m.group("number"))) for index, (_, _, value) in enumerate(records)
           if index not in decimals and (m := MAIN_QUESTION_MARKER.match(value))
           and 1 <= int(m.group("number")) <= 99]
    heading = min(((pg, box[1]) for pg, box, text in records
                   if looks_like_answer_section_heading(text)), default=None)
    rows = _answer_rows(records, raw, heading, whole_document_is_answer)
    row_indices = {i for row in rows for i in row}
    # A column requires numbered text on both sides and a visible gutter.
    # A standalone denominator with punctuation cannot establish a column.
    splits = {}
    for pg, (width, _height) in enumerate(sizes):
        boxes = [records[i][1] for i, _ in raw if records[i][0] == pg and i not in row_indices
                 and MAIN_QUESTION_MARKER.sub("", records[i][2]).strip()]
        left = [b for b in boxes if b[0] < width * .35]
        right = [b for b in boxes if b[0] > width * .45]
        if left and right:
            right_start = min(b[0] for b in right)
            if max(b[2] for b in left) < right_start:
                splits[pg] = (max(b[2] for b in left) + right_start) / 2
    for pg, (width, _height) in enumerate(sizes):
        if pg in splits or pg - 1 not in splits:
            continue
        boxes = [b for p, b, _ in records if p == pg]
        mid = width / 2
        if (any(b[0] > mid for b in boxes) and any(b[2] < mid for b in boxes)
                and not any(b[0] < mid - 15 and b[2] > mid + 15 for b in boxes)):
            splits[pg] = mid

    def position(pg, box):
        return (pg, int(pg in splits and box[0] >= splits[pg]), box[1])

    # Learn the marker margin from repeated anchors. Keep a single-question
    # document usable; a formula fragment indented inside a stem is not a marker.
    offsets = defaultdict(list)
    for index, _ in raw:
        pg, box, _ = records[index]
        if index not in row_indices:
            offsets[position(pg, box)[:2]].append(box[0])
    margins = {}
    for page_column, values in offsets.items():
        bins = Counter(round(x / 12) for x in values)
        cluster = max(bins, key=lambda value: (bins[value], -value))
        margins[page_column] = min(x for x in values if round(x / 12) == cluster)
    candidates = []
    for index, number in raw:
        pg, box, text = records[index]
        pos = position(pg, box)
        if index in row_indices or abs(box[0] - margins[pos[:2]]) <= max(12, box[3] - box[1]):
            candidates.append((pos, f"Q{number}", index))
    row_tops = {i: min(records[j][1][1] for j in row) for row in rows for i in row}
    candidates.sort(key=lambda mark: (*mark[0][:2], row_tops.get(mark[2], mark[0][2]),
                                      records[mark[2]][1][0]))
    headings = [position(pg, box) for pg, box, value in records
                if looks_like_answer_section_heading(value)]
    answer_start = min(headings) if headings and not whole_document_is_answer else None
    ordered = sorted(range(len(records)), key=lambda i: (*position(*records[i][:2]), records[i][1][0]))
    selected = {index for _pos, _qid, index in candidates}
    validate_section_numbering("\n".join(
        records[i][2] for i in ordered
        if (answer_start is None or position(*records[i][:2]) < answer_start)
        and (i in selected or question_section_type(records[i][2]) is not None)
    ))
    q_marks, a_marks = [], []
    for pos, qid, index in candidates:
        target = a_marks if answer_start and pos > answer_start else q_marks
        previous = int(target[-1][1][1:]) if target else 0
        number = int(qid[1:])
        if number <= previous:
            continue
        if line_marker_is_decimal_looking(records[index][2]) and number != previous + 1:
            continue
        target.append((pos, qid, index))
    end = (len(sizes)-1, int(len(sizes)-1 in splits), sizes[-1][1]) if sizes else (0, 0, 0)
    sections = [(position(pg, box), i) for i, (pg, box, value) in enumerate(records)
                if question_section_type(value) is not None]
    sections.sort()
    original_question_ids = {qid for _, qid, _ in q_marks}
    groups = {} if whole_document_is_answer else _calculation_rows(records, ordered)
    grid_parts = {i: [part for row in rows for part in row] for i, rows in groups.items()}
    question_rows = [row for rows in groups.values() for row in rows]
    grid_markers = [i for row in question_rows for i in row]
    grid_issues = []
    printed_numbers = {}
    if groups:
        for heading, parts in grid_parts.items():
            labels = [int(PAREN_QUESTION_MARKER.match(records[i][2])["number"]) for i in parts]
            if labels != list(range(1, len(parts)+1)):
                grid_issues.append(f"第 {records[heading][0]+1} 页计算题的小问编号不连续，请核对原卷。")
        entries = [(pos, int(qid[1:]), i) for pos, qid, i in q_marks if i not in groups]
        entries.extend((position(*records[i][:2]), None, i) for i in groups)
        entries.sort(key=lambda item: item[0])
        numbers = main_numbers([original for _, original, _ in entries])
        q_marks = []
        for (pos, original, i), number in zip(entries, numbers):
            if original is not None and original != number:
                printed_numbers[i] = original
            q_marks.append((pos, f"Q{number}", i))
    if answer_start and a_marks:
        a_marks = _recover_answer_markers(records, raw, q_marks, a_marks, position)
    tables = list(_answer_table_regions(records, sizes, splits, answer_start, whole_document_is_answer))
    if printed_numbers and (a_marks or tables):
        answer_ids = {qid for _, qid, _ in a_marks} | {f"Q{n}" for _, _, numbers in tables for n in numbers}
        if answer_ids != {qid for _, qid, _ in q_marks}:
            grid_issues.append(_GRID_ANSWER_NUMBERING_ISSUE)
            a_marks = []
            tables = []
    grid_set = set(grid_markers)
    marks = q_marks + a_marks
    retained = {i for _, _, i in marks}
    from backend.document_parsing.question_blocks import _ANSWER_BLOCK_LABEL
    landmarks = {i: "分节标题" for _, i in sections}
    landmarks.update({i: "计算题小问" for i in grid_markers})
    for pos, qid, i in marks:
        landmarks[i] = f"第 {qid[1:]} 题"
    if not whole_document_is_answer:
        inline = [(position(*records[i][:2]), i) for i in ordered if _ANSWER_BLOCK_LABEL.match(records[i][2])]
        for n, (pos, _, _) in enumerate(q_marks):
            stop = q_marks[n+1][0] if n+1 < len(q_marks) else answer_start or end
            first = next((i for where, i in inline if pos < where < stop), None)
            if first is not None:
                landmarks[first] = "题内答案起始行"
        if answer_start:
            header = next(i for i in ordered if position(*records[i][:2]) == answer_start)
            landmarks[header] = "答案标题"
    edges, cells, tables, crop_splits, body_bounds, issues = _pdf_cut_boundaries(
        original_pdf or pdf_bytes, records, rows, landmarks, splits, tables, footers, question_rows)
    source_label = "答案" if whole_document_is_answer else "试卷"
    issues = [source_label + issue if issue.startswith("第 ") else issue for issue in issues] + grid_issues
    for row in rows:
        if any(i not in retained for i in row):
            issues.append(f"答案第 {records[row[0]][0] + 1} 页有横排题号未能对应，请核对该行。")
    if not whole_document_is_answer:
        for section_idx, (start, idx) in enumerate(sections):
            if answer_start and start >= answer_start:
                break
            pg, box, title = records[idx]
            # A heading and its printed count may be separate PDF text runs.
            same_line = " ".join(records[i][2] for i in ordered
                                 if i != idx and records[i][0] == pg and records[i][1][0] >= box[2]
                                 and box[1] < (records[i][1][1] + records[i][1][3]) / 2 < box[3])
            count = _SECTION_COUNT.search(title + " " + same_line)
            if count:
                stop = sections[section_idx + 1][0] if section_idx + 1 < len(sections) else (answer_start or end)
                numbers = [qid[1:] for pos, qid, _ in q_marks if start < pos < stop]
                if idx in grid_parts:
                    numbers = [str(i+1) for i in range(len(grid_parts[idx]))]
                expected = _printed_count(count[1])
                if len(numbers) != expected:
                    label = re.split(r"[（(：:]", title, maxsplit=1)[0].strip()[:30]
                    issues.append(f"试卷第 {pg + 1} 页「{label}」标有 {expected} 题，"
                                  f"实际识别 {len(numbers)} 题（题号 {'、'.join(numbers) or '无'}）。")
    for i, n in raw:
        if i in retained:
            continue
        pg, box, value = records[i]
        pos = position(pg, box)
        in_answer = whole_document_is_answer or (answer_start is not None and pos > answer_start)
        used = ({qid for _, qid, _ in a_marks} if in_answer and not whole_document_is_answer
                else original_question_ids)
        if f"Q{n}" not in used and not line_marker_is_decimal_looking(value):
            side = "答案" if in_answer else "试卷"
            issues.append(f"{side}第 {pg + 1} 页有疑似第 {n} 题的标记，尚未确定归属。")
    return {"records": records, "ordered": ordered, "splits": splits,
            "question_marks": q_marks, "answer_marks": a_marks,
             "answer_start": answer_start, "end": end,
             "calculation_parts": grid_parts,
             "question_cells": {i: cells[i] for i in grid_set if i in cells},
             "answer_cells": {i: cell for i, cell in cells.items() if i not in grid_set},
             "printed_numbers": printed_numbers,
            "edges": edges, "sections": [pos for pos, _ in sections], "answer_tables": tables,
            "crop_splits": crop_splits, "body_bounds": body_bounds,
            "issues": list(dict.fromkeys(issues))}


def _content_stop(regions, start, next_mark):
    return next((pos for pos in regions["sections"] if start < pos < next_mark), next_mark)


def parse_pdf_question_blocks(
    regions: dict, *, separate_answer_text: str = "", source_only: bool = False,
) -> list[dict]:
    """Project question text from accepted anchors without re-detecting numbers."""
    from backend.document_parsing.question_blocks import (
        _ANSWER_BLOCK_LABEL, _printed_item_score, _parse_inline_segment, _question_type_hints_from_section_headings,
        _local_answer_blocks,
    )

    records, splits = regions["records"], regions["splits"]
    question_cells = regions.get("question_cells", {})
    calculation_parts = regions.get("calculation_parts", {})
    question_marks = regions["question_marks"]
    printed_numbers = regions.get("printed_numbers", {})
    def position(record):
        pg, box, _ = record
        return (pg, int(pg in splits and box[0] >= splits[pg]), box[1])

    def lines_between(start, stop, anchor):
        edges = regions["edges"]
        first = (*start[:2], edges.get(start, start[2]))
        last = (*stop[:2], edges.get(stop, stop[2]))
        result = [records[anchor][2]]
        for i in regions["ordered"]:
            pg, box, text = records[i]
            midpoint = (pg, position(records[i])[1], (box[1] + box[3]) / 2)
            if i != anchor and first <= midpoint < last:
                result.append(text)
        return result

    def lines_in_cell(page, cell):
        lines = []
        for i in regions["ordered"]:
            pg, (x0, y0, x1, y1), value = records[i]
            if pg == page and cell[0] <= (x0+x1)/2 < cell[2] and cell[1] <= (y0+y1)/2 < cell[3]:
                lines.append((i, value))
        return lines

    section_scores = {}
    hint_lines = [records[i][2] for i in regions["ordered"]]
    if calculation_parts:
        numbers = {i: qid[1:] for _, qid, i in question_marks}
        hint_lines = [f"{records[i][2]}\n{numbers[i]}. " if i in calculation_parts
                      else f"{numbers[i]}. " if i in numbers else records[i][2]
                      for i in regions["ordered"]]
    hints = _question_type_hints_from_section_headings(
        "\n".join(hint_lines), section_scores=section_scores)
    answers = {}
    if separate_answer_text:
        answer_section = ANSWER_HEADING.split(separate_answer_text, maxsplit=1)[-1]
        answers = {f"Q{number}": [value] for number, value in
                   _local_answer_blocks(answer_section).items()}
    for index, (pos, qid, marker) in enumerate(regions["answer_marks"]):
        stop = regions["answer_marks"][index+1][0] if index+1 < len(regions["answer_marks"]) else regions["end"]
        cell = regions["answer_cells"].get(marker)
        if cell:
            answers[qid] = [value for _, value in lines_in_cell(pos[0], cell)]
        else:
            answers[qid] = lines_between(pos, _content_stop(regions, pos, stop), marker)
    unresolved_answers = printed_numbers and answers and answers.keys() != {qid for _, qid, _ in question_marks}
    if unresolved_answers:
        answers.clear()
    blocks = []
    for index, (pos, qid, record_index) in enumerate(question_marks):
        stop = (question_marks[index+1][0] if index+1 < len(question_marks)
                else regions["answer_start"] or regions["end"])
        stop = _content_stop(regions, pos, stop)
        parts = calculation_parts.get(record_index)
        if parts:
            lines = lines_between(pos, position(records[parts[0]]), record_index)
            for part in parts:
                lines.append(records[part][2])
                lines.extend(value for i, value in lines_in_cell(records[part][0], question_cells[part])
                             if i != part)
        else:
            lines = lines_between(pos, stop, record_index)
        number = int(qid[1:])
        lines[0] = f"{number}. " + MAIN_QUESTION_MARKER.sub("", lines[0], count=1)
        if answers.get(qid):
            lines += ["【答案】", *answers[qid]]
        block = _parse_inline_segment(number, lines, {}, section_type=hints.get(str(number), ""),
                                      source_only=source_only)
        if block:
            if parts:
                block["pdf_calculation_cells"] = [
                    {"page": records[i][0]+1, "bbox": list(question_cells[i])} for i in parts
                ]
                total = calculation_total(records[record_index][2], len(parts))
                if total:
                    block["section_item_points"] = total
            if record_index in printed_numbers:
                block["pdf_printed_question_number"] = printed_numbers[record_index]
            if not parts and str(number) in section_scores and not _printed_item_score(lines[0].strip()):
                block["section_item_points"] = section_scores[str(number)]
            block["source_position"] = {"page": pos[0] + 1, "column": pos[1] + 1,
                                        "bbox": list(records[record_index][1]),
                                        "source": "pdf_layout"}
            answer_positions = []
            for i in regions["ordered"]:
                record = records[i]
                if pos < position(record) < stop and _ANSWER_BLOCK_LABEL.match(record[2]):
                    answer_positions.append({"kind": "inline", "page": record[0] + 1,
                                             "column": position(record)[1] + 1, "bbox": list(record[1])})
                    break
            for answer_pos, answer_qid, answer_index in regions["answer_marks"]:
                if answer_qid == qid:
                    answer_positions.append({"kind": "numbered", "page": answer_pos[0] + 1,
                                             "column": answer_pos[1] + 1, "bbox": list(records[answer_index][1])})
            block["answer_positions"] = answer_positions
            blocks.append(block)
    add_pdf_layout_issues(blocks, regions["issues"])
    if unresolved_answers:
        add_pdf_layout_issues(blocks, [_GRID_ANSWER_NUMBERING_ISSUE])
    return blocks


def add_pdf_layout_issues(blocks, issues):
    if blocks and issues:
        first = blocks[0]
        first["pdf_layout_issues"] = list(dict.fromkeys([*first.get("pdf_layout_issues", ()), *issues]))
        first["needs_review"] = True


def _has_answer_image_ink(page, region, covered=()):
    """Check the visible part of each embedded image outside the known crops and headings."""
    matrix = fitz.Matrix(2, 2)
    for image in page.get_image_info():
        rect = (fitz.Rect(image["bbox"]) * page.rotation_matrix) & region
        if rect.is_empty or any(box.contains(rect) for box in covered):
            continue
        pix = page.get_pixmap(matrix=matrix, clip=rect, colorspace=fitz.csGRAY, alpha=False)
        if not pix.width or not pix.height:
            continue
        remaining = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        for box in covered:
            overlap = (box * matrix).irect & pix.irect
            if not overlap.is_empty:
                remaining.paste(255, (overlap.x0 - pix.x, overlap.y0 - pix.y,
                                      overlap.x1 - pix.x, overlap.y1 - pix.y))
        if remaining.getextrema()[0] < 248:
            return True
    return False


def extract_pdf_question_images(
    pdf_bytes: bytes | fitz.Document, question_blocks: list, *, scale: float = 2.0,
    top_padding_pt: float = 6.0, bottom_padding_pt: float = 10.0,
    jpeg_quality: int = 88, include_answer: bool = True,
    layout_pages: dict | None = None,
    whole_document_is_answer: bool = False,
    answer_table_numbers: set[int] | None = None,
    question_regions: dict | None = None,
    crop_positions: dict | None = None,
    unassigned_image_pages: set[int] | None = None,
) -> dict[str, dict[str, bytes | None]]:
    """Crop in page/column reading order, using embedded or existing OCR boxes.

    OCR text locates regions only. Every returned semantic asset comes from the
    original page pixels. Missing/ambiguous markers are omitted for the caller
    to reject instead of silently analysing an incomplete question.

    The legacy padding arguments are accepted for existing callers. The shared
    layout fixes both sides of each crop at a verified gap on the original page.

    ``whole_document_is_answer`` treats the entire document as the answer
    region (a separately supplied answer file): every numbered marker anchors
    an answer-region crop returned under ``"question"``. ``answer_table_numbers``
    is an optional out-channel filled with every question number found in a
    recognized 题号/答案 table row, so the caller can detect numbering
    mismatches between paper and answer file. For a separate answer PDF,
    ``unassigned_image_pages`` collects one-based page numbers for review.
    """
    ids = {str(b.get("question_id") or "").lstrip("Qq"): str(b.get("question_id"))
           for b in question_blocks if b.get("question_id")}
    with open_pdf(pdf_bytes) as doc:
        if not len(doc):
            return {}
        regions = question_regions or locate_pdf_question_regions(
            pdf_bytes, layout_pages=layout_pages, whole_document_is_answer=whole_document_is_answer,
        )
        records, splits = regions["records"], regions["splits"]
        answer_start, end = regions["answer_start"], regions["end"]
        question_end = answer_start or end
        q_marks = regions["question_marks"]
        a_marks = regions["answer_marks"]
        cells = regions["answer_cells"]
        edges = regions["edges"]
        positions = crop_positions if crop_positions is not None else {}

        def remember(qid, kind, pg, rect):
            positions.setdefault(qid, {}).setdefault(kind, []).append(
                {"page": pg + 1, "bbox": list(rect)})

        def position(pg, box):
            return (pg, int(pg in splits and box[0] >= splits[pg]), box[1])

        def crops(start, stop, qid, kind, marker=None, *, uncertain_continuation=False):
            cell = cells.get(marker)
            if cell:
                clip = fitz.Rect(cell) & regions["body_bounds"].get(start[0], doc[start[0]].rect)
                remember(qid, kind, start[0], clip)
                return _clip_image(start[0], clip)
            images = []
            for pg in range(start[0], stop[0]+1):
                page = doc[pg]
                bounds = ((0, regions["crop_splits"][pg], page.rect.width)
                          if pg in splits else (0, page.rect.width))
                for col in range(len(bounds)-1):
                    if (pg, col) < start[:2] or (pg, col) > stop[:2]:
                        continue
                    y0 = edges[start] if (pg, col) == start[:2] else 0
                    y1 = edges[stop] if (pg, col) == stop[:2] and stop != end else page.rect.height
                    if y1 <= y0:
                        continue
                    clip = fitz.Rect(bounds[col], y0, bounds[col+1], y1) & regions["body_bounds"].get(pg, page.rect)
                    if clip.is_empty:
                        continue
                    if pg > start[0] and uncertain_continuation and _has_answer_image_ink(page, clip):
                        # With a missing answer number the next page's image can belong to either question.
                        continue
                    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
                    picture = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    from PIL import ImageChops
                    if ImageChops.difference(picture, Image.new("RGB", picture.size, "white")).getbbox():
                        images.append(picture)
                        remember(qid, kind, pg, clip)
            if not images:
                return None
            output = io.BytesIO()
            _stack_images(images).save(output, format="JPEG", quality=jpeg_quality)
            return output.getvalue()

        def _clip_image(pg, rect):
            page = doc[pg]
            clip = fitz.Rect(rect) & page.rect
            if clip.is_empty or clip.height <= 1:
                return None
            pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
            picture = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            from PIL import ImageChops
            if not ImageChops.difference(picture, Image.new("RGB", picture.size, "white")).getbbox():
                return None
            output = io.BytesIO()
            picture.save(output, format="JPEG", quality=jpeg_quality)
            return output.getvalue()


        answers = {qid: crops(pos, _content_stop(regions, pos, a_marks[i+1][0] if i+1 < len(a_marks) else end),
                              qid, "answer", marker)
                   for i, (pos, qid, marker) in enumerate(a_marks)
                   if qid[1:] in ids} if include_answer else {}
        questions = {}
        missing_numbers = set()
        if whole_document_is_answer and unassigned_image_pages is not None:
            located = {qid[1:] for _, qid, _ in q_marks}
            located.update(str(n) for _, _, numbers in regions["answer_tables"] for n in numbers)
            missing_numbers = {int(n) for n in ids.keys() - located if n.isdecimal()}
        from backend.document_parsing.question_blocks import _ANSWER_BLOCK_LABEL
        for index, (start, qid, marker) in enumerate(q_marks):
            if qid[1:] not in ids:
                continue
            stop = q_marks[index+1][0] if index+1 < len(q_marks) else question_end
            stop = _content_stop(regions, start, stop)
            inline = [position(pg, box) for pg, box, value in records
                      if start < position(pg, box) < stop and _ANSWER_BLOCK_LABEL.match(value)]
            boundary = min(inline) if inline and not whole_document_is_answer else stop
            next_number = int(q_marks[index+1][1][1:]) if index+1 < len(q_marks) else math.inf
            gap = any(int(qid[1:]) < n < next_number for n in missing_numbers)
            questions[qid] = crops(start, boundary, qid, "question", marker, uncertain_continuation=gap)
            if include_answer and boundary < stop:
                numbered_parts = positions.setdefault(qid, {}).pop("answer", [])
                content = crops(boundary, stop, qid, "answer")
                positions[qid].setdefault("answer", []).extend(numbered_parts)
                if content and answers.get(qid):
                    output = io.BytesIO()
                    _stack_images([Image.open(io.BytesIO(content)), Image.open(io.BytesIO(answers[qid]))]).save(
                        output, format="JPEG", quality=jpeg_quality,
                    )
                    content = output.getvalue()
                if content:
                    answers[qid] = content
        # 题号/答案表格里没有题号行首标记，整表裁图按行内题号补齐。
        for pg, clip, numbers in regions["answer_tables"]:
            if answer_table_numbers is not None:
                answer_table_numbers.update(numbers)
            image = _clip_image(pg, clip)
            if image is None:
                continue
            target = questions if whole_document_is_answer else answers
            for number in numbers:
                qid = ids.get(str(number))
                if qid and target.get(qid) is None:
                    target[qid] = image
                    remember(qid, "question" if whole_document_is_answer else "answer", pg, clip)
        if unassigned_image_pages is not None:
            covered = defaultdict(list)
            for entry in positions.values():
                for part in entry.get("question", ()):
                    covered[part["page"] - 1].append(fitz.Rect(part["bbox"]))
            for pg, box, text in records:
                if looks_like_answer_section_heading(text):
                    covered[pg].append(fitz.Rect(box))
            for pg, page in enumerate(doc):
                if _has_answer_image_ink(page, regions["body_bounds"].get(pg, page.rect), covered[pg]):
                    unassigned_image_pages.add(pg + 1)
        return {qid: {"question": content, "answer": answers.get(qid)}
                for qid, content in questions.items() if content}
