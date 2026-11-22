from __future__ import annotations

import html
import re
from typing import Any

from backend.scan_grading.equivalence_engine import merge_equivalent_forms
from question_bank.importers.batch_importer import (
    _MAIN_QUESTION_MARKER,
    answer_table_entries,
    _decimal_marker_continues,
    _extract_question_marker_number,
    _line_marker_is_decimal_looking,
    _looks_like_answer_section_heading,
    _next_leading_main_question_number,
    _split_consecutive_inline_main_questions,
    split_inline_main_question_paragraphs,  # noqa: F401  (re-exported for document_parsing consumers)
)
from question_bank.parsers.type_detector import (
    detect_grading_question_type,
    explicit_choice_labels,
    question_section_type,
    subq_mark_labels,
    validate_section_numbering,
)

_INLINE_IMAGE_MARKER = re.compile(r"\[\[IMAGE:(?P<path>.+?)\]\]")
_VISIBLE_FILL_BLANK_MARK = re.compile(
    r"(?:_{2,}|＿{1,}|﹏{2,}|<u\b[^>]*>.*?</u>|（\s*）|\(\s*\)|\b填空\b|[\u00a0\u3000]{2,})",
    re.IGNORECASE | re.DOTALL,
)
_VISIBLE_SUBPART = re.compile(
    r"(?:"
    r"任务\s*[一二三四五六七八九十百\d]+"
    r"|第[一二三四五六七八九十百\d]+问"
    r")"
)
_TABLE_HTML = re.compile(r"<table\b[^>]*>.*?</table>", re.IGNORECASE | re.DOTALL)
_TABLE_ROW_HTML = re.compile(r"<tr\b", re.IGNORECASE)
_TABLE_CELL_HTML = re.compile(r"<(?:td|th)\b", re.IGNORECASE)
_EXPLICIT_PROOF_MARKERS = ("证明", "求证")
_DRAWING_MARKERS = ("作图", "作出", "画出", "保留作图痕迹")
# Only this closed set of labels starts an answer/analysis bucket; stems use
# open-vocabulary labels like 【问题情境】, which must stay in the stem text.
# 【小题N】 is not here: inside a 【答案】 line it marks a sub-answer, and a
# standalone 【小题N】 line keeps its label in the current bucket.
_ANSWER_BLOCK_LABEL = re.compile(
    r"(【(?:答案|解析|分析|解答|详解|点睛|点评|小问\s*\d+\s*详解)】)"
)


def source_subpart_starts(lines):
    """Return source line positions of numbered tasks, excluding formula and figure references."""
    starts = []
    for index, line in enumerate(lines):
        text = re.sub(r"^\s*(?:\d+[.．、]\s*)?(?:[（(]\s*\d+\s*分\s*[)）]\s*)?(?:【(?:答案|解析|解答)】\s*)?", "", line)
        marker = re.match(r"[（(]\s*(\d{1,2})\s*[)）]", text)
        if marker and marker[1] in subq_mark_labels(text):
            starts.append((index, marker[1]))
    return starts


def flag_subpart_boundary(block, role, left, right, *, page=None):
    side = "题面" if role == "question" else "参考答案"
    location = f"（第 {page} 页）" if page else ""
    message = (f"第 {block['question_id'][1:]} 题{side}{location}无法确定第（{left}）问和第（{right}）问"
               "之间公式或配图的归属。请核对原件，尚未发送 AI。")
    issues = block.setdefault("material_issues", [])
    if message not in issues:
        issues.append(message)


def flag_material_order(block, role, preceding_lines, *, page=None, needs_new_source=False,
                        reason="无法确定公式图、数值或分值的先后顺序"):
    """Report the printed owner, including a subpart that started on an earlier page."""
    part = None
    for line in preceding_lines:
        text = _INLINE_IMAGE_MARKER.sub("", line).strip()
        starts = source_subpart_starts([text])
        named = re.match(r"(?:【答案】\s*)?【小题\s*(\d+)\s*】", text)
        if starts:
            part = starts[0][1]
        elif named:
            part = named[1]
    owner = f"第（{part}）问" if part else ""
    side = "参考答案" if role == "answer" else "题面"
    location = f"（第 {page} 页）" if page else ""
    action = "请重新上传原文件核对顺序" if needs_new_source else "请核对原件"
    message = f"第 {block['question_id'][1:]} 题{owner}{side}{location}{reason}。{action}，尚未发送 AI。"
    issues = block.setdefault("material_issues", [])
    if message not in issues:
        issues.append(message)


def check_saved_material_order(block):
    """Older sources retain Word anchors, but detached PDF runs have lost their coordinates."""
    for role in ("question", "answer"):
        paragraphs = [p for p in block.get(role+"_blocks") or [] if isinstance(p, dict)]
        if role not in block.get("pdf_material_roles", ()):
            from backend.document_parsing.docx import _check_word_material
            _check_word_material(block, role, paragraphs, saved=True)
            continue
        lines = [p.get("text", "").strip() for p in paragraphs]
        for i, line in enumerate(lines):
            if _INLINE_IMAGE_MARKER.search(line):
                bare = _INLINE_IMAGE_MARKER.sub("§", line)
                if re.search(r"§\s*\$\\(?:frac|sqrt)\{", bare):
                    flag_material_order(block, role, lines[:i+1], needs_new_source=True,
                                        reason="无法确定公式图是否已包含旁边的数式")
                if (bare.startswith("§") and re.search(r"[=＝]", bare)
                        and i >= 2 and all(re.search(r"[=＝]", t) for t in lines[i-2:i])):
                    flag_material_order(block, role, lines[:i+1], needs_new_source=True,
                                        reason="无法确定多行公式的大括号包含哪些条件")
            if not _INLINE_IMAGE_MARKER.fullmatch(line):
                continue
            # A result or score by itself beside a stand-alone graphic needs
            # the printed positions to distinguish an equation from two lines.
            adjacent = lines[max(0,i-1):i] + lines[i+1:i+2]
            if any(re.fullmatch(r"[=＝≈\s]*(?:\$[^$]+\$|[+−-]?\d[\d./／]*)?[。，…⋯.．·\s]*(?:\d+(?:\.\d+)?\s*分)?", t)
                   for t in adjacent if t):
                flag_material_order(block, role, lines[:i+1], needs_new_source=True)
                break


