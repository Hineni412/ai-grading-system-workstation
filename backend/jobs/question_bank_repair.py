"""Run the authorized repair plan for the selected question-bank records."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

from question_bank.services.question_read_service import QuestionBankReadService, _read_connection
from question_bank.services.repair_preview import (
    link_request_bound,
    missing_link_question_ids,
    repair_preview,
    with_type_contracts,
)
from question_bank.training_criteria.adapters import analysis_volumes, load_inputs_by_volume

from .manager import JobCancellationRequested, JobContext


def run_missing_link_requests(*, context: JobContext, question_bank_db_path: Path,
        data_root: Path, link_runner: Callable, link_gateway_factory: Callable,
        taxonomy_governance: Any, items, link_ids: list[int],
        authorization: dict[str, Any], source_materials=None, expected_versions=None) -> dict[str, Any]:
    """Send the B missing-links batches for the selected question ids."""
    link_bound = link_request_bound((item for item in items if item['id'] in link_ids),
        uncertain_ids=set(authorization.get('uncertain_question_ids') or ()))
    child = replace(context, payload={'question_ids': link_ids, 'mode': 'missing_links',
        **({"expected_evidence_versions": expected_versions} if expected_versions else {}),
        'authorization': {**authorization,
            'request_limit': min(link_bound, int(authorization.get('request_limit', link_bound)))}})
    return link_runner(context=child, question_bank_db_path=question_bank_db_path,
            data_root=data_root, link_gateway=link_gateway_factory(),
            taxonomy_governance=taxonomy_governance,
            **({"source_materials": source_materials} if source_materials else {}))


def run_question_bank_repair_job(*, context: JobContext, question_bank_db_path: Path,
        data_root: Path, tagging_runner: Callable, link_runner: Callable,
        ai_service_factory: Callable, link_gateway_factory: Callable,
        taxonomy_governance: Any = None) -> dict[str, Any]:
    from .execution_locks import keyed_execution_locks
    with keyed_execution_locks(
            [f"question-bank-analysis:{Path(question_bank_db_path).resolve(strict=False)}"],
            cancel_check=context.raise_if_cancelled,
            on_wait=lambda: context.report(0.01, "等待题库分析", "其他题库分析完成后继续；本任务尚未发送模型请求。")):
        return _run_question_bank_repair_job(context=context, question_bank_db_path=question_bank_db_path,
            data_root=data_root, tagging_runner=tagging_runner, link_runner=link_runner,
            ai_service_factory=ai_service_factory, link_gateway_factory=link_gateway_factory,
            taxonomy_governance=taxonomy_governance)


def _run_question_bank_repair_job(*, context: JobContext, question_bank_db_path: Path,
        data_root: Path, tagging_runner: Callable, link_runner: Callable,
        ai_service_factory: Callable, link_gateway_factory: Callable,
        taxonomy_governance: Any = None) -> dict[str, Any]:
    payload = context.payload
    ids = payload.get('question_ids')
    if not isinstance(ids, list) or not ids:
        raise ValueError('补齐任务必须指定题目')
    service = QuestionBankReadService(question_bank_db_path, data_root=data_root)
    preview = repair_preview(service, payload['kind'], ids)
    expected = payload.get('revisions', {})
    candidates = [item for item in preview['items'] if not item['blocked_reason'] and
                  item['revision'] == expected.get(str(item['id']))]
    analysis_ids = [item['id'] for item in candidates if set(item['missing']) & {'tags', 'evidence', 'criteria'}]
    type_ids = []
    junior_ids = {item['id'] for item in candidates if item.get('type_scope') == 'junior'}
    type_candidates = [item['id'] for item in candidates if 'classification_requests' not in (payload.get('request_plan') or {})
                       and 'types' in item['missing']
                       and not item.get('type_pending_reason')
                       and 'types' not in item.get('no_match', {})]
    if type_candidates:
        questions = load_inputs_by_volume(question_bank_db_path, data_root, type_candidates)
        questions = with_type_contracts(questions, question_bank_db_path, taxonomy_governance,
                                         junior_ids=junior_ids)
        type_ids = [question.question_id for question in questions if question.taxonomy_contract.get('question_type_mode') is True]
    analysis_ids = list(dict.fromkeys([*analysis_ids, *type_ids]))
    result: dict[str, Any] = {'requested_count': len(ids), 'analysis_count': len(analysis_ids),
                              'skill_count': 0, 'completed_count': 0, 'remaining': []}
    analysis_failures: dict[int, str] = {}
    analysis_result: dict[str, Any] = {}
    analysis_not_sent: set[int] = set()
    stop_category = ''

    def may_dispatch() -> bool:
        nonlocal stop_category
        if not stop_category and context.is_cancel_requested():
            stop_category = 'cancelled'
        return not stop_category

    if analysis_ids and may_dispatch():
        with _read_connection(question_bank_db_path) as conn:
            volumes = analysis_volumes(conn, analysis_ids)
        groups: dict[str, list[int]] = {}
        for qid in analysis_ids:
            groups.setdefault(volumes.get(qid) or '', []).append(qid)
        analysis_result = {'failures': [], 'notes': []}
        # 每个分析册别单独一次标签分析；各组题目互不重叠，按题记录的请求编号不冲突。
        grouped = sorted(groups.items())
        for group_index, (volume_id, group) in enumerate(grouped):
            members = set(group)
            child = replace(context, payload={'question_ids': group,
                'curriculum_volume_id': volume_id, 'repair_missing_only': True,
                'intake_completion': 'classification_requests' in (payload.get('request_plan') or {}),
                'repair_type_question_ids': [qid for qid in type_ids if qid in members],
                'junior_type_question_ids': sorted(junior_ids & members)})
            try:
                part = tagging_runner(context=child, question_bank_db_path=question_bank_db_path,
                    data_root=data_root, ai_service_factory=ai_service_factory,
                    taxonomy_governance=taxonomy_governance) or {}
            except JobCancellationRequested:
                part = {'stop_category': 'cancelled'}
            analysis_result['failures'].extend(part.get('failures', []))
            analysis_result['notes'].extend(part.get('notes', []))
            analysis_not_sent.update(part.get('not_sent_question_ids', ()))
            stop_category = str(part.get('stop_category') or next(
                (row['category'] for row in part.get('failures', [])
                 if row.get('category') in {'local_storage', 'response_archive', 'outcome_unknown'}), ''))
            if not may_dispatch():
                unsent = [qid for _, pending in grouped[group_index + 1:] for qid in pending]
                analysis_not_sent.update(unsent)
                analysis_result['failures'].extend({'question_id': qid, 'category': stop_category,
                    'message': '任务已停止，后续分析未发送'}
                    for qid in unsent)
                break
        for failure in analysis_result['failures']:
            question_id = int(failure['question_id'])
            reason = '；'.join(str(failure.get(key) or '').strip()
                              for key in ('message', 'detail') if failure.get(key))
            if reason:
                previous = analysis_failures.get(question_id, '')
                analysis_failures[question_id] = f'{previous}；{reason}' if previous else reason
    after = repair_preview(service, 'all',
                           [item['id'] for item in candidates]) if candidates else {'items': []}
    # B uses only usable A results and keeps all saved point content.
    link_ids = missing_link_question_ids(after.get('enrichment', []),
        failed_ids={int(qid) for qid in analysis_failures})
    result['skill_count'] = 0
    link_failures: dict[int, str] = {}
    if link_ids:
        if may_dispatch():
            try:
                link_result = run_missing_link_requests(context=context,
                    question_bank_db_path=question_bank_db_path, data_root=data_root,
                    link_runner=link_runner, link_gateway_factory=link_gateway_factory,
                    taxonomy_governance=taxonomy_governance,
                    items=after['enrichment'], link_ids=link_ids,
                    authorization={'request_limit': int((payload.get('request_plan') or {}).get(
                            'link_requests', link_request_bound(
                                item for item in after['enrichment'] if item['id'] in link_ids))),
                        **({'confirmed': True, 'completion_version': 1,
                            'classification_request_limit': int(payload['request_plan']['classification_requests'])}
                           if 'classification_requests' in (payload.get('request_plan') or {}) else {})})
            except JobCancellationRequested:
                stop_category = 'cancelled'
        if stop_category:
            link_result = {'stop_category': stop_category, 'not_sent': link_ids,
                'not_sent_reasons': [{'question_id': qid, 'reason': '任务已停止，后续关联未发送'} for qid in link_ids]}
        for failure in (link_result or {}).get('receive_failures', []):
            if isinstance(failure, dict) and str(failure.get('reason') or '').strip():
                link_failures[int(failure['question_id'])] = str(failure['reason']).strip()
        for failure in (link_result or {}).get('not_sent_reasons', []):
            if isinstance(failure, dict) and str(failure.get('reason') or '').strip():
                link_failures[int(failure['question_id'])] = str(failure['reason']).strip()
        completion_result = (link_result or {}).get('classification_completion') or {}
        result['link_stop_category'] = str((link_result or {}).get('stop_category')
            or completion_result.get('stop_category') or '')
        result['link_not_sent'] = sorted(set((link_result or {}).get('not_sent') or [])
            | set(completion_result.get('not_sent') or []))
        result['classification_pending_question_ids'] = sorted(set(result['link_not_sent'])
            | set((link_result or {}).get('classification_pending_question_ids') or []))
        for question_id in completion_result.get('invalid_question_ids') or ():
            link_failures[question_id] = '分类返回未通过核对，原记录已保留'
        for question_id in completion_result.get('save_failed_question_ids') or ():
            link_failures[question_id] = '分类返回尚未保存，可免费恢复已有结果'
        for stage in (link_result or {}, completion_result):
            for question_id in stage.get('uncertain_question_ids') or ():
                link_failures[question_id] = '分类请求结果未知，重发可能重复计费'
        for question_id in result['link_not_sent']:
            link_failures.setdefault(int(question_id),
                '本次尚未发送补关联或六册补打请求')
    final = repair_preview(service, 'all', ids)
    result['remaining'] = [{'id': item['id'], 'question_number': item['question_number'],
        'missing': item['missing'], 'reason': analysis_failures.get(item['id'])
        or link_failures.get(item['id']) or item['blocked_reason'] or item.get('attention_reason')
        or '；'.join(item.get('no_match', {}).values())
        or item.get('type_pending_reason') or
        ('题目已变化，请重新查看补齐清单' if item['id'] not in {i['id'] for i in candidates}
         else '本次未补齐，请打开题目核对；再次请求需要重新确认')}
        for item in final['items']]
    question_numbers = {int(item['id']): str(item['question_number'])
                        for item in [*preview['items'], *final['items']]}
    missing_ids = set(ids) - final['completion_by_question'].keys()
    result['remaining'].extend(
        {'id': qid, 'question_number': question_numbers.get(qid, str(qid)),
         'missing': [], 'reason': '题目已变化或无法读取，请重新查看补齐清单'}
        for qid in sorted(missing_ids)
    )
    result['notes'] = [
        {'id': int(note['question_id']),
         'question_number': question_numbers.get(int(note['question_id']), ''),
         'message': str(note['message'])}
        for note in (analysis_result or {}).get('notes', [])
        if isinstance(note, dict) and str(note.get('message') or '').strip()
    ]
    completion = final['completion_summary']
    pending = result.get('classification_pending_question_ids', [])
    result['notes'].extend({'id': qid, 'question_number': question_numbers.get(qid, str(qid)),
        'message': link_failures.get(qid) or '分类请求仍需核对，可先在本机恢复已有结果'}
        for qid in pending)
    result['completion_summary'] = completion
    result['completed_count'] = completion['complete_count']
    result['awaiting_classification_count'] = completion['awaiting_classification_count']
    # A requested question that disappeared while the job ran is still unresolved.
    result['needs_attention_count'] = len(ids) - result['completed_count'] - result['awaiting_classification_count']
    result['outcome'] = 'partial' if result['needs_attention_count'] or pending else 'complete'
    result['stop_category'] = result.get('link_stop_category') or stop_category
    result['not_sent_question_ids'] = sorted(analysis_not_sent)
    detail = f"补齐 {result['completed_count']}/{len(ids)} 题"
    if context.is_cancel_requested():
        context.report(1.0, 'question_bank_repair', f"已停止发送。{detail}")
        raise JobCancellationRequested("题库补齐已取消", result=result)
    context.report(1.0, 'question_bank_repair', detail)
    return result
