"""Split paper text into numbered blocks and remove document layout noise."""

from __future__ import annotations

import re
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from question_bank.parsers.paper_numbering import (
    IMAGE_MARKER,
    MAIN_QUESTION_MARKER,
    PAREN_QUESTION_MARKER,
    decimal_marker_continues,
    main_marker_is_decimal,
)
from question_bank.parsers.type_detector import question_section_type


_PAPER_TITLE_NOISE = re.compile(r"(学年|学校|集团|期末|期中|中考|模拟).{0,36}(数学|试卷)|数学试卷")
_PAPER_META_NOISE = re.compile(r"^(姓名|班级|考号|座号|准考证号|第\s*\d+\s*页|共\s*\d+\s*页)[：:\s]")
_PAGE_NUMBER_NOISE = re.compile(r"^[（(]\s*\d+\s*[）)]$|^第\s*\d+\s*页$|^共\s*\d+\s*页$")
_COPYRIGHT_META_NOISE = re.compile(r"声明\s*：\s*试题解析著作权属|著作权属|菁优网|发布日期\s*：|声明\s*:\s*试题解析著作权属")
# Teacher-edition answer blocks carry explicit labels; used as anchors when
# validating numbered boundaries inside the answer section.
ANSWER_CONTENT_LABEL = re.compile(r"【(?:答案|分析|解答|点评|解析|详解|点睛)】")
# OCR 归一化阶段的节标题噪声（教辅栏目名、难度分节等整行）。
_OCR_SECTION_NOISE = re.compile(
    r"^(知识点\s*\d+|基础题|中档题|综合题|拔高题|易错点|变式|"
    r"第[一二三四五六七八九十]+部分|【[^】]{1,12}】|"
    r"[一二三四五六七八九十]+、\S{1,8}题)[\s《》«»:：]*.{0,20}$"
)


@dataclass(frozen=True)
class NumberedBlock:
    number: str
    text: str
    image_paths: list[str] = field(default_factory=list)
    # 切分时被并入本块的倒序/重复编号个数（>0 说明原文编号异常，需人工复核）。
    merged_marker_count: int = 0
    # 本块之前最近的节标题（如"二、填空题（…）"），OCR 路径用于题型推断。
    section_hint: str | None = None


def split_numbered_blocks(
    text: str,
    *,
    keep_image_markers: bool = False,
    source_file: str | None = None,
    anchor_answer_labels: bool = False,
    doc_title: str | None = None,
    ocr_noise: bool = False,
) -> list[NumberedBlock]:
    cleaned = textwrap.dedent(str(text or ""))
    merged_counts: list[int] = []
    matches = list(MAIN_QUESTION_MARKER.finditer(cleaned))
    if matches:
        matches, merged_counts = _forward_only_matches(
            matches,
            cleaned,
            anchor_answer_labels=anchor_answer_labels,
        )
    else:
        paren_matches = list(PAREN_QUESTION_MARKER.finditer(cleaned))
        valid_matches = []
        expected = 1
        for m in paren_matches:
            num = int(m.group("number"))
            if num == expected:
                valid_matches.append(m)
                expected += 1
        if valid_matches:
            matches = valid_matches
            merged_counts = [0] * len(matches)

    blocks: list[NumberedBlock] = []
    for index, match in enumerate(matches):
        body_start = match.end()
        body_end = matches[index + 1].start() if index + 1 < len(matches) else None
        body, image_paths = _clean_block(
            # A drawing can precede the visible label in the same Word paragraph.
            # Recognize that label, but keep its drawing with this question.
            match.group("leading_images") + cleaned[body_start:body_end],
            keep_image_markers=keep_image_markers,
            source_file=source_file,
            doc_title=doc_title,
            ocr_noise=ocr_noise,
        )
        if body:
            blocks.append(NumberedBlock(
                number=match.group("number"),
                text=body,
                image_paths=image_paths,
                merged_marker_count=merged_counts[index] if merged_counts else 0,
                section_hint=_last_section_hint(cleaned[: match.start()]),
            ))
    return blocks


