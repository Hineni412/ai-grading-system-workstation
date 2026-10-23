"""Original exam maxima; missing values are explicit, never class maxima."""
import copy
import re


def sum_known_scores(values):
    """A total is unknown while any of its contributing maxima is unknown."""
    scores = list(values)
    return None if any(value is None for value in scores) else sum(float(value) for value in scores)


def normalize_import_score_state(rubric, answer_key=None):
    """Read legacy import zero placeholders as null without rewriting source files."""
    if rubric.get('import_score_version') == 2:
        return
    questions = rubric.get('questions') or []
    if not any('import_max_source' in q or 'import_parts_unassigned' in q for q in questions):
        return
    answers = {q['question_id']: q for q in (answer_key or {}).get('questions', [])}
    for question in questions:
        parts = question.get('parts') or []
        # Legacy single-question reanalysis retained zero placeholders but dropped
        # their source marker. Only apply this inside an identified legacy import;
        # an explicit original zero and every version-2 zero remain known values.
        source = question.get('import_max_source')
        missing = source in (None, 'missing') and question.get('max_score') in (None, 0)
        if missing:
            question['import_max_source'] = 'missing'
        unassigned = bool(question.get('import_parts_unassigned')) and len(parts) > 1 and any(
            part.get('part_score') in (None, 0) for part in parts
        )
        if missing:
            question['max_score'] = None
        if missing or unassigned:
            for part in parts:
                part['part_score'] = None
                if 'max_score' in part:
                    part['max_score'] = None
                for step in part.get('steps') or []:
                    step['step_score'] = None
        answer = answers.get(question['question_id'])
        if answer is not None:
            answer['max_score'] = question.get('max_score')
            part_scores = {p['part_id']: p.get('part_score') for p in parts}
            for part in answer.get('parts') or []:
                if part['part_id'] in part_scores:
                    part['part_score'] = part_scores[part['part_id']]
    rubric['import_score_version'] = 2
    rubric['total_score'] = sum_known_scores(q.get('max_score') for q in questions)


def preserve_source_scores(structure, blocks, document_text):
    result = copy.deepcopy(structure)
    by_id = {str(b['question_id']): b for b in blocks}
    answers = {q['question_id']: q for q in result['answer_key']['questions']}
    missing = []
    for question in result['rubric']['questions']:
        qid = question['question_id']
        block = by_id.get(qid, {})
        text = str(block.get('question_text') or block.get('question_html') or block.get('text') or '')
        text = re.sub(r'<[^>]+>', '', text)
        if not text.strip():
            number = re.escape(qid.lstrip('Qq'))
            source = re.search(r'(?:^|\n)\s*' + number + r'[.．、]\s*([^\n]*(?:\n[^\n]*)?)', document_text)
            text = source.group(1) if source else ''
        prefix = re.split(r'[（(]\s*1\s*[)）]', text, maxsplit=1)[0][:96]
        mark = r'[（(]\s*(?:本(?:小)?题)?\s*(?:满分|共|计)?\s*(\d+(?:\.\d+)?)\s*分\s*[)）]'
        match = re.search(mark, prefix)
        maximum = float(match.group(1)) if match else None
        max_source = 'original'
        question.pop('import_parts_unassigned', None)
        parts = question.get('parts') or []
        part_marks = []
        if len(parts) > 1:
            segments = re.split(r'[（(]\s*(\d+)\s*[)）]', text)
            found = {int(segments[i]): re.search(mark, segments[i + 1][:48]) for i in range(1, len(segments) - 1, 2)}
            part_marks = [float(found[i].group(1)) for i in range(1, len(parts) + 1) if found.get(i)]
            if len(part_marks) == len(parts) and maximum is None:
                maximum = sum(part_marks)
        if maximum is None:
            label = '填空' if question.get('question_type') == 'fill_blank' else '选择' if question.get('question_type') == 'choice' else ''
            section = re.search(label + r'题[^\n]{0,90}?每(?:小)?题\s*(\d+(?:\.\d+)?)\s*分', document_text) if label else None
            if section:
                maximum = float(section.group(1))
            elif label == '填空':
                maximum = 3.0
                max_source = 'default_fill_3'
        if maximum is None:
            missing.append(qid)
            max_source = 'missing'
        question['import_max_source'] = max_source
        question['max_score'] = maximum
        # Unknown maxima stay null at every level; numeric zero remains a known score.
        # The independent evidence snapshot contains the actual unscored criteria.
        assigned_parts = len(part_marks) == len(parts) and bool(parts) and maximum is not None and abs(sum(part_marks) - maximum) < 1e-6
        for index, part in enumerate(parts):
            part['part_score'] = part_marks[index] if assigned_parts else maximum if len(parts) == 1 else None
            for step_index, step in enumerate(part.get('steps') or []):
                step['step_score'] = None if part['part_score'] is None else part['part_score'] if step_index == 0 else 0.0
        if len(parts) > 1 and not assigned_parts:
            # Do not invent the original distribution across subquestions.
            question['import_parts_unassigned'] = True
        if qid in answers:
            answers[qid]['max_score'] = maximum
            for index, part in enumerate(answers[qid].get('parts') or []):
                part['part_score'] = parts[index]['part_score'] if index < len(parts) else None
    # Section totals like 「三、解答题（本大题共7小题，共61分）」constrain the
    # maxima the score-import step may adopt for unmarked questions.
    section_headers: list[tuple[int, str, float]] = []
    for match in re.finditer(r'(?m)^\s*[一二三四五六七八九十]+\s*[、.．][^\n]*', document_text or ''):
        line = match.group(0)
        total = None
        for segment in re.findall(r'[（(]([^（）()]*)[)）]', line):
            hit = re.search(r'共\s*(\d+(?:\.\d+)?)\s*分', segment)
            if hit:
                total = float(hit.group(1))
                break
        if total is None:
            continue
        label = re.split(r'[（(]', line, maxsplit=1)[0].strip()
        section_headers.append((match.start(), label, total))
    section_totals: list[dict] = []
    if section_headers:
        members: list[list[str]] = [[] for _ in section_headers]
        for question in result['rubric']['questions']:
            number = re.fullmatch(r'[Qq](\d+)', str(question.get('question_id') or '').strip())
            if number is None:
                continue
            anchor = re.search(r'(?m)^\s*' + number.group(1) + r'\s*[.．、]', document_text or '')
            if anchor is None:
                continue
            host = next(
                (i for i in range(len(section_headers) - 1, -1, -1)
                 if section_headers[i][0] < anchor.start()),
                None,
            )
            if host is not None:
                members[host].append(str(question['question_id']))
        section_totals = [
            {'label': label, 'total': total, 'question_ids': members[i]}
            for i, (_pos, label, total) in enumerate(section_headers)
            if members[i]
        ]
    # rubric 级副本随 rubric_*.json 持久化，供成绩导入规划读取。
    result['rubric']['import_section_totals'] = section_totals
    result['rubric']['import_score_version'] = 2
    result['rubric']['total_score'] = sum_known_scores(q['max_score'] for q in result['rubric']['questions'])
    result.setdefault('meta', {}).update(score_allocation_pending=False, score_allocation_failed=False,
        score_allocation_mode='original_exam', import_missing_maximum=missing,
        import_section_totals=section_totals)
    return result
