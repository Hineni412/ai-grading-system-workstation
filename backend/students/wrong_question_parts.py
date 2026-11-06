"""Print-only slices preserving frozen Word formulas, labels and dependencies."""
from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml import etree

from question_bank.document_pipeline.legacy_exports import PublishedMathMetadata
from question_bank.services.rich_content_service import (
    strip_leading_question_number, strip_question_source_score,
    strip_question_source_score_blocks,
)

_PART = re.compile(r'^\s*[（(]([1-9]\d?)[）)]')
_MARKERS = re.compile(r'([（(][1-9]\d?[）)]|[①-⑳])')


def _text(element) -> str:
    return ''.join(node.text or '' for node in element.iter(qn('w:t'), qn('m:t')))


def _units(blocks):
    """Split headings in Word and OMML runs without flattening the formulas."""
    result = []
    for block in blocks:
        if not block.get('xml'):
            pieces = _MARKERS.split(str(block.get('text') or ''))
            current = ''
            for piece in pieces:
                if _MARKERS.fullmatch(piece) and _boundary(current):
                    if current.strip():
                        result.append(dict(block, text=current))
                    current = ''
                current += piece
            if current.strip():
                result.append(dict(block, text=current))
            continue
        source = parse_xml(block['xml'])
        if source.tag != qn('w:p'):
            result.append(block)
            continue
        paragraph = deepcopy(source)
        for child in list(paragraph):
            if child.tag != qn('w:pPr'):
                paragraph.remove(child)
        math = None

        def flush_math():
            nonlocal math
            if math is not None and len(math):
                paragraph.append(math)
            math = None

        def emit():
            flush_math()
            if _text(paragraph).strip() or paragraph.xpath('.//w:drawing | .//w:pict'):
                result.append(dict(block, text=_text(paragraph), xml=etree.tostring(paragraph, encoding='unicode')))
            for child in list(paragraph):
                if child.tag != qn('w:pPr'):
                    paragraph.remove(child)
        # Some old sidecars kept the subquestion label in text but lost it in
        # the first formula. Restore only that explicit, original label.
        label = _PART.match(str(block.get('text') or ''))
        if label and source.xpath('.//m:oMath') and not _PART.match(_text(source)):
            run = parse_xml('<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:t/></w:r>')
            run[0].text = label[0]
            paragraph.append(run)

        def text_run(run, value, *, mathematical=False):
            nonlocal math
            for piece in _MARKERS.split(value):
                if not piece:
                    continue
                before = _text(paragraph) + (_text(math) if math is not None else '')
                if _MARKERS.fullmatch(piece) and _boundary(before):
                    emit()
                clone = deepcopy(run)
                for item in list(clone):
                    if item.tag not in {qn('w:rPr'), qn('m:rPr')}:
                        clone.remove(item)
                text = etree.Element(qn('m:t' if mathematical else 'w:t'))
                text.set(qn('xml:space'), 'preserve')
                text.text = piece
                clone.append(text)
                if mathematical:
                    if math is None:
                        math = etree.Element(qn('m:oMath'), nsmap=source.nsmap)
                    math.append(clone)
                else:
                    flush_math()
                    paragraph.append(clone)

        for child in source:
            if child.tag == qn('w:pPr'):
                continue
            if child.tag == qn('m:oMath'):
                pending = []
                def flush_runs():
                    if pending:
                        text_run(pending[0], ''.join(_text(run) for run in pending), mathematical=True)
                        pending.clear()
                for item in child:
                    if item.tag == qn('m:r'):
                        pending.append(item)
                    else:
                        flush_runs()
                        if math is None:
                            math = etree.Element(qn('m:oMath'), nsmap=source.nsmap)
                        math.append(deepcopy(item))
                flush_runs()
                flush_math()
                continue
            if child.tag != qn('w:r'):
                if next(child.iter(qn('w:br')), None) is not None:
                    return None
                paragraph.append(deepcopy(child))
                continue
            if child.find(qn('w:br')) is not None:
                for item in child:
                    if item.tag == qn('w:br'):
                        emit()
                    elif item.tag == qn('w:t'):
                        text_run(child, item.text or '')
                    elif item.tag not in {qn('w:rPr')}:
                        run = deepcopy(child)
                        for sibling in list(run):
                            if sibling.tag != qn('w:rPr'):
                                run.remove(sibling)
                        run.append(deepcopy(item))
                        flush_math()
                        paragraph.append(run)
            elif child.find(qn('w:t')) is not None and not child.xpath('.//w:drawing | .//w:pict'):
                text_run(child, _text(child))
            else:
                flush_math()
                paragraph.append(deepcopy(child))
        emit()
    return result


