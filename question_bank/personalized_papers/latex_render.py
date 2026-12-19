"""Shared math translation, image preparation and local Tectonic compiler."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from question_bank.personalized_papers.rendering import PaperRenderError
from question_bank.services.calculation_layout import calculation_word_layout

EMU_PER_MM = 36000
_IMAGE_INLINE_MAX_HEIGHT_MM = 22.0
_IMAGE_MAX_EDGE_PX = 1000

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_M = "http://schemas.openxmlformats.org/officeDocument/2006/math"

_LATEX_SPECIAL = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
    # 宋体没有平行四边形符号，借用 Windows 自带的 Segoe UI Symbol。
    "▱": r"{\fontspec{Segoe UI Symbol}▱}",
}

_OPTION_LETTER = re.compile(r"^\s*[A-DＡ-Ｄ][.、．]")
_LEADING_NUMBER = re.compile(r"^\s*\d+\s*[.、．](?!\d)\s*")


class LatexRenderError(PaperRenderError):
    """The LaTeX path could not produce a paper body."""


def _escape_latex(text: str) -> str:
    return "".join(_LATEX_SPECIAL.get(char, char) for char in text)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _math_latex(node: ET.Element) -> str:
    """Translate supported Word equation structures, never flatten unknown ones."""
    name = _local_name(node.tag)

    def part(key: str) -> str:
        element = node.find(f"{{{_M}}}{key}")
        if element is None:
            raise LatexRenderError(f"Word math {name} is missing {key}")
        return _math_latex(element)

    def prop(key: str, default: str) -> str:
        element = node.find(f"{{{_M}}}{name}Pr/{{{_M}}}{key}")
        return default if element is None else str(element.get(f"{{{_M}}}val", default))

    properties = {
        "limUppPr": {"ctrlPr"}, "limLowPr": {"ctrlPr"},
        "radPr": {"degHide", "ctrlPr"}, "fPr": {"type", "ctrlPr"},
        "sSupPr": {"ctrlPr"}, "sSubPr": {"ctrlPr"}, "sSubSupPr": {"alnScr", "ctrlPr"},
        "sPrePr": {"ctrlPr"}, "dPr": {"begChr", "endChr", "sepChr", "grow", "shp", "ctrlPr"},
        "barPr": {"pos", "ctrlPr"}, "accPr": {"chr", "ctrlPr"}, "funcPr": {"ctrlPr"},
        "mPr": {"baseJc", "mcs", "plcHide", "rSp", "rSpRule", "cGp", "cGpRule", "cSp", "ctrlPr"},
        "eqArrPr": {"baseJc", "maxDist", "objDist", "rSp", "rSpRule", "ctrlPr"},
        "oMathParaPr": {"jc"}, "argPr": {"argSz"}, "ctrlPr": {"rPr"},
        "rPr": {"sty", "nor", "lit", "brk", "scr", "aln", "rFonts", "b", "bCs", "i", "iCs", "color", "sz", "szCs", "lang", "kern"},
        "boxPr": {"opEmu", "noBreak", "diff", "brk", "aln", "ctrlPr"},
    }
    if node.tag in {f"{{{_W}}}bookmarkStart", f"{{{_W}}}bookmarkEnd"}:
        return ""
    if name in properties:
        if any(_local_name(child.tag) not in properties[name] for child in node):
            raise LatexRenderError(f"unsupported Word math property in {name}")
        if name == "rPr" and any(
            _local_name(child.tag) == "scr" and child.get(f"{{{_M}}}val", "roman") != "roman"
            for child in node
        ):
            raise LatexRenderError("unsupported Word math alphabet")
        return ""
    for child in node:
        if _local_name(child.tag).endswith("Pr"):
            _math_latex(child)
    if name == "t":
        symbols = {
            "−": "-", "×": r"\times ", "÷": r"\div ", "±": r"\pm ",
            "≤": r"\le ", "≥": r"\ge ", "≠": r"\ne ", "≈": r"\approx ",
            "∞": r"\infty ", "∈": r"\in ", "∠": r"\angle ", "°": r"{}^{\circ}",
            "π": r"\pi ", "α": r"\alpha ", "β": r"\beta ", "γ": r"\gamma ",
            "θ": r"\theta ", "Δ": r"\Delta ", "·": r"\cdot ", "…": r"\ldots ",
            "△": r"\triangle ", "∥": r"\parallel ", "⊥": r"\perp ", "∴": r"\therefore ", "∵": r"\because ",
            "′": "'", "＝": "=", "﹣": "-", "（": "(", "）": ")", "＞": ">", "＜": "<",
            "²": r"{}^{2}", "³": r"{}^{3}", "⋅": r"\cdot ", "→": r"\rightarrow ",
            "⋯": r"\cdots ", "⊙": r"\odot ", "□": r"\square ", "⌢": r"\frown ",
            "★": r"\text{\fontspec{SimSun}★}",
            "―": r"\text{\fontspec{SimSun}―}",
            "▱": r"\text{\fontspec{Segoe UI Symbol}▱}",
            "，": r"\text{，}", "：": r"\text{：}", "．": r"\text{．}",
            "；": r"\text{；}", "？": r"\text{？}", "ㅤ": r"\quad ", " ": r"\;",
            "≌": r"\mathrel{\text{\fontspec{Cambria Math}≌}}",
            **{char: r"\text{\fontspec{SimSun}" + char + "}" for char in "①②③④"},
            " ": r"\,", "\u2009": r"\,", "\u2004": r"\;", "▵": r"\triangle ",
            "{": r"\{", "}": r"\}", "_": r"\_", "^": r"\wedge ",
        }
        chunks = re.split(r"([\u3400-\u9fff]+)", node.text or "")
        if any(ord(char) > 127 and char not in symbols and not re.fullmatch(r"[\u3400-\u9fff]", char)
               for char in node.text or ""):
            raise LatexRenderError("unsupported Word math character")
        return "".join(
            r"\text{" + _escape_latex(chunk) + "}" if re.fullmatch(r"[\u3400-\u9fff]+", chunk)
            else "".join(symbols.get(char, _escape_latex(char)) for char in chunk)
            for chunk in chunks
        )
    if name in {"oMath", "oMathPara", "r", "e", "num", "den", "deg", "sub", "sup", "fName", "lim", "box"}:
        return "".join(_math_latex(child) for child in node)
    if name == "rad":
        degree = node.find(f"{{{_M}}}deg")
        index = _math_latex(degree) if degree is not None else ""
        if prop("degHide", "0") in {"1", "true", "on"}:
            index = ""
        return r"\sqrt" + (f"[{index}]" if index else "") + "{" + part("e") + "}"
    if name == "f":
        style = prop("type", "bar")
        numerator, denominator = part("num"), part("den")
        if style == "bar":
            return rf"\frac{{{numerator}}}{{{denominator}}}"
        if style == "noBar":
            return rf"\genfrac{{}}{{}}{{0pt}}{{}}{{{numerator}}}{{{denominator}}}"
        if style == "lin":
            return rf"{{{numerator}}}/{{{denominator}}}"
        raise LatexRenderError(f"unsupported Word math fraction: {style}")
    if name in {"sSup", "sSub", "sSubSup", "sPre"}:
        base = "{" + part("e") + "}"
        sub = "_{" + part("sub") + "}" if name != "sSup" else ""
        sup = "^{" + part("sup") + "}" if name != "sSub" else ""
        return "{}" + sub + sup + base if name == "sPre" else base + sub + sup
    if name == "d":
        delimiters = {"(": "(", ")": ")", "[": "[", "]": "]", "{": r"\{", "}": r"\}", "|": "|", "": "."}
        left, right, separator = prop("begChr", "("), prop("endChr", ")"), prop("sepChr", "|")
        separators = {"|": "|", ",": ",", "，": ",", ";": ";", "；": ";", "": ""}
        if left not in delimiters or right not in delimiters:
            raise LatexRenderError("unsupported Word math delimiter")
        expressions = [_math_latex(child) for child in node if _local_name(child.tag) == "e"]
        if len(expressions) > 1 and separator not in separators:
            raise LatexRenderError("unsupported Word math separator")
        return r"\left" + delimiters[left] + separators.get(separator, "").join(expressions) + r"\right" + delimiters[right]
    if name in {"limUpp", "limLow"}:
        command = r"\overset" if name == "limUpp" else r"\underset"
        return command + "{" + part("lim") + "}{" + part("e") + "}"
    if name == "bar":
        command = r"\underline" if prop("pos", "top") == "bot" else r"\overline"
        return command + "{" + part("e") + "}"
    if name == "acc":
        command = {"̂": r"\hat", "̅": r"\overline", "⃗": r"\vec", "→": r"\vec"}.get(prop("chr", "̂"))
        if command is not None:
            return command + "{" + part("e") + "}"
    if name == "func":
        return part("fName") + r"\," + part("e")
    if name in {"eqArr", "m"}:
        if name == "eqArr":
            rows = [_math_latex(child) for child in node if _local_name(child.tag) == "e"]
            environment = "gathered"
        else:
            rows = [" & ".join(_math_latex(cell) for cell in row if _local_name(cell.tag) == "e")
                    for row in node if _local_name(row.tag) == "mr"]
            environment = "matrix"
        return rf"\begin{{{environment}}}" + r" \\ ".join(rows) + rf"\end{{{environment}}}"
    raise LatexRenderError(f"unsupported Word math structure: {name}")


def _vml_line_tex(picture: ET.Element) -> str | None:
    """Preserve a legacy straight rule at its stored paragraph-relative offset."""
    lines = [node for node in picture if _local_name(node.tag) == 'line']
    if (len(lines) != 1 or len(picture) != 1
            or any(_local_name(node.tag) not in {'pict', 'line', 'path', 'fill', 'stroke', 'imagedata', 'lock'}
                   for node in picture.iter())
            or any(node.get(f'{{{_R}}}id') for node in picture.iter())):
        return None
    line = lines[0]
    if line.get('strokecolor') not in {None, 'black', '#000000'} or line.get('stroked') not in {None, 't', 'true', '1'}:
        return None
    for stroke in line:
        if _local_name(stroke.tag) == 'stroke' and any(
                key.endswith('arrow') and value != 'none' or key == 'dashstyle' and value != 'solid'
                for key, value in stroke.attrib.items()):
            return None
    style = dict(item.split(':', 1) for item in str(line.get('style') or '').split(';') if ':' in item)
    def points(value):
        match = re.fullmatch(r'(-?\d+(?:\.\d+)?)(pt|mm|cm|in)?', str(value or '0').strip())
        if not match:
            raise ValueError('unsupported VML line measurement')
        return float(match[1]) * {'pt': 1, 'mm': 72/25.4, 'cm': 72/2.54, 'in': 72, None: 1}[match[2]]
    try:
        width, height = points(style.get('width')), points(style.get('height'))
        left, top = points(style.get('margin-left', style.get('left'))), points(style.get('margin-top', style.get('top')))
    except ValueError:
        return None
    if min(width, height) < 0 or min(width, height) > 1 or max(width, height) <= 0:
        return None
    width, height = max(width, .4), max(height, .4)
    return (rf'\raisebox{{-{height + top:.3f}pt}}[0pt][0pt]{{\makebox[0pt][l]{{'
            rf'\hspace{{{left:.3f}pt}}\rule{{{width:.3f}pt}}{{{height:.3f}pt}}}}}}')


def _run_content(
    run: ET.Element,
    relationships: Mapping[str, str],
    *,
    data_root: Path,
    inline_max_height_mm: float = _IMAGE_INLINE_MAX_HEIGHT_MM,
    escape_text: Callable[[str], str] = _escape_latex,
    render_image: Callable | None = None,
    line_break: str = "\\\\\n",
) -> str:
    parts: list[str] = []

    def visit(node: ET.Element) -> None:
        name = _local_name(node.tag)
        if name in {"oMath", "oMathPara"}:
            math_text = _math_latex(node)
            if math_text.strip():
                parts.append(r"\(" + math_text + r"\)")
            return
        if name == "t" and node.text:
            parts.append(escape_text(node.text))
        elif name == "br":
            parts.append(line_break)
        elif name == "tab":
            parts.append("\\hspace{2em}")
        elif name == 'pict' and _vml_line_tex(node) is not None:
            parts.append(_vml_line_tex(node))
            return
        elif name == "drawing":
            parts.append((render_image or _inline_image)(
                node,
                relationships,
                data_root=data_root,
                max_height_mm=inline_max_height_mm,
            ))
            return
        else:
            for child in node:
                visit(child)

    visit(run)
    return "".join(parts)


def _run_latex_segments(
    paragraph: ET.Element,
    relationships: Mapping[str, str],
    *,
    data_root: Path,
    inline_max_height_mm: float = _IMAGE_INLINE_MAX_HEIGHT_MM,
    escape_text: Callable[[str], str] = _escape_latex,
    render_image: Callable | None = None,
    line_break: str = "\\\\\n",
) -> str:
    """Walk one ``w:p`` and emit LaTeX for runs, breaks, OMML and drawings."""
    parts: list[str] = []
    for child in paragraph:
        name = _local_name(child.tag)
        if name in ("r", "hyperlink"):
            runs = [child] if name == "r" else list(child)
            for run in runs:
                if _local_name(run.tag) != "r":
                    continue
                content = _run_content(
                    run,
                    relationships,
                    data_root=data_root,
                    inline_max_height_mm=inline_max_height_mm,
                    escape_text=escape_text,
                    render_image=render_image,
                    line_break=line_break,
                )
                if not content:
                    continue
                rpr = run.find(f"{{{_W}}}rPr")
                if rpr is not None:
                    vert = rpr.find(f"{{{_W}}}vertAlign")
                    if vert is not None:
                        align = str(vert.get(f"{{{_W}}}val") or "")
                        if align == "superscript":
                            content = f"\\textsuperscript{{{content}}}"
                        elif align == "subscript":
                            content = f"\\textsubscript{{{content}}}"
                    underline = rpr.find(f"{{{_W}}}u")
                    if underline is not None and str(
                        underline.get(f"{{{_W}}}val") or "single"
                    ) not in ("none", ""):
                        plain = "".join(child.text or "" for child in run.findall(f"{{{_W}}}t"))
                        if (len(plain) >= 10 and vert is None
                                and all(_local_name(child.tag) in {"rPr", "t"} for child in run)):
                            # An underlined Chinese answer can span a line. Keep
                            # formulas, numbers and closing punctuation together.
                            words = re.split(r"(?<=[\u3400-\u9fff，；、])(?=[\u3400-\u9fff])", plain)
                            content = r"\allowbreak{}".join(r"\underline{" + escape_text(word) + "}" for word in words)
                        else:
                            content = f"\\underline{{{content}}}"
                    for property_name, command in (('b', 'textbf'), ('i', 'textit')):
                        style = rpr.find(f'{{{_W}}}{property_name}')
                        if style is not None and str(style.get(f'{{{_W}}}val') or '1').lower() not in {'0', 'false', 'off'}:
                            content = f'\\{command}{{{content}}}'
                    color = rpr.find(f'{{{_W}}}color')
                    value = str(color.get(f'{{{_W}}}val') or '') if color is not None else ''
                    if re.fullmatch(r'[0-9a-fA-F]{6}', value):
                        content = rf'\textcolor[HTML]{{{value}}}{{{content}}}'
                parts.append(content)
        elif name in ("oMath", "oMathPara"):
            math_text = _math_latex(child)
            if math_text.strip():
                parts.append(r"\(" + math_text + r"\)")
    return "".join(parts)


def _inline_image(
    drawing: ET.Element,
    relationships: Mapping[str, str],
    *,
    data_root: Path,
    max_height_mm: float = _IMAGE_INLINE_MAX_HEIGHT_MM,
) -> str:
    embed = None
    for blip in drawing.iter(f"{{{_A}}}blip"):
        embed = blip.get(f"{{{_R}}}embed")
        if embed:
            break
    if not embed or embed not in relationships:
        raise LatexRenderError("question image is missing its frozen asset")
    asset = (data_root / relationships[embed]).resolve()
    root = data_root.resolve()
    if root not in asset.parents or not asset.is_file():
        raise LatexRenderError("question image is missing its frozen asset")
    asset = _prepare_image(asset, data_root=data_root)
    return (
        "\\raisebox{-0.72\\height}{"
        f"\\includegraphics[height={max_height_mm}mm]{{{_tex_path(asset)}}}"
        "}"
    )


def _tex_path(path: Path) -> str:
    return path.as_posix()


def _prepare_image(asset: Path, *, data_root: Path) -> Path:
    """Return a print-ready copy of the frozen image (downscaled/recompressed).

    题库原图多为整页照片（单张约 1MB），直接进 PDF 会膨胀数倍；
    统一压缩到印刷足够的一千像素宽，按内容哈希缓存复用。
    """
    import hashlib as _hashlib

    from PIL import Image

    digest = _hashlib.sha256(asset.read_bytes()).hexdigest()
    cache_dir = (
        data_root.resolve() / "question_bank" / "personalized_papers" / "image_cache"
    )
    for extension in (".jpg", ".png"):
        cached = cache_dir / f"{digest}{extension}"
        if cached.is_file():
            return cached
    cache_dir.mkdir(parents=True, exist_ok=True)
    try:
        with Image.open(asset) as source:
            has_alpha = source.mode in ("RGBA", "LA", "PA") or (
                source.mode == "P" and "transparency" in source.info
            )
            image = source.convert("RGBA" if has_alpha else "RGB")
            width, height = image.size
            if max(width, height) > _IMAGE_MAX_EDGE_PX:
                ratio = _IMAGE_MAX_EDGE_PX / max(width, height)
                image = image.resize(
                    (
                        max(1, int(round(width * ratio))),
                        max(1, int(round(height * ratio))),
                    ),
                    Image.LANCZOS,
                )
            if has_alpha:
                target = cache_dir / f"{digest}.png"
                from backend.files.storage_ledger import track_storage_files
                with track_storage_files(target):
                    image.save(target, format="PNG", optimize=True)
            else:
                target = cache_dir / f"{digest}.jpg"
                from backend.files.storage_ledger import track_storage_files
                with track_storage_files(target):
                    image.save(target, format="JPEG", quality=85, optimize=True)
        return target
    except Exception as exc:
        raise LatexRenderError("question image could not be recompressed") from exc


def calculation_latex_rows(
    blocks: Sequence[Mapping[str, Any]], *,
    number: int | str,
    render_paragraph: Callable[[ET.Element], str],
) -> list[str] | None:
    layout = calculation_word_layout(
        blocks, selected_parts=bool(blocks and blocks[0].get("selected_calculation_parts")),
    )
    if layout is None:
        return None
    heading = render_paragraph(ET.fromstring(layout.heading)) if layout.heading else ""
    parts = [
        rf"\makebox[3.2em][l]{{{_escape_latex(part.label)}}}"
        + render_paragraph(ET.fromstring(part.body))
        for part in layout.parts
    ]
    # Keep a short expression in box 0 until the next expression is measured.
    return [
        rf"\noindent\textbf{{{number}.}} {heading}\par" + "\n",
        r"""\begingroup
