"""Assign extracted Word paragraphs and pictures to numbered questions and answers."""

from __future__ import annotations

import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml.etree import XMLSyntaxError, tostring

from question_bank.parsers.paper_numbering import (
    ANSWER_HEADING,
    IMAGE_MARKER,
    MAIN_QUESTION_MARKER,
    PAREN_QUESTION_MARKER,
    answer_table_entries,
    boundary_text,
    has_sequential_main_marker,
    main_marker_is_decimal,
    main_marker_starts_block,
    question_number_key,
    split_inline_main_question_paragraphs,
)
from question_bank.parsers.paper_text import (
    ANSWER_CONTENT_LABEL,
    document_title_hint,
    is_rich_noise_paragraph,
)
from question_bank.parsers.type_detector import RepeatedQuestionNumberError, question_section_type


def map_rich_content_by_number(
    rich_paragraphs: list[dict[str, object]],
    *,
    source_file: str | None = None,
    answer_document: bool = False,
) -> dict[str, dict[str, list[dict[str, object]]]]:
    content: dict[str, dict[str, list[dict[str, object]]]] = {"question": {}, "answer": {}}

    clean_title = ""
    if source_file:
        raw_title = Path(source_file).stem
        clean_title = re.sub(r'_[0-9a-f]{12,64}$', '', raw_title, flags=re.IGNORECASE)
        clean_title = re.sub(r'_\d{8}_\d{6}$', '', clean_title).strip()

    doc_title = document_title_hint([str(item.get("text") or "") for item in rich_paragraphs])
    paragraphs = _restore_word_boundary_material([
        {**paragraph, "source_paragraph": index + 1} for index, paragraph in enumerate(rich_paragraphs)
    ])
    if not answer_document:
        paragraphs = _move_image_only_paragraphs_to_following_question(paragraphs)
    sectioned_paragraphs = _section_rich_paragraphs(
        paragraphs,
        clean_title=clean_title,
        doc_title=doc_title,
        initial_section="answer" if answer_document else "question",
    )
    use_main_markers = {
        "question": has_sequential_main_marker(boundary_text(text) for section, text, _ in sectioned_paragraphs if section == "question"),
        "answer": has_sequential_main_marker(boundary_text(text) for section, text, _ in sectioned_paragraphs if section == "answer"),
    }
    use_paren_markers = {
        "question": not use_main_markers["question"],
        "answer": not use_main_markers["answer"],
    }
    current_numbers: dict[str, str | None] = {"question": None, "answer": None}

    seen_numbers: dict[str, dict[str, str]] = {"question": {}, "answer": {}}
    table_numbers: set[str] = set()
    for section, text, paragraph in sectioned_paragraphs:
        table_answers = answer_table_entries(text)
        if table_answers:
            for number, value, position in table_answers:
                if number in table_numbers:
                    raise RepeatedQuestionNumberError(f"答案表中第 {number} 题出现多次，请核对题号。")
                table_numbers.add(number)
                content["answer"].setdefault(number, []).append({
                    "text": f"{number}. 【答案】{value}",
                    "answer_source": {"kind": "table", "paragraph": paragraph["source_paragraph"], **position},
                })
            continue
        marker = None
        # 子层级自动编号（Word 列表 ilvl>0）的段落不当成题目分界。
        if paragraph.get("numbering_level") in (None, 0):
            marker = MAIN_QUESTION_MARKER.match(boundary_text(text))
            if marker is not None and not main_marker_is_decimal(marker):
                printed = marker.group("number")
                key = question_number_key(printed)
                prior = seen_numbers[section].get(key)
                if prior is not None:
                    tail = marker.string[marker.end():].strip()
                    explicit_answer = section == "answer" and (
                        ANSWER_CONTENT_LABEL.match(tail) or re.fullmatch(r"[A-Da-d]+[。.]?", tail)
                    )
                    if prior != printed or marker.group("ordinal") or marker.group("qprefix") or explicit_answer:
                        raise RepeatedQuestionNumberError(f"第 {prior} 题与 {printed} 重号，请核对原卷编号。")
                    paragraph = {**paragraph, "parse_warnings": [*paragraph.get("parse_warnings", []),
                                 f"第 {printed} 题编号重复，请核对原文题目与答案的边界。"]}
            if marker is not None and not main_marker_starts_block(
                marker,
                int(current_numbers[section]) if current_numbers[section] else None,
            ):
                marker = None
            if marker is None and use_paren_markers[section]:
                marker = PAREN_QUESTION_MARKER.match(boundary_text(text))
        if marker is not None:
            number = marker.group("number")
            last_number = current_numbers[section]
            # 只接受递增编号；倒序/重复的编号段并入当前题，避免污染已有内容。
            if last_number is None or int(number) > int(last_number):
                current_numbers[section] = number
                seen_numbers[section][question_number_key(number)] = number

        current_number = current_numbers[section]
        if current_number:
            key = question_number_key(current_number) if section == "answer" else current_number
            content[section].setdefault(key, []).append(paragraph)

    # Match by numeric value while retaining the printed spelling as the bank key.
    content["answer"] = {
        seen_numbers["question"].get(key, key): paragraphs for key, paragraphs in content["answer"].items()
    }

    for number, paragraphs in content["question"].items():
        stem_blocks: list[dict[str, object]] = []
        inline_blocks: list[dict[str, object]] = []
        in_inline_answer = False
        for paragraph in paragraphs:
            text = str(paragraph.get("text") or "")
            marker = ANSWER_CONTENT_LABEL.search(text)
            if not in_inline_answer and marker is not None:
                in_inline_answer = True
                if marker.start():
                    stem, answer = _split_rich_answer_paragraph(paragraph, marker)
                    stem_blocks.append(stem)
                    inline_blocks.append(answer)
                    continue
            (inline_blocks if in_inline_answer else stem_blocks).append(paragraph)
        if inline_blocks:
            content["question"][number] = stem_blocks
            content["answer"][number] = [
                {**block, "inline_answer": True} for block in inline_blocks
            ] + content["answer"].get(number, [])
    return content