def _boundary(text):
    return not text.strip() or bool(re.search(r'(?:[；;：:\r\n]\s*|\s{2,})$', text))


def _label_path(label):
    label = re.sub(r'\s+', '', str(label or ''))
    match = re.match(r'([^（(①-⑳]*)(?:[（(](\d+)[）)])?([①-⑳])?', label)
    stage, major, minor = match.groups()
    if stage in {'第', '原题第'}:
        stage = ''
    return stage, major or '', minor or ''


def _layout(blocks, labels, *, shared_media=False):
    units = _units(blocks)
    if units is None:
        return None
    paths = {pid: _label_path(label) for pid, label in labels.items()}
    stages = {p[0] for p in paths.values() if p[0]}
    stage = next(iter(stages)) if len(stages) == 1 else ''
    major = ''
    active = None
    result, found = [], set()
    media = [b for b in units if '[[IMAGE:' in str(b.get('text') or '')
             or b.get('xml') and parse_xml(b['xml']).xpath('.//w:drawing | .//w:pict')]
    for block in units:
        text = str(block.get('text') or '').strip()
        cleaned = re.sub(r'^(?:\d+[.．、]\s*)?【(?:答案|分析|解答|详解|解析|点睛)】(?:解[：:]?)?', '', text).strip()
        if cleaned != text:
            active = None
            major = ''
        for candidate in stages:
            prefix = re.match(rf'^(?:【{re.escape(candidate)}】|{re.escape(candidate)}[：:]?)', cleaned)
            if prefix:
                stage = candidate
                major = ''
                active = (stage, '', '')
                cleaned = cleaned[prefix.end():].strip()
                if (stage, '', '') in paths.values():
                    active = next(pid for pid, path in paths.items() if path == (stage, '', ''))
                break
        head = _PART.match(cleaned)
        minor = ''
        if head:
            major = head[1]
            cleaned = cleaned[head.end():].lstrip()
            active = (stage, major, '')
        if cleaned and '①' <= cleaned[0] <= '⑳':
            minor = cleaned[0]
            active = (stage, major, minor)
        if head or minor or isinstance(active, tuple):
            matches = [pid for pid, path in paths.items() if path == active]
            if len(matches) == 1:
                active = matches[0]
        if isinstance(active, str):
            found.add(active)
        result.append((active, block))
    figure_owners = {owner for owner, block in result if owner is not None
                     and re.search(r'如图|图[1-9①-⑳]', str(block.get('text') or ''))}
    if shared_media and len(media) == 1 and len(figure_owners) > 1:
        result = [(None if block in media and not re.sub(r'\[\[IMAGE:[^\]]+\]\]', '',
                   str(block.get('text') or '')).strip() else owner, block) for owner, block in result]
    return (result, paths) if found == set(labels) else None


def _keep(layout, selected):
    groups, paths = layout
    return [block for owner, block in groups if owner is None or owner in selected
            or isinstance(owner, tuple) and any(all(not v or v == paths[pid][i] for i, v in enumerate(owner)) for pid in selected)]


