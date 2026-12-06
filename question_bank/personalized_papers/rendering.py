from __future__ import annotations

from backend.file_access import ControlledFileForbidden, resolve_controlled_path
from question_bank.atomic_files import replace_with_retry

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from queue import Empty, Queue
from typing import TYPE_CHECKING, Any, Protocol

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Mm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from PIL import Image

if TYPE_CHECKING:
    import fitz

from question_bank.document_pipeline import (
    SharedWordQuestionRenderer,
    WordStyleProfile,
    add_answer_space,
    answer_space_lines,
    build_math_expression,
    rich_block_text,
)
from question_bank.document_pipeline.contracts import math_expression_from_payload
from question_bank.document_pipeline.word_renderer import reflow_word_calculation
from question_bank.services.rich_content_service import (
    strip_leading_question_number,
    strip_question_source_score,
    strip_question_source_score_blocks,
)

LAYOUT_VERSION = "personalized-paper-school-a4-v4"
PAGE_IDENTITY_VERSION = "P4P2"
LEGACY_PAGE_IDENTITY_VERSION = "P4P1"
DOCX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
PDF_MEDIA_TYPE = "application/pdf"

_INK = RGBColor(30, 41, 59)
_BLUE = RGBColor(30, 84, 120)
_MUTED = RGBColor(100, 116, 139)
_FONT_LATIN = "Times New Roman"
# 宋体是中文试卷常规正文字体；转换器可以子集化嵌入。
# 微软雅黑会被整体嵌入（约 19MB），导致每份 PDF 超过 12MB。
_FONT_EAST_ASIA = "SimSun"
_MATH_RUN = re.compile(r"\$\$(.+?)\$\$|\$(.+?)\$", re.DOTALL)


class PaperRenderError(RuntimeError):
    pass


class PdfConversionAdapter(Protocol):
    def convert(self, source_docx: Path, output_pdf: Path) -> None: ...