def _split_rich_answer_paragraph(
    paragraph: dict[str, object], marker: re.Match[str],
) -> tuple[dict[str, object], dict[str, object]]:
    """Split one Word paragraph without retaining the opposite role's XML."""
    xml_parts = ["", ""]
    raw_xml = str(paragraph.get("xml") or "")
    if raw_xml:
        try:
            root = parse_xml(raw_xml)
            text_tags = {qn("w:t"), qn("m:t")}
            visible = "".join(node.text or "" for node in root.iter() if node.tag in text_tags)
            boundary = visible.find(marker.group())
            if boundary >= 0:
                for side in range(2):
                    cursor = 0

                    def trim(node) -> bool:
                        nonlocal cursor
                        if node.tag in text_tags:
                            value = node.text or ""
                            cut = max(0, min(len(value), boundary - cursor))
                            cursor += len(value)
                            node.text = value[:cut] if side == 0 else value[cut:]
                            return bool(node.text)
                        if not len(node):
                            # A drawing immediately before the label has the
                            # same text offset; it still belongs to the stem.
                            return (cursor <= boundary) if side == 0 else (cursor > boundary)
                        has_content = False
                        for child in list(node):
                            # Paragraph/run/math properties belong to both fragments.
                            if str(child.tag).split("}")[-1].endswith("Pr"):
                                continue
                            if trim(child):
                                has_content = True
                            else:
                                node.remove(child)
                        return has_content

                    fragment = deepcopy(root)
                    trim(fragment)
                    xml_parts[side] = fragment.xml
        except (XMLSyntaxError, ValueError):
            # Text and image markers remain usable for unsupported source XML.
            pass
    text = str(paragraph.get("text") or "")
    parts = []
    for side, segment in enumerate((text[:marker.start()].rstrip(), text[marker.start():].strip())):
        paths = {m.group("path") for m in IMAGE_MARKER.finditer(segment)}
        parts.append({
            **paragraph,
            "text": segment,
            "xml": xml_parts[side],
            "image_relationships": {
                key: path for key, path in (paragraph.get("image_relationships") or {}).items()
                if path in paths
            },
            "floating_image_paths": [path for path in paragraph.get("floating_image_paths", []) if path in paths],
        })
    if paragraph.get("floating_image_paths"):
        paths = [m["path"] for m in IMAGE_MARKER.finditer(text)]
        indexes = _floating_indexes(paragraph, paths)
        offset = 0
        for part in parts:
            offset += _slice_picture_placements(part, part["text"], offset, indexes)
    return parts[0], parts[1]


