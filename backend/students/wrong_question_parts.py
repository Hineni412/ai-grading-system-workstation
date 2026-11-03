"""Conservative print-only slices of independent calculation subquestions."""
from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import replace

from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml import etree

from question_bank.document_pipeline.legacy_exports import PublishedMathMetadata
from question_bank.services.rich_content_service import strip_question_source_score, strip_question_source_score_blocks

_PART = re.compile(r'^\s*[（(]([1-9]\d?)[）)]')
_PART_INLINE = re.compile(r'([（(][1-9]\d?[）)])')
_COMMAND = re.compile(r'^(?:计算(?:下列各式)?|求值|化简(?:下列各式)?|解(?:下列)?方程|解不等式)[\s：:。；;]*$')
_DEPENDENT = re.compile(r'如[图表]|上述|由此|[（(]\d+[）)](?:的|中)|(?:由|利用|根据)[（(][一二三四五六\d]+[）)]|(?:上|前|第)[（(]?[一二三四五六\d]+[）)]?问|(?:利用|根据).*(?:结果|结论)|证明|探究')


def _text(element) -> str:
    return ''.join(node.text or '' for node in element.iter(qn('w:t'), qn('m:t')))


def _units(blocks):
    """Split explicit Word line breaks while keeping runs, formulas and images."""
    result = []
    for block in blocks:
        if not block.get('xml'):
            text = re.sub(r'(?<!^)(?=[（(][1-9]\d?[）)])', '\n', str(block.get('text') or ''))
            for line in text.splitlines():
                result.append(dict(block, text=line))
            continue
        source = parse_xml(block['xml'])
        if source.tag != qn('w:p'):
            return None
        paragraph = deepcopy(source)
        for child in list(paragraph):
            if child.tag != qn('w:pPr'):
                paragraph.remove(child)
        def emit():
            result.append(dict(block, text=_text(paragraph), xml=etree.tostring(paragraph, encoding='unicode')))
            for child in list(paragraph):
                if child.tag != qn('w:pPr'):
                    paragraph.remove(child)
        for child in source:
            if child.tag == qn('w:pPr'):
                continue
            if child.tag != qn('w:r'):
                if next(child.iter(qn('w:br')), None) is not None:
                    return None
                paragraph.append(deepcopy(child))
                continue
            run = deepcopy(child)
            for item in list(run):
                if item.tag != qn('w:rPr'):
                    run.remove(item)
            for item in child:
                if item.tag == qn('w:rPr'):
                    continue
                if item.tag == qn('w:br'):
                    paragraph.append(deepcopy(run))
                    emit()
                    for old in list(run):
                        if old.tag != qn('w:rPr'):
                            run.remove(old)
                elif item.tag == qn('w:t'):
                    for fragment in _PART_INLINE.split(item.text or ''):
                        if not fragment:
                            continue
                        if _PART.fullmatch(fragment) and (_text(paragraph).strip() or _text(run).strip()):
                            paragraph.append(deepcopy(run))
                            emit()
                            for old in list(run):
                                if old.tag != qn('w:rPr'):
                                    run.remove(old)
                        text = deepcopy(item)
                        text.text = fragment
                        run.append(text)
                else:
                    run.append(deepcopy(item))
            paragraph.append(run)
        emit()
    return result


def _partition(blocks):
    units = _units(blocks)
    if units is None:
        return None
    common, parts = [], {}
    active = common
    for block in units:
        match = _PART.match(str(block.get('text') or ''))
        if match:
            number = int(match[1])
            if number in parts:
                return None
            active = parts.setdefault(number, [])
        active.append(block)
    if len(parts) < 2 or list(parts) != list(range(1, len(parts) + 1)):
        return None
    return common, parts


def select_calculation_parts(question: dict, metadata: PublishedMathMetadata, wrong_parts: set[int]):
    """Return a complete slice, or retain the original when boundaries are unclear."""
    kind = str(question.get('question_type') or '')
    calculation = '计算' in kind or any(tag.get('tag_type') == 'special_type' and tag.get('tag_value') == '计算'
                                        for tag in question.get('tags', []))
    if not wrong_parts:
        return question, metadata, False
    rich = metadata.rich_content or {}
    question_blocks = strip_question_source_score_blocks(list(rich.get('question_blocks') or []),
        question_number=str(question.get('question_number') or ''))
    answer_blocks = list(rich.get('answer_blocks') or [])
    if not question_blocks and not answer_blocks:
        question_blocks = [{'text': str(question.get('question_text') or '')}]
        answer_blocks = [{'text': str(question.get('answer_text') or '')}]
    try:
        prompt, answer = _partition(question_blocks), _partition(answer_blocks)
    except (ValueError, TypeError, etree.XMLSyntaxError):
        return question, metadata, False
    if prompt is None or answer is None:
        return question, metadata, False
    common, parts = prompt
    if not wrong_parts < set(parts) or set(answer[1]) != set(parts):
        return question, metadata, False
    instruction = ''.join(str(block.get('text') or '').strip() for block in common)
    if not calculation and not _COMMAND.fullmatch(instruction):
        return question, metadata, False
    if instruction and not _COMMAND.fullmatch(instruction):
        return question, metadata, False
    if any(_DEPENDENT.search(str(block.get('text') or '')) for group in parts.values() for block in group):
        return question, metadata, False
    if ''.join(str(block.get('text') or '').strip() for block in answer[0]).strip('解答案：:。 '):
        return question, metadata, False
    selected = [*common, *(block for number in sorted(wrong_parts) for block in parts[number])]
    solutions = [*answer[0], *(block for number in sorted(wrong_parts) for block in answer[1][number])]
    plain_prompt = _partition([{'text': strip_question_source_score(str(question.get('question_text') or ''),
        question_number=str(question.get('question_number') or ''))}])
    plain_answer = _partition([{'text': str(question.get('answer_text') or '')}])
    if plain_prompt is None or plain_answer is None or set(plain_prompt[1]) != set(parts) or set(plain_answer[1]) != set(parts):
        return question, metadata, False
    if any(_DEPENDENT.search(str(block.get('text') or '')) for group in plain_prompt[1].values() for block in group):
        return question, metadata, False
    def selected_text(partition):
        prefix, items = partition
        return '\n'.join(str(block.get('text') or '') for block in [*prefix, *(block for number in sorted(wrong_parts) for block in items[number])])
    content = dict(rich, question_blocks=selected, answer_blocks=solutions) if any(block.get('xml') for block in selected) else None
    images = list(dict.fromkeys(value for block in selected for value in (block.get('image_relationships') or {}).values()))
    sliced = dict(question, _preserve_subquestion_numbers=True, question_text=selected_text(plain_prompt),
                  answer_text=selected_text(plain_answer), image_paths=images)
    return sliced, replace(metadata, rich_content=content), True
