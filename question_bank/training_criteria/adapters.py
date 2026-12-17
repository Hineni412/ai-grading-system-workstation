from __future__ import annotations

import json
import mimetypes
import re
import sqlite3
import threading
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import replace
from pathlib import Path
from time import perf_counter
from typing import Any

from backend.llm import LLMRequestKind, usage_fields
from backend.llm.diagnostics import response_text
from backend.llm.errors import LLMRequestDeferred
from backend.llm.json_repair import parse_json_object_locally
from backend.llm.policy import policy_from_profile
from question_bank.database.schema import connect
from question_bank.essay_tasks import EXAM_TASK_RULES
from question_bank.solution_evidence.plan_scoring import PLAN_GENERATION
from question_bank.question_types import is_type_key, type_candidate_fingerprint
from question_bank.models.question import DERIVED_PENDING_STATUS, analysis_ownership_satisfied
from question_bank.models.tag_schema import (
    TagAnalysis,
    TaggingContext,
    predicted_pattern_categories,
)
from question_bank.parsers.type_detector import ESSAY_SUBTYPE_TAG
from question_bank.services.ai_tagging_service import (
    ABILITY_TAG_INSTRUCTIONS,
    AITaggingService,
    converge_tag_analysis,
    is_auto_saveable_result,
)
from question_bank.services.asset_path_service import (
    resolve_question_bank_asset_path,
)
from question_bank.services.file_cache import batch_file_reads, cached_file_bytes, file_is_file
from question_bank.services.question_write_service import QuestionBankWriteService
from question_bank.services.stem_printing import clean_stem_text
from question_bank.services.rich_content_service import (
    RichContentReadError,
    load_question_rich_content,
)
from question_bank.solution_evidence.repository import (
    load_evidence_parts_for_tagging,
)
from question_bank.services.question_progress import BEYOND_VOLUME_FIELD, save_progress_floor_tag
from question_bank.taxonomy.curriculum_catalog import curriculum_volume, load_curriculum_catalog
from question_bank.training_criteria.analysis import (
    AnalysisProjection,
    AnalysisRecoveryError,
    GatewayBatchResponse,
    GatewayResponseParseError,
    GatewayUsage,
    PlannedAnalysisBatch,
    ProjectionValidationError,
    QuestionAnalysisImage,
    QuestionAnalysisInput,
    QuestionTypeSuggestion,
    TaxonomyProjectionReviewRequired,
    combined_response_format,
    controlled_term_ids_from_questions,
    saved_analysis_output_schema,
    validate_combined_output,
    source_content_hash_reuse,
)

_IMAGE_MARKER = re.compile(r"\[\[IMAGE:(?P<path>[^\]|]+)(?:\|[^\]]*)?\]\]")
_SOURCE_SECTION_HEADING = re.compile(
    r"^\s*[一二三四五六七八九十百]+[、.．]\s*"
    r"(?:单项选择题|选择题|填空题|解答题|计算题|证明题|作图题|综合题|判断题|简答题)"
    r"(?:\s*[（(].*)?$"
)