def rich_question_positions(paragraphs: list[dict[str, Any]]) -> dict[int, tuple[str, str]]:
    """Use the same parent-question boundaries for splitting and image ownership."""
    sections: list[tuple[int, str, str, dict]] = []
    section = "question"
    for index, paragraph in enumerate(paragraphs):
        text = boundary_text(str(paragraph.get("text") or ""))
        if ANSWER_HEADING.fullmatch(text):
            section = "answer"
            continue
        sections.append((index, section, text, paragraph))
    has_main = {section: has_sequential_main_marker(text for _, s, text, _ in sections if s == section) for section in ("question", "answer")}
    current: dict[str, int] = {}
    positions = {}
    for index, section, text, paragraph in sections:
        if paragraph.get("numbering_level") not in (None, 0):
            continue
        marker = MAIN_QUESTION_MARKER.match(text)
        if marker is not None:
            # 小数外观的行必须正好是下一题号，否则并入当前块。
            if not main_marker_starts_block(marker, current.get(section)):
                continue
        elif not has_main[section]:
            marker = PAREN_QUESTION_MARKER.match(text)
        if marker and int(marker.group("number")) > current.get(section, 0):
            current[section] = int(marker.group("number"))
            positions[index] = (section, str(current[section]))
    return positions


def _floating_indexes(paragraph, markers):
    indexes = paragraph.get("floating_image_indexes")
    if indexes is not None:
        return set(indexes)
    # Older records only store paths. Recover the placements when their XML
    # accounts for the displayed markers in exactly the same order.
    floating = set(paragraph.get("floating_image_paths") or ())
    relationships = paragraph.get("image_relationships") or {}
    if paragraph.get("xml") and relationships:
        root = parse_xml(paragraph["xml"])
        sites = [
            (relationships[rid], _floating_container(node) is not None)
            for node in root.xpath('.//*[local-name()="blip" or local-name()="imagedata"]')
            if (rid := node.get(qn("r:embed")) or node.get(qn("r:id"))) in relationships
        ]
        if [p for p, _ in sites] == markers:
            return {i for i, (_, is_float) in enumerate(sites) if is_float}
    return {i for i, path in enumerate(markers) if path in floating and markers.count(path) == 1}


def _floating_container(node):
    return next((parent for parent in node.iterancestors()
                 if parent.tag == qn("wp:anchor") or (
                     parent.tag.endswith("}shape") and "position:absolute" in parent.get("style", "").replace(" ", "")
                 )), None)


def _slice_picture_placements(paragraph, segment, offset, indexes):
    paths = [m["path"] for m in IMAGE_MARKER.finditer(segment)]
    local = [i for i in range(len(paths)) if offset + i in indexes]
    paragraph["floating_image_indexes"] = local
    paragraph["floating_image_paths"] = list(dict.fromkeys(paths[i] for i in local))
    return len(paths)


