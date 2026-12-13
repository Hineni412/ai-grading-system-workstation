"""Turn one multimodal transcription of an exam into the existing source draft."""

from __future__ import annotations

import base64
import html
import io
import json
import re
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import fitz
from PIL import Image
from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from backend.config_workspace.sources import ConfigSourceError, ConfigSourceParseError, _image_type
from backend.document_parsing.calculation_section import (
    calculation_lines, calculation_sections, calculation_total, word_question_order,
)
from backend.document_parsing.pdf_material import PDF_CAPTION, pdf_caption_boxes, without_external_caption
from backend.document_parsing.pdf_scan_material import draft_table_rows
from backend.document_parsing.question_blocks import (
    apply_printed_section_score,
    parse_rich_question_blocks,
    printed_paper_question_count,
)
from backend.llm.diagnostics import response_text
from backend.llm.policy import LLMRequestKind
from backend.llm.transport import LLMProtocolAdapter
from backend.llm.usage import response_diagnostics
from question_bank.parsers.paper_numbering import PAREN_QUESTION_MARKER, boundary_text


class _ReadModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _Figure(_ReadModel):
    ref: str
    document: Literal["paper", "answer"]
    page: int
    box1000: list[int]

    @model_validator(mode="before")
    @classmethod
    def ignore_legacy_description(cls, data: object) -> object:
        if isinstance(data, dict):
            data.pop("image_description", None)
        return data


class _Question(_ReadModel):
    number: int
    kind: Literal["选择题", "多选题", "填空题", "解答题", "其他"]
    max_score: float | None
    question_pages: list[int]
    answer_pages: list[int]
    question_lines: list[str]
    answer_lines: list[str]
    figures: list[_Figure]

    @model_validator(mode="before")
    @classmethod
    def ignore_legacy_notes(cls, data: object) -> object:
        if isinstance(data, dict):
            data.pop("review_notes", None)
        return data


class _WholePaper(_ReadModel):
    paper_title: str
    declared_total: int | None
    questions: list[_Question]
    general_notes: list[str]


_PROMPT = r"""你是数学试卷的逐题录入员。只照录提供的试卷与参考答案，按原卷分节和题号配对。
paper 为试卷，answer 为参考答案。合在一个文件时，答案也使用该文件的物理页或内容块编号。
PDF 按物理页从 1 开始，以页面所见为准。Word 按提供的内容块号和 I 编号抄录，图表贴近哪道题看题意与图意，不能只看它在哪个相邻段落。
照录所有大题，跨页接续。number 按大题在全卷出现的顺序从 1 连续编号，即使原卷某节从 1 重新编号也要接着编。小问、步骤序号和公式中的数字不是大题号。横表答案按题号和格列配对，每题只抄对应格。
计算题分节没有独立大题号、只有（1）（2）等小问时，全节录成一道大题，横排、分行都保留小问编号和每问分值。只有明确独立题号才分成多题。后续分节从 1 重新编号时，接着前面的大题连续编号。
保留小标题、限制条件、选项、空格线、单位、表格、小问、全部解答步骤与其他解法。表格用 Markdown 行。
kind 只填原卷明确标注的大类：选择题、多选题、填空题、解答题。印刷的计算、证明、作图分节归解答题，原卷未标明则填其他。
逐行保留原评分标准，印刷的给分紧跟对应步骤。重复、笔误及前后不一致处照原文录入。
不要解题、验算、判断正误、补条件、修改答案或添加数学点评。看不清的原文只在对应位置写 [待核对]，不根据上下文补写。
核对抄录的正负号、括号、分数线、根号覆盖范围和上下标是否与原件一致。每个公式用同一行内闭合的 $...$ 表示。
分式用 \frac{分子}{分母}，根式用 \sqrt{根号覆盖的完整内容}，指数和下标加花括号，多行条件用 \begin{cases}...\end{cases}。
小问编号、给分文字放在公式外，普通文字不加 $。保留原始图表和公式的相对位置。
每张题图或答图用唯一的 ref，把 [[FIG:ref]] 放在所属题目与对应 role 的正确位置。document 区分 paper 与 answer，即使共用文件。
PDF 的 box1000 是相对于物理页从左上起的 [左,上,右,下]，各轴缩放到 0–1000。框住整张图及图内点名、刻度与网格。
图外说明和图注单独照录正文，不裁进图。Word 嵌图用 ref 例如 q8-I05、a8-I25，page 填图所在的原始内容块号，box1000 为 [0,0,1000,1000]。
question_pages、answer_pages 列实际来源页或 Word 内容块号。没有答案时 answer_lines、answer_pages 为空数组。
declared_total 只填卷面明示总题数或各节题数相加，没有依据填 null。max_score 只抄印刷分值，否则填 null。
general_notes 只照录原件中的分节标题与公共评分说明。只返回符合字段要求的 JSON。"""

