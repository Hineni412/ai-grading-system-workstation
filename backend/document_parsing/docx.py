from __future__ import annotations

import io
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.document_parsing.calculation_section import (
    calculation_decimals, calculation_lines, calculation_sections, calculation_total, word_question_order,
)
from backend.document_parsing.question_blocks import (
    _question_type_hints_from_section_headings,
    apply_printed_section_score,
    flag_material_order,
    flag_question_number_gaps,
    image_paths_from_rich_text,
    parse_plain_question_blocks,
    parse_rich_question_blocks,
)
from question_bank.parsers.paper_markup import rich_blocks_plain_text
from question_bank.parsers.paper_numbering import (
    IMAGE_MARKER, MAIN_QUESTION_MARKER, PAREN_QUESTION_MARKER, boundary_text, question_number_key, split_answer_text,
)
from question_bank.parsers.word_rich_content import split_word_question_paragraphs
from question_bank.parsers.type_detector import (
    RepeatedQuestionNumberError,
    subq_mark_labels,
    validate_section_numbering,
)


class ControlledDocxWriteError(RuntimeError):
    """A caller-owned asset write failed and must not be hidden by fallback."""


def _check_word_condition_groups(block, role, paragraphs, *, saved=False):
    from lxml import etree
    from question_bank.importers.docx_importer import _word_condition_group

    texts = [str(p.get("text") or "") for p in paragraphs]
    for i, paragraph in enumerate(paragraphs):
        raw = paragraph.get("xml") or ""
        if "begChr" not in raw or ("eqArr" not in raw and ":mr" not in raw):
            continue
        xml = etree.fromstring(raw.encode())
        for delimiter in xml.xpath("//*[local-name()='d' and not(ancestor::*[local-name()='Fallback'])]"):
            group = _word_condition_group(delimiter)
            if group == "" or (saved and group and group not in texts[i]):
                flag_material_order(block, role, texts[:i+1], needs_new_source=saved,
                                    reason="无法确定多行公式的大括号包含哪些条件")


def separate_docx_answer_blocks(file_bytes, paper_blocks, *, asset_root, write_created_file):
    """Map a separate answer document through the existing rich-content parser."""
    from question_bank.importers.docx_importer import import_docx
    from collections import Counter
    from question_bank.parsers.word_rich_content import map_rich_content_by_number, partition_ambiguous_floating_images

    extracted = import_docx(io.BytesIO(file_bytes), source_name="answer.docx",
        asset_root=asset_root, asset_root_is_output_dir=True, answer_document=True, use_page_layout=True,
        write_created_file=write_created_file)
    paragraphs, candidates = partition_ambiguous_floating_images(split_word_question_paragraphs(extracted.rich_paragraphs))
    answers = map_rich_content_by_number(paragraphs, source_file="answer.docx", answer_document=True)["answer"]
    numbers = {question_number_key(str(b["question_id"]).lstrip("Qq")) for b in paper_blocks}
    located_candidates = [{**c, "source_section": "answer"} for c in candidates
                          if c["previous_question_id"][1:] in numbers and c["next_question_id"][1:] in numbers]
    result = []
    for block in paper_blocks:
        number = int(str(block["question_id"]).lstrip("Qq"))
        answer = parse_rich_question_blocks(number, [{"text": f"{number}. 题目", "html": f"{number}. 题目"}],
            answers.get(str(number)), {},
            section_type=str(block.get("printed_question_type") or ""), source_only=True)
        if answer:
            answer["answer_blocks"] = answers.get(str(number), [])
            warnings = [w for p in answer["answer_blocks"] for w in p.get("parse_warnings", ())]
            if warnings:
                answer.setdefault("parse_warnings", []).extend(dict.fromkeys(warnings))
                answer["needs_review"] = True
                answer["local_answer_trusted"] = False
            _check_word_condition_groups(answer, "answer", answer["answer_blocks"])
            question_parts = subq_mark_labels(block.get("question_text", ""))
            answer_text = rich_blocks_plain_text(answer["answer_blocks"])
            answer_parts = subq_mark_labels(answer_text) or tuple(re.findall(r"【小题\s*(\d+)】", answer_text))
            if question_parts and answer_parts and set(question_parts) != set(answer_parts):
                answer.setdefault("parse_warnings", []).append(
                    f"题面有 {len(question_parts)} 个小问，同号答案有 {len(answer_parts)} 个小问；请核对答案对应关系。")
                answer["needs_review"] = True
                answer["local_answer_trusted"] = False
            # An answer-only file may contain bare numbered solutions without
            # an explicit "answer" marker; the rich parser puts them in analysis.
            if not answer.get('answer_text') and (answer.get('analysis') or answer.get('canonical_answer')):
                answer['answer_text'] = answer.get('canonical_answer') or answer['analysis']
                answer['answer_html'] = answer.get('analysis_html') or answer['answer_text']
            result.append(answer)
    unmatched = sorted(set(str(number) for number in answers) - set(numbers))
    if unmatched and result:
        result[0].setdefault("parse_warnings", []).append(
            f"答案文件有题面未出现的题号：{'、'.join(unmatched)}；请核对原题与答案的对应关系。")
        result[0]["needs_review"] = True
        result[0]["local_answer_trusted"] = False
    if result:
        if located_candidates:
            result[0]["_ambiguous_assets"] = located_candidates
        # Count displayed occurrences, since an unnumbered picture can reuse a
        # relationship also used in a numbered answer. The original answer
        # document is archived with the source and retains every such picture.
        original = Counter(m["path"] for p in extracted.rich_paragraphs for m in IMAGE_MARKER.finditer(p["text"]))
        assigned = Counter(m["path"] for b in result for p in b["answer_blocks"] for m in IMAGE_MARKER.finditer(p["text"]))
        assigned.update(c["path"] for c in located_candidates)
        unlocated = sum((original - assigned).values())
        if unlocated:
            result[0]["unlocated_word_answer_pictures"] = unlocated
            result[0].setdefault("parse_warnings", []).append(
                f"答案原件中有 {unlocated} 处配图无法对应题号，已随原答案文件保留，请核对原件。")
            result[0]["needs_review"] = True
            result[0]["local_answer_trusted"] = False
    return result


