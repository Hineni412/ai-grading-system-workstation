from __future__ import annotations

import dataclasses
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from question_bank.current_knowledge import CurrentFineTermResolver
from question_bank.database.schema import connect
from question_bank.models.tag_schema import TaggingContext
from question_bank.services.ai_tagging_service import AITaggingService, _taxonomy_context
from question_bank.services.question_write_service import QuestionBankWriteService
from question_bank.solution_evidence import (
    SolutionEvidenceProjectionWriter,
    SolutionEvidenceRepository,
)
from question_bank.solution_evidence.part_assessments import current_inputs
from question_bank.taxonomy.curriculum_catalog import (
    infer_curriculum_volume_from_text,
)
from question_bank.taxonomy.snapshot import QuestionTaxonomySnapshot
from question_bank.training_criteria import (
    BankQuestionTypeSuggestionWriter,
    CombinedAnalysisRepository,
    CombinedQuestionAnalysisModule,
    CriterionQualityError,
    CriterionRevisionConflict,
    CriterionVersionNotFound,
    ExistingTagProjectionWriter,
    OpenAICombinedAnalysisGateway,
    QuestionAnalysisInput,
    QuestionAnalysisInputLoader,
    TrainingCriteriaDraft,
    TrainingCriterionModule,
    usable_training_criterion,
)

from question_bank.training_criteria.adapters import parse_combined_response
from question_bank.training_criteria.analysis import (
    AnalysisRecoveryError, receive_analysis_results, source_content_hash_matches,
)
from question_bank.training_criteria.repository import AnalysisResponseArchive

from .cancellation_gateway import CancellationAwareGateway
from .manager import JobCancellationRequested, JobContext
from .store import JobRecord, JobStore


_LOCAL_BACKFILL_ERRORS = frozenset({"response_saved", "version_save", "local_storage"})
_INVALID_BACKFILL_RESULTS = frozenset({
    "missing_result", "result_validation", "parse", "evidence_validation", "criteria_validation", "source_task_contract",
})


