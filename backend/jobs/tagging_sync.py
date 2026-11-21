from __future__ import annotations

import logging
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

from question_bank.current_knowledge import CurrentFineTermResolver
from question_bank.database.schema import connect
from question_bank.models.question import (
    DERIVED_PENDING_STATUS,
    analysis_ownership_satisfied,
)
from question_bank.models.tag_schema import TaggingContext
from question_bank.services.ai_tagging_service import (
    AITaggingResult,
    AITaggingService,
    classify_tagging_error,
    is_auto_saveable_result,
)
from question_bank.services.question_write_service import QuestionBankWriteService
from question_bank.services.question_read_service import QuestionBankReadService
from question_bank.solution_evidence import (
    SolutionEvidenceProjectionWriter,
    SolutionEvidenceRepository,
)
from question_bank.taxonomy.snapshot import QuestionTaxonomySnapshot
from question_bank.training_criteria import (
    BankQuestionTypeSuggestionWriter,
    CombinedAnalysisRepository,
    CombinedQuestionAnalysisModule,
    ExistingTagProjectionWriter,
    OpenAICombinedAnalysisGateway,
    QuestionAnalysisInput,
    QuestionAnalysisInputLoader,
    QuestionAnalysisWorkItem,
    TrainingCriterionModule,
    combined_analysis_retry_budget,
)
from question_bank.training_criteria.analysis import compatible_source_content_hashes, prepare_saved_analysis_retry
from question_bank.training_criteria.repository import AnalysisResponseArchive

from .cancellation_gateway import CancellationAwareGateway
from .execution_locks import keyed_execution_locks
from .manager import JobContext

TaggingFactory = Callable[[], AITaggingService]
LOGGER = logging.getLogger(__name__)
_RETRYABLE_CATEGORIES = {
    "rate_limit",
    "timeout",
    "network",
    "parse",
    "quality",
    "save",
    "evidence",
    "unknown",
    "channel_paused",
}
_PUBLIC_FAILURE_MESSAGES = {
    'local_storage': '本地保存或资料状态异常，已停止后续请求；保留原返回供免费接收。',
    'response_archive': '原请求存档失败，后续请求已停止。请保留原任务核对。',
    'outcome_unknown': '原请求已发送，结果待核对。可从原任务本地恢复已有返回。',
    'cancelled': '已取消，未发送本题剩余资料的请求。',
    'channel_paused': '渠道连续出错，已暂停；本题未发送，可稍后重新分析，不会重复收费。',
    'first_batch_rejected': '首批分析未通过校验，本题未发送，可以继续补齐。',
    'not_sent': '任务已停止，本题未发送，可以继续补齐。',
    'missing_result': '本批已收到返回，其中缺少可归属到本题的结果。',
    'result_validation': '本题已收到返回，结果未通过校验。',
    "rate_limit": "模型请求过于频繁，请稍后再试。",
    "timeout": "分析超时，可稍后补齐未完成题目。",
    "network": "暂时连不上分析服务，已保存进度。",
    "service_config": "分析服务设置有误（密钥、权限或参数），请检查模型配置。",
    "parse": "模型返回无法解析，可稍后重试未完成题目。",
    "validation": "这道题暂时无法完成分析。",
    "missing_image": "题目标记有图但没有抽出可用图片。",
    "quality": "分析结果未达到保存标准，需要补齐或审核。",
    "save": "完整标签未能保存。",
    "evidence": "解题证据未能保存。",
    "training_criteria": "训练判定点未能发布。",
    "unknown": "分析失败，已保存进度。",
}
_INPUT_FAILURE_MESSAGES = {
    "question_not_found": "题目不存在或已删除，请重新选择题目。",
    "question_text_unavailable": "题目正文为空，请先检查原题。",
    "missing_question_image": "题干需要的图片无法读取，请先检查原题；答案图不能代替题干图。",
    "rich_content_unreadable": "题目富文本文件无法读取，请先检查原题。",
    "rich_content_invalid_json": "题目富文本文件损坏，请先检查原题。",
    "rich_content_invalid_blocks": "题目富文本内容块损坏，请先检查原题。",
    "rich_content_unknown_structure": "题目富文本结构无法识别，请先检查原题。",
    "rich_content_invalid_xml": "题目公式或表格内容损坏，请先检查原题。",
    "rich_content_question_mismatch": "题目富文本与题目编号不一致，请先检查原题。",
}


def recover_tagging_sync_job(*, context: JobContext, source_job: Any,
        question_bank_db_path: Path, data_root: Path,
        taxonomy_governance: Any) -> dict[str, Any]:
    """Only adopt previously returned analysis; no model factory is involved."""
    from types import SimpleNamespace
    from .question_bank_repair import load_inputs_by_volume, _with_type_contracts, repair_preview

    db = Path(question_bank_db_path)
    ids = _normalize_question_ids(context.payload.get("question_ids"))
    if not set(ids).issubset(source_job.payload.get('question_ids', ())):
        raise ValueError('恢复题目不属于原分析任务')
    with keyed_execution_locks([f"question-bank-analysis:{db.resolve(strict=False)}"],
                               cancel_check=context.raise_if_cancelled):
        context.report(.05, "本地恢复", "读取原请求返回；本次模型请求数为 0。")
        repository = CombinedAnalysisRepository(db)
        operations = repository.operation_ids(f"tagging-sync:{source_job.id}")
        archive = AnalysisResponseArchive(data_root)
        type_only = set(source_job.payload.get('repair_type_question_ids', ()))
        junior = set(source_job.payload.get('junior_type_question_ids', ()))
        type_pending = set()
        for operation in operations:
            for record in archive.records(operation):
                type_only.update(record.get('type_only_question_ids', ()))
                junior.update(int(qid) for qid, contract in record.get('taxonomy_contracts', {}).items()
                              if contract.get('type_candidate_scope') == 'junior')
            type_pending.update(int(row['question_id']) for row in repository.operation_summary(operation)['items']
                                if int(row['question_id']) in type_only and row['tag_status'] not in {'succeeded', 'not_requested'})
        _, tagged, _ = _load_tagging_candidates(db, ids, require_difficulty=True)
        gaps = _load_analysis_gaps(db, ids, data_root=data_root)
        needed = {qid: (["tag"] if qid not in tagged or qid in type_pending else []) +
                  (["training_criteria"] if not gaps.get(qid, {}).get("evidence_ready") or
                   not gaps.get(qid, {}).get("criteria_ready") else []) for qid in ids}
        initial_pending = {qid for qid in ids if needed[qid]}
        failures: dict[int, str] = {}
        loaded = load_inputs_by_volume(db, data_root, [q for q in ids if needed[q]], load_failures=failures)
        questions = _with_type_contracts(loaded, db, taxonomy_governance, junior_ids=junior) if loaded else []
        writer = QuestionBankWriteService(db, data_root=data_root)
        module = CombinedQuestionAnalysisModule(
            repository=repository, gateway=None,
            tag_writer=ExistingTagProjectionWriter(write_service=writer,
                tagging_service=SimpleNamespace(taxonomy_governance=taxonomy_governance), fill_missing_only=True,
                allow_classification_gaps=(
                    (source_job.payload.get('link_authorization') or {}).get('completion_version') == 1
                    or 'classification_requests' in (source_job.payload.get('request_plan') or {}))),
            evidence_writer=SolutionEvidenceProjectionWriter(
                mapping_repository=CurrentFineTermResolver.from_active_database(db),
                evidence_repository=SolutionEvidenceRepository(db), taxonomy_governance=taxonomy_governance),
            criterion_module=TrainingCriterionModule(db), repair_missing_only=True,
            question_type_writer=BankQuestionTypeSuggestionWriter(write_service=writer))
        derivable = [question for question in questions
                     if gaps.get(question.question_id, {}).get('evidence_ready')
                     and not gaps.get(question.question_id, {}).get('criteria_ready')]
        derived_ids = set()
        if derivable:
            module.analyze_work_items(operation_id=f'local-recovery:{context.job_id}', work_items=[
                QuestionAnalysisWorkItem(question=question, analyze_tag=False,
                    analyze_solution_evidence=False, publish_saved_criterion=True)
                for question in derivable])
            derived = _load_analysis_gaps(db, [q.question_id for q in derivable], data_root=data_root)
            for qid, state in derived.items():
                if state.get('criteria_ready'):
                    derived_ids.add(qid)
                    needed[qid] = [part for part in needed[qid] if part != 'training_criteria']
        reasons = {qid: _INPUT_FAILURE_MESSAGES.get(code, code) for qid, code in failures.items()}
        for qid in source_job.result.get('not_sent_question_ids', ()):
            reasons.setdefault(qid, '原请求尚未发送；本地恢复没有调用模型。')
        recovered_parts = set(derived_ids)

        def replan_taxonomy(question: QuestionAnalysisInput) -> QuestionTaxonomySnapshot:
            return _with_type_contracts([question], db, taxonomy_governance, junior_ids=junior)[0].taxonomy_snapshot

        for operation in operations:
            context.raise_if_cancelled()
            result = module.recover_saved_results(operation_id=operation, questions=questions,
                response_archive=archive, needed=needed, type_only_question_ids=type_only,
                replan_taxonomy=replan_taxonomy)
            recovered_parts.update(result['recovered_question_ids'])
            reasons.update({int(row["question_id"]): str(row["reason"]) for row in result["remaining"]})
        _, after_tags, _ = _load_tagging_candidates(db, ids, require_difficulty=True)
        after = _load_analysis_gaps(db, ids, data_root=data_root)
        type_remaining = {int(row['question_id']) for operation in operations
                          for row in repository.operation_summary(operation)['items']
                          if int(row['question_id']) in type_pending and row['tag_status'] not in {'succeeded', 'not_requested'}}
        from .knowledge_link_job import recover_knowledge_links
        from question_bank.services.intake_classification import recover_completion
        from question_bank.training_criteria.analysis import AnalysisRecoveryError
        link_job_id = source_job.id
        link_scope = set(ids) if source_job.job_type == 'question_bank_repair' else set()
        if source_job.job_type == 'tagging_sync':
            link_job = context.store.find_latest_job_by_payload(
                job_type='knowledge_link', payload_equals={'source_job_id': source_job.id, 'mode': 'missing_links'},
            )
            if link_job is not None:
                link_job_id = link_job.id
                link_scope = set(ids) & set(link_job.payload.get('question_ids', ()))
            elif (source_job.payload.get('link_authorization') or {}).get('confirmed') is True:
                link_scope = set(ids)
        try:
            link_recovery = recover_knowledge_links(context=context, source_job_id=link_job_id,
                question_bank_db_path=db, data_root=data_root, taxonomy_governance=taxonomy_governance)
            classification_recovery = recover_completion(db, data_root, ids, source_job_id=link_job_id,
                taxonomy_governance=taxonomy_governance)
        except AnalysisRecoveryError as exc:
            link_recovery = {"requests_sent": 0, "reused_saved_response": 0, "receive_failures": [],
                             "recovered_question_ids": []}
            classification_recovery = {"model_calls": 0, "results": [],
                "remaining": [{"question_id": qid, "reason": str(exc)} for qid in ids]}
        recovered_parts.update(link_recovery['recovered_question_ids'])
        recovered_parts.update(row['question_id'] for row in classification_recovery['results']
                               if row['state'] in {'matched', 'no_match'})
        for row in [*link_recovery['receive_failures'], *classification_recovery['remaining']]:
            reasons.setdefault(row['question_id'], row['reason'])
        completion = repair_preview(QuestionBankReadService(db, data_root=data_root), 'all', ids)
        complete = [q for q in ids if q in after_tags and after.get(q, {}).get("evidence_ready")
                    and after.get(q, {}).get("criteria_ready") and q not in type_remaining
                    and (q not in link_scope or completion['completion_by_question'].get(q, {}).get('workflow')
                         in {'complete', 'awaiting_classification'})]
        remaining = [q for q in ids if q not in complete]
        recovered = [q for q in complete if q in initial_pending or q in recovered_parts]
        for item in completion['items']:
            if item['id'] in remaining:
                reasons.setdefault(item['id'], item.get('attention_reason') or item.get('blocked_reason')
                                   or '题目仍有待处理资料。')
        remaining_details = [{"question_id": q, "reason": reasons.get(q) or
            "未找到可接收的完整原返回；本次未调用模型。"} for q in remaining]
        context.report(1, "本地恢复结束", f"本地恢复 {len(recovered)} 道，仍有 {len(remaining)} 道待处理；模型请求 0 次。")
        return {"outcome": "partial" if remaining else "complete", "model_calls": 0,
                "requested_count": len(ids), "recovered_count": len(recovered),
                "recovered_question_ids": recovered, "complete_question_ids": complete,
                "partially_recovered_question_ids": sorted(recovered_parts - set(complete)),
                "completion_summary": completion['completion_summary'],
                "failed_question_ids": remaining, "source_job_id": source_job.id,
                "failed_count": len(remaining), "remaining": remaining_details,
                "failures": [{"question_id": row['question_id'], 'category': 'local_recovery',
                              'message': row['reason']} for row in remaining_details],
                "link_recovery": link_recovery, "classification_recovery": classification_recovery, "retryable": False}


