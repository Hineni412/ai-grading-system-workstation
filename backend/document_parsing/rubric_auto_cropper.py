import io
import os
import re

import fitz  # PyMuPDF — module-level so helper functions can reference it
from PIL import Image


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

def extract_pdf_images(pdf_bytes: bytes) -> list[bytes]:
    import fitz
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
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


def locate_pdf_question_regions(pdf_bytes: bytes, *, layout_pages: dict | None = None,
                                whole_document_is_answer: bool = False) -> dict:
    """Locate once; text ownership and pixel crops use these same page positions."""
    from collections import Counter
    from question_bank.importers.batch_importer import (
        _MAIN_QUESTION_MARKER, _looks_like_answer_section_heading,
        _line_marker_is_decimal_looking,
    )
    from question_bank.parsers.type_detector import question_section_type, validate_section_numbering

    records, sizes = [], []
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        for pg, page in enumerate(doc):
            sizes.append((page.rect.width, page.rect.height))
            supplied = (layout_pages or {}).get(pg, (layout_pages or {}).get(str(pg)))
            if supplied:
                for item in supplied:
                    box = tuple(float(v) for v in item.get("bbox", ()))
                    if len(box) != 4:
                        continue
                    if max(box) <= 1.01:
                        box = (box[0]*page.rect.width, box[1]*page.rect.height,
                               box[2]*page.rect.width, box[3]*page.rect.height)
                    records.append((pg, box, str(item.get("text") or "").strip()))
            else:
                for block in page.get_text("dict")["blocks"]:
                    for line in block.get("lines", []):
                        records.append((pg, tuple(line["bbox"]),
                                        "".join(s["text"] for s in line["spans"]).strip()))
    raw = [(index, int(m.group("number"))) for index, (_, _, value) in enumerate(records)
           if (m := _MAIN_QUESTION_MARKER.match(value)) and 1 <= int(m.group("number")) <= 99]
    # A column requires numbered text on both sides and a visible gutter.
    # A standalone denominator with punctuation cannot establish a column.
    splits = {}
    for pg, (width, _height) in enumerate(sizes):
        boxes = [records[i][1] for i, _ in raw if records[i][0] == pg
                 and _MAIN_QUESTION_MARKER.sub("", records[i][2]).strip()]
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
    margins = {}
    for column in (0, 1):
        offsets = [records[i][1][0] - (splits[records[i][0]] if column else 0)
                   for i, _ in raw if position(*records[i][:2])[1] == column]
        if offsets:
            bins = Counter(round(x / 12) for x in offsets)
            cluster = max(bins, key=lambda value: (bins[value], -value))
            margins[column] = min(x for x in offsets if round(x / 12) == cluster)
    candidates = []
    for index, number in raw:
        pg, box, text = records[index]
        pos = position(pg, box)
        offset = box[0] - (splits[pg] if pos[1] else 0)
        if abs(offset - margins[pos[1]]) <= max(12, box[3] - box[1]):
            candidates.append((pos, f"Q{number}", index))
    candidates.sort()
    headings = [position(pg, box) for pg, box, value in records
                if _looks_like_answer_section_heading(value)]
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
        if _line_marker_is_decimal_looking(records[index][2]) and number != previous + 1:
            continue
        target.append((pos, qid, index))
    end = (len(sizes)-1, int(len(sizes)-1 in splits), sizes[-1][1]) if sizes else (0, 0, 0)
    return {"records": records, "ordered": ordered, "splits": splits,
            "question_marks": q_marks, "answer_marks": a_marks,
            "answer_start": answer_start, "end": end}


