"""Read-only preview data. Real content is returned in memory, never saved here."""
from __future__ import annotations

import base64
import sqlite3
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from backend.class_analysis import (
    ClassAnalysisStateStore, apply_answer_distribution, apply_cause_results,
    build_cause_inputs, known_cause_patterns,
)
from backend.media.service import ReviewMediaService
from backend.reporting.analysis_report_exporter import build_class_page_data
from backend.repositories.grading_database import open_grading_repositories
from backend.session_analysis import (
    assemble_session_analysis, enrich_personal_questions, parent_question_id,
    split_session_analysis_by_class,
)
from integration.question_tag_projection_service import QuestionTagProjectionService
from question_bank.current_knowledge import CurrentKnowledgeResolver
from question_bank.question_types import is_type_key

PROJECT = Path(__file__).resolve().parents[4]
DATA = PROJECT / 'user_data'
GRADING = DATA / 'databases/grading_system.db'
BANK = DATA / 'databases/question_bank.db'


@contextmanager
def sources():
    connections = []
    try:
        for path in (GRADING, BANK):
            conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA query_only=ON')
            connections.append(conn)
        yield connections[0], connections[1], open_grading_repositories(
            GRADING, external_connection=connections[0])
    finally:
        for conn in connections:
            conn.close()


def exams(conn):
    return [dict(row) for row in conn.execute('''
        SELECT s.id,s.session_name AS title,COUNT(r.id) AS students,s.created_at
        FROM grading_sessions s JOIN session_results r ON r.session_id=s.id
        WHERE COALESCE(s.is_deleted,0)=0
        GROUP BY s.id ORDER BY s.id DESC
    ''')]


def analysis(repos, sid, class_name=''):
    full = assemble_session_analysis(repos, sid, data_root=DATA,
                                    page_only=True, include_answer_evidence=True)
    classes = [{'name': name, 'count': sum(s.class_name == name for s in full.students)}
               for name in sorted({s.class_name for s in full.students})]
    selected = split_session_analysis_by_class(full).get(class_name, full) if class_name else full
    return selected, classes


def label_for(resolver, key):
    node = resolver.node(key)
    return node.display_name if node else str(key)


def metadata(data, projection, resolver, diagnosis):
    by_ref = {x.item_ref: x for x in projection.items}
    rows = []
    for info in data.questions:
        ref = by_ref.get(info.question_id)
        records = [r for s in data.students for r in s.records
                   if r.question_id == info.question_id]
        cores, prerequisites, core_dependencies = {}, set(), []
        if ref:
            for value in ref.tags.get('knowledge_point', ()):
                matches = resolver.resolve(value)
                key = matches[0].stable_key if len(matches) == 1 else value
                if is_type_key(key) or is_type_key(value):
                    cores[key] = {'key': key, 'name': label_for(resolver, key), 'kind': '主题型', 'weight': 8}
            active_points = {pid for step in ref.steps for pid in step.get('evidence_point_ids', ())}
            for pid, links in ref.point_links.items():
                if pid not in active_points:
                    continue
                for link in links:
                    key = str(link.get('stable_key') or '')
                    if not key or link.get('resolution_status') != 'resolved':
                        continue
                    if link.get('role') == 'supporting_prerequisite':
                        prerequisites.add(key)
                    elif link.get('role') == 'direct':
                        kind = '主题型' if is_type_key(key) else '关键步骤' if key.startswith('sk_') else '直接知识点'
                        weight = 8 if kind == '主题型' else 7 if kind == '关键步骤' else 5
                        cores[key] = {'key': key, 'name': label_for(resolver, key), 'kind': kind, 'weight': weight}
            # Diagnosis reads the original direct sk links in the exam snapshot,
            # before training's primary-type projection. Do not infer these from the parent question.
            for step in diagnosis.questions.get(info.question_id, ()):
                for target in step.get('key_steps', ()):
                    key = str(target.get('key') or '')
                    if key:
                        cores[key] = {'key': key, 'name': target.get('name') or label_for(resolver, key),
                                      'kind': '关键步骤', 'weight': 13}
            step_keys = {step['step_id']: [t['key'] for t in step.get('key_steps', ())]
                         for step in diagnosis.questions.get(info.question_id, ())}
            point_steps = {pid: str(step['step_id']) for step in ref.steps
                           for pid in step.get('evidence_point_ids', ())}
            for pid, step_id in point_steps.items():
                for prior in (ref.evidence_points.get(pid, {}).get('depends_on') or []):
                    prior_id = prior if isinstance(prior, str) else prior.get('evidence_point_id')
                    prior_step = point_steps.get(prior_id)
                    for after in step_keys.get(step_id, ()):
                        for before in step_keys.get(prior_step, ()):
                            if after != before:
                                core_dependencies.append({'before': before, 'after': after,
                                    'basis': '本小问冻结判定点的 depends_on'})
        possible = sum(r.max_score for r in records)
        lost_points = sum(r.lost_points for r in records)
        diff = (ref.assessment.get('part_difficulty') if ref else None)
        if not isinstance(diff, (int, float)):
            diff = None
        rows.append({'id': info.question_id, 'parent': parent_question_id(info.question_id),
                     'kind': info.question_type, 'max': info.max_score,
                     'attempts': len(records), 'lost': sum(r.lost for r in records),
                     'missing': len(data.students) - len(records),
                     'possible': possible, 'lost_points': lost_points,
                     'loss': lost_points / possible if possible else None,
                     'difficulty': diff, 'bank_id': ref.bank_question_id if ref else None,
                     'cores': list(cores.values()), 'prerequisites': sorted(prerequisites),
                     'core_dependencies': core_dependencies,
                     'methods': list(ref.tags.get('method', ())) if ref else [],
                     'models': list(ref.tags.get('model', ())) if ref else [],
                     'linked': bool(ref and ref.bank_question_id),
                     'combined': info.question_type == 'combined' or not ref,
                     'step_count': len(ref.steps) if ref else 0})
    return rows