def run_criterion_backfill_job(
    *,
    context: JobContext,
    question_bank_db_path: Path,
    data_root: Path,
    ai_service_factory: Callable[[], AITaggingService],
    link_job_submitter: Callable[[dict[str, Any]], Any] | None = None,
) -> dict[str, object]:
    run_id = str(context.payload.get("run_id") or "").strip().casefold()
    if len(run_id) != 64:
        raise ValueError("criterion backfill run_id is invalid")
    db_path = Path(question_bank_db_path)
    root = Path(data_root)
    criterion_module = TrainingCriterionModule(db_path, data_root=root)
    run = criterion_module.get_backfill_run(run_id)
    regenerate = run["mode"] == "regenerate"
    question_ids = criterion_module.claim_backfill(run_id)
    operation_id = f"criterion-backfill:{run_id}"
    archive = AnalysisResponseArchive(root)
    loader = QuestionAnalysisInputLoader(db_path=db_path, data_root=root)
    context.report(0.05, "criterion_backfill", "loading")

    loaded: dict[int, QuestionAnalysisInput] = {}
    for question_id in question_ids:
        try:
            loaded[question_id] = loader.load((question_id,))[0]
        except (KeyError, OSError, TypeError, ValueError):
            criterion_module.finish_backfill_item(
                run_id=run_id,
                question_id=question_id,
                status="failed",
                error_category="input_unavailable",
            )

    # 两遍加载：第一遍取 tagging_context 生成每题 taxonomy 候选表，
    # 第二遍带候选表重载，判定点正文生成才能拿到合法链接候选
    # （对齐 question_bank_sync._adopt_deferred_analysis_with_links）。
    if context.is_cancel_requested():
        _finish_cancelled(context, criterion_module, run_id)
    tagging_service: AITaggingService | None = None
    if loaded:
        tagging_service = ai_service_factory()
        contracts = tagging_service.taxonomy_contracts(
            {
                question_id: _contract_context(question.tagging_context)
                for question_id, question in loaded.items()
            }
        )
        for question_id in list(loaded):
            try:
                loaded[question_id] = loader.load(
                    (question_id,), taxonomy_contracts=contracts
                )[0]
            except (KeyError, OSError, TypeError, ValueError):
                del loaded[question_id]
                criterion_module.finish_backfill_item(
                    run_id=run_id,
                    question_id=question_id,
                    status="failed",
                    error_category="input_unavailable",
                )

    pending: list[QuestionAnalysisInput] = []
    expected_revisions: dict[int, int] = {}
    for question in loaded.values():
        try:
            workspace = criterion_module.read(question)
        except Exception:
            criterion_module.finish_backfill_item(
                run_id=run_id,
                question_id=question.question_id,
                status="failed",
                error_category="version_read",
            )
            continue
        current = workspace.get("current_version")
        already_has_draft = bool(
            isinstance(current, Mapping)
            and current.get("source_content_hash")
            == question.criterion_source_content_hash
            and current.get("status") in {"proposed", "approved"}
        )
        if not regenerate and (
            workspace["available"] or already_has_draft
        ):
            version = usable_training_criterion(workspace) or current
            criterion_module.finish_backfill_item(
                run_id=run_id,
                question_id=question.question_id,
                status="skipped",
                version_id=(
                    str(version.get("version_id"))
                    if isinstance(version, Mapping)
                    else None
                ),
                error_category="already_available",
            )
            continue
        pending.append(question)
        expected_revisions[question.question_id] = int(
            workspace["revision"]
        )

    if pending:
        if context.is_cancel_requested():
            _finish_cancelled(context, criterion_module, run_id)
        try:
            assert tagging_service is not None
            protocol_adapter = tagging_service._protocol_adapter()
            gateway = CancellationAwareGateway(
                OpenAICombinedAnalysisGateway(
                    protocol_adapter=protocol_adapter,
                    model_name=tagging_service.model,
                    response_archive=archive,
                    criterion_revisions=expected_revisions,
                ),
                context,
            )
            analysis_module = _backfill_analysis(criterion_module, tagging_service, gateway)
            summary = analysis_module.analyze(
                operation_id=operation_id,
                questions=tuple(pending),
                projection="training_criteria",
                progress_callback=lambda update: context.report(
                    0.1
                    + 0.72
                    * int(update.get("processed_questions") or 0)
                    / max(len(pending), 1),
                    "criterion_backfill",
                    (
                        "AI 分析已处理 "
                        f"{int(update.get('processed_questions') or 0)}/"
                        f"{len(pending)} 道题"
                    ),
                ),
            )
        except JobCancellationRequested:
            _finish_cancelled(context, criterion_module, run_id)
        except Exception:
            result = recover_criterion_backfill(
                criterion_module, run_id, stopped=context.is_cancel_requested(),
            )
            summary = backfill_summary(result)
            if context.is_cancel_requested():
                raise JobCancellationRequested(f"job {context.job_id} cancellation requested", result=summary)
            return summary
        else:
            items = {
                int(item["question_id"]): item
                for item in summary.get("items", [])
                if isinstance(item, Mapping)
            }
            repository = CombinedAnalysisRepository(db_path)
            unfinished = {q.question_id for q in pending if items.get(q.question_id, {}).get("criteria_status") != "succeeded"}
            request_states, _ = _backfill_receipts(archive, operation_id, unfinished,
                repository.request_question_ids(operation_id) if unfinished else set())
            for index, question in enumerate(pending, start=1):
                item = items.get(question.question_id, {})
                criteria = item.get("training_criteria")
                status = str(item.get("criteria_status") or "failed")
                if status != "succeeded" or not isinstance(
                    criteria,
                    Mapping,
                ):
                    state = request_states.get(question.question_id, "response_saved")
                    error = str(item.get("criteria_error_category") or "analysis") if state == "response_saved" else state
                    criterion_module.finish_backfill_item(
                        run_id=run_id,
                        question_id=question.question_id,
                        status=(
                            "cancelled"
                            if status == "cancelled"
                            else "failed"
                        ),
                        error_category=error,
                    )
                    continue
                try:
                    _save_backfill_question(
                        criterion_module, run_id, question.question_id, item, expected_revisions[question.question_id],
                    )
                except CriterionRevisionConflict:
                    criterion_module.finish_backfill_item(
                        run_id=run_id,
                        question_id=question.question_id,
                        status="skipped",
                        error_category="head_changed",
                    )
                except CriterionQualityError:
                    criterion_module.finish_backfill_item(
                        run_id=run_id, question_id=question.question_id, status="failed", error_category="needs_review",
                    )
                except (KeyError, OSError, TypeError, ValueError, RuntimeError):
                    criterion_module.finish_backfill_item(
                        run_id=run_id,
                        question_id=question.question_id,
                        status="failed",
                        error_category="version_save",
                    )
                context.report(
                    0.82 + 0.15 * index / max(len(pending), 1),
                    "criterion_backfill",
                    f"{index}/{len(pending)}",
                )

    result = criterion_module.complete_backfill(run_id, stopped=context.is_cancel_requested())
    _release_saved_backfill(criterion_module, run_id, result, archive)
    link_job_queued = False
    if not context.is_cancel_requested() and link_job_submitter is not None and any(
        item["status"] == "succeeded" for item in result["items"]
    ):
        # §4.4：新版本成为可用版本后，由链接任务 missing_only 补链接。
        try:
            link_job_submitter({"mode": "missing_only", "question_ids": [
                item['question_id'] for item in result['items'] if item['status'] == 'succeeded'
            ]})
            link_job_queued = True
        except Exception:
            link_job_queued = False
    context.report(1.0, "criterion_backfill", str(result["status"]))
    summary = backfill_summary(result, link_job_queued=link_job_queued)
    if context.is_cancel_requested():
        raise JobCancellationRequested(f"job {context.job_id} cancellation requested", result=summary)
    return summary


