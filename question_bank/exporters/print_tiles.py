"""Render a sequence of independent question fragments with the offline maths engine."""

from __future__ import annotations

import hashlib
import re
import tempfile
from pathlib import Path

from question_bank.personalized_papers import latex_render as lr

from .latex_layout import MACROS, TABLE_PROBE_MACROS, PaperLatexLayout, asset_info_path, escape_text, image_tex, table_choices
from .print_figures import figure_size, option_grid
from .print_layout import paper_blocks


def _size(px):
    return rf"\fontsize{{{px * .75:.2f}pt}}{{{px * 1.4:.2f}pt}}\selectfont "


class _ColumnLayout(PaperLatexLayout):
    # Keep only small inline symbols in the stem, as in the native Word layout.
    inline_image_limit_mm = 8

    def __init__(self, width, height, fonts, choices):
        super().__init__(choices)
        self.line_width = width
        self.max_height = height
        self.fonts = fonts
        self.row = {}

    def _prompt_figure(self, info, drawing=None):
        # Older asset paths resolve by filename. Their fallback width is based
        # on pixels, even when the original Word drawing has a physical width.
        if self.mode == "question" and drawing is not None:
            extent = drawing.find(".//{*}extent")
            if extent is not None and int(extent.get("cx", 0)) > 0:
                width = int(extent.get("cx")) / lr.EMU_PER_MM
                return info[0], width, width / info[3], info[3]
        return info

    def _options(self, grid, root):
        rows = []
        for index in range(0, 4, grid.columns):
            cells = []
            for i in range(index, index + grid.columns):
                asset, w, h = grid.pictures[i]
                path, _, _, ratio = asset_info_path(asset, root)
                picture = image_tex((path, w, h, ratio), height=h + .05)
                cells.append(
                    rf"\makebox[{self.line_width / grid.columns - .1:.3f}mm][l]{{"
                    rf"\makebox[{grid.label_mm:.3f}mm][c]{{{escape_text(grid.labels[i])}}}"
                    r"\raisebox{\dimexpr.35em-.5\height\relax}{" + picture + "}}")
            rows.append(r"\noindent" + "".join(cells) + r"\par")
        return r"\vspace{1mm}" + r"\vspace{2mm}".join(rows)

    def question_entries(self, blocks, *, data_root, number=0):
        grid = None
        if self.mode == 'question':
            blocks, grid = option_grid(blocks, data_root, self.row, self.line_width,
                                       self.max_height, self.fonts[4] * .75)
        entries = super().question_entries(blocks, data_root=data_root, number=number)
        if self.mode == "answer":
            return entries
        if grid:
            entries.append(("option", self._options(grid, data_root), None))
        return [(k, "{" + _size(self.fonts[4]) + body + "}" if k == "option" else body, info)
                for k, body, info in entries]

    def _block_images(self, prefix, images, number, answer_lines, last):
        position = "beside"
        drawings = []
        for path, w, h, ratio in images:
            if self.mode == "question":
                position, w, h = figure_size(self.row, w, ratio, self.line_width, self.max_height, path)
            drawings.append((path, w, h, ratio))
        if position == "beside" and prefix and len(drawings) == 1:
            width = min(self.line_width * .45, drawings[0][1])
            group = (
                rf"\noindent\begin{{minipage}}[t]{{{self.line_width-width-5:.2f}mm}}\vspace{{0pt}}"
                + prefix + r"\end{minipage}\hfill"
                + rf"\begin{{minipage}}[t]{{{width:.2f}mm}}\vspace{{0pt}}\centering "
                + image_tex(drawings[0], height=self.max_height * .7) + r"\end{minipage}\par"
            )
        else:
            align = {"left": "l", "right": "r"}.get(position, "c")
            group = prefix + "".join(
                r"\par\noindent\makebox[\linewidth][" + align + "]{"
                + image_tex(info, height=self.max_height * .7) + r"}\par" for info in drawings)
        return self._guard(group), False