def split_word_question_paragraphs(paragraphs):
    """Carry drawing placement through a text-only split of a Word paragraph."""
    sources = [dict(p, _word_index=i) for i, p in enumerate(paragraphs)]
    result = split_inline_main_question_paragraphs(sources)
    offsets = {}
    for part in result:
        i = part.pop("_word_index")
        source = paragraphs[i]
        if part["text"] != source["text"] and source.get("floating_image_paths"):
            paths = [m["path"] for m in IMAGE_MARKER.finditer(source["text"])]
            offset = offsets.get(i, 0)
            offsets[i] = offset + _slice_picture_placements(part, part["text"], offset, _floating_indexes(source, paths))
    return result


def picture_occurrences(paragraph, path):
    """Count visible markers, with XML for snapshots that stored drawings alone."""
    marked = sum(m["path"] == path for m in IMAGE_MARKER.finditer(str(paragraph.get("text") or "")))
    relationships = paragraph.get("image_relationships") or {}
    if marked or path not in relationships.values() or not paragraph.get("xml"):
        return marked
    root = parse_xml(paragraph["xml"])
    return sum(relationships.get(rid) == path for rid in root.xpath(".//@r:embed | .//@r:id"))


def without_picture_paths(paragraph, paths, *, floating_only=False):
    """Remove selected occurrences from both the display text and the Word XML."""
    item = dict(paragraph)
    text = str(item.get("text") or "")
    markers = [m["path"] for m in IMAGE_MARKER.finditer(text)]
    relationships = item.get("image_relationships") or {}
    remove_xml = not floating_only and paths.intersection(relationships.values())
    if not paths.intersection(markers) and not remove_xml:
        return item
    indexes = _floating_indexes(item, markers)
    remove = {i for i, path in enumerate(markers) if path in paths and (not floating_only or i in indexes)}
    if not remove and not remove_xml:
        return item
    positions = iter(range(len(markers)))
    text = IMAGE_MARKER.sub(lambda m: "" if next(positions) in remove else m[0], text)
    item["text"] = "\n".join(line for line in text.splitlines() if line.strip())
    remaining = [i for i in range(len(markers)) if i not in remove]
    used = {markers[i] for i in remaining}
    retained = {rid for rid, path in relationships.items() if path in used}
    if item.get("xml"):
        root = parse_xml(item["xml"])
        for node in root.xpath('.//*[local-name()="blip" or local-name()="imagedata"]'):
            rid = node.get(qn("r:embed")) or node.get(qn("r:id"))
            if relationships.get(rid) not in paths:
                continue
            container = _floating_container(node) if floating_only else next(
                (p for p in node.iterancestors() if p.tag in (qn("w:drawing"), qn("w:pict"))), None)
            if container is not None and container.getparent() is not None:
                parent = container.getparent()
                parent.remove(container)
                if parent.tag in (qn("w:drawing"), qn("w:pict")) and not len(parent):
                    parent.getparent().remove(parent)
        retained = set(root.xpath(".//@r:embed | .//@r:id"))
        item["xml"] = tostring(root, encoding="unicode")
    item["image_relationships"] = {rid: p for rid, p in relationships.items() if p not in paths or rid in retained}
    item["floating_image_indexes"] = [j for j, i in enumerate(remaining) if i in indexes]
    item["floating_image_paths"] = list(dict.fromkeys(markers[i] for i in remaining if i in indexes))
    return item


_ILLUSTRATION_REFERENCE = re.compile(r"如[下右左]?图|[下右左]图|图[①-⑳1-9]|示意图|图所示")
_TABLE_REFERENCE = re.compile(r"如(?:下)?表|[下左右]表|表格|表中|表所示|统计表")
_LEADING_IMAGE_MARKERS = re.compile(r"^(?:\s*\[\[IMAGE:.+?\]\])+")


def _leading_floating_paths(paragraph):
    prefix = _LEADING_IMAGE_MARKERS.match(str(paragraph.get("text") or ""))
    if not prefix:
        return []
    paths = [m["path"] for m in IMAGE_MARKER.finditer(paragraph["text"])]
    prefix_count = sum(1 for _ in IMAGE_MARKER.finditer(prefix[0]))
    return [paths[i] for i in sorted(_floating_indexes(paragraph, paths)) if i < prefix_count]