def _release_saved_backfill(module, run_id, result, archive):
    committed = {item["question_id"] for item in result["items"] if item["status"] == "succeeded"}
    if committed:
        CombinedAnalysisRepository(module.db_path).release_saved_batches(
            archive, f"criterion-backfill:{run_id}", committed_ids=committed)


def backfill_summary(result, *, link_job_queued: bool = False) -> dict[str, Any]:
    unfinished = [item for item in result["items"] if item["status"] in {"failed", "cancelled"}]
    return {
        "link_job_queued": link_job_queued,
        "run_id": result["run_id"],
        "status": result["status"],
        "successful_question_ids": [
            item["question_id"]
            for item in result["items"]
            if item["status"] in {"succeeded", "skipped"}
        ],
        "failed_question_ids": [item["question_id"] for item in unfinished],
        "not_sent_count": sum(item["error_category"] == "not_sent" for item in unfinished),
        "unknown_result_count": sum(item["error_category"] == "outcome_unknown" for item in unfinished),
        "retryable": any(item["error_category"] != "needs_review" for item in unfinished),
    }


def _finish_cancelled(context, module, run_id):
    result = module.cancel_backfill(run_id)
    raise JobCancellationRequested(f"job {context.job_id} cancellation requested", result=backfill_summary(result))


def _backfill_analysis(module, tagging_service=None, gateway=None):
    writer = QuestionBankWriteService(module.db_path, data_root=module.data_root)
    return CombinedQuestionAnalysisModule(
        repository=CombinedAnalysisRepository(module.db_path),
        gateway=gateway,
        tag_writer=ExistingTagProjectionWriter(write_service=writer, tagging_service=tagging_service),
        evidence_writer=SolutionEvidenceProjectionWriter(
            mapping_repository=CurrentFineTermResolver.from_active_database(module.db_path),
            evidence_repository=SolutionEvidenceRepository(module.db_path, data_root=module.data_root),
        ),
        question_type_writer=BankQuestionTypeSuggestionWriter(write_service=writer),
    )


