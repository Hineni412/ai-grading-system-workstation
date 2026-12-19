"""Physical pages shared by the paper editor, PDF download and answer sheet."""

from __future__ import annotations

import re
from contextlib import ExitStack
from dataclasses import dataclass, field

import fitz

from integration.result_cache import ResultCache
from .print_jobs import choice_rows
from .print_settings import PDF_LOCK

from .paper_docx_exporter import _section_index_label
from .print_layout import MM, EDITIONS, geometry, group_heading, header_info, prepare_paper, student_fields
from .print_tiles import render_tiles

_TILES = ResultCache(12, max_bytes=48 * 1024 * 1024)
INK = (.10,) * 3
GRAY = (.36,) * 3


def _text(page, x, y, width, value, size=10, *, center=False, bold=False, color=INK, vertical=False):
    runs = re.findall(r"[ -~]+|[^ -~]+", str(value).replace("\n", " "))
    parts = []
    for part in runs:
        font = ("hebo" if bold else "helv") if part.isascii() else "china-s"
        parts.append((part, font, fitz.get_text_length(part, fontname=font, fontsize=1)))
    units = sum(p[2] for p in parts) or 1
    size = min(size, width / units)
    offset = (width - units * size) / 2 if center else 0
    for part, font, length in parts:
        origin = (x, y - offset) if vertical else (x + offset, y)
        page.insert_text(origin, part, fontname=font, fontsize=size, color=color, rotate=90 if vertical else 0,
                         render_mode=2 if bold else 0, border_width=.026)
        offset += size * length


def _wrap(text, width, size):
    for para in text.splitlines():
        count = max(1, int(width / size))
        while para:
            yield para[:count]
            para = para[count:]


def _grid(page, x, y, w, labels, row_h=17):
    col = w / len(labels)
    page.draw_rect((x, y, x + w, y + 2 * row_h), width=.55)
    page.draw_line((x, y + row_h), (x + w, y + row_h), width=.45)
    for i, label in enumerate(labels):
        if i:
            page.draw_line((x + col * i, y), (x + col * i, y + 2 * row_h), width=.45)
        _text(page, x + col * i + 2, y + row_h * .72, col - 4, label, 9, center=True)
    if labels[0] == "题号":
        _text(page, x, y + row_h * 1.72, col, "得分", 9, center=True)


