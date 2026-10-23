"""One explicitly authorized pass over imported originals, with no score writes."""
from pathlib import Path

from backend.repositories.grading_database import open_grading_repositories
from backend.score_import.diagnosis import diagnosis_plan, load_exam, recognize, CHOICE_TYPES, FILL_TYPES
from backend.score_import.diagnosis_repository import ImportDiagnosisRepository
from backend.scan_grading.objective_batch_recognition_service import ObjectiveBatchRecognitionClient


def run_import_diagnosis(*, context, db_path, data_root, upload_config_dir, solution_client_factory, objective_client_factory=ObjectiveBatchRecognitionClient):
    if context.payload.get('confirmed') is not True:
        raise ValueError('请先确认本次原卷诊断请求范围')
    db = open_grading_repositories(Path(db_path))
    sid = int(context.payload['session_id'])
    repository = ImportDiagnosisRepository(db_path)
    plan = diagnosis_plan(db, sid, data_root, upload_config_dir, context.payload.get('student_ids'), context.payload.get('retry_items'))
    if plan['fingerprint'] != context.payload.get('fingerprint') or plan['request_count'] > int(context.payload.get('request_limit', 0)):
        raise ValueError('原卷或判定依据已变化，请重新确认请求范围')
    completed, failed = 0, 0
    rubric, _, _ = load_exam(db, sid, data_root, upload_config_dir)
    for index, task in enumerate(plan['tasks']):
        context.raise_if_cancelled()
        repository.prepare(sid, task['student_id'], task['question_id'], task['question_type'],
            task['source_revision'], task['sources'], task['criteria'], retry=task.get('retry', False))
        if not repository.claim(sid, task['student_id'], task['question_id'], context.job_id):
            continue
        try:
            images = [(Path(data_root) / p['image_path']).read_bytes() for p in task['sources']]
            client = objective_client_factory() if task['question_type'] in CHOICE_TYPES | FILL_TYPES else solution_client_factory()
            result = recognize(task, images, client)
            repository.save_candidate(sid, task['student_id'], task['question_id'], task['source_revision'], result)
            completed += 1
        except Exception as exc:
            # Unknown send outcome remains visible and cannot be retried by re-entering the page.
            repository.save_candidate(sid, task['student_id'], task['question_id'], task['source_revision'], {}, error=str(exc))
            failed += 1
        repository.recheck(sid, rubric, student_ids=[task['student_id']], question_ids=[task['question_id']])
        context.report((index + 1) / max(plan['request_count'], 1), '作答诊断', f'已完成 {completed} 题，异常 {failed} 题')
    return {'completed': completed, 'failed': failed, 'request_count': plan['request_count']}