def boot(sid=None, class_name=''):
    from relationships import build_modules
    with sources() as (gc, bc, repos):
        choices = exams(gc)
        valid = {int(e['id']) for e in choices}
        # Prefer an exam with saved answer text; imports without diagnosis remain selectable.
        if sid not in valid:
            sid = 5 if 5 in valid else choices[0]['id'] if choices else None
        if sid is None:
            return {'exams': [], 'questions': [], 'modules': []}
        data, classes = analysis(repos, sid, class_name)
        resolver = CurrentKnowledgeResolver.from_active_database(BANK)
        projection = QuestionTagProjectionService(BANK, external_connection=bc, data_root=DATA).project_session(
            grading_session_id=sid, rubric=data.rubric)
        from backend.step_diagnosis import build_session_step_diagnosis
        diagnosis = build_session_step_diagnosis(repos, sid,
            student_ids=[s.student_id for s in data.students], include_patterns=False, question_bank_path=BANK)
        questions = metadata(data, projection, resolver, diagnosis)
        modules, relations = build_modules(questions, resolver.relations)
        return {'exams': choices, 'session_id': sid, 'title': data.session_name,
                'classes': classes, 'class_name': data.class_name or '', 'students': len(data.students),
                'questions': questions, 'modules': modules, 'relations': relations,
                'read_at': datetime.now().isoformat(timespec='seconds'),
                'release_id': resolver.release_id,
                'source': 'existing_read_models', 'model_calls': 0,
                'writes': gc.total_changes + bc.total_changes}


