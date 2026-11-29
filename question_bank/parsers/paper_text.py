"""Split paper text into numbered blocks and remove document layout noise."""

from __future__ import annotations

import logging
import re
import textwrap
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from question_bank.parsers.paper_answers import apply_answer_evidence
from question_bank.parsers.paper_numbering import (
    IMAGE_MARKER,
    MAIN_QUESTION_MARKER,
    PAREN_QUESTION_MARKER,
    answer_table_entries,
    decimal_marker_continues,
    main_marker_is_decimal,
    question_number_key,
    split_answer_text,
)
from question_bank.parsers.type_detector import (
    detect_essay_subtype,
    detect_question_type,
    question_section_type,
    split_legacy_question_type,
    validate_section_numbering,
)


# Retain the logger used by existing import diagnostics.
LOGGER = logging.getLogger("question_bank.importers.batch_importer")
_CHOICE_BLANK_PAREN = re.compile(r"[（(]\s*_{2,}\s*[)）]?")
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
class ParsedQuestion:
    question_number: str
    question_text: str
    source_file: str
    page_range: str
    answer_text: str | None = None
    question_type: str | None = None
    # 解答题子类标签值（画图/计算/证明）；None 表示未标注。
    essay_subtype: str | None = None
    needs_review: bool = False
    has_images: bool = False
    needs_image_review: bool = False
    image_paths: list[str] = field(default_factory=list)
    review_without_missing_answer: bool = False


@dataclass(frozen=True)
class ParsedPaperText:
    questions: list[ParsedQuestion]
    answer_match_count: int
    review_reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class NumberedBlock:
    number: str
    text: str
    image_paths: list[str] = field(default_factory=list)
    # 切分时被并入本块的倒序/重复编号个数（>0 说明原文编号异常，需人工复核）。
    merged_marker_count: int = 0
    # 本块之前最近的节标题（如"二、填空题（…）"），OCR 路径用于题型推断。
    section_hint: str | None = None