def _save_backfill_question(module, run_id, question_id, item, revision, *, recovering=False):
    reference = f"analysis:criterion-backfill:{run_id}:{question_id}"
    with connect(module.db_path, data_root=module.data_root) as connection:
        connection.execute("BEGIN IMMEDIATE")
        question = current_inputs(module.db_path, [question_id], connection, data_root=module.data_root)[question_id]
        criteria = item["training_criteria"]
        if not source_content_hash_matches(question, item["source_content_hash"], kind="tag"):
            raise CriterionRevisionConflict(revision or 0)
        revision = module.backfill_revision(
            question, revision, type_correction=criteria.get("question_type_suggestion"), connection=connection,
        )
        draft = TrainingCriteriaDraft.from_model_dict(criteria, question=question)
        workspace = module.propose(
            question=question, draft=draft, source_kind="backfill", source_reference=reference,
            actor_ref="criterion_backfill_job", reason="旧题判定点显式回填", expected_revision=revision,
            external_connection=connection,
        )
        version = next((item for item in workspace["versions"] if item["source_reference"] == reference),
                       workspace["current_version"])
        passed = version["quality_status"] == "passed"
        module.finish_backfill_item(
            run_id=run_id, question_id=question_id,
            status="succeeded" if passed else "failed", version_id=version["version_id"],
            error_category="" if passed else "needs_review", connection=connection,
            recovering=recovering,
        )


def _backfill_receipts(archive, operation_id, question_ids, planned_ids):
    states = dict.fromkeys(question_ids, "not_sent")
    recorded = set()
    returned = {}
    try:
        records = archive.records(operation_id) if states else []
    except (AnalysisRecoveryError, TypeError, ValueError):
        return dict.fromkeys(question_ids, "outcome_unknown"), returned
    for record in reversed(records):
        try:
            members = {int(raw_id) for raw_id in record["question_sources"]}
        except (KeyError, TypeError, ValueError):
            return dict.fromkeys(question_ids, "outcome_unknown"), {}
        relevant = members & states.keys()
        recorded.update(relevant)
        if not relevant:
            continue
        state = archive.state(record)
        if state == "not_sent":
            continue
        relevant = {qid for qid in relevant if states[qid] == "not_sent"}
        if not relevant:
            continue
        if state == "received":
            returned_ids, failure = _backfill_return_ids(archive, record, members)
            for qid in relevant:
                if qid in returned_ids:
                    returned[qid] = record
                    states[qid] = "response_saved"
                else:
                    states[qid] = failure
        else:
            for qid in relevant:
                states[qid] = state
    # A pre-receipt analysis record alone cannot establish that nothing was sent.
    for qid in (planned_ids - recorded) & states.keys():
        states[qid] = "outcome_unknown"
    return states, returned


def _backfill_return_ids(archive, record, members):
    if archive.incomplete(record):
        return set(), "incomplete_response"
    try:
        raw = parse_combined_response(str(record.get("raw_response") or ""))
        results, _, _ = receive_analysis_results(raw, sorted(members))
    except (TypeError, ValueError):
        return set(), "parse"
    # An identifiable question can still be missing the projection we requested.
    return {qid for qid, item in results.items() if any(
        isinstance(item.get(key), Mapping) for key in ("training_criteria", "solution_evidence")
    )}, "missing_result"


def recover_criterion_backfill(
    module: TrainingCriterionModule, run_id: str, *, stopped: bool = False, governance=None,
) -> dict[str, Any]:
    operation_id = f"criterion-backfill:{run_id}"
    run = module.get_backfill_run(run_id)
    pending_ids = {item["question_id"] for item in run["items"] if item["status"] in {"running", "pending"}}
    ids = sorted(pending_ids | {
        item["question_id"] for item in run["items"] if item["error_category"] in {
            "interrupted", "outcome_unknown", *_LOCAL_BACKFILL_ERRORS,
        }
    })
    archive = AnalysisResponseArchive(module.data_root)
    repository = CombinedAnalysisRepository(module.db_path)
    states, returned = _backfill_receipts(
        archive, operation_id, ids, repository.request_question_ids(operation_id) if ids else set(),
    )
    categories = {
        qid: state
        for qid, state in states.items() if state != "not_sent" or qid in pending_ids
    }
    run = module.recover_backfill(run_id, stopped=stopped, unfinished=categories)
    if governance is not None:
        eligible = [
            item["question_id"] for item in run["items"] if item["status"] == "failed"
            and item["question_id"] in returned and item["error_category"] in _LOCAL_BACKFILL_ERRORS
        ]
        if eligible:
            _receive_backfill_returns(module, run_id, archive, repository,
                                      {qid: returned[qid] for qid in eligible}, governance)
            run = module.complete_backfill(run_id, stopped=stopped)
    _release_saved_backfill(module, run_id, run, archive)
    return run