class OfficePdfConverter:
    """Convert a reviewed DOCX through WPS/Word or a local LibreOffice binary."""

    def __init__(self, *, timeout_seconds: int = 120) -> None:
        self.timeout_seconds = int(timeout_seconds)
        self._reuse_office = False
        self._office_process = None
        self._office_output: Queue = Queue()
        self._office_reader = None

    @contextmanager
    def batch_session(self):
        """Reuse one local Office process for this batch, opened only if needed."""
        converter = OfficePdfConverter(timeout_seconds=self.timeout_seconds)
        converter._reuse_office = os.name == "nt"
        try:
            yield converter
        finally:
            converter._close_office_session()

    def _close_office_session(self) -> None:
        process = self._office_process
        self._office_process = None
        if process is None:
            return
        try:
            if process.poll() is None:
                try:
                    process.stdin.write("\n")
                    process.stdin.flush()
                    process.wait(timeout=10)
                except (OSError, subprocess.TimeoutExpired):
                    process.kill()
                    process.wait()
        finally:
            if self._office_reader is not None:
                self._office_reader.join(timeout=1)
            process.stdin.close()
            process.stdout.close()

    def _convert_in_office_session(self, source: Path, destination: Path) -> bool:
        script = Path(__file__).with_name("office_to_pdf.ps1")
        pwsh = shutil.which("pwsh") or r"C:\Program Files\PowerShell\7\pwsh.exe"
        if not Path(pwsh).is_file() or not script.is_file():
            return False
        if self._office_process is None:
            self._office_output = Queue()
            process = subprocess.Popen(
                [str(pwsh), "-NoLogo", "-NoProfile", "-File", str(script), "-BatchMode"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._office_process = process
            output = self._office_output

            def read_responses():
                try:
                    for line in process.stdout:
                        if line.startswith("P4PDF:"):
                            output.put(line[6:].strip())
                finally:
                    output.put(None)

            self._office_reader = threading.Thread(target=read_responses, daemon=True)
            self._office_reader.start()
        try:
            process = self._office_process
            process.stdin.write(json.dumps({"input": str(source), "output": str(destination)}, ensure_ascii=False) + "\n")
            process.stdin.flush()
            response = self._office_output.get(timeout=self.timeout_seconds)
            if response is None or not json.loads(response).get("ok"):
                self._close_office_session()
                return False
            return destination.is_file() and destination.stat().st_size > 0
        except (OSError, Empty, ValueError):
            self._close_office_session()
            return False

    def convert(self, source_docx: Path, output_pdf: Path) -> None:
        source = Path(source_docx).resolve()
        destination = Path(output_pdf).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        if self._reuse_office and self._convert_in_office_session(source, destination):
            return
        if os.name == "nt":
            script = Path(__file__).with_name("office_to_pdf.ps1")
            pwsh = shutil.which("pwsh") or r"C:\Program Files\PowerShell\7\pwsh.exe"
            if Path(pwsh).exists() and script.is_file():
                completed = subprocess.run(
                    [
                        str(pwsh),
                        "-NoLogo",
                        "-NoProfile",
                        "-File",
                        str(script),
                        "-InputPath",
                        str(source),
                        "-OutputPath",
                        str(destination),
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_seconds,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if (
                    completed.returncode == 0
                    and destination.is_file()
                    and destination.stat().st_size > 0
                ):
                    return
        executable = shutil.which("soffice") or shutil.which("libreoffice")
        if executable:
            completed = subprocess.run(
                [
                    executable,
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(destination.parent),
                    str(source),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
            )
            produced = destination.parent / f"{source.stem}.pdf"
            if completed.returncode == 0 and produced.is_file():
                if produced != destination:
                    replace_with_retry(produced, destination)
                if destination.stat().st_size > 0:
                    return
        raise PaperRenderError("no compatible DOCX to PDF converter is available")


def render_review_docx(
    snapshot: Mapping[str, Any],
    *,
    data_root: Path,
    output_path: Path,
) -> tuple[dict[str, Any], ...]:
    document = Document()
    _configure_document(document)
    student = _mapping(snapshot.get("student"))
    items = snapshot_records(snapshot.get("items"))
    paper_id = str(snapshot["paper_instance_id"])
    formula_fallbacks: list[dict[str, Any]] = []
    renderer = SharedWordQuestionRenderer(
        style=WordStyleProfile(
            body_font=_FONT_EAST_ASIA,
            body_font_ascii=_FONT_LATIN,
            body_size_pt=11,
            formula_size_pt=11,
            line_spacing=1.1,
        ),
        asset_resolver=lambda value: _controlled_asset_path(data_root, value),
    )

    name_line = (
        f"姓名：{student.get('student_name') or student.get('student_code') or student.get('student_id')}"
        f"    班级：{student.get('class_id') or '________'}"
        "    日期：____年__月__日"
    )
    section = document.sections[0]
    section.different_first_page_header_footer = True
    header = section.header.paragraphs[0]
    header.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_run(header, name_line, size=9, color=_MUTED)
    _add_hidden_run(header, paper_id)

    config = _mapping(_mapping(snapshot.get("draft")).get("config"))
    title = (
        "个性化训练卷"
        if str(config.get("paper_mode") or "individual") == "individual"
        else "训练卷"
    )
    first_header = section.first_page_header
    title_paragraph = first_header.paragraphs[0]
    title_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_run(title_paragraph, title, size=16, bold=True, color=_INK)
    first_name = first_header.add_paragraph()
    first_name.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_run(first_name, name_line, size=9, color=_MUTED)
    _add_hidden_run(first_name, paper_id)

    # 隐藏实例身份码必须留在正文：inspect_docx 只扫描 body。
    marker = document.add_paragraph()
    marker.paragraph_format.space_before = Pt(0)
    marker.paragraph_format.space_after = Pt(0)
    marker.paragraph_format.keep_with_next = True
    _add_hidden_run(marker, paper_id)

    for index, item in enumerate(items, start=1):
        question = _mapping(item.get("question_snapshot"))
        context = _mapping(question.get("tagging_context"))
        question_type = str(context.get("question_type") or "")
        inline_prefix = f"{index}. "
        body_start = len(document.element.body) - 1  # exclude sectPr
        question_paragraph_start = len(document.paragraphs)
        question_text = str(context.get("question_text") or "")
        rich_result = renderer.add_rich_blocks(
            document,
            strip_question_source_score_blocks(
                strip_leading_question_number(
                    snapshot_records(question.get("rich_question_blocks")),
                    str(context.get("question_number") or ""),
                ),
                question_number=str(context.get("question_number") or ""),
            ),
            strip_leading_number=True,
            inline_prefix=inline_prefix,
            compact_standalone_images_with_text=(
                answer_space_lines(question_type, question_text) == 0
            ),
        )
        if not rich_result.appended:
            body = document.add_paragraph()
            body.paragraph_format.keep_with_next = True
            body.paragraph_format.space_after = Pt(0)
            body.paragraph_format.line_spacing = 1.1
            _add_run(body, inline_prefix, size=11, bold=True, color=_INK)
            expressions = tuple(
                math_expression_from_payload(value)
                for value in snapshot_records(question.get("math_expressions"))
            )
            if not expressions:
                images = snapshot_records(question.get("images"))
                fallback_asset = images[0].get("asset_path") if images else None
                fallback_sha256 = images[0].get("sha256") if images else None
                expressions = tuple(
                    build_math_expression(
                        expression_id=f"p4-{question.get('question_id') or index}-math-{expression_index}",
                        source=match.group(1) if match.group(1) is not None else match.group(2),
                        fallback_asset=str(fallback_asset) if fallback_asset else None,
                        fallback_sha256=str(fallback_sha256) if fallback_sha256 else None,
                    )
                    for expression_index, match in enumerate(
                        _MATH_RUN.finditer(str(context.get("question_text") or "")),
                        start=1,
                    )
                )
            if any(
                not expression.omml and not expression.fallback_asset
                for expression in expressions
            ):
                raise PaperRenderError(
                    "unsupported formula has no governed source image fallback"
                )
            formula_fallbacks.extend(
                asdict(fallback)
                for fallback in renderer.add_to_paragraph(
                    body,
                    strip_question_source_score(
                        str(
                            strip_leading_question_number(
                                [{"text": str(context.get("question_text") or "")}],
                                str(context.get("question_number") or ""),
                            )[0].get("text")
                        ),
                        question_number=str(context.get("question_number") or ""),
                    ),
                    question_id=str(
                        question.get("question_id")
                        or item.get("question_id")
                        or index
                    ),
                    expressions=expressions,
                )
            )
        reflow_word_calculation(
            document.element.body[body_start:-1], stem=question_text,
            inline_prefix=inline_prefix, style=renderer.style,
        )
        image_paragraph_start = len(document.paragraphs)
        _add_question_images(
            document,
            question,
            data_root=Path(data_root),
            skip_assets=set(rich_result.embedded_assets),
        )
        for image_paragraph in document.paragraphs[image_paragraph_start:]:
            image_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            image_paragraph.paragraph_format.keep_together = True
        question_paragraphs = document.paragraphs[question_paragraph_start:]
        minimum_lines = training_answer_lines(item, question_type, question_text)
        if minimum_lines:
            add_answer_space(
                document,
                question_paragraphs=question_paragraphs,
                minimum_lines=minimum_lines,
                content_width_dxa=renderer.style.content_width_dxa,
            )
        marker_target = _last_document_body_paragraph(document)
        if marker_target is None:
            marker_target = document.add_paragraph()
            marker_target.paragraph_format.space_after = Pt(0)
        _add_hidden_run(marker_target, f"任务题码：{item['task_item_code']}")

    footer = document.sections[0].footer.paragraphs[0]
    footer.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_run(footer, "第 ", size=8, color=_MUTED)
    _add_field(footer, "PAGE")
    _add_run(footer, " 页 / 共 ", size=8, color=_MUTED)
    _add_field(footer, "NUMPAGES")
    _add_run(footer, " 页", size=8, color=_MUTED)

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(output):
        document.save(output)
    if not output.is_file() or output.stat().st_size <= 0:
        raise PaperRenderError("review DOCX was not created")
    return tuple(formula_fallbacks)


def _footer_qr_rect(width: float, height: float) -> fitz.Rect:
    import fitz

    top = max(height - 72.0, 0.0)
    return fitz.Rect(width - 70.0, top, width - 18.0, top + 52.0)


def printed_qr_symbol_rect(payload: str, width: float, height: float) -> fitz.Rect:
    """Bounds of the printed black symbol, excluding the QR image's white border, in PDF points."""
    import cv2
    import fitz

    box = _footer_qr_rect(width, height)
    matrix = _qr_matrix(payload)
    x, y, w, h = cv2.boundingRect(cv2.bitwise_not(matrix))
    dx, dy = box.width / matrix.shape[1], box.height / matrix.shape[0]
    return fitz.Rect(box.x0 + x * dx, box.y0 + y * dy, box.x0 + (x+w) * dx, box.y0 + (y+h) * dy)


def stamp_frozen_pdf(
    source_pdf: Path,
    output_pdf: Path,
    *,
    paper_instance_id: str,
    series_version: int,
    student_name: str,
    student_code: str,
    class_id: str,
    layout_version: str = LAYOUT_VERSION,
    identity_font_buffer: bytes | None = None,
) -> tuple[str, tuple[dict[str, Any], ...]]:
    import fitz

    source = fitz.open(source_pdf)
    try:
        if source.page_count <= 0:
            raise PaperRenderError("converted PDF has no pages")
        total_pages = source.page_count
        pages: list[dict[str, Any]] = []
        for page_number, page in enumerate(source, start=1):
            signature = page_code(
                paper_instance_id=paper_instance_id,
                series_version=series_version,
                page_number=page_number,
                total_pages=total_pages,
            )
            identity = page_identity(
                paper_instance_id=paper_instance_id,
                series_version=series_version,
                page_number=page_number,
                total_pages=total_pages,
                signature=signature,
            )
            qr = _qr_png(identity)
            width = float(page.rect.width)
            height = float(page.rect.height)
            qr_rect = _footer_qr_rect(width, height)
            footer_top = qr_rect.y0
            page.draw_rect(
                fitz.Rect(22.0, footer_top - 3.0, width - 18.0, height - 8.0),
                color=(1, 1, 1),
                fill=(1, 1, 1),
                overlay=True,
            )
            visible_name = str(student_name or student_code or "Student").strip()[:40]
            visible_class = str(class_id or "-").strip()[:30]
            visible_identity = (
                f"姓名：{visible_name}  班级：{visible_class}  "
                f"第 {page_number} 页 / 共 {total_pages} 页"
            )
            visible_font = "helv"
            font_path = _visible_identity_font()
            if font_path is not None:
                visible_font = "p4-cjk"
                font_buffer = identity_font_buffer or prepare_identity_font(visible_identity)
                page.insert_font(fontname=visible_font, fontbuffer=font_buffer)
            else:
                visible_identity = (
                    f"Student: {student_code or paper_instance_id[:12]}  "
                    f"Class: {visible_class}  Page {page_number}/{total_pages}"
                )
            page.insert_text(
                fitz.Point(26.0, footer_top + 13.0),
                visible_identity,
                fontsize=8.0,
                fontname=visible_font,
                color=(0.25, 0.32, 0.4),
                overlay=True,
            )
            page.insert_text(
                fitz.Point(26.0, footer_top + 27.0),
                (
                    f"编号 {paper_instance_id[:8].upper()}"
                    if visible_font != "helv"
                    else f"No. {paper_instance_id[:8].upper()}"
                ),
                fontsize=6.5,
                fontname=visible_font,
                color=(0.35, 0.4, 0.47),
                overlay=True,
            )
            page.insert_image(
                qr_rect,
                stream=qr,
                overlay=True,
            )
            pages.append(
                {
                    "page_number": page_number,
                    "total_pages": total_pages,
                    "page_identity": identity,
                    "page_signature": signature,
                    "layout_version": layout_version,
                    "width_points": width,
                    "height_points": height,
                }
            )
        output = Path(output_pdf)
        output.parent.mkdir(parents=True, exist_ok=True)
        # 盖章用 CJK 字体会被整体嵌入（雅黑约 19MB），保存前统一子集化。
        source.subset_fonts()
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(output):
            source.save(output, garbage=4, deflate=True)
    finally:
        source.close()

    pdf_sha256 = _file_sha256(output_pdf)
    with fitz.open(output_pdf) as frozen:
        if frozen.page_count != len(pages):
            raise PaperRenderError("frozen PDF page count changed")
        finalized: list[dict[str, Any]] = []
        for page, item in zip(frozen, pages, strict=True):
            pixmap = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
            finalized.append(
                {
                    **item,
                    "page_content_hash": hashlib.sha256(
                        pixmap.samples
                    ).hexdigest(),
                    "pdf_sha256": pdf_sha256,
                }
            )
    return pdf_sha256, tuple(finalized)


def _visible_identity_font() -> Path | None:
    candidates = (
        Path(r"C:\Windows\Fonts\msyh.ttc"),
        Path(r"C:\Windows\Fonts\simhei.ttf"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    )
    return next((path for path in candidates if path.is_file()), None)


def prepare_identity_font(text: str) -> bytes | None:
    """Subset the existing footer font once; retain the original glyphs/style."""
    path = _visible_identity_font()
    if path is None:
        return None
    stat = path.stat()
    characters = "".join(sorted(set(text + "姓名：班级：第页共0123456789 /Student-编号No.ABCDEF演算草稿区本页用于演算草稿，作答请写在题目下方的作答区。")))
    return _identity_font_subset(str(path), stat.st_mtime_ns, stat.st_size, characters)


@lru_cache(maxsize=32)
def _identity_font_subset(path: str, modified_ns: int, size: int, characters: str) -> bytes:
    # MuPDF's PDF subsets omit the reusable Unicode cmap. Subset the installed
    # font itself so the same small buffer can be inserted into another PDF.
    from fontTools import subset
    from fontTools.ttLib import TTFont

    with TTFont(path, fontNumber=0) as font:
        subsetter = subset.Subsetter()
        subsetter.populate(text=characters)
        subsetter.subset(font)
        output = BytesIO()
        font.save(output)
        return output.getvalue()


def page_identity(
    *,
    paper_instance_id: str,
    series_version: int,
    page_number: int,
    total_pages: int,
    signature: str,
) -> str:
    # P4P2 stays inside QR's compact alphanumeric mode. The previous
    # lowercase, pipe-delimited byte payload produced data-dependent OpenCV
    # decode failures even before printing.
    return ":".join(
        (
            PAGE_IDENTITY_VERSION,
            paper_instance_id.upper(),
            str(int(series_version)),
            str(int(page_number)),
            str(int(total_pages)),
            signature.upper(),
        )
    )


def page_code(
    *,
    paper_instance_id: str,
    series_version: int,
    page_number: int,
    total_pages: int,
) -> str:
    """Deterministic, secret-free page marker stored under ``page_signature``."""
    return hashlib.sha256(
        f"{paper_instance_id}|{series_version}|{page_number}|{total_pages}".encode()
    ).hexdigest()[:32]


def decode_page_identity(value: str) -> dict[str, Any]:
    raw = str(value or "")
    if raw.startswith(f"{PAGE_IDENTITY_VERSION}:"):
        parts = raw.split(":")
    elif raw.startswith(f"{LEGACY_PAGE_IDENTITY_VERSION}|"):
        parts = raw.split("|")
    else:
        raise ValueError("page identity is invalid")
    if len(parts) != 6 or parts[0] not in {
        PAGE_IDENTITY_VERSION,
        LEGACY_PAGE_IDENTITY_VERSION,
    }:
        raise ValueError("page identity is invalid")
    instance_id, version, page, total, signature = parts[1:]
    if (
        len(instance_id) != 64
        or len(signature) != 32
    ):
        raise ValueError("page identity is invalid")
    try:
        version_number = int(version)
        page_number = int(page)
        total_pages = int(total)
    except ValueError as exc:
        raise ValueError("page identity is invalid") from exc
    if (
        version_number <= 0
        or page_number <= 0
        or total_pages <= 0
        or page_number > total_pages
    ):
        raise ValueError("page identity is invalid")
    return {
        "identity_version": parts[0],
        "paper_instance_id": instance_id.casefold(),
        "series_version": version_number,
        "page_number": page_number,
        "total_pages": total_pages,
        "page_signature": signature.casefold(),
    }


def inspect_docx(
    source: Path,
    *,
    paper_instance_id: str,
    task_item_codes: Sequence[str],
    question_snapshots: Sequence[Mapping[str, Any]],
) -> None:
    try:
        document = Document(source)
    except Exception as exc:
        raise PaperRenderError("reviewed file is not a readable DOCX") from exc
    text_tags = {qn("w:t"), qn("m:t")}
    text = "".join(
        child.text or ""
        for child in document._body._element.iter()
        if child.tag in text_tags
    )
    normalized = _normalized_text(text)
    instance_marker = _normalized_text(paper_instance_id)
    if not instance_marker or instance_marker not in normalized:
        raise PaperRenderError(
            "reviewed DOCX no longer matches the frozen question list"
        )
    _assert_ordered_text(normalized, task_item_codes)
    question_texts = []
    for question in question_snapshots:
        context = _mapping(question.get("tagging_context"))
        rich_text = rich_block_text(
            strip_question_source_score_blocks(
                strip_leading_question_number(
                    snapshot_records(question.get("rich_question_blocks")),
                    str(context.get("question_number") or ""),
                ),
                question_number=str(context.get("question_number") or ""),
            ),
            strip_leading_number=True,
        )
        question_texts.append(
            rich_text
            if rich_text is not None
            else strip_question_source_score(
                str(
                    strip_leading_question_number(
                        [{"text": str(context.get("question_text") or "")}],
                        str(context.get("question_number") or ""),
                    )[0].get("text")
                ),
                question_number=str(context.get("question_number") or ""),
            )
        )
    _assert_ordered_text(normalized, question_texts)


def pdf_page_count(path: Path) -> int:
    import fitz

    try:
        with fitz.open(path) as document:
            return int(document.page_count)
    except Exception as exc:
        raise PaperRenderError("PDF output is invalid") from exc


def append_scratch_page(source_pdf: Path, output_pdf: Path, *, identity_font_buffer: bytes | None = None) -> None:
    """为奇数页的成品卷追加一页演算草稿区，凑满双面打印。

    一张 A4 双面是一所学校最常用的整卷印制单位；内容只有奇数页时，
    最后一面留空不如给学生一页带浅色方格的草稿纸。草稿页与其余页面
    一样在盖章阶段获得页脚身份与二维码。
    """
    import fitz

    target = Path(output_pdf)
    document = fitz.open(source_pdf)
    try:
        if document.page_count <= 0:
            raise PaperRenderError("converted PDF has no pages")
        reference = document[0]
        page = document.new_page(
            width=float(reference.rect.width),
            height=float(reference.rect.height),
        )
        width = float(page.rect.width)
        height = float(page.rect.height)
        title = "Scratch Paper"
        subtitle = "This page is for scratch work only."
        fontname = "helv"
        font_path = _visible_identity_font()
        if font_path is not None:
            fontname = "p4-cjk-scratch"
            title = "演算草稿区"
            subtitle = "本页用于演算草稿，作答请写在题目下方的作答区。"
            font_buffer = identity_font_buffer or prepare_identity_font(title + subtitle)
            page.insert_font(fontname=fontname, fontbuffer=font_buffer)
        page.insert_textbox(
            fitz.Rect(0.0, 54.0, width, 76.0),
            title,
            fontsize=13.0,
            fontname=fontname,
            align=fitz.TEXT_ALIGN_CENTER,
            color=(0.25, 0.32, 0.4),
        )
        page.insert_textbox(
            fitz.Rect(0.0, 76.0, width, 92.0),
            subtitle,
            fontsize=8.5,
            fontname=fontname,
            align=fitz.TEXT_ALIGN_CENTER,
            color=(0.45, 0.5, 0.56),
        )
        # 浅色方格草稿纸：10mm 间距，避开页脚盖章区。
        step = 28.35
        top, left = 108.0, 42.0
        right, bottom = width - 42.0, height - 96.0
        grid_color = (0.86, 0.88, 0.9)
        x = left
        while x <= right + 0.01:
            page.draw_line(
                fitz.Point(x, top),
                fitz.Point(x, bottom),
                color=grid_color,
                width=0.5,
            )
            x += step
        y = top
        while y <= bottom + 0.01:
            page.draw_line(
                fitz.Point(left, y),
                fitz.Point(right, y),
                color=grid_color,
                width=0.5,
            )
            y += step
        page.draw_rect(
            fitz.Rect(left, top, right, bottom),
            color=(0.78, 0.81, 0.84),
            width=0.8,
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(target):
            document.save(target, garbage=4, deflate=True)
    finally:
        document.close()
    if not target.is_file() or target.stat().st_size <= 0:
        raise PaperRenderError("scratch-padded PDF was not created")


def _configure_document(document: Document) -> None:
    section = document.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(20)
    section.bottom_margin = Mm(28)
    section.left_margin = Mm(18)
    section.right_margin = Mm(18)
    section.header_distance = Mm(8)
    section.footer_distance = Mm(8)
    section.start_type = WD_SECTION.NEW_PAGE
    styles = document.styles
    normal = styles["Normal"]
    normal.font.name = _FONT_LATIN
    normal.font.size = Pt(11)
    normal.font.color.rgb = _INK
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), _FONT_EAST_ASIA)
    normal.paragraph_format.space_after = Pt(3)
    normal.paragraph_format.line_spacing = 1.1
    for name, size, color, before, after in (
        ("Heading 1", 16, _BLUE, 18, 10),
        ("Heading 2", 13, _BLUE, 14, 7),
        ("Heading 3", 12, _INK, 10, 5),
    ):
        style = styles[name]
        style.font.name = _FONT_LATIN
        style.font.size = Pt(size)
        style.font.color.rgb = color
        style._element.rPr.rFonts.set(qn("w:eastAsia"), _FONT_EAST_ASIA)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)


_IMAGE_ASSUMED_DPI = 96.0
_IMAGE_MAX_WIDTH_MM = 90.0
_IMAGE_OBJECTIVE_MAX_WIDTH_MM = 55.0
_CONTENT_WIDTH_MM = 172.0


def _image_physical_width_mm(payload: bytes) -> float | None:
    try:
        with Image.open(BytesIO(payload)) as source:
            width_px = float(source.width)
            dpi = source.info.get("dpi") or (
                _IMAGE_ASSUMED_DPI,
                _IMAGE_ASSUMED_DPI,
            )
            try:
                x_dpi = float(dpi[0]) or _IMAGE_ASSUMED_DPI
            except (TypeError, IndexError):
                x_dpi = _IMAGE_ASSUMED_DPI
    except Exception:
        return None
    if width_px <= 0:
        return None
    return width_px / max(x_dpi, 1.0) * 25.4


def _add_question_images(
    document: Document,
    question: Mapping[str, Any],
    *,
    data_root: Path,
    skip_assets: set[str] | None = None,
) -> None:
    payloads: list[bytes] = []
    for image in snapshot_records(question.get("images")):
        if image.get("role") != "question":
            continue
        resolved = _controlled_asset_path(data_root, str(image.get("asset_path") or ""))
        if resolved is None:
            raise PaperRenderError("frozen question image is missing")
        if str(resolved) in (skip_assets or set()):
            continue
        payloads.append(resolved.read_bytes())
    if not payloads:
        return
    # 图片限宽：客观题（无作答区）不超过 55mm，其余不超过 90mm；
    # 多图并排一行按比例分配。
    context = _mapping(question.get("tagging_context"))
    objective = answer_space_lines(
        str(context.get("question_type") or ""),
        str(context.get("question_text") or ""),
    ) == 0
    single_cap = (
        _IMAGE_OBJECTIVE_MAX_WIDTH_MM
        if objective
        else _IMAGE_MAX_WIDTH_MM
    )
    per_image_cap = min(
        single_cap,
        (_CONTENT_WIDTH_MM - 6.0 * (len(payloads) - 1)) / len(payloads),
    )
    paragraph = document.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for payload in payloads:
        physical = _image_physical_width_mm(payload)
        width_mm = per_image_cap if physical is None else min(physical, per_image_cap)
        run = paragraph.add_run()
        try:
            run.add_picture(BytesIO(payload), width=Mm(width_mm))
        except Exception:
            with Image.open(BytesIO(payload)) as source:
                converted = BytesIO()
                from backend.files.storage_ledger import track_storage_files
                with track_storage_files(converted):
                    source.convert("RGB").save(converted, format="PNG")
                converted.seek(0)
                run.add_picture(converted, width=Mm(width_mm))


def _add_run(
    paragraph,
    text: str,
    *,
    size: float,
    color: RGBColor,
    bold: bool = False,
) -> None:
    run = paragraph.add_run(text)
    run.font.name = _FONT_LATIN
    run.font.size = Pt(size)
    run.font.color.rgb = color
    run.bold = bold
    run._element.rPr.rFonts.set(qn("w:eastAsia"), _FONT_EAST_ASIA)


def _add_hidden_run(paragraph, text: str) -> None:
    run = paragraph.add_run(str(text or ""))
    run.font.hidden = True


def _last_document_body_paragraph(document: Document) -> Paragraph | None:
    for element in reversed(document._body._element):
        if element.tag == qn("w:p"):
            return Paragraph(element, document._body)
        if element.tag == qn("w:tbl"):
            paragraphs = element.xpath(".//w:p")
            if paragraphs:
                return Paragraph(paragraphs[-1], document._body)
    return None


def _add_field(paragraph, instruction: str) -> None:
    run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    code = OxmlElement("w:instrText")
    code.set(qn("xml:space"), "preserve")
    code.text = instruction
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    text = OxmlElement("w:t")
    text.text = "1"
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.extend((begin, code, separate, text, end))


def _paragraph_bottom_border(paragraph, *, color: str, size: str) -> None:
    properties = paragraph._p.get_or_add_pPr()
    borders = properties.find(qn("w:pBdr"))
    if borders is None:
        borders = OxmlElement("w:pBdr")
        properties.append(borders)
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), size)
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), color)
    borders.append(bottom)