def _restore_word_boundary_material(paragraphs):
    """Move a preceding asset only when the next stem supplies the missing reference."""
    starts = list(rich_question_positions(paragraphs).items())
    cleaned = list(paragraphs)
    inserts = {}
    for index, ((start, (section, number)), (following, (next_section, next_number))) in enumerate(
        zip(starts, starts[1:])
    ):
        if section != next_section or int(next_number) != int(number) + 1:
            continue
        end = starts[index + 2][0] if index + 2 < len(starts) else len(paragraphs)
        current = paragraphs[start:following]
        next_blocks = paragraphs[following:end]
        next_stem = boundary_text(str(next_blocks[0].get("text") or ""))
        current_text = "\n".join(boundary_text(str(p.get("text") or "")) for p in current
                                 if not str(p.get("text") or "").lstrip().startswith("<table"))
        if _ILLUSTRATION_REFERENCE.search(next_stem) and not _ILLUSTRATION_REFERENCE.search(current_text):
            candidates = [(start + offset, path) for offset, item in enumerate(current)
                          for path in _leading_floating_paths(item)]
            if len(candidates) == 1 and not any(IMAGE_MARKER.search(str(p.get("text") or "")) for p in next_blocks):
                source_index, path = candidates[0]
                source = cleaned[source_index]
                paths = [m["path"] for m in IMAGE_MARKER.finditer(source["text"])]
                same_float_count = sum(paths[i] == path for i in _floating_indexes(source, paths))
                if same_float_count == 1:
                    cleaned[source_index] = without_picture_paths(source, {path}, floating_only=True)
                    inserts.setdefault(following, []).append({
                        "text": f"[[IMAGE:{path}]]", "images_in_text_order": True,
                        "placement_note": f"配图挂在第 {number} 题段落上，已按第 {next_number} 题的图示引用归入本题。",
                    })
        table = str(current[-1].get("text") or "").lstrip()
        if (table.startswith("<table") and not answer_table_entries(table)
                and _TABLE_REFERENCE.search(next_stem) and not _TABLE_REFERENCE.search(current_text)
                and not any(str(p.get("text") or "").lstrip().startswith("<table") for p in next_blocks)):
            cleaned[following - 1] = None
            inserts.setdefault(following, []).append({
                **current[-1], "placement_note": f"表格位于第 {number} 题之后，已按第 {next_number} 题的表格引用归入本题。",
            })
    normalized = []
    for index, item in enumerate(cleaned):
        if item is not None and str(item.get("text") or "").strip():
            normalized.append(item)
        normalized.extend(inserts.get(index, ()))
    return normalized