def _number_calculations(paragraphs):
    lines = [boundary_text(str(p.get("text") or "")) for p in paragraphs]
    groups = calculation_sections(lines)
    if not groups:
        return paragraphs, {}, {}
    order = word_question_order(lines, groups)
    scores, shifted = {}, {}
    result = list(paragraphs)
    for i in calculation_decimals(lines):
        # The rich Word reader already treats nested list levels as part of a stem.
        result[i] = {**paragraphs[i], "numbering_level": 1}
    for i, (number, printed) in order.items():
        text = paragraphs[i]["text"]
        if printed is None:
            labels = []
            for part in groups[i]:
                for line in calculation_lines(lines[part]):
                    if label := PAREN_QUESTION_MARKER.match(line):
                        labels.append(int(label["number"]))
                result[part] = {**paragraphs[part], "text": "\n".join(calculation_lines(paragraphs[part]["text"]))}
            scores[str(number)] = (calculation_total(lines[i], len(labels))
                                   if labels == list(range(1, len(labels)+1)) else None)
            text = f"{number}. {text}"
        elif printed != number:
            shifted[str(number)] = printed
            marker = MAIN_QUESTION_MARKER.match(text)
            if not marker:
                raise RepeatedQuestionNumberError("请核对计算题后的 Word 题号。")
            text = text[:marker.start("number")] + str(number) + text[marker.end("number"):]
        else:
            continue
        result[i] = {**paragraphs[i], "text": text}
    return result, scores, shifted


