"""Read current imported diagnoses as evidence without fabricating score rows."""
from __future__ import annotations

import json
from itertools import chain
from backend.repositories.base import SQLiteConnectionFactory


def attach_import_diagnoses(db_path, rows, *, session_ids=(), student_ids=(), usable_only=False, session_factory=None):
    clauses, args = ['g.is_deleted=0'], []
    if usable_only:
        clauses.append('d.usable=1')
    for column, values in (('d.session_id', session_ids), ('d.student_id', student_ids)):
        if values:
            clauses.append(column + ' IN (SELECT value FROM json_each(?))')
            args.append(json.dumps([int(v) for v in values]))
    result = list(rows)
    with (session_factory or SQLiteConnectionFactory(db_path)).session(read_only=True) as session:
        diagnoses = iter(session.connection.execute(
            'SELECT d.*,s.name AS student_name,s.student_code,s.class_name,g.session_name,g.created_at AS exam_created_at,r.id AS result_id,r.student_score,r.total_score,r.graded_at '
            'FROM import_answer_diagnostics d JOIN grading_sessions g ON g.id=d.session_id '
            'JOIN students s ON s.id=d.student_id '
            'JOIN session_results r ON r.session_id=d.session_id AND r.student_id=d.student_id WHERE '
            + ' AND '.join(clauses), args))
        first = next(diagnoses, None)
        if first is None:
            return result
        by_student_exam = {}
        for row in result:
            key = int(row['session_id']), int(row['student_id'])
            by_student_exam.setdefault(key, []).append(row)
        for record in chain((first,), diagnoses):
            sid, student, qid = record['session_id'], record['student_id'], record['question_id']
            exam_rows = by_student_exam.setdefault((sid, student), [])
            matching = [row for row in exam_rows
                        if row['question_id'] == qid or str(row['question_id']).startswith(qid + '(')]
            candidate = json.loads((record['teacher_json'] if record['state'] == 'confirmed' else record['candidate_json']) or '{}')
            if not matching:
                row = {key: record[key] for key in ('session_id', 'student_id', 'student_name', 'student_code', 'class_name', 'session_name', 'exam_created_at', 'result_id', 'student_score', 'total_score', 'graded_at')}
                row.update(question_id=qid, detail_id=0, score_awarded=None, max_score=None, full_score=None,
                           deduction_amount=None, assessment_state={}, knowledge_ids=[], teacher_final_revision=None)
                matching = [row]
                exam_rows.append(row)
                result.append(row)
            sources = json.loads(record['source_json'])
            for row in matching:
                row['import_diagnosis'] = candidate
                row['import_diagnosis_usable'] = bool(record['usable'])
                row['import_diagnosis_state'] = record['state']
                row['import_criteria'] = json.loads(record['criteria_json'])
                row['is_deducted'] = bool(record['usable'] and record['is_wrong'])
                row['diagnosis_is_wrong'] = row['is_deducted']
                row['diagnosis_source'] = 'import_diagnosis'
                row['diagnosis_evidence_url'] = f"/api/sessions/{sid}/score-import/cards/{sources[0]['id']}/image" if sources else None
                if record['usable']:
                    row['error_summary'] = candidate.get('evidence') or '; '.join(p.get('evidence', '') for p in candidate.get('points', []) if p['state'] == 'not_met')
    return result


def projected_observations(projected, row):
    """Return only observed points linked to the same current training targets."""
    if not row.get('import_diagnosis_usable'):
        return []
    diagnosis = row['import_diagnosis']
    points = projected.evidence_points
    covered = {pid for step in projected.steps for pid in step.get('evidence_point_ids', [])}
    result = []
    observed = {p['evidence_point_id']: p for p in diagnosis.get('points', [])}
    if not observed and diagnosis.get('is_correct') is not None and diagnosis.get('answer_state') not in {'blank', 'discarded_only', 'unreadable'}:
        # An objective result judges the result point, not a hidden solution process.
        observed = {pid: {'state': 'met' if diagnosis['is_correct'] else 'not_met', 'error_kind': 'independent'}
                    for pid in covered} if projected.is_single_result else {}
    allowed = set(projected.tags.get('knowledge_point', ()))
    for pid, value in observed.items():
        if pid not in points or pid not in covered or value.get('state') not in {'met', 'not_met'} or value.get('error_kind') in {'blank', 'carried'}:
            continue
        if value['state'] == 'not_met' and any(observed.get(dep, {}).get('state') != 'met' for dep in points[pid].get('depends_on', [])):
            continue
        for link in projected.point_links.get(pid, ()):
            if link.get('role') != 'direct' or link.get('resolution_status') != 'resolved' or link.get('stable_key') not in allowed:
                continue
            weight = float(link.get('weight') or 0)
            if weight > 0:
                result.append({'point_id': pid, 'stable_key': link['stable_key'], 'achieved': float(value['state'] == 'met'),
                               'weight': weight, 'score_weight': weight})
    count = len({r['point_id'] for r in result})
    for value in result:
        value['weight'] /= max(count, 1)
    return result


def diagnostic_step_records(projected, row):
    """Bridge existing step display identities; these records contain no scores."""
    if not row.get('import_diagnosis_usable'):
        return []
    points = {p['evidence_point_id']: p for p in row['import_diagnosis'].get('points', [])}
    records = []
    for step in projected.steps:
        values = [points[pid] for pid in step.get('evidence_point_ids', []) if pid in points]
        if not values:
            continue
        state = 'full' if all(p['state'] == 'met' for p in values) else 'none' if any(p['state'] == 'not_met' for p in values) else 'uncertain'
        records.append({'step_id': step['step_id'], 'part_id': step.get('part_id'), 'achievement': state,
                        'carried_error_from': next((p.get('depends_on') for p in values if p.get('error_kind') == 'carried'), None),
                        'reason': '; '.join(p.get('evidence', '') for p in values),
                        'import_state': 'blank' if all(p.get('error_kind') == 'blank' for p in values) else None})
    return records