def parse_plain_question_blocks(doc_text: str) -> list[dict[str, Any]]:
    question_text, _ = _split_local_question_answer_text(doc_text)
    validate_section_numbering(question_text)
    normalized_doc_text = "\n".join(_normalize_inline_main_question_lines(doc_text))
    inline_blocks = _parse_inline_answer_blocks(normalized_doc_text)
    if inline_blocks:
        return inline_blocks

    parsed_questions: list[Any] = []
    try:
        from question_bank.importers.batch_importer import parse_paper_text

        parsed = parse_paper_text(
            normalized_doc_text,
            source_file="grading_config.docx",
            page_range="document",
        )
        parsed_questions = list(parsed.questions)
    except Exception:
        parsed_questions = []

    if parsed_questions:
        truncated: list[Any] = []
        last_number = 0
        for item in parsed_questions:
            number_str = str(getattr(item, "question_number", "") or "").strip()
            if not number_str.isdigit():
                truncated.append(item)
                continue
            number = int(number_str)
            if truncated and number <= last_number:
                break
            truncated.append(item)
            last_number = number
        parsed_questions = truncated

    fallback_blocks = (
        [] if parsed_questions else _split_doc_text_into_question_blocks(normalized_doc_text)
    )
    if parsed_questions:
        question_numbers = [
            str(int(str(getattr(item, "question_number", "") or "").strip()))
            for item in parsed_questions
            if str(getattr(item, "question_number", "") or "").strip().isdigit()
        ]
    else:
        question_numbers = [
            str(block.get("question_id") or "").removeprefix("Q")
            for block in fallback_blocks
            if str(block.get("question_id") or "").removeprefix("Q").isdigit()
        ]
    answer_section = _local_answer_section_text(normalized_doc_text)
    answer_blocks = _local_answer_blocks(answer_section)
    choice_answers = _extract_choice_answer_sequence(
        answer_section,
        question_numbers=question_numbers,
    )
    section_hints = _question_type_hints_from_section_headings(normalized_doc_text)

    blocks: list[dict[str, Any]] = []
    if parsed_questions:
        for item in parsed_questions:
            number = str(getattr(item, "question_number", "") or "").strip()
            if not number.isdigit():
                continue
            qid = f"Q{int(number)}"
            question_text = str(getattr(item, "question_text", "") or "").strip()
            answer_from_map = str(answer_blocks.get(number, "") or "").strip()
            parsed_answer = str(getattr(item, "answer_text", "") or "").strip()
            raw_answer = str(answer_from_map or parsed_answer).strip()
            qtype = _infer_local_question_type(
                question_text,
                raw_answer,
                number,
                section_type=section_hints.get(str(int(number)), ""),
            )
            canonical = _extract_canonical_answer_for_local_question(
                number=number,
                qtype=qtype,
                question_text=question_text,
                answer_text=raw_answer or answer_blocks.get(number, ""),
                choice_answers=choice_answers,
                explicitly_mapped=bool(answer_from_map or parsed_answer),
            )
            local_answer_trusted = _is_local_answer_trusted(
                qtype=qtype,
                question_text=question_text,
                canonical_answer=canonical,
                answer_text=raw_answer,
                explicitly_mapped=bool(answer_from_map),
            )
            blocks.append(
                {
                    "question_id": qid,
                    "text": question_text,
                    "question_text": question_text,
                    "answer_text": raw_answer,
                    "question_type": qtype,
                    "canonical_answer": canonical,
                    "accepted_forms": _local_accepted_forms(canonical, qtype),
                    "local_answer_trusted": local_answer_trusted,
                    "needs_review": not bool(raw_answer or canonical),
                }
            )
    else:
        for block in fallback_blocks:
            qid = str(block.get("question_id") or "")
            number = qid.removeprefix("Q")
            question_text = str(block.get("text") or "")
            raw_answer = answer_blocks.get(number, "")
            qtype = _infer_local_question_type(
                question_text,
                raw_answer,
                number,
                section_type=(
                    section_hints.get(str(int(number)), "")
                    if number.isdigit()
                    else ""
                ),
            )
            canonical = _extract_canonical_answer_for_local_question(
                number=number,
                qtype=qtype,
                question_text=question_text,
                answer_text=raw_answer,
                choice_answers=choice_answers,
                explicitly_mapped=bool(answer_blocks.get(number)),
            )
            local_answer_trusted = _is_local_answer_trusted(
                qtype=qtype,
                question_text=question_text,
                canonical_answer=canonical,
                answer_text=raw_answer,
                explicitly_mapped=bool(answer_blocks.get(number)),
            )
            block.update(
                {
                    "question_text": question_text,
                    "answer_text": raw_answer,
                    "question_type": qtype,
                    "canonical_answer": canonical,
                    "accepted_forms": _local_accepted_forms(canonical, qtype),
                    "local_answer_trusted": local_answer_trusted,
                    "needs_review": not bool(raw_answer or canonical),
                }
            )
            blocks.append(block)
    for block in blocks:
        number = str(block["question_id"]).removeprefix("Q")
        _apply_answer_evidence(block, [{"kind": "numbered", "text": answer_blocks.get(number, block.get("answer_text", ""))}])
    return blocks