def _forward_only_matches(
    matches: list[re.Match[str]],
    cleaned: str,
    *,
    anchor_answer_labels: bool = False,
) -> tuple[list[re.Match[str]], list[int]]:
    """只保留编号递增的分界；倒序/重复的编号并入前一块。

    大题内部的小步骤也常写作行首“1．”“2．”（例如探究题），若一律当成
    新题号会把一道题切碎并顶掉同号答案，因此编号必须严格递增才开新块。

    anchor_answer_labels=True（答案区）且全文确为教师版标签格式时，候选
    分界到下一同号或更大题号之间还必须含【答案】/【分析】等标签，否则视为题内
    小步骤并入前一块——标签是第一优先级，行首编号只作兜底。

    返回 (保留的分界, 每个保留块各自并入的被丢弃分界数)。
    """
    use_labels = anchor_answer_labels and len(ANSWER_CONTENT_LABEL.findall(cleaned)) >= 2
    accepted: list[re.Match[str]] = []
    merged_counts: list[int] = []
    last_number: int | None = None
    for index, match in enumerate(matches):
        number = int(match.group("number"))
        if main_marker_is_decimal(match):
            # 小数外观的行必须正好是下一题号（题区首行为 1），否则是正文，
            # 不计入倒序/重复编号异常。
            if not decimal_marker_continues(number, last_number):
                continue
        elif last_number is not None and number <= last_number:
            merged_counts[-1] += 1
            continue
        if use_labels and accepted:
            # A main answer can begin with numbered material before its first
            # analysis label. Lower numbers belong to that material; an equal
            # number must still stop the search so a later real answer cannot
            # lend its label to an earlier internal step.
            body_end = next((
                later.start() for later in matches[index + 1:]
                if int(later.group("number")) >= number
                and (not main_marker_is_decimal(later)
                     or decimal_marker_continues(int(later.group("number")), number))
            ), len(cleaned))
            if not ANSWER_CONTENT_LABEL.search(cleaned[match.end():body_end]):
                merged_counts[-1] += 1
                continue
        accepted.append(match)
        merged_counts.append(0)
        last_number = number
    return accepted, merged_counts


def _last_section_hint(prefix: str) -> str | None:
    for line in reversed(prefix.splitlines()):
        stripped = line.strip()
        if not stripped:
            continue
        kind = question_section_type(stripped)
        if kind is not None:
            return stripped if kind else None
    return None


def _clean_block(
    text: str,
    *,
    keep_image_markers: bool = False,
    source_file: str | None = None,
    doc_title: str | None = None,
    ocr_noise: bool = False,
) -> tuple[str, list[str]]:
    image_paths = [match.group("path").strip() for match in IMAGE_MARKER.finditer(str(text or ""))]
    text_without_images = IMAGE_MARKER.sub("", str(text or ""))
    lines = [line.strip() for line in str(text or "").strip().splitlines() if line.strip()]
    cleaned_lines = []

    clean_title = ""
    if source_file:
        raw_title = Path(source_file).name
        clean_title = re.sub(
            r'_[0-9a-f]{12,64}$',
            '',
            Path(raw_title).stem,
            flags=re.IGNORECASE,
        )
        clean_title = re.sub(r'_\d{8}_\d{6}$', '', clean_title).strip()

    last_line_index = len(lines) - 1
    for line_index, line in enumerate(lines):
        line_clean = IMAGE_MARKER.sub("", line).strip()
        if ocr_noise and _OCR_SECTION_NOISE.match(line_clean):
            # 【…】式栏目名出现在题干中间时是题内小标题，保留；
            # 题块首尾一律按节标题噪声删除。
            if line_clean.startswith("【") and 0 < line_index < last_line_index:
                pass
            else:
                continue
        if question_section_type(line_clean) is not None:
            continue
        if len(line_clean) <= 120 and _PAPER_TITLE_NOISE.search(line_clean):
            continue
        if _PAPER_META_NOISE.search(line_clean):
            continue
        if clean_title and clean_title in line_clean:
            continue
        if doc_title and len(doc_title) >= 4 and doc_title in line_clean:
            continue
        if _PAGE_NUMBER_NOISE.match(line_clean):
            continue
        if _COPYRIGHT_META_NOISE.search(line_clean):
            continue
        cleaned_lines.append((line if keep_image_markers else IMAGE_MARKER.sub("", line)).strip())

    cleaned_text = "\n".join(line for line in cleaned_lines if line)
    if not cleaned_text and image_paths:
        cleaned_text = "（图片题，需人工查看图像）"
    return cleaned_text or text_without_images.strip(), image_paths


def is_rich_noise_paragraph(text: str, *, clean_title: str = "", doc_title: str | None = None) -> bool:
    stripped = str(text or "").strip()
    if not stripped:
        return True
    if MAIN_QUESTION_MARKER.match(stripped) or PAREN_QUESTION_MARKER.match(stripped):
        return False
    if len(stripped) <= 120 and _PAPER_TITLE_NOISE.search(stripped):
        return True
    if _PAPER_META_NOISE.search(stripped):
        return True
    visible_text = IMAGE_MARKER.sub("", stripped)
    if clean_title and clean_title in visible_text:
        return True
    if doc_title and len(doc_title) >= 4 and doc_title in visible_text:
        return True
    if _PAGE_NUMBER_NOISE.match(stripped):
        return True
    if _COPYRIGHT_META_NOISE.search(stripped):
        return True
    return False