def _qr_matrix(payload: str):
    import cv2

    params = cv2.QRCodeEncoder_Params()
    params.correction_level = cv2.QRCodeEncoder_CORRECT_LEVEL_M
    # A fixed, slightly roomier symbol avoids OpenCV's data-dependent AUTO
    # version choices while the P4P2 payload remains comfortably within
    # capacity.
    params.version = 6
    encoder = cv2.QRCodeEncoder_create(params)
    image = encoder.encode(payload)
    return cv2.copyMakeBorder(
        image,
        4,
        4,
        4,
        4,
        cv2.BORDER_CONSTANT,
        value=255,
    )


def _qr_png(payload: str) -> bytes:
    import cv2

    image = cv2.resize(
        _qr_matrix(payload),
        None,
        fx=5,
        fy=5,
        interpolation=cv2.INTER_NEAREST,
    )
    success, encoded = cv2.imencode(".png", image)
    if not success:
        raise PaperRenderError("page identity QR could not be encoded")
    return bytes(encoded)


def _all_paragraphs(document: Document):
    for paragraph in document.paragraphs:
        yield paragraph
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from cell.paragraphs
    for section in document.sections:
        yield from section.header.paragraphs
        yield from section.footer.paragraphs


def _normalized_text(value: object) -> str:
    return "".join(str(value or "").split())