def parse_docx_question_blocks(
    file_bytes: bytes,
    *,
    fallback_doc_text: str = "",
    temporary_root: str | Path,
    asset_root: str | Path | None = None,
    register_created_file: Callable[[Path], None] | None = None,
    write_created_file: Callable[[Path, bytes], None] | None = None,
    document_text_out: list[str] | None = None,
    preserve_preview_xml: bool = False,
    read_created_file: Callable[[str], bytes] | None = None,
) -> list[dict[str, Any]]:
    rich_failed = False
    parsed_text: list[str] = []
    try:
        rich_blocks = _extract_rich_question_blocks(
            file_bytes,
            temporary_root=temporary_root,
            asset_root=asset_root,
            register_created_file=register_created_file,
            write_created_file=write_created_file,
            document_text_out=parsed_text,
            preserve_preview_xml=preserve_preview_xml,
            read_created_file=read_created_file,
        )
    except (ControlledDocxWriteError, RepeatedQuestionNumberError):
        raise
    except Exception:
        rich_blocks = None
        rich_failed = True
    if document_text_out is not None:
        document_text_out.extend(parsed_text)
    if rich_blocks:
        return flag_question_number_gaps(rich_blocks)
    text = fallback_doc_text or "\n".join(parsed_text)
    if not text:
        from backend.document_parsing.text import extract_docx_text
        text = extract_docx_text(file_bytes)
        if document_text_out is not None:
            document_text_out.append(text)
    paragraphs, totals, shifted = _number_calculations([{"text": line} for line in text.splitlines()])
    text = "\n".join(p["text"] for p in paragraphs)
    blocks = parse_plain_question_blocks(text, source_only=True)
    section_scores: dict[str, str] = {}
    _question_type_hints_from_section_headings(text, section_scores=section_scores)
    for block in blocks:
        number = block["question_id"][1:]
        if number in shifted:
            block["renumbered_from"] = shifted[number]
        if totals.get(number, "") is None:
            block.setdefault("material_issues", []).append(f"第 {number} 题计算题的小问编号不连续，请核对原卷。")
        apply_printed_section_score(block, totals.get(number, section_scores.get(number, "")))
    if blocks and file_bytes.startswith(b"PK\x03\x04"):
        # A plain paragraph reader cannot prove that Word's equations and pictures survived.
        import zipfile
        from lxml import etree
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as document:
            body = etree.fromstring(document.read("word/document.xml"))
        if any(etree.QName(node).localname in {"oMath", "drawing", "pict", "object"}
               for node in body.iter() if isinstance(node.tag, str)):
            blocks[0]["material_issues"] = ["Word 原件含公式或配图，当前只读到普通文字，无法确认这些内容的归属。"]
            blocks[0]["needs_review"] = True
    if rich_failed:
        for block in blocks:
            block.setdefault("parse_warnings", []).append("Word 图文结构未能完整读取，当前为文字提取结果；请核对配图、公式与题目边界。")
            block["needs_review"] = True
            block["local_answer_trusted"] = False
    return flag_question_number_gaps(blocks)


