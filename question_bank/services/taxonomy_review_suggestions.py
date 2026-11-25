from __future__ import annotations

import logging

from question_bank.atomic_files import write_json_atomic

import copy
import hashlib
import json
import re
from sqlite3 import OperationalError
import threading
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from backend.llm.errors import LLMRequestDeferred
from backend.llm.json_repair import parse_json_object_locally
from question_bank.taxonomy.curriculum_catalog import (
    curriculum_volume,
    eligible_curriculum_knowledge_nodes,
)
from question_bank.taxonomy.governance import TaxonomyGovernance, TaxonomyStorageError

_STATE_LOCK = threading.RLock()
_ACTIVE_RUNS: dict[str, threading.Event] = {}
_COMPOSITE_SEPARATOR = re.compile(r"[，,、；;\n]+")
_TERMINAL_STATUSES = frozenset(
    {"completed", "partial", "failed", "cancelled", "stale"}
)
_ALLOWED_RELATION_KINDS = frozenset(
    {
        "exact",
        "broader",
        "narrower",
        "related",
        "new_core_candidate",
        "wrong_dimension",
        "reject",
        "uncertain",
    }
)


class TaxonomyReviewSuggestionGateway(Protocol):
    def suggest_taxonomy_reviews(
        self,
        batch: Sequence[Mapping[str, Any]],
        *,
        operation_id: str,
        request_id: str,
        should_stop: Callable[[], bool],
        before_send: Callable[[], None],
    ) -> Sequence[Mapping[str, Any]]:
        """Return suggestions only; this protocol never approves a proposal."""


QuestionLoader = Callable[
    [Sequence[int]],
    Sequence[Mapping[str, Any]],
]


class TaxonomySuggestionNotFound(LookupError):
    """The requested suggestion run does not exist."""


class TaxonomySuggestionRequestConflict(RuntimeError):
    """A request token was reused with a different create command."""


class TaxonomySuggestionRevisionConflict(RuntimeError):
    """The proposal list changed before a suggestion run could be created."""


class TaxonomySuggestionInvalid(ValueError):
    """The requested proposal selection is invalid."""


class TaxonomySuggestionModelResponseError(ValueError):
    """The model replied, but its suggestion payload was unusable."""


class _QuestionContextUnavailable(RuntimeError):
    """The current question context could not be verified."""


def parse_taxonomy_suggestion_return(text: str) -> list[dict[str, Any]]:
    try:
        parsed = parse_json_object_locally(text).payload
    except (TypeError, ValueError) as exc:
        raise TaxonomySuggestionModelResponseError("AI 归并建议返回格式无效") from exc
    if not isinstance(parsed.get("results"), list):
        raise TaxonomySuggestionModelResponseError("AI 归并建议返回缺少 results 列表")
    return [dict(item) for item in parsed["results"] if isinstance(item, Mapping)]