def parse_pdf_question_blocks(regions: dict, *, separate_answer_text: str = "") -> list[dict]:
    """Project question text from accepted anchors without re-detecting numbers."""
    from backend.document_parsing.question_blocks import (
        _ANSWER_BLOCK_LABEL, _parse_inline_segment, _question_type_hints_from_section_headings,
        _local_answer_blocks, _local_answer_section_text,
    )
    from question_bank.importers.batch_importer import _MAIN_QUESTION_MARKER

    records, splits = regions["records"], regions["splits"]
    def position(record):
        pg, box, _ = record
        return (pg, int(pg in splits and box[0] >= splits[pg]), box[1])

    def lines_between(start, stop):
        return [records[i][2] for i in regions["ordered"] if start <= position(records[i]) < stop]

    hints = _question_type_hints_from_section_headings("\n".join(records[i][2] for i in regions["ordered"]))
    answers = {}
    if separate_answer_text:
        answers = {f"Q{number}": [value] for number, value in
                   _local_answer_blocks(_local_answer_section_text(separate_answer_text)).items()}
    for index, (pos, qid, _record) in enumerate(regions["answer_marks"]):
        stop = regions["answer_marks"][index+1][0] if index+1 < len(regions["answer_marks"]) else regions["end"]
        answers[qid] = lines_between(pos, stop)
    blocks = []
    for index, (pos, qid, record_index) in enumerate(regions["question_marks"]):
        stop = (regions["question_marks"][index+1][0] if index+1 < len(regions["question_marks"])
                else regions["answer_start"] or regions["end"])
        lines = lines_between(pos, stop)
        if not lines:
            continue
        number = int(qid[1:])
        lines[0] = f"{number}. " + _MAIN_QUESTION_MARKER.sub("", lines[0], count=1)
        if answers.get(qid):
            lines += ["【答案】", *answers[qid]]
        block = _parse_inline_segment(number, lines, {}, section_type=hints.get(str(number), ""))
        if block:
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
    return blocks