def _extract_rich_question_blocks(
    file_bytes: bytes,
    *,
    temporary_root: str | Path,
    asset_root: str | Path | None = None,
    register_created_file: Callable[[Path], None] | None = None,
    write_created_file: Callable[[Path, bytes], None] | None = None,
    document_text_out: list[str] | None = None,
    preserve_preview_xml: bool = False,
    read_created_file: Callable[[str], bytes] | None = None,
) -> list[dict[str, Any]] | None:
    from question_bank.parsers.word_rich_content import (
        map_rich_content_by_number,
        partition_ambiguous_floating_images,
    )
    from question_bank.importers.docx_importer import import_docx

    temporary_path = Path(temporary_root)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    source_path = temporary_path / f"_rich_split_{timestamp}.docx"

    def controlled_writer(path: Path, content: bytes) -> None:
        assert write_created_file is not None
        try:
            write_created_file(path, content)
        except Exception as error:
            raise ControlledDocxWriteError() from error

    extracted = import_docx(
        io.BytesIO(file_bytes),
        source_name=source_path,
        asset_root=asset_root,
        asset_root_is_output_dir=write_created_file is not None,
        use_page_layout=True,
        register_created_file=register_created_file,
        write_created_file=(
            controlled_writer if write_created_file is not None else None
        ),
    )
    if document_text_out is not None:
        document_text_out.append(rich_blocks_plain_text(extracted.rich_paragraphs))
    question_text, _ = split_answer_text(extracted.text)
    validate_section_numbering(question_text)
    paragraphs, totals, shifted = _number_calculations(split_word_question_paragraphs(extracted.rich_paragraphs))
    normalized_paragraphs, ambiguous_assets = partition_ambiguous_floating_images(paragraphs)
    content = map_rich_content_by_number(
        normalized_paragraphs,
        source_file=str(source_path),
    )
    question_map = content.get("question") if isinstance(content, dict) else {}
    answer_map = content.get("answer") if isinstance(content, dict) else {}
    if not isinstance(question_map, dict) or not question_map:
        return None
    if shifted and answer_map and set(answer_map) != set(question_map):
        raise RepeatedQuestionNumberError("计算题后重新编号，答案与大题未能逐题对应。")

    def numeric_key(value: str) -> int:
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            return 999

    section_scores: dict[str, str] = {}
    section_hints = _question_type_hints_from_section_headings(
        rich_blocks_plain_text(paragraphs), section_scores=section_scores,
    )
    section_hints.update({n: "calculation" for n in totals})
    section_scores.update(totals)
    blocks: list[dict[str, Any]] = []
    for number_key in sorted(question_map, key=numeric_key):
        number = numeric_key(number_key)
        if not (1 <= number <= 99):
            continue
        block = parse_rich_question_blocks(
            number,
            question_map.get(number_key) or [],
            answer_map.get(number_key) if isinstance(answer_map, dict) else None,
            {},
            section_type=section_hints.get(str(number), ""),
            source_only=True,
        )
        if block:
            block["printed_question_number"] = number_key
            if number_key in shifted:
                block["renumbered_from"] = shifted[number_key]
            notes = [p["placement_note"] for p in question_map[number_key] if p.get("placement_note")]
            if notes:
                block["placement_notes"] = notes
            source_answers = answer_map.get(number_key, []) if isinstance(answer_map, dict) else []
            _check_word_condition_groups(block, "question", question_map[number_key])
            _check_word_condition_groups(block, "answer", source_answers)
            if preserve_preview_xml:
                from question_bank.services.rich_content_service import strip_leading_question_number
                block["question_blocks"] = strip_leading_question_number(question_map[number_key], number_key)
                block["answer_blocks"] = strip_leading_question_number(source_answers, str(number))
            if totals.get(number_key, "") is None:
                block.setdefault("material_issues", []).append(f"第 {number} 题计算题的小问编号不连续，请核对原卷。")
            apply_printed_section_score(block, section_scores.get(str(number), ""))
            warnings: list[str] = [str(warning) for p in [*(question_map.get(number_key) or []), *source_answers] for warning in p.get("parse_warnings", [])]
            question_parts = subq_mark_labels(block.get("question_text", ""))
            answer_parts = set(re.findall(r"【小题\s*(\d+)】", rich_blocks_plain_text(source_answers)))
            if question_parts and answer_parts and set(question_parts) != answer_parts:
                warnings.append(f"题面有 {len(question_parts)} 个小问，同号答案有 {len(answer_parts)} 个小问；请核对原卷合并或删题后的答案对应关系。")
            if warnings:
                block.setdefault("parse_warnings", []).extend(warnings)
                block["needs_review"] = True
                block["local_answer_trusted"] = False
            blocks.append(block)
    by_number = {int(b["question_id"][1:]): b for b in blocks}
    for answer_number in answer_map or {}:
        number = numeric_key(answer_number)
        if number not in by_number and by_number:
            previous = [n for n in by_number if n < number]
            owner = by_number[max(previous) if previous else min(by_number)]
            owner.setdefault("parse_warnings", []).append(f"答案区保留了第 {number} 题，但题面没有同号大题；请核对是否需要并入本题。")
            owner["needs_review"] = True
            owner["local_answer_trusted"] = False

    # Preserve every body image, including VML pictures, images on headings and
    # pictures belonging to an answer whose original question was removed.
    # Unassigned pictures use the existing manual image review lane.
    assigned = {path for b in blocks for key in ("question_html", "answer_html", "analysis_html") for path in image_paths_from_rich_text(b.get(key, ""))}
    assigned.update(str(a["path"]) for a in ambiguous_assets)
    missing = [p for p in extracted.image_paths if p not in assigned and _unassigned_image_has_content(p, read_created_file)]
    if blocks and missing:
        for path in missing:
            if len(blocks) == 1:
                blocks[0]["question_html"] += f"\n[[IMAGE:{path}]]"
                blocks[0].setdefault("image_paths", []).append(path)
            else:
                ambiguous_assets.append({"path": path, "previous_question_id": blocks[0]["question_id"], "next_question_id": blocks[1]["question_id"], "source_section": "question"})
        blocks[0].setdefault("parse_warnings", []).append(f"有 {len(missing)} 张图片没有明确的题号位置，已保留供核对归属。")
        blocks[0]["needs_review"] = True
    if blocks and ambiguous_assets:
        blocks[0]["_ambiguous_assets"] = ambiguous_assets
    if blocks and preserve_preview_xml:
        # Keep the already extracted XML for preview projection. Images use the
        # owned asset lane; the preview renderer does not resolve Word drawings.
        blocks[0]["_word_paragraphs"] = [
            {"text": re.sub(r"\[\[IMAGE:[^\]\r\n]+\]\]", "", str(p.get("text") or "")),
             "xml": str(p["xml"])}
            for p in extracted.rich_paragraphs
            if p.get("xml")
        ]
    return blocks or None


def _unassigned_image_has_content(path: str, read_created_file: Callable[[str], bytes] | None = None) -> bool:
    """Ignore white placeholders outside questions; keep uncertain formats."""
    from PIL import Image

    try:
        image = io.BytesIO(read_created_file(path)) if read_created_file else path
        with Image.open(image) as source:
            picture = source.convert("RGBA")
            visible = Image.new("RGB", picture.size, "white")
            visible.paste(picture, mask=picture.getchannel("A"))
            # Word's blank title placeholders can have one-level RGB rounding.
            # Any darker pixel preserves the image for teacher review.
            return any(low < 254 for low, _high in visible.getextrema())
    except (OSError, ValueError):
        return True
