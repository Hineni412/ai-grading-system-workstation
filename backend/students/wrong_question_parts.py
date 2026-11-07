"""Print-only slices preserving frozen Word formulas, labels and dependencies."""
from __future__ import annotations

import re
import html
import math
from copy import deepcopy
from dataclasses import replace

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


def independent_calculation(question):
    """Only an explicit calculation instruction makes sibling tasks separable."""
    text = strip_question_source_score(str(question.get('question_text') or ''),
        question_number=str(question.get('question_number') or ''))
    heading = re.split(r'[（(][1-9]\d?[）)]|[\r\n]', text, maxsplit=1)[0].strip()
    if not re.fullmatch(r'(?:计算(?:下列各[题式])?|化简(?:下列各式)?|解(?:下列)?(?:方程(?:组)?|不等式(?:组)?))[：:\s]*', heading):
        return False
    body = html.unescape(re.sub(r'<[^>]*>', '', text[text.find(heading) + len(heading):]))
    body = re.sub(r'解(?:方程组?|不等式组?)|计算|化简', '', body)
    if re.search(r'[\u3400-\u9fff]', body):
        return False
    # Mixed unknowns can encode an unstated dependency on an earlier result.
    return len(set(re.findall(r'[A-Za-z]', body))) <= 1 if heading.startswith('解') else '=' not in body and '＝' not in body


def practice_task_key(question):
    """Identify explicit elementary tasks; unfamiliar conditions stay distinct."""
    value = strip_question_source_score(str(question.get('question_text') or ''),
        question_number=str(question.get('question_number') or ''))
    value = re.sub(r'<sup>(.*?)</sup>', r'^(\1)', value)
    value = html.unescape(re.sub(r'<[^>]*>|\[\[IMAGE:[^\]]+\]\]', '', value))
    if question.get('prompt_has_images') or '[[IMAGE:' in str(question.get('question_text') or ''):
        return None
    stem = re.split(r'(?:^|[\n\t]|\s{2,})[A-DＡ-Ｄ][．.、]', value, maxsplit=1)[0]
    stem = re.sub(r'\s+', '', stem).replace('﹣', '-').replace('−', '-')
    root = re.fullmatch(r'(\d+)的平方根(?:是|为)?[（()）_．。]*', stem)
    if root:
        number = int(root[1])
        if number > 0 and math.isqrt(number) ** 2 == number:
            return ('positive-square-roots',)
    axes = set(re.findall(r'关于([xyXY])轴对称', stem))
    if (len(axes) == 1 and len(re.findall(r'关于[xyXY]轴对称', stem)) == 1
            and not re.search(r'平移|旋转|距离|面积|象限|乘积|之和|原点|同时|且|\^', stem)
            and re.search(r'坐标.*(?:为|是)|[a-z][，,、][a-z].*(?:分别|为|是)', stem)):
        coordinates = re.findall(r'[（(]([^（()）]*?)[，,]([^（()）]*?)[）)]', stem)
        atoms = [atom for coordinate in coordinates for atom in coordinate]
        if (1 <= len(coordinates) <= 2 and sum(bool(re.fullmatch(r'[+\-]?\d+(?:\.\d+)?', atom)) for atom in atoms) >= 2
                and all(re.fullmatch(r'[+\-]?\d+(?:\.\d+)?|[A-Za-z]', atom) for atom in atoms)):
            axis = next(iter(axes)).lower()
            on_axis = any(coordinate[1 if axis == 'x' else 0] == '0' for coordinate in coordinates)
            return ('axis-reflection-coordinates', axis, on_axis)
    if (re.search(r'各组|四组|组测量', stem) and '数据' in stem and '直角三角形' in stem
            and not re.search(r'∠|角度|面积|周长|求|勾股数|正整数|所有|多少|几组|的组数|的个数|有[（(]', stem)):
        return ('right-triangle-three-sides', bool(re.search(r'不能|不可|不是', stem)))
    if independent_calculation(question):
        instruction, _, expression = value.partition('\n')
        if not expression:
            match = _PART.search(value)
            if match:
                instruction, expression = value[:match.start()], value[match.start():]
        expression = re.sub(r'\s+', '', _PART.sub('', expression.strip())).replace('﹣', '-').replace('−', '-')
        if expression and not re.search(r'[\u3400-\u9fff]', expression):
            # Preserve constants and names: numeric substitutions can change
            # conjugate factors, like radicals, or the required method.
            return ('calculation', re.sub(r'[：:\s]', '', instruction), expression)
    return None


def select_question_parts(question, metadata, selected_parts, labels):
    """Slice only known printed boundaries; retain explicit prerequisite tasks."""
    rich = metadata.rich_content or {}
    if not labels or not selected_parts or not set(selected_parts).issubset(labels):
        return question, metadata, False
    if len(labels) > 1 and not independent_calculation(question):
        return dict(question, _preserve_subquestion_numbers=True,
            _selected_part_count=len(selected_parts), _retained_context=True,
            _reference_part_ids=sorted(set(labels) - set(selected_parts))), metadata, False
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