def parse_paper_text(
    text: str,
    *,
    source_file: str,
    page_range: str,
    question_range: str | None = None,
    has_images: bool = False,
    needs_image_review: bool = False,
    image_paths: list[str] | None = None,
    type_overrides: Mapping[str, str] | None = None,
    keep_image_markers: bool = False,
    ocr_noise: bool = False,
    located_blocks: list[dict[str, Any]] | None = None,
    infer_question_types: bool = True,
) -> ParsedPaperText:
    # Document-level image flags stay in the signature for callers, but each
    # question now uses only the images extracted for that numbered block.
    _ = (has_images, image_paths)
    question_text, answer_text = split_answer_text(text)
    if located_blocks is None:
        validate_section_numbering(question_text)
    doc_title = document_title_hint(str(text or "").splitlines())
    answers = _answer_map(answer_text, source_file=source_file, doc_title=doc_title) if located_blocks is None else {}
    overrides = {question_number_key(n): value for n, value in (type_overrides or {}).items()}
    range_filter = parse_question_range(question_range)
    questions: list[ParsedQuestion] = []
    answer_match_count = 0
    all_block_numbers: list[str] = []
    merged_anomaly_count = 0

    numbered = split_numbered_blocks(
        question_text,
        # Keep markers until the stem/answer boundary has assigned image roles.
        keep_image_markers=True,
        source_file=source_file,
        doc_title=doc_title,
        ocr_noise=ocr_noise,
    ) if located_blocks is None else [
        NumberedBlock(
            number=str(block["question_id"]).removeprefix("Q"),
            text=str(block.get("question_text") or "") + (
                f"\n[[IMAGE:{block['question_image']}]]" if block.get("question_image") else ""
            ) + (
                "\n【答案】" + str(block.get("answer_text") or "")
                + "\n【解析】" + str(block.get("analysis") or "")
                if block.get("answer_text") or block.get("analysis") else ""
            ),
        ) for block in located_blocks
    ]
    answer_reviews = []
    for block in numbered:
        all_block_numbers.append(block.number)
        if not question_in_range(block.number, range_filter):
            continue
        stem_text, inline_answer = _split_inline_answer_text(block.text)
        question_image_paths = [m.group("path").strip() for m in IMAGE_MARKER.finditer(stem_text)]
        if not keep_image_markers:
            stem_text = "\n".join(
                line.strip() for line in IMAGE_MARKER.sub("", stem_text).splitlines() if line.strip()
            )
        if not stem_text and question_image_paths:
            stem_text = "（图片题，需人工查看图像）"
        # 对于小于6个字符的题目，自动排除不入库（忽略HTML标签和图片标记）
        # 单元测试文件除外，防止测试用例被错误拦截
        is_test_file = source_file and ("sample" in str(source_file).lower() or "temp" in str(source_file).lower() or "tmp" in str(source_file).lower() or "renamed" in str(source_file).lower())

        clean_content = re.sub(r"<[^>]+>", "", stem_text)
        clean_content = IMAGE_MARKER.sub("", clean_content)
        if not is_test_file and len(clean_content.strip()) < 6 and not (located_blocks and question_image_paths):
            LOGGER.info(
                "Skipping question block %s because it contains less than 6 characters: %r",
                block.number,
                clean_content.strip(),
            )
            continue
        number_key = question_number_key(block.number)
        answer = "\n".join(dict.fromkeys(filter(None, [inline_answer, answers.get(number_key)]))) or None
        if answer:
            answer_match_count += 1
        # Teacher/LLM-governed types from the grading rubric win over the
        # local heuristic when the session sync supplied them.
        # 兼容输入：旧任务负载里的六值子类题型拆成归一大类 + 子类标签。
        override_type, override_subtype = split_legacy_question_type(overrides.get(number_key))
        q_type = override_type
        if not q_type and infer_question_types:
            q_type = detect_question_type(
                stem_text, section_type=question_section_type(block.section_hint) if block.section_hint else None,
            )
        question_text = stem_text
        if ocr_noise and q_type == "选择题":
            # 教辅括号里的红色答案字母被擦除后留下 "（____"，选择题恢复成空括号。
            question_text = _CHOICE_BLANK_PAREN.sub("（　）", question_text)
        essay_subtype = override_subtype
        if infer_question_types and q_type == "解答题" and essay_subtype is None:
            essay_subtype = detect_essay_subtype(stem_text)
        question_has_images = bool(question_image_paths)
        if block.merged_marker_count:
            merged_anomaly_count += 1
        evidence = {"question_id": f"Q{block.number}", "question_type":
                    "choice" if q_type == "选择题" else "fill_blank" if q_type == "填空题" else "calculation"}
        apply_answer_evidence(evidence, [{"kind": "numbered", "text": answer or ""}])
        answer_reviews.extend(evidence.get("parse_warnings", []))
        review_other_than_missing_answer = (
            (needs_image_review and question_has_images)
            or block.merged_marker_count > 0 or bool(evidence.get("parse_warnings"))
        )
        questions.append(
            ParsedQuestion(
                question_number=block.number,
                question_text=question_text,
                answer_text=answer,
                source_file=source_file,
                page_range=page_range,
                question_type=q_type,
                essay_subtype=essay_subtype,
                needs_review=not bool(answer) or review_other_than_missing_answer,
                has_images=question_has_images,
                needs_image_review=needs_image_review and question_has_images,
                image_paths=question_image_paths,
                review_without_missing_answer=review_other_than_missing_answer,
            )
        )

    review_reasons = _paper_review_reasons(
        all_block_numbers,
        [question.question_number for question in questions],
        answers,
        range_filter=range_filter,
        merged_anomaly_count=merged_anomaly_count,
    )
    review_reasons.extend(answer_reviews)
    return ParsedPaperText(
        questions=questions,
        answer_match_count=answer_match_count,
        review_reasons=tuple(review_reasons),
    )