class _Pages:
    def __init__(self, pdf, draft, spec, edition):
        self.pdf, self.draft, self.spec = pdf, draft, spec
        self.sheet = edition == "sheet"
        self.teacher = edition == "teacher"
        self.name = EDITIONS[edition]
        self.title = draft.title or "数学试卷"
        self.fonts = [v * .75 for v in spec["fonts"]]
        page = geometry(spec, edition)
        self.w, self.h, self.cols = page.width * MM, page.height * MM, page.columns
        self.seal, self.margin = page.seal * MM, page.margin * MM
        self.cw = page.column_width * MM
        self.top, self.bottom = page.top * MM, self.h - page.bottom * MM
        self.regions = []
        self.n = 0
        self.advance()

    def advance(self):
        col = self.n % self.cols
        self.n += 1
        self.x = self.seal + self.margin + col * (self.cw + 2 * self.margin)
        self.y = self.top
        if col == 0:
            self.page = self.pdf.new_page(width=self.w, height=self.h)
            self.regions.append([])
            if self.seal:
                x = self.seal - 4
                self.page.draw_line((x, 18), (x, self.h - 18), width=.65, dashes="[4 4] 0")
                for i, char in enumerate("密封线内请勿答题"):
                    _text(self.page, x - 14, self.h * (.19 + i * .09), 11, char, 10)
                _text(self.page, 29, self.h - 40, self.h - 80, student_fields(self.spec),
                      10, center=True, vertical=True)
        if self.sheet:
            for x in (self.x - 10, self.x + self.cw + 3):
                for y in (self.top - 12, self.bottom + 5):
                    self.page.draw_rect((x, y, x + 7, y + 7), fill=(0,), width=0)

    def mark(self, qid, y, *, offset=0, width=None):
        self.regions[-1].append(dict(id=qid, x=100 * (self.x + offset) / self.w,
                                     y=100 * y / self.h, width=100 * (width or self.cw) / self.w,
                                     height=100 * (self.y - y) / self.h))

    def finish(self):
        if self.spec.get("page_identity"):
            return  # Scannable copies are stamped with their own per-page footer.
        for i in range(self.n):
            page = self.pdf[i // self.cols]
            x = self.seal + self.margin + i % self.cols * (self.cw + self.margin * 2)
            _text(page, x, self.h - 23, self.cw, f"{self.title}    {self.name}    第 {i+1} 页 / 共 {self.n} 页",
                  9, center=True, color=GRAY)

    def header(self, groups, total):
        p, x, w, y = self.page, self.x, self.cw, self.y
        title, meta = self.fonts[:2]
        label = self.title + (" · " + self.name if self.sheet or self.teacher else "")
        y += title
        _text(p, x, y, w, label, title, center=True, bold=True)
        if self.draft.header_text:
            y += meta + 6
            _text(p, x, y, w, self.draft.header_text, meta, center=True)
        if self.sheet:
            y += 15
            p.draw_rect((x + w * .67, y, x + w, y + 48), width=.75, dashes="[3 3] 0")
            _text(p, x + w * .67, y + 27, w * .33, "条形码粘贴区", 10, center=True)
            _text(p, x, y + 14, w * .62, "班级 __________   姓名 __________", meta)
            _text(p, x, y + 39, w * .62, "考号 __________________________", meta)
            y += 65
            _text(p, x, y, w, "请用 2B 铅笔填涂选择题，其余题目在指定区域内作答。请勿折叠或涂改定位标记。", 9)
        else:
            info = header_info(self.spec, total)
            if info:
                y += meta + 6
                _text(p, x, y, w, info, meta, center=True)
            fields = student_fields(self.spec)
            if fields and not self.seal:
                y += meta + 10
                _text(p, x, y, w, fields, meta, center=True)
            if not self.teacher and groups[0][0] and not self.spec.get("answer_key"):
                y += 11
                labels = [_section_index_label(i) for i in range(len(groups))]
                _grid(p, x, y, w, ["题号", *labels, "总分"])
                y += 35
        for line in _wrap(self.spec["notes"], w, 9.5):
            if y + 36 > self.bottom:
                self.y = y
                self.mark(0, self.top)
                self.advance()
                p, x, y = self.page, self.x, self.y
            y += 15
            _text(p, x, y, w, line, 9.5)
        y += 10
        p.draw_line((x, y), (x + w, y), width=1.3)
        p.draw_line((x, y + 3), (x + w, y + 3), width=.45)
        self.y = y + 14
        self.mark(0, self.top)

    def heading(self, index, title, group, first_height):
        if not title:
            return
        psize = self.fonts[2]
        height = max(39, psize + 16)
        if self.y + height + first_height > self.bottom and self.y > self.top:
            self.advance()
        left = 0
        if not self.teacher and not self.sheet and not self.spec.get("answer_key"):
            _grid(self.page, self.x, self.y, 78, ["得分", "评卷人"], 15)
            left = 87
        label = group_heading(index, title, group)
        _text(self.page, self.x + left, self.y + height / 2 + psize / 3 - 3,
              self.cw - left, label, psize, bold=True)
        self.y += height

    def continuation(self, number):
        self.advance()
        _text(self.page, self.x, self.y + 9, self.cw, f"第 {number} 题（续）", 9, color=GRAY)
        self.y += 16

    def question(self, number, row, tiles, *, key=False):
        gap = row["space"] if not self.teacher and not key else 0
        content = sum(t[-1] for t in tiles)
        if self.y > self.top and self.y + content + gap > self.bottom and (
            content + gap <= self.bottom - self.top or self.y + tiles[0][-1] > self.bottom
        ):
            self.advance()
        for i, (src, page_num, clip, answer, height) in enumerate(tiles):
            if self.y + height > self.bottom + .1:
                if i:
                    self.continuation(number)
                else:
                    self.advance()
            y = self.y
            if answer and not key:
                self.page.draw_rect((self.x, y, self.x + self.cw, y + height - 3),
                                    fill=(.95,) * 3, width=0)
            if height > self.bottom - y + .1:
                raise ValueError("题目内容超出版心")
            self.page.show_pdf_page(fitz.Rect(self.x, y, self.x + self.cw, y + clip.height), src, page_num, clip=clip)
            self.y += height
            self.mark(row["id"], y)
        while gap > .1:
            if self.bottom - self.y < 1:
                self.continuation(number)
            y = self.y
            delta = min(gap, self.bottom - self.y)
            gap -= delta
            self.y += delta
            self.mark(row["id"], y)
        self.y += 6

    def sheet_group(self, group, stems, bounds):
        i = 0
        while i < len(group):
            number, row = group[i]
            kind = row["kind"]
            if kind == "解答题":
                height = max(92, row["space"] + 28)
                if self.y + min(height, self.bottom - self.top) > self.bottom and self.y > self.top:
                    self.advance()
                first = True
                while height > 0:
                    y = self.y
                    h = min(height, self.bottom - y)
                    if 0 < height - h < 55:
                        h -= 55
                    self.y += h
                    self.page.draw_rect((self.x, y, self.x + self.cw, self.y), width=.65)
                    label = f"{number}." + (f"（{row['score']:g}分）" if row['score'] else "")
                    _text(self.page, self.x + 7, y + 16, self.cw - 14, label if first else label + "（续）", 11)
                    if first:
                        for page_no in bounds[number]:
                            images = stems[page_no].get_image_info(xrefs=True)
                            if images and images[0]["xref"]:
                                w = min(self.cw * .4, 145 * row["settings"].get("scale", 100) / 100)
                                self.page.insert_image((self.x + self.cw - w - 8, y + 10,
                                                        self.x + self.cw - 8, min(self.y - 9, y + 160)),
                                                       stream=stems.extract_image(images[0]["xref"])["image"])
                                break
                    self.mark(row["id"], y)
                    self.y += 9
                    first = False
                    height -= h
                    if height > .1:
                        self.advance()
                    else:
                        break
                i += 1
                continue
            choice = kind == "选择题"
            columns = max(1, int(self.cw / (112 if choice else 170)))
            w = self.cw / columns
            h = 25 if choice else 36
            if self.y + h > self.bottom:
                self.advance()
            top = self.y
            self.y += h
            for col in range(columns):
                if i >= len(group) or group[i][1]["kind"] != kind:
                    break
                num, q = group[i]
                x = self.x + col * w
                _text(self.page, x + 2, top + 15, 21, f"{num}.", 10, bold=True)
                if choice:
                    for j, ch in enumerate("ABCD"):
                        left = x + 24 + j * 21
                        self.page.draw_rect((left, top + 5, left + 14, top + 17), width=.55)
                        _text(self.page, left, top + 14, 14, ch, 9, center=True)
                else:
                    self.page.draw_line((x + 23, top + 21), (x + w - 12, top + 21), width=.6)
                self.mark(q["id"], top, offset=w * col, width=w)
                i += 1
        self.y += 10


def _parts(doc, pages, answer):
    for page_num in pages:
        page = doc[page_num]
        marks = [fitz.Rect(bbox) for kind, bbox in page.get_bboxlog() if kind != "ignore-text"]
        if marks:
            clip = page.rect
            clip.y1 = min(clip.y1, max(box.y1 for box in marks) + 5)
            yield doc, page_num, clip, answer, clip.height + (5 if answer else 2)


def _place(pages, groups, stems, bounds, solutions, answers):
    key = pages.spec.get("answer_key")
    for idx, (heading, group) in enumerate(groups):
        tiles = {}
        if not pages.sheet:
            for num, q in group:
                tiles[num] = list(_parts(stems, bounds[num], False))
                if not tiles[num]:
                    raise ValueError("题干为空")
                if pages.teacher:
                    tiles[num].extend(_parts(solutions, answers[num], True))
        first, row = group[0]
        need = (100 if row["kind"] == "解答题" else 36) if pages.sheet else (
            sum(t[-1] for t in tiles[first]) + (0 if pages.teacher else row["space"]))
        pages.heading(idx, heading, group, min(need, pages.bottom - pages.top - 45))
        if pages.sheet:
            pages.sheet_group(group, stems, bounds)
        else:
            for numbers in choice_rows(group, pages.spec):
                if pages.y + 44 > pages.bottom:
                    pages.advance()
                _grid(pages.page, pages.x, pages.y, pages.cw, numbers)
                pages.y += 42
            for number, q in group:
                pages.question(number, q, tiles[number])
    if key:
        pages.advance()
        pages.y += pages.fonts[0]
        _text(pages.page, pages.x, pages.y, pages.cw, "答案", pages.fonts[0], center=True, bold=True)
        pages.y += 12
        for idx, (heading, group) in enumerate(groups):
            if heading:
                if pages.y + 70 > pages.bottom:
                    pages.advance()
                pages.y += pages.fonts[2] + 6
                _text(pages.page, pages.x, pages.y, pages.cw, f"{_section_index_label(idx)}、{heading}答案",
                      pages.fonts[2], bold=True)
                pages.y += 8
            for number, q in group:
                tiles = list(_parts(solutions, answers[number], True))
                if not tiles:
                    raise ValueError("解析为空")
                pages.question(number, q, tiles, key=True)


@dataclass
class _Plan:
    draft: object
    spec: dict
    edition: str
    groups: list
    rows: list
    fragments: dict = field(default_factory=dict)


def compose_pdfs(inputs, root, *, compiler=None, check_cancelled=None):
    """Only share typesetting for matching paper dimensions and fonts. Keep each
    student's page breaks, title, answers and PDF resources independent."""
    batches = {}
    plans = []
    for draft, spec, questions, edition in inputs:
        groups, rows = prepare_paper(draft, spec, questions)
        page = geometry(spec, edition)
        plan = _Plan(draft, spec, edition, groups, rows)
        plans.append(plan)
        for answer in (False, True):
            if answer and edition != "teacher" and not spec.get("answer_key"):
                continue
            key = (page.column_width, page.tile_height, tuple(spec["fonts"]), answer)
            batches.setdefault(key, []).append(plan)

    # Independent Tectonic processes can run concurrently for a training batch.
    # Serialize only PyMuPDF work, including preview rendering and QR stamping.
    compiled = []
    for (width, height, fonts, answer), batch in batches.items():
        combined = [row for plan in batch for row in plan.rows]
        blob, ranges = render_tiles(combined, root, width, height, fonts, answer, _TILES,
                                    compiler=compiler, check_cancelled=check_cancelled)
        compiled.append((batch, answer, blob, ranges))
    with PDF_LOCK, ExitStack() as stack:
        for batch, answer, blob, ranges in compiled:
            source = stack.enter_context(fitz.open(stream=blob, filetype="pdf"))
            if not ranges or ranges[-1][-1] + 1 != len(source):
                raise ValueError("试卷分页信息不完整")
            occurrences = iter(ranges)
            for plan in batch:
                plan.fragments[answer] = source, {n: next(occurrences) for n, _ in plan.rows}

        result = []
        for plan in plans:
            if check_cancelled:
                check_cancelled()
            with fitz.open() as pdf:
                pages = _Pages(pdf, plan.draft, plan.spec, plan.edition)
                pages.header(plan.groups, sum(q["score"] for _, q in plan.rows))
                _place(pages, plan.groups, *plan.fragments[False], *plan.fragments.get(True, (None, {})))
                pages.finish()
                result.append((pdf.tobytes(garbage=3, deflate=True), pages.regions))
        return result


def compose_print(draft, spec, questions, root, edition, *, compiler=None):
    return compose_pdfs([(draft, spec, questions, edition)], root, compiler=compiler)[0]
