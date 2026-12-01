"""One explicitly authorized pass over imported originals, with no score writes."""
from collections.abc import Mapping
from pathlib import Path

from backend.files.page_archive import resolve_original_page_path
from backend.jobs.manager import JobCancellationRequested
from backend.llm.errors import LLMErrorCategory, LLMRequestDeferred, classify_transport_error
from backend.llm.diagnostics import response_text
from backend.llm.llm_client import LLMOutputTruncatedError, _extract_text_from_completion
from backend.llm.usage import response_diagnostics
from backend.repositories.grading_database import open_grading_repositories
from backend.score_import.diagnosis import (
    CHOICE_TYPES, FILL_TYPES, DiagnosisResponseTruncated, diagnosis_plan, load_exam, request_diagnosis,
    require_complete_response, validate_diagnosis,
)
from backend.score_import.diagnosis_repository import (
    DiagnosisConflict, ImportDiagnosisRepository, diagnosis_request_id, diagnosis_response_path, save_diagnosis_response,
)
from backend.scan_grading.objective_batch_recognition_service import ObjectiveBatchRecognitionClient


def run_import_diagnosis(*, context, db_path, data_root, upload_config_dir, solution_client_factory, objective_client_factory=ObjectiveBatchRecognitionClient):
    if context.payload.get('confirmed') is not True:
        raise ValueError('请先确认本次原卷诊断请求范围')
    db = open_grading_repositories(Path(db_path))
    sid = int(context.payload['session_id'])
    repository = ImportDiagnosisRepository(db_path)
    exam = load_exam(db, sid, data_root, upload_config_dir)
    plan = diagnosis_plan(db, sid, data_root, upload_config_dir, context.payload.get('student_ids'),
                          context.payload.get('retry_items'), exam=exam)
    if plan['fingerprint'] != context.payload.get('fingerprint') or plan['request_count'] > int(context.payload.get('request_limit', 0)):
        raise ValueError('原卷或判定依据已变化，请重新确认请求范围')
    summary = {'completed': 0, 'failed': 0, 'unknown_results': 0, 'response_saved': 0, 'request_count': 0}
    for index, task in enumerate(plan['tasks']):
        if context.is_cancel_requested():
            break
        factory = objective_client_factory if task['question_type'] in CHOICE_TYPES | FILL_TYPES else solution_client_factory
        outcome, sent, stop = _diagnose_question(context, repository, task, data_root, exam[0], factory)
        summary['request_count'] += sent
        if outcome == 'completed':
            summary['completed'] += 1
        elif outcome != 'deferred':
            summary['failed'] += 1
        summary['unknown_results'] += int(outcome == 'unknown_result')
        summary['response_saved'] += int(outcome == 'response_saved')
        context.report((index + 1) / plan['request_count'], '作答诊断',
            f"已接收 {summary['completed']} 题，未完成 {summary['failed']} 题，"
            f"请求结果待核对 {summary['unknown_results']} 题，原返回已保存 {summary['response_saved']} 题")
        if stop:
            break
    if context.is_cancel_requested():
        raise JobCancellationRequested('已停止作答诊断', result=summary)
    if summary['failed']:
        summary['outcome'] = 'partial' if summary['completed'] else 'failed'
    return summary


def _diagnose_question(context, repository, task, data_root, rubric, client_factory):
    sid, student, qid = task['session_id'], task['student_id'], task['question_id']
    source_revision, job_id = task['source_revision'], context.job_id
    request_id = diagnosis_request_id(sid, student, qid, source_revision, job_id)
    response_path = diagnosis_response_path(data_root, sid, request_id)
    revision = None
    sent = 0
    returned = False
    saved = False
    finish_reason = ''
    response_status = None
    not_sent_reason = '本机请求准备失败'

    def record_attempt(attempt):
        nonlocal sent, revision
        revision, withdraw_claim = repository.claim(task, job_id)
        sent = attempt

        def withdraw():
            nonlocal sent
            withdraw_claim()
            sent = 0

        return withdraw

    def save_response(completion, _kwargs):
        from backend.llm.structured_output import response_contract_error
        nonlocal returned, saved, finish_reason, response_status
        returned = True
        raw = response_text(completion)
        if not raw:
            try:
                raw = _extract_text_from_completion(completion)
            except ValueError:
                raw = ''
        finish_reason = response_diagnostics(completion)['finish_reason']
        response_status = completion.get('status') if isinstance(completion, Mapping) else getattr(completion, 'status', None)
        save_diagnosis_response(response_path, request_id, raw, finish_reason, maximum, response_status,
                                strict_output_error=response_contract_error(completion))
        saved = True

    try:
        maximum = float(task['question'].get('max_score') or 3) if task['question_type'] in FILL_TYPES else None
        not_sent_reason = '无法读取原卷图片'
        images = [resolve_original_page_path(data_root, page['image_path']).read_bytes() for page in task['sources']]
        not_sent_reason = '本机模型请求准备失败'
        payload = request_diagnosis(task, images, client_factory(), request_id=request_id, record_attempt=record_attempt,
                                    should_stop=context.is_cancel_requested, save_response=save_response)
        if not saved:
            raise OSError('模型返回未可靠保存')
        require_complete_response(finish_reason, response_status)
        candidate = validate_diagnosis(payload, task, check_maximum=maximum)
    except Exception as exc:
        if not sent and (isinstance(exc, LLMRequestDeferred) or context.is_cancel_requested()):
            return 'deferred', 0, True
        if isinstance(exc, DiagnosisConflict):
            raise
        if saved:
            state, reason = 'response_saved', '模型已返回，但内容未通过诊断校验。可在本机重新接收或人工核对。'
            if isinstance(exc, DiagnosisResponseTruncated) or (isinstance(exc, LLMOutputTruncatedError) and exc.provider_reported):
                reason = str(DiagnosisResponseTruncated())
        elif returned:
            state, reason = 'failed', '模型已返回，但保存原返回失败。请先核对本机已有返回。'
        elif sent:
            category = classify_transport_error(exc)
            if category in {LLMErrorCategory.AUTHENTICATION, LLMErrorCategory.RATE_LIMIT,
                            LLMErrorCategory.INVALID_REQUEST, LLMErrorCategory.PARAMETER_INCOMPATIBLE}:
                state, reason = 'failed', '模型服务拒绝了本次请求，请检查模型设置或服务限制。'
            else:
                state, reason = 'unknown_result', '模型请求已发出，结果待核对。可先尝试本机接收已有返回。'
        else:
            local_reason = {'objective_api_disabled': '客观题识别未启用',
                            'objective_api_not_configured': '客观题模型配置不完整',
                            'active LLM API configuration is missing': '解答题模型尚未配置'}.get(str(exc), not_sent_reason)
            state, reason = 'failed', f'{local_reason}，本题未发送模型请求。'
        if sent:
            repository.finish_request(sid, student, qid, source_revision, revision, job_id, state=state, reason=reason)
        else:
            repository.fail_before_send(task, reason)
        return state, sent, returned and not saved

    try:
        repository.save_candidate(sid, student, qid, source_revision, revision, job_id, candidate, rubric)
    except DiagnosisConflict:
        return 'failed', sent, False
    except Exception:
        repository.finish_request(sid, student, qid, source_revision, revision, job_id,
                                  state='response_saved', reason='原返回已保存，诊断写入未完成。可在本机接收。')
        return 'response_saved', sent, True
    return 'completed', sent, False