def select_question_parts(question, metadata, selected_parts, labels):
    """Slice only known printed boundaries; retain explicit prerequisite tasks."""
    rich = metadata.rich_content or {}
    if not labels or not selected_parts or not set(selected_parts).issubset(labels):
        return question, metadata, False
    try:
        prompt = strip_leading_question_number(strip_question_source_score_blocks(
            list(rich.get('question_blocks') or [{'text': question.get('question_text') or ''}]),
            question_number=str(question.get('question_number') or '')), str(question.get('question_number') or ''))
        answer = list(rich.get('answer_blocks') or [{'text': question.get('answer_text') or '暂无答案'}])
        prompt_layout, answer_layout = _layout(prompt, labels, shared_media=True), _layout(answer, labels)
    except (ValueError, TypeError, etree.XMLSyntaxError):
        return question, metadata, False
    if prompt_layout is None or answer_layout is None:
        return question, metadata, False
    chosen = set(selected_parts)
    while True:
        before = set(chosen)
        for owner, block in prompt_layout[0]:
            if owner in chosen:
                for number in re.findall(r'(?:在|利用|根据|由|结合|第)\s*[（(](\d+)[）)]', str(block.get('text') or '')):
                    chosen.update(pid for pid, path in prompt_layout[1].items() if path[1] == number)
        if chosen == before:
            break
    selected, solutions = _keep(prompt_layout, chosen), _keep(answer_layout, chosen)
    text_prompt = _layout([{'text': strip_question_source_score(str(question.get('question_text') or ''),
        question_number=str(question.get('question_number') or ''))}], labels)
    text_answer = _layout([{'text': str(question.get('answer_text') or '')}], labels)
    def plain(blocks):
        return '\n'.join(str(block.get('text') or '') for block in blocks)
    images = list(dict.fromkeys(value for block in selected for value in (
        *(block.get('image_relationships') or {}).values(),
        *re.findall(r'\[\[IMAGE:([^\]|]+)', str(block.get('text') or '')))))
    prepared = dict(question, _preserve_subquestion_numbers=True,
        _selected_part_count=len(selected_parts), _reference_part_ids=sorted(chosen - set(selected_parts)),
        question_text=plain(_keep(text_prompt, chosen) if text_prompt else selected),
        answer_text=plain(_keep(text_answer, chosen) if text_answer else solutions), image_paths=images)
    content = dict(rich, question_blocks=selected, answer_blocks=solutions)
    return prepared, replace(metadata, rich_content=content), chosen != set(labels)


def select_calculation_parts(question: dict, metadata: PublishedMathMetadata, wrong_parts: set[int]):
    """Compatibility entry point for original calculation-only callers."""
    units = _units([{'text': str(question.get('question_text') or '')}])
    numbers = [int(match[1]) for block in units for match in [_PART.match(block.get('text', ''))] if match]
    labels = {f'part-{number}': f'（{number}）' for number in numbers}
    return select_question_parts(question, metadata, {f'part-{number}' for number in wrong_parts}, labels)


def normalize_print_content(question, metadata, *, data_root):
    """Normalize only the export copy; the bank's original sidecar stays intact."""
    from question_bank.services.rich_content_service import strip_answer_question_echo

    rich = metadata.rich_content or {}
    original = list(rich.get('question_blocks') or [])
    answers = strip_answer_question_echo(original, list(rich.get('answer_blocks') or []), data_root=data_root)
    prompt = strip_leading_question_number(strip_question_source_score_blocks(
        original, question_number=str(question.get('question_number') or '')), str(question.get('question_number') or ''))
    try:
        units = _units(prompt)
    except (ValueError, TypeError, etree.XMLSyntaxError):
        units = None
    if units is not None:
        # Original writing areas may contain a second, otherwise empty (1)/(2).
        # Keep only labels that introduce actual text, formulas or a figure.
        units = [block for block in units if not (
            _PART.fullmatch(str(block.get('text') or '').strip())
            and not (block.get('xml') and parse_xml(block['xml']).xpath('.//m:oMath | .//w:drawing | .//w:pict')))]
    return dict(question, question_text=strip_question_source_score(str(question.get('question_text') or ''),
        question_number=str(question.get('question_number') or ''))), replace(metadata,
            rich_content=dict(rich, question_blocks=units if units is not None else prompt, answer_blocks=answers))