def _assert_ordered_text(
    haystack: str,
    values: Sequence[str],
) -> None:
    cursor = 0
    for value in values:
        marker = _normalized_text(value)
        position = haystack.find(marker, cursor)
        if not marker or position < 0:
            raise PaperRenderError(
                "reviewed DOCX no longer matches the frozen question list"
            )
        cursor = position + len(marker)


def question_positions(pdf_path: Path, count: int) -> dict[int, tuple[int, float]]:
    """题号 1..count 依次所在的页码与行顶位置（占页高比例）；找不到的题不返回。"""
    import fitz

    positions: dict[int, tuple[int, float]] = {}
    expected = 1
    with fitz.open(pdf_path) as document:
        for page_index, page in enumerate(document, start=1):
            for block in page.get_text("dict").get("blocks", []):
                for line in block.get("lines", []):
                    text = "".join(span.get("text", "") for span in line.get("spans", [])).strip()
                    if expected <= count and text.startswith((f"{expected}.", f"{expected}．")):
                        positions[expected] = (page_index, line["bbox"][1] / page.rect.height)
                        expected += 1
    return positions


def lone_tail_question(pdf_path: Path, count: int) -> bool:
    """正文至少两页且最后一页只有一道题开头。"""
    pages = [page for page, _y in question_positions(pdf_path, count).values()]
    return len(pages) == count and pages[-1] >= 2 and pages.count(pages[-1]) == 1


