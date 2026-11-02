"""Original exam maxima; missing values are explicit, never class maxima."""
import copy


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


def prepare_import_criteria(structure):
    """Keep imported exam criteria unscored until the score-import workflow."""
    result = copy.deepcopy(structure)
    rubric = result['rubric']
    for projection in (rubric, result['answer_key']):
        for question in projection.get('questions') or []:
            question['max_score'] = None
            question['import_max_source'] = 'missing'
            question.pop('import_parts_unassigned', None)
            for part in question.get('parts') or []:
                part['part_score'] = None
                part.pop('max_score', None)
                for step in part.get('steps') or []:
                    step['step_score'] = None
    rubric.update(import_score_version=2, total_score=None)
    rubric.pop('import_section_totals', None)
    meta = result.setdefault('meta', {})
    for key in ('import_section_totals', 'import_missing_maximum',
                'score_allocation_error', 'score_allocation_failure_category'):
        meta.pop(key, None)
    meta.update(score_allocation_pending=False, score_allocation_failed=False,
                score_allocation_mode='not_required')
    return result