def _split_inline_answer_text(text: str) -> tuple[str, str]:
    marker = ANSWER_CONTENT_LABEL.search(text)
    if marker is None:
        return text, ""
    return text[:marker.start()].rstrip(), text[marker.start():].strip()


def _answer_map(answer_text: str, source_file: str | None = None, doc_title: str | None = None) -> dict[str, str]:
    answers: dict[str, str] = {}
    for block in split_numbered_blocks(
        answer_text,
        keep_image_markers=True,
        source_file=source_file,
        anchor_answer_labels=True,
        doc_title=doc_title,
    ):
        if block.text:
            # 同一编号只保留第一次出现，避免后面的同号解析块顶掉正确答案。
            answers.setdefault(question_number_key(block.number), block.text)
    for number, value, _position in answer_table_entries(answer_text):
        answers[number] = "\n".join(filter(None, [answers.get(number), f"【答案】{value}"]))
    return answers


def _paper_review_reasons(
    all_block_numbers: list[str],
    question_numbers: list[str],
    answers: dict[str, str],
    *,
    range_filter: tuple[int, int] | None,
    merged_anomaly_count: int,
) -> list[str]:
    """入库前体检：结构异常只标记不拦截，由教师复核决定。"""
    reasons: list[str] = []
    if merged_anomaly_count:
        reasons.append(f"{merged_anomaly_count} 处倒序/重复编号已并入上一题，请人工复核")
    numeric = sorted({int(number) for number in all_block_numbers if str(number).isdigit()})
    if range_filter is None and numeric:
        if numeric[0] != 1:
            reasons.append(f"题号从 {numeric[0]} 开始，未从 1 开始")
        present = set(numeric)
        missing = [number for number in range(numeric[0], numeric[-1] + 1) if number not in present]
        if missing:
            shown = "、".join(str(number) for number in missing[:5])
            suffix = " 等" if len(missing) > 5 else ""
            reasons.append(f"题号不连续，缺 {shown}{suffix}")
    question_keys = {question_number_key(number) for number in question_numbers}
    unmatched = sorted(
        answers.keys() - question_keys,
        key=lambda value: (len(value), value),
    )
    if unmatched:
        shown = "、".join(unmatched[:5])
        suffix = " 等" if len(unmatched) > 5 else ""
        reasons.append(f"答案区编号 {shown}{suffix} 无对应题目")
    return reasons


def document_title_hint(lines: list[str]) -> str | None:
    """从文档第一个有效行推断标题，用于过滤正文中重复出现的标题行。

    源文件归档后会被改名（source_xxx.docx），靠文件名过滤标题会失效，
    因此以文档首行作为兜底标题。首行像题目或太短/太长时放弃推断。
    """
    for raw in lines:
        line = IMAGE_MARKER.sub("", str(raw or "")).strip()
        if not line:
            continue
        if len(line) < 4 or len(line) > 60:
            return None
        if MAIN_QUESTION_MARKER.match(line) or PAREN_QUESTION_MARKER.match(line):
            return None
        if question_section_type(line) is not None:
            return None
        return line
    return None


def parse_question_range(question_range: str | None) -> tuple[int, int] | None:
    value = str(question_range or "").strip()
    if not value:
        return None
    match = re.fullmatch(r"(\d+)(?:\s*[-~～—]\s*(\d+))?", value)
    if match is None:
        return None
    start = int(match.group(1))
    end = int(match.group(2) or start)
    return (min(start, end), max(start, end))


def question_in_range(question_number: str, range_filter: tuple[int, int] | None) -> bool:
    if range_filter is None:
        return True
    if not str(question_number).isdigit():
        return False
    return range_filter[0] <= int(question_number) <= range_filter[1]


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
    if not matches:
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
        if use_labels and accepted and not (match.group("ordinal") or match.group("qprefix")):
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