def run_tagging_sync_job(
    *,
    context: JobContext,
    question_bank_db_path: Path,
    ai_service_factory: TaggingFactory,
    taxonomy_governance: Any | None = None,
    batch_size: int = 20,
    data_root: Path | None = None,
) -> dict[str, object]:
    if context.payload.get("retry_relation_question_ids"):
        raise ValueError("knowledge relation generation has been retired")
    question_ids = _normalize_question_ids(context.payload.get("question_ids"))
    retry_evidence_question_ids = _normalize_retry_evidence_question_ids(
        context.payload.get("retry_evidence_question_ids"),
        requested_ids=question_ids,
    )
    force_retag_question_ids = _normalize_retry_evidence_question_ids(
        context.payload.get("force_retag_question_ids"),
        requested_ids=question_ids,
    )
    repair_type_ids = _normalize_retry_evidence_question_ids(
        context.payload.get('repair_type_question_ids'), requested_ids=question_ids)
    force_retag_question_ids = sorted(set(force_retag_question_ids) | set(repair_type_ids))
    db_path = Path(question_bank_db_path)
    lock_keys = [
        f"tagging-sync:{db_path.resolve(strict=False)}:{question_id}"
        for question_id in question_ids
    ]
    lock_keys.append(f"question-bank-analysis:{db_path.resolve(strict=False)}")
    with keyed_execution_locks(
        lock_keys,
        cancel_check=context.raise_if_cancelled,
        on_wait=lambda: context.report(0.01, "等待题库分析", "其他题库分析完成后继续；本任务尚未发送模型请求。"),
    ):
        return _run_tagging_sync_job_locked(
            context=context,
            question_bank_db_path=db_path,
            ai_service_factory=ai_service_factory,
            taxonomy_governance=taxonomy_governance,
            batch_size=batch_size,
            data_root=(None if data_root is None else Path(data_root)),
            question_ids=question_ids,
            retry_evidence_question_ids=retry_evidence_question_ids,
            force_retag_question_ids=force_retag_question_ids,
            repair_type_question_ids=repair_type_ids,
            curriculum_volume_id=str(
                context.payload.get("curriculum_volume_id") or ""
            ).strip(),
        )