def _parse_inline_answer_blocks(doc_text: str) -> list[dict[str, Any]] | None:
    full_text = str(doc_text or "")
    text, answer_section = _split_local_question_answer_text(full_text)
    if ("【答案】" not in text) and ("【解析】" not in text):
        return None

    lines = text.splitlines()
    markers: list[tuple[int, int]] = []
    last_number = 0
    for index, line in enumerate(lines):
        number = _extract_question_marker_number(line)
        if number is None:
            continue
        if not (1 <= number <= 99):
            continue
        if _line_marker_is_decimal_looking(line):
            # A decimal-looking line is body text unless it is exactly the
            # next question number.
            if not _decimal_marker_continues(number, last_number if markers else None):
                continue
        elif markers and number <= last_number:
            break
        markers.append((index, number))
        last_number = number
    if not markers:
        return None

    choice_answers = _extract_choice_answer_sequence(
        answer_section or _local_answer_section_text(text),
        question_numbers=[str(number) for _, number in markers],
    )
    section_hints = _question_type_hints_from_section_headings(text)
    blocks: list[dict[str, Any]] = []
    for position, (start, number) in enumerate(markers):
        end = markers[position + 1][0] if position + 1 < len(markers) else len(lines)
        parsed = _parse_inline_segment(
            number,
            lines[start:end],
            choice_answers,
            section_type=section_hints.get(str(number), ""),
        )
        if parsed:
            blocks.append(parsed)
    return blocks or None


def _parse_inline_segment(
    number: int,
    segment_lines: list[str],
    choice_answers: dict[str, str],
    *,
    section_type: str = "",
) -> dict[str, Any] | None:
    bucket = "stem"
    stem_lines: list[str] = []
    answer_lines: list[str] = []
    analysis_lines: list[str] = []
    for raw in segment_lines:
        line = str(raw or "").strip()
        if not line:
            continue
        if line.startswith("[公式:") or line.startswith("[公式："):
            continue
        if _ANSWER_BLOCK_LABEL.search(line):
            pieces = _ANSWER_BLOCK_LABEL.split(line)
            for piece in pieces:
                if piece == "【答案】":
                    bucket = "answer"
                elif _ANSWER_BLOCK_LABEL.fullmatch(piece):
                    bucket = "analysis"
                elif piece.strip():
                    {"stem": stem_lines, "answer": answer_lines, "analysis": analysis_lines}[bucket].append(piece.strip())
            continue
        if bucket == "stem":
            stem_lines.append(line)
        elif bucket == "answer":
            answer_lines.append(line)
        else:
            analysis_lines.append(line)

    question_text = _strip_leading_question_number(
        number, "\n".join(stem_lines).strip()
    )
    answer_raw = "\n".join(answer_lines).strip()
    analysis_raw = "\n".join(analysis_lines).strip()
    if not question_text and not answer_raw and not analysis_raw:
        return None

    num_str = str(number)
    qtype = _infer_local_question_type(
        question_text, answer_raw, num_str, section_type=section_type
    )
    canonical = _extract_canonical_answer_for_local_question(
        number=num_str,
        qtype=qtype,
        question_text=question_text,
        answer_text=answer_raw,
        choice_answers=choice_answers,
        explicitly_mapped=bool(answer_raw or choice_answers.get(num_str)),
    )
    local_answer_trusted = _is_local_answer_trusted(
        qtype=qtype,
        question_text=question_text,
        canonical_answer=canonical,
        answer_text=answer_raw,
        explicitly_mapped=bool(answer_raw or choice_answers.get(num_str)),
    )
    block = {
        "question_id": f"Q{number}",
        "text": question_text,
        "question_text": question_text,
        "answer_text": answer_raw,
        "analysis": analysis_raw,
        "question_type": qtype,
        "canonical_answer": canonical,
        "accepted_forms": _local_accepted_forms(canonical, qtype),
        "local_answer_trusted": local_answer_trusted,
        "needs_review": not bool(answer_raw or analysis_raw or canonical),
    }
    first_answer = next((index for index, value in enumerate(segment_lines)
                         if _ANSWER_BLOCK_LABEL.search(value)), len(segment_lines))
    _apply_answer_evidence(block, [{"kind": "inline", "line": first_answer + 1,
                                   "text": "\n".join(segment_lines[first_answer:])}])
    return block


def _split_local_question_answer_text(doc_text: str) -> tuple[str, str]:
    text = str(doc_text or "")
    try:
        from question_bank.importers.batch_importer import _split_answer_text

        question_text, answer_text = _split_answer_text(text)
        return str(question_text or ""), str(answer_text or "")
    except Exception:
        for index, line in enumerate(text.splitlines()):
            if _looks_like_answer_section_heading(line):
                lines = text.splitlines()
                return (
                    "\n".join(lines[:index]).strip(),
                    "\n".join(lines[index + 1 :]).strip(),
                )
    return text, ""


_EACH_QUESTION_SCORE = re.compile(r"每\s*(?:小|道)?\s*题\s*(?:为|计)?\s*(\d+(?:\.\d+)?)\s*分")
_ITEM_SCORE = re.compile(r"^(?:\d+\s*[.．、]\s*)?[（(]\s*(?:本题\s*)?\d+(?:\.\d+)?\s*分\s*[)）]")


def printed_paper_question_count(document_text: str) -> int | None:
    """Read independent printed totals. Never derive an expected count from detected question numbers."""
    from backend.document_parsing.rubric_auto_cropper import _SECTION_COUNT, _printed_count
    text, _ = _split_local_question_answer_text(document_text)
    titles = []
    started_questions = False
    for line in text.splitlines():
        line = line.strip().strip("#").strip()
        if not started_questions:
            total = re.search(r"(?:全卷|全试卷|本卷|本试卷|本张试卷)\s*(?:一共|共有|共计|共|计)\s*"
                              r"([\d一二两三四五六七八九十百]+)\s*(?:道|个)?\s*(?:小)?题", line)
            if total:
                return _printed_count(total[1])
        if question_section_type(line) is not None:
            titles.append(line)
            started_questions = False
        elif _MAIN_QUESTION_MARKER.match(line):
            if not titles:
                return None
            started_questions = True
        elif titles and not started_questions:
            titles[-1] += " " + line
    counts = [_SECTION_COUNT.search(title) for title in titles]
    return sum(_printed_count(m[1]) for m in counts) if counts and all(counts) else None