def training_answer_lines(
    item: Mapping[str, Any], question_type: str, question_text: str
) -> int:
    """训练卷作答行数：解答题按判定点给 2 行加 1 行，限 3–12 行；客观题不留白。"""
    lines = answer_space_lines(question_type, question_text)
    if lines == 0:
        return 0
    criteria = _mapping(_mapping(item.get("criterion_snapshot")).get("criteria"))
    points = len(snapshot_records(criteria.get("points")))
    return min(12, max(3, 2 * points + 1)) if points else lines


def _mapping(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _controlled_asset_path(data_root: Path, value: str) -> Path | None:
    if not value:
        return None
    try:
        resolved = resolve_controlled_path(value, root=data_root, data_root=data_root)
    except ControlledFileForbidden:
        return None
    return resolved if resolved.is_file() else None


def snapshot_records(value: object) -> list[dict[str, Any]]:
    """Read snapshot rows in order, with a shallow copy of each mapping."""
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [dict(item) for item in value if isinstance(item, Mapping)]



def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "DOCX_MEDIA_TYPE",
    "LAYOUT_VERSION",
    "OfficePdfConverter",
    "PDF_MEDIA_TYPE",
    "PAGE_IDENTITY_VERSION",
    "PaperRenderError",
    "PdfConversionAdapter",
    "decode_page_identity",
    "inspect_docx",
    "page_code",
    "pdf_page_count",
    "render_review_docx",
    "stamp_frozen_pdf",
]