_IMAGE_MARKER = re.compile(r"\[\[IMAGE:(.+?)\]\]")
_FIGURE_MARKER = re.compile(r"\[\[FIG:([^\]\r\n]+)\]\]")
_WORD_REF = re.compile(r"(?:^|-)I(\d+)$")
_QUESTION_TYPES = {"选择题": "choice", "多选题": "multi_choice", "填空题": "fill_blank", "解答题": "comprehensive"}


@dataclass
class _ReadDocument:
    pdf: fitz.Document | None
    text: str
    count: int
    images: dict[str, tuple[bytes, str, str]]
    blocks: list[str]

    def input_parts(self, label: str) -> Iterator[tuple[str, str]]:
        if self.pdf is not None:
            for index, page in enumerate(self.pdf, 1):
                yield "text", f"{label} PDF 物理页 {index}/{self.count}"
                yield "image", _image_url(_render_pdf(page, max_edge=2050), "image/jpeg")
            return
        yield "text", f"{label} Word 原文内容块（从 1 开始）\n" + "\n".join(
            f"[{index}] {line}" for index, line in enumerate(self.blocks, 1)
        )
        for name, (content, _, mime) in self.images.items():
            yield "text", f"{label} Word 嵌图 {name}"
            yield "image", _image_url(content, mime)


@contextmanager
def open_read_document(raw: bytes, suffix: str, root: Path, *, max_pdf_pages: int) -> Iterator[_ReadDocument]:
    if suffix == ".pdf":
        with fitz.open(stream=raw, filetype="pdf") as pdf:
            if pdf.is_encrypted or not 0 < len(pdf) <= max_pdf_pages:
                raise ConfigSourceParseError("whole_paper_read", "无法读取 PDF，或页数超过支持范围。")
            yield _ReadDocument(pdf, "\n".join(p.get_text(sort=True) for p in pdf), len(pdf), {}, [])
        return
    from question_bank.importers.docx_importer import import_docx

    images: dict[Path, bytes] = {}
    extracted = import_docx(
        io.BytesIO(raw), source_name="source.docx", asset_root=root, asset_root_is_output_dir=True,
        write_created_file=images.__setitem__,
    )
    identifiers = {str(path): f"I{index:02d}" for index, path in enumerate(extracted.image_paths, 1)}
    blocks = [_IMAGE_MARKER.sub(lambda m: f"[[IMAGE:{identifiers[m[1]]}]]", str(block["text"]))
              for block in extracted.rich_paragraphs]
    figures = {name: (images[Path(path)], *_image_type(images[Path(path)]))
               for path, name in identifiers.items()}
    if not blocks:
        raise ConfigSourceParseError("no_questions")
    yield _ReadDocument(None, extracted.text, len(blocks), figures, blocks)