def _question_type_hints_from_section_headings(
    doc_text: str, *, section_scores: dict[str, str] | None = None,
) -> dict[str, str]:
    question_text, _ = _split_local_question_answer_text(doc_text)
    current_type = ""
    current_score = ""
    in_heading = False
    hints: dict[str, str] = {}
    for line in question_text.splitlines():
        value = str(line or "").strip()
        heading_type = question_section_type(value)
        if heading_type is not None:
            current_type = heading_type
            current_score = ""
            in_heading = True
        number = None if heading_type is not None else _extract_question_marker_number(value)
        if number is None and in_heading:
            score = _EACH_QUESTION_SCORE.search(value)
            if score:
                current_score = score[1]
        if heading_type is not None:
            continue
        if number is not None:
            in_heading = False
            if current_type:
                hints.setdefault(str(number), current_type)
            if section_scores is not None and current_score:
                section_scores.setdefault(str(number), current_score)
    return hints


def apply_printed_section_score(block: dict[str, Any], points: str) -> None:
    """Keep a printed per-item score with the material when its section heading is removed."""
    stem = str(block.get("question_text") or "").strip()
    if not points or not stem or _ITEM_SCORE.match(stem):
        return
    label = f"（{points}分）"
    for key in ("question_text", "text", "question_html"):
        if block.get(key):
            block[key] = label + "\n" + block[key]
    if block.get("question_blocks"):
        block["question_blocks"] = [{"text": label}, *block["question_blocks"]]


def _local_answer_section_text(doc_text: str) -> str:
    text = str(doc_text or "")
    try:
        from question_bank.importers.batch_importer import _split_answer_text

        _, answer_text = _split_answer_text(text)
        if str(answer_text or "").strip():
            return str(answer_text or "")
    except (ImportError, ValueError, TypeError):
        pass
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if _looks_like_answer_section_heading(line):
            return "\n".join(lines[index + 1 :]).strip()
    return ""


def _local_answer_blocks(answer_section: str) -> dict[str, str]:
    section = str(answer_section or "")
    if not section.strip():
        return {}
    try:
        from question_bank.importers.batch_importer import _split_numbered_blocks

        result: dict[str, str] = {}
        for block in _split_numbered_blocks(section):
            number = str(getattr(block, "number", "") or "").strip()
            if number.isdigit() and 1 <= int(number) <= 99:
                result.setdefault(
                    str(int(number)), str(getattr(block, "text", "") or "").strip()
                )
        for number, value, _position in answer_table_entries(section):
            result[number] = "\n".join(filter(None, [result.get(number), f"【答案】{value}"]))
        if result:
            return result
    except (ImportError, ValueError, TypeError):
        pass

    lines = section.splitlines()
    markers: list[tuple[int, str]] = []
    last_number = 0
    for index, line in enumerate(lines):
        if "声明" in line or "菁优网" in line:
            break
        number = _extract_question_marker_number(line)
        if number is None:
            continue
        if _line_marker_is_decimal_looking(line):
            if not _decimal_marker_continues(number, last_number if markers else None):
                continue
        elif markers and number <= last_number:
            break
        markers.append((index, str(number)))
        last_number = number
    result: dict[str, str] = {}
    for position, (start, number) in enumerate(markers):
        end = (
            markers[position + 1][0] if position + 1 < len(markers) else len(lines)
        )
        block = "\n".join(lines[start:end]).strip()
        if block:
            result[number] = block
    return result


def _choice_answer_from_text(value: str) -> str:
    values = _choice_answer_values(value)
    return values[0] if values else ""


def _choice_answer_values(value: str) -> list[str]:
    text = _strip_inline_html(str(value or "")).strip()
    text = _MAIN_QUESTION_MARKER.sub("", text)
    values = re.findall(
        r"(?:故\s*选|选择|选\s*[:：]|答\s*案\s*(?:是|为|选)?\s*[:：]?"
        r"|答\s*[:：]|【答案】)\s*[:：]?\s*([A-Da-d]+)(?![A-Za-z])",
        text,
    )
    bare = re.fullmatch(
        r"\s*([A-Da-d]+)\s*[。．.；;]?\s*",
        text,
    )
    if bare:
        values.append(bare.group(1))
    return list(dict.fromkeys(value.upper() for value in values))


def _apply_answer_evidence(block: dict[str, Any], sources: list[dict[str, Any]]) -> None:
    """Keep explicit answer locations, and never silently choose a conflicting result."""
    kind = block.get("question_type")
    if kind not in {"choice", "fill_blank"}:
        return
    evidence = []
    for source in sources:
        text = _strip_inline_html(str(source.get("text") or "")).strip()
        if kind == "choice":
            values = _choice_answer_values(text)
        else:
            values = [_clean_local_answer_text(value) for value in re.findall(
                r"(?:【答案】|故答案为\s*[:：]?|答案(?:是|为)\s*[:：]?)\s*([^。\n；;【]+)", text
            )]
        for value in values:
            if value:
                evidence.append({**{key: value for key, value in source.items() if key != "text"}, "value": value})
    values = list(dict.fromkeys(re.sub(r"\s+", "", e["value"]) for e in evidence))
    block["answer_evidence"] = evidence
    if len(values) > 1:
        block.update(canonical_answer="", accepted_forms=[], local_answer_trusted=False, needs_review=True)
        block.setdefault("parse_warnings", []).append(
            f"{block['question_id']} 同题答案不一致（{'、'.join(values)}），请核对答案与解析。"
        )
    elif kind == "choice" and values:
        canonical = values[0]
        block["canonical_answer"] = canonical
        block["accepted_forms"] = _local_accepted_forms(canonical, kind)
        block["local_answer_trusted"] = bool(re.fullmatch(r"[A-D]", canonical))
        block["needs_review"] = not block["local_answer_trusted"]
        if not block.get("answer_text"):
            block["answer_text"] = canonical
    elif kind == "choice" and block.get("canonical_answer"):
        block.update(local_answer_trusted=False, needs_review=True)
        block["answer_evidence"] = [{"kind": "sequence", "value": block["canonical_answer"]}]
        block.setdefault("parse_warnings", []).append("答案仅按出现顺序推测，未找到同题的明确题号或表格关系，请核对。")
    if not block.get("canonical_answer") and not block.get("answer_text") and not block.get("analysis"):
        block["needs_review"] = True