def _run_tagging_sync_job_locked(**kwargs: Any) -> dict[str, object]:
    """Analyze each full-content identity once within the requested batch."""
    from question_bank.services.duplicate_analysis_copy_service import (
        copy_duplicate_analysis,
        exact_identity_map,
        link_exact_duplicate,
    )
    question_ids = kwargs["question_ids"]
    root = kwargs["data_root"]
    if root is None or len(question_ids) < 2:
        return _run_distinct_tagging_sync_job_locked(**kwargs)
    database = kwargs["question_bank_db_path"]
    input_failures: dict[int, str] = {}
    loaded_inputs = QuestionAnalysisInputLoader(db_path=database, data_root=root).load(
        question_ids, load_failures=input_failures,
        curriculum_volume_id=kwargs['curriculum_volume_id'],
    )
    with connect(database) as conn:
        identities = exact_identity_map(conn, data_root=root)
    groups: dict[str, list[int]] = {}
    for qid in question_ids:
        identity = identities.get(qid) if qid not in input_failures else None
        groups.setdefault(identity or f"unresolved:{qid}", []).append(qid)
    if all(len(group) == 1 for group in groups.values()):
        return _run_distinct_tagging_sync_job_locked(**kwargs)
    gaps = _load_analysis_gaps(database, question_ids, data_root=root,
                               curriculum_volume_id=kwargs["curriculum_volume_id"])
    _, complete_ids, _ = _load_tagging_candidates(database, question_ids,
        curriculum_volume_id=kwargs["curriculum_volume_id"])
    complete = set(complete_ids)
    type_only_copies = set()
    if kwargs["context"].payload.get("repair_missing_only"):
        current_tags = _load_tag_source_currentness(database, current_inputs=loaded_inputs)
        type_only_copies = {
            qid for qid in kwargs["repair_type_question_ids"]
            if qid in complete and all(gaps.get(qid, {}).values())
            and qid not in set(kwargs["retry_evidence_question_ids"])
            and current_tags.get(qid, True)
        }
    representatives: list[int] = []
    copies: dict[int, int] = {}
    for group in groups.values():
        representative = min(group, key=lambda qid: (
            -(int(qid in complete) + sum(gaps.get(qid, {}).values())), qid))
        representatives.append(representative)
        copies.update({qid: representative for qid in group if qid != representative})
    distinct = dict(kwargs, question_ids=representatives)
    for field in ("retry_evidence_question_ids", "force_retag_question_ids", "repair_type_question_ids"):
        requested = set(kwargs[field])
        distinct[field] = list(dict.fromkeys(copies.get(qid, qid) for qid in question_ids if qid in requested))
    result = _run_distinct_tagging_sync_job_locked(**distinct)
    successful = set(result.get("successful_question_ids", []))
    for target, source in copies.items():
        if source in successful:
            if target in type_only_copies:
                _copy_question_type_labels(database, source=source, target=target, data_root=root)
                continue
            with connect(database) as conn:
                link_exact_duplicate(conn, question_id=target, source_id=source, signature=identities[source], copy_tags=target not in complete)
            copy_duplicate_analysis(database, source_question_id=source,
                                    target_question_id=target, data_root=root)
    # Verify persisted products; a failed reuse stays a visible gap without an
    # extra paid request being silently appended to this batch.
    _, tagged_ids, _ = _load_tagging_candidates(database, list(copies),
        curriculum_volume_id=kwargs["curriculum_volume_id"])
    saved = _load_analysis_gaps(database, list(copies), data_root=root,
                                curriculum_volume_id=kwargs["curriculum_volume_id"])
    for target, source in copies.items():
        if source in successful and target in tagged_ids:
            result.setdefault("successful_question_ids", []).append(target)
        else:
            result.setdefault("failed_question_ids", []).append(target)
            source_failure = next((entry for entry in result.get("failures", []) if entry["question_id"] == source), None)
            result.setdefault("failures", []).append(dict(source_failure, question_id=target) if source_failure else
                _failure(target, "save", detail="相同题分析尚未完成，可补齐未完成题目。"))
        for product, flag in (("evidence", "evidence_ready"), ("criteria", "criteria_ready")):
            status = "succeeded" if saved.get(target, {}).get(flag) else "failed"
            result.setdefault(f"{product}_{status}_question_ids", []).append(target)
    for field in ("successful_question_ids", "failed_question_ids", "evidence_succeeded_question_ids",
                  "evidence_failed_question_ids", "criteria_succeeded_question_ids", "criteria_failed_question_ids"):
        members = set(result.get(field, []))
        result[field] = [qid for qid in question_ids if qid in members]
    not_sent = set(result.get('not_sent_question_ids', ()))
    if not_sent:
        result['not_sent_question_ids'] = [qid for qid in question_ids if copies.get(qid, qid) in not_sent]
        if result.get('stop_category') == 'channel_paused':
            result['channel_paused_count'] = len(result['not_sent_question_ids'])
    result["tagged_count"] = int(result.get("tagged_count", 0)) + sum(target in result["successful_question_ids"] and target not in complete for target in copies)
    result["skipped_complete_count"] = int(result.get("skipped_complete_count", 0)) + sum(target in complete and all(gaps.get(target, {}).values()) for target in copies)
    result.update(requested_count=len(question_ids),
                  complete_tagged_count=len(result["successful_question_ids"]),
                  failed_count=len(result["failed_question_ids"]),
                  evidence_count=len(result["evidence_succeeded_question_ids"]),
                  criteria_count=len(result["criteria_succeeded_question_ids"]))
    if result["failed_question_ids"] or result["evidence_failed_question_ids"] or result["criteria_failed_question_ids"]:
        result["outcome"] = "partial" if result["successful_question_ids"] else "failed"
        result["retryable"] = True
    return result


def _copy_question_type_labels(database: Path, *, source: int, target: int, data_root: Path) -> None:
    from question_bank.current_knowledge import CurrentKnowledgeResolver
    from question_bank.question_types import is_type_key
    from question_bank.services.question_write_service import sync_question_type_labels
    from question_bank.solution_evidence.part_assessments import load_profiles

    with connect(database) as conn:
        resolver = CurrentKnowledgeResolver.from_connection(conn)
        rows = conn.execute(
            "SELECT tag_type,tag_value FROM question_tags WHERE question_id=? ORDER BY id",
            (source,),
        ).fetchall()
        primary = next((str(row[1]) for row in rows
                        if row[0] == "knowledge_point" and is_type_key(row[1])), "")
        secondary = [str(row[1]) for row in rows if row[0] == "secondary_type"]
        profile = load_profiles(database, [target], connection=conn, data_root=data_root, verify_source=True).get(target, {})
        sync_question_type_labels(
            conn, target, primary, secondary, resolver, source="taxonomy",
            expected_evidence_version_id=str(profile.get("evidence_version_id") or "") if profile.get("available") else "",
            expected_release_id=resolver.release_id, data_root=data_root,
        )