class ExistingTagProjectionWriter:
    """Adapter that keeps combined tags on the established tag seam."""

    def __init__(
        self,
        *,
        write_service: QuestionBankWriteService,
        tagging_service: AITaggingService,
        fill_missing_only: bool = False,
        allow_classification_gaps: bool = False,
        connection=None,
    ) -> None:
        self.write_service = write_service
        self.tagging_service = tagging_service
        self.fill_missing_only = fill_missing_only
        self.allow_classification_gaps = allow_classification_gaps
        self.connection = connection
        self._audit_lock = threading.Lock()
        self._audits: dict[tuple[str, int], dict[str, Any]] = {}

    def write(
        self,
        question: QuestionAnalysisInput,
        payload: Mapping[str, Any],
        *,
        model_name: str,
        operation_id: str,
        classification_pending_fields: Sequence[str] = (),
        beyond_volume_solution: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        analysis = TagAnalysis.from_dict(dict(payload))
        contract = question.taxonomy_snapshot
        if not contract:
            raise AnalysisRecoveryError("question taxonomy snapshot is unavailable", category='local_storage')
        checked = converge_tag_analysis(
            analysis,
            question.tagging_context,
            model_name=model_name,
            governance=self.tagging_service.taxonomy_governance,
            taxonomy_contract=contract,
            question_ref=str(question.question_id),
            allow_missing_ability=self.allow_classification_gaps,
        )
        if not is_auto_saveable_result(checked):
            if beyond_volume_solution is not None:
                with connect(self.write_service.db_path, data_root=self.write_service.data_root,
                             external_connection=self.connection, projection_write_kind="materials") as connection:
                    save_progress_floor_tag(
                        connection, question.question_id, "ai", beyond_volume_solution, model_name=model_name,
                    )
            reasons = "；".join(
                str(note).strip()
                for note in checked.quality_notes
                if str(note).strip()
            )
            raise TaxonomyProjectionReviewRequired(
                "tag projection requires taxonomy review"
                + (f": {reasons}" if reasons else "")
            )
        assert checked.analysis is not None
        persisted_proposals: list[dict[str, Any]] = []
        if checked.proposals:
            governance_payload = checked.analysis.to_dict()
            governance_payload["proposed_tags"] = [
                *governance_payload.get("proposed_tags", []),
                *checked.proposals,
            ]
            governed = self.tagging_service.taxonomy_governance.constrain(
                governance_payload,
                context={
                    "persist_proposals": True,
                    "question_ref": str(question.question_id),
                    "model": str(model_name or ""),
                    "request_token": (
                        f"combined-tag:{operation_id}:question:"
                        f"{question.question_id}:taxonomy:{checked.taxonomy_revision}:"
                        "candidates:"
                        f"{contract.candidate_fingerprint or 'none'}"
                    ),
                    "expected_revision": contract.taxonomy_revision,
                    "allowed_term_ids": contract.get("allowed_term_ids", {}),
                    "knowledge_catalog_revision": contract.get(
                        "knowledge_catalog_revision"
                    ),
                },
            )
            persisted_proposals = [
                dict(item)
                for item in governed.get("proposals", [])
                if isinstance(item, Mapping)
            ]
        with self._audit_lock:
            self._audits[(str(operation_id), question.question_id)] = {
                "retrieval_misses": [
                    dict(item)
                    for item in checked.retrieval_misses
                    if isinstance(item, Mapping)
                ],
                "proposals": persisted_proposals,
                "quality_notes": list(checked.quality_notes),
            }
        if not self.write_service.save_tag_analysis(
            question.question_id,
            checked.analysis,
            model_name=model_name,
            confidence=checked.analysis.confidence,
            taxonomy_governance=self.tagging_service.taxonomy_governance,
            fill_missing_only=self.fill_missing_only,
            beyond_volume_solution=beyond_volume_solution,
        ):
            raise RuntimeError("tag projection could not be saved")
        if (self.allow_classification_gaps and not checked.analysis.ability_tags
                and not {"tag_analysis", "ability_tags"}.intersection(classification_pending_fields)):
            from question_bank.services.intake_classification import save_marker, scope_proof
            with connect(self.write_service.db_path, data_root=self.write_service.data_root,
                         external_connection=self.connection) as connection:
                save_marker(connection, question.question_id, {
                    'field': 'ability', 'state': 'reviewed_empty', 'source_hash': question.source_content_hash,
                    'reason': '首轮未选出贴切的能力分类',
                    'scope': scope_proof('ability', contract.get('candidates', {}).get('ability', []),
                        release_id=contract.get('knowledge_graph_release_id'), taxonomy_revision=contract.get('taxonomy_revision')),
                })
        # 新口径下整题知识点/章归属由判定点关联派生：有可派生链接时写入
        # taxonomy 行，无链接时写入 tag_status='derived_pending' 标记。
        # 持久化校验只要求模型维度（能力）+难度在位，归属按两种落库形态检查。
        checked_types = (
            "ability",
            "knowledge_point",
            "prerequisite",
            "exam_scope",
            "curriculum_section",
            "tag_status",
        )
        placeholders = ", ".join("?" for _ in checked_types)
        with connect(self.write_service.db_path, data_root=self.write_service.data_root,
                     external_connection=self.connection) as connection:
            stored_question = connection.execute(
                "SELECT difficulty FROM questions WHERE id = ? AND is_deleted = 0",
                (int(question.question_id),),
            ).fetchone()
            stored_types = {
                str(row["tag_type"])
                for row in connection.execute(
                    f"""
                    SELECT DISTINCT tag_type
                    FROM question_tags
                    WHERE question_id = ?
                      AND tag_type IN ({placeholders})
                      AND TRIM(tag_value) <> ''
                    """,
                    (int(question.question_id), *checked_types),
                ).fetchall()
            }
            derived_pending = connection.execute(
                """
                SELECT 1 FROM question_tags
                WHERE question_id = ? AND tag_type = 'tag_status'
                  AND tag_value = 'derived_pending'
                """,
                (int(question.question_id),),
            ).fetchone() is not None
        try:
            stored_difficulty = float(
                stored_question["difficulty"] if stored_question else 0
            )
        except (TypeError, ValueError):
            stored_difficulty = 0
        ownership_ok = derived_pending or bool(
            stored_types
            & {
                "knowledge_point",
                "prerequisite",
                "exam_scope",
                "curriculum_section",
            }
        )
        if (
            stored_question is None
            or ("ability" not in stored_types and not self.allow_classification_gaps)
            or not ownership_ok
            or not 1 <= stored_difficulty <= 10
        ):
            if persisted_proposals:
                raise TaxonomyProjectionReviewRequired(
                    "tag projection requires taxonomy review"
                )
            raise AnalysisRecoveryError("persisted core tags remain incomplete", category='local_storage')
        return {
            "schema_version": "tag-only-v1",
            "analysis": checked.analysis.to_dict(),
            "quality_status": checked.quality_status,
            "quality_notes": list(checked.quality_notes),
            "taxonomy_revision": checked.taxonomy_revision,
            "proposal_count": len(persisted_proposals),
            "operation_id": operation_id,
        }

    def write_essay_tasks(self, question, rows, source_hash):
        if not isinstance(rows, list) or not rows:
            return ""
        from question_bank.services.essay_tasks import save_tasks
        from question_bank.database.schema import connect
        service = self.write_service
        batch = service._active_tag_analysis_batch
        connection = self.connection if self.connection is not None else (batch.connection if batch else None)
        try:
            with connect(service.db_path, external_connection=connection, data_root=service.data_root) as conn:
                if not conn.in_transaction:
                    conn.execute("BEGIN IMMEDIATE")
                conn.execute("SAVEPOINT essay_classification")
                try:
                    save_tasks(conn, service.db_path, question.question_id, rows, source="ai",
                               data_root=service.data_root, expected_hash=source_hash)
                except Exception:
                    conn.execute("ROLLBACK TO essay_classification")
                    raise
                finally:
                    conn.execute("RELEASE essay_classification")
        except Exception as exc:
            return f"解答任务待核对：{exc}"
        return ""

    def write_question_type_labels(
        self,
        question: QuestionAnalysisInput,
        labels: Mapping[str, Any],
        *,
        model_name: str,
        operation_id: str,
    ) -> tuple[str, ...]:
        """Persist type labels or an explicit no-match result on the existing tag seam."""
        from question_bank.knowledge_graph_release.repository import active_release_id
        from question_bank.training_criteria.analysis import validate_question_type_labels

        if question.taxonomy_contract.get("question_type_mode") is not True:
            return ()
        validate_question_type_labels(labels, question.taxonomy_contract)
        release = (self.connection.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
                   if self.connection is not None else None)
        release_id = (str(release[0]) if release else None) if self.connection is not None else active_release_id(self.write_service.db_path)
        if release_id != question.taxonomy_snapshot.knowledge_graph_release_id:
            raise AnalysisRecoveryError("question type release changed before tag persistence", category='local_storage')
        from question_bank.current_knowledge import CurrentKnowledgeResolver
        from question_bank.services.question_write_service import sync_question_type_labels
        from question_bank.solution_evidence.part_assessments import load_profiles

        resolver = (CurrentKnowledgeResolver.from_connection(self.connection) if self.connection is not None
                    else CurrentKnowledgeResolver.from_active_database(self.write_service.db_path))
        with connect(self.write_service.db_path, data_root=self.write_service.data_root,
                     external_connection=self.connection) as connection:
            if self.fill_missing_only and any(is_type_key(row[0]) for row in connection.execute(
                    "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point'",
                    (question.question_id,))):
                return ()
            profile = load_profiles(self.write_service.db_path, [question.question_id],
                connection=connection, data_root=self.write_service.data_root, verify_source=True,
                question_inputs={question.question_id: question}).get(question.question_id, {})
            current_version = str(profile.get("evidence_version_id") or "") if profile.get("available") else ""
            dropped = sync_question_type_labels(
                connection, question.question_id, str(labels["primary_type_id"]),
                list(labels["secondary_type_ids"]), resolver,
                expected_evidence_version_id=current_version,
                expected_release_id=question.taxonomy_snapshot.knowledge_graph_release_id,
                source="taxonomy", data_root=self.write_service.data_root,
                question_inputs={question.question_id: question},
                allow_cross_volume=(
                    str((getattr(question, "taxonomy_contract", None) or {})
                        .get("type_candidate_scope") or "") in {"junior", "cumulative"}),
            )
            # A successful no-match is a saved decision, not a failed request.
            # Respect a teacher's type that sync_question_type_labels retained.
            has_type = any(is_type_key(target.stable_key) for row in connection.execute(
                "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point'",
                (question.question_id,)) for target in resolver.resolve(row[0]))
            if not labels["primary_type_id"] and not has_type:
                review = {
                    "status": "type_unclassified",
                    "review_source": "model_result",
                    "operation_id": operation_id,
                    "release_id": question.taxonomy_snapshot.knowledge_graph_release_id,
                    "source_hash": question.source_content_hash,
                    "type_candidate_fingerprint": type_candidate_fingerprint(question.taxonomy_contract),
                    "reason": str(labels["reason"]),
                }
                connection.execute(
                    "INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) "
                    "VALUES(?,'tag_status',?,'taxonomy',?)",
                    (question.question_id, json.dumps(review, ensure_ascii=False, sort_keys=True), model_name),
                )
                from question_bank.services.intake_classification import initial_no_match
                initial_no_match(connection, question, 'types', str(labels['reason']),
                    [row for row in question.taxonomy_contract.get('candidates', {}).get('knowledge', [])
                     if is_type_key(row['id'])])
        return dropped

    def audit_summary(
        self,
        operation_id: str,
        question_ids: Sequence[int],
    ) -> dict[str, Any]:
        retrieval_misses: list[dict[str, Any]] = []
        proposals: list[dict[str, Any]] = []
        retrieval_question_ids: list[int] = []
        proposal_question_ids: list[int] = []
        quality_notes: list[str] = []
        with self._audit_lock:
            rows = [
                (
                    int(question_id),
                    self._audits.get((str(operation_id), int(question_id))),
                )
                for question_id in question_ids
            ]
        for question_id, audit in rows:
            if not isinstance(audit, Mapping):
                continue
            misses = [
                dict(item)
                for item in audit.get("retrieval_misses", [])
                if isinstance(item, Mapping)
            ]
            observed = [
                dict(item)
                for item in audit.get("proposals", [])
                if isinstance(item, Mapping)
            ]
            retrieval_misses.extend(misses)
            proposals.extend(observed)
            quality_notes.extend(str(note) for note in audit.get('quality_notes', []) if str(note).strip())
            if misses:
                retrieval_question_ids.append(question_id)
            if observed:
                proposal_question_ids.append(question_id)
        return {
            "retrieval_misses": retrieval_misses,
            "proposals": proposals,
            "retrieval_miss_question_ids": retrieval_question_ids,
            "proposal_question_ids": proposal_question_ids,
            "quality_notes": list(dict.fromkeys(quality_notes)),
        }


class BankQuestionTypeSuggestionWriter:
    """Adapter that lands model question-type suggestions on the write seam."""

    def __init__(self, *, write_service: QuestionBankWriteService) -> None:
        self.write_service = write_service

    def apply(
        self,
        question: QuestionAnalysisInput,
        suggestion: QuestionTypeSuggestion,
        *,
        model_name: str,
        operation_id: str,
    ) -> Mapping[str, Any]:
        return self.write_service.apply_question_type_suggestion(
            question.question_id,
            suggested_type=suggestion.question_type,
            suggested_subtype=suggestion.essay_subtype,
            question_type_confirmed=question.question_type_confirmed,
            reason=suggestion.reason,
            model_name=model_name,
            operation_id=operation_id,
            analysis_question=question,
        )


def combined_analysis_retry_budget(tagging_service: Any) -> int:
    """Channel automatic-retry budget shared by transport and feedback retries.

    Resolved from the tagging service's policy profile so the runner-level
    feedback retry count always equals the gateway transport retry count for
    the same channel.
    """
    profile = getattr(tagging_service, "_tagging_policy_profile", None)
    policy = policy_from_profile(
        LLMRequestKind.TAGGING,
        profile if isinstance(profile, Mapping) else {},
    )
    return int(policy.max_retries)


class OpenAICombinedAnalysisGateway:
    """Production adapter for the combined tagging analysis.

    Archived exam analysis can retry transport timeouts within its confirmed
    limit. A separate repair budget applies to received but rejected results.
    """

    def __init__(
        self,
        *,
        protocol_adapter: Any,
        model_name: str,
        max_auto_retries: int = 0,
        response_archive: Any | None = None,
        retry_timeouts_twice: bool = False,
        retry_server_errors: bool = False,
        type_only_question_ids: Sequence[int] = (),
        deferred_links: bool = False,
        repair_budget: int = 0,
        criterion_revisions: Mapping[int, int] | None = None,
        exam_marking: Mapping[int, dict] | None = None,
        import_mode: bool = False,
    ) -> None:
        self.exam_marking = exam_marking
        self.import_mode = import_mode
        self.protocol_adapter = protocol_adapter
        self.model_name = str(model_name or "").strip()
        if not self.model_name:
            raise ValueError("model_name must not be empty")
        if isinstance(max_auto_retries, bool) or not isinstance(
            max_auto_retries, int
        ):
            raise ValueError("max_auto_retries must be an integer")
        if not 0 <= max_auto_retries <= 5:
            raise ValueError("max_auto_retries must be between 0 and 5")
        self.retry_timeouts_twice = retry_timeouts_twice
        self.retry_server_errors = retry_server_errors
        self.max_auto_retries = 0 if response_archive is not None else max_auto_retries
        self.response_archive = response_archive
        self.criterion_revisions = dict(criterion_revisions) if criterion_revisions is not None else None
        self.type_only_question_ids = tuple(type_only_question_ids)
        self.deferred_links = deferred_links
        if type(repair_budget) is not int or repair_budget not in (0, 1):
            raise ValueError('repair_budget must be 0 or 1')
        self.repair_budget = repair_budget

    @property
    def max_parallel_requests(self) -> int:
        gateway = getattr(self.protocol_adapter, "gateway", None)
        snapshot = getattr(gateway, "execution_snapshot", None)
        value = None
        governors = getattr(gateway, "governors", None)
        status = getattr(governors, "status", None)
        if callable(status):
            try:
                current = status(
                    getattr(gateway, "governor_scope", ""),
                    snapshot,
                )
            except Exception:
                current = None
            if isinstance(current, Mapping):
                value = current.get("effective_max_in_flight")
        if value is None:
            value = getattr(snapshot, "max_in_flight", 1)
        try:
            return max(1, min(100, int(value)))
        except (TypeError, ValueError):
            return 1

    def analyze(
        self,
        batch: PlannedAnalysisBatch,
        *,
        projection: AnalysisProjection,
        operation_id: str,
        request_id: str,
        should_stop: Callable[[], bool] | None = None,
    ) -> GatewayBatchResponse:
        started = perf_counter()
        allowed_ids = controlled_term_ids_from_questions(batch.questions)
        request_projection = projection
        repair_scopes = {tuple(question.repair_context.get('scopes', ())) for question in batch.questions}
        if self.deferred_links and len(repair_scopes) == 1:
            scope = next(iter(repair_scopes))
            if scope in {('tag',), ('training_criteria',)}:
                request_projection = scope[0]
        archive = self.response_archive
        include_beyond_volume = (self.deferred_links and request_projection == "both"
                                 and not any(question.repair_context for question in batch.questions))
        if include_beyond_volume and archive is not None:
            previous = archive.load(operation_id, request_id)
            if previous is not None and archive.state(previous) == "not_sent":
                previous_schema = saved_analysis_output_schema(previous)
                if previous_schema is not None:
                    include_beyond_volume = any(
                        BEYOND_VOLUME_FIELD in fields for fields in _result_properties(previous_schema))
        output_format = combined_response_format(
            request_projection,
            allowed_term_ids=allowed_ids,
            deferred_links=self.deferred_links,
            include_type_labels=any(q.taxonomy_contract.get("question_type_mode") is True for q in batch.questions),
            type_only=request_projection == "tag" and set(batch.question_ids).issubset(self.type_only_question_ids),
            questions=batch.questions,
            include_beyond_volume=include_beyond_volume,
        )
        request = {
            "text": {"format": output_format},
            "input": _combined_prompt(
                batch, request_projection, output_format["schema"], deferred_links=self.deferred_links,
                exam_marking=self.exam_marking, import_mode=self.import_mode,
            ),
        }
        backfill_receipt = archive is not None and self.criterion_revisions is not None
        receipt_options = {"criterion_revisions": {
            str(qid): self.criterion_revisions[qid] for qid in batch.question_ids
        }} if backfill_receipt else {}
        saved = (archive.prepare(operation_id=operation_id, request_id=request_id,
                 model_name=self.model_name, batch=batch, projection=projection, request=request,
                 type_only_question_ids=self.type_only_question_ids, **receipt_options)
                 if archive is not None else None)
        if saved is not None:
            output_schema = saved_analysis_output_schema(saved)
            response_model = str(saved.get('model_name') or self.model_name)
            output_text = str(saved.get("raw_response") or "")
            normalized_usage = dict(saved.get("usage") or {})
            latency_ms = int(saved.get("latency_ms") or 0)
        else:
            from backend.llm.transport import LLMProtocolAdapter

            output_schema = output_format["schema"]

            def record_attempt(attempt: int) -> Callable[[], None]:
                return archive.record_attempt(operation_id, request_id, attempt)

            options = {}
            if isinstance(self.protocol_adapter, LLMProtocolAdapter):
                options["receive_raw"] = archive is not None
                if self.retry_timeouts_twice:
                    options["retry_timeouts_twice"] = True
                    if self.retry_server_errors:
                        options["retry_server_errors"] = True
                if should_stop is not None:
                    options["should_stop"] = should_stop
                if archive is not None:
                    options["_record_attempt"] = record_attempt
            else:
                if should_stop is not None and should_stop():
                    raise LLMRequestDeferred()
                if archive is not None:
                    restore_attempt = record_attempt(1)
                    if should_stop is not None and should_stop():
                        restore_attempt()
                        raise LLMRequestDeferred()
            try:
                response = self.protocol_adapter.responses(
                    request_kind=LLMRequestKind.TAGGING, model=self.model_name,
                    request_id=request_id, operation_id=operation_id,
                    allow_retry=self.max_auto_retries > 0, kwargs=request, **options,
                )
            except LLMRequestDeferred as exc:
                if self.retry_timeouts_twice and archive is not None:
                    receipt = archive.load(operation_id, request_id)
                    if receipt and archive.state(receipt) == "outcome_unknown":
                        # Cancellation while waiting to retry cannot undo the timed-out send.
                        archive.mark_unknown(operation_id, request_id)
                        raise TimeoutError("上次发送未收到可用结果，后续重试已取消。") from exc
                raise
            except Exception:
                if archive is not None:
                    archive.mark_unknown(operation_id, request_id)
                raise
            output_text = (response_text(response) if backfill_receipt
                           else str(getattr(response, "output_text", "") or ""))
            response_model = str(getattr(response, 'model', '') or self.model_name)
            normalized_usage = usage_fields(response)
            latency_ms = int(round(max(perf_counter() - started, 0.0) * 1000))
            if archive is not None:
                saved = archive.receive(operation_id, request_id, raw_text=output_text,
                    model_name=response_model, usage=normalized_usage, latency_ms=latency_ms,
                    provider_response=response, include_input=False)
        received = GatewayBatchResponse(
            payload={},
            model_name=response_model,
            usage=GatewayUsage(
                prompt_tokens=int(
                    normalized_usage.get("prompt_tokens") or 0
                ),
                completion_tokens=int(
                    normalized_usage.get("completion_tokens") or 0
                ),
                total_tokens=int(
                    normalized_usage.get("total_tokens") or 0
                ),
            ),
            latency_ms=latency_ms,
            output_schema=output_schema,
        )
        if saved is not None and archive.incomplete(saved):
            error = ProjectionValidationError(saved.get("strict_output_error") or "服务商标记本次返回不完整，不能采用原返回。")
            error.response = received
            raise error
        try:
            payload = parse_combined_response(output_text, compatibility=output_schema is None)
        except ProjectionValidationError as exc:
            exc.response = received
            raise
        except (TypeError, ValueError) as exc:
            raise GatewayResponseParseError(
                "combined model response JSON parsing failed",
                raw_text=output_text, response=received,
            ) from exc
        return replace(received, payload=dict(payload))


def parse_combined_response(output_text: str, *, compatibility: bool = True) -> Mapping[str, Any]:
    """Repair JSON syntax locally. Accept historical wrappers in compatibility mode."""
    text = output_text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.I | re.S)
    if fenced:
        text = fenced.group(1)
    try:
        payload = json.loads(text)
    except ValueError:
        # Do not extract just the first object from a broken result array.
        if text.startswith("["):
            raise
        payload = parse_json_object_locally(text).payload
    if compatibility and isinstance(payload, list):
        payload = {"results": payload}
    elif compatibility and isinstance(payload, Mapping) and "results" not in payload and (
        "question_id" in payload or isinstance(payload.get("result"), Mapping)
    ):
        payload = {"results": [payload]}
    if not isinstance(payload, Mapping) or not isinstance(payload.get("results"), list):
        raise ProjectionValidationError("模型返回缺少 results 题目结果列表")
    # Per-question normalization needs the requested identities. Both callers
    # perform it through receive_analysis_results, after this JSON-only step.
    return payload