def request_read(
    paper: _ReadDocument,
    answer: _ReadDocument | None,
    *,
    token: str,
    record_attempt: Callable[[int], None],
    max_image_bytes: int,
) -> dict[str, object]:
    from backend.jobs.default_handlers import _active_llm_settings

    settings = _active_llm_settings()
    if settings is None or not settings.config_model:
        raise ConfigSourceParseError("whole_paper_read", "请先在模型设置中配置内容生成模型。")
    parts = [("text", _PROMPT)]
    input_bytes = 0
    for role, doc in (("paper", paper), ("answer", answer)):
        if doc is None:
            continue
        for kind, part in doc.input_parts(role):
            if kind == "image":
                input_bytes += len(part)
                if input_bytes > max_image_bytes * 4 // 3:
                    raise ConfigSourceParseError("whole_paper_read", "试卷与答案的图片超过单次发送范围。请缩小文件后重新选择。")
            parts.append((kind, part))
    from backend.llm.structured_output import response_contract_error

    schema = _WholePaper.model_json_schema()
    base_url = settings.config_base_url or settings.base_url
    transport = LLMProtocolAdapter(
        settings.config_api_key or settings.api_key, base_url, getattr(settings, "config_policy_profile", None) or settings.policy_profile,
        reasoning_effort=settings.config_reasoning_effort,
    )
    request = dict(request_kind=LLMRequestKind.CONFIG_GENERATION, model=settings.config_model,
                   request_id=token, operation_id=token, allow_retry=False, timeout_override_seconds=480.0,
                   _record_attempt=record_attempt)
    try:
        content = [{"type": "input_text", "text": part} if kind == "text" else
                   {"type": "input_image", "image_url": part, "detail": "high"}
                   for kind, part in parts]
        response = transport.responses(**request, receive_raw=True, kwargs={
            "input": [{"role": "user", "content": content}], "store": False,
            "text": {"format": {"type": "json_schema", "name": "whole_math_paper_read",
                                "strict": True, "schema": schema}},
        })
    except ConfigSourceError:
        raise
    except Exception:
        raise ConfigSourceParseError("whole_paper_read", "未收到整卷识读结果。请在调用记录核对这次请求。") from None
    status = response.get("status") if isinstance(response, dict) else getattr(response, "status", None)
    details = response_diagnostics(response)
    return {"raw": response_text(response), "status": status, "strict_output_error": response_contract_error(response),
            "finish_reason": details["finish_reason"], "truncated": details["output_truncated"]}


def _image_url(content: bytes, mime: str) -> str:
    return f"data:{mime};base64," + base64.b64encode(content).decode("ascii")


def _render_pdf(page: fitz.Page, *, max_edge: int, clip: fitz.Rect | None = None) -> bytes:
    scale = max_edge / max(page.rect.width, page.rect.height)
    pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=clip, alpha=False, colorspace=fitz.csRGB)
    return pixmap.tobytes("jpeg", jpg_quality=92)