def _run_distinct_tagging_sync_job_locked(
    *,
    context: JobContext,
    question_bank_db_path: Path,
    ai_service_factory: TaggingFactory,
    taxonomy_governance: Any | None,
    batch_size: int,
    data_root: Path | None,
    question_ids: list[int],
    retry_evidence_question_ids: list[int],
    force_retag_question_ids: list[int],
    repair_type_question_ids: list[int],
    curriculum_volume_id: str,
) -> dict[str, object]:
    size = max(1, min(int(batch_size), 50))
    db_path = Path(question_bank_db_path)
    context.raise_if_cancelled()
    setup_input_failures: dict[int, str] = {}
    try:
        analysis_gaps = _load_analysis_gaps(
            db_path,
            question_ids,
            data_root=data_root,
            curriculum_volume_id=curriculum_volume_id,
            verify_question_ids=force_retag_question_ids,
        )
        analysis_retry_ids = [
            question_id
            for question_id in question_ids
            if not (
                analysis_gaps.get(question_id, {}).get("evidence_ready")
                and analysis_gaps.get(question_id, {}).get("criteria_ready")
            )
        ]
        requested_force_ids = (
            set(retry_evidence_question_ids)
            | set(analysis_retry_ids)
            | set(force_retag_question_ids)
        )
        verify_tag_sources = (
            data_root is not None and taxonomy_governance is not None
        )
        contexts, complete_ids, unavailable_ids = _load_tagging_candidates(
            db_path,
            question_ids,
            curriculum_volume_id=curriculum_volume_id,
            force_question_ids=requested_force_ids,
            include_complete_contexts=verify_tag_sources,
            require_difficulty=bool(context.payload.get('repair_missing_only')),
        )
        stale_tag_ids: set[int] = set()
        if verify_tag_sources and complete_ids:
            verification_contexts = {
                question_id: contexts[question_id]
                for question_id in complete_ids
                if question_id in contexts
            }
            verification_contracts, _ = _plan_taxonomy(
                None,
                taxonomy_governance,
                contexts=verification_contexts,
            )
            loader = QuestionAnalysisInputLoader(
                db_path=db_path,
                data_root=Path(data_root),
            )
            current_inputs = loader.load(
                complete_ids,
                taxonomy_contracts=verification_contracts,
                curriculum_volume_id=curriculum_volume_id,
                load_failures=setup_input_failures,
            )
            source_current = _load_tag_source_currentness(
                db_path,
                current_inputs=current_inputs,
            )
            stale_tag_ids = {
                question_id
                for question_id, current in source_current.items()
                if not current
            }
            if stale_tag_ids or setup_input_failures:
                complete_ids = [
                    question_id
                    for question_id in complete_ids
                    if question_id not in stale_tag_ids
                    and question_id not in setup_input_failures
                ]
            unavailable_ids.extend(setup_input_failures)
            complete_set_after_source_check = set(complete_ids)
            # 跨册题型补齐：仅题型候选范围换成全初中已发布小节，
            # 其他上下文字段不变。
            junior_type_ids = {
                int(value)
                for value in context.payload.get("junior_type_question_ids") or []
            }
            contexts = {
                question_id: (
                    replace(tagging_context, type_candidate_scope="junior")
                    if question_id in junior_type_ids else tagging_context
                )
                for question_id, tagging_context in contexts.items()
                if (
                    question_id not in setup_input_failures
                    and (
                        question_id not in complete_set_after_source_check
                        or question_id in requested_force_ids
                    )
                )
            }
    except Exception as exc:
        raise RuntimeError(f"tagging sync input setup failed ({type(exc).__name__})") from None
    failures = [
        _failure(question_id, "validation", reason_code=setup_input_failures.get(question_id, "question_not_found"))
        for question_id in unavailable_ids
    ]
    type_only_ids = {
        qid for qid in repair_type_question_ids
        if context.payload.get("repair_missing_only") and qid in set(complete_ids)
        and analysis_gaps.get(qid, {}).get("evidence_ready")
        and analysis_gaps.get(qid, {}).get("criteria_ready")
        and qid not in set(retry_evidence_question_ids)
    }
    complete_ids = [qid for qid in complete_ids if qid not in set(force_retag_question_ids)]
    successful_ids = list(complete_ids)
    tagged_count = 0
    pending_ids = [item for item in question_ids if item in contexts]
    complete_set = set(complete_ids)
    evidence_retry_set = set(retry_evidence_question_ids)
    evidence_retry_set.update(analysis_retry_ids)
    force_retag_set = set(force_retag_question_ids) | stale_tag_ids
    evidence_only_ids = [
        item
        for item in pending_ids
        if (
            item in evidence_retry_set
            and item in complete_set
            and item not in force_retag_set
        )
    ]
    normal_pending_ids = [
        item for item in pending_ids if item not in set(evidence_only_ids)
    ]
    total_batches = max(1, (len(pending_ids) + size - 1) // size)
    try:
        ai_service = ai_service_factory() if pending_ids else None
    except Exception as exc:
        raise RuntimeError(f"tagging sync model setup failed ({type(exc).__name__})") from None
    write_service = QuestionBankWriteService(
        db_path,
        data_root=(data_root or db_path.parent),
    )
    governance = taxonomy_governance
    taxonomy_revision = 0
    knowledge_graph_release_id = ""
    taxonomy_contracts: dict[int, QuestionTaxonomySnapshot] = {}
    if ai_service is not None:
        if governance is None and isinstance(ai_service, AITaggingService):
            governance = ai_service.taxonomy_governance
        taxonomy_contracts, taxonomy_revision = _plan_taxonomy(
            ai_service,
            governance,
            contexts=contexts,
        )
        knowledge_graph_release_id = _planned_graph_release_id(
            taxonomy_contracts
        )
    if (
        pending_ids
        and data_root is not None
        and isinstance(ai_service, AITaggingService)
    ):
        return _run_unified_tagging_analysis(
            context=context,
            db_path=db_path,
            data_root=data_root,
            ai_service=ai_service,
            pending_ids=pending_ids,
            evidence_only_ids=evidence_only_ids,
            type_only_ids=type_only_ids,
            complete_ids=complete_ids,
            unavailable_ids=unavailable_ids,
            taxonomy_contracts=taxonomy_contracts,
            taxonomy_revision=taxonomy_revision,
            knowledge_graph_release_id=knowledge_graph_release_id,
            requested_ids=question_ids,
            retry_evidence_question_ids=retry_evidence_question_ids,
            force_retag_question_ids=force_retag_question_ids,
            taxonomy_governance=governance,
            analysis_gaps=analysis_gaps,
            curriculum_volume_id=curriculum_volume_id,
            input_load_failures=setup_input_failures,
        )
    if type_only_ids:
        failures.extend(_failure(question_id, "quality") for question_id in type_only_ids)
        pending_ids = [qid for qid in pending_ids if qid not in type_only_ids]
        normal_pending_ids = [qid for qid in normal_pending_ids if qid not in type_only_ids]
    if evidence_only_ids:
        # Evidence-only retry is available only through the combined-v3 path.
        # Fail closed here so an already-successful tag projection is never
        # rewritten by the legacy tag-only implementation.
        failures.extend(_failure(question_id, "evidence") for question_id in evidence_only_ids)
        pending_ids = normal_pending_ids
        total_batches = max(1, (len(pending_ids) + size - 1) // size)
    proposal_ids: list[str] = []
    proposal_keys: set[str] = set()
    review_question_ids: list[int] = []
    retrieval_miss_count = 0
    retrieval_miss_question_ids: list[int] = []
    generation_id = f"tagging-sync:{context.job_id}:legacy"
    observation_sequences = _allocate_observation_sequences(
        governance,
        generation_id=generation_id,
        question_ids=normal_pending_ids,
    )

    batch_context = (
        write_service.tag_analysis_batch() if pending_ids else nullcontext()
    )
    with batch_context:
        context.report(0.05, "tagging_sync", "loading")
        for batch_index, start in enumerate(range(0, len(pending_ids), size)):
            context.raise_if_cancelled()
            batch_ids = pending_ids[start : start + size]
            context.report(
                0.1 + (0.75 * batch_index / total_batches),
                "tagging_sync",
                f"batch {batch_index + 1}/{total_batches}",
            )
            try:
                assert ai_service is not None
                results = ai_service.analyze_questions(
                    {question_id: contexts[question_id] for question_id in batch_ids},
                    taxonomy_contracts={
                        question_id: taxonomy_contracts[question_id]
                        for question_id in batch_ids
                        if question_id in taxonomy_contracts
                    },
                    progress_callback=None,
                    request_callback=None,
                    allow_batch_fallback=True,
                    quality_retry_limit=1,
                    enable_review=False,
                )
            except Exception as exc:
                context.raise_if_cancelled()
                category = classify_tagging_error(exc)
                failures.extend(
                    _failure(question_id, category) for question_id in batch_ids
                )
                continue
            context.raise_if_cancelled()
            for question_id in batch_ids:
                context.raise_if_cancelled()
                result = results.get(question_id)
                if result is None:
                    failures.append(_failure(question_id, "validation"))
                    continue
                retrieval_misses = getattr(result, "retrieval_misses", [])
                if isinstance(retrieval_misses, list) and retrieval_misses:
                    retrieval_miss_count += len(retrieval_misses)
                    if question_id not in retrieval_miss_question_ids:
                        retrieval_miss_question_ids.append(question_id)
                if not is_auto_saveable_result(result):
                    failures.append(_result_failure(question_id, result))
                    continue
                persisted_proposals: list[dict[str, Any]] = []
                if result.proposals or result.quality_status == "needs_review":
                    if governance is None:
                        failures.append(_failure(question_id, "save"))
                        continue
                    try:
                        assert result.analysis is not None
                        persisted_proposals = _persist_proposals(
                            governance,
                            result,
                            question_id=question_id,
                            job_id=context.job_id,
                            expected_revision=int(result.taxonomy_revision or 0),
                            knowledge_graph_release_id=knowledge_graph_release_id,
                            taxonomy_contract=taxonomy_contracts.get(
                                question_id, {}
                            ),
                        )
                    except Exception:
                        failures.append(_failure(question_id, "save"))
                        continue
                    for item in persisted_proposals:
                        proposal_key = _proposal_key(item)
                        if proposal_key in proposal_keys:
                            continue
                        proposal_keys.add(proposal_key)
                        proposal_id = _proposal_id(item)
                        if proposal_id:
                            proposal_ids.append(proposal_id)
                    if question_id not in review_question_ids:
                        review_question_ids.append(question_id)
                try:
                    assert result.analysis is not None
                    saved = write_service.save_tag_analysis(
                        question_id,
                        result.analysis,
                        model_name=result.model_name,
                        confidence=result.analysis.confidence,
                        taxonomy_governance=governance,
                    )
                except Exception:
                    saved = False
                if not saved:
                    failures.append(_failure(question_id, "save"))
                    continue
                try:
                    _record_successful_observation(
                        governance,
                        question_id=question_id,
                        generation_id=generation_id,
                        proposal_ids=[
                            proposal_id
                            for item in persisted_proposals
                            if (proposal_id := _proposal_id(item))
                        ],
                        taxonomy_revision=int(result.taxonomy_revision or 0),
                        graph_release_id=knowledge_graph_release_id,
                        allocated=observation_sequences,
                    )
                except Exception:
                    # Same rule as the combined path: the tag is already
                    # saved, so an audit-registration failure is logged but
                    # never marks the question as failed.
                    LOGGER.warning(
                        "observation registration failed for question %s",
                        question_id,
                        exc_info=True,
                    )
                tagged_count += 1
                successful_ids.append(question_id)

    failed_ids = [int(item["question_id"]) for item in failures]
    successful_ids = [item for item in question_ids if item in set(successful_ids)]
    evidence_succeeded_ids = [
        question_id
        for question_id in successful_ids
        if analysis_gaps.get(question_id, {}).get("evidence_ready")
    ]
    criteria_succeeded_ids = [
        question_id
        for question_id in successful_ids
        if analysis_gaps.get(question_id, {}).get("criteria_ready")
    ]
    criteria_failed_ids = [
        question_id
        for question_id in successful_ids
        if not analysis_gaps.get(question_id, {}).get("criteria_ready")
    ]
    if failures:
        outcome = "partial" if successful_ids else "failed"
    else:
        outcome = "complete"
    context.report(1.0, "tagging_sync", outcome)
    return {
        "outcome": outcome,
        "requested_count": len(question_ids),
        "skipped_complete_count": len(complete_ids),
        "tagged_count": tagged_count,
        "failed_count": len(failed_ids),
        "successful_question_ids": successful_ids,
        "failed_question_ids": failed_ids,
        "complete_tagged_count": len(successful_ids),
        "failures": failures,
        "taxonomy_revision": taxonomy_revision,
        "knowledge_graph_release_id": knowledge_graph_release_id,
        "retrieval_miss_count": retrieval_miss_count,
        "retrieval_miss_question_ids": retrieval_miss_question_ids,
        "review_count": len(proposal_keys),
        "review_question_ids": review_question_ids,
        "proposal_ids": proposal_ids,
        "evidence_succeeded_question_ids": evidence_succeeded_ids,
        "evidence_failed_question_ids": list(evidence_only_ids),
        "evidence_count": len(evidence_succeeded_ids),
        "criteria_succeeded_question_ids": criteria_succeeded_ids,
        "criteria_failed_question_ids": criteria_failed_ids,
        "criteria_count": len(criteria_succeeded_ids),
        "analysis_contract": "legacy-tag-only",
        "retryable": any(
            str(item["category"]) in _RETRYABLE_CATEGORIES for item in failures
        ),
    }


def _run_unified_tagging_analysis(
    *,
    context: JobContext,
    db_path: Path,
    data_root: Path,
    ai_service: AITaggingService,
    pending_ids: list[int],
    evidence_only_ids: list[int],
    type_only_ids: set[int],
    complete_ids: list[int],
    unavailable_ids: list[int],
    taxonomy_contracts: Mapping[int, Mapping[str, Any]],
    taxonomy_revision: int,
    knowledge_graph_release_id: str,
    requested_ids: list[int],
    retry_evidence_question_ids: list[int],
    taxonomy_governance: Any | None,
    analysis_gaps: Mapping[int, Mapping[str, bool]],
    curriculum_volume_id: str,
    input_load_failures: Mapping[int, str] | None = None,
    force_retag_question_ids: Collection[int] = (),
) -> dict[str, object]:
    """Run the production tagging entry through combined-v3 once per batch."""

    context.raise_if_cancelled()
    loader = QuestionAnalysisInputLoader(db_path=db_path, data_root=data_root)
    load_failures = dict(input_load_failures or {})
    loaded_by_id = {
        question.question_id: question
        for question in loader.load(
            pending_ids,
            taxonomy_contracts=taxonomy_contracts,
            curriculum_volume_id=curriculum_volume_id,
            load_failures=load_failures,
        )
    }
    for question_id, question in list(loaded_by_id.items()):
        if not question.has_required_images:
            load_failures[question_id] = 'missing_question_image'
            del loaded_by_id[question_id]
    input_failures: list[dict[str, object]] = [
        _failure(question_id, "validation", reason_code=load_failures.get(question_id, "question_not_found"))
        for question_id in dict.fromkeys([*unavailable_ids, *load_failures])
    ]
    if not loaded_by_id:
        failed_ids = [int(item["question_id"]) for item in input_failures]
        outcome = "partial" if complete_ids else "failed"
        context.report(1.0, "tagging_sync", outcome)
        return {
            "outcome": outcome,
            "requested_count": len(requested_ids),
            "skipped_complete_count": len(complete_ids),
            "tagged_count": 0,
            "failed_count": len(failed_ids),
            "successful_question_ids": list(complete_ids),
            "failed_question_ids": failed_ids,
            "complete_tagged_count": len(complete_ids),
            "failures": input_failures,
            "taxonomy_revision": taxonomy_revision,
            "knowledge_graph_release_id": knowledge_graph_release_id,
            "retrieval_miss_count": 0,
            "retrieval_miss_question_ids": [],
            "review_count": 0,
            "review_question_ids": [],
            "proposal_ids": [],
            "evidence_count": 0,
            "evidence_succeeded_question_ids": [],
            "evidence_failed_question_ids": failed_ids,
            "criteria_count": 0,
            "criteria_succeeded_question_ids": [],
            "criteria_failed_question_ids": failed_ids,
            "retryable": False,
        }
    context.report(0.1, "tagging_sync", "combined-v3")
    protocol_adapter = ai_service._protocol_adapter()
    archive = AnalysisResponseArchive(data_root)
    gateway = CancellationAwareGateway(
        OpenAICombinedAnalysisGateway(
            protocol_adapter=protocol_adapter,
            model_name=ai_service.model,
            max_auto_retries=(0 if context.payload.get('repair_missing_only') else combined_analysis_retry_budget(ai_service)),
            response_archive=archive,
            type_only_question_ids=type_only_ids,
            deferred_links=True,
            repair_budget=1,
        ),
        context,
    )
    mapping_repository = CurrentFineTermResolver.from_active_database(db_path)
    tag_write_service = QuestionBankWriteService(db_path, data_root=data_root)
    tag_writer = ExistingTagProjectionWriter(
        write_service=tag_write_service,
        tagging_service=ai_service,
        fill_missing_only=bool(context.payload.get('repair_missing_only')),
        allow_classification_gaps=((context.payload.get('link_authorization') or {}).get('completion_version') == 1
                                  or context.payload.get('intake_completion') is True),
    )
    evidence_writer = SolutionEvidenceProjectionWriter(
        mapping_repository=mapping_repository,
        evidence_repository=SolutionEvidenceRepository(db_path),
        taxonomy_governance=(
            taxonomy_governance or ai_service.taxonomy_governance
        ),
    )
    criterion_module = TrainingCriterionModule(db_path)
    repository = CombinedAnalysisRepository(db_path)
    module = CombinedQuestionAnalysisModule(
        repository=repository,
        gateway=gateway,
        tag_writer=tag_writer,
        evidence_writer=evidence_writer,
        criterion_module=criterion_module,
        repair_missing_only=bool(context.payload.get('repair_missing_only')),
        question_type_writer=BankQuestionTypeSuggestionWriter(
            write_service=tag_write_service,
        ),
    )
    explicit_evidence_retry_set = set(retry_evidence_question_ids)
    evidence_only_set = set(evidence_only_ids) | explicit_evidence_retry_set
    complete_set = set(complete_ids)
    work_items: list[QuestionAnalysisWorkItem] = []
    tag_only_set: set[int] = set()
    for question_id in pending_ids:
        question = loaded_by_id.get(question_id)
        if question is None:
            continue
        gap = analysis_gaps.get(question_id, {})
        evidence_ready = bool(gap.get("evidence_ready"))
        criteria_ready = bool(gap.get("criteria_ready"))
        # 补齐只重做未就绪的投影。判定点过期、缺失或失败时必须再走模型；
        # 仅用已存解题证据本地发布会跳过发送，且过期判定点会写失败。
        analyze_tag = (
            question_id not in complete_set
            and question_id not in set(evidence_only_ids)
        )
        analyze_evidence = (
            question_id in evidence_only_set
            or not evidence_ready
            or not criteria_ready
        )
        if analyze_tag and not analyze_evidence:
            tag_only_set.add(question_id)
        work_items.append(
            QuestionAnalysisWorkItem(
                question=question,
                analyze_tag=analyze_tag,
                analyze_solution_evidence=analyze_evidence,
                publish_saved_criterion=False,
                tag_persistence="question_types" if question_id in type_only_ids else "full",
            )
        )

    source_job_id = context.payload.get("retry_of_job_id")
    blockers = set()
    saved_returns = {}
    if source_job_id:
        source_job = context.store.get_job(source_job_id)
        if source_job and source_job.job_type == "tagging_sync":
            records = [row for operation in repository.operation_ids(f"tagging-sync:{source_job_id}")
                       for row in archive.records(operation)]
            work_items, saved_returns = prepare_saved_analysis_retry(work_items, records)
            blockers = set(source_job.result.get("first_batch_pending_ids", ()))
            if not blockers and source_job.result.get("stop_category") == "first_batch_rejected":
                blockers = set(source_job.result.get("failed_question_ids", ())) - set(source_job.result.get("not_sent_question_ids", ()))
            blockers -= {qid for qid in complete_ids if analysis_gaps.get(qid, {}).get("criteria_ready")
                         and qid not in pending_ids}
    analysis_total = sum(item.projection is not None for item in work_items)

    def analysis_progress(update: Mapping[str, Any]) -> None:
        processed = min(
            analysis_total,
            max(0, int(update.get("processed_questions") or 0)),
        )
        fraction = processed / max(analysis_total, 1)
        context.report(
            0.1 + 0.72 * fraction,
            "tagging_sync",
            f"AI 分析已处理 {processed}/{analysis_total} 道题",
        )

    operation_id = f"tagging-sync:{context.job_id}"
    if context.job_type == "question_bank_repair":
        operation_id += f":volume:{curriculum_volume_id or 'unassigned'}"
    tag_request_ids = [
        item.question.question_id for item in work_items if item.analyze_tag
    ]
    tag_request_set = set(tag_request_ids)
    observation_sequences = _allocate_observation_sequences(
        taxonomy_governance or ai_service.taxonomy_governance,
        generation_id=operation_id,
        question_ids=tag_request_ids,
    )
    batch_context = (
        tag_write_service.tag_analysis_batch()
        if tag_request_ids
        else nullcontext()
    )
    with batch_context:
        workflow = module.analyze_work_items(
            operation_id=operation_id,
            work_items=work_items,
            progress_callback=analysis_progress,
            first_batch_retry_ids=blockers,
            saved_returns=saved_returns,
        )
    stop_category = str(workflow.get('stop_category') or '')
    not_sent = set(workflow.get('not_sent_question_ids', ()))
    items = {
        int(item["question_id"]): item
        for item in workflow.get("items", [])
        if isinstance(item, Mapping)
    }
    criterion_audits = [
        workflow.get("criterion_audit", {"items": []})
    ]
    question_projection_audits = workflow.get(
        "question_projection_audits",
        {},
    )
    failures = list(input_failures)
    tag_success = list(complete_ids)
    notes: list[dict[str, Any]] = []
    newly_tagged: list[int] = []
    evidence_success: list[int] = []
    evidence_failed: list[int] = []
    criterion_success: list[int] = []
    criterion_failed: list[int] = []
    criterion_review: list[int] = []
    criterion_audit_by_id = {
        int(item["question_id"]): item
        for audit in criterion_audits
        for item in audit.get("items", [])
        if isinstance(item, Mapping) and int(item.get("question_id") or 0) > 0
    }
    for question_id in pending_ids:
        if question_id in not_sent:
            category = stop_category if stop_category in {'channel_paused', 'cancelled', 'first_batch_rejected'} else 'not_sent'
            failures.append(_failure(question_id, category))
            continue
        item = items.get(question_id)
        if item is None:
            if not any(int(entry["question_id"]) == question_id for entry in failures):
                failures.append(_failure(question_id, "validation"))
            evidence_failed.append(question_id)
            continue
        if question_id in tag_request_set:
            if str(item.get("tag_status")) == "succeeded":
                question_audit = (
                    question_projection_audits.get(question_id, {})
                    if isinstance(question_projection_audits, Mapping)
                    else {}
                )
                try:
                    _record_successful_observation(
                        taxonomy_governance or ai_service.taxonomy_governance,
                        question_id=question_id,
                        generation_id=operation_id,
                        proposal_ids=[
                            proposal_id
                            for proposal in question_audit.get("proposals", [])
                            if isinstance(proposal, Mapping)
                            and (proposal_id := _proposal_id(proposal))
                        ],
                        taxonomy_revision=taxonomy_revision,
                        graph_release_id=knowledge_graph_release_id,
                        allocated=observation_sequences,
                    )
                except Exception:
                    # Observation registration is an audit projection. The tag
                    # itself is already persisted; the re-verification below
                    # re-reads the question-bank truth, so a registration
                    # failure must not mark this question as failed.
                    LOGGER.warning(
                        "observation registration failed for question %s",
                        question_id,
                        exc_info=True,
                    )
                tag_success.append(question_id)
                newly_tagged.append(question_id)
                type_note = str(item.get("type_note") or "").strip()
                if type_note:
                    notes.append({"question_id": question_id, "message": type_note})
                for quality_note in question_audit.get('quality_notes', []):
                    if str(quality_note).strip():
                        notes.append({'question_id': question_id, 'message': str(quality_note)})
            else:
                category = _combined_public_category(
                    str(item.get("tag_error_category") or "")
                )
                failures.append(
                    _failure(
                        question_id,
                        category,
                        detail=str(item.get("tag_error_detail") or ""),
                    )
                )
        if question_id not in tag_only_set:
            if str(item.get("criteria_status")) == "succeeded":
                evidence_success.append(question_id)
            else:
                evidence_failed.append(question_id)
                if not any(
                    int(entry["question_id"]) == question_id
                    for entry in failures
                ):
                    category = str(item.get("criteria_error_category") or "")
                    failures.append(_failure(
                        question_id,
                        category if category in _PUBLIC_FAILURE_MESSAGES else "evidence",
                        detail=str(item.get("criteria_error_detail") or ""),
                    ))
        criterion_status = str(
            criterion_audit_by_id.get(question_id, {}).get("status")
            or "not_requested"
        )
        if criterion_status == "succeeded":
            criterion_success.append(question_id)
        elif criterion_status == "needs_review":
            criterion_review.append(question_id)
        elif criterion_status == "failed":
            criterion_failed.append(question_id)
            if not any(
                int(entry["question_id"]) == question_id
                and str(entry.get("category") or "") == "training_criteria"
                for entry in failures
            ):
                failures.append(_failure(question_id, "training_criteria"))
        elif (
            question_id in tag_only_set
            and not analysis_gaps.get(question_id, {}).get("criteria_ready")
        ):
            criterion_failed.append(question_id)
            if not any(
                int(entry["question_id"]) == question_id
                and str(entry.get("category") or "") == "training_criteria"
                for entry in failures
            ):
                failures.append(_failure(question_id, "training_criteria"))
    # The workflow ledger is an execution record, not the question-bank truth.
    # A process restart, an old child-operation row, or a projection writer
    # failure can leave it saying "succeeded" while the teacher-visible row is
    # absent.  Re-read all three projections before publishing terminal counts.
    _, persisted_tag_ids, _ = _load_tagging_candidates(
        db_path,
        requested_ids,
        curriculum_volume_id="",
    )
    persisted_gaps = _load_analysis_gaps(
        db_path,
        requested_ids,
        data_root=data_root,
        curriculum_volume_id=curriculum_volume_id,
        verify_question_ids=force_retag_question_ids,
    )
    persisted_source_current = _load_tag_source_currentness(
        db_path,
        current_inputs=tuple(loaded_by_id.values()),
    )
    persisted_tag_set = {
        question_id
        for question_id in persisted_tag_ids
        if persisted_source_current.get(question_id, True)
        and question_id not in load_failures
    }
    persisted_evidence_set = {
        question_id
        for question_id, gap in persisted_gaps.items()
        if gap.get("evidence_ready")
    }
    persisted_criterion_set = {
        question_id
        for question_id, gap in persisted_gaps.items()
        if gap.get("criteria_ready")
    }
    claimed_new_tag_ids = {
        question_id
        for question_id in tag_request_set
        if str(items.get(question_id, {}).get("tag_status")) == "succeeded"
    }
    reception_failures = {int(row['question_id']) for row in failures
                          if row['category'] in {'missing_result', 'result_validation'}}
    for question_id in requested_ids:
        if question_id in not_sent or question_id in reception_failures:
            continue
        if question_id not in persisted_tag_set and not any(
            int(entry["question_id"]) == question_id
            for entry in failures
        ):
            failures.append(_failure(question_id, "save"))
        if question_id not in persisted_evidence_set and not any(
            int(entry["question_id"]) == question_id
            and str(entry.get("category") or "") == "evidence"
            for entry in failures
        ):
            failures.append(_failure(question_id, "evidence"))
        if question_id not in persisted_criterion_set and not any(
            int(entry["question_id"]) == question_id
            and str(entry.get("category") or "") == "training_criteria"
            for entry in failures
        ):
            failures.append(_failure(question_id, "training_criteria"))

    successful_ids = [
        item for item in requested_ids if item in persisted_tag_set
    ]
    newly_tagged = [
        item
        for item in requested_ids
        if item in claimed_new_tag_ids and item in persisted_tag_set
    ]
    evidence_success = [
        item for item in requested_ids if item in persisted_evidence_set
    ]
    evidence_failed = [
        item for item in requested_ids if item not in persisted_evidence_set
    ]
    criterion_review_set = set(criterion_review) & persisted_criterion_set
    criterion_review = [
        item for item in requested_ids if item in criterion_review_set
    ]
    criterion_success = [
        item
        for item in requested_ids
        if item in persisted_criterion_set and item not in criterion_review_set
    ]
    criterion_failed = [
        item for item in requested_ids if item not in persisted_criterion_set
    ]
    failed_set = {
        int(item["question_id"]) for item in failures
    } | set(evidence_failed) | set(criterion_failed)
    failed_ids = [item for item in requested_ids if item in failed_set]
    audits = dict(workflow.get("projection_audit") or {})
    if (
        failures
        or evidence_failed
        or criterion_failed
        or criterion_review
    ):
        outcome = "partial" if successful_ids or evidence_success else "failed"
    else:
        outcome = "complete"
    if not_sent:
        reason = {'channel_paused': '渠道连续出错，已暂停。',
                  'first_batch_rejected': '首批分析未通过校验。'}.get(stop_category, '任务已停止。')
        context.report(1.0, 'tagging_sync', f'{reason}{len(not_sent)} 道题未发送，可以继续补齐。')
    else:
        context.report(1.0, 'tagging_sync', outcome)
    return {
        "outcome": outcome,
        "requested_count": len(requested_ids),
        "skipped_complete_count": len(complete_ids),
        "tagged_count": len(newly_tagged),
        "failed_count": len(failed_ids),
        "successful_question_ids": successful_ids,
        "failed_question_ids": failed_ids,
        "complete_tagged_count": len(successful_ids),
        "failures": failures,
        "taxonomy_revision": taxonomy_revision,
        "knowledge_graph_release_id": knowledge_graph_release_id,
        "retrieval_miss_count": len(audits["retrieval_misses"]),
        "retrieval_miss_question_ids": audits["retrieval_miss_question_ids"],
        "review_count": len(audits["proposals"]),
        "review_question_ids": audits["proposal_question_ids"],
        "proposal_ids": [
            proposal_id
            for item in audits["proposals"]
            if (proposal_id := _proposal_id(item))
        ],
        "evidence_secondary_match_count": len(audits["secondary_matches"]),
        "evidence_succeeded_question_ids": evidence_success,
        "evidence_failed_question_ids": evidence_failed,
        "evidence_count": len(evidence_success),
        "criteria_succeeded_question_ids": criterion_success,
        "criteria_failed_question_ids": criterion_failed,
        "criteria_needs_review_question_ids": criterion_review,
        "criteria_count": len(criterion_success),
        "criteria_needs_review_count": len(criterion_review),
        "analysis_contract": "combined-v3",
        'channel_paused_count': len(not_sent) if stop_category == 'channel_paused' else 0,
        'not_sent_question_ids': sorted(not_sent),
        'stop_category': stop_category,
        'first_batch_pending_ids': workflow.get('first_batch_pending_ids', []),
        "notes": notes,
        "retryable": bool(
            failures or evidence_failed or criterion_failed
        ),
    }


def _combined_public_category(category: str) -> str:
    normalized = str(category or "").strip().casefold()
    if normalized in {"tag_validation", "validation"}:
        return "quality"
    if normalized == "missing_image":
        return "missing_image"
    if normalized in {"training_criteria", "criterionqualityerror"}:
        return "training_criteria"
    if normalized in _PUBLIC_FAILURE_MESSAGES:
        return normalized
    return "unknown"


def _normalize_question_ids(value: object) -> list[int]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray)):
        raise ValueError("question_ids must be a list")
    result: list[int] = []
    seen: set[int] = set()
    for raw in value:
        try:
            question_id = int(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError("question_ids must contain integers") from exc
        if question_id <= 0:
            raise ValueError("question_ids must contain positive integers")
        if question_id not in seen:
            seen.add(question_id)
            result.append(question_id)
    if not result:
        raise ValueError("question_ids must not be empty")
    if len(result) > 500:
        raise ValueError("question_ids exceeds the batch limit")
    return result


def _normalize_retry_evidence_question_ids(
    value: object,
    *,
    requested_ids: Sequence[int],
) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, Sequence) or isinstance(
        value,
        (str, bytes, bytearray),
    ):
        raise ValueError("retry_evidence_question_ids must be a list")
    if not value:
        return []
    normalized = _normalize_question_ids(value)
    requested = set(int(item) for item in requested_ids)
    if any(question_id not in requested for question_id in normalized):
        raise ValueError(
            "retry_evidence_question_ids must be a subset of question_ids"
        )
    return normalized