def partition_ambiguous_floating_images(
    rich_paragraphs: list[dict[str, object]],
    *, only_paths: set[str] | None = None,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """Separate uncertain floating pictures without discarding mixed paragraph text.

    Word anchors describe drawing placement, not semantic ownership.  When such
    Review boundary drawings and text-anchored drawings whose owner has no
    figure reference while the next question requires one. Inline option
    pictures remain attached to their original options.
    """
    rich_paragraphs = _restore_word_boundary_material(rich_paragraphs)
    normalized: list[dict[str, object]] = []
    candidates: list[dict[str, object]] = []
    section = "question"
    current_number: str | None = None
    positions = rich_question_positions(rich_paragraphs)

    for index, paragraph in enumerate(rich_paragraphs):
        placed_candidate = paragraph.get("word_layout_candidates")
        if placed_candidate and (only_paths is None or placed_candidate["path"] in only_paths):
            candidates.append(placed_candidate)
            continue
        text = str(paragraph.get("text") or "").strip()
        if question_section_type(boundary_text(text)) is not None and IMAGE_MARKER.search(text):
            # Word often anchors the preceding diagram to the next section
            # heading. Remove the heading text, then review the image between
            # its real neighbouring questions instead of deleting the drawing.
            text = "\n".join(match.group(0) for match in IMAGE_MARKER.finditer(text))
            paragraph = {**paragraph, "text": text}
        if ANSWER_HEADING.search(text):
            section = "answer"
            current_number = None
            normalized.append(paragraph)
            continue
        if index in positions:
            section, current_number = positions[index]

        next_number: str | None = None
        floating = set(paragraph.get('floating_image_paths') or [])
        if not floating and '<wp:anchor' in str(paragraph.get('xml') or ''):
            root = parse_xml(paragraph['xml'])
            relationships = paragraph.get('image_relationships') or {}
            floating = {relationships.get(node.get(qn('r:embed')))
                        for node in root.xpath('.//wp:anchor//a:blip')}
            floating.discard(None)
        marked = {match.group('path').strip() for match in IMAGE_MARKER.finditer(text)}
        paths = floating & marked
        if current_number and paths:
            following_texts = []
            next_index = None
            for following_index, following in enumerate(rich_paragraphs[index + 1 :], start=index + 1):
                following_text = str(following.get("text") or "").strip()
                if ANSWER_HEADING.search(following_text):
                    break
                if following_index in positions:
                    next_section, next_number = positions[following_index]
                    if next_section != section:
                        next_number = None
                    next_index = following_index
                    break
                if question_section_type(boundary_text(following_text)) is None:
                    following_texts.append(boundary_text(following_text))
            boundary_picture = not any(following_texts)
            figure_reference = re.compile(r'如图|[下右左]图|图[象像形①-⑳1-9]|示意图|所示')
            owner_start = max((at for at in positions if at <= index), default=0)
            owner_text = '\n'.join(boundary_text(str(p.get('text') or ''))
                                  for p in rich_paragraphs[owner_start:next_index or index + 1])
            next_end = next((at for at in positions if next_index is not None and at > next_index), len(rich_paragraphs))
            next_text = '\n'.join(boundary_text(str(p.get('text') or ''))
                                 for p in rich_paragraphs[next_index:next_end]) if next_index is not None else ''
            owner_reference = bool(figure_reference.search(owner_text))
            next_reference = bool(figure_reference.search(next_text))
            if (next_index is not None and index in positions and paths == set(_leading_floating_paths(paragraph))
                    and owner_reference and next_reference and _leading_floating_paths(rich_paragraphs[next_index])):
                # Both numbered stems lead with their own floating figure.
                normalized.append(paragraph)
                continue
            mismatched_reference = not owner_reference and next_reference
            boundary_review = boundary_picture and (_is_floating_image_only_paragraph(paragraph)
                                                    or not owner_reference or next_reference)
            if next_number and next_number != current_number and (boundary_review or mismatched_reference):
                if only_paths is not None:
                    paths &= only_paths
                marker_paths = [m["path"] for m in IMAGE_MARKER.finditer(text)]
                for i in sorted(_floating_indexes(paragraph, marker_paths)):
                    path = marker_paths[i]
                    if path not in paths:
                        continue
                    candidates.append(
                        {
                            "path": path,
                            "previous_question_id": f"Q{current_number}",
                            "next_question_id": f"Q{next_number}",
                            "source_section": section,
                        }
                    )
                remainder = without_picture_paths(paragraph, paths, floating_only=True)
                if remainder["text"]:
                    normalized.append(remainder)
                continue
        normalized.append(paragraph)
    return normalized, candidates


def warn_ambiguous_floating_images(paragraphs):
    """Use the existing per-question review lane for both Word import routes."""
    prefix = '浮动配图归属待核对：'
    paragraphs = [dict(p, parse_warnings=[str(w) for w in p.get('parse_warnings', [])
                  if not str(w).startswith(prefix)]) for p in paragraphs]
    _, candidates = partition_ambiguous_floating_images(paragraphs)
    positions = rich_question_positions(paragraphs)
    for item in candidates:
        previous, following = item['previous_question_id'], item['next_question_id']
        if item.get("shared_in_source"):
            warning = f"{prefix}原卷注明 {previous} 与 {following} 共用配图，请点选归属。"
        else:
            warning = f'{prefix}{previous} 与 {following} 之间的图片挂靠段落不能确定实际归属。'
        for at, (section, number) in positions.items():
            if section == item['source_section'] and f'Q{number}' in {previous, following}:
                if warning not in paragraphs[at]['parse_warnings']:
                    paragraphs[at]['parse_warnings'].append(warning)
    return paragraphs


def _move_image_only_paragraphs_to_following_question(
    rich_paragraphs: list[dict[str, object]],
) -> list[dict[str, object]]:
    normalized: list[dict[str, object]] = []
    pending_images: list[dict[str, object]] = []
    seen_question = False
    previous_number: int | None = None
    for paragraph in rich_paragraphs:
        text = str(paragraph.get("text") or "").strip()
        marker = MAIN_QUESTION_MARKER.match(text)
        if marker is not None:
            number = int(marker.group("number"))
            # 本函数跨过题区与答案区（编号会重起）：非小数外观一律按原规则
            # 计为标记；小数外观的行须是 1 或正好接上一编号，否则视为正文。
            if not main_marker_is_decimal(marker) or number == 1 or number == (previous_number or 0) + 1:
                previous_number = number
            else:
                marker = PAREN_QUESTION_MARKER.match(text)
        else:
            marker = PAREN_QUESTION_MARKER.match(text)
        if marker is not None:
            seen_question = True
        if marker is not None and pending_images:
            normalized.append(paragraph)
            normalized.extend(pending_images)
            pending_images = []
            continue
        if _is_floating_image_only_paragraph(paragraph) and not seen_question:
            pending_images.append(paragraph)
            continue
        if pending_images:
            normalized.extend(pending_images)
            pending_images = []
        normalized.append(paragraph)
    normalized.extend(pending_images)
    return normalized


def _section_rich_paragraphs(
    rich_paragraphs: list[dict[str, object]],
    *,
    clean_title: str = "",
    doc_title: str | None = None,
    initial_section: str = "question",
) -> list[tuple[str, str, dict[str, object]]]:
    sectioned: list[tuple[str, str, dict[str, object]]] = []
    section = initial_section

    for paragraph in rich_paragraphs:
        text = str(paragraph.get("text") or "").strip()
        if not text:
            continue
        # A single Word paragraph can hold several lines joined by manual
        # breaks; a bare heading line inside it still marks the answer
        # boundary. Content the rich mapper cannot split is left for the
        # plain-text fallback (question_map stays empty -> callers reparse).
        if ANSWER_HEADING.search(boundary_text(text)):
            section = "answer"
            continue
        if question_section_type(boundary_text(text)) is not None:
            image_text = "\n".join(match.group(0) for match in IMAGE_MARKER.finditer(text))
            if not image_text:
                continue
            # A drawing can be anchored to the next section title. Keep it in
            # the automatic import path too; reviewed imports use the teacher's binding.
            paragraph = {**paragraph, "text": image_text, "xml": ""}
            text = image_text
        if is_rich_noise_paragraph(text, clean_title=clean_title, doc_title=doc_title):
            continue
        sectioned.append((section, text, paragraph))
    return sectioned


def _is_image_marker_only(text: str) -> bool:
    stripped = str(text or "").strip()
    if not stripped:
        return False
    return not IMAGE_MARKER.sub("", stripped).strip() and bool(IMAGE_MARKER.search(stripped))


def _is_floating_image_only_paragraph(paragraph: dict[str, object]) -> bool:
    text = str(paragraph.get("text") or "").strip()
    xml = str(paragraph.get("xml") or "")
    return _is_image_marker_only(text) and (bool(paragraph.get("floating_image_paths")) or "<wp:anchor" in xml)