def _receive_backfill_returns(module, run_id, archive, repository, returned, governance):
    operation_id = f"criterion-backfill:{run_id}"
    try:
        summary = repository.operation_summary(operation_id)
    except (KeyError, AnalysisRecoveryError):
        return
    loader = QuestionAnalysisInputLoader(db_path=module.db_path, data_root=module.data_root)
    loaded = loader.load(sorted(returned), load_failures={})
    original = {int(row["question_id"]): row for row in summary["items"]}
    revisions = {}
    questions = []
    for question in loaded:
        qid = question.question_id
        item = original.get(qid, {})
        if not source_content_hash_matches(question, item.get("source_content_hash", ""), kind="tag"):
            continue
        record = returned[qid]
        revision = None
        if "criterion_revisions" in record:
            expected = record["criterion_revisions"]
            revision = expected.get(str(qid)) if isinstance(expected, Mapping) else None
            if type(revision) is not int or revision < 0:
                continue
        prior_criteria = item.get("training_criteria") or {}
        try:
            module.backfill_revision(question, revision, type_correction=prior_criteria.get("question_type_suggestion"))
        except CriterionRevisionConflict:
            continue
        revisions[qid] = revision
        questions.append(question)
    if not revisions:
        return

    def contracts(inputs):
        return governance.prompt_contracts({q.question_id: _taxonomy_context(_contract_context(q.tagging_context))
                                            for q in inputs})

    if any(original[q.question_id]["criteria_status"] != "succeeded" for q in questions):
        candidates = contracts(questions)
        questions = tuple(dataclasses.replace(q, taxonomy_contract=candidates.get(q.question_id, {})) for q in questions)
        summary = _backfill_analysis(module).recover_saved_results(
            operation_id=operation_id, questions=questions, response_archive=archive,
            replan_taxonomy=lambda q: QuestionTaxonomySnapshot.capture(q.question_id, contracts((q,)).get(q.question_id)),
        )
    saved = {int(row["question_id"]): row for row in summary["items"]}
    for qid, revision in revisions.items():
        item = saved.get(qid, {})
        criteria = item.get("training_criteria")
        if item.get("criteria_status") != "succeeded" or not isinstance(criteria, Mapping):
            category = item.get("criteria_error_category")
            if category in _INVALID_BACKFILL_RESULTS:
                module.finish_backfill_item(run_id=run_id, question_id=qid, status="failed",
                                           error_category=category, recovering=True)
            continue
        try:
            _save_backfill_question(
                module, run_id, qid, item, revision, recovering=True,
            )
        except CriterionQualityError:
            module.finish_backfill_item(run_id=run_id, question_id=qid, status="failed",
                                       error_category="needs_review", recovering=True)
        except (KeyError, OSError, TypeError, ValueError, RuntimeError):
            continue


def settle_interrupted_criterion_backfills(store: JobStore, db_path: Path) -> None:
    if not db_path.is_file():
        return
    for job in store.unsettled_criterion_backfill_jobs():
        settle_interrupted_criterion_backfill(store, db_path, job)


def settle_interrupted_criterion_backfill(store: JobStore, db_path: Path, job: JobRecord) -> None:
    run_id = str(job.payload.get("run_id") or "").strip().casefold()
    if len(run_id) != 64:
        return
    try:
        run = recover_criterion_backfill(TrainingCriterionModule(db_path), run_id, stopped=job.cancel_requested)
    except CriterionVersionNotFound:
        return
    store.settle_criterion_backfill_result(job.id, backfill_summary(run))


def _contract_context(context: TaggingContext) -> TaggingContext:
    """Contract-building context: fill curriculum_volume_id from grade/semester."""
    if str(context.curriculum_volume_id or "").strip():
        return context
    volume = infer_curriculum_volume_from_text(
        f"{context.grade or ''}{context.semester or ''}"
    )
    if not isinstance(volume, Mapping):
        return context
    volume_id = str(volume.get("id") or "").strip()
    if not volume_id:
        return context
    return dataclasses.replace(context, curriculum_volume_id=volume_id)


__all__ = ["run_criterion_backfill_job"]