def _load_tagging_candidates(
    db_path: Path,
    question_ids: list[int],
    *,
    curriculum_volume_id: str = "",
    force_question_ids: set[int] | None = None,
    include_complete_contexts: bool = False,
    require_difficulty: bool = False,
) -> tuple[dict[int, TaggingContext], list[int], list[int]]:
    placeholders = ",".join("?" for _ in question_ids)
    with connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT q.id, q.question_text, q.answer_text, q.question_number, q.difficulty,
                   q.question_type, q.has_images, q.is_deleted,
                   p.grade, p.semester, p.textbook_version,
                   p.exam_type, p.district
            FROM questions q
            LEFT JOIN papers p ON p.id = q.paper_id
            WHERE q.id IN ({placeholders})
            """,
            question_ids,
        ).fetchall()
        tag_rows = conn.execute(
            f"""
            SELECT question_id, tag_type, tag_value FROM question_tags
            WHERE question_id IN ({placeholders})
              AND COALESCE(tag_value, '') <> ''
            ORDER BY question_id ASC, id ASC
            """,
            question_ids,
        ).fetchall()
        # A valid mathematical analysis may still need the separately authorized
        # ability classification. Its saved source identity prevents a second A.
        from question_bank.services.intake_classification import markers
        intake_marks = markers(conn, question_ids)
        core_classification_pending = {qid for qid, fields in intake_marks.items()
            if (record := fields.get(('ability', ''))) and conn.execute(
                """SELECT 1 FROM question_analysis_items
                   WHERE question_id=:qid AND source_content_hash=:source AND tag_status='succeeded'
                   UNION ALL
                   SELECT 1 FROM question_solution_evidence_versions
                   WHERE question_id=:qid AND source_content_hash=:source AND source_kind='combined_model'
                     AND status IN ('proposed','approved')
                     AND (source_reference LIKE 'deferred-linked:%' OR source_reference LIKE 'deferred:%')
                   LIMIT 1""", {'qid': qid, 'source': record.get('source_hash')}).fetchone()}
    rows_by_id = {int(row["id"]): row for row in rows}
    tag_types: dict[int, set[str]] = {}
    derived_pending: set[int] = set()
    for row in tag_rows:
        question_id = int(row["question_id"])
        tag_type = str(row["tag_type"])
        tag_types.setdefault(question_id, set()).add(tag_type)
        if (
            tag_type == "tag_status"
            and str(row["tag_value"] or "").strip() == DERIVED_PENDING_STATUS
        ):
            derived_pending.add(question_id)
    from question_bank.solution_evidence.repository import (
        load_evidence_parts_for_tagging,
    )

    forced = force_question_ids or set()
    ready = set()
    for qid, row in rows_by_id.items():
        if row['is_deleted']:
            continue
        try:
            difficulty_ready = 1 <= float(row['difficulty'] or '') <= 10
        except (TypeError, ValueError):
            difficulty_ready = False
        seen = tag_types.get(qid, set())
        if (not require_difficulty or difficulty_ready) and ('ability' in seen or qid in core_classification_pending) and analysis_ownership_satisfied(
                seen, derived_pending=qid in derived_pending):
            ready.add(qid)
    context_ids = [qid for qid in question_ids if qid in rows_by_id and not rows_by_id[qid]['is_deleted']
                   and (qid not in ready or qid in forced or include_complete_contexts)]
    evidence_parts_by_question = load_evidence_parts_for_tagging(db_path, context_ids) if context_ids else {}
    contexts: dict[int, TaggingContext] = {}
    complete: list[int] = []
    unavailable: list[int] = []
    for question_id in question_ids:
        row = rows_by_id.get(question_id)
        if row is None or bool(row["is_deleted"]):
            unavailable.append(question_id)
            continue
        # 新口径：能力标签在位 + 归属就绪（判定点关联派生或 derived_pending 标记）。
        if question_id in ready:
            complete.append(question_id)
            if question_id not in forced and not include_complete_contexts:
                continue
        contexts[question_id] = TaggingContext(
            question_text=str(row["question_text"] or ""),
            answer_text=str(row["answer_text"] or ""),
            question_number=str(row["question_number"] or ""),
            question_type=str(row["question_type"] or ""),
            grade=str(row["grade"] or ""),
            semester=str(row["semester"] or ""),
            textbook_version=str(row["textbook_version"] or ""),
            curriculum_volume_id=curriculum_volume_id,
            exam_type=str(row["exam_type"] or ""),
            district=str(row["district"] or ""),
            has_images=bool(row["has_images"]),
            evidence_parts=evidence_parts_by_question.get(question_id, []),
        )
    return contexts, complete, unavailable


def _load_tag_source_currentness(
    db_path: Path,
    *,
    current_inputs: Sequence[Any],
) -> dict[int, bool]:
    """Compare saved tag runs with supported question-content hashes.

    Legacy model-written tags could change their own source hash. A matching
    evidence version saved no later than that run still proves currentness.
    Rows without analysis history keep their existing tag-presence contract.
    """

    inputs_by_id = {int(item.question_id): item for item in current_inputs}
    if not inputs_by_id:
        return {}
    question_ids = tuple(inputs_by_id)
    placeholders = ",".join("?" for _ in question_ids)
    with connect(db_path) as conn:
        table = conn.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'question_analysis_items'
            """
        ).fetchone()
        if table is None:
            return {}
        rows = conn.execute(
            f"""
            SELECT i.question_id, i.source_content_hash,
                   COALESCE(i.updated_at, i.created_at) AS item_updated_at
            FROM question_analysis_items i
            WHERE i.question_id IN ({placeholders})
              AND i.tag_status = 'succeeded'
            ORDER BY i.rowid DESC
            """,
            question_ids,
        ).fetchall()
    latest: dict[int, tuple[str, str]] = {}
    for row in rows:
        latest.setdefault(
            int(row["question_id"]),
            (
                str(row["source_content_hash"]),
                str(row["item_updated_at"] or ""),
            ),
        )
    # Only records outside the supported hash forms need the evidence witness:
    # a current-content evidence version recorded no later than the tag run
    # proves the mismatch came from embedded model-written tags, not from
    # changed question content.
    witness_ids = [
        question_id
        for question_id, (stored, _updated) in latest.items()
        if stored
        not in compatible_source_content_hashes(inputs_by_id[question_id], kind='tag')
    ]
    evidence_witnesses: dict[int, list[tuple[str, str]]] = {}
    if witness_ids:
        witness_placeholders = ",".join("?" for _ in witness_ids)
        with connect(db_path) as conn:
            witness_rows = conn.execute(
                f"""
                SELECT question_id, source_content_hash, created_at
                FROM question_solution_evidence_versions
                WHERE question_id IN ({witness_placeholders})
                  AND status IN ('proposed', 'approved')
                """,
                witness_ids,
            ).fetchall()
        for row in witness_rows:
            evidence_witnesses.setdefault(
                int(row["question_id"]), []
            ).append(
                (
                    str(row["source_content_hash"]),
                    str(row["created_at"] or ""),
                )
            )
    result: dict[int, bool] = {}
    for question_id, item in inputs_by_id.items():
        record = latest.get(question_id)
        if record is None:
            continue
        stored, item_updated_at = record
        if stored in compatible_source_content_hashes(item, kind='tag'):
            result[question_id] = True
            continue
        evidence_hashes = compatible_source_content_hashes(item, kind='solution_evidence')
        result[question_id] = any(
            hash_value in evidence_hashes and created_at <= item_updated_at
            for hash_value, created_at in evidence_witnesses.get(
                question_id, ()
            )
        )
    return result


