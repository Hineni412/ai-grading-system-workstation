"""One authorized request per classification batch; publication is a separate local job."""
from __future__ import annotations
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from backend.files.data_transfer_service import ensure_controlled_path
from question_bank.atomic_files import write_json_atomic
from question_bank.knowledge_graph_release.repository import load_active_release
from question_bank.services.classification_reserve import prepare_reserve, validate_classification_result, ClassificationReserveInvalid
from question_bank.services.classification_publish import publish_classifications


ORGANIZER_UNAVAILABLE = frozenset({'running', 'outcome_unknown', 'failed'})
ORGANIZER_RESULT_READY = frozenset({'ready_for_review', 'published'})


def organizer_requests_unavailable(path: Path, state: dict[str, Any]) -> bool:
    """Close interrupted sends before a multi-request organizer can continue."""
    requests = state['requests']
    if not any(record.get('status') in ORGANIZER_UNAVAILABLE for record in requests):
        return False
    for record in requests:
        if record.get('status') == 'running':
            record['status'] = 'outcome_unknown'
    state['status'] = 'outcome_unknown'
    write_json_atomic(path, state)
    return True


def receive_organizer_response(
    path: Path, state: dict[str, Any], record: dict[str, Any], send: Callable[[], Any],
    *, report_sending: Callable[[], None], unknown_error: Exception,
) -> Any:
    """Persist the attempt, then its complete response, before accepting a proposal."""
    state['status'] = record['status'] = 'running'
    write_json_atomic(path, state)
    report_sending()
    try:
        raw = send()
    except Exception as exc:
        record['status'] = 'outcome_unknown'
        write_json_atomic(path, state)
        raise unknown_error from exc
    record.update(status='received', response=raw)
    write_json_atomic(path, state)
    return raw


def validate_organizer_response(path, state, record, raw, payload, validate):
    """Mark invalid model returns. Local proposal writes happen after validation."""
    try:
        return validate(raw, payload)
    except Exception:
        record['status'] = 'failed'
        write_json_atomic(path, state)
        raise


def classification_state_path(data_root: Path, job_id: int) -> Path:
    path = Path(data_root) / 'question_bank' / 'classification_runs' / f'job-{int(job_id)}.json'
    ensure_controlled_path(path, Path(data_root) / 'question_bank')
    return path


def run_classification_job(*, context, read_service, taxonomy_suggestions, ai_service_factory) -> dict[str, Any]:
    payload = context.payload
    path = classification_state_path(read_service.data_root, context.job_id)
    state = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {'status': 'pending'}
    status = state.get('status')
    if state.get('input_fingerprint') and state['input_fingerprint'] != payload['input_fingerprint']:
        raise ClassificationReserveInvalid('本次任务的整理范围发生变化')
    if status == 'received':
        return _save_proposal(context, path, state, state['prepared'], state['response'], read_service=read_service)
    if status in ORGANIZER_RESULT_READY or status in {'dismissed', 'completed'}:
        return state.get('result', {})
    if status in ORGANIZER_UNAVAILABLE:
        raise ClassificationReserveInvalid('本次整理请求的结果未知或不可用，不会自动重发。请保留原任务编号。')
    context.raise_if_cancelled()
    prepared = prepare_reserve(read_service, taxonomy_suggestions, payload['field'], payload['item_keys'])
    if prepared['input_fingerprint'] != payload['input_fingerprint']:
        raise ClassificationReserveInvalid('分类储备已变化，本次未调用模型，请重新查看')
    gateway = ai_service_factory()
    organize = getattr(gateway, 'organize_classifications', None)
    if not callable(organize):
        raise ClassificationReserveInvalid('当前题库模型不支持分类整理，本次未调用模型')
    state.update(prepared=prepared, input_fingerprint=payload['input_fingerprint'])
    raw = receive_organizer_response(
        path, state, state, lambda: organize(prepared['payload']),
        report_sending=lambda: context.report(
            .2, '整理分类储备', f"正在归并{prepared['label']}：{prepared['question_count']} 道不同题目。",
        ),
        unknown_error=ClassificationReserveInvalid('整理请求的结果未知，本次不会自动重发。'),
    )
    return _save_proposal(context, path, state, prepared, raw, read_service=read_service)


def _save_proposal(context, path, state, prepared, raw, *, read_service):
    groups = validate_organizer_response(path, state, state, raw, prepared['payload'], validate_classification_result)
    has_proposals = any(group['action'] != 'keep' for group in groups)
    from question_bank.services.classification_reserve import defer_reviewed_reserves
    defer_reviewed_reserves(read_service, prepared, groups, context.job_id)
    result = {'outcome': 'ready_for_review' if has_proposals else 'no_suggestions', 'field': prepared['field'], 'label': prepared['label'],
        'job_id': int(context.job_id), 'base_release_id': prepared['base_release_id'],
        'question_count': prepared['question_count'], 'model_calls': 1, 'retryable': False, 'groups': groups}
    state.update(status='ready_for_review' if has_proposals else 'completed', result=result)
    write_json_atomic(path, state)
    context.report(1, '分类建议待确认' if has_proposals else '继续积累分类证据',
        '教师确认前不会新增正式词条或改变题目关联。' if has_proposals else '本次没有可确认的建议，现有资料继续储备。')
    return result


def run_classification_publish_job(*, context, db_path, data_root, publication_guard) -> dict[str, Any]:
    source_id = int(context.payload['source_job_id'])
    path = classification_state_path(data_root, source_id)
    if not path.is_file():
        raise ClassificationReserveInvalid('整理提案不存在')
    state = json.loads(path.read_text(encoding='utf-8'))
    def complete(summary):
        state.update(status='published', publish_summary=summary)
        write_json_atomic(path, state)
        context.store.complete_classification_review(source_id, 'published')
        return summary
    if state.get('status') == 'published':
        return complete(state['publish_summary'])
    if state.get('status') == 'publishing':
        active = load_active_release(db_path)
        if active and active.release_id == state['candidate_release_id']:
            return complete(state['publish_summary'])
        if not active or active.release_id != state['prepared']['base_release_id']:
            raise ClassificationReserveInvalid('知识标准已变化，发布状态需核对；未自动覆盖数据')
    if state.get('status') not in {'ready_for_review', 'publishing', 'dismissed'}:
        raise ClassificationReserveInvalid('整理提案尚未就绪')
    selected_ids = set(context.payload['group_ids'])
    groups = [g for g in state['result']['groups'] if g['id'] in selected_ids and g['action'] != 'keep']
    if {g['id'] for g in groups} != selected_ids or not groups:
        raise ClassificationReserveInvalid('请选择本次提案中的可发布分组')
    def candidate(release_id, summary):
        state.update(status='publishing', candidate_release_id=release_id, publish_summary=summary)
        write_json_atomic(path, state)
    with publication_guard():
        context.raise_if_cancelled()
        summary = publish_classifications(db_path=db_path, data_root=data_root, prepared=state['prepared'],
            groups=groups, source_job_id=source_id, on_candidate=candidate)
        return complete(summary)