def materialize_read(
    receipt: dict,
    paper: _ReadDocument,
    answer: _ReadDocument,
    *,
    source_dir: Path,
    write_asset: Callable[[Path, bytes], None],
    token: str,
    separate_answer: bool,
    max_image_pixels: int,
    teacher_count: int | None = None,
) -> tuple[list[dict], str, dict[str, dict[str, str | None]], list[str]]:
    if receipt.get("strict_output_error"):
        raise ConfigSourceParseError("whole_paper_read", receipt["strict_output_error"])
    if (receipt.get("truncated") or receipt.get("status") not in (None, "completed")
            or receipt.get("finish_reason") not in ("", "stop", "completed")):
        raise ConfigSourceParseError("whole_paper_read", "模型返回不完整，原返回已保存。请在调用记录查看。")
    try:
        read = _WholePaper.model_validate_json(receipt["raw"])
    except (ValidationError, TypeError, KeyError):
        raise ConfigSourceParseError("whole_paper_read", "模型返回的整卷识读稿格式无效，原返回已保存。") from None
    _align_calculation_questions(paper, read)
    numbers = [question.number for question in read.questions]
    actual = len(numbers)
    printed = printed_paper_question_count(paper.text)
    if not 0 < actual <= 500:
        raise ConfigSourceParseError("whole_paper_read", "本次回执没有可用的题目清单。可改用「上传并拆题」。")
    if printed is not None and printed != actual:
        raise ConfigSourceParseError("whole_paper_read",
            f"原卷印有 {printed} 题，本次返回了 {actual} 题。请用「上传并拆题」按原卷核对。")
    if numbers != list(range(1, actual + 1)):
        raise ConfigSourceParseError("whole_paper_read",
            f"本次返回 {actual} 题，题号有缺漏、重复或顺序冲突，无法与原卷逐题对应。可改用「上传并拆题」核对。")
    if teacher_count is not None and teacher_count != actual:
        raise ConfigSourceParseError("whole_paper_question_count",
            f"你填写了 {teacher_count} 题，本次识读返回 {actual} 题。请按原卷填写，题数一致才能接收。")
    if printed is None and teacher_count is None and read.declared_total not in (None, actual):
        raise ConfigSourceParseError("whole_paper_question_count",
            f"本次逐题识读返回 {actual} 题，模型报告的总数是 {read.declared_total}。请按原卷填写总题数，再接收本次识读。")
    if separate_answer and not any(q.answer_lines for q in read.questions):
        raise ConfigSourceParseError("answer_unmatched")

    blocks = []
    assets = {}
    previews: dict[tuple[str, int], bytes] = {}
    for number, q in enumerate(read.questions, 1):
        figures = {figure.ref: figure for figure in q.figures}
        references = Counter(ref for line in [*q.question_lines, *q.answer_lines] for ref in _FIGURE_MARKER.findall(line))
        if (len(figures) != len(q.figures) or references != Counter(figures.keys())
                or any(not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", ref) for ref in figures)
                or any("[[IMAGE:" in line.upper() for line in [*q.question_lines, *q.answer_lines])):
            raise _invalid_question(q, "配图编号")

        qid = f"Q{number}"
        role_parts = {}
        role_regions = {}
        role_assets = {"question": None, "answer": None}
        source_warnings: list[str] = []
        for role, label, doc, lines, selected in (
            ("question", "paper", paper, q.question_lines, q.question_pages),
            ("answer", "answer", answer, q.answer_lines, q.answer_pages),
        ):
            positions = sorted(set(selected))
            if any(not 1 <= page <= doc.count for page in positions) or bool(positions) != bool(lines):
                raise _invalid_question(q, "原文位置")
            for index, ref in enumerate([ref for line in lines for ref in _FIGURE_MARKER.findall(line)], 1):
                fig = figures[ref]
                if fig.document != label or not 1 <= fig.page <= doc.count:
                    raise _invalid_question(q, "配图来源")
                if doc.pdf is not None:
                    if fig.page not in positions:
                        raise _invalid_question(q, "配图页码")
                    image = _pdf_figure(doc.pdf[fig.page - 1], fig.box1000, lines)
                    if image is None:
                        raise _invalid_question(q, "裁图坐标")
                    extension = ".jpg"
                else:
                    match = _WORD_REF.search(ref)
                    key = f"I{int(match[1]):02d}" if match else ""
                    if key not in doc.images:
                        raise _invalid_question(q, "Word 嵌图编号")
                    image, extension, _ = doc.images[key]
                    if f"[[IMAGE:{key}]]" not in doc.blocks[fig.page - 1]:
                        source_warnings.append(f"嵌图 {key} 的内容块号需核对，已按原图编号取图。")
                path = source_dir / f"read-{qid}-{role}-{index}{extension}"
                write_asset(path, image)
                if doc.pdf is None and role_assets[role] is None:
                    role_assets[role] = path.name
                replacement = f"[[IMAGE:{path}]]"
                lines = [line.replace(f"[[FIG:{ref}]]", replacement) for line in lines]
            role_parts[role] = _rich_lines(lines)
            if doc.pdf is not None and positions:
                role_regions[role] = [{"page": p, "bbox": list(doc.pdf[p - 1].rect)} for p in positions]
                pages = []
                for p in positions:
                    index = (label, p)
                    if index not in previews:
                        previews[index] = _render_pdf(doc.pdf[p - 1], max_edge=1320)
                    pages.append(previews[index])
                path = source_dir / f"original-{qid}-{role}.jpg"
                write_asset(path, _stack_pages(pages, max_image_pixels))
                role_assets[role] = path.name

        question_blocks, answer_blocks = role_parts["question"], role_parts["answer"]
        if not question_blocks:
            raise _invalid_question(q, "题面")
        block = parse_rich_question_blocks(number, question_blocks, answer_blocks, {},
                                           section_type=_QUESTION_TYPES.get(q.kind, ""), source_only=True)
        if block is None:
            raise _invalid_question(q, "题面")
        block.update(question_blocks=question_blocks, answer_blocks=answer_blocks,
                     semantic_source="text", answer_semantic_source="text",
                     local_answer_trusted=False, whole_paper_read_token=token,
                     material_order_checked=2, parse_warnings=source_warnings,
                     needs_review=bool(source_warnings) or block["needs_review"])
        if role_regions:
            block.update(pdf_regions=role_regions, pdf_material_roles=list(role_regions))
        if q.max_score is not None:
            if not 0 < q.max_score < float("inf"):
                raise _invalid_question(q, "题目分值")
            apply_printed_section_score(block, f"{q.max_score:g}")
        blocks.append(block)
        assets[qid] = role_assets

    if printed is not None:
        blocks[0]["printed_question_count"] = printed
    document_text = "\n".join([read.paper_title, *read.general_notes])
    return blocks, document_text, assets, []


def _invalid_question(q: _Question, field: str) -> ConfigSourceParseError:
    return ConfigSourceParseError("whole_paper_read", f"整卷识读稿第 {q.number} 题的{field}未通过核对，原返回已保存。")


def _join_calculation_parts(parts: list[_Question], number: int, heading: str) -> _Question:
    def lines_for(role):
        result = []
        for index, part in enumerate(parts, 1):
            lines = list(getattr(part, role + "_lines"))
            if bool(lines) != bool(getattr(part, role + "_pages")):
                raise _invalid_question(part, "原文位置")
            if not lines:
                if role == "question":
                    raise _invalid_question(part, "题面")
                continue
            label = _SUBPART.match(lines[0].strip())
            if label and int(label[1]) != index:
                raise _invalid_question(part, "计算题小问编号")
            if not label:
                lines[0] = f"（{index}）" + lines[0]
            result.extend(lines)
        return result

    total = calculation_total(heading, len(parts))
    score = float(total) if total else None
    if any(part.max_score is not None and not 0 < part.max_score < float("inf") for part in parts):
        raise _invalid_question(parts[0], "计算题分值")
    if all(part.max_score is not None for part in parts):
        combined = sum(part.max_score for part in parts)
        if score is not None and abs(combined - score) > 1e-6:
            raise _invalid_question(parts[0], "计算题分值")
        score = combined
    return _Question(number=number, kind="解答题", max_score=score,
                     question_pages=sorted({p for part in parts for p in part.question_pages}),
                     answer_pages=sorted({p for part in parts for p in part.answer_pages}),
                     question_lines=lines_for("question"), answer_lines=lines_for("answer"),
                     figures=[f for part in parts for f in part.figures])


@dataclass(frozen=True)
class _SourceNumber:
    number: int
    printed: int
    position: int
    heading: str
    part_positions: tuple[int, ...]


def _source_numbers(paper: _ReadDocument) -> list[_SourceNumber]:
    """Positions are physical pages for a PDF and original block indices for Word."""
    if paper.pdf is None:
        lines = [boundary_text(line) for line in paper.blocks]
        groups = calculation_sections(lines)
        order = word_question_order(lines, groups)
        return [_SourceNumber(number, printed or number, i+1, lines[i],
                              tuple(j+1 for j in groups.get(i, ()) for line in calculation_lines(lines[j])
                                    if PAREN_QUESTION_MARKER.match(line)))
                for i, (number, printed) in order.items()]
    if not calculation_sections(paper.text.splitlines()):
        return []
    from backend.document_parsing.rubric_auto_cropper import locate_pdf_question_regions
    from question_bank.parsers.type_detector import RepeatedQuestionNumberError

    try:
        layout = locate_pdf_question_regions(paper.pdf)
    except RepeatedQuestionNumberError:
        return []
    if layout["issues"] or not layout["calculation_parts"]:
        return []
    records = layout["records"]
    return [_SourceNumber(int(qid[1:]), layout["printed_numbers"].get(i, int(qid[1:])),
                          pos[0]+1, records[i][2],
                          tuple(records[p][0]+1 for p in layout["calculation_parts"].get(i, ())))
            for pos, qid, i in layout["question_marks"]]


def _align_calculation_questions(paper: _ReadDocument, read: _WholePaper) -> None:
    """Only fold a split receipt when original labels and page positions agree."""
    order = _source_numbers(paper)
    if not order:
        return
    expanded = len(read.questions) > len(order)
    expected = []
    for source in order:
        if expanded and source.part_positions:
            expected.extend(enumerate(source.part_positions, 1))
        else:
            expected.append((source.printed, source.position))
    numbers = [q.number for q in read.questions]
    if (len(expected) != len(numbers)
            or numbers not in ([n for n, _ in expected], list(range(1, len(expected)+1)))
            or any(not q.question_pages or min(q.question_pages) != page
                   for q, (_, page) in zip(read.questions, expected))):
        if numbers != list(range(1, len(numbers)+1)):
            return  # The existing numbering check rejects this receipt.
        if len(numbers) != len(order):
            raise ConfigSourceParseError("whole_paper_read", "计算题小问与原卷的题号或页码不一致，请核对原卷。")
        return
    aligned = []
    start = 0
    for source in order:
        count = len(source.part_positions) if expanded and source.part_positions else 1
        if count > 1:
            item = _join_calculation_parts(read.questions[start:start+count], source.number, source.heading)
        else:
            item = read.questions[start].model_copy(update={"number": source.number})
        if source.part_positions:
            total = calculation_total(source.heading, len(source.part_positions))
            if total:
                item.max_score = float(total)
                if item.question_lines and source.heading not in item.question_lines[0]:
                    item.question_lines = [source.heading, *item.question_lines]
        aligned.append(item)
        start += count
    if read.declared_total == len(read.questions):
        read.declared_total = len(aligned)
    read.questions = aligned


_SUBPART = re.compile(r"^(?:【[^】]+】\s*)?(?:\$\s*)?[（(]([1-9]\d*)[）)]")
_FORMULA_SUBPART = re.compile(r"^(?P<prefix>(?:【[^】]+】\s*)?)\$\s*\((?P<label>[1-9]\d*)\)(?P<formula>[^$]*)\$")


def _rich_lines(lines: list[str]) -> list[dict[str, str]]:
    labels = {m[1] for line in lines if (m := _SUBPART.match(line.strip()))}
    paragraphs = []
    table_lines = []

    def flush_table() -> None:
        if table_lines:
            rows = ["<tr><td>" + "</td><td>".join(html.escape(cell, quote=False) for cell in row) + "</td></tr>"
                    for row in draft_table_rows(table_lines)]
            if rows:
                paragraphs.append({"text": "<table>" + "".join(rows) + "</table>"})
            table_lines.clear()

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("|") and line.endswith("|") and "|" in line[1:-1]:
            table_lines.append(line)
            continue
        flush_table()
        if "1" in labels and len(labels) > 1:
            line = _FORMULA_SUBPART.sub(lambda m: (
                f"{m['prefix']}（{m['label']}）" + (f"${m['formula']}$" if m['formula'].strip() else "")
            ), line)
        paragraphs.append({"text": line})
    flush_table()
    return paragraphs


def _pdf_figure(page: fitz.Page, box: list[int], lines: list[str]) -> bytes | None:
    if len(box) != 4:
        return None
    left, top, right, bottom = box
    if not (0 <= left < right <= 1000 and 0 <= top < bottom <= 1000):
        return None
    clip = fitz.Rect(left * page.rect.width / 1000, top * page.rect.height / 1000,
                     right * page.rect.width / 1000, bottom * page.rect.height / 1000)
    labels = {re.sub(r"\s+", "", m[0]) for line in lines for m in PDF_CAPTION.finditer(line)
              if not PDF_CAPTION.sub("", line).strip()}
    if labels:
        clip = without_external_caption(clip, (box for label, box in pdf_caption_boxes(page) if label in labels))
    return _render_pdf(page, max_edge=2750, clip=clip)


def _stack_pages(pages: list[bytes], max_pixels: int) -> bytes:
    if len(pages) == 1:
        return pages[0]
    images = [Image.open(io.BytesIO(content)) for content in pages]
    try:
        width = max(image.width for image in images)
        height = sum(image.height for image in images)
        if width * height > max_pixels:
            raise ConfigSourceParseError("whole_paper_read", "识读稿中有一道题引用的原页过多，无法生成对照图。")
        result = Image.new("RGB", (width, height), "white")
        offset = 0
        for image in images:
            result.paste(image, (0, offset))
            offset += image.height
        with io.BytesIO() as buffer:
            result.save(buffer, format="JPEG", quality=90)
            return buffer.getvalue()
    finally:
        for image in images:
            image.close()