def _load_analysis_gaps(
    db_path: Path,
    question_ids: Sequence[int],
    *,
    data_root: Path | None = None,
    curriculum_volume_id: str = "",
    verify_question_ids: Collection[int] = (),
) -> dict[int, dict[str, bool]]:
    """Read which saved analysis projections can be reused.

    The question-bank "补齐" action must also repair an evidence or training
    point that failed or went stale after tags were saved.  The caller then
    requests only the missing projection; already-complete questions stay
    skipped, so one leftover question does not retag the rest of the paper.
    Selection uses the same saved-state rule as the repair preview; content
    is reloaded and source-verified only for ids in ``verify_question_ids``
    (the explicit re-tag set).
    """
    from question_bank.solution_evidence.part_assessments import load_profiles
    from question_bank.training_criteria.versioning import saved_analysis_states

    ids = [int(value) for value in question_ids]
    if not ids:
        return {}
    placeholders = ",".join("?" for _ in ids)
    root = Path(data_root) if data_root is not None else Path(db_path).parent.parent
    with connect(db_path) as conn:
        active_ids = [
            int(row["id"])
            for row in conn.execute(
                f"""
                SELECT q.id
                FROM questions q
                WHERE q.id IN ({placeholders})
                  AND COALESCE(q.is_deleted, 0) = 0
                ORDER BY q.id
                """,
                ids,
            ).fetchall()
        ]
        if not active_ids:
            return {}
        profiles = load_profiles(db_path, active_ids, connection=conn, data_root=root)
        verify_ids = sorted(
            int(qid) for qid in set(verify_question_ids) & set(active_ids)
        )
        if verify_ids:
            loader = QuestionAnalysisInputLoader(db_path=db_path, data_root=root)
            verified_inputs = {
                question.question_id: question
                for question in loader.load(
                    verify_ids,
                    curriculum_volume_id=curriculum_volume_id,
                    load_failures={},
                )
            }
            if verified_inputs:
                profiles.update(load_profiles(
                    db_path,
                    sorted(verified_inputs),
                    connection=conn,
                    data_root=root,
                    verify_source=True,
                    question_inputs=verified_inputs,
                ))
        states = saved_analysis_states(conn, active_ids, profiles)
    # Callers sum()/all() these flags, so the shape stays exactly two keys.
    return {
        question_id: {
            "evidence_ready": state["evidence_ready"],
            "criteria_ready": state["criteria_ready"],
        }
        for question_id, state in states.items()
    }