def _extract_choice_answer_sequence(
    answer_section: str,
    *,
    question_numbers: list[str] | None = None,
) -> dict[str, str]:
    section = str(answer_section or "")
    explicitly_numbered: dict[str, str] = {}
    for number, answer_text in _local_answer_blocks(section).items():
        answer = _choice_answer_from_text(answer_text)
        if answer:
            explicitly_numbered[str(int(number))] = answer
    if explicitly_numbered:
        return explicitly_numbered

    found: list[str] = []
    pattern = (
        r"(?:"
        r"故\s*选"
        r"|选择"
        r"|选\s*[:：]"
        r"|答\s*案\s*(?:是|为|选)?\s*[:：]?"
        r"|答\s*[:：]"
        r"|【答案】"
        r")\s*([A-Da-d])"
    )
    for match in re.finditer(pattern, section):
        found.append(match.group(1).upper())
    if not found:
        for match in re.finditer(
            r"(?:^|\n)\s*(?:\(\s*)?\d{1,2}\s*[.．、)）]\s*([A-Da-d])(?:\s|$)",
            section,
        ):
            found.append(match.group(1).upper())
    if not found:
        for match in re.finditer(r"(?:^|\n)\s*([A-D])\s*(?:\n|$)", section):
            found.append(match.group(1).upper())
    normalized_numbers = [
        str(int(number))
        for number in question_numbers or []
        if str(number or "").isdigit()
    ]
    if normalized_numbers:
        return {
            number: answer
            for number, answer in zip(normalized_numbers, found)
        }
    return {str(index): value for index, value in enumerate(found[:20], start=1)}


def _stem_without_data_tables(value: str) -> str:
    """Drop multi-cell tables so empty grid cells are not treated as blanks."""

    def replace_table(match: re.Match[str]) -> str:
        table = match.group(0)
        rows = len(_TABLE_ROW_HTML.findall(table))
        cells = len(_TABLE_CELL_HTML.findall(table))
        if rows >= 2 or cells >= 3:
            return " "
        return table

    return _TABLE_HTML.sub(replace_table, str(value or ""))


def has_visible_subparts(value: str) -> bool:
    """True when the stem has labeled tasks or numbered subquestions."""
    raw = str(value or "")
    if _VISIBLE_SUBPART.search(raw):
        return True
    # 括号小问编号走共享检测器：公式下标 S_(1)、分数 (1)/(2)、
    # 函数参数 f(1) 等不算小问。
    if subq_mark_labels(raw):
        return True
    stripped = _strip_inline_html(raw)
    return (
        stripped != raw
        and (
            _VISIBLE_SUBPART.search(stripped) is not None
            or bool(subq_mark_labels(stripped))
        )
    )


def has_visible_fill_blank_mark(value: str) -> bool:
    """True when the stem has a fill-in slot, including Word underlines."""
    raw = str(value or "")
    if _VISIBLE_FILL_BLANK_MARK.search(raw):
        return True
    stripped = _strip_inline_html(raw)
    return stripped != raw and _VISIBLE_FILL_BLANK_MARK.search(stripped) is not None


def has_visible_stem_fill_blank_mark(value: str) -> bool:
    """True when a fill-in slot sits in the stem, not only inside a data table."""
    return has_visible_fill_blank_mark(_stem_without_data_tables(value))


def has_explicit_choice_options(value: str) -> bool:
    return len(_explicit_option_labels(value)) >= 3


def _explicit_option_labels(value: str) -> set[str]:
    """Return option letters only when they carry visible option punctuation."""
    return explicit_choice_labels(value)


def _infer_local_question_type(
    question_text: str,
    answer_text: str,
    number: str,
    *,
    section_type: str = "",
) -> str:
    return detect_grading_question_type(question_text, section_type=section_type)