def _source(prepared, root, width, height, fonts, answers, choices):
    layout = _ColumnLayout(width - 4, height, fonts, choices)
    layout.mode = "answer" if answers else "question"
    body = []
    for index, row, blocks in prepared:
        layout.row = row
        if not answers and "_print_figures" in row:
            row["_print_figures"].clear()
        fragment = layout.flow(blocks, data_root=root, number=index, side_answer_space=False)
        marker = rf"\textbf{{{index}.}}"
        if answers and not row.get("_answer_key"):
            fragment = fragment.replace(marker, r"\textbf{【答案与解析】}")
            if row.get("knowledge"):
                fragment += r"\par 【知识点】" + escape_text(row["knowledge"])
        elif not answers and row["show_score"]:
            fragment = fragment.replace(marker, marker + f"（{row['score']:g}分）")
        if not answers and row.get("_note"):
            fragment = r"{\small\color{black!60}" + escape_text(row["_note"]) + r"\par}" + fragment
        body.append("{" + _size(fonts[5 if answers else 3]) + fragment + r"\par}" + "\n")
    header = (lr._HEADER.replace(r"\setmainfont{SimSun}", r"\setmainfont{Times New Roman}")
              .replace("__HEADER_LINE__", "").replace("__TITLE__", "")
              .replace(r"\linespread{1.1}", r"\linespread{1}")
              .replace(r"\thispagestyle{titlepage}", r"\pagestyle{empty}")
              .replace(r"\geometry{a4paper,top=20mm,bottom=28mm,left=18mm,right=18mm}",
                       rf"\geometry{{paperwidth={width:.3f}mm,paperheight={height:.3f}mm,margin=2mm}}")
              .replace(r"\begin{document}", MACROS + TABLE_PROBE_MACROS + r"\begin{document}"))
    probes = "\n".join(layout.probes) if choices is None else ""
    return header + probes + "\n" + "\n\\clearpage\n".join(body) + lr._FOOTER, bool(probes)


def render_tiles(rows, root, width, height, fonts, answers, cache, *, compiler=None, check_cancelled=None):
    prepared = []
    for number, row in rows:
        if check_cancelled:
            check_cancelled()
        blocks = paper_blocks(row, root, answer=answers)
        prepared.append((number, row, blocks))
    source, probes = _source(prepared, root, width, height, fonts, answers, None)
    digest = hashlib.sha256(source.encode())
    for path in set(re.findall(r"\\LayoutImage\{[^{}]+\}\{[^{}]+\}\{([^{}]+)\}", source)):
        stat = Path(path).stat()
        digest.update(f"{stat.st_mtime_ns}/{stat.st_size}".encode())

    def compile_pages():
        engine = compiler or lr.TectonicCompiler()
        if not engine.available:
            raise lr.LatexRenderError("本机缺少 PDF 排版引擎，请选择 Word 导出")
        parent = root if not tempfile.gettempdir().isascii() and root.is_dir() and root.as_posix().isascii() else None
        with tempfile.TemporaryDirectory(prefix="paper-print-", dir=parent) as temp:
            work = Path(temp)
            pdf = work / "paper.pdf"
            final = source
            if probes:
                engine.compile(source, pdf, auxiliary_directory=work, offline=True, measure_only=True)
                choices = table_choices((work / "paper.measures").read_text(encoding="utf-8"))
                final, _ = _source(prepared, root, width, height, fonts, answers, choices)
            if check_cancelled:
                check_cancelled()
            engine.compile(final, pdf, auxiliary_directory=work, offline=True, validate_layout=True)
            # Printed numbers restart for each student. Keep each occurrence
            # separately, including different selections of the same question.
            bounds = []
            start = 0
            for line in (work / "paper.positions").read_text(encoding="utf-8").splitlines():
                label, page, *_ = line.split("|")
                if label.startswith("Q:") and label.endswith(":end"):
                    index = int(label.split(":")[1].split("-")[1])
                    if len(bounds) == len(rows) or index != rows[len(bounds)][0] or int(page) <= start:
                        raise lr.LatexRenderError("题目分页顺序不一致")
                    bounds.append(list(range(start, int(page))))
                    start = int(page)
            if len(bounds) != len(rows):
                raise lr.LatexRenderError("题目分页信息不完整")
            return pdf.read_bytes(), bounds
    if compiler is not None:
        return compile_pages()
    return cache.get_or_compute(digest.hexdigest(), compile_pages)