def _plan_taxonomy(
    ai_service: Any,
    governance: Any | None,
    *,
    contexts: Mapping[int, TaggingContext],
) -> tuple[dict[int, QuestionTaxonomySnapshot], int]:
    if governance is None:
        freeze = getattr(ai_service, "freeze_taxonomy", None)
        if callable(freeze):
            revision = max(0, int(freeze()))
        else:
            revision = max(
                0,
                int(getattr(ai_service, "taxonomy_revision", 0) or 0),
            )
        return {}, revision
    prompt_contexts = {
        question_id: context.to_dict()
        for question_id, context in contexts.items()
    }
    planner = getattr(governance, "prompt_contracts", None)
    if callable(planner):
        planned = planner(prompt_contexts)
        contracts = {
            int(question_id): QuestionTaxonomySnapshot.capture(
                int(question_id),
                contract,
            )
            for question_id, contract in planned.items()
            if question_id in contexts and isinstance(contract, Mapping)
        }
    else:
        contracts = {
            question_id: QuestionTaxonomySnapshot.capture(
                question_id,
                governance.prompt_contract(context.to_dict()),
            )
            for question_id, context in contexts.items()
        }
    revisions = {
        _taxonomy_revision(contract) for contract in contracts.values()
    }
    if len(revisions) > 1:
        raise ValueError("per-question taxonomy plans do not share one revision")
    return contracts, next(iter(revisions), 0)