def extract_pdf_question_images(
    pdf_bytes: bytes, question_blocks: list, *, scale: float = 2.0,
    top_padding_pt: float = 6.0, bottom_padding_pt: float = 10.0,
    jpeg_quality: int = 88, include_answer: bool = True,
    layout_pages: dict | None = None,
    whole_document_is_answer: bool = False,
    answer_table_numbers: set[int] | None = None,
    question_regions: dict | None = None,
) -> dict[str, dict[str, bytes | None]]:
    """Crop in page/column reading order, using embedded or existing OCR boxes.

    OCR text locates regions only. Every returned semantic asset comes from the
    original page pixels. Missing/ambiguous markers are omitted for the caller
    to reject instead of silently analysing an incomplete question.

    ``whole_document_is_answer`` treats the entire document as the answer
    region (a separately supplied answer file): every numbered marker anchors
    an answer-region crop returned under ``"question"``. ``answer_table_numbers``
    is an optional out-channel filled with every question number found in a
    recognized 题号/答案 table row, so the caller can detect numbering
    mismatches between paper and answer file.
    """
    ids = {str(b.get("question_id") or "").lstrip("Qq"): str(b.get("question_id"))
           for b in question_blocks if b.get("question_id")}
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        if not len(doc):
            return {}
        regions = question_regions or locate_pdf_question_regions(
            pdf_bytes, layout_pages=layout_pages, whole_document_is_answer=whole_document_is_answer,
        )
        records, splits = regions["records"], regions["splits"]
        answer_start, end = regions["answer_start"], regions["end"]
        question_end = answer_start or end
        q_marks = [(pos, qid) for pos, qid, _ in regions["question_marks"] if qid in ids.values()]
        a_marks = [(pos, qid) for pos, qid, _ in regions["answer_marks"] if qid in ids.values()]

        def position(pg, box):
            return (pg, int(pg in splits and box[0] >= splits[pg]), box[1])

        def crops(start, stop):
            images = []
            for pg in range(start[0], stop[0]+1):
                page = doc[pg]
                bounds = (0, splits[pg], page.rect.width) if pg in splits else (0, page.rect.width)
                for col in range(len(bounds)-1):
                    if (pg, col) < start[:2] or (pg, col) > stop[:2]:
                        continue
                    y0 = max(0, start[2] - top_padding_pt) if (pg, col) == start[:2] else 0
                    y1 = max(0, stop[2] - top_padding_pt) if (pg, col) == stop[:2] and stop != end else page.rect.height
                    if y1 <= y0:
                        continue
                    clip = fitz.Rect(bounds[col], y0, bounds[col+1], y1)
                    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False)
                    picture = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                    from PIL import ImageChops
                    if ImageChops.difference(picture, Image.new("RGB", picture.size, "white")).getbbox():
                        images.append(picture)
            if not images:
                return None
            output = io.BytesIO()
            _stack_images(images).save(output, format="JPEG", quality=jpeg_quality)
            return output.getvalue()

        def collect(marks, stop):
            from collections import Counter
            counts = Counter(qid for _, qid in marks)
            return {qid: crops(pos, marks[i+1][0] if i+1 < len(marks) else stop)
                    for i, (pos, qid) in enumerate(marks) if counts[qid] == 1}

        def _clip_image(pg, rect):
            page = doc[pg]
            clip = fitz.Rect(
                rect[0] - 4, rect[1] - top_padding_pt,
                rect[2] + 4, rect[3] + 6,
            ) & page.rect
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

        def _answer_table_regions():
            """答案区里的“题号/答案”表格：[(page_idx, clip_bbox, [numbers])]。

            两种记录形态：MinerU 布局里整表是一条 markdown 记录；
            文字层 PDF 里每个单元格是一条行记录，需按行高对齐拼行。
            没有答案区且整篇不是答案文件时，题号表可能是试卷自带的
            空白答题表，不能当答案裁图。
            """
            if answer_start is None and not whole_document_is_answer:
                return
            for pg, box, value in records:
                if answer_start is not None and position(pg, box) < answer_start:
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
                        if p == pg and b != box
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
                        if p == pg and b[1] > box[3]
                        and re.match(r"^答\s*案", str(v).strip())
                    ]
                    if not below:
                        continue
                    answer_box = min(below, key=lambda b: b[1])
                    bottom = max(
                        b[3] for p, b, v in records
                        if p == pg
                        and answer_box[1] <= (b[1] + b[3]) / 2 <= answer_box[3]
                    )
                    page = doc[pg]
                    bounds = (
                        (0, splits[pg], page.rect.width)
                        if pg in splits
                        else (0, page.rect.width)
                    )
                    x0, x1 = bounds[0], bounds[-1]
                    for col in range(len(bounds) - 1):
                        if bounds[col] <= box[0] < bounds[col + 1]:
                            x0, x1 = bounds[col], bounds[col + 1]
                            break
                    regions_clip = (x0, box[1], x1, bottom)
                yield pg, regions_clip, numbers

        answers = collect(a_marks, end) if include_answer else {}
        questions = {}
        from backend.document_parsing.question_blocks import _ANSWER_BLOCK_LABEL
        for index, (start, qid) in enumerate(q_marks):
            stop = q_marks[index+1][0] if index+1 < len(q_marks) else question_end
            inline = [position(pg, box) for pg, box, value in records
                      if start < position(pg, box) < stop and _ANSWER_BLOCK_LABEL.match(value)]
            boundary = min(inline) if inline and not whole_document_is_answer else stop
            questions[qid] = crops(start, boundary)
            if include_answer and boundary < stop:
                content = crops(boundary, stop)
                if content and answers.get(qid):
                    output = io.BytesIO()
                    _stack_images([Image.open(io.BytesIO(content)), Image.open(io.BytesIO(answers[qid]))]).save(
                        output, format="JPEG", quality=jpeg_quality,
                    )
                    content = output.getvalue()
                answers[qid] = content
        # 题号/答案表格里没有题号行首标记，整表裁图按行内题号补齐。
        for pg, clip, numbers in _answer_table_regions():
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
        return {qid: {"question": content, "answer": answers.get(qid)}
                for qid, content in questions.items() if content}