def _extract_canonical_answer_for_local_question(
    *,
    number: str,
    qtype: str,
    question_text: str,
    answer_text: str,
    choice_answers: dict[str, str],
    explicitly_mapped: bool,
) -> str:
    if qtype == "choice":
        # Same-question answers outrank a document-wide fallback sequence.
        if explicitly_mapped:
            direct_answer = _choice_answer_from_text(str(answer_text or ""))
            if direct_answer:
                return direct_answer
        answer = (
            choice_answers.get(str(int(number))) if str(number or "").isdigit() else ""
        )
        if answer:
            return answer
        match = re.search(
            r"(?:故\s*选|选择|选\s*[:：]|答\s*案\s*(?:是|为|选)?\s*[:：]?|答\s*[:：]|【答案】)\s*([A-Da-d])",
            str(answer_text or ""),
        )
        if match:
            return match.group(1).upper()
        bare = re.fullmatch(r"\s*([A-Da-d])\s*", str(answer_text or ""))
        return bare.group(1).upper() if bare else ""
    if qtype != "fill_blank":
        return ""

    text = str(answer_text or "")
    patterns = [
        r"【答案】\s*([^。\n；;]{1,120})",
        r"故答案为\s*[:：]?\s*([^。\n；;]{1,120})",
        r"答案(?:是|为)\s*[:：]?\s*([^。\n；;]{1,120})",
        r"答案\s*[:：]\s*([^。\n；;]{1,120})",
        r"答\s*[:：]\s*([^。\n；;]{1,120})",
        r"故答案为\s*[:：]?\s*([\s\S]{1,80}?)[。．\n]",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            value = _clean_local_answer_text(match.group(1))
            if value:
                return value
    for value in re.findall(r"\u3000\s*([^\u3000\n]{1,40}?)\s*\u3000", text):
        cleaned = _clean_local_answer_text(value)
        if cleaned:
            return cleaned
    if explicitly_mapped and _looks_like_bare_fill_answer(text):
        return _clean_local_answer_text(text)
    return ""


def _looks_like_bare_fill_answer(value: Any) -> bool:
    text = str(value or "").strip()
    if not text or "\n" in text or len(text) > 120:
        return False
    if re.search(r"(?:^|[，,；;。．])\s*(?:解|证明|理由|步骤)\s*[:：]?", text):
        return False
    if any(token in text for token in ("∵", "∴", "因为", "所以", "故而", "由此")):
        return False
    return bool(_clean_local_answer_text(text))


def _clean_local_answer_text(value: Any) -> str:
    text = str(value or "").strip()
    text = re.sub(r"^[：:，,、;\s]+|[。．，,、;\s]+$", "", text)
    text = text.replace("°", "").strip() if re.fullmatch(r"[\d.]+°", text) else text
    text = re.sub(r"\s+", " ", text).strip()
    if not text or text in {"解", "如下", "见解析"}:
        return ""
    return text[:120]


def _local_accepted_forms(canonical: str, qtype: str) -> list[str]:
    value = str(canonical or "").strip()
    if not value:
        return []
    if qtype == "choice":
        return [value.upper()]
    candidates = [value]
    for chunk in re.split(r"[；;、，,]|\s+或\s+|\bor\b", value):
        cleaned = _clean_local_answer_text(chunk)
        if cleaned:
            candidates.append(cleaned)
    return merge_equivalent_forms([], *candidates, max_forms=16)


def _has_multiple_required_answers(question_text: str) -> bool:
    text = str(question_text or "")
    if len(subq_mark_labels(text)) >= 2:
        return True
    return _required_blank_group_count(text) >= 2


def _required_blank_group_count(text: str) -> int:
    """Count distinct blank groups, not blank-character runs.

    A single Word underline can be stored as several underscore/space runs
    (``____　      　____``) or as ``<u>　      　</u>`` — both are one blank.
    """
    group_count = 0

    def _underlined(match: re.Match[str]) -> str:
        nonlocal group_count
        inner = _strip_inline_html(match.group("inner"))
        if _BLANK_CHAR.search(inner) and not _NON_BLANK_TEXT.search(inner):
            group_count += 1
            return ""
        return inner

    remaining = _UNDERLINED_SPAN.sub(_underlined, text)
    group_count += sum(
        1
        for run in _BLANK_GROUP_RUN.findall(remaining)
        if len(_BLANK_CHAR.findall(run)) >= 2
    )
    return group_count


_UNDERLINED_SPAN = re.compile(
    r"<u\b[^>]*>(?P<inner>.*?)</u>",
    re.IGNORECASE | re.DOTALL,
)
_BLANK_GROUP_RUN = re.compile(r"[_＿\s]+")
_BLANK_CHAR = re.compile(r"[_＿ 　]")
_NON_BLANK_TEXT = re.compile(r"[^_＿ 　\s]")


_SINGLE_OPTION_LETTER = re.compile(r"[A-Da-d][.．、。]?")
_FILL_LETTER_HINT = re.compile(r"填[‘'\"“”’(\（\s]{0,3}[A-Da-d]")


def _is_local_answer_trusted(
    *,
    qtype: str,
    question_text: str,
    canonical_answer: str,
    answer_text: str,
    explicitly_mapped: bool,
) -> bool:
    """Trust only a complete-looking objective answer tied to this question."""
    canonical = str(canonical_answer or "").strip()
    if not explicitly_mapped or not canonical or not str(answer_text or "").strip():
        return False
    if qtype == "choice":
        return re.fullmatch(r"[A-D]", canonical.upper()) is not None
    if qtype == "fill_blank":
        if _SINGLE_OPTION_LETTER.fullmatch(canonical) and not _FILL_LETTER_HINT.search(
            question_text
        ):
            return False
        return not _has_multiple_required_answers(question_text)
    return False


def _strip_leading_question_number(number: int | str, text: str) -> str:
    value = str(text or "").lstrip()
    if not str(number).isdigit():
        return value.strip()
    value = re.sub(
        rf"^(?P<prefix>(?:\[\[IMAGE:[^\r\n]+?\]\]\s*)*)(?:第\s*{number}\s*[题題]|{number}\s*[.．、])\s*",
        r"\g<prefix>", value, count=1,
    )
    return value.strip()


def _split_doc_text_into_question_blocks(doc_text: str) -> list[dict[str, str]]:
    lines = _normalize_inline_main_question_lines(doc_text)
    markers: list[tuple[int, str]] = []
    last_number = 0
    for index, line in enumerate(lines):
        if _looks_like_answer_section_heading(line) and markers:
            break
        number = _extract_question_marker_number(line)
        if number is None:
            continue
        if _line_marker_is_decimal_looking(line):
            if not _decimal_marker_continues(number, last_number if markers else None):
                continue
        elif markers and number <= last_number:
            break
        markers.append((index, f"Q{number}"))
        last_number = number
    blocks: list[dict[str, str]] = []
    for position, (start, qid) in enumerate(markers):
        end = (
            markers[position + 1][0] if position + 1 < len(markers) else len(lines)
        )
        text = "\n".join(lines[start:end]).strip()
        if text:
            blocks.append({"question_id": qid, "text": text})
    return blocks


def _normalize_inline_main_question_lines(doc_text: str) -> list[str]:
    lines: list[str] = []
    current_number: int | None = None
    in_answer_section = False
    raw_lines = [line.rstrip() for line in str(doc_text or "").splitlines()]
    for index, line in enumerate(raw_lines):
        if _looks_like_answer_section_heading(line) and current_number is not None:
            in_answer_section = True
        if in_answer_section:
            lines.append(line)
            continue
        leading_number = _extract_question_marker_number(line)
        if leading_number is not None and (
            not _line_marker_is_decimal_looking(line)
            or _decimal_marker_continues(leading_number, current_number)
        ):
            current_number = leading_number
        if current_number is None:
            lines.append(line)
            continue
        segments, current_number = _split_consecutive_inline_main_questions(
            line,
            current_number=current_number,
            following_number=_next_leading_main_question_number(
                raw_lines, after_index=index, previous=current_number
            ),
        )
        lines.extend(segments)
    return lines


def infer_question_type_from_text(text: str) -> str:
    return detect_grading_question_type(text)


def flatten_answer_blocks(answer_map: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if isinstance(answer_map, dict):
        for blocks in answer_map.values():
            if isinstance(blocks, list):
                result.extend(block for block in blocks if isinstance(block, dict))
    return result


def _rich_block_text(block: Any) -> str:
    return str(block.get("text") or "") if isinstance(block, dict) else str(block or "")


def rich_blocks_plain_text(blocks: list[Any]) -> str:
    return _strip_inline_html(
        _INLINE_IMAGE_MARKER.sub("", "\n".join(_rich_block_text(b) for b in blocks))
    )


def rich_text_for_model(value: Any) -> str:
    """Preserve visible structure while removing private image paths and HTML."""
    text = _INLINE_IMAGE_MARKER.sub("[图片]", str(value or ""))
    return _strip_inline_html(text).strip()


def _strip_inline_html(value: str) -> str:
    text = str(value or "")
    text = re.sub(
        r"<sup\b[^>]*>(.*?)</sup>",
        lambda match: f"^({match.group(1)})" if match.group(1).strip() else "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(
        r"<sub\b[^>]*>(.*?)</sub>",
        lambda match: f"_({match.group(1)})" if match.group(1).strip() else "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(
        r"<u\b[^>]*>(.*?)</u>",
        lambda match: f"____{match.group(1)}____",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(r"<br\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(?:td|th)\s*>", " | ", text, flags=re.IGNORECASE)
    text = re.sub(r"</tr\s*>", "\n", text, flags=re.IGNORECASE)
    # Bare < and > are mathematical comparisons, not HTML. Removing everything
    # between them can silently eat several lines, including question headings.
    text = re.sub(r"</?(?:p|span|div|table|tbody|thead|tr|td|th|b|strong|i|em|img|sup|sub|u)\b[^>]*>", "", text, flags=re.I)
    return html.unescape(text)


def image_paths_from_rich_text(value: str) -> list[str]:
    seen: list[str] = []
    for match in _INLINE_IMAGE_MARKER.finditer(str(value or "")):
        path = match.group("path").strip()
        if path and path not in seen:
            seen.append(path)
    return seen


def _parse_answer_section_blocks(answer_blocks: list[Any]) -> tuple[str, str]:
    # The rich-content mapper has already assigned these blocks to one question's
    # answer section. Treat unheaded paragraphs as solution content as well:
    # many Word answer sheets put only the first answer on a labelled line and
    # continue the proof/derivation in ordinary paragraphs.
    in_solution = True
    awaiting_answer = False
    solution_lines: list[str] = []
    final_answer = ""
    for block in answer_blocks:
        text = _rich_block_text(block)
        for raw in text.splitlines() if "\n" in text else [text]:
            line = str(raw or "").strip()
            if not line:
                continue
            if "【答案】" in line:
                in_solution = False
                after = line.split("【答案】", 1)[1].strip()
                if re.match(r"【小题\s*\d+】", after):
                    solution_lines.append(after)
                    awaiting_answer = False
                    in_solution = True
                elif after:
                    final_answer = _clean_local_answer_text(_strip_inline_html(after))
                    awaiting_answer = False
                    in_solution = True
                else:
                    awaiting_answer = True
                continue
            if awaiting_answer:
                final_answer = _clean_local_answer_text(_strip_inline_html(line))
                awaiting_answer = False
                in_solution = True
                continue
            if "【点评】" in line or "【点睛】" in line:
                in_solution = False
                continue
            if any(marker in line for marker in ("【解答】", "【分析】", "【解析】")):
                in_solution = True
                marker = next(
                    marker
                    for marker in ("【解答】", "【分析】", "【解析】")
                    if marker in line
                )
                after = line.split(marker, 1)[1].strip()
                if after:
                    solution_lines.append(after)
                continue
            if line.startswith("【") and "】" in line:
                label = line.split("】", 1)[0] + "】"
                if _ANSWER_BLOCK_LABEL.fullmatch(label) or re.match(
                    r"【小题\s*\d+】", line
                ):
                    in_solution = True
                    if re.match(r"【小题\s*\d+】", line):
                        solution_lines.append(line)
                        continue
                    after = line.split("】", 1)[1].strip()
                    if after:
                        solution_lines.append(after)
                    continue
                # Unknown labels are stem section names, not answer markers;
                # keep the whole line without changing in_solution.
            if in_solution:
                solution_lines.append(line)
    solution_text = "\n".join(solution_lines).strip()
    plain = _strip_inline_html(_INLINE_IMAGE_MARKER.sub("", solution_text))
    if not final_answer:
        match = re.search(r"故\s*选\s*[:：]?\s*([A-Da-d]+)", plain)
        if match:
            final_answer = match.group(1).upper()
        else:
            match = re.search(r"故\s*答\s*案\s*为\s*[:：]?\s*([^。\n．]+)", plain)
            if match:
                final_answer = match.group(1).strip().rstrip("．.")
    return final_answer, solution_text


def _merge_complete_rich_text(parts: list[str], additional: str) -> list[str]:
    extra = str(additional or "").strip()
    if not extra:
        return parts
    current = "\n".join(str(part or "").strip() for part in parts if str(part or "").strip())
    if not current:
        return [extra]

    def signature(value: str) -> str:
        visible = _strip_inline_html(str(value or ""))
        return re.sub(r"\s+", "", visible).strip()

    current_signature = signature(current)
    extra_signature = signature(extra)
    if not extra_signature or extra_signature == current_signature:
        return parts
    # Prefer the fuller projection when one sufficiently descriptive fragment
    # contains the other; short answers such as "A" are compared only exactly.
    if len(current_signature) >= 12 and current_signature in extra_signature:
        return [extra]
    if len(extra_signature) >= 12 and extra_signature in current_signature:
        return parts
    return [*parts, extra]


def flag_question_number_gaps(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Warn when split question numbers do not start at 1 or skip a number.

    Mirrors the bank-import numbering review: the warning lands on the block
    after the gap and only marks ``needs_review``; the teacher decides.
    """
    previous: int | None = None
    for block in blocks:
        number_text = str(block.get("question_id") or "").removeprefix("Q")
        if not number_text.isdigit():
            continue
        number = int(number_text)
        if previous is None:
            if number != 1:
                block.setdefault("parse_warnings", []).append(
                    f"题号从 {number} 开始，未从 1 开始；请核对前面的题是否漏拆。"
                )
                block["needs_review"] = True
        elif number > previous + 1:
            missing = "、".join(str(value) for value in range(previous + 1, number))
            block.setdefault("parse_warnings", []).append(
                f"题号不连续，缺第 {missing} 题；请核对原卷是否删题或漏拆。"
            )
            block["needs_review"] = True
        if previous is None or number > previous:
            previous = number
    return blocks


def parse_rich_question_blocks(
    number: int,
    question_blocks: list[Any],
    answer_blocks: list[Any] | None,
    choice_answers: dict[str, str],
    *,
    section_type: str = "",
) -> dict[str, Any] | None:
    answer_sources = [
        {**(block.get("answer_source") or {"kind": "inline" if block.get("inline_answer") else "numbered",
                                           "paragraph": block.get("source_paragraph", index + 1)}),
         "text": _rich_block_text(block)}
        for index, block in enumerate(answer_blocks or []) if isinstance(block, dict)
    ]
    # The mapper assigns inline answers their own stored/display role. Parse
    # their labels through the original inline path, including sub-answers.
    inline_answers = [
        block for block in answer_blocks or []
        if isinstance(block, dict) and block.get("inline_answer")
    ]
    answer_blocks = [
        block for block in answer_blocks or []
        if not isinstance(block, dict) or not block.get("inline_answer")
    ]
    lines: list[str] = []
    for block in [*question_blocks, *inline_answers]:
        text = _rich_block_text(block)
        lines.extend(text.splitlines() if "\n" in text else [text])
    bucket = "stem"
    stem_lines: list[str] = []
    answer_lines: list[str] = []
    analysis_lines: list[str] = []
    for raw in lines:
        line = str(raw or "").strip()
        if not line:
            continue
        if _ANSWER_BLOCK_LABEL.search(line):
            pieces = _ANSWER_BLOCK_LABEL.split(line)
            for piece in pieces:
                if piece == "【答案】":
                    bucket = "answer"
                elif _ANSWER_BLOCK_LABEL.fullmatch(piece):
                    bucket = "analysis"
                elif piece.strip():
                    {"stem": stem_lines, "answer": answer_lines, "analysis": analysis_lines}[bucket].append(piece.strip())
            continue
        if bucket == "stem":
            stem_lines.append(line)
        elif bucket == "answer":
            answer_lines.append(line)
        else:
            analysis_lines.append(line)

    if answer_blocks:
        final, analysis = _parse_answer_section_blocks(answer_blocks)
        if final:
            answer_lines = _merge_complete_rich_text(answer_lines, final)
        if analysis:
            analysis_lines = _merge_complete_rich_text(analysis_lines, analysis)

    question_html = _strip_leading_question_number(
        number, "\n".join(stem_lines).strip()
    )
    answer_html = "\n".join(answer_lines).strip()
    analysis_html = "\n".join(analysis_lines).strip()
    image_paths = image_paths_from_rich_text(question_html)
    question_text = _strip_leading_question_number(number, _strip_inline_html(
        _INLINE_IMAGE_MARKER.sub("", question_html)
    ).strip())
    answer_text = _strip_inline_html(
        _INLINE_IMAGE_MARKER.sub("", answer_html)
    ).strip()
    if not question_text and not answer_text and not analysis_html and not image_paths:
        return None

    num_str = str(number)
    qtype = _infer_local_question_type(
        question_html or question_text,
        answer_text,
        num_str,
        section_type=section_type,
    )
    canonical = _extract_canonical_answer_for_local_question(
        number=num_str,
        qtype=qtype,
        question_text=question_text,
        answer_text=answer_text,
        choice_answers=choice_answers,
        explicitly_mapped=bool(answer_text and (answer_lines or answer_blocks)),
    )
    local_answer_trusted = _is_local_answer_trusted(
        qtype=qtype,
        question_text=question_text,
        canonical_answer=canonical,
        answer_text=answer_text,
        explicitly_mapped=bool(answer_text and (answer_lines or answer_blocks)),
    )
    block = {
        "question_id": f"Q{number}",
        "text": question_text,
        "question_text": question_text,
        "question_html": question_html,
        "answer_text": answer_text,
        "answer_html": answer_html,
        "analysis": _strip_inline_html(analysis_html).strip(),
        "analysis_html": analysis_html,
        "image_paths": image_paths,
        "question_type": qtype,
        "canonical_answer": canonical,
        "accepted_forms": _local_accepted_forms(canonical, qtype),
        "local_answer_trusted": local_answer_trusted,
        "needs_review": not bool(answer_text or analysis_html or canonical),
    }
    _apply_answer_evidence(block, answer_sources)
    return block