def _planned_graph_release_id(
    contracts: Mapping[int, Mapping[str, Any]],
) -> str:
    release_ids = {
        (
            contract.knowledge_graph_release_id
            if isinstance(contract, QuestionTaxonomySnapshot)
            else str(contract.get("knowledge_graph_release_id") or "").strip()
        )
        for contract in contracts.values()
        if (
            contract.knowledge_graph_release_id
            if isinstance(contract, QuestionTaxonomySnapshot)
            else str(contract.get("knowledge_graph_release_id") or "").strip()
        )
    }
    if len(release_ids) > 1:
        raise ValueError(
            "per-question taxonomy plans do not share one graph release"
        )
    return next(iter(release_ids), "")


def _persist_proposals(
    governance: Any,
    result: AITaggingResult,
    *,
    question_id: int,
    job_id: str,
    expected_revision: int,
    knowledge_graph_release_id: str,
    taxonomy_contract: Mapping[str, Any],
) -> list[dict[str, Any]]:
    assert result.analysis is not None
    payload = result.analysis.to_dict()
    payload["proposed_tags"] = [
        *payload.get("proposed_tags", []),
        *result.proposals,
    ]
    proposal_context: dict[str, object] = {
        "persist_proposals": True,
        "question_ref": str(question_id),
        "model": str(result.model_name or ""),
        "request_token": (
            f"tagging-sync:{job_id}:question:{question_id}:"
            f"taxonomy:{expected_revision}:graph:{knowledge_graph_release_id or 'none'}:"
            "candidates:"
            f"{str(taxonomy_contract.get('candidate_fingerprint') or 'none')}"
        ),
        "expected_revision": expected_revision,
        "allowed_term_ids": taxonomy_contract.get("allowed_term_ids", {}),
        "knowledge_catalog_revision": taxonomy_contract.get(
            "knowledge_catalog_revision"
        ),
    }
    constrained = governance.constrain(payload, context=proposal_context)
    if not isinstance(constrained, Mapping):
        raise ValueError("taxonomy governance returned an invalid result")
    return [
        dict(item)
        for item in constrained.get("proposals", [])
        if isinstance(item, Mapping)
    ]


def _allocate_observation_sequences(
    governance: Any | None,
    *,
    generation_id: str,
    question_ids: Sequence[int],
) -> dict[str, int]:
    allocate = getattr(governance, "allocate_observation_sequences", None)
    if not callable(allocate) or not question_ids:
        return {}
    return dict(
        allocate(
            generation_id=generation_id,
            question_ids=[str(question_id) for question_id in question_ids],
        )
    )


def _record_successful_observation(
    governance: Any | None,
    *,
    question_id: int,
    generation_id: str,
    proposal_ids: Sequence[str],
    taxonomy_revision: int,
    graph_release_id: str,
    allocated: Mapping[str, int],
) -> None:
    record = getattr(governance, "record_successful_observation", None)
    if not callable(record) or str(question_id) not in allocated:
        return
    record(
        question_id=str(question_id),
        generation_id=generation_id,
        proposal_ids=list(proposal_ids),
        taxonomy_revision=max(0, int(taxonomy_revision)),
        graph_release_id=str(graph_release_id or ""),
    )


def _proposal_id(item: Mapping[str, Any]) -> str:
    return str(
        item.get("proposal_id")
        or item.get("id")
        or item.get("term_id")
        or ""
    ).strip()


def _proposal_key(item: Mapping[str, Any]) -> str:
    proposal_id = _proposal_id(item)
    if proposal_id:
        return f"id:{proposal_id}"
    dimension = str(item.get("dimension") or "").strip().casefold()
    name = str(item.get("name") or item.get("proposed_name") or "").strip().casefold()
    return f"value:{dimension}:{name}"


def _taxonomy_revision(contract: object) -> int:
    if isinstance(contract, QuestionTaxonomySnapshot):
        return contract.taxonomy_revision
    if not isinstance(contract, Mapping):
        return 0
    raw = contract.get("taxonomy_revision", contract.get("revision", 0))
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return 0


def _result_failure(question_id: int, result: AITaggingResult) -> dict[str, object]:
    if not result.ok and result.error:
        return _failure(
            question_id,
            classify_tagging_error(RuntimeError(str(result.error))),
        )
    if result.quality_status != "complete":
        return _failure(question_id, "quality")
    error = RuntimeError(str(result.error or "AI tagging failed"))
    return _failure(question_id, classify_tagging_error(error))


def _failure(
    question_id: int,
    category: str,
    *,
    detail: str = "",
    reason_code: str = "",
) -> dict[str, object]:
    safe_category = category if category in _PUBLIC_FAILURE_MESSAGES else "unknown"
    entry: dict[str, object] = {
        "question_id": int(question_id),
        "category": safe_category,
        "message": _PUBLIC_FAILURE_MESSAGES[safe_category],
    }
    safe_detail = str(detail or "").strip()
    if safe_detail:
        entry["detail"] = safe_detail
    if reason_code in _INPUT_FAILURE_MESSAGES:
        entry["reason_code"] = reason_code
        entry["message"] = _INPUT_FAILURE_MESSAGES[reason_code]
    return entry