def repair_floating_pictures(questions, metadata, *, db_path, data_root):
    """Relocate a provable adjacent floating figure in the export copy only.

    Restrict correction to a scalar roots question, an anchored figure, and a
    following figure-dependent question without a figure. No file is rewritten.
    """
    import json
    import sqlite3
    from question_bank.document_pipeline.legacy_exports import published_math_metadata

    hint = re.compile(r'如图|[下右左]图|图[象像形①②1-9]|坐标系|示意图|所示')
    def scalar_roots(question):
        text = strip_question_source_score(str(question.get('question_text') or ''),
                                          question_number=str(question.get('question_number') or ''))
        text = re.sub(r'^\s*\d+[.．、]\s*', '', text).split('\n', 1)[0]
        return bool(re.match(r'^[0-9\s√³+\-−/()（）.]+的(?:平方根|立方根)(?:是|为)', text))
    peers = dict(questions)
    extra_meta = dict(metadata)
    with sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True) as connection:
        connection.row_factory = sqlite3.Row
        for question in list(questions.values()):
            number = str(question.get('question_number') or '')
            if not number.isdigit():
                continue
            text = str(question.get('question_text') or '')
            if not (hint.search(text) or re.search(r'平方根|立方根', text)):
                continue
            for neighbor in [int(number)-1, int(number)+1]:
                row = connection.execute('SELECT * FROM questions WHERE paper_id=? AND question_number=? AND is_deleted=0 LIMIT 1',
                    (question.get('paper_id'), str(neighbor))).fetchone()
                if row and int(row['id']) not in peers:
                    peer = dict(row)
                    peer['image_paths'] = json.loads(peer.get('image_paths') or '[]')
                    peers[peer['id']] = peer
                    extra_meta[peer['id']] = published_math_metadata(peer['id'], data_root=data_root,
                        question_text=peer['question_text'], answer_text=peer.get('answer_text') or '')
    by_number = {(q.get('paper_id'), str(q.get('question_number'))): q for q in peers.values()}
    for qid, question in peers.items():
        text = str(question.get('question_text') or '')
        if hint.search(text) or not scalar_roots(question):
            continue
        rich = extra_meta[qid].rich_content or {}
        floats = []
        for block in rich.get('question_blocks', []):
            if not block.get('xml'):
                continue
            root = parse_xml(block['xml'])
            for drawing in root.xpath('.//w:drawing'):
                if not any(node.tag.endswith('}anchor') for node in drawing):
                    continue
                ids = [node.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed')
                       for node in drawing.iter() if node.tag.endswith('}blip')]
                relationships = {rid: block.get('image_relationships', {})[rid] for rid in ids if rid in block.get('image_relationships', {})}
                if relationships:
                    floats.append((drawing, relationships))
        if not floats:
            continue
        paths = {value for _, relationships in floats for value in relationships.values()}
        resolved_paths = {Path(value).resolve() for value in paths}
        def clean(block):
            item = dict(block)
            for path in paths:
                item['text'] = str(item.get('text') or '').replace('[[IMAGE:' + path + ']]', '')
            if item.get('xml'):
                root = parse_xml(item['xml'])
                for drawing in list(root.xpath('.//w:drawing')):
                    ids = [node.get('{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed')
                           for node in drawing.iter() if node.tag.endswith('}blip')]
                    if any(block.get('image_relationships', {}).get(rid) in paths for rid in ids):
                        drawing.getparent().remove(drawing)
                item['xml'] = etree.tostring(root, encoding='unicode')
            item['image_relationships'] = {rid: p for rid, p in item.get('image_relationships', {}).items() if p not in paths}
            return item
        if qid in questions:
            questions[qid] = dict(question, image_paths=[p for p in question.get('image_paths', []) if Path(p).resolve() not in resolved_paths])
            metadata[qid] = replace(extra_meta[qid], rich_content=dict(rich, question_blocks=[clean(b) for b in rich.get('question_blocks', [])]))
        number = str(question.get('question_number') or '')
        following = by_number.get((question.get('paper_id'), str(int(number)+1))) if number.isdigit() else None
        if following is None or following['id'] not in questions or not hint.search(str(following.get('question_text') or '')):
            continue
        fid = following['id']
        target = metadata[fid].rich_content or {}
        if any(b.get('image_relationships') or '[[IMAGE:' in str(b.get('text') or '') for b in target.get('question_blocks', [])):
            continue
        blocks = list(target.get('question_blocks', []))
        for drawing, relationships in floats:
            paragraph = parse_xml('<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:r/></w:p>')
            paragraph[0].append(deepcopy(drawing))
            blocks.append(dict(text='', xml=etree.tostring(paragraph, encoding='unicode'), image_relationships=relationships))
        metadata[fid] = replace(metadata[fid], rich_content=dict(target, question_blocks=blocks))