INPUT_VALIDATION_MESSAGE = "这道题暂时无法完成分析。"
INPUT_FAILURE_MESSAGES = {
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


def load_tagging_candidates(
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
        # A reviewed empty ability (including legacy markers) belongs to its saved analysis.
        from question_bank.services.intake_classification import markers
        intake_marks = markers(conn, question_ids)
        reviewed_abilities = {qid for qid, fields in intake_marks.items()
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
        if (not require_difficulty or difficulty_ready) and ('ability' in seen or qid in reviewed_abilities) and analysis_ownership_satisfied(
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


# Entrance papers have no own volume; their analysis runs under the canonical
# all-junior scope (the governance expands their candidates to every volume).
# 保存结论的题面核对只依赖现行 source_content_hash，它不含册别参数；
# 兼容集里带册别的旧版哈希不影响现行标记的有效性。
ENTRANCE_ANALYSIS_VOLUME = 'bnu24-math-g9-lower'


def analysis_volumes(conn, question_ids, entrance_ids=None) -> dict[int, str | None]:
    """每题的分析册别：学期试卷题用其试卷册别，中考题固定用九下。

    中考题无论传哪一册，题型候选与现行题面哈希都相同（治理层对中考卷
    展开为全初中），统一用 ENTRANCE_ANALYSIS_VOLUME 使补齐分组稳定。
    """
    ids = sorted(int(qid) for qid in question_ids)
    if entrance_ids is None:
        from question_bank.services.question_skill_index import load_skill_inventory
        entrance_ids = load_skill_inventory(conn, ids, include_nodes=False)['entrance_ids']
    result: dict[int, str | None] = {}
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        marks = ','.join('?' for _ in batch)
        for qid, grade, semester, version in conn.execute(
                "SELECT q.id,p.grade,p.semester,p.textbook_version FROM questions q "
                f"LEFT JOIN papers p ON p.id=q.paper_id WHERE q.id IN ({marks})", batch):
            if int(qid) in entrance_ids:
                result[int(qid)] = ENTRANCE_ANALYSIS_VOLUME
            else:
                volume = curriculum_volume(grade=grade, semester=semester,
                                           textbook_version=version)
                result[int(qid)] = volume['id'] if volume else None
    return {qid: result.get(qid) for qid in ids}


def load_inputs_by_volume(db_path: Path, data_root: Path, question_ids, *,
                          load_failures: dict[int, str] | None = None,
                          entrance_ids: set[int] | None = None) -> list[QuestionAnalysisInput]:
    """按每题分析册别分组读取分析输入；题目顺序与册别无关。"""
    ids = sorted({int(qid) for qid in question_ids})
    if not ids:
        return []
    from question_bank.services.question_read_service import _read_connection
    with _read_connection(db_path) as conn:
        volumes = analysis_volumes(conn, ids, entrance_ids)
    groups: dict[str, list[int]] = {}
    for qid in ids:
        groups.setdefault(volumes.get(qid) or '', []).append(qid)
    loader = QuestionAnalysisInputLoader(db_path=db_path, data_root=data_root)
    loaded = []
    for volume_id, group in sorted(groups.items()):
        loaded.extend(loader.load(group, curriculum_volume_id=volume_id,
                                  load_failures=load_failures))
    return loaded


class QuestionAnalysisInputLoader:
    """Load controlled rich text and actual image bodies for the module."""

    def __init__(self, *, db_path: Path, data_root: Path,
                 external_connection: sqlite3.Connection | None = None) -> None:
        self.db_path = Path(db_path)
        self.data_root = Path(data_root)
        self.external_connection = external_connection

    def load(
        self,
        question_ids: Sequence[int],
        *,
        taxonomy_contracts: Mapping[int, Mapping[str, Any]] | None = None,
        curriculum_volume_id: str | None = None,
        load_failures: MutableMapping[int, str] | None = None,
        verify_content: bool = True,
        include_word_blocks: bool = True,
        include_assets: bool = True,
        include_image_content: bool = True,
        image_metadata_out: MutableMapping[int, tuple] | None = None,
    ) -> tuple[QuestionAnalysisInput, ...]:
        if verify_content and (not include_assets or not include_image_content):
            raise ValueError('Source verification requires complete assets')
        ids = tuple(dict.fromkeys(int(value) for value in question_ids))
        if not ids or any(value <= 0 for value in ids):
            raise ValueError("question_ids must contain positive integers")
        placeholders = ",".join("?" for _ in ids)
        from question_bank.solution_evidence.part_assessments import reading
        with reading(self.db_path, connection=self.external_connection) as connection:
            rows = connection.execute(
                f"""
                SELECT q.id, q.question_text, q.answer_text,
                       q.question_number, q.question_type,
                       q.image_paths, q.has_images, q.is_deleted,
                       p.grade, p.semester, p.textbook_version,
                       p.exam_type, p.district, p.title AS paper_title
                FROM questions q
                LEFT JOIN papers p ON p.id = q.paper_id
                WHERE q.id IN ({placeholders})
                """,
                ids,
            ).fetchall()
            # 解答题子类标签随题一并加载，供题组划分（证明/画图单题成批）；
            # 只进 TaggingContext，不进入任何模型提示词。
            tag_rows = connection.execute(
                f"""
                SELECT question_id, tag_type, tag_value
                FROM question_tags
                WHERE tag_type IN (?, 'special_type')
                  AND question_id IN ({placeholders})
                ORDER BY question_id, id
                """,
                (ESSAY_SUBTYPE_TAG, *ids),
            ).fetchall()
            evidence_parts_by_id = load_evidence_parts_for_tagging(
                self.db_path, ids, connection=connection,
            ) if include_assets and include_image_content else {}
        tags_by_id: dict[int, dict[str, list[str]]] = {}
        for tag_row in tag_rows:
            tag_value = str(tag_row["tag_value"] or "").strip()
            if not tag_value:
                continue
            question_tags = tags_by_id.setdefault(int(tag_row["question_id"]), {})
            bucket = question_tags.setdefault(str(tag_row["tag_type"]), [])
            if tag_value not in bucket:
                bucket.append(tag_value)
        by_id = {int(row["id"]): row for row in rows}
        # SQLite reads remain on the caller's thread, including when an
        # external transaction was supplied. Only immutable rows and local
        # assets are processed concurrently; map retains the requested order.
        def load_one(question_id: int) -> QuestionAnalysisInput:
            row = by_id.get(question_id)
            if row is None or bool(row["is_deleted"]):
                raise KeyError(question_id)
            rich = load_question_rich_content(
                question_id,
                root=self.data_root / "question_bank" / "rich_content",
                strict=True,
            ) or {} if include_assets else {}
            question_blocks = _safe_blocks(rich.get("question_blocks"))
            answer_blocks = _safe_blocks(rich.get("answer_blocks"))
            visible_question_paths = [*_marker_paths(row["question_text"]), *_rich_paths(question_blocks)]
            question_paths = _dedupe_paths(
                [
                    *visible_question_paths,
                    *_stored_paths(row["image_paths"]),
                ]
            ) if include_assets else []
            answer_paths = _dedupe_paths(
                [
                    *_marker_paths(row["answer_text"]),
                    *_rich_paths(answer_blocks),
                ]
            ) if include_assets else []
            image_hashes_by_path: dict[str, str] = {}
            question_images = self._images(
                question_paths,
                role="question",
                image_hashes_by_path=image_hashes_by_path,
                metadata_only=not include_image_content,
            )
            answer_images = self._images(
                answer_paths,
                role="answer",
                image_hashes_by_path=image_hashes_by_path,
                metadata_only=not include_image_content,
            )
            if include_assets and include_image_content:
                for role, paths in (("题面", visible_question_paths), ("答案", answer_paths)):
                    if any(path not in image_hashes_by_path for path in paths):
                        raise ValueError(f"第 {question_id} 题的{role}缺少实际图片，尚未发送。")
            images = tuple([*question_images, *answer_images])
            if image_metadata_out is not None:
                image_metadata_out[question_id] = (images if not include_image_content else
                    tuple((image.role, image.mime_type, image.sha256) for image in images))
            # This flag is the question-side requirement. Answer illustrations
            # keep their original role and cannot satisfy a missing stem image.
            has_images = bool(row["has_images"]) or bool(question_paths)
            # Analysis must still see the original marks. Never restore an
            # outdated source after the teacher has changed the bank stem.
            question_text = str(row["question_text"] or "")
            original = rich.get("source_question_text")
            if isinstance(original, str) and clean_stem_text(original) == question_text:
                question_text = original
            return QuestionAnalysisInput(
                question_id=question_id,
                tagging_context=TaggingContext(
                    question_text=question_text,
                    answer_text=str(row["answer_text"] or ""),
                    question_number=str(
                        row["question_number"] or ""
                    ),
                    question_type=str(row["question_type"] or ""),
                    grade=str(row["grade"] or ""),
                    semester=str(row["semester"] or ""),
                    textbook_version=str(
                        row["textbook_version"] or ""
                    ),
                    curriculum_volume_id=str(
                        curriculum_volume_id or ""
                    ).strip(),
                    exam_type=str(row["exam_type"] or ("中考" if "中考" in str(row["paper_title"] or "") and not re.search("模拟|模考|一模|二模|三模|适应性", str(row["paper_title"])) else "")),
                    district=str(row["district"] or ""),
                    has_images=has_images,
                    existing_tags_by_dimension=tags_by_id.get(question_id, {}),
                    evidence_parts=tuple(
                        evidence_parts_by_id.get(question_id, ())
                    ),
                ),
                rich_question_blocks=tuple(
                    _public_block(item) for item in (question_blocks if include_image_content else ())
                ),
                rich_answer_blocks=tuple(
                    _public_block(item) for item in (answer_blocks if include_image_content else ())
                ),
                word_question_blocks=tuple(
                    _word_block(item, image_hashes_by_path)
                    for item in (_question_content_blocks(question_blocks) if include_word_blocks else ())
                ),
                word_answer_blocks=tuple(
                    _word_block(item, image_hashes_by_path)
                    for item in (answer_blocks if include_word_blocks else ())
                ),
                images=images if include_image_content else (),
                taxonomy_contract=(
                    (taxonomy_contracts or {}).get(question_id, {})
                ),
            )
        def try_load_one(question_id: int) -> QuestionAnalysisInput | tuple[int, str]:
            if load_failures is not None:
                row = by_id.get(question_id)
                if row is None or bool(row["is_deleted"]):
                    return question_id, "question_not_found"
                if not str(row["question_text"] or "").strip():
                    return question_id, "question_text_unavailable"
            try:
                question = load_one(question_id)
                # verify_content=False 的普通读取不主动算内容摘要，留给按需惰性计算；
                # 写入与采用边界保持默认 True，仍在上游校验完整内容。
                if verify_content:
                    question.source_content_hash
                return question
            except RichContentReadError as exc:
                if load_failures is None:
                    raise
                return question_id, exc.code
            except ValueError:
                if load_failures is None:
                    raise
                return question_id, "question_content_unreadable"

        with batch_file_reads(self.data_root), source_content_hash_reuse() as hash_reuse:
            if len(ids) < 8 or not include_assets:
                loaded = [try_load_one(question_id) for question_id in ids]
            else:
                def load_with_hashes(question_id: int):
                    item = try_load_one(question_id)
                    return item, hash_reuse.values

                context = copy_context()
                with ThreadPoolExecutor(max_workers=4, thread_name_prefix="question-assets") as pool:
                    completed = list(pool.map(lambda qid: context.copy().run(load_with_hashes, qid), ids))
                loaded = [item for item, _ in completed]
                hash_reuse.merge_worker_values(
                    values for item, values in completed if isinstance(item, QuestionAnalysisInput)
                )
        result: list[QuestionAnalysisInput] = []
        for item in loaded:
            if isinstance(item, QuestionAnalysisInput):
                result.append(item)
            elif load_failures is not None:
                load_failures[item[0]] = item[1]
        return tuple(result)

    def _images(
        self,
        paths: Sequence[str],
        *,
        role: str,
        image_hashes_by_path: dict[str, str] | None = None,
        metadata_only: bool = False,
    ) -> list:
        result: list[QuestionAnalysisImage] = []
        for saved_path in paths:
            try:
                resolved = resolve_question_bank_asset_path(
                    saved_path,
                    data_root=self.data_root,
                    search_subdirs=(
                        "question_bank/extracted_images",
                        "question_bank/previews",
                    ),
                )
            except (OSError, ValueError):
                continue
            if not file_is_file(resolved):
                continue
            mime = (
                mimetypes.guess_type(resolved.name)[0]
                or "application/octet-stream"
            )
            try:
                if metadata_only:
                    from question_bank.services.file_cache import question_identity_map
                    from hashlib import sha256
                    info = resolved.stat()
                    if (mime not in {'image/jpeg', 'image/png', 'image/webp', 'image/gif'}
                            or not 0 < info.st_size <= 20 * 1024 * 1024):
                        continue
                    identities = question_identity_map(self.data_root)
                    key = ('image-bytes', str(resolved), info.st_dev, info.st_ino,
                           info.st_size, info.st_mtime_ns, info.st_ctime_ns)
                    digest = identities.get(key)
                    if not isinstance(digest, str) or len(digest) != 64:
                        digest = sha256(cached_file_bytes(resolved)).hexdigest()
                        identities.put(key, digest)
                    result.append((role, mime, digest))
                    continue
                image = QuestionAnalysisImage(
                    role=role,  # type: ignore[arg-type]
                    mime_type=mime,
                    content=cached_file_bytes(resolved),
                )
                result.append(image)
                if image_hashes_by_path is not None:
                    image_hashes_by_path[str(saved_path)] = image.sha256
            except (OSError, ValueError):
                continue
        return result


def question_analysis_input_from_config_source(
    source: Mapping[str, Any],
    *,
    question_id: int,
    curriculum_volume_id: str,
    taxonomy_contract: Mapping[str, Any] | None = None,
    images: Sequence[QuestionAnalysisImage] = (),
) -> QuestionAnalysisInput:
    """Adapt an in-memory config question/answer block without writing it first."""
    image_semantics = source.get("semantic_source") == "images"
    has_answer_image = any(image.role == "answer" for image in images)
    default_answer_source = "images" if image_semantics else "text"
    image_answer = source.get("answer_semantic_source", default_answer_source) == "images"
    if image_semantics:
        if not any(image.role == "question" for image in images):
            raise ValueError("PDF 题目缺少题干裁图，不能用识别文字代替完整题面分析")
        word_answer = {key: source[key] for key in (
            'answer_text', 'reference_answer', 'answer', 'canonical_answer',
            'rich_answer_blocks', 'answer_blocks', 'reference_solution') if key in source
        } if source.get('answer_semantic_source') == 'text' else {}
        source = {
            **source,
            "question_text": "题目内容以随附的题干图像为准，请从图像读取完整题目、选项、公式与小问。",
            "answer_text": "参考答案以随附答案图像为准。" if has_answer_image else "",
            "text": "", "content": "", "stem": "",
            "reference_answer": "", "answer": "", "canonical_answer": "",
            "rich_question_blocks": (), "question_blocks": (),
            "rich_answer_blocks": (), "answer_blocks": (), "reference_solution": {},
            **word_answer,
        }
    question_text = _first_source_text(
        source,
        "question_text",
        "text",
        "content",
        "stem",
    )
    if not question_text:
        raise ValueError("config source question text must not be empty")
    answer_text = _first_source_text(
        source,
        "answer_text",
        "reference_answer",
        "answer",
        "canonical_answer",
    )
    if not image_semantics and source.get("question_blocks") and source.get("question_html"):
        question_text = str(source["question_html"])
    if not image_answer and not source.get("answer_confirmed") and source.get("answer_blocks"):
        solution = [str(source[key]).strip() for key in ("answer_html", "analysis_html") if source.get(key)]
        answer_text = "\n".join(dict.fromkeys(solution)) or answer_text
    question_blocks = _safe_blocks(
        source.get("rich_question_blocks")
        or source.get("question_blocks")
    )
    answer_blocks = _safe_blocks(
        source.get("rich_answer_blocks")
        or source.get("answer_blocks")
    )
    reference_solution = source.get("reference_solution")
    normalized_images = tuple(images)
    return QuestionAnalysisInput(
        question_id=int(question_id),
        semantic_source="images" if image_semantics else "text",
        answer_semantic_source="images" if image_answer else "text",
        exam_source_type=str(source.get("printed_question_type") or ""),
        original_pdf_answer_crop=str(source.get("_original_pdf_answer_crop") or ""),
        pdf_answer_cell=tuple(source.get("pdf_answer_cell") or ()),
        question_type_confirmed=(
            source.get("question_type_confirmed") is True
        ),
        tagging_context=TaggingContext(
            question_text=question_text,
            answer_text=answer_text,
            question_number=_first_source_text(
                source,
                "question_number",
                "question_id",
                "id",
            ),
            question_type=_first_source_text(
                source,
                "question_type",
                "type",
            ),
            grade=_first_source_text(source, "grade"),
            semester=_first_source_text(source, "semester"),
            textbook_version=_first_source_text(
                source,
                "textbook_version",
            ),
            curriculum_volume_id=str(curriculum_volume_id or "").strip(),
            exam_type=_first_source_text(source, "exam_type"),
            district=_first_source_text(source, "district"),
            has_images=any(image.role == "question" for image in normalized_images) or bool(source.get("has_images")),
        ),
        # Config-source manifests may contain controlled local asset names.
        # Images are attached as bodies below, so only path-free text is sent
        # to an external model.
        rich_question_blocks=tuple(_public_block(item) for item in question_blocks),
        rich_answer_blocks=tuple(_public_block(item) for item in answer_blocks),
        word_question_blocks=tuple(
            _word_block(item, {})
            for item in _question_content_blocks(question_blocks)
        ),
        word_answer_blocks=tuple(_word_block(item, {}) for item in answer_blocks),
        images=normalized_images,
        taxonomy_contract=taxonomy_contract or {},
        reference_solution=(
            dict(reference_solution)
            if isinstance(reference_solution, Mapping)
            else {}
        ),
    )


_KNOWLEDGE_TREE_FORMAT = (
    "knowledge 候选按“章→节→细项”分层列出，与逐条列表等价，下级条目放在 items。"
    "无说明的条目写成 [id, 本级名称, roles]，其余写成对象。id 是稳定编号，完整名称由各级名称用“｜”依次相连。"
    "roles 是 allowed_roles 的简写：D=只可 direct，P=只可 supporting_prerequisite，DP=两者皆可；"
    "未写 roles 表示不限角色，对象另写 allowed_roles 时以其为准。"
    "core=true 表示 usage 为 direct_core；写出 usage 时按其原值理解，未写为普通可关联条目。"
    "对象未写 include_scope 或 observable_evidence 时与 definition 相同。"
)
_ROLE_CODES = {("direct", "supporting_prerequisite"): "DP", ("supporting_prerequisite",): "P", ("direct",): "D"}


def _knowledge_tree(items: list[dict[str, Any]]) -> list[Any]:
    """Emit a flat knowledge list as a 章→节→细项 tree with shortened names."""
    by_id = {item["id"]: item for item in items}
    children: dict[str, list[dict[str, Any]]] = {}
    roots: list[dict[str, Any]] = []
    for item in items:
        parent_id = str(item.get("parent_id") or "")
        if parent_id and parent_id in by_id and parent_id != item["id"]:
            children.setdefault(parent_id, []).append(item)
        else:
            roots.append(item)

    placed: set[str] = set()

    def node(item: dict[str, Any], parent_full_name: str) -> Any:
        placed.add(item["id"])
        full_name = str(item.get("name") or "")
        prefix = parent_full_name + "｜" if parent_full_name else ""
        short_name = (
            full_name[len(prefix):]
            if prefix and full_name.startswith(prefix) and full_name[len(prefix):]
            else full_name
        )
        fields: dict[str, Any] = {}
        roles = item.get("allowed_roles")
        if isinstance(roles, list):
            if roles and set(roles) <= {"direct", "supporting_prerequisite"}:
                fields["roles"] = _ROLE_CODES[
                    tuple(r for r in ("direct", "supporting_prerequisite") if r in roles)
                ]
            else:
                fields["allowed_roles"] = roles
        usage = item.get("usage")
        if usage == "direct_core":
            fields["core"] = True
        elif usage not in (None, "", "mapped"):
            fields["usage"] = usage
        definition = item.get("definition")
        for key in ("definition", "include_scope", "exclude_scope", "observable_evidence", "anchors"):
            value = item.get(key)
            if not value:
                continue
            if key in ("include_scope", "observable_evidence") and value == definition:
                continue
            fields[key] = value
        child_nodes = [
            node(child, full_name)
            for child in children.get(item["id"], [])
            if child["id"] not in placed
        ]
        if not child_nodes and set(fields) <= {"roles"}:
            leaf = [item["id"], short_name]
            if "roles" in fields:
                leaf.append(fields["roles"])
            return leaf
        result: dict[str, Any] = {"id": item["id"], "name": short_name, **fields}
        if child_nodes:
            result["items"] = child_nodes
        return result

    tree = [node(item, "") for item in roots if item["id"] not in placed]
    for item in items:
        if item["id"] not in placed:
            tree.append(node(item, ""))
    return tree


def _order_free(value: Any) -> Any:
    """Normalize a value for order-insensitive equality keys only."""
    if isinstance(value, Mapping):
        return {str(key): _order_free(item) for key, item in value.items()}
    if isinstance(value, list):
        return sorted(
            (_order_free(item) for item in value),
            key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True),
        )
    return value


def _prompt_rows(items: list[dict[str, Any]]) -> list[dict[str, Any]] | dict[str, Any]:
    """Losslessly factor repeated field names and common values in a catalog."""
    groups: list[tuple[tuple[str, ...], list[dict[str, Any]]]] = []
    for item in items:
        keys = tuple(item)
        if not groups or groups[-1][0] != keys:
            groups.append((keys, []))
        groups[-1][1].append(item)
    tables = []
    for keys, rows in groups:
        defaults = {key: rows[0][key] for key in keys if key not in {"id", "name"}
                    and len(rows) > 1 and all(row[key] == rows[0][key] for row in rows)}
        columns = [key for key in keys if key not in defaults]
        table: dict[str, Any] = {"columns": columns, "rows": [[row[key] for key in columns] for row in rows]}
        if defaults:
            table["defaults"] = defaults
        tables.append(table)
    compact = {"tables": tables}
    size = lambda value: len(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    return compact if size(compact) < size(items) else items


def _prompt_candidate_contract(
    contract: Mapping[str, Any],
    *,
    include_knowledge: bool = True,
    include_tags: bool = True,
) -> dict[str, Any]:
    """Shrink a taxonomy contract for the prompt.

    Tag-only requests retain the type candidates needed for whole-question
    labels. Other knowledge candidates and the curriculum volume are needed
    only by evidence requests.
    """
    compact: dict[str, Any] = {}
    for key in (
        "schema_version",
        "attribute_definition_revision",
        "taxonomy_revision",
        "knowledge_graph_release_id",
        "allowed_dimensions",
        "question_type_mode",
    ):
        if key in contract:
            compact[key] = contract[key]
    rules = contract.get("rules")
    if isinstance(rules, Mapping):
        compact["rules"] = {
            key: value for key, value in rules.items()
            if key != "curriculum" and (include_knowledge or key != "knowledge")
            and (include_tags or key != "unknown")
        }
    candidates = contract.get("candidates")
    if isinstance(candidates, Mapping):
        prompt_candidates: dict[str, Any] = {}
        for dimension, items in candidates.items():
            if not isinstance(items, list) or (
                not include_knowledge
                and str(dimension) == "knowledge"
                and contract.get("question_type_mode") is not True
            ):
                continue
            filtered = [
                {
                    "id": str(item.get("id") or ""),
                    "name": str(item.get("name") or ""),
                    **({key: item[key] for key in (
                        "usage", "parent_id", "definition", "include_scope", "exclude_scope", "observable_evidence", "anchors", "allowed_roles",
                    ) if key in item}),
                }
                for item in items
                if isinstance(item, Mapping) and str(item.get("id") or "").strip()
                and (include_knowledge or str(dimension) != "knowledge" or is_type_key(item.get("id")))
            ]
            if str(dimension) == "knowledge" and filtered:
                prompt_candidates[str(dimension)] = {
                    "format": _KNOWLEDGE_TREE_FORMAT,
                    "chapters": _knowledge_tree(filtered),
                }
            else:
                prompt_candidates[str(dimension)] = _prompt_rows(filtered)
        compact["candidates"] = prompt_candidates
    volume = contract.get("curriculum_volume")
    if not include_knowledge:
        volume = None
    if isinstance(volume, Mapping):
        sections: list[dict[str, str]] = []
        raw_sections = volume.get("sections")
        if isinstance(raw_sections, list):
            for item in raw_sections:
                if not isinstance(item, Mapping):
                    continue
                item_id = str(item.get("id") or "").strip()
                if not item_id:
                    continue
                sections.append(
                    {
                        "id": item_id,
                        "name": str(
                            item.get("name") or item.get("label") or ""
                        ),
                        "chapter_name": str(item.get("chapter_name") or ""),
                    }
                )
        compact["curriculum_volume"] = {
            "id": volume.get("id"),
            "label": volume.get("label"),
            "sections": sections,
        }
    return compact


def model_question_material(question):
    """Project stored paragraphs to transport text, retaining inline positions without local paths."""
    from backend.document_parsing.question_blocks import rich_text_for_model
    result = {}
    for role, label in (("question", "题图"), ("answer", "答案图")):
        text = str(getattr(question.tagging_context, role+"_text") or "")
        order = {}
        def reference(match):
            path = match.group("path").strip()
            return f"〔{label}{order.setdefault(path, len(order)+1)}〕"
        projected_text = _IMAGE_MARKER.sub(reference, text)
        if "[[IMAGE:" in projected_text.upper():
            raise ValueError(f"第 {question.question_id} 题的{label}标记不完整，尚未发送。")
        result[role+"_text"] = rich_text_for_model(projected_text)
        if len(order) > sum(im.role == role for im in question.images):
            raise ValueError(f"第 {question.question_id} 题的{label}缺少实际图片，尚未发送。")
    if question.images:
        result["image_refs"] = [{"role": im.role, "sha256": im.sha256} for im in question.images]
    return result


def model_image_parts(question_id, images):
    parts = []
    for image in images:
        parts.extend([{"type": "input_text", "text":
            f"question_id={question_id};image_role={image.role};sha256={image.sha256}"},
            {"type": "input_image", "image_url": image.data_url()}])
    return parts


def _result_properties(output_schema: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    item_schema = output_schema["properties"]["results"]["items"]
    return [option["properties"] for option in item_schema.get("anyOf", [item_schema])]


def _combined_prompt(
    batch: PlannedAnalysisBatch,
    projection: AnalysisProjection,
    output_schema: Mapping[str, Any],
    *, deferred_links: bool = False,
    exam_marking: Mapping[int, dict] | None = None,
    import_mode: bool = False,
) -> list[dict[str, Any]]:
    variants = _result_properties(output_schema)
    report_beyond_volume = any(BEYOND_VOLUME_FIELD in fields for fields in variants)
    regular_fields = [fields for fields in variants if "dependencies" not in fields]
    output_fields = next((fields for fields in regular_fields if "result_answer" not in fields),
                         regular_fields[0] if regular_fields else {})
    compact_ids = {qid for fields in variants if "result_answer" in fields
                   for qid in fields["question_id"]["enum"]}
    dependency_choices = {
        qid: {step: rule["items"].get("enum", []) for step, rule in fields["dependencies"]["properties"].items()}
        for fields in variants if "dependencies" in fields for qid in fields["question_id"]["enum"]
    }
    include_evidence = "solution_evidence" in output_fields
    solution_volume_by_question = {
        item.question_id: item.tagging_context.curriculum_volume_id
        for item in batch.questions
        if include_evidence and item.exam_source_type is not None
        and item.question_id not in compact_ids and item.question_id not in dependency_choices
        and item.tagging_context.curriculum_volume_id
        and item.reference_solution.get("trust_level", "absent") == "absent"
        and not item.tagging_context.answer_text and not item.rich_answer_blocks
        and not any(image.role == "answer" for image in item.images)
    }
    solution_chapters = {}
    if solution_volume_by_question:
        chapters = []
        for volume in load_curriculum_catalog()["volumes"]:
            chapters.append({
                "册别": volume["label"],
                "章节": [chapter["label"] for chapter in volume["chapters"]],
            })
            if volume["id"] in solution_volume_by_question.values():
                solution_chapters[volume["id"]] = list(chapters)
    part_schema = (
        output_fields["solution_evidence"]["properties"]["parts"]["items"]
        if include_evidence else None
    )
    part_id_source = (
        "solution_evidence.parts 的位置编号（依次为 part-1、part-2……）"
        if include_evidence else "question.evidence_parts 中已有的小问编号"
    )
    point_id_source = (
        "按小问及其判定点的数组位置生成的编号（如 part-2-step-1）"
        if include_evidence else "question.evidence_parts 中已有的判定点编号"
    )
    instructions = (
        "只分析列出的初中数学题。每个列出的 question_id 必须恰好返回一条结果，"
        "顶层必须为 {\"results\":[...]}，每条结果直接包含 question_id，"
        "不要再套 result 对象，不得串题或混用候选。"
        "一道题在 results 中只返回一个对象，禁止按小问拆成多条结果。"
        "除公式、变量、选项字母、机器标识和原答案片段外，所有教师可见自由文本"
        "必须使用简体中文；返回英文说明即为失败。"
        "按请求的输出格式填写字段。出现 repair_context 时，使用其中的 validation_error、"
        "validation_issues、allowed_changes、immutable_fields 和 previous_result；"
        "只修复已列出的问题，保留正确内容，按本次格式返回该范围的完整结果。"
    )
    if report_beyond_volume:
        instructions += (
            "按 curriculum_volume_id 核对题干和所附参考答案。若解题必须用到后续学期知识，"
            "或参考答案实际用了后续知识，在 beyond_volume_solution 填最早适用册别、超册概念和简短原因。"
            "只判断实际使用的知识。未超册、只有设想中的超册另解或无法确认时填 null。"
        )
    if solution_chapters:
        instructions += (
            "带 solution_scope 的考试题没有原答案，请独立求解。solution_scope 指向顶层"
            " solution_chapters 中对应册别的章节清单。新写的参考解答、解题步骤和评分判定"
            "必须只使用清单中的章节知识和基础运算。能用已学方法解出时，不能改用后续章节的捷径。"
            "逐小问检查范围，无法写出可靠的范围内解法时须说明原因，不得捏造推导。"
        )
        if report_beyond_volume:
            instructions += (
                "若确实必须使用后续知识，在 beyond_volume_solution 标明首次需要的册别、知识及原因。"
            )
    if dependency_choices:
        instructions += (
            "带 dependency_choices 的题只返回 question_id 和 dependencies。逐个检查列出的步骤在原解答中实际用到"
            "本小问前面的哪些步骤，从该步提供的编号中选取。直接使用题设或独立完成时返回空数组。"
            "原有引用正确的部分要保留，不要为通过检查而删去真实依据。"
        )
    if compact_ids:
        instructions += (
            "带 source_result 的题按精简格式：先独立核对唯一的选项或这一空的完整答案。"
            "一致时 result_answer 原样填写 source_result，reference_assessment 填 consistent；"
            "有冲突或无法判断时分别填 conflict 或 insufficient，并说明原因。"
            "填空的 accepted_forms 最多 3 条，只写符合初中数学规范且数学形式不同的等价完整结果。"
            "标准答案本身、全角/半角、空格等排版差异不列入，无则留空。"
            "part_features 用一个对象给出本题难度特征，省去 part_id。"
            "选择、填空都要根据题意判断特殊考法，将符合的已发布词条 id 写入 special_type_tags。没有合适词条时返回空数组。"
            "只按该题格式返回，不输出解答过程、扣分规则、判定点、解答任务或题型建议。"
            "选择题的错法可按真实错误选项写；填空用 wrong_answer 或 observation。"
        )
        if include_evidence:
            instructions += (
                "下文的完整格式规则以及 evidence_examples 和其中的检查表仅用于完整格式题。"
                "同批带 source_result 的题继续使用精简格式。"
            )
    if "tag_analysis" in output_fields:
        instructions += (
            "tag_analysis 的 method_tags、thought_tags、ability_tags、"
            "math_model_tags、special_type_tags "
            "只能逐字照抄该题 candidate_contract 中对应维度候选条的 id，不得填写名称、"
            "改写或自造；按候选 definition、include_scope、exclude_scope 与 anchors 核对条件。"
            f"{ABILITY_TAG_INSTRUCTIONS}其他维度没有依据时也留空。"
            "不再输出整题知识点、前置知识、易错点、章与小节归属、学生层次、教学阶段与 "
            "canonical_knowledge_id：题目知识点与前置知识归属全部由判定点关联派生。"
            "tag_analysis.predicted_error_patterns：选择题必须逐一分析题干真实出现的每个"
            "错误选项，每个错误选项各写一条 option 触发，正确选项不写；非选择题预测"
            "0–3 种最可能的具体错法。category 只能取 7 个错误大类之一"
            f"（{'、'.join(predicted_pattern_categories())}）；"
            "pattern 是本题具体错法名（如“64 的平方根只写 8”），不写“运算错误”"
            "这类泛词；explanation 用一句话说明选项或做法为何可能出错，不能当作"
            "学生真实心理过程或人数；trigger_kind 只能取 option、wrong_answer、step、observation，"
            "trigger_value 对应填选项字母、错误答案、出错判定点编号或空串（observation 时留空）。"
            "拿不准就留空，不要硬凑。"
            "tag_analysis.part_features 的难度特征包括 solo"
            "（1 单点/2 多点/3 关联/4 拓展抽象）、reasoning（0 直接识别或代公式/"
            "1 三步以内推理或转化/2 超过三步或多次连续转化）、computation"
            "（0 无或口算/1 常规数值或简单符号运算/2 复杂符号运算）、context"
            "（0 无情境/1 熟悉生活情境/2 陌生、科学跨学科、数学文化或新定义情境）、"
            "context_kind（无情境/生活情境/科学跨学科/数学文化/新定义）、hidden"
            "（0 条件直接给出/1 一次转化或一个隐含条件/2 需辅助构造或多个隐含条件）、"
            "cases（0 不分类/1 两种情况/2 三种及以上或需判断存在性）、param_dynamic"
            "（0 否/1 含参数或动点）、trap（0/1）、knowledge（0 一个知识点/1 两个/"
            "2 三个及以上），全部给完后给一句 evidence。"
            "多小问逐问评估，不把一问难度复制给其余问。"
            "只报告逐小问难度特征；整题难度由程序使用统一公式计算。"
        )
        if "result_answer" not in output_fields:
            instructions += (
                "完整格式题的有依据新标签放在 proposed_tags，每字段最多1个。"
                "解答题的 special_type 子类按学生实际产出的形式判定，另判断是否属于综合与实践。"
                f"完整格式题的 step 触发须引用{point_id_source}，逐小问难度的 part_id 必须与{part_id_source}完全一致。"
            )
    instructions += (
        "按 trust_level 对待 reference_solution：teacher_confirmed 是教师确认依据；"
        "source_extracted 是未确认参考，可能不完整或自相矛盾，应以题干、配图和数学推理"
        "为准，不得机械抄写；absent 表示没有参考。不得编造被缺失配图挡住的内容。"
    )
    if include_evidence:
        instructions += (
            "reference_assessment 只能是 "
            "consistent、conflict 或 insufficient，并给一句简短 reference_assessment_reason。"
            "核对最终答案或结论。最终答案正确时填 consistent，即使来源解析有笔误或论证缺失。"
            "只有题干、配图或原解上下文能唯一确定原意时，才在参考解答和判定点中纠正误写的字、符号或数值。"
            "解答题已给出解答过程时，full_answer 沿用原方法，逐步保留原解的内容和顺序。不得借纠错增删、拆并、调换推导步骤或换用另一种解法。"
            "例如原解用代入法写出 x=2×2=5，后文用 x=4 验算，只将 5 改为 4，仍保留代入法。"
            "原解省略的推导保持省略，无法确定的疑似笔误保留原文。"
            "原解的篇幅不决定判定点数。学生的等价写法和其他解法仍按题目要求判定。"
            "最终答案有实质矛盾才填 conflict，依据不足以判断时填 insufficient。"
            "conflict 只是教师警告，不得作为省略可用评分结构的理由。"
        )
    if "question_type_suggestion" in output_fields:
        instructions += (
            "question_type_confirmed=false 时，已有题型仅供参考。"
            "完整格式题必须返回 question_type_suggestion："
            "question_type 只能取 选择题、多选题、填空题、解答题；按题面实际要求返回题型和理由。"
            "question_type_confirmed=true 的题型是教师确认事实，question_type_suggestion "
            "必须与之一致。解答题能明确子类时 essay_subtype 填画图、计算或证明，"
            "其余情况该字段填 null。"
        )
    if "essay_tasks" in output_fields:
        instructions += (
            "完整格式题的 essay_tasks 对解答题逐问返回，其他题型返回空数组。"
            "label 与 solution_evidence 中原题小问位置一致。"
            "tasks 只录题面要求交付的结果，同一问作图并证明可列两项。"
            "由给出的数和常数直接算结果归数值计算。先化简再求值，或根据字母间的给定关系整理代数式求其值，归化简求值。"
            "题面同一项化简求值若对应几个解题资料位置，各相关位置统一记化简求值。题面分问时按各问的要求归类。"
            "求明确几何对象的长、角、面积或点坐标归几何求量。题面要求写出函数关系式归求函数关系式。"
            "求一般数量、票价、速度或范围等用求指定量。basis 直接写明具体所求，如求两种商品的单价或写出售价的取值范围。"
            "题面要求解给定的不等式时，按题面归解不等式或解不等式组。"
            "从实例归纳并写出一般规律归规律归纳。在开放探究中提出可能成立的结论归提出猜想。验证或证明已有猜想按题面要求归类。"
            "作法说明随作图归类。另要求证明时记证明。读作图痕迹求长归几何求量，解答自添辅助线不列作图。"
            "几何作图须题面明确要求用尺规才填尺规，明确限用一把直尺（包括带直角的尺子）才填仅用直尺，明确无刻度才细分。"
            "允许使用或不要求使用尺规、要求线段画直均不构成限用条件。无工具限制填未指定，限制因材料缺失无法确认填待核对，格点单列。"
            "对象仅填直接对象。应用要解决现实问题，装饰背景不算。purpose 填简短实际目的，同一题各问服务同一目的时写同一短语，非应用填空串。basis 简述题面依据。"
            "缺图、任务不明或无适合细类填写 pending_reason，保留该问已明确的任务；已判完整时填空串。"
        )
    evidence_instructions = """先从题面找学生要交的答案。source_tasks、expected_part_count 和 explicit_part_labels 是预览提示，按实际独立作答的位置保留原编号和次序。条件、供判断的多条命题、材料和备选项不能拆成独立小问。整题只选一次就只设一个结果点；真正分别作答的多问逐问保留。
- solution_evidence 不含分值或内部编号，程序生成小问和判定点编号。exact_objective、short_answer_points 只为独立答案项设点，proof_obligations、visual_requirements、depends_on 为空。独立填空同一空的整组答案缺项即未达成。解答题内仅填结果且各项可独立给分时，允许每个独立完整解、分支或空各一点。canonical_answer 按顺序以分号列各项，answer_anchor 对应抄该项。等价写法、坐标分量、区间端点和任选其一的示例均不拆。过程放 full_answer/justification，结果点无需学生写过程。
- process_required 每问至少两个不同的数学判定点，按推导顺序。每点写一个数学目标及可核对的式子、结论或论证。若学生可能完成前一目标、在后一目标出错，且作答中能分别认定，就拆开。列出模型、求出所求量、论证成立条件等依此判断；即使用上一步结果，求出另一个独立待求量也可以单列。只为同一目标展开、代换或等价改写时合并，按数学成果而非书写行数设点。定理前提须由学生以等价形式表达，印刷图记单独出现不够。范围、分支及可行性只设必要核验，先分类或求后检验均可。给定材料、示范和题面明确不需证明的内容不设点。visual_construction 按题面要求的图形、工具和可核对痕迹设点。
- target 和 observable_evidence 写完整且可核对的数学义务。在 justification 说明实际条件、定理或运算。每点独立使用同一结果的等价形式，不在一个点中用任一即可混入不同运算。equivalent_rules 说明合法符号、变形或合并书写，同法等价不受 allow_alternative_methods 限制。扣分规则针对真正缺漏，不从解析详略推定书写限制。answer_anchor 原样抄 full_answer 中对应的最短结果或运算。结果型锚点只取答案，过程各锚点按顺序。depends_on 只引用同问更早判定点，用到别问结论写 justification 或 auxiliary_rules。对照随请求给出的正反例及 pre_output_checklist。
- 每 part 保留 response_mode、canonical_answer、full_answer、accepted_forms、证明与作图义务、非空 deduction_policy、是否允许其他解法。canonical_answer 只放简短最终结果，exact_objective 必填，其余必须有 full_answer。每小问 accepted_forms 最多 3 条，只列符合初中数学规范且数学形式不同的等价最终结果。标准答案本身、全角/半角、空格等排版差异和整段参考解答均不列入，无则留空。
- equivalent_rules 和 counterexamples 默认留空。前者只补充可能漏判的等价写法，不重复标准答案或“等值即可”。后者只列容易误给分的边界，如开放条件的临界值、漏写必需前提或验根、明确不得分的违规格式。普通算错不列入。普通单选题两项均填 []，不要把用于分析错因的错误选项列作反例。
- 方程组的解用 LaTeX cases 大括号联立写出，参考解答的最终结果及对应 answer_anchor 同样采用联立形式。accepted_forms 只允许在大括号内交换变量顺序或等值分数、小数互换。有序数对如 (1,2)、(x,y)=(1,2) 不列入 accepted_forms 或 equivalent_rules，该结果点不得分。只漏写联立大括号且各变量和值正确，保留该步骤的数学达成，在小问 deduction_policy 另说明表达不规范扣 1 分，勿将其列为等价答案或 counterexamples。题面要求的坐标仍按坐标判分。
- 每点 answer_kind 通常 fixed。明确开放的结果点可用 conditions，target/evidence 写全数学条件，例值和锚点只作为合格示例。选择题、证明点和作图点固定。各空各自判断，不能自行增减题意。保留模板中的类型专用空数组。"""
    include_links = part_schema is not None and (
        "fine_term_links" in part_schema["properties"]["evidence_points"]["items"]["properties"]
    )
    if include_evidence:
        instructions += "完整格式题的 solution_evidence 按以下要求填写。\n" + evidence_instructions
        if any(item.exam_source_type is not None for item in batch.questions):
            instructions += (
                "exam_source=true 的题，question_type 只照录卷面大类，空值表示原卷未标明。"
                "教师指定时以 question_type_confirmed 为准。根据完整题面、选项、空格、原印小问编号和配图"
                "独立识别学生实际需作答的每项任务，并按原文顺序、编号及各自的作答要求返回 parts。"
                "阅读材料、引出后面各问的句子和原题已给出的结论只提供背景；同处确实要求填写、"
                "说明或计算的独立任务需要有判定资料。"
                "整道选择题返回一个 exact_objective 放完整选项答案。填空只判结果，"
                "独立填空题一空内的多个值按完整答案判定。解答题可同时含结果、过程和作图小问，"
                "其中可分别给分的多个最终答案即使填在同一空，也各建一个结果点。"
            )
            if import_mode:
                instructions += "成绩导入模式，保留原解的步骤拆点和顺序，不重新分组。"
            else:
                instructions += (
                    "exam_marking 按原小问号提供分值约束。仅 step_count>0 时逐项保留原卷计分步骤、数量和顺序。"
                    "未列出或 step_count=0 时，即使有参考答案、解析、答案图或总分，也按实际成果拆点。"
                    "full_answer 保留原解法、推导和结论，判定点不照抄冗长消元过程。仅对考试解答题执行以下规则。"
                    + EXAM_TASK_RULES + PLAN_GENERATION
                )
        if include_links:
            from question_bank.services.intake_classification import POINT_KNOWLEDGE_RULES

            instructions += (
                "fine_term_links 只返回知识编号和关联角色，fine_term_id 原样使用候选的 id。"
                "查阅该题完整候选目录，选技能、本册小节或细项知识点。"
                "不得选择标为 retrieval_only 或 do_not_use_as_knowledge 的条目，也不要把主题型抄入逐点关联。"
                "每个链接选 direct 或 supporting_prerequisite，须符合该条 allowed_roles。"
                "普通学期考试中，更早册别的小节与细项知识点只标 supporting_prerequisite；"
                "中考真题可按 allowed_roles 标直接考查。"
                "先修知识不得来自比本题主考章节更晚的章节。"
                "学生用已学知识就能完成的操作不挂后学词条，例如完全平方数开方不能仅因出现 √ 就挂到后学开平方。"
                "同一判定点不重复同一编号和角色。没有匹配就留空，不推断核心图谱映射。"
            )
            instructions += POINT_KNOWLEDGE_RULES
        else:
            instructions += "主题型由程序挂到判定点，细项知识点与关键步骤由后续补关联处理。"
    if "question_type_labels" in output_fields:
        instructions += (
            "候选目录 question_type_mode=true 的题采用题型规则：整道题恰好选 1 个主题型，"
            "最多 2 个不重复次题型；按整题核心数学任务选择，不按背景或关键词选择。"
            "question_type_labels 与 question_id、tag_analysis 同级，不放入 tag_analysis。"
            "主题型和次题型只取该题知识候选中 _tNN 结尾的 id，依据定义、纳入和排除范围判别。"
            "主题型与次题型必须属于同一教材章，不能把跨章题型作为次题型。"
            "独立并列小问可以分属不同章；主题型只代表其中的主要作答任务，不必覆盖全部独立小问。"
            "按主要推理或作答负担选择；负担相当时按原卷小问顺序选首个任务的题型，并在 reason 说明。"
            "其他独立小问保留各自的逐点知识和技能，不强塞为跨章次题型，不能仅因小问跨章就留空主题型。"
            "候选包含以前册题型时可用于复习旧内容，不据此改变试卷册别或学生已学范围。"
            "次题型只放 secondary_type_ids，绝不挂到判定点，不参与掌握度。"
            "无合适题型时 primary_type_id 为字符串 \"\"，"
            "secondary_type_ids 为 []，reason 写明待归类原因，应用随后供教师批量整理。"
            "本批中不采用题型规则的题也保留该对象，两个字符串用空串，数组用 []。"
        )
    questions = []
    contracts: dict[str, dict[str, Any]] = {}
    contract_refs: dict[str, str] = {}
    for item in batch.questions:
        if item.question_id in dependency_choices:
            questions.append({
                "question_id": item.question_id, "question": model_question_material(item),
                "reference_solution": dict(item.reference_solution), "repair_context": dict(item.repair_context),
                "dependency_choices": dependency_choices[item.question_id],
            })
            continue
        context = item.tagging_context.to_dict()
        material = model_question_material(item)
        if item.question_id in compact_ids:
            questions.append({
                "question_id": item.question_id, "source_result": item.clear_exam_result(),
                "question": material, "reference_solution": dict(item.reference_solution),
                **({"curriculum_volume_id": item.tagging_context.curriculum_volume_id}
                   if report_beyond_volume else {}),
                "candidate_contract": _prompt_candidate_contract(
                    item.taxonomy_contract, include_knowledge=False, include_tags=True,
                ),
            })
            continue
        context.update({key: value for key, value in material.items() if key != "image_refs"})
        context.pop("existing_tags", None)
        context.pop("existing_tags_by_dimension", None)
        if item.exam_source_type is not None and not item.question_type_confirmed:
            context["question_type"] = item.exam_source_type
        question_payload = {
            "question_id": item.question_id,
            "semantic_source": item.semantic_source,
            "question": context,
            "rich_question_blocks": list(
                item.rich_question_blocks
            ),
            "rich_answer_blocks": list(
                item.rich_answer_blocks
            ),
            "candidate_contract": _prompt_candidate_contract(
                item.taxonomy_contract,
                include_knowledge=include_links,
                include_tags="tag_analysis" in output_fields,
            ),
            "reference_solution": dict(item.reference_solution),
            "question_type_confirmed": item.question_type_confirmed,
            "expected_projection": projection,
        }
        if item.exam_source_type is not None:
            solution_volume = solution_volume_by_question.get(item.question_id)
            if solution_volume in solution_chapters:
                question_payload["solution_scope"] = solution_volume
            question_payload["exam_source"] = True
            if exam_marking and item.question_id in exam_marking:
                question_payload["exam_marking"] = exam_marking[item.question_id]
        else:
            labels = list(item.explicit_part_labels)
            question_payload.update(
                response_shape=item.objective_response_shape,
                expected_part_count=len(labels) if labels else None,
                explicit_part_labels=labels,
                source_tasks=[
                    {"label": task.label, "text": _IMAGE_MARKER.sub("[图片]", task.text),
                     "response_mode": task.response_mode, "answer_count": task.answer_count}
                    for task in item.source_tasks
                ],
            )
        if item.repair_context:
            repair = dict(item.repair_context)
            if deferred_links:
                scopes = repair.get('scopes', [])
                previous = repair.get('previous_result', {})
                if not scopes and isinstance(previous, Mapping) and 'raw_output' not in previous:
                    fields = set(output_fields) - {'tag_analysis', 'solution_evidence'}
                    repair['previous_result'] = {key: value for key, value in previous.items() if key in fields}
                if scopes == ['training_criteria']:
                    contract = question_payload['candidate_contract']
                    contract['candidates'] = {key: value for key, value in contract.get('candidates', {}).items() if key == 'knowledge'}
                    contract['allowed_dimensions'] = ['knowledge']
            question_payload["repair_context"] = repair
        # Put the shared type/knowledge list ahead of per-question revisions,
        # curriculum and other dimensions. Keep the order of every entry.
        contract = question_payload["candidate_contract"]
        dimensions = contract.get("candidates", {})
        if "knowledge" in dimensions:
            contract = {key: value for key, value in contract.items() if key != "candidates"}
            question_payload["candidate_contract"] = {
                "candidates": {"knowledge": dimensions["knowledge"], **dimensions}, **contract,
            }
        questions.append(question_payload)
    # Identical catalogs belong to the batch, while each question keeps an
    # explicit reference. Distinct scopes must never borrow another catalog.
    if len(questions) > 1:
        dimension_refs: dict[tuple[str, str], str] = {}
        shares_dimensions = False
        for question in questions:
            if "candidate_contract" not in question:
                continue
            contract = question.pop("candidate_contract")
            key = json.dumps(contract, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            reference = contract_refs.get(key)
            if reference is None:
                reference = f"catalog-{len(contracts) + 1}"
                contract_refs[key] = reference
                for dimension, candidates in (contract.get("candidates") or {}).items():
                    dimension_key = json.dumps(
                        _order_free(candidates) if dimension == "knowledge" else candidates,
                        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                    )
                    shared = dimension_refs.setdefault((dimension, dimension_key), reference)
                    if shared != reference:
                        contract = {
                            **contract,
                            "candidates": {
                                **contract["candidates"],
                                dimension: {"same_as": shared},
                            },
                        }
                        shares_dimensions = True
                contracts[reference] = contract
            question["candidate_contract_ref"] = reference
        if contracts:
            instructions += (
                "题目的 candidate_contract_ref 指向顶层 candidate_contracts 中同名目录；"
                "规则中的该题 candidate_contract 均指此目录。只使用该题引用的目录，不得跨目录混用。"
            )
        if shares_dimensions:
            instructions += (
                "若 candidates 中某维度写为 {\"same_as\": 目录名}，"
                "表示该维度的候选与所指目录的同名维度完全相同；引用不扩大本题候选范围。"
            )
    single_catalog = len(questions) == 1 and "candidate_contract" in questions[0]
    if single_catalog:
        instructions += "单题使用顶层 candidate_contract。"
    if output_fields:
        instructions += (
            "候选维度也可用 tables 表示：每张表的 columns 是字段名，rows 中每行按相同顺序给出字段值；"
            "defaults 的字段和值适用于该表每一行。展开后的每行就是一条完整候选，id、定义及角色约束含义不变。"
        )
    task_payload: dict[str, Any] = {
        "task": "初中数学题联合分析（标签、解题证据与训练判定点）" if output_fields else "修复解题步骤的前置引用",
    }
    if include_evidence:
        task_payload["prompt_version"] = "combined-v16" if solution_chapters else "combined-v15"
    elif compact_ids:
        task_payload["prompt_version"] = "exam-result-v1"
    elif any(item.taxonomy_contract.get("question_type_mode") is True for item in batch.questions):
        task_payload["prompt_version"] = "combined-v7-candidate-tables"
    if single_catalog:
        task_payload["candidate_contract"] = questions[0].pop("candidate_contract")
    elif contracts:
        task_payload["candidate_contracts"] = contracts
    if solution_chapters:
        task_payload["solution_chapters"] = solution_chapters
    task_payload["rules"] = instructions
    if part_schema is not None:
        task_payload["evidence_examples"] = _combined_evidence_examples(
            part_schema, output_schema.get("$defs", {}),
        )
    task_payload["questions"] = questions
    content: list[dict[str, Any]] = [
        {
            "type": "input_text",
            "text": json.dumps(task_payload, ensure_ascii=False, separators=(",", ":")),
        }
    ]
    for item in batch.questions:
        content.extend(model_image_parts(item.question_id, item.images))
    return [
        {
            "role": "system",
            "content": [
                {
                    "type": "input_text",
                    "text": (
                        "只返回严格 JSON。不得返回分数、排名、等级或判定点分值。"
                        "除公式、变量、选项字母、机器标识和原答案片段外，"
                        "所有教师可见自由文本必须使用简体中文。"
                    ),
                }
            ],
        },
        {"role": "user", "content": content},
    ]


def _combined_evidence_examples(
    part_schema: Mapping[str, Any], definitions: Mapping[str, Any],
) -> dict[str, Any]:
    """The examples are actual parts for the output format sent with this request."""

    examples = {
        "q11_process_positive": {
            "why_correct": (
                "两个中间角度关系和最终所求关系可分别核对。后一步用到前一步，用 depends_on 记录；同一关系的等价写法合在一点。"
            ),
            "label": "第1问",
            "response_mode": "process_required",
            "canonical_answer": "y=x/2",
            "accepted_forms": ["x=2y"],
            "full_answer": (
                "由直角三角形内角和得到∠B=90°-x；"
                "由AD=AC及等腰三角形性质得到∠ACD=90°-x/2；"
                "代入角度关系化简得到y=x/2。"
            ),
            "proof_obligations": [],
            "visual_requirements": [],
            "deduction_policy": ["缺少某一台阶时，只影响该台阶及依赖它的后续台阶"],
            "allow_alternative_methods": True,
            "evidence_points": [
                {
                    "target": "得到∠B=90°-x",
                    "answer_kind": "fixed",
                    "justification": "直角三角形内角和",
                    "answer_anchor": "∠B=90°-x",
                    "observable_evidence": "作答中写出∠B=90°-x",
                    "depends_on": [],
                    "equivalent_rules": [],
                    "counterexamples": [],
                },
                {
                    "target": "得到∠ACD=90°-x/2",
                    "answer_kind": "fixed",
                    "justification": "AD=AC及等腰三角形性质",
                    "answer_anchor": "∠ACD=90°-x/2",
                    "observable_evidence": "作答中写出∠ACD=90°-x/2",
                    "depends_on": ["part-1-step-1"],
                    "equivalent_rules": [],
                    "counterexamples": [],
                },
                {
                    "target": "推出y=x/2",
                    "answer_kind": "fixed",
                    "justification": "代入角度关系并化简",
                    "answer_anchor": "y=x/2",
                    "observable_evidence": "作答中写出y=x/2",
                    "depends_on": ["part-1-step-2"],
                    "equivalent_rules": ["x=2y"],
                    "counterexamples": [],
                },
            ],
        },
        "q11_process_negative": {
            "do_not_return": (
                "这个反例错误地把三个独立可评分台阶合并进同一个 evidence point，禁止这样返回。"
            ),
            "wrong_target": "完成所有角度推导并得到y=x/2",
        },
        "atomic_non_process_positive": {
            "why_correct": (
                "原题只要求填写方程的解，因此只判这一个结果。移项过程写在参考解答中。"
            ),
            "label": "第1问",
            "response_mode": "short_answer_points",
            "canonical_answer": "x=1",
            "accepted_forms": [],
            "full_answer": "由x+1=2移项得到x=1。",
            "proof_obligations": [],
            "visual_requirements": [],
            "deduction_policy": ["没有得到x=1则该证据点不得分"],
            "allow_alternative_methods": False,
            "evidence_points": [
                {
                    "target": "得到x=1",
                    "answer_kind": "fixed",
                    "justification": "依据等式性质移项",
                    "answer_anchor": "x=1",
                    "observable_evidence": "作答中写出x=1",
                    "depends_on": [],
                    "equivalent_rules": [],
                    "counterexamples": [],
                }
            ],
        },
        "objective_positive": {
            "why_correct": (
                "精确客观题只按 canonical_answer 判定；full_answer 可空。"
            ),
            "label": "",
            "response_mode": "exact_objective",
            "canonical_answer": "B",
            "accepted_forms": [],
            "full_answer": "",
            "proof_obligations": [],
            "visual_requirements": [],
            "deduction_policy": ["答案不是B则该证据点不得分"],
            "allow_alternative_methods": False,
            "evidence_points": [
                {
                    "target": "选择B",
                    "answer_kind": "fixed",
                    "justification": "与标准答案一致",
                    "answer_anchor": "B",
                    "observable_evidence": "作答为B",
                    "depends_on": [],
                    "equivalent_rules": [],
                    "counterexamples": [],
                }
            ],
        },
        "open_blank_positive": {
            "why_correct": "一个空只判一个答案项，任何同时满足两个条件的数都可以。",
            "label": "第1问",
            "response_mode": "exact_objective",
            "canonical_answer": "3",
            "accepted_forms": [],
            "full_answer": "3 是整数且大于 2。",
            "proof_obligations": [],
            "visual_requirements": [],
            "deduction_policy": ["按整数且大于2判断"],
            "allow_alternative_methods": False,
            "evidence_points": [{
                "target": "给出一个大于2的整数",
                "answer_kind": "conditions",
                "justification": "题目同时限定整数和严格大于2",
                "answer_anchor": "3",
                "observable_evidence": "填写的数是整数且大于2",
                "depends_on": [],
                "equivalent_rules": [],
                "counterexamples": ["2", "2.5"],
            }],
        },
        "duplicate_result_negative": {
            "do_not_return": (
                "同一 question_id 返回多条 result 是错误返回：多问大题的各个小问"
                "必须全部放进唯一一份 result 的 solution_evidence.parts 里"
                "（part-1、part-2……），不得每个小问各返回一份完整 result。"
            ),
            "wrong_shape": [
                {"question_id": 11, "solution_evidence": {"parts": ["第1问…"]}},
                {"question_id": 11, "solution_evidence": {"parts": ["第2问…"]}},
            ],
        },
        "pre_output_checklist": [
            "每个 question_id 只返回一份 result，多问大题的小问都在该 result 的 parts 里。",
            "完整格式的 result 都带 question_type_suggestion，question_type 取自封闭枚举。",
            "每个 part 对应 source_tasks 中同一原题作答位置，不把给定材料另立为任务。",
            "结果点只核答案。独立填空同一空完整判定；解答题同一空可分别给分的独立结果逐项判定。",
            "过程点逐项对应可单独认定的数学成果；同一目标的等价书写合并，后一步确实使用前一步的成果才记依赖。",
            "过程题的每个 answer_anchor 都从 full_answer 按出现顺序原样抄写。",
            "exact_objective 的 answer_anchor 从 canonical_answer 原样抄写；full_answer 可空。",
            "过程判定点按解题顺序排列；结果判定点按答案项顺序排列且 depends_on 为空。",
            "solution_evidence 任何位置都没有分数或分值字段。",
        ],
    }
    point_fields = part_schema["properties"]["evidence_points"]["items"]["properties"]
    for name, part in examples.items():
        if not isinstance(part, dict) or "why_correct" not in part:
            continue
        why = part.pop("why_correct")
        if "fine_term_links" in point_fields:
            for point in part["evidence_points"]:
                point["fine_term_links"] = []
        validate_combined_output(part, part_schema, definitions=definitions, path=f"正例 {name}")
        examples[name] = {"why_correct": why, "part": part}
    return examples


def _stored_paths(value: object) -> list[str]:
    try:
        parsed = json.loads(str(value or "[]"))
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item).strip() for item in parsed if str(item).strip()]


def _first_source_text(source: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = source.get(key)
        if isinstance(value, Mapping):
            nested = _first_source_text(
                value,
                "text",
                "content",
                "answer",
                "canonical_answer",
            )
            if nested:
                return nested
        elif isinstance(value, (str, int, float)) and not isinstance(value, bool):
            text = str(value).strip()
            if text:
                return text
    return ""


def _marker_paths(value: object) -> list[str]:
    return [
        match.group("path").strip()
        for match in _IMAGE_MARKER.finditer(str(value or ""))
        if match.group("path").strip()
    ]


def _safe_blocks(value: object) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [
        dict(item)
        for item in value
        if isinstance(item, Mapping)
        and isinstance(item.get("text"), str)
    ]


def _question_content_blocks(value: object) -> list[dict[str, Any]]:
    return [
        block
        for block in _safe_blocks(value)
        if not _SOURCE_SECTION_HEADING.fullmatch(
            _IMAGE_MARKER.sub("", str(block.get("text") or "")).strip()
        )
    ]


def _rich_paths(blocks: Sequence[Mapping[str, Any]]) -> list[str]:
    paths: list[str] = []
    for block in blocks:
        paths.extend(_marker_paths(block.get("text")))
        relationships = block.get("image_relationships")
        if isinstance(relationships, Mapping):
            paths.extend(
                str(item).strip()
                for item in relationships.values()
                if str(item).strip()
            )
    return paths


def _dedupe_paths(values: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(value for value in values if value))


def _public_block(value: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "text": _IMAGE_MARKER.sub("", str(value.get("text") or "")),
    }


def _word_block(
    value: Mapping[str, Any],
    image_hashes_by_path: Mapping[str, str],
) -> dict[str, Any]:
    block: dict[str, Any] = {"text": str(value.get("text") or "")}
    xml = str(value.get("xml") or "").strip()
    if xml:
        block["xml"] = xml
    relationships = value.get("image_relationships")
    if isinstance(relationships, Mapping):
        governed: dict[str, str] = {}
        for relationship_id, source in relationships.items():
            source_text = str(source or "").strip()
            image_hash = image_hashes_by_path.get(source_text)
            if image_hash:
                governed[str(relationship_id)] = f"sha256:{image_hash}"
            elif re.fullmatch(r"sha256:[0-9a-f]{64}", source_text):
                governed[str(relationship_id)] = source_text
        if governed:
            block["image_relationships"] = governed
    return block


__all__ = [
    "ExistingTagProjectionWriter",
    "BankQuestionTypeSuggestionWriter",
    "OpenAICombinedAnalysisGateway",
    "QuestionAnalysisInputLoader",
    "question_analysis_input_from_config_source",
]