class TaxonomySuggestionService:
    """Persist resumable, teacher-review-only taxonomy suggestions."""

    def __init__(
        self,
        *,
        state_path: Path,
        governance: TaxonomyGovernance,
        question_loader: QuestionLoader | None = None,
        data_root: Path | None = None,
    ) -> None:
        self.state_path = Path(state_path)
        self.governance = governance
        self.question_loader = question_loader
        if data_root is not None:
            from question_bank.training_criteria.repository import AnalysisResponseArchive

            self.archive = AnalysisResponseArchive(data_root)
        else:
            self.archive = None

    def create_run(
        self,
        *,
        proposal_ids: Sequence[str],
        expected_revision: int,
        request_token: str,
    ) -> dict[str, Any]:
        token = _request_token(request_token)
        selected = _unique_strings(proposal_ids)
        if not selected:
            raise TaxonomySuggestionInvalid(
                "At least one pending proposal must be selected"
            )
        if len(selected) > 200:
            raise TaxonomySuggestionInvalid(
                "A suggestion run can contain at most 200 proposals"
            )
        command = {
            "proposal_ids": sorted(selected),
            "expected_revision": int(expected_revision),
        }
        fingerprint = _fingerprint(command)

        with _STATE_LOCK:
            state = self._read_state_unlocked()
            remembered = state["requests"].get(token)
            if remembered is not None:
                if remembered.get("fingerprint") != fingerprint:
                    raise TaxonomySuggestionRequestConflict(
                        "Request token was already used for another suggestion run"
                    )
                run = self._require_run(state, remembered.get("run_id"))
                return self._current_run(run)

            proposal_page = self.contextualize_proposal_page(
                self.governance.list_proposals(status="pending")
            )
            current_revision = int(proposal_page["revision"])
            evidence_revision = int(proposal_page.get("evidence_revision") or 0)
            release_id = str(self.governance.observation_snapshot().get("graph_release_id") or "")
            if current_revision != int(expected_revision):
                raise TaxonomySuggestionRevisionConflict(
                    "Taxonomy revision changed; refresh pending proposals"
                )
            pending_by_id = {
                str(item["id"]): item
                for item in proposal_page["items"]
            }
            missing = [
                proposal_id
                for proposal_id in selected
                if proposal_id not in pending_by_id
            ]
            if missing:
                raise TaxonomySuggestionInvalid(
                    "Only current pending proposals can be suggested"
                )
            question_revisions = self._question_revisions(
                [qid for proposal_id in selected for qid in pending_by_id[proposal_id]["active_question_refs"]]
            )
            for existing in state["runs"].values():
                existing_ids = (
                    [
                        str(item.get("proposal_id") or "")
                        for item in existing.get("items", [])
                        if isinstance(item, Mapping)
                    ]
                    if isinstance(existing, dict)
                    else []
                )
                if (
                    isinstance(existing, dict)
                    and int(existing.get("taxonomy_revision", -1))
                    == current_revision
                    and int(existing.get("evidence_revision") or 0) == evidence_revision
                    and str(existing.get("graph_release_id") or "") == release_id
                    and (question_revisions is None or existing.get("question_revisions") == question_revisions)
                    and not existing.get("stale")
                    and len(existing_ids) == len(selected)
                    and set(existing_ids) == set(selected)
                    and all(
                        _positive_ids(item["question_refs"]) == _positive_ids(
                            pending_by_id[item["proposal_id"]].get("active_question_refs", [])
                        ) for item in existing["items"]
                    )
                ):
                    state["requests"][token] = {
                        "fingerprint": fingerprint,
                        "run_id": existing["run_id"],
                    }
                    self._write_state_unlocked(state)
                    return self._public_run(existing)

            now = _now()
            run_id = uuid.uuid4().hex
            run = {
                "run_id": run_id,
                "status": "queued",
                "taxonomy_revision": current_revision,
                "evidence_revision": evidence_revision,
                "graph_release_id": release_id,
                "question_revisions": question_revisions,
                "stale": False,
                "cancellation_requested": False,
                "created_at": now,
                "updated_at": now,
                "items": [
                    {
                        "proposal_id": proposal_id,
                        "dimension": pending_by_id[proposal_id]["dimension"],
                        "proposed_name": pending_by_id[proposal_id][
                            "proposed_name"
                        ],
                        "question_refs": _positive_ids(
                            pending_by_id[proposal_id].get(
                                "active_question_refs", []
                            )
                        ),
                        "taxonomy_revision": current_revision,
                        "evidence_revision": evidence_revision,
                        "graph_release_id": release_id,
                        "status": "pending",
                        "attempts": 0,
                        "suggestion": None,
                        "error": None,
                    }
                    for proposal_id in selected
                ],
            }
            state["runs"][run_id] = run
            state["requests"][token] = {
                "fingerprint": fingerprint,
                "run_id": run_id,
            }
            self._write_state_unlocked(state)
            return self._public_run(run)

    def get_run(self, run_id: str) -> dict[str, Any]:
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            return self._current_run(self._require_run(state, run_id))

    def saved_review_scope(self, run_id: str) -> dict[str, Any]:
        """Read the immutable review inputs without refreshing current evidence."""
        with _STATE_LOCK:
            run = self._require_run(self._read_state_unlocked(), run_id)
            return {
                "taxonomy_revision": run["taxonomy_revision"],
                "question_refs": {
                    item["proposal_id"]: item["question_refs"]
                    for item in run["items"] if "question_refs" in item
                },
                "question_revisions": run.get("question_revisions"),
            }

    def _current_run(self, run: dict[str, Any]) -> dict[str, Any]:
        if not run.get("stale") and not self._revision_is_current(run):
            self._mark_stale(run)
        return self._public_run(run)

    def _question_revisions(self, question_ids: Sequence[int]) -> dict[str, str] | None:
        db_path = getattr(self.governance, "knowledge_graph_db_path", None)
        if db_path is None:
            return None
        from question_bank.services.question_revision import question_revisions
        from question_bank.solution_evidence.part_assessments import reading

        try:
            with reading(Path(db_path)) as connection:
                revisions = question_revisions(connection, sorted(set(question_ids)))
        except (OSError, OperationalError) as exc:
            raise _QuestionContextUnavailable("关联题目的版本暂时无法读取。") from exc
        return {str(qid): revision for qid, revision in revisions.items()}

    def contextualize_proposal_page(
        self,
        page: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Derive current question refs without rewriting historical evidence."""

        result = copy.deepcopy(dict(page))
        items = [
            item
            for item in result.get("items", [])
            if isinstance(item, dict)
        ]
        all_refs = _positive_ids(
            question_id
            for item in items
            for question_id in item.get(
                "active_question_refs", item.get("question_refs", [])
            )
        )
        active_ids = self._active_question_ids(all_refs)
        actionable = 0
        visible_items: list[dict[str, Any]] = []
        for item in items:
            current_refs = _positive_ids(
                item.get("active_question_refs", [])
            )
            active_refs = [
                question_id
                for question_id in current_refs
                if question_id in active_ids
            ]
            if not active_refs:
                continue
            item["question_refs"] = active_refs
            item["active_question_refs"] = active_refs
            item["unavailable_question_ref_count"] = 0
            item["actionable"] = True
            actionable += 1
            visible_items.append(item)
        counts = dict(result.get("counts") or {})
        counts["pending"] = actionable
        counts["actionable"] = actionable
        counts.pop("historical_unavailable", None)
        result["items"] = visible_items
        result["counts"] = counts
        return result

    def proposal_summary(
        self, *, question_ref_loader: QuestionLoader | None = None,
    ) -> dict[str, Any]:
        """Count actionable proposals without constructing the review page."""

        snapshot = self.governance.pending_proposal_reference_summary()
        refs_by_proposal = snapshot["question_refs_by_proposal"]
        all_refs = _positive_ids(
            question_id
            for question_refs in refs_by_proposal.values()
            for question_id in question_refs
        )
        active_ids = self._active_question_ids(all_refs, question_ref_loader=question_ref_loader)
        actionable = sum(
            any(question_id in active_ids for question_id in question_refs)
            for question_refs in refs_by_proposal.values()
        )
        return {
            "revision": snapshot["revision"],
            "evidence_revision": snapshot["evidence_revision"],
            "items": [],
            "counts": {
                "pending": actionable,
                "actionable": actionable,
                "historical_unavailable": 0,
            },
        }

    def _active_question_ids(
        self, question_ids: Sequence[object], *,
        question_ref_loader: QuestionLoader | None = None,
        verify: bool = False,
    ) -> set[int]:
        normalized = _positive_ids(question_ids)
        active_ids = set(normalized)
        if not normalized or self.question_loader is None:
            return active_ids
        try:
            loader = self.question_loader if question_ref_loader is None else question_ref_loader
            loaded = loader(normalized)
        except Exception as exc:
            if verify:
                raise _QuestionContextUnavailable("关联题目读取失败，请稍后再试。") from exc
            logging.getLogger(__name__).warning(
                "optional active question lookup unavailable (%s)", type(exc).__name__,
            )
            return active_ids
        return {
            int(raw.get("id"))
            for raw in loaded
            if isinstance(raw, Mapping)
            and str(raw.get("id") or "").isdigit()
        }

    def cancel_run(self, run_id: str) -> dict[str, Any]:
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._require_run(state, run_id)
            if run["status"] in _TERMINAL_STATUSES:
                return self._public_run(run)
            run["cancellation_requested"] = True
            self._settle_state(run)
            self._write_state_unlocked(state)
            if run_id in _ACTIVE_RUNS:
                _ACTIVE_RUNS[run_id].set()
            return self._public_run(run)

    def recover_interrupted(
        self,
        run_id: str,
        *,
        cancelled: bool = False,
    ) -> dict[str, Any]:
        """Receive durable replies and close an interrupted run without sending."""

        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._require_run(state, run_id)
            if run_id in _ACTIVE_RUNS:
                return self._public_run(run)
            return self._recover_unlocked(state, run, cancelled=cancelled)

    def _recover_unlocked(self, state, run, *, cancelled=False):
        if run.get("stale"):
            return self._public_run(run)
        saved_returns = any(
            (item.get("error") or {}).get("category") == "response_saved" for item in run["items"]
        )
        try:
            revision_current = self._revision_is_current(run)
        except _QuestionContextUnavailable:
            revision_current = None
        if revision_current is False:
            self._mark_stale(run)
            self._write_state_unlocked(state)
            return self._public_run(run)
        if run["status"] in _TERMINAL_STATUSES and not saved_returns:
            if revision_current is None:
                raise _QuestionContextUnavailable("题库资料暂时无法核对。")
            return self._public_run(run)
        run["cancellation_requested"] = bool(cancelled or run.get("cancellation_requested"))
        requests = {}
        archive_readable = self.archive is not None
        if self.archive is not None:
            from question_bank.training_criteria.analysis import AnalysisRecoveryError

            try:
                for record in self.archive.records(self._operation_id(run["run_id"])):
                    requests[record["request_id"]] = record
            except AnalysisRecoveryError:
                archive_readable = False
        claimed = [item for item in run["items"] if item["status"] == "running"
                   or (item.get("error") or {}).get("category") == "response_saved"]
        for request_id in dict.fromkeys(item.get("request_id") for item in claimed):
            items = [item for item in claimed if item.get("request_id") == request_id]
            record = requests.get(request_id)
            if record is None:
                reason = "not_sent" if request_id and archive_readable and items[0]["status"] == "running" else "outcome_unknown"
            else:
                reason = self.archive.state(record)
            if reason == "received":
                if revision_current is None:
                    for item in items:
                        self._end_without_suggestion(item, "response_saved")
                    continue
                try:
                    payload = record["request"]["suggestions"]
                    if not self._legacy_source_is_current(run, payload):
                        self._mark_stale(run)
                        break
                    archived_ids = {entry["proposal_id"] for entry in payload}
                    if not {item["proposal_id"] for item in items}.issubset(archived_ids):
                        raise TaxonomySuggestionModelResponseError("原返回与本批项目不一致")
                    if self.archive.incomplete(record):
                        raise TaxonomySuggestionModelResponseError("原返回不完整")
                    self._record_suggestions(items, self._validated_gateway_response(
                        payload, parse_taxonomy_suggestion_return(record["raw_response"]),
                    ))
                except _QuestionContextUnavailable:
                    for item in items:
                        self._end_without_suggestion(item, "response_saved")
                except (KeyError, TypeError, ValueError):
                    self._record_suggestions(items, {})
            else:
                for item in items:
                    if not archive_readable and (item.get("error") or {}).get("category") == "response_saved":
                        continue
                    self._end_without_suggestion(item, reason, cancelled=run["cancellation_requested"])
        for item in run["items"]:
            if item["status"] == "pending":
                self._end_without_suggestion(item, "not_sent", cancelled=run["cancellation_requested"])
        self._settle_state(run)
        self._write_state_unlocked(state)
        self._release_suggested(run, claimed)
        return self._public_run(run)

    @staticmethod
    def _operation_id(run_id):
        return f"taxonomy-suggestion:{run_id}"

    @staticmethod
    def _end_without_suggestion(item, category, *, cancelled=False):
        item["status"] = "cancelled" if cancelled and category == "not_sent" else "failed"
        item["error"] = {
            "category": category,
            "message": {
                "not_sent": "请求尚未发送。",
                "response_saved": "原返回已保存，题库资料暂时无法核对。请稍后重新打开。",
                "outcome_unknown": "原请求结果待核对。再次发送需要重新确认。",
            }[category],
        }

    @staticmethod
    def retryable_proposal_ids(run: Mapping[str, Any]) -> set[str]:
        return {
            item["proposal_id"] for item in run["items"]
            if item["status"] in {"failed", "cancelled"}
            and (item.get("error") or {}).get("category") != "response_saved"
        }

    def retry_failed(
        self,
        run_id: str,
        gateway: TaxonomyReviewSuggestionGateway,
        *,
        batch_size: int = 8,
        concurrency: int = 1,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        cancel_requested: Callable[[], bool] | None = None,
        proposal_ids: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._require_run(state, run_id)
            if run_id in _ACTIVE_RUNS:
                return self._current_run(run)
            recovered = self._recover_unlocked(state, run)
            if recovered.get("stale"):
                return self._public_run(run)
            selected = self.retryable_proposal_ids(run)
            if proposal_ids is not None:
                selected.intersection_update(proposal_ids)
            if not selected:
                return self._public_run(run)
            for item in run["items"]:
                if item["proposal_id"] in selected:
                    item["status"] = "pending"
                    item["error"] = None
                    item.pop("request_id", None)
            run["cancellation_requested"] = False
            run["status"] = "queued"
            run["updated_at"] = _now()
            self._write_state_unlocked(state)
        return self.process_run(
            run_id,
            gateway,
            batch_size=batch_size,
            concurrency=concurrency,
            progress_callback=progress_callback,
            cancel_requested=cancel_requested,
        )

    def process_run(
        self,
        run_id: str,
        gateway: TaxonomyReviewSuggestionGateway,
        *,
        batch_size: int = 8,
        concurrency: int = 1,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        size = int(batch_size)
        if size <= 0:
            raise ValueError("batch_size must be positive")
        workers = max(1, int(concurrency))
        normalized_run_id = str(run_id or "").strip()
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._require_run(state, normalized_run_id)
            if normalized_run_id in _ACTIVE_RUNS:
                return self._public_run(run)
            if run["status"] in _TERMINAL_STATUSES:
                return self._current_run(run)
            if run["status"] in {"running", "cancelling"}:
                return self._recover_unlocked(state, run)
            if not self._revision_is_current(run):
                self._mark_stale(run)
                self._write_state_unlocked(state)
                return self._public_run(run)
            run["status"] = "running"
            run["updated_at"] = _now()
            self._write_state_unlocked(state)
            stop_dispatch = threading.Event()
            _ACTIVE_RUNS[normalized_run_id] = stop_dispatch

        try:
            self._apply_local_suggestions(normalized_run_id)
            self._emit_progress(progress_callback, normalized_run_id)
            self._run_batch_workers(
                normalized_run_id,
                gateway,
                batch_size=size,
                workers=workers,
                stop_dispatch=stop_dispatch,
                progress_callback=progress_callback,
                cancel_requested=cancel_requested,
            )
            result = self._finalize_run(normalized_run_id)
            _safe_progress_callback(progress_callback, result)
            return result
        finally:
            with _STATE_LOCK:
                _ACTIVE_RUNS.pop(normalized_run_id, None)

    def _run_batch_workers(
        self,
        run_id: str,
        gateway: TaxonomyReviewSuggestionGateway,
        *,
        batch_size: int,
        workers: int,
        stop_dispatch: threading.Event,
        progress_callback: Callable[[dict[str, Any]], None] | None,
        cancel_requested: Callable[[], bool] | None,
    ) -> None:
        """Process claimed batches with a bounded worker pool.

        Only the model gateway call overlaps between workers; every state
        read/write stays serialized under _STATE_LOCK.
        """
        errors: list[BaseException] = []
        error_lock = threading.Lock()

        def worker() -> None:
            while not stop_dispatch.is_set():
                with error_lock:
                    if errors:
                        return
                if _callback_requests_cancel(cancel_requested):
                    self.cancel_run(run_id)
                    self._emit_progress(progress_callback, run_id)
                    return
                batch = self._claim_batch(run_id, batch_size)
                if not batch:
                    return
                try:
                    self._process_claimed_batch(run_id, batch, gateway, stop_dispatch=stop_dispatch,
                                                cancel_requested=cancel_requested)
                except BaseException as exc:
                    stop_dispatch.set()
                    with error_lock:
                        errors.append(exc)
                    return
                self._emit_progress(progress_callback, run_id)

        if workers <= 1:
            worker()
        else:
            threads = [
                threading.Thread(
                    target=worker,
                    name=f"taxonomy-suggestion-{run_id[:8]}-{index}",
                    daemon=True,
                )
                for index in range(workers)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        if errors:
            raise errors[0]

    def _process_claimed_batch(
        self,
        run_id: str,
        batch: Sequence[dict[str, Any]],
        gateway: TaxonomyReviewSuggestionGateway,
        *,
        stop_dispatch: threading.Event,
        cancel_requested: Callable[[], bool] | None,
    ) -> None:
        from question_bank.training_criteria.analysis import AnalysisRecoveryError

        try:
            prepared = [(item, self._gateway_item(item)) for item in batch]
        except _QuestionContextUnavailable:
            self._finish_batch_failure(run_id, [item["proposal_id"] for item in batch], category="not_sent",
                                       message="关联题目暂时无法读取，请稍后重试。")
            return
        without_context = [
            item["proposal_id"]
            for item, payload in prepared
            if not payload["question_summaries"]
        ]
        if without_context:
            self._finish_batch_failure(
                run_id,
                without_context,
                category="question_context",
                message=(
                    "当前题库中已没有可核对的关联题目；"
                    "恢复原试卷后可重试。"
                ),
            )
        eligible = [
            (item, payload)
            for item, payload in prepared
            if payload["question_summaries"]
        ]
        if not eligible:
            return
        payload = [payload for _item, payload in eligible]
        proposal_ids = [item["proposal_id"] for item, _payload in eligible]
        request_id = str(batch[0]["request_id"])
        operation_id = self._operation_id(run_id)

        def should_stop():
            return stop_dispatch.is_set() or _callback_requests_cancel(cancel_requested)

        def before_send():
            with _STATE_LOCK:
                state = self._read_state_unlocked()
                run = self._require_run(state, run_id)
                if stop_dispatch.is_set() or run.get("cancellation_requested"):
                    raise LLMRequestDeferred()
                if (run.get("stale") or not self._revision_is_current(run)
                        or not self._legacy_source_is_current(run, payload)):
                    self._mark_stale(run)
                    self._write_state_unlocked(state)
                    stop_dispatch.set()
                    raise LLMRequestDeferred()

        try:
            if should_stop():
                raise LLMRequestDeferred()
            response = gateway.suggest_taxonomy_reviews(
                payload, operation_id=operation_id, request_id=request_id,
                should_stop=should_stop, before_send=before_send,
            )
            suggestions = self._validated_gateway_response(payload, response)
        except LLMRequestDeferred:
            if _callback_requests_cancel(cancel_requested):
                self.cancel_run(run_id)
            self._finish_batch_failure(run_id, proposal_ids, category="not_sent", message="请求尚未发送。")
        except TaxonomySuggestionModelResponseError:
            self._finish_batch_failure(
                run_id,
                proposal_ids,
                category="model_response",
                message=(
                    "AI 已返回内容，但格式无法读取，可单独重试。"
                ),
            )
        except _QuestionContextUnavailable:
            self._finish_batch_failure(run_id, proposal_ids, category="not_sent",
                                       message="关联题目暂时无法核对，请稍后重试。")
        except Exception as exc:
            if isinstance(exc, AnalysisRecoveryError) and exc.category == "response_archive":
                stop_dispatch.set()
            request_state = "outcome_unknown"
            if self.archive is not None:
                try:
                    record = self.archive.load(operation_id, request_id)
                    request_state = self.archive.state(record) if record is not None else "not_sent"
                except AnalysisRecoveryError:
                    pass
            self._finish_batch_failure(
                run_id,
                proposal_ids,
                category="response_saved" if request_state == "received" else request_state,
                message=("可从本机接收已保存的返回。" if request_state == "received" else
                         "请求尚未发送。" if request_state == "not_sent" else
                         "原请求结果待核对。再次发送需要重新确认。"),
            )
        else:
            self._finish_batch_success(
                run_id,
                suggestions,
                proposal_ids=proposal_ids, payload=payload,
            )

    def _apply_local_suggestions(self, run_id: str) -> None:
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._require_run(state, run_id)
            if _ACTIVE_RUNS[run_id].is_set():
                return
            changed = False
            for item in run["items"]:
                if item["status"] != "pending":
                    continue
                try:
                    suggestion = self._local_suggestion(item)
                except _QuestionContextUnavailable:
                    continue
                if suggestion is None:
                    continue
                item["status"] = "suggested"
                item["suggestion"] = suggestion
                item["error"] = None
                changed = True
            if changed:
                self._settle_state(run)
                self._write_state_unlocked(state)

    def _local_suggestion(
        self,
        item: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        dimension = str(item.get("dimension") or "")
        if dimension not in {"curriculum", "knowledge"}:
            return None
        parts = _unique_strings(
            _COMPOSITE_SEPARATOR.split(
                str(item.get("proposed_name") or "")
            )
        )
        if len(parts) < 2:
            return None
        terms = [
            self.governance.resolve_term(dimension, part)
            for part in parts
        ]
        if any(term is None for term in terms):
            return None
        target_ids = _unique_strings(
            term["id"] for term in terms if term is not None
        )
        if len(target_ids) < 2:
            return None
        if dimension == "knowledge":
            summaries = self._question_summaries(
                item.get("question_refs", [])
            )
            volume_ids = self._curriculum_volume_ids(summaries)
            if volume_ids:
                allowed_ids = {
                    str(node["id"])
                    for volume_id in volume_ids
                    for node in eligible_curriculum_knowledge_nodes(
                        volume_id
                    )
                }
                if not set(target_ids).issubset(allowed_ids):
                    return None
        return {
            "relation_kind": "related",
            "target_term_ids": target_ids,
            "reason": (
                "名称已在本地拆分，并精确匹配到多个现有知识点。"
                if dimension == "knowledge"
                else "名称可安全拆分并精确匹配到多个现有教材章节。"
            ),
            "confidence": 1.0,
            "source": "local_exact",
            "legacy_format": False,
            "evidence_question_ids": _positive_ids(
                item.get("question_refs", [])
            ),
            "taxonomy_revision": int(item.get("taxonomy_revision") or 0),
            "graph_release_id": str(item.get("graph_release_id") or ""),
        }

    def _claim_batch(
        self,
        run_id: str,
        batch_size: int,
    ) -> list[dict[str, Any]]:
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._require_run(state, run_id)
            if run.get("stale") or _ACTIVE_RUNS[run_id].is_set():
                return []
            claimed = [
                item
                for item in run["items"]
                if item["status"] == "pending"
            ][:batch_size]
            request_id = uuid.uuid4().hex
            for item in claimed:
                item["status"] = "running"
                item["attempts"] = int(item.get("attempts") or 0) + 1
                item["error"] = None
                item["request_id"] = request_id
            if claimed:
                run["updated_at"] = _now()
                self._write_state_unlocked(state)
            return copy.deepcopy(claimed)

    def _finish_batch_failure(
        self,
        run_id: str,
        proposal_ids: Sequence[str],
        *,
        category: str,
        message: str,
    ) -> None:
        wanted = set(proposal_ids)
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._require_run(state, run_id)
            for item in run["items"]:
                if item["proposal_id"] in wanted and item["status"] == "running":
                    item["status"] = ("cancelled" if category == "not_sent" and run.get("cancellation_requested")
                                      else "failed")
                    item["error"] = {"category": category, "message": message}
            self._settle_state(run)
            self._write_state_unlocked(state)

    def _finish_batch_success(
        self,
        run_id: str,
        suggestions: Mapping[str, Mapping[str, Any]],
        *,
        proposal_ids: Sequence[str],
        payload: Sequence[Mapping[str, Any]],
    ) -> None:
        wanted = set(proposal_ids)
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._require_run(state, run_id)
            items = [item for item in run["items"] if item["status"] == "running" and item["proposal_id"] in wanted]
            try:
                if not self._revision_is_current(run) or not self._legacy_source_is_current(run, payload):
                    self._mark_stale(run)
                    _ACTIVE_RUNS[run_id].set()
                else:
                    self._record_suggestions(items, suggestions)
            except _QuestionContextUnavailable:
                for item in items:
                    self._end_without_suggestion(item, "response_saved" if self.archive is not None else "outcome_unknown")
            self._settle_state(run)
            self._write_state_unlocked(state)
            self._release_suggested(run, items)

    def _release_suggested(self, run, items):
        if self.archive is None:
            return
        batches = {}
        for item in items:
            if item["status"] == "suggested" and item.get("request_id"):
                batches.setdefault(item["request_id"], []).append(item["proposal_id"])
        for request_id, proposal_ids in batches.items():
            self.archive.release_applied(self._operation_id(run["run_id"]), request_id, proposal_ids)

    @staticmethod
    def _record_suggestions(items, suggestions):
        for item in items:
            suggestion = suggestions.get(item["proposal_id"])
            item["status"] = "suggested" if suggestion is not None else "failed"
            item["suggestion"] = dict(suggestion) if suggestion is not None else None
            item["error"] = None if suggestion is not None else {
                "category": "model_response", "message": "AI 返回缺少可用的本项建议，可单独重试。",
            }

    def _finalize_run(self, run_id: str) -> dict[str, Any]:
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._require_run(state, run_id)
            if _ACTIVE_RUNS[run_id].is_set():
                for item in run["items"]:
                    if item["status"] == "pending":
                        self._end_without_suggestion(item, "not_sent", cancelled=run["cancellation_requested"])
            self._settle_state(run)
            self._write_state_unlocked(state)
            return self._public_run(run)

    def _settle_state(self, run):
        if run.get("stale"):
            return
        cancelling = bool(run.get("cancellation_requested"))
        if cancelling:
            for item in run["items"]:
                if item["status"] == "pending":
                    self._end_without_suggestion(item, "not_sent", cancelled=True)
        statuses = {item["status"] for item in run["items"]}
        if statuses & {"running", "pending"}:
            run["status"] = "cancelling" if cancelling else "running"
        elif statuses == {"suggested"}:
            run["status"] = "completed"
        elif "suggested" in statuses:
            run["status"] = "partial"
        elif statuses == {"cancelled"}:
            run["status"] = "cancelled"
        else:
            run["status"] = "failed"
        run["updated_at"] = _now()

    def _gateway_item(self, item: Mapping[str, Any]) -> dict[str, Any]:
        proposal = self.governance.get_proposal(
            str(item["proposal_id"])
        ) or dict(item)
        question_summaries = self._question_summaries(
            item.get("question_refs", [])
        )
        curriculum_volume_ids = self._curriculum_volume_ids(question_summaries)
        return {
            "proposal_id": item["proposal_id"],
            "dimension": item["dimension"],
            "proposed_name": item["proposed_name"],
            "reason": str(proposal.get("reason") or "")[:300],
            "nearest_id": str(proposal.get("nearest_id") or ""),
            "candidates": self._candidate_terms(
                dimension=str(item["dimension"]),
                curriculum_volume_ids=curriculum_volume_ids,
            ),
            "curriculum_volume_ids": curriculum_volume_ids,
            "question_summaries": question_summaries,
            "taxonomy_revision": int(item.get("taxonomy_revision") or 0),
            "evidence_revision": int(item.get("evidence_revision") or 0),
            "graph_release_id": str(item.get("graph_release_id") or ""),
        }

    def _candidate_terms(
        self,
        *,
        dimension: str,
        curriculum_volume_ids: Sequence[str],
    ) -> list[dict[str, Any]]:
        if dimension == "knowledge" and curriculum_volume_ids:
            seen: set[str] = set()
            scoped: list[dict[str, Any]] = []
            for volume_id in curriculum_volume_ids:
                for node in eligible_curriculum_knowledge_nodes(volume_id):
                    node_id = str(node["id"])
                    if node_id in seen:
                        continue
                    seen.add(node_id)
                    scoped.append(
                        {
                            "id": node_id,
                            "name": str(node["name"]),
                            "label": str(node.get("label") or ""),
                            "level": int(node.get("level") or 0),
                            "parent_id": str(node.get("parent_id") or ""),
                            "volume_id": str(node.get("volume_id") or ""),
                        }
                    )
            if scoped:
                return scoped
        terms = self.governance.catalog()["dimensions"].get(dimension, [])
        return [
            {
                "id": str(term["id"]),
                "name": str(term["name"]),
            }
            for term in terms
        ]

    @staticmethod
    def _curriculum_volume_ids(
        question_summaries: Sequence[Mapping[str, Any]],
    ) -> list[str]:
        volume_ids: list[str] = []
        for summary in question_summaries:
            volume = curriculum_volume(
                grade=summary.get("grade"),
                semester=summary.get("semester"),
                textbook_version=summary.get("textbook_version"),
            )
            if volume is not None and str(volume["id"]) not in volume_ids:
                volume_ids.append(str(volume["id"]))
        return volume_ids

    def _question_summaries(
        self,
        question_ids: Sequence[int],
    ) -> list[dict[str, Any]]:
        ids = _positive_ids(question_ids)
        if not ids or self.question_loader is None:
            return []
        try:
            loaded = self.question_loader(ids)
        except Exception as exc:
            raise _QuestionContextUnavailable("关联题目读取失败，请稍后再试。") from exc
        by_id: dict[int, Mapping[str, Any]] = {}
        for raw in loaded:
            if not isinstance(raw, Mapping):
                continue
            try:
                question_id = int(raw.get("id"))
            except (TypeError, ValueError):
                continue
            if question_id in ids:
                by_id[question_id] = raw
        summaries: list[dict[str, Any]] = []
        for question_id in ids:
            raw = by_id.get(question_id)
            if raw is None:
                continue
            summary = {
                "id": question_id,
                "question_number": _trim_text(
                    raw.get("question_number"), 40
                ),
                "question_type": _trim_text(
                    raw.get("question_type"), 40
                ),
                "question_text": _trim_text(
                    raw.get("question_text"), 600
                ),
                "answer_text": _trim_text(
                    raw.get("answer_text"), 400
                ),
            }
            for key, limit in (
                ("grade", 40),
                ("semester", 40),
                ("textbook_version", 80),
            ):
                value = _trim_text(raw.get(key), limit)
                if value:
                    summary[key] = value
            summaries.append(summary)
        return summaries

    def _validated_gateway_response(
        self,
        payloads: Sequence[Mapping[str, Any]],
        response: Sequence[Mapping[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        if not isinstance(response, Sequence) or isinstance(
            response, (str, bytes)
        ):
            raise TaxonomySuggestionModelResponseError(
                "AI suggestion response must be a list"
            )
        payload_by_id = {
            str(payload["proposal_id"]): payload for payload in payloads
        }
        suggestions: dict[str, dict[str, Any]] = {}
        for raw in response:
            if not isinstance(raw, Mapping):
                continue
            proposal_id = str(raw.get("proposal_id") or "").strip()
            payload = payload_by_id.get(proposal_id)
            if payload is None or proposal_id in suggestions:
                continue
            legacy_format = not bool(str(raw.get("relation_kind") or "").strip())
            relation_kind = str(
                raw.get("relation_kind")
                or ({
                    "merge": "exact",
                    "map_many": "related",
                    "approve": "new_core_candidate",
                }.get(
                    str(raw.get("decision") or "").strip(),
                    raw.get("decision"),
                ))
                or ""
            ).strip()
            if relation_kind not in _ALLOWED_RELATION_KINDS:
                continue
            allowed_targets = {
                candidate["id"] for candidate in payload["candidates"]
            }
            target_ids = _unique_strings(
                raw.get("target_term_ids", [])
                if isinstance(raw.get("target_term_ids"), Sequence)
                and not isinstance(raw.get("target_term_ids"), (str, bytes))
                else []
            )
            invalid_target_ids = [
                target_id
                for target_id in target_ids
                if target_id not in allowed_targets
            ]
            target_ids = [
                target_id
                for target_id in target_ids
                if target_id in allowed_targets
            ]
            if relation_kind == "exact" and len(target_ids) != 1:
                relation_kind = "uncertain"
                target_ids = []
            if relation_kind in {
                "new_core_candidate", "reject", "uncertain", "wrong_dimension"
            }:
                target_ids = []
            try:
                confidence = float(raw.get("confidence", 0))
            except (TypeError, ValueError):
                confidence = 0.0
            reason_source = raw.get("reason")
            if invalid_target_ids:
                reason_source = "模型返回了本试卷册别范围外的目标，已忽略，请教师核对。"
            reason = _short_chinese_reason(reason_source, relation_kind)
            suggestions[proposal_id] = {
                "relation_kind": relation_kind,
                "target_term_ids": target_ids,
                "reason": reason,
                "confidence": max(0.0, min(1.0, confidence)),
                "source": "ai",
                "legacy_format": legacy_format,
                "evidence_question_ids": [
                    int(item["id"])
                    for item in payload["question_summaries"]
                ],
                "taxonomy_revision": int(payload["taxonomy_revision"]),
                "graph_release_id": str(payload["graph_release_id"]),
            }
        return suggestions

    def _revision_is_current(self, run: Mapping[str, Any]) -> bool:
        try:
            current = self.governance.observation_snapshot()
        except (OSError, OperationalError, TaxonomyStorageError) as exc:
            raise _QuestionContextUnavailable("词表或知识标准的版本暂时无法读取。") from exc
        if not (
            int(current["taxonomy_revision"]) == int(run["taxonomy_revision"])
            and int(current["evidence_revision"])
            == int(run.get("evidence_revision") or 0)
            and str(current.get("graph_release_id") or "")
            == str(run.get("graph_release_id") or "")
        ):
            return False
        saved_revisions = run.get("question_revisions")
        if saved_revisions is not None:
            current_revisions = self._question_revisions([int(qid) for qid in saved_revisions])
            return current_revisions == saved_revisions
        proposal_refs = current.get("current_question_refs")
        if isinstance(proposal_refs, Mapping):
            active = self._active_question_ids([
                qid for item in run["items"] for qid in proposal_refs.get(item["proposal_id"], ())
            ], verify=True)
            return all(
                set(item["question_refs"]) == (set(proposal_refs.get(item["proposal_id"], ())) & active)
                for item in run["items"]
            )
        return True

    def _legacy_source_is_current(self, run, payloads):
        return run.get("question_revisions") is not None or all(
            self._question_summaries([row["id"] for row in entry["question_summaries"]]) == entry["question_summaries"]
            for entry in payloads
        )

    def _emit_progress(
        self,
        callback: Callable[[dict[str, Any]], None] | None,
        run_id: str,
    ) -> None:
        if callback is None:
            return
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            run = self._public_run(self._require_run(state, run_id))
        _safe_progress_callback(callback, run)

    @staticmethod
    def _mark_stale(run: dict[str, Any]) -> None:
        run["stale"] = True
        run["status"] = "stale"
        for item in run["items"]:
            if item["status"] in {"pending", "running"}:
                item["status"] = "stale"
        run["updated_at"] = _now()

    @staticmethod
    def _public_run(run: Mapping[str, Any]) -> dict[str, Any]:
        result = copy.deepcopy(dict(run))
        result.pop("cancellation_requested", None)
        result.pop("question_revisions", None)
        for item in result.get("items", []):
            if isinstance(item, dict):
                item.pop("request_id", None)
        statuses = [
            str(item.get("status") or "")
            for item in result.get("items", [])
            if isinstance(item, Mapping)
        ]
        result["progress"] = {
            "total": len(statuses),
            "processed": sum(
                status in {"suggested", "failed", "cancelled", "stale"}
                for status in statuses
            ),
            "completed": sum(status == "suggested" for status in statuses),
            "failed": sum(status == "failed" for status in statuses),
            "pending": sum(
                status in {"pending", "running"} for status in statuses
            ),
            "cancelled": sum(status == "cancelled" for status in statuses),
        }
        result["retryable"] = (
            not bool(result.get("stale"))
            and result["status"] in _TERMINAL_STATUSES
            and bool(TaxonomySuggestionService.retryable_proposal_ids(run))
        )
        return result

    @staticmethod
    def _require_run(
        state: Mapping[str, Any],
        run_id: object,
    ) -> dict[str, Any]:
        normalized = str(run_id or "").strip()
        run = state["runs"].get(normalized)
        if not isinstance(run, dict):
            raise TaxonomySuggestionNotFound(
                "Taxonomy suggestion run does not exist"
            )
        return run

    def _read_state_unlocked(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {
                "schema_version": 1,
                "runs": {},
                "requests": {},
            }
        payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        if (
            not isinstance(payload, Mapping)
            or payload.get("schema_version") != 1
            or not isinstance(payload.get("runs"), Mapping)
            or not isinstance(payload.get("requests"), Mapping)
        ):
            raise RuntimeError("Taxonomy suggestion state is invalid")
        return {
            "schema_version": 1,
            "runs": copy.deepcopy(dict(payload["runs"])),
            "requests": copy.deepcopy(dict(payload["requests"])),
        }

    def _write_state_unlocked(self, state: Mapping[str, Any]) -> None:
        _write_json_atomic(self.state_path, state)


def _positive_ids(values: Sequence[object]) -> list[int]:
    result: list[int] = []
    for value in values:
        try:
            item = int(value)
        except (TypeError, ValueError):
            continue
        if item > 0 and item not in result:
            result.append(item)
    return result


def _unique_strings(values: Sequence[object] | Any) -> list[str]:
    if isinstance(values, (str, bytes)):
        values = [values]
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _trim_text(value: object, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit]


def _short_chinese_reason(value: object, relation_kind: str) -> str:
    defaults = {
        "exact": "与现有词严格同义，可核对目标词后归并。",
        "broader": "候选范围比现有词更宽，需要教师确认是否保留。",
        "narrower": "候选是现有词下的细分概念，需要教师确认是否单列。",
        "related": "只找到相关词，不能安全自动归并。",
        "new_core_candidate": "未找到可复用的现有词，建议核对是否新增。",
        "wrong_dimension": "候选可能放错标签类别，需要教师调整。",
        "reject": "候选不适合作为规范标签，建议拒绝。",
        "uncertain": "现有证据不足，无法给出可靠归并结论。",
    }
    reason = " ".join(str(value or "").split())
    if not re.search(r"[\u3400-\u9fff]", reason):
        return defaults.get(relation_kind, defaults["uncertain"])
    first_sentence = re.split(r"(?<=[。！？!?；;])", reason, maxsplit=1)[0].strip()
    if len(first_sentence) <= 48:
        return first_sentence
    return f"{first_sentence[:47]}…"


def _request_token(value: object) -> str:
    token = str(value or "").strip().casefold()
    if re.fullmatch(r"[0-9a-f]{32}", token) is None:
        raise ValueError(
            "request_token must contain 32 hexadecimal characters"
        )
    return token


def _fingerprint(payload: Mapping[str, Any]) -> str:
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _callback_requests_cancel(
    callback: Callable[[], bool] | None,
) -> bool:
    if callback is None:
        return False
    try:
        return bool(callback())
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "optional operation unavailable: _callback_requests_cancel (%s)", type(exc).__name__,
        )
        return False


def _safe_progress_callback(
    callback: Callable[[dict[str, Any]], None] | None,
    snapshot: dict[str, Any],
) -> None:
    if callback is None:
        return
    try:
        callback(copy.deepcopy(snapshot))
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "optional operation unavailable: _safe_progress_callback (%s)", type(exc).__name__,
        )
        return



_write_json_atomic = write_json_atomic