def item(sid, qid, class_name=''):
    with sources() as (gc, bc, repos):
        data, _ = analysis(repos, sid, class_name)
        info = next((q for q in data.questions if q.question_id == qid), None)
        if info is None:
            raise LookupError('本场考试没有此评分项')
        one = replace(data, questions=[replace(info, reference_images=[])])
        enrich_personal_questions(repos, one, DATA, include_images=True, include_markup=True)
        info = one.questions[0]
        page = build_class_page_data(one)
        store = ClassAnalysisStateStore(DATA / 'reports')
        state = store.load(sid)
        inputs = build_cause_inputs(one, known_patterns=known_cause_patterns(store, BANK, sid))
        from backend.score_import.context import is_import_session_data_root
        apply_cause_results(page, one, inputs, state, session_id=sid,
                            question_bank_path=BANK,
                            option_only=is_import_session_data_root(DATA, sid))
        apply_answer_distribution(page, one, state)
        qpage = next(q for q in page['questions'] if q['question_id'] == qid)
        projection = QuestionTagProjectionService(BANK, external_connection=bc, data_root=DATA).project_session(
            grading_session_id=sid, rubric=data.rubric)
        ref = next((x for x in projection.items if x.item_ref == qid), None)
        details = {(int(r['result_id']), str(r['question_id'])): int(r['id']) for r in gc.execute(
            'SELECT d.id,d.result_id,d.question_id FROM session_details d JOIN session_results r '
            'ON r.id=d.result_id WHERE r.session_id=? AND d.question_id=?', (sid, qid))}
        records = []
        for index, student in enumerate(data.students):
            record = next((r for r in student.records if r.question_id == qid), None)
            if record is None:
                continue
            detail = details.get((student.result_id, qid))
            records.append({'key': student.student_id, 'label': f'作答样本 {index + 1:02}',
                            'class_name': student.class_name, 'result_id': student.result_id,
                            'detail_id': detail, 'score': record.score, 'max': record.max_score,
                            'lost': record.lost, 'answer': record.student_answer,
                            'reason': record.deduction_reason, 'teacher': record.teacher_confirmed,
                            'failed_steps': record.failed_steps,
                            'evidence_steps': record.evidence_steps, 'missing_steps': record.missing_steps,
                            'crop': f'/v2/crop?session={sid}&result={student.result_id}&detail={detail}' if detail else None})
        points = []
        if ref:
            for step in ref.steps:
                targets = [ref.evidence_points[x].get('target', '') for x in step.get('evidence_point_ids', ())
                           if x in ref.evidence_points]
                if targets:
                    points.append({'id': str(step.get('step_id') or ''), 'text': '；'.join(targets)})
        return {'id': qid, 'kind': info.question_type, 'max': info.max_score,
                'html': info.question_markup, 'text': info.question_text or info.stem_summary,
                'answer': info.canonical_answer, 'analysis': info.reference_analysis,
                'images': [{'role': role, 'src': 'data:image/png;base64,' + base64.b64encode(blob).decode('ascii')}
                           for role, blob in info.reference_images],
                'points': points, 'records': records, 'causes': qpage.get('causes') or [],
                'distribution': qpage.get('answer_distribution'),
                'source_notice': '现有考试原题与已保存作答；保留教师最终分口径',
                'writes': gc.total_changes + bc.total_changes}


def crop(sid, result_id, detail_id):
    with sources() as (_gc, _bc, repos):
        return ReviewMediaService(repos, data_root=DATA, exams_dir=DATA / 'exams',
                                  templates_dir=DATA / 'templates', enable_crop_cache=False).render_detail_crop(
                                      sid, result_id, detail_id, outline=False)


def candidates(sid, qid):
    """A deliberately limited, real bank preview; not a personalized recommendation."""
    with sources() as (_gc, bc, repos):
        data, _ = analysis(repos, sid)
        projection = QuestionTagProjectionService(BANK, external_connection=bc, data_root=DATA).project_session(
            grading_session_id=sid, rubric=data.rubric)
        ref = next((x for x in projection.items if x.item_ref == qid), None)
        targets = list(ref.tags.get('knowledge_point', ())) if ref else []
        targets = [key for key in targets if is_type_key(key)]
        excluded = sorted({x.bank_question_id for x in projection.items if x.bank_question_id})
        if not targets:
            return {'items': [], 'notice': '本评分项缺少可核对的主题型，不能据此查找同型候选。'}
        marks = ','.join('?' for _ in targets)
        skip = ','.join('?' for _ in excluded)
        rows = bc.execute(f'''
            SELECT DISTINCT q.id,q.question_text AS text,q.answer_text AS answer,q.difficulty
            FROM questions q JOIN question_tags t ON t.question_id=q.id
            WHERE t.tag_type='knowledge_point' AND t.tag_value IN ({marks})
              AND COALESCE(q.is_deleted,0)=0 AND COALESCE(q.has_images,0)=0
              {f'AND q.id NOT IN ({skip})' if excluded else ''}
            ORDER BY CAST(q.difficulty AS REAL),q.id LIMIT 6
        ''', [*targets, *excluded]).fetchall()
        return {'items': [dict(row) for row in rows], 'targets': targets,
                'notice': '同主题型的无配图题候选，已排除本场原题；未执行学生适合难度、近期原题与入卷数量规则。不是关键步骤精准匹配结论。'}