\setbox0=\hbox{}
\def\calculationpart#1{%
  \setbox2=\hbox{#1}%
  \ifdim\wd2>.48\linewidth
    \ifdim\wd0>0pt \noindent\box0\par \setbox0=\hbox{}\fi
    {\raggedright\hangindent=3.2em\hangafter=1\noindent #1\par}%
  \else
    \ifdim\wd0>0pt
      \noindent\makebox[.5\linewidth][l]{\box0}\box2\par \setbox0=\hbox{}%
    \else \setbox0=\box2 \fi
  \fi}
""",
        *(rf"\calculationpart{{{part}}}" + "\n" for part in parts),
        "\\ifdim\\wd0>0pt \\noindent\\box0\\par\\fi\n\\endgroup\n",
    ]


_HEADER = r"""\documentclass[11pt]{article}
\usepackage{xeCJK}
\usepackage{graphicx}
\usepackage{geometry}
\usepackage{fancyhdr}
\usepackage{amssymb}
\usepackage{amsmath}
\usepackage{xcolor}
\geometry{a4paper,top=20mm,bottom=28mm,left=18mm,right=18mm}
\setCJKmainfont[AutoFakeBold=2.5]{SimSun}
\setmainfont{SimSun}
\linespread{1.1}
\setlength{\parindent}{0pt}
\setlength{\parskip}{4pt}
\pagestyle{fancy}
\fancyhf{}
\fancyhead[C]{\small __HEADER_LINE__}
\fancyfoot[C]{\small 第~\thepage~页}
\fancypagestyle{titlepage}{\fancyhf{}\fancyhead[C]{\begin{tabular}[c]{@{}c@{}}{\large\bfseries __TITLE__}\\[1.5mm]{\small __HEADER_LINE__}\end{tabular}}\fancyfoot[C]{\small 第~\thepage~页}}
\renewcommand{\headrulewidth}{0pt}
\newsavebox{\qbox}
\begin{document}
\thispagestyle{titlepage}
"""

_FOOTER = "\\end{document}\n"


class TectonicCompiler:
    """Compile LaTeX sources through a bundled or system tectonic binary."""

    def __init__(
        self,
        executable: Path | None = None,
        *,
        timeout_seconds: int = 180,
    ) -> None:
        candidate = executable or _default_tectonic()
        self.executable = candidate if candidate and candidate.is_file() else None
        self.timeout_seconds = int(timeout_seconds)

    @property
    def available(self) -> bool:
        return self.executable is not None

    def compile(
        self, tex_source: str, output_pdf: Path, *,
        auxiliary_directory: Path | None = None, offline: bool = False,
        validate_layout: bool = False, measure_only: bool = False,
    ) -> None:
        if self.executable is None:
            raise LatexRenderError("no tectonic engine is available")
        destination = Path(output_pdf).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        from contextlib import ExitStack as _StorageExitStack
        from pathlib import Path as _StoragePath
        from backend.files.storage_ledger import track_storage_files
        with _StorageExitStack() as _storage_lifecycle_927:
            work_parent = None
            if offline and os.name == "nt" and not tempfile.gettempdir().isascii():
                # Export directories are writable even when the Windows user profile
                # has a Chinese name. Fontconfig needs an ASCII font directory.
                if destination.parent.as_posix().isascii():
                    work_parent = destination.parent
            with tempfile.TemporaryDirectory(
                prefix="latex-render-",
                dir=work_parent,
                ignore_cleanup_errors=True,
            ) as temporary:
                _storage_lifecycle_927.enter_context(track_storage_files(_StoragePath(temporary)))
                work = Path(temporary)
                tex_path = work / "paper.tex"
                options = ["--only-cached", "--untrusted"] if offline else []
                if offline:
                    # xdvipdfmx needs the physical Type 1 fonts as well as the
                    # metrics used by the measurement pass.
                    with zipfile.ZipFile(Path(__file__).with_name("ams-math-fonts.zip")) as fonts:
                        fonts.extractall(work, members=[name for name in fonts.namelist()
                                                        if name.endswith((".tfm", ".pfb"))])
                if auxiliary_directory is not None:
                    # The measured export caller controls its own layout passes.
                    options.extend(["--keep-intermediates", "--reruns", "0"])
                if measure_only:
                    options.extend(["--outfmt", "xdv"])
                environment = os.environ.copy()
                if offline and os.name == "nt":
                    from xml.sax.saxutils import escape
                    fonts = Path(environment.get("WINDIR", "C:/Windows")) / "Fonts"
                    # Measured passes for one paper share the same temporary
                    # directory. Reuse its subset when it covers the next pass.
                    font_work = work
                    if auxiliary_directory is not None and auxiliary_directory.resolve().as_posix().isascii():
                        font_work = auxiliary_directory.resolve()
                        font_work.mkdir(parents=True, exist_ok=True)
                    tex_source, font_dir = _prepare_simsun_font(tex_source, font_work, fonts)
                    fontconfig = work / "fonts.conf"
                    from backend.files.storage_ledger import track_storage_files
                    with track_storage_files(fontconfig):
                        fontconfig.write_text(
                            '<fontconfig><dir>' + escape(fonts.as_posix()) + '</dir><cachedir>'
                            + escape((work / "font-cache").as_posix()) + '</cachedir>'
                            + ('<dir>' + escape(font_dir.as_posix()) + '</dir>' if font_dir else '')
                            + '</fontconfig>',
                            encoding="utf-8",
                        )
                    environment["FONTCONFIG_FILE"] = str(fontconfig)
                from backend.files.storage_ledger import track_storage_files
                with track_storage_files(tex_path):
                    tex_path.write_text(tex_source, encoding="utf-8")
                completed = subprocess.run(
                    [
                        str(self.executable),
                        *options,
                        "--keep-logs",
                        "--outdir",
                        str(work),
                        str(tex_path),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.timeout_seconds,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    env=environment,
                )
                produced = work / ("paper.xdv" if measure_only else "paper.pdf")
                if completed.returncode != 0 or not produced.is_file():
                    log_tail = (completed.stdout or "")[-600:]
                    raise LatexRenderError(
                        f"tectonic failed to compile the paper: {log_tail}"
                    )
                diagnostics = (completed.stdout or "") + (completed.stderr or "")
                if validate_layout and any(marker in diagnostics for marker in (
                    "Missing character:", r"Overfull \hbox", r"Overfull \vbox",
                )):
                    raise LatexRenderError("LaTeX layout contains missing glyphs or overflowing content")
                from backend.files.storage_ledger import track_storage_files
                if not measure_only:
                    with track_storage_files(destination):
                        shutil.copyfile(produced, destination)
                if auxiliary_directory is not None:
                    auxiliary_directory.mkdir(parents=True, exist_ok=True)
                    for suffix in (".positions", ".measures"):
                        source = work / ("paper" + suffix)
                        if source.is_file():
                            from backend.files.storage_ledger import track_storage_files
                            with track_storage_files(auxiliary_directory / source.name):
                                shutil.copyfile(source, auxiliary_directory / source.name)


_SIMSUN_COMMAND = re.compile(
    r"(\\(?:setmainfont|setCJKmainfont|fontspec)\s*(?:\[[^\]]*\]\s*)?|"
    r"\\newfontfamily\s*(?:\{\\[A-Za-z]+\}|\\[A-Za-z]+)\s*(?:\[[^\]]*\]\s*)?)\{SimSun\}"
)


def _prepare_simsun_font(tex_source: str, work: Path, fonts: Path) -> tuple[str, Path | None]:
    """Keep font geometry, but avoid loading the full TTC for every font size."""
    original = fonts / "simsun.ttc"
    # Fontconfig on this Windows engine cannot scan a non-ASCII font directory.
    if not _SIMSUN_COMMAND.search(tex_source) or not original.is_file() or not work.as_posix().isascii():
        return tex_source, None
    from fontTools import subset
    from fontTools.ttLib import TTFont
    from backend.files.storage_ledger import track_storage_files

    font_dir = work / "subset-fonts"
    requested = set(tex_source) | set("汉一中字国")
    characters = font_dir / "characters.txt"
    def apply_subset():
        return _SIMSUN_COMMAND.sub(lambda match: match[1] + "{Export SimSun}", tex_source), font_dir
    if characters.is_file() and requested <= set(characters.read_text(encoding="utf-8")):
        return apply_subset()
    with TTFont(original, fontNumber=0, lazy=True, recalcBBoxes=False, recalcTimestamp=False) as font:
        if font["OS/2"].fsType & 0x0302:
            return tex_source, None
        options = subset.Options(
            retain_gids=True, layout_features=["*"], name_IDs=["*"], name_languages=["*"], name_legacy=True,
            hinting=True, notdef_outline=True, passthrough_tables=True,
            recalc_bounds=False, recalc_timestamp=False, recalc_average_width=False, recalc_max_context=False,
        )
        worker = subset.Subsetter(options=options)
        # Include punctuation and reference characters used internally by xeCJK.
        unicodes = (set(range(32, 256)) | set(range(0x2000, 0x2070))
                    | set(range(0x3000, 0x3040)) | set(range(0xFF00, 0xFFF0))
                    | set(map(ord, tex_source + "汉一中字国")))
        worker.populate(unicodes=unicodes)
        worker.subset(font)
        names = {1: "Export SimSun", 3: "ExportSimSun-Temporary", 4: "Export SimSun",
                 6: "ExportSimSun", 16: "Export SimSun"}
        for record in list(font["name"].names):
            if record.nameID in names:
                font["name"].setName(names[record.nameID], record.nameID,
                                     record.platformID, record.platEncID, record.langID)
        font_dir.mkdir(exist_ok=True)
        with track_storage_files(font_dir / "export-simsun.ttf"):
            font.save(font_dir / "export-simsun.ttf")
    characters.write_text("".join(sorted(requested)), encoding="utf-8")
    return apply_subset()


def _default_tectonic() -> Path | None:
    bundled = (
        Path(__file__).resolve().parents[2]
        / "runtime"
        / "tectonic"
        / "tectonic.exe"
    )
    if bundled.is_file():
        return bundled
    found = shutil.which("tectonic")
    return Path(found) if found else None
