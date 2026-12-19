"""Measured LaTeX layout for ordinary question papers.

Consumes published rich blocks without rewriting assets. All measurements and
choices belong to one export; no question-specific rules or global patches.
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from functools import partial
from itertools import pairwise
from pathlib import Path

from PIL import Image

from question_bank.personalized_papers import latex_render as lr
from .figure_sizing import question_figure_scale
from question_bank.services.asset_path_service import (
    resolve_question_bank_asset_path,
)

W = lr._W

_IMAGE_MARKER = re.compile(r"\[\[IMAGE:([^\]]+?)\]\]", re.IGNORECASE | re.DOTALL)
_TEXT_MATH_SYMBOLS = {
    '\u2212': r'\ensuremath{-}', '\u22c5': r'\ensuremath{\cdot}',
    '\u22ef': r'\ensuremath{\cdots}', '\u25b5': r'\ensuremath{\triangle}',
    '⩽': r'\ensuremath{\leqslant}', '⩾': r'\ensuremath{\geqslant}',
    '∼': r'\ensuremath{\sim}',
}


def _image_path_candidates(saved_path):
    """Stored path plus data-root-relative tails for absolute frozen paths."""
    yield str(saved_path)
    parts = Path(str(saved_path)).parts
    for anchor in ("question_bank", "extracted_images"):
        if anchor in parts:
            yield str(Path(*parts[parts.index(anchor) :]))


def asset_info_path(saved_path, data_root):
    """(asset, width, height, ratio) for a stored image path (no drawing node)."""
    resolved = None
    for candidate in _image_path_candidates(saved_path):
        try:
            resolved = resolve_question_bank_asset_path(
                candidate,
                data_root=data_root,
                search_subdirs=(
                    "question_bank/extracted_images",
                    "question_bank/previews",
                ),
            ).resolve()
        except Exception:
            resolved = None
        if resolved is not None and resolved.is_file():
            break
        resolved = None
    if resolved is None:
        raise lr.LatexRenderError("missing frozen image")
    if data_root.resolve() not in resolved.parents or not resolved.is_file():
        raise lr.LatexRenderError("missing frozen image")
    if any(c in resolved.as_posix() for c in "{}%#^~\n\r"):
        raise lr.LatexRenderError("image path cannot be represented safely")
    with Image.open(resolved) as im:
        if im.format not in {"PNG", "JPEG"}:
            raise lr.LatexRenderError("unsupported picture format")
        pw, ph = im.size
    asset = lr._prepare_image(resolved, data_root=data_root)
    width = min(174, pw * 25.4 / 200)
    height = width * ph / pw
    return asset, width, height, pw / ph


def tag(node):
    return lr._local_name(node.tag)


def escape_text(text):
    # Legacy text answers contain Unicode operators outside native Word math.
    # Preserve their meaning with math glyphs and legal formula break points.
    return "".join(
        _TEXT_MATH_SYMBOLS[c] if c in _TEXT_MATH_SYMBOLS
        else c + r'\allowbreak{}' if c in '=+<>'
        else ' ' if c == '\u2005' else '~' if c == '\u00a0' else "{\\LayoutGlyph " + lr._escape_latex(c) + "}"
        if ord(c) > 127
        and not (
            0x3400 <= ord(c) <= 0x9FFF
            or 0x3000 <= ord(c) <= 0x303F
            or 0xFF00 <= ord(c) <= 0xFFEF
        )
        else lr._escape_latex(c)
        for c in text
    )


def asset_info(drawing, relationships, data_root):
    if tag(drawing) == "pict":
        imagedata = next(
            (
                n
                for n in drawing.iter()
                if tag(n) == "imagedata" and n.get("{" + lr._R + "}id")
            ),
            None,
        )
        rid = imagedata.get("{" + lr._R + "}id") if imagedata is not None else None
        if not rid or rid not in relationships:
            raise lr.LatexRenderError(
                "old VML picture requires preservation before PDF use"
            )
        return asset_info_path(relationships[rid], data_root)
    embed = next(
        (
            n.get("{" + lr._R + "}embed")
            for n in drawing.iter("{" + lr._A + "}blip")
            if n.get("{" + lr._R + "}embed")
        ),
        None,
    )
    if not embed or embed not in relationships:
        raise lr.LatexRenderError("missing image relationship")
    asset = (data_root / relationships[embed]).resolve()
    if data_root.resolve() not in asset.parents or not asset.is_file():
        return asset_info_path(relationships[embed], data_root)
    extent = next((n for n in drawing.iter() if tag(n) == "extent"), None)
    if any(c in asset.as_posix() for c in "{}%#^~\n\r"):
        raise lr.LatexRenderError("image path cannot be represented safely")
    with Image.open(asset) as im:
        if im.format not in {"PNG", "JPEG"}:
            raise lr.LatexRenderError("unsupported picture format")
        pw, ph = im.size
    asset = lr._prepare_image(asset, data_root=data_root)
    width = float(extent.get("cx", 0)) / lr.EMU_PER_MM if extent is not None else 0
    height = float(extent.get("cy", 0)) / lr.EMU_PER_MM if extent is not None else 0
    if width <= 0:
        width = min(174, pw * 25.4 / 200)
    if height <= 0:
        height = width * ph / pw
    return asset, width, height, pw / ph


def image_tex(info, *, height=230):
    asset, width, _h, _ratio = info
    # TeX measures the actual cell/minipage width; never enlarge smaller source art.
    return (
        r"\LayoutImage{"
        + f"{width:.3f}mm"
        + "}{"
        + f"{height:.3f}mm"
        + "}{"
        + asset.as_posix()
        + "}"
    )


def prompt_figure_info(info, mode):
    """Cap print dimensions, retaining aspect ratio and smaller source drawings."""
    if mode != 'question':
        return info
    asset, width, height, ratio = info
    maximum = 145 if ratio >= 4 else 115 if ratio >= 1.6 else 72
    scale = min(1., maximum / width, 65 / height)
    return asset, width * scale, height * scale, ratio


def inline_image(
    drawing, relationships, *, data_root, max_height_mm=22, force_inline=False
):
    info = asset_info(drawing, relationships, data_root)
    if force_inline:
        # An old asset path can be resolved by filename. Its Word drawing
        # still carries the intended print width, independent of pixel density.
        extent = next((n for n in drawing.iter() if tag(n) == "extent"), None)
        width = float(extent.get("cx") or 0) / lr.EMU_PER_MM if extent is not None else 0
        info = (info[0], width or info[1], info[2], info[3])
    inline = force_inline or info[2] <= 22
    graphic = image_tex(info, height=max_height_mm if inline else 230)
    return (
        r"\raisebox{-0.72\height}{" + graphic + "}"
        if inline
        else r"\par\noindent\makebox[\linewidth][c]{" + graphic + r"}\par "
    )


def run_segments(
    paragraph,
    relationships,
    *,
    data_root,
    inline_max_height_mm=22,
    table_cell=False,
    option=False,
):
    if any(tag(n) == "pict" and lr._vml_line_tex(n) is None for n in paragraph.iter()):
        raise lr.LatexRenderError("unsupported VML picture")
    supported = {
        "pPr",
        "r",
        "oMath",
        "oMathPara",
        "hyperlink",
        "bookmarkStart",
        "bookmarkEnd",
        "proofErr",
        "permStart",
        "permEnd",
    }
    if any(tag(n) not in supported for n in paragraph):
        raise lr.LatexRenderError("unsupported paragraph content")
    return lr._run_latex_segments(
        paragraph,
        relationships,
        data_root=data_root,
        inline_max_height_mm=inline_max_height_mm,
        escape_text=escape_text,
        render_image=partial(inline_image, force_inline=option),
        # A Word break after a block picture starts an empty text line. TeX
        # needs horizontal mode there before it can emit the explicit break.
        line_break=r"\newline{}" if table_cell else "\\leavevmode\\\\\n",
    )


def split_options(paragraph, rels, data_root):
    visible = "".join(n.text or "" for n in paragraph.iter("{" + W + "}t"))
    if not lr._OPTION_LETTER.match(visible):
        return []
    rendered = run_segments(
        paragraph, rels, data_root=data_root, inline_max_height_mm=22, option=True
    )
    # Only split an option paragraph with an explicit leading option marker.
    if not lr._OPTION_LETTER.match(rendered):
        return []
    depth = 0
    eligible = set()
    for i, c in enumerate(rendered):
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        if depth == 0:
            eligible.add(i)
    cuts = [
        m
        for m in re.finditer(r"(?<![A-Za-z])[A-DＡ-Ｄ][.、．]", rendered)
        if m.start() in eligible
    ]
    return [
        rendered[
            m.start() : (cuts[i + 1].start() if i + 1 < len(cuts) else len(rendered))
        ].strip()
        for i, m in enumerate(cuts)
    ]


def _table_options(table, relationships, data_root):
    cells = table.findall('./{' + W + '}tr/{' + W + '}tc')
    if len(cells) != 4:
        return []
    paragraphs = []
    for cell, letter in zip(cells, 'ABCD'):
        if any(tag(child) not in {'tcPr', 'p'} for child in cell):
            return []
        group = cell.findall('{' + W + '}p')
        visible = ''.join(n.text or '' for p in group for n in p.iter('{' + W + '}t'))
        marker = re.match(r'^\s*([A-DＡ-Ｄ])[.、．]', visible)
        if marker is None or marker[1] not in {letter, chr(ord(letter) + 0xFEE0)}:
            return []
        paragraphs.append(group)
    return [r'\newline{}'.join(filter(None, (
        run_segments(p, relationships, data_root=data_root, option=True,
                     table_cell=True, inline_max_height_mm=22) for p in group)))
        for group in paragraphs]


MACROS = r"""
\usepackage{longtable}
\usepackage{needspace}
\setlength{\emergencystretch}{1.5em}
\newfontfamily\LayoutGlyph{SimSun}
\newsavebox{\LayoutBox}
\newsavebox{\ChoiceA}\newsavebox{\ChoiceB}\newsavebox{\ChoiceC}\newsavebox{\ChoiceD}
\newdimen\LayoutWidth
\newdimen\LayoutHeight
\newcommand{\LayoutAnswerHeading}[1]{\par\addvspace{7pt}%
  {\noindent\Large\bfseries #1\par}\nobreak\vspace{3pt}}
\newsavebox{\LayoutFigureBox}
\newsavebox{\LayoutFigureTrial}
\newdimen\LayoutFigureTextWidth
\newif\ifLayoutFigureOpen
\newcommand{\LayoutFigureParagraph}[1]{%
  \ifLayoutFigureOpen
    \setbox\LayoutFigureTrial=\vbox{\hsize=\LayoutFigureTextWidth
      \linewidth=\hsize \LayoutFigureLeft #1\par}%
    \ifdim\dimexpr\ht\LayoutFigureTrial+\dp\LayoutFigureTrial\relax>
      \dimexpr\ht\LayoutFigureBox+\dp\LayoutFigureBox\relax
      \LayoutFigureOpenfalse\def\LayoutFigureRest{#1}%
    \else
      \expandafter\def\expandafter\LayoutFigureLeft\expandafter{\LayoutFigureLeft #1}%
    \fi
  \else
    \expandafter\def\expandafter\LayoutFigureRest\expandafter{\LayoutFigureRest #1}%
  \fi}
\newcommand{\LayoutAnswerFigure}[4]{\begingroup
  \sbox{\LayoutFigureBox}{#2}%
  \LayoutFigureTextWidth=\dimexpr\linewidth-#1-6mm\relax
  \def\LayoutFigureLeft{#3}\def\LayoutFigureRest{}\LayoutFigureOpentrue
  #4%
  \noindent\begin{minipage}[t]{\LayoutFigureTextWidth}\vspace{0pt}%
    \LayoutFigureLeft\end{minipage}\hfill
  \begin{minipage}[t]{#1}\vspace{0pt}\centering
    \usebox{\LayoutFigureBox}\end{minipage}\par
  \LayoutFigureRest\endgroup}
\newcommand{\LayoutReserve}[1]{\ifinner\else\Needspace{#1}\fi}
\newcommand{\LayoutNeed}[1]{\par\begingroup
  \setbox\LayoutBox=\vbox{\hsize=\linewidth #1\par}
  \LayoutHeight=\dimexpr\ht\LayoutBox+\dp\LayoutBox+2\baselineskip\relax
  \ifdim\LayoutHeight<.85\textheight
    \LayoutReserve{\LayoutHeight}
  \fi\endgroup}
\newcommand{\LayoutImage}[3]{\begingroup
  \LayoutWidth=#1\relax
  \ifdim\LayoutWidth>\linewidth \LayoutWidth=\linewidth\fi
  \includegraphics[width=\LayoutWidth,height=#2,keepaspectratio]{#3}\endgroup}
\newcommand{\LayoutKeep}[2][110mm]{\par\begingroup
  \setbox\LayoutBox=\vbox{\hsize=\linewidth #2\par}
  \LayoutHeight=\dimexpr\ht\LayoutBox+\dp\LayoutBox+\baselineskip\relax
  \ifdim\LayoutHeight<#1
    \LayoutReserve{\LayoutHeight}
  \fi
  \penalty0\ifdim\LayoutHeight<#1 \box\LayoutBox\else\unvbox\LayoutBox\fi\endgroup\par}
\newcommand{\LayoutChoices}[5][.235\linewidth]{\begingroup
  \sbox{\ChoiceA}{#2}\sbox{\ChoiceB}{#3}\sbox{\ChoiceC}{#4}\sbox{\ChoiceD}{#5}
  \LayoutWidth=\wd\ChoiceA
  \ifdim\wd\ChoiceB>\LayoutWidth \LayoutWidth=\wd\ChoiceB\fi
  \ifdim\wd\ChoiceC>\LayoutWidth \LayoutWidth=\wd\ChoiceC\fi
  \ifdim\wd\ChoiceD>\LayoutWidth \LayoutWidth=\wd\ChoiceD\fi
  \ifdim\LayoutWidth<#1\relax
    \noindent\makebox[.245\linewidth][l]{\usebox{\ChoiceA}}\hfill
    \makebox[.245\linewidth][l]{\usebox{\ChoiceB}}\hfill
    \makebox[.245\linewidth][l]{\usebox{\ChoiceC}}\hfill
    \makebox[.245\linewidth][l]{\usebox{\ChoiceD}}\par
  \else\ifdim\LayoutWidth<.48\linewidth
    \noindent\makebox[.49\linewidth][l]{\usebox{\ChoiceA}}\hfill\makebox[.49\linewidth][l]{\usebox{\ChoiceB}}\par
    \noindent\makebox[.49\linewidth][l]{\usebox{\ChoiceC}}\hfill\makebox[.49\linewidth][l]{\usebox{\ChoiceD}}\par
  \else #2\par #3\par #4\par #5\par\fi\fi\endgroup}


\usepackage[longtable]{multirow}
\newsavebox{\LayoutCellBox}
\newdimen\LayoutRowHeight
\newdimen\LayoutSpanHeight
\newcommand{\LayoutRowInit}[1]{\expandafter\def\csname LayoutRow#1\endcsname{0pt}}
\newcommand{\LayoutRowMeasure}[4]{%
  \setbox\LayoutCellBox=\vbox{\hsize=#2\relax\linewidth=#2\relax #4\par}%
  \LayoutRowHeight=\dimexpr\ht\LayoutCellBox+\dp\LayoutCellBox+2mm\relax
  \ifnum#3>1\relax
    \advance\LayoutRowHeight by 2\baselineskip
  \fi
  \divide\LayoutRowHeight by #3\relax
  \ifdim\LayoutRowHeight>\csname LayoutRow#1\endcsname\relax
    \expandafter\edef\csname LayoutRow#1\endcsname{\the\LayoutRowHeight}%
  \fi}
\newcommand{\LayoutRowStrut}[1]{%
  \LayoutRowHeight=\csname LayoutRow#1\endcsname\relax
  \ifdim\LayoutRowHeight<\dimexpr\ht\strutbox+\dp\strutbox\relax
    \LayoutRowHeight=\dimexpr\ht\strutbox+\dp\strutbox\relax\fi
  \rule[-\dimexpr\LayoutRowHeight-\ht\strutbox\relax]{0pt}{\LayoutRowHeight}}
\ExplSyntaxOn
\cs_new_protected:Npn \LayoutMerged #1#2#3 {
  \LayoutSpanHeight=0pt\relax
  \clist_map_inline:nn {#1} {
    \LayoutRowHeight=\csname LayoutRow##1\endcsname\relax
    \dim_compare:nNnT {\LayoutRowHeight} < {\ht\strutbox+\dp\strutbox}
      {\LayoutRowHeight=\dimexpr\ht\strutbox+\dp\strutbox\relax}
    \advance\LayoutSpanHeight by \LayoutRowHeight
  }
  \multirow[t]{\fp_eval:n {
    \dim_to_fp:n {\LayoutSpanHeight} /
    \dim_to_fp:n {\ht\strutbox+\dp\strutbox} / 1.15
  }}{#2}{\begin{minipage}[t]{#2}\vspace{0pt}#3\end{minipage}}
}
\ExplSyntaxOff


\clubpenalty=10000\widowpenalty=10000
\newwrite\LayoutPositions
\immediate\openout\LayoutPositions=\jobname.positions
\newcount\LayoutSlot
\newcommand{\LayoutPosition}[1]{%
  \pdfsavepos\write\LayoutPositions{#1|\thepage|\number\pdflastxpos|\number\pdflastypos}}
\newcommand{\LayoutSpacePiece}[3]{%
  \hrule height0pt\relax\LayoutPosition{A:#1:#2:start}%
  \nobreak\vskip#3\relax\nobreak
  \hrule height0pt\relax\LayoutPosition{A:#1:#2:end}\penalty0}
\newcommand{\LayoutAnswerSpace}[2]{\par\begingroup
  \LayoutSlot=0\relax
  \loop\ifnum\LayoutSlot<#2\relax
    \advance\LayoutSlot by 1\relax
    \edef\LayoutCall{\noexpand\LayoutSpacePiece{#1}{\the\LayoutSlot}{9mm}}%
    \LayoutCall
  \repeat\endgroup}
\newcommand{\LayoutSideSpace}[2]{\par\noindent
  \hbox{\vbox{\LayoutPosition{A:#1:side:start}\vskip#2\relax\LayoutPosition{A:#1:side:end}}}\par}
"""


def _inner_table_text(inner, relationships, data_root):
    """Flatten a table nested inside a cell: rows to lines, cells to \\quad."""
    rows = []
    for tr in inner.findall("{" + W + "}tr"):
        cells = []
        for tc in tr.findall("{" + W + "}tc"):
            parts = [
                fragment
                for fragment in _cell_fragments(tc, relationships, data_root)
                if fragment
            ]
            cells.append(r"\par ".join(parts))
        rows.append(r" \quad ".join(c for c in cells if c))
    return r"\par ".join(r for r in rows if r)


def _cell_fragments(tc, relationships, data_root):
    """Text fragments for one cell's children in document order.

    Paragraphs render through run_segments; a table nested inside the cell is
    flattened into the cell text instead of raising.
    """
    fragments = []
    for child in tc:
        if tag(child) == "p":
            fragment = run_segments(
                child,
                relationships,
                data_root=data_root,
                inline_max_height_mm=65,
                table_cell=True,
            ).strip()
        elif tag(child) == "tbl":
            fragment = _inner_table_text(child, relationships, data_root)
        else:
            continue
        if fragment:
            fragments.append(fragment)
    return fragments


class PaperLatexLayout:
    """One paper's table probes and actual page positions."""

    line_width = 174
    inline_image_limit_mm = 22

    def _prompt_figure(self, info, drawing=None):
        return prompt_figure_info(info, self.mode)

    def __init__(self, table_choices=None, entry_templates=None):
        self.table_choices = table_choices or {}
        self.entry_templates = entry_templates
        self.probes = []
        self.table_count = 0
        self.merge_count = 0
        self.number = 0
        self.mode = "question"

    def _simple_table(self, table, relationships, *, data_root):
        raw = []
        boundaries = {0}
        totals = []
        for tr in table.findall("{" + W + "}tr"):
            if (
                tr.find("{" + W + "}trPr/{" + W + "}gridBefore") is not None
                or tr.find("{" + W + "}trPr/{" + W + "}gridAfter") is not None
            ):
                raise lr.LatexRenderError("offset table row requires separate layout")
            row = []
            index = 0
            for tc in tr.findall("{" + W + "}tc"):
                if tc.find("{" + W + "}tcPr/{" + W + "}vMerge") is not None:
                    raise lr.LatexRenderError(
                        "vertical merge requires preservation before PDF use"
                    )
                if tc.find("{" + W + "}tcPr/{" + W + "}hMerge") is not None:
                    raise lr.LatexRenderError(
                        "legacy horizontal merge requires preservation before PDF use"
                    )
                sp = tc.find("{" + W + "}tcPr/{" + W + "}gridSpan")
                span = int(sp.get("{" + W + "}val", "1")) if sp is not None else 1
                if span < 1:
                    raise lr.LatexRenderError("invalid table span")
                width = tc.find("{" + W + "}tcPr/{" + W + "}tcW")
                units = (
                    float(width.get("{" + W + "}w", "0"))
                    if width is not None and width.get("{" + W + "}type") == "dxa"
                    else 0
                )
                fragments = _cell_fragments(tc, relationships, data_root)
                body = r"\par ".join(fragments)
                row.append((index, index + span, units, body))
                index += span
                boundaries.add(index)
            if row:
                raw.append(row)
                totals.append(index)
        if not raw or len(set(totals)) != 1:
            raise lr.LatexRenderError("inconsistent table grid")
        edges = sorted(boundaries)
        count = len(edges) - 1
        weights = []
        for a, b in pairwise(edges):
            candidates = [
                (y - x, u * (b - a) / (y - x))
                for row in raw
                for x, y, u, _ in row
                if u > 0 and x <= a and y >= b
            ]
            weights.append(min(candidates)[1] if candidates else b - a)
        # Include both side padding and vertical rules INSIDE the available width.
        padding = 1.5
        rule = 0.4 * 25.4 / 72.27
        available = self.line_width - 2 * padding * count - rule * (count + 1)
        if available <= 0:
            raise lr.LatexRenderError("too many table columns")
        widths = [available * w / sum(weights) for w in weights]
        widths = self._allocate(
            raw, edges, widths, [0.0] * count, padding, rule, available
        )
        spec = "|" + "|".join(f"p{{{w:.3f}mm}}" for w in widths) + "|"
        rows = []
        for row in raw:
            cells = []
            for start, end, _units, body in row:
                i, j = edges.index(start), edges.index(end)
                span = j - i
                if span > 1:
                    width = (
                        sum(widths[i:j]) + 2 * padding * (span - 1) + rule * (span - 1)
                    )
                    body = rf"\multicolumn{{{span}}}{{|p{{{width:.3f}mm}}|}}{{{body}}}"
                cells.append(body)
            rows.append(" & ".join(cells) + r" \\ \hline")
        measure = (
            "\\setlength{\\tabcolsep}{1.5mm}\\renewcommand{\\arraystretch}{1.15}"
            + rf"\begin{{tabular}}{{{spec}}}\hline "
            + "\n".join(rows[:3])
            + r"\end{tabular}"
        )
        result = (
            "\n\\par{\\setlength{\\tabcolsep}{1.5mm}\\renewcommand{\\arraystretch}{1.15}\n"
            + rf"\begin{{longtable}}[l]{{{spec}}}"
            + "\n\\hline\n"
            + "\n".join(rows)
            + "\n\\end{longtable}}\n"
        )
        return result, measure

    def _merged_table(self, table, relationships, *, data_root):
        if table.find(".//{" + W + "}vMerge") is None:
            return self._simple_table(table, relationships, data_root=data_root)
        raw = []
        edges = {0}
        totals = []
        merges = []
        active = {}
        for ri, tr in enumerate(table.findall("{" + W + "}tr")):
            if any(
                tr.find("{" + W + "}trPr/{" + W + "}" + k) is not None
                for k in ["gridBefore", "gridAfter"]
            ):
                raise lr.LatexRenderError("offset table row requires separate layout")
            row = []
            index = 0
            continued = {}
            for tc in tr.findall("{" + W + "}tc"):
                if tc.find("{" + W + "}tcPr/{" + W + "}hMerge") is not None:
                    raise lr.LatexRenderError(
                        "legacy horizontal merge requires preservation before PDF use"
                    )
                sp = tc.find("{" + W + "}tcPr/{" + W + "}gridSpan")
                span = int(sp.get("{" + W + "}val", "1")) if sp is not None else 1
                if span < 1:
                    raise lr.LatexRenderError("invalid table span")
                width = tc.find("{" + W + "}tcPr/{" + W + "}tcW")
                units = (
                    float(width.get("{" + W + "}w", "0"))
                    if width is not None and width.get("{" + W + "}type") == "dxa"
                    else 0
                )
                fragments = _cell_fragments(tc, relationships, data_root)
                body = r"\par ".join(fragments)
                vm = tc.find("{" + W + "}tcPr/{" + W + "}vMerge")
                state = vm.get("{" + W + "}val", "continue") if vm is not None else None
                key = (index, index + span)
                pictures = [
                    asset_info(d, relationships, data_root)
                    for d in tc.iter()
                    if tag(d) == "drawing"
                ]
                cell = {
                    "a": index,
                    "b": index + span,
                    "units": units,
                    "body": body,
                    "merge": None,
                    "continuation": False,
                    "picture_widths": [p[1] for p in pictures],
                }
                if state == "restart":
                    merge = {
                        "start": ri,
                        "end": ri,
                        "a": index,
                        "b": index + span,
                        "body": body,
                    }
                    merges.append(merge)
                    cell["merge"] = merge
                    continued[key] = merge
                elif state == "continue":
                    if key not in active:
                        raise lr.LatexRenderError("orphan vertical merge continuation")
                    if body:
                        raise lr.LatexRenderError(
                            "vertical merge continuation contains content"
                        )
                    merge = active[key]
                    merge["end"] = ri
                    cell["continuation"] = True
                    continued[key] = merge
                elif state is not None:
                    raise lr.LatexRenderError("unknown vertical merge state")
                row.append(cell)
                index += span
                edges.add(index)
            if not row:
                raise lr.LatexRenderError("empty vertical merge table row")
            raw.append(row)
            totals.append(index)
            active = continued
        if not raw or len(set(totals)) != 1:
            raise lr.LatexRenderError("inconsistent table grid")
        edges = sorted(edges)
        count = len(edges) - 1
        weights = []
        for a, b in pairwise(edges):
            candidates = [
                (c["b"] - c["a"], c["units"] * (b - a) / (c["b"] - c["a"]))
                for row in raw
                for c in row
                if c["units"] > 0 and c["a"] <= a and c["b"] >= b
            ]
            weights.append(min(candidates)[1] if candidates else b - a)
        padding = 1.5
        rule = 0.4 * 25.4 / 72.27
        available = self.line_width - 2 * padding * count - rule * (count + 1)
        if available <= 0:
            raise lr.LatexRenderError("too many table columns")
        widths = [available * w / sum(weights) for w in weights]
        floors = [0.0] * count
        for row in raw:
            for c in row:
                i, j = edges.index(c["a"]), edges.index(c["b"])
                if j - i == 1 and c["picture_widths"]:
                    floors[i] = max(
                        floors[i],
                        min(max(c["picture_widths"]) + 1.0, available / count * 2),
                    )
        fixed = set()
        while True:
            tight = {
                i for i in range(count) if i not in fixed and widths[i] < floors[i]
            }
            if not tight:
                break
            fixed |= tight
            if sum(floors[i] for i in fixed) >= available:
                raise lr.LatexRenderError("table pictures cannot fit readable columns")
            free = [i for i in range(count) if i not in fixed]
            remainder = available - sum(floors[i] for i in fixed)
            for i in fixed:
                widths[i] = floors[i]
            for i in free:
                widths[i] = remainder * weights[i] / sum(weights[j] for j in free)
        widths = self._allocate(raw, edges, widths, floors, padding, rule, available)
        spec = "|" + "|".join(f"p{{{w:.3f}mm}}" for w in widths) + "|"
        # All boundaries touched by a vertical span must remain on the same page.
        forbidden = {ri for m in merges for ri in range(m["start"], m["end"])}
        identity = "T" + str(self.merge_count)
        self.merge_count += 1
        setup = []
        for ri in range(len(raw)):
            setup.append(rf"\LayoutRowInit{{{identity}-{ri}}}")
        for ri, row in enumerate(raw):
            for c in row:
                i, j = edges.index(c["a"]), edges.index(c["b"])
                n = j - i
                c["width"] = sum(widths[i:j]) + 2 * padding * (n - 1) + rule * (n - 1)
                if c["merge"] is not None:
                    m = c["merge"]
                    span = m["end"] - m["start"] + 1
                    for target in range(m["start"], m["end"] + 1):
                        setup.append(
                            rf"\LayoutRowMeasure{{{identity}-{target}}}{{{c['width']:.3f}mm}}{{{span}}}{{{c['body']}}}"
                        )
                elif not c["continuation"]:
                    setup.append(
                        rf"\LayoutRowMeasure{{{identity}-{ri}}}{{{c['width']:.3f}mm}}{{1}}{{{c['body']}}}"
                    )
        rows = []
        for ri, row in enumerate(raw):
            cells = []
            for ci, c in enumerate(row):
                i, j = edges.index(c["a"]), edges.index(c["b"])
                span = j - i
                body = "" if c["continuation"] else c["body"]
                if c["merge"] is not None:
                    m = c["merge"]
                    n = m["end"] - m["start"] + 1
                    keys = ",".join(
                        f"{identity}-{r}" for r in range(m["start"], m["end"] + 1)
                    )
                    body = rf"\LayoutMerged{{{keys}}}{{{c['width']:.3f}mm}}{{{body}}}"
                if ci == 0:
                    body = rf"\LayoutRowStrut{{{identity}-{ri}}}" + body
                if span > 1:
                    body = rf"\multicolumn{{{span}}}{{|p{{{c['width']:.3f}mm}}|}}{{{body}}}"
                cells.append(body)
            blocked = {
                col
                for m in merges
                if m["start"] <= ri < m["end"]
                for col in range(edges.index(m["a"]), edges.index(m["b"]))
            }
            if not blocked:
                line = r"\hline"
            else:
                stretches = []
                start = None
                for col in range(count + 1):
                    visible = col < count and col not in blocked
                    if visible and start is None:
                        start = col
                    elif not visible and start is not None:
                        stretches.append(rf"\cline{{{start + 1}-{col}}}")
                        start = None
                line = "".join(stretches)
            ending = r" \\* " if ri in forbidden else r" \\ "
            rows.append(" & ".join(cells) + ending + line)
        # Prefix measurement must contain any complete group that touches its rows.
        end = min(3, len(rows))
        while end < len(rows) and end - 1 in forbidden:
            end += 1
        init = "\n".join(setup) + "\n"
        style = r"\setlength{\tabcolsep}{1.5mm}\renewcommand{\arraystretch}{1.15}"
        measure = (
            style
            + init
            + rf"\begin{{tabular}}{{{spec}}}\hline "
            + "\n".join(rows[:end])
            + r"\end{tabular}"
        )
        result = (
            "\n"
            + r"\par{"
            + style
            + init
            + rf"\begin{{longtable}}[l]{{{spec}}}\hline "
            + "\n".join(rows)
            + r"\end{longtable}}"
            + "\n"
        )
        return result, measure

    def _allocate(self, raw, edges, widths, floors, padding, rule, available):
        if self.variant == 0:
            return widths
        scores = [0.0] * len(widths)
        for row in raw:
            for c in row:
                a, b, body = (
                    (c["a"], c["b"], c["body"])
                    if isinstance(c, dict)
                    else (c[0], c[1], c[3])
                )
                i, j = edges.index(a), edges.index(b)
                if j - i != 1:
                    continue
                text = re.sub(
                    r"\\[A-Za-z]+|\{[^{}]*\}|[^\u3400-\u9fffA-Za-z0-9]", "", body
                )
                scores[i] = max(scores[i], math.sqrt(len(text) + 1))
        target = [max(1.5, s) for s in scores]
        target = [available * s / sum(target) for s in target]
        if self.variant == 1:
            target = [(a + b) / 2 for a, b in zip(widths, target)]
        # Preserve baseline picture widths within the reallocated cells, including
        # spans. This first step changes columns, never scales table artwork down.
        fixed = set()
        lower = [max(9.0, f) for f in floors]
        while True:
            tight = {i for i, w in enumerate(target) if i not in fixed and w < lower[i]}
            if not tight:
                break
            fixed |= tight
            if sum(lower[i] for i in fixed) >= available:
                return widths
            free = [i for i in range(len(widths)) if i not in fixed]
            total = sum(target[i] for i in free)
            remain = available - sum(lower[i] for i in fixed)
            for i in free:
                target[i] *= remain / total
            for i in fixed:
                target[i] = lower[i]
        for row in raw:
            for c in row:
                a, b, body = (
                    (c["a"], c["b"], c["body"])
                    if isinstance(c, dict)
                    else (c[0], c[1], c[3])
                )
                i, j = edges.index(a), edges.index(b)
                cell_width = (
                    sum(target[i:j]) + 2 * padding * (j - i - 1) + rule * (j - i - 1)
                )
                for path in re.findall(
                    r"\\LayoutImage\{[^{}]+\}\{[^{}]+\}\{([^{}]+)\}", body
                ):
                    source_width = float(
                        re.search(
                            r"\\LayoutImage\{([0-9.]+)mm\}\{[^{}]+\}\{"
                            + re.escape(path)
                            + r"\}",
                            body,
                        ).group(1)
                    )
                    baseline_width = (
                        sum(widths[i:j])
                        + 2 * padding * (j - i - 1)
                        + rule * (j - i - 1)
                    )
                    if cell_width + 0.05 < min(source_width, baseline_width):
                        return widths
        return target

    def table_latex(self, table, relationships, *, data_root):
        key = str(self.table_count)
        self.table_count += 1
        choices = []
        for self.variant in range(3):
            choices.append(
                self._merged_table(table, relationships, data_root=data_root)
            )
        for candidate, (body, _) in enumerate(choices):
            probe = body.replace(r"\begin{longtable}[l]", r"\begin{tabular}").replace(
                r"\end{longtable}", r"\end{tabular}"
            )
            self.probes.append(
                r"\LayoutTableProbe{" + key + "}{" + str(candidate) + "}{" + probe + "}"
            )
        body, measure = choices[self.table_choices.get(key, 0)]
        columns = len(
            re.findall(
                r"p\{", body.split(r"\begin{longtable}[l]", 1)[1].split(r"\hline", 1)[0]
            )
        )
        # A natural-width spanning header can inflate longtable's last column
        # before its first width pass, especially with many narrow columns.
        cue = (
            rf"\endfirsthead\multicolumn{{{columns}}}{{l}}"
            rf"{{\makebox[0pt][l]{{\small 第 {self.number} 题 · 表格续页}}}}\\\hline\endhead "
        )
        return body.replace(r"\hline", r"\hline " + cue, 1), measure

    def question_entries(self, blocks, *, data_root, number=0):
        if self.mode == "question":
            calculation_rows = lr.calculation_latex_rows(
                blocks, number=number,
                render_paragraph=lambda paragraph: run_segments(paragraph, {}, data_root=data_root),
            )
            if calculation_rows is not None:
                # The paired expressions share one TeX group and a pending
                # box. A separate LayoutKeep per row would close it mid-pair.
                return [("text", "".join(calculation_rows), {"first": True})]
        entries = []
        numbered = False
        for b in blocks:
            xml = str(b.get("xml") or "").strip()
            if not xml:
                text = str(b.get("text") or "").strip()
                if text:
                    markers = list(_IMAGE_MARKER.finditer(text))
                    if markers and not _IMAGE_MARKER.sub("", text).strip():
                        for marker in markers:
                            entries.append(
                                (
                                    "image",
                                    "",
                                    self._prompt_figure(asset_info_path(
                                        marker.group(1), data_root
                                    )),
                                )
                            )
                        continue
                    raise lr.LatexRenderError("rich block has text but no frozen XML")
                continue
            el = ET.fromstring(xml)
            rels = b.get("image_relationships") or {}
            # Stems were cleaned across all runs. Reading only the first run
            # could mistake the first half of a split decimal for a number.
            if self.mode == "answer" and not numbered and tag(el) == "p":
                for node in el.findall(".//{" + W + "}t"):
                    if node.text and node.text.strip():
                        node.text = lr._LEADING_NUMBER.sub("", node.text, count=1)
                        break
            if tag(el) == "tbl":
                options = _table_options(el, rels, data_root) if self.mode == 'question' else []
                if options:
                    entries.extend(('option', option, None) for option in options)
                    continue
                body, measure = self.table_latex(el, rels, data_root=data_root)
                entries.append(("table", body, measure))
                continue
            if tag(el) != "p":
                raise lr.LatexRenderError("unsupported block")
            for pict in [n for n in el.iter() if tag(n) == "pict"]:
                if lr._vml_line_tex(pict) is None:
                    entries.append(("image", "", self._prompt_figure(asset_info(pict, rels, data_root), pict)))
            visible = "".join(n.text or "" for n in el.iter() if tag(n) == "t").strip()
            drawings = [n for n in el.iter() if tag(n) == "drawing"]
            # Floating figures need a separate layout entry. Treating a source
            # answer's anchor as a tall text glyph also leaves empty line areas.
            # Oversized inline drawings in imported stems need the same sizing
            # and placement as standalone diagrams. Keep images with A/B/C/D.
            limit = 22 if self.mode == "answer" else self.inline_image_limit_mm
            block_drawings = [node for node in drawings if visible and (
                any(tag(item) == 'anchor' for item in node)
                or (self.mode == 'answer' or not lr._OPTION_LETTER.match(visible))
                and any(tag(item) == 'extent'
                    and float(item.get('cy') or 0) > limit * 36000 for item in node.iter()))]
            if block_drawings:
                infos = [self._prompt_figure(asset_info(node, rels, data_root), node) for node in block_drawings]
                for node in block_drawings:
                    parent = next(parent for parent in el.iter() if node in list(parent))
                    parent.remove(node)
                drawings = [node for node in drawings if node not in block_drawings]
            else:
                infos = []
            if not visible and drawings:
                if (
                    entries
                    and entries[-1][0] == "option"
                    and re.fullmatch(r"[A-DＡ-Ｄ][.、．]\s*", entries[-1][1])
                ):
                    graphic = "".join(
                        r"\raisebox{-0.72\height}{"
                        + image_tex(asset_info(drawing, rels, data_root))
                        + "}"
                        for drawing in drawings
                    )
                    entries[-1] = ("option", entries[-1][1] + graphic, None)
                    continue
                for drawing in drawings:
                    entries.append(("image", "", self._prompt_figure(asset_info(drawing, rels, data_root), drawing)))
                continue
            options = split_options(el, rels, data_root)
            if options:
                for option in options:
                    entries.append(("option", option, None))
                entries.extend(('image', '', info) for info in infos)
                continue
            text = run_segments(
                el,
                rels,
                data_root=data_root,
                inline_max_height_mm=90 if drawings else 22,
            )
            if text.strip():
                first = not numbered
                if first:
                    if self.mode == "answer":
                        text = lr._LEADING_NUMBER.sub("", text, count=1)
                    text = rf"\textbf{{{number}.}} " + text
                    numbered = True
                if sum(visible.count(symbol) for symbol in '=+<>−') >= 2 and el.find('.//{' + lr._M + '}oMath') is None:
                    text = r'{\raggedright ' + text + r'\par}'
                entries.append(
                    ("text", text + "\\par\n", {"plain": visible, "first": first})
                )
            entries.extend(('image', '', info) for info in infos)
        if not numbered:
            entries.insert(0, ("text", rf"\textbf{{{number}.}}\par" + "\n", None))
        return entries

    def flow(self, blocks, *, data_root, number=0, answer_lines=0, lead_in='', side_answer_space=True, question=None):
        self.number = number
        self._lead_in = lead_in
        template = self.entry_templates.get((id(blocks), self.mode)) if self.entry_templates is not None else None
        entries = (
            [(kind, body.replace(r'\LayoutNumber', str(number)), info) for kind, body, info in template]
            if template is not None
            else self.question_entries(blocks, data_root=data_root, number=number)
        )
        chunks = []
        pending = []
        i = 0
        space_used = False

        def heading(e):
            text = (e[2] or {}).get("plain", "")
            return bool(re.match(r"^(【|素材|任务)", text)) or (
                0 < len(text) <= 20 and not re.match(r"^[（(]\d+[)）]", text)
            )

        def emit(parts):
            j = 0
            while j < len(parts):
                body = parts[j][1]
                if (
                    heading(parts[j]) or (parts[j][2] or {}).get("first")
                ) and j + 1 < len(parts):
                    body += parts[j + 1][1]
                    j += 1
                chunks.append(self._guard(body))
                j += 1

        while i < len(entries):
            kind, body, info = entries[i]
            if kind == "text":
                pending.append(entries[i])
                i += 1
                continue
            if kind == "table":
                suffix = ""
                if i + 1 < len(entries) and entries[i + 1][0] == "text":
                    suffix = entries[i + 1][1]
                    if (
                        heading(entries[i + 1])
                        and i + 2 < len(entries)
                        and entries[i + 2][0] == "text"
                    ):
                        suffix += entries[i + 2][1]
                prefix = "".join(e[1] for e in pending)
                lead_in, self._lead_in = self._lead_in, ''
                chunks.append(
                    r"\LayoutNeed{"
                    + lead_in
                    + prefix
                    + info
                    + r"\par "
                    + suffix
                    + "}\n"
                    + lead_in
                    + prefix
                    + body
                )
                pending = []
                i += 1
                continue
            if kind == "option":
                options = []
                while i < len(entries) and entries[i][0] == "option":
                    options.append(entries[i][1])
                    i += 1
                columns = "[0pt]" if all(r"\LayoutImage{" in option for option in options) else ""
                grid = (
                    r"\LayoutChoices" + columns + "".join("{" + s + "}" for s in options)
                    if len(options) == 4
                    else "".join(s + "\\par\n" for s in options)
                )
                chunks.append(self._guard("".join(e[1] for e in pending) + grid))
                pending = []
                continue
            images = []
            while i < len(entries) and entries[i][0] == "image":
                info = entries[i][2]
                if self.mode == "question" and question is not None:
                    path, width, _, aspect = info
                    # TeX respects the original pixels' aspect ratio even when
                    # the saved drawing extent has been stretched in Word.
                    height = width / aspect
                    factor = question_figure_scale(width, height, self.line_width, question)
                    info = (path, width * factor, height * factor, aspect)
                images.append(info)
                i += 1
            keep = (
                2
                if len(pending) > 1
                and (heading(pending[-2]) or (pending[-2][2] or {}).get("first"))
                else 1
            )
            if len(pending) > keep:
                emit(pending[:-keep])
                pending = pending[-keep:]
            prefix = "".join(e[1] for e in pending)
            if (self.mode == 'answer' and len(images) == 1 and prefix
                    and images[0][3] < 2.5 and images[0][1] <= 85 and images[0][2] <= 110):
                following = []
                while i < len(entries) and entries[i][0] == 'text':
                    plain = (entries[i][2] or {}).get('plain', '')
                    if (r'\(' in entries[i][1]
                            or re.match(r'^(?:[（(]\d+[）)]|[①-⑳]|【)', plain)
                            or i + 1 < len(entries) and entries[i + 1][0] != 'text'):
                        break
                    following.append(r'\LayoutFigureParagraph{' + entries[i][1] + '}')
                    i += 1
                if following:
                    chunks.append(self._guard(
                        rf'\LayoutAnswerFigure{{{images[0][1]:.3f}mm}}'
                        + '{' + image_tex(images[0]) + '}{' + prefix + '}{' + ''.join(following) + '}'))
                    pending = []
                    continue
            group, used = self._block_images(
                prefix, images, number, answer_lines if side_answer_space else 0, i == len(entries)
            )
            chunks.append(group)
            space_used |= used
            pending = []
        if pending:
            emit(pending)
        if answer_lines > 0 and not space_used:
            space = (
                rf"\LayoutPosition{{Q:{self.mode}-{number}:0:bodyend}}"
                + rf"\LayoutAnswerSpace{{{number}}}{{{answer_lines}}}"
            )
            # Keep the last prompt with its writing area when both fit one page.
            # Otherwise the final blank rows can become an empty page of their own.
            if chunks and r'\begin{longtable}' not in chunks[-1]:
                space = r'\LayoutKeep[.85\textheight]{' + chunks.pop() + space + '}'
            chunks.append(space)
        result = "\n".join(chunks)
        prefix = rf"\textbf{{{number}.}}"
        # Measurement boxes repeat the prefix and are never shipped out. Mark every
        # occurrence so the actual printed prefix, rather than only a probe, writes
        # its final position. Unused variant boxes discard their delayed writes.
        result = result.replace(
            prefix, rf"\LayoutPosition{{Q:{self.mode}-{number}:0:start}}" + prefix
        )
        result += rf"\LayoutPosition{{Q:{self.mode}-{number}:0:end}}"
        if self.mode == 'question' and r'\begin{longtable}' not in result:
            result = r'\LayoutKeep[.65\textheight]{' + result + '}'
        return result

    def _block_images(self, prefix, images, number, answer_lines, last):
        side = (
            len(images) == 1
            and bool(prefix)
            and images[0][3] < 2.5
            and images[0][1] <= 85
            and images[0][2] <= 110
        )
        if side:
            info = images[0]
            right = info[1]
            left = 174 - right - 6
            blank = (
                rf"\LayoutSideSpace{{{number}}}{{{answer_lines * 4.5:.3f}mm}}"
                if answer_lines > 0 and last
                else ""
            )
            group = (
                rf"\noindent\begin{{minipage}}[t]{{{left:.3f}mm}}\vspace{{0pt}}"
                + prefix
                + blank
                + r"\end{minipage}\hfill"
                + rf"\begin{{minipage}}[t]{{{right:.3f}mm}}\vspace{{0pt}}\centering "
                + image_tex(info)
                + r"\end{minipage}\par"
            )
        else:
            # Put protected large figures on separate rows if parallel columns
            # would make labels smaller. Never resample original raster data.
            each = (174 - 6 * (len(images) - 1)) / len(images)
            if len(images) > 1 and all(info[1] <= each for info in images):
                group = (
                    prefix
                    + r"\par\noindent"
                    + r"\hfill".join(
                        rf"\begin{{minipage}}[t]{{{each:.3f}mm}}\vspace{{0pt}}\centering "
                        + image_tex(info)
                        + r"\end{minipage}"
                        for info in images
                    )
                    + r"\par"
                )
            else:
                group = prefix + "".join(
                    r"\par\noindent\makebox[\linewidth][c]{"
                    + image_tex(info)
                    + r"}\par"
                    for info in images
                )
        return self._guard(group), side and answer_lines > 0 and last

    def _guard(self, body):
        body, self._lead_in = self._lead_in + body, ''
        return "\n" + r"\LayoutKeep{" + body + "}\n"


TABLE_PROBE_MACROS = r"""
\newwrite\LayoutMeasures
\immediate\openout\LayoutMeasures=\jobname.measures
\newsavebox{\LayoutProbeBox}
\newsavebox{\LayoutFitA}\newsavebox{\LayoutFitB}\newsavebox{\LayoutFitC}
\newdimen\LayoutRemaining
\newcommand{\LayoutTableProbe}[3]{\begingroup
  \setbox\LayoutProbeBox=\vbox{\hsize=\linewidth #3\par}
  \immediate\write\LayoutMeasures{T|#1|#2|\number\dimexpr\ht\LayoutProbeBox+\dp\LayoutProbeBox\relax}
  \endgroup}
"""


def table_choices(measurements: str) -> dict[str, int]:
    costs = {}
    for line in measurements.splitlines():
        kind, key, index, height = line.split("|")
        if kind == "T":
            costs.setdefault(key, {})[int(index)] = int(height)
    result = {}
    for key, variants in costs.items():
        best = min(variants, key=lambda index: (variants[index], index))
        result[key] = best if variants[0] - variants[best] > 65536 else 0
    return result


def continuation_footer(positions: str) -> str:
    ranges = {}
    answer_pages = {}
    for line in positions.splitlines():
        label, page, *_ = line.split("|")
        kind, key, _slot, edge = label.split(":")
        page = int(page)
        if kind == "Q":
            ranges.setdefault(key, {})[edge] = page
        if kind == "A":
            answer_pages.setdefault(int(key), set()).add(page)
    labels = {}
    for key, pair in ranges.items():
        if "start" not in pair or "end" not in pair:
            continue
        mode, number = key.split("-")
        number = int(number)
        for page in range(pair["start"] + 1, pair["end"] + 1):
            label = (
                f"第 {number} 题解析续页" if mode == "answer" else f"第 {number} 题续题"
            )
            if mode == "question" and page in answer_pages.get(number, set()):
                label = (
                    f"第 {number} 题续题及作答区"
                    if page <= pair.get("bodyend", pair["end"])
                    else f"第 {number} 题续答区"
                )
            labels.setdefault(page, []).append(label)
    return (
        r"\fancyfoot[L]{\parbox[b]{.43\textwidth}{\scriptsize "
        + "".join(
            rf"\ifnum\value{{page}}={page}\relax " + ("；".join(labels[page])) + r"\fi "
            for page in sorted(labels)
        )
        + "}}"
    )
