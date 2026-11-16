from __future__ import annotations

import copy
import hashlib
import json
import re
import sqlite3
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from question_bank.atomic_files import write_json_atomic
from question_bank.database.schema import connect
from question_bank.services.question_projection import read_model_write_batch
from question_bank.services.question_revision import question_revision, question_revisions
from question_bank.services.question_write_service import (
    ConfirmedQuestionTag,
    QuestionBankWriteService,
    QuestionWriteNotFound,
)
from question_bank.services.taxonomy_review_suggestions import TaxonomySuggestionNotFound
from question_bank.taxonomy.governance import (
    TaxonomyGovernance,
    TaxonomyProposalNotFound,
    TaxonomyRevisionConflict,
    TaxonomyValidationError,
)

_DIMENSION_TAG_TYPES = {
    "curriculum": "exam_scope",
    "knowledge": "knowledge_point",
    "ability": "ability",
    "method": "method",
    "thought": "thought",
    "model": "model",
    "special_type": "special_type",
}
_STATE_LOCK = threading.RLock()
_OPERATION_PAGE_SIZE = 20


class TaxonomyReviewRequestConflict(RuntimeError):
    """The same request token was reused for a different command."""


class TaxonomyReviewSelectionInvalid(ValueError):
    """Selected questions are not part of the proposal evidence."""


class TaxonomyReviewApplicationNotFound(LookupError):
    """A requested application receipt does not exist."""


class TaxonomyReviewUndoConflict(RuntimeError):
    """A later taxonomy or question edit prevents safe automatic undo."""


class TaxonomyReviewScopeUnavailable(RuntimeError):
    """An older review receipt has no verifiable list of selected questions."""


class TaxonomyReviewService:
    """Resolve a proposal and idempotently apply the decision to selected questions."""

    def __init__(
        self,
        *,
        review_state_path: Path,
        governance: TaxonomyGovernance,
        write_service: QuestionBankWriteService,
    ) -> None:
        self.review_state_path = Path(review_state_path)
        self.governance = governance
        self.write_service = write_service

    def preview_suggestion_batch(
        self,
        run: Mapping[str, Any],
        *,
        base_revision: int,
        policy_version: str = "strict-exact-v1",
    ) -> dict[str, Any]:
        snapshot = self.governance.observation_snapshot()
        if (
            int(base_revision) != int(snapshot["taxonomy_revision"])
            or int(run.get("taxonomy_revision") or -1) != int(base_revision)
            or int(run.get("evidence_revision") or 0)
            != int(snapshot["evidence_revision"])
            or str(run.get("graph_release_id") or "")
            != str(snapshot.get("graph_release_id") or "")
        ):
            raise TaxonomyReviewSelectionInvalid(
                "Suggestion versions or current evidence changed"
            )
        terms = {
            term["id"]: term
            for values in self.governance.catalog()["dimensions"].values()
            for term in values
        }
        current_refs = snapshot["current_question_refs"]
        active_ids = self._active_question_ids(
            question_id
            for refs in current_refs.values()
            for question_id in refs
        )
        items: list[dict[str, Any]] = []
        for item in run.get("items", []):
            if not isinstance(item, Mapping) or item.get("status") != "suggested":
                continue
            proposal = self.governance.get_proposal(str(item.get("proposal_id") or ""))
            suggestion = item.get("suggestion")
            if proposal is None or not isinstance(suggestion, Mapping):
                continue
            refs = [
                question_id
                for question_id in current_refs.get(proposal["id"], [])
                if question_id in active_ids
            ]
            targets = _unique_strings(suggestion.get("target_term_ids", []))
            target = terms.get(targets[0]) if len(targets) == 1 else None
            evidence_matches = set(refs) == set(
                _unique_positive_ids(suggestion.get("evidence_question_ids", []))
            )
            automatic = bool(
                refs
                and suggestion.get("relation_kind") == "exact"
                and not suggestion.get("legacy_format")
                and float(suggestion.get("confidence") or 0) >= 0.80
                and len(targets) == 1
                and target is not None
                and target.get("status") == "active"
                and target.get("dimension") == proposal["dimension"]
                and evidence_matches
                and int(suggestion.get("taxonomy_revision") or -1)
                == int(base_revision)
                and str(suggestion.get("graph_release_id") or "")
                == str(snapshot.get("graph_release_id") or "")
            )
            reasons: list[str] = []
            if not refs:
                reasons.append("current_evidence_missing")
            if suggestion.get("legacy_format"):
                reasons.append("legacy_suggestion_format")
            if suggestion.get("relation_kind") != "exact":
                reasons.append("teacher_judgement_required")
            if float(suggestion.get("confidence") or 0) < 0.80:
                reasons.append("confidence_below_threshold")
            if len(targets) != 1:
                reasons.append("target_count_not_one")
            if target is None or target.get("status") != "active":
                reasons.append("target_not_active")
            elif target.get("dimension") != proposal["dimension"]:
                reasons.append("target_dimension_mismatch")
            if not evidence_matches:
                reasons.append("evidence_changed")
            items.append(
                {
                    "proposal_id": proposal["id"],
                    "dimension": proposal["dimension"],
                    "proposed_name": proposal["proposed_name"],
                    "question_ids": refs,
                    "suggestion": copy.deepcopy(dict(suggestion)),
                    "automatic": automatic,
                    "reasons": reasons,
                }
            )
        policy_fingerprint = _fingerprint(
            {
                "run_id": run.get("run_id"),
                "base_revision": base_revision,
                "evidence_revision": snapshot["evidence_revision"],
                "graph_release_id": snapshot.get("graph_release_id"),
                "policy_version": policy_version,
                "items": items,
            }
        )
        return {
            "run_id": str(run.get("run_id") or ""),
            "base_revision": int(base_revision),
            "evidence_revision": int(snapshot["evidence_revision"]),
            "graph_release_id": str(snapshot.get("graph_release_id") or ""),
            "policy_version": policy_version,
            "policy_fingerprint": policy_fingerprint,
            "items": items,
            "counts": {
                "automatic": sum(bool(item["automatic"]) for item in items),
                "manual": sum(not bool(item["automatic"]) for item in items),
                "total": len(items),
            },
        }

    def apply_suggestion_batch(
        self,
        run: Mapping[str, Any],
        *,
        base_revision: int,
        request_token: str,
        accepted_manual_decisions: Sequence[Mapping[str, Any]] = (),
        policy_version: str = "strict-exact-v1",
        load_saved_scope: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        token = _request_token(request_token)
        command = {
            "kind": "suggestion_batch",
            "run_id": str(run.get("run_id") or ""),
            "base_revision": int(base_revision),
            "policy_version": policy_version,
            "accepted_manual_decisions": [
                dict(item) for item in accepted_manual_decisions
            ],
        }
        fingerprint = _fingerprint(command)
        with _STATE_LOCK:
            replay = self._receipt_replay(token, fingerprint)
            if replay is not None:
                return self._resume_application(replay, run_id=command["run_id"], load_saved_scope=load_saved_scope)
        preview = self.preview_suggestion_batch(
            run,
            base_revision=base_revision,
            policy_version=policy_version,
        )
        manual = {
            str(item.get("proposal_id") or ""): dict(item)
            for item in accepted_manual_decisions
            if isinstance(item, Mapping)
        }
        commands: list[dict[str, Any]] = []
        automated: list[str] = []
        teacher_confirmed: list[str] = []
        skipped: list[dict[str, str]] = []
        for item in preview["items"]:
            proposal_id = item["proposal_id"]
            decision = manual.get(proposal_id)
            if decision is not None:
                if decision.get("decision") == "defer":
                    skipped.append(
                        {"proposal_id": proposal_id, "reason": "teacher_deferred"}
                    )
                    continue
                commands.append(
                    {
                        "proposal_id": proposal_id,
                        "decision": str(decision.get("decision") or ""),
                        "target_term_ids": _unique_strings(
                            decision.get("target_term_ids", [])
                        ),
                        "edited_name": str(decision.get("edited_name") or ""),
                    }
                )
                teacher_confirmed.append(proposal_id)
                continue
            if item["automatic"]:
                commands.append(
                    {
                        "proposal_id": proposal_id,
                        "decision": "merge",
                        "target_term_ids": item["suggestion"]["target_term_ids"],
                    }
                )
                automated.append(proposal_id)
                continue
            skipped.append(
                {"proposal_id": proposal_id, "reason": "teacher_deferred"}
            )
        if not commands:
            raise TaxonomyReviewSelectionInvalid("Batch has no accepted decisions")
        tagging_proposals = {
            item["proposal_id"] for item in commands if item["decision"] != "reject"
        }
        refs = {
            item["proposal_id"]: item["question_ids"]
            for item in preview["items"] if item["proposal_id"] in tagging_proposals
        }
        with connect(self.write_service.db_path, update_read_models=False) as conn:
            revisions = question_revisions(conn, [qid for ids in refs.values() for qid in ids])
        receipt = {
            "operation_id": "",
            "request_token": token,
            "status": "prepared",
            "base_revision": int(base_revision),
            "taxonomy_revision": None,
            "automated_proposal_ids": automated,
            "teacher_confirmed_proposal_ids": teacher_confirmed,
            "skipped": skipped,
            "remaining_count": len(preview["items"]) - len(commands),
            "governance_commands": commands,
            "question_refs": refs,
            "question_revisions": {str(qid): revision for qid, revision in revisions.items()},
            "require_saved_question_revision": True,
            "outbox": [],
            "undo_status": "available",
        }
        with _STATE_LOCK:
            replay = self._receipt_replay(token, fingerprint)
            if replay is None:
                self._remember_receipt(token, fingerprint=fingerprint, command=command, result=receipt)
            return self._resume_application(
                replay if replay is not None else receipt,
                run_id=command["run_id"],
                load_saved_scope=load_saved_scope,
            )

    def _batch_operations(self) -> list[dict[str, Any]]:
        originals = [
            (token, receipt["command"].get("run_id", ""), receipt["result"])
            for token, receipt in self._read_state()["receipts"].items()
            if isinstance(receipt, Mapping)
            and isinstance(receipt.get("command"), Mapping)
            and receipt["command"].get("kind") == "suggestion_batch"
            and isinstance(receipt.get("result"), dict)
        ]
        prepared = [token for token, _, result in originals if result["status"] == "prepared"]
        commits = self.governance.read_batch_commits(prepared) if prepared else {}
        return [
            {**result, "run_id": run_id, **commits.get(token, {})}
            for token, run_id, result in originals
            if token in commits or (result.get("operation_id") and result["status"] != "prepared")
        ]

    def _find_operation(self, operation_id: str) -> dict[str, Any]:
        wanted = str(operation_id or "").strip()
        for result in self._batch_operations():
            if result["operation_id"] == wanted:
                return result
        raise TaxonomyReviewApplicationNotFound(
            "Taxonomy review operation does not exist"
        )

    def list_operations(self, offset: int) -> tuple[list[dict[str, Any]], int, int]:
        operations = sorted(
            self._batch_operations(),
            key=lambda op: (-int(op["taxonomy_revision"]), op["operation_id"]),
        )
        visible = []
        has_applied = False
        for operation in operations:
            if operation["status"] in {"prepared", "applying", "partial", "undoing"}:
                visible.append(operation)
            elif operation["status"] == "applied" and operation["undo_status"] == "available" and not has_applied:
                visible.append(operation)
                has_applied = True
        total = len(visible)
        last_offset = max(0, total - 1) // _OPERATION_PAGE_SIZE * _OPERATION_PAGE_SIZE
        offset = min(offset // _OPERATION_PAGE_SIZE * _OPERATION_PAGE_SIZE, last_offset)
        rows = []
        for operation in visible[offset:offset + _OPERATION_PAGE_SIZE]:
            status = operation["status"]
            groups = _tag_groups(operation)
            remaining = 0
            if status == "prepared":
                frozen_refs = operation.get("question_refs", {})
                remaining = len({qid for ids in frozen_refs.values() for qid in ids})
            elif status in {"applying", "partial"}:
                remaining = sum(group["status"] != "applied" for group in groups)
            rows.append({
                "operation_id": operation["operation_id"],
                "taxonomy_revision": operation["taxonomy_revision"],
                "status": "applying" if status == "prepared" else status,
                "applied_question_count": sum(group["status"] == "applied" for group in groups),
                "remaining_question_count": remaining,
                "undo_status": operation["undo_status"],
            })
        return rows, total, offset

    def read_operation(self, operation_id: str) -> dict[str, Any]:
        result = self._find_operation(operation_id)
        if result["status"] == "prepared":
            result["status"] = "applying"
        return result

    def continue_operation(
        self, operation_id: str, *, load_saved_scope: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        with _STATE_LOCK:
            receipt = self._find_operation(operation_id)
            if receipt["status"] == "undoing":
                raise TaxonomyReviewUndoConflict("Continue the pending undo instead")
            return self._resume_application(
                receipt, run_id=receipt.pop("run_id", ""), load_saved_scope=load_saved_scope
            )

    def undo_operation(
        self,
        *,
        operation_id: str,
        expected_revision: int,
        request_token: str,
    ) -> dict[str, Any]:
        token = _request_token(request_token)
        with _STATE_LOCK:
            receipt = self._find_operation(operation_id)
            if receipt["status"] == "undone":
                return receipt
            if receipt["taxonomy_revision"] != expected_revision:
                raise TaxonomyReviewUndoConflict("A later taxonomy revision exists")
            if receipt["status"] in {"prepared", "applying"}:
                raise TaxonomyReviewUndoConflict("Finish the current application before undo")
            receipt.pop("run_id", None)
            return self._resume_undo(receipt, token)


    def review_proposal(
        self,
        *,
        proposal_id: str,
        decision: str,
        expected_revision: int,
        request_token: str,
        edited_name: str | None = None,
        target_term_ids: Sequence[str] = (),
        question_ids: Sequence[int] | None = None,
    ) -> dict[str, Any]:
        token = _request_token(request_token)
        proposal_id = str(proposal_id or "").strip()
        target_ids = _unique_strings(target_term_ids)
        selected_input = (
            None
            if question_ids is None
            else _unique_positive_ids(question_ids)
        )
        command = {
            "kind": "review",
            "proposal_id": proposal_id,
            "decision": str(decision or "").strip(),
            "expected_revision": int(expected_revision),
            "edited_name": str(edited_name or "").strip(),
            "target_term_ids": target_ids,
            "question_ids": selected_input,
        }
        fingerprint = _fingerprint(command)
        replay = self._receipt_replay(token, fingerprint)
        if replay is not None:
            return replay

        proposal = self.governance.get_proposal(proposal_id)
        if proposal is None:
            raise TaxonomyProposalNotFound("Proposal does not exist")
        available = _unique_positive_ids(proposal.get("question_refs", []))
        selected = available if selected_input is None else selected_input
        if not set(selected).issubset(set(available)):
            raise TaxonomyReviewSelectionInvalid(
                "Selected questions must belong to the proposal evidence"
            )

        with read_model_write_batch(self.write_service.db_path, self.write_service.data_root):
            reviewed = self.governance.review_proposal(
                proposal_id=proposal_id,
                decision=command["decision"],
                edited_name=command["edited_name"] or None,
                target_term_ids=target_ids,
                expected_revision=int(expected_revision),
                request_token=token,
                include_extended=True,
            )
            approved_terms = [
                dict(item)
                for item in reviewed.get("approved_terms", [])
                if isinstance(item, Mapping)
            ]
            application = self._apply_terms(
                approved_terms,
                selected_question_ids=selected,
            )
            result = {
                **reviewed,
                "approved_terms": approved_terms,
                "application": application,
                "request_token": token,
            }
            self._remember_receipt(
                token,
                fingerprint=fingerprint,
                command=command,
                result=result,
            )
            return copy.deepcopy(result)


    def retry_application(
        self,
        *,
        application_token: str,
        request_token: str,
        question_ids: Sequence[int] | None = None,
    ) -> dict[str, Any]:
        source_token = _request_token(application_token)
        retry_token = _request_token(request_token)
        state = self._read_state()
        source = state["receipts"].get(source_token)
        if not isinstance(source, Mapping):
            raise TaxonomyReviewApplicationNotFound(
                "Taxonomy review application does not exist"
            )
        source_result = source.get("result")
        if not isinstance(source_result, Mapping) or source_result.get("operation_id"):
            raise TaxonomyReviewApplicationNotFound(
                "Taxonomy review application is unavailable"
            )
        source_application = source_result.get("application")
        if not isinstance(source_application, Mapping):
            raise TaxonomyReviewApplicationNotFound(
                "Taxonomy review application is unavailable"
            )
        failed_ids = _unique_positive_ids(
            item.get("question_id")
            for item in source_application.get("failures", [])
            if isinstance(item, Mapping)
        )
        selected = (
            failed_ids
            if question_ids is None
            else _unique_positive_ids(question_ids)
        )
        if not set(selected).issubset(set(failed_ids)):
            raise TaxonomyReviewSelectionInvalid(
                "Only failed question applications can be retried"
            )
        command = {
            "kind": "retry_application",
            "application_token": source_token,
            "question_ids": selected,
        }
        fingerprint = _fingerprint(command)
        replay = self._receipt_replay(retry_token, fingerprint)
        if replay is not None:
            return replay

        terms = [
            dict(item)
            for item in source_result.get("approved_terms", [])
            if isinstance(item, Mapping)
        ]
        retried = self._apply_terms(terms, selected_question_ids=selected)
        previously_applied = _unique_positive_ids(
            source_application.get("applied_question_ids", [])
        )
        untouched_failures = [
            dict(item)
            for item in source_application.get("failures", [])
            if isinstance(item, Mapping)
            and int(item.get("question_id") or 0) not in set(selected)
        ]
        failures = [*untouched_failures, *retried["failures"]]
        applied = _unique_positive_ids(
            [*previously_applied, *retried["applied_question_ids"]]
        )
        all_selected = _unique_positive_ids(
            source_application.get("selected_question_ids", [])
        )
        application = {
            "status": _application_status(
                selected_count=len(all_selected),
                applied_count=len(applied),
                failure_count=len(failures),
            ),
            "selected_question_ids": all_selected,
            "applied_question_ids": applied,
            "failures": failures,
        }
        result = {
            **copy.deepcopy(dict(source_result)),
            "application": application,
            "request_token": retry_token,
            "retry_of": source_token,
        }
        self._remember_receipt(
            retry_token,
            fingerprint=fingerprint,
            command=command,
            result=result,
        )
        return copy.deepcopy(result)

    def _active_question_ids(self, values) -> set[int]:
        ids = _unique_positive_ids(values)
        if not ids:
            return set()
        placeholders = ",".join("?" for _ in ids)
        with connect(self.write_service.db_path, data_root=self.write_service.data_root) as conn:
            rows = conn.execute(
                f"""
                SELECT q.id
                FROM questions q
                LEFT JOIN papers p ON p.id = q.paper_id
                WHERE q.id IN ({placeholders})
                  AND COALESCE(q.is_deleted, 0) = 0
                  AND COALESCE(p.import_status, '') <> 'deleted'
                """,
                ids,
            ).fetchall()
        return {int(row[0]) for row in rows}

    def _build_outbox(
        self,
        decisions: Sequence[Mapping[str, Any]],
        receipt: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        refs = receipt["question_refs"]
        revisions = receipt.get("question_revisions", {})
        by_question: dict[int, dict[str, Any]] = {}
        for decision in decisions:
            proposal = decision.get("proposal")
            if not isinstance(proposal, Mapping):
                continue
            approved = [
                item
                for item in decision.get("approved_terms", [])
                if isinstance(item, Mapping)
            ]
            if not approved:
                continue
            for question_id in refs.get(str(proposal.get("id") or ""), []):
                group = by_question.setdefault(
                    int(question_id),
                    {
                        "question_id": int(question_id),
                        "status": "pending",
                        "before_revision": revisions.get(str(question_id)),
                        "after_revision": None,
                        "error": None,
                        "tags": [],
                    },
                )
                for term in approved:
                    tag_type = _DIMENSION_TAG_TYPES.get(
                        str(term.get("dimension") or "")
                    )
                    tag_value = str(term.get("name") or "").strip()
                    if not tag_type or not tag_value:
                        raise TaxonomyReviewSelectionInvalid(
                            "A taxonomy dimension has no question-tag mapping"
                        )
                    key = (tag_type, tag_value)
                    if any(
                        (item["tag_type"], item["tag_value"]) == key
                        for item in group["tags"]
                    ):
                        continue
                    group["tags"].append(
                        {
                            "proposal_id": str(proposal.get("id") or ""),
                            "tag_type": tag_type,
                            "tag_value": tag_value,
                            "tag_id": None,
                            "preexisting": None,
                        }
                    )
        return [by_question[key] for key in sorted(by_question)]

    def _resume_application(
        self,
        result: dict[str, Any],
        *,
        run_id: str,
        load_saved_scope: Callable[[str], Mapping[str, Any]] | None,
    ) -> dict[str, Any]:
        if result["status"] not in {"prepared", "applying", "partial"}:
            return result
        if result["status"] == "prepared" and "question_refs" not in result:
            self._restore_prepared_scope(result, run_id, load_saved_scope)
        with read_model_write_batch(self.write_service.db_path, self.write_service.data_root):
            if result.get("status") == "prepared":
                reviewed = self.governance.review_batch(
                    commands=result["governance_commands"],
                    expected_revision=int(result["base_revision"]),
                    request_token=result["request_token"],
                )
                operation_id = str(reviewed["operation_id"])
                result["operation_id"] = operation_id
                result["taxonomy_revision"] = int(
                    reviewed["taxonomy_revision"]
                )
                result["outbox"] = self._build_outbox(
                    reviewed["decisions"], result
                )
                result["status"] = "applying"
                self._replace_receipt_result(result["request_token"], result)
            for group in _tag_groups(result):
                if group["status"] != "applied":
                    self._apply_outbox_group(
                        result["operation_id"], group,
                        require_saved_revision=bool(result.get("require_saved_question_revision")),
                    )
                    self._replace_receipt_result(result["request_token"], result)
            self._summarize_application(result)
            result["status"] = result["application"]["status"]
            self._replace_receipt_result(result["request_token"], result)
            return result

    @staticmethod
    def _restore_prepared_scope(
        receipt: dict[str, Any],
        run_id: str,
        load_saved_scope: Callable[[str], Mapping[str, Any]] | None,
    ) -> None:
        proposal_ids = {
            command["proposal_id"]
            for command in receipt["governance_commands"] if command["decision"] != "reject"
        }
        if not proposal_ids:
            receipt["question_refs"] = {}
            return
        saved_scope: Mapping[str, Any] = {}
        if run_id and load_saved_scope is not None:
            try:
                saved_scope = load_saved_scope(run_id)
            except TaxonomySuggestionNotFound:
                pass
        refs = saved_scope.get("question_refs")
        if (saved_scope.get("taxonomy_revision") != receipt["base_revision"]
                or not isinstance(refs, Mapping)
                or not all(isinstance(refs.get(proposal_id), list) for proposal_id in proposal_ids)):
            raise TaxonomyReviewScopeUnavailable("原审核记录缺少当时确认的题目范围，请人工核对。")
        receipt["question_refs"] = {proposal_id: _unique_positive_ids(refs[proposal_id]) for proposal_id in proposal_ids}
        receipt["question_revisions"] = saved_scope.get("question_revisions") or {}
        receipt["require_saved_question_revision"] = True

    @staticmethod
    def _summarize_application(receipt: dict[str, Any]) -> None:
        groups = _tag_groups(receipt)
        failures = [
            {
                "question_id": int(group["question_id"]),
                "category": group.get("error_category") or "write_failed",
                "message": str(group.get("error") or "标签待补写"),
            }
            for group in groups if group["status"] != "applied"
        ]
        receipt["application"] = {
            "status": "partial" if failures else "applied",
            "applied_question_ids": [
                int(group["question_id"]) for group in groups if group["status"] == "applied"
            ],
            "failures": failures,
        }


    def _apply_outbox_group(
        self,
        operation_id: str,
        group: dict[str, Any],
        *,
        require_saved_revision: bool,
    ) -> None:
        try:
            with connect(self.write_service.db_path, data_root=self.write_service.data_root) as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._apply_tag_group(conn, operation_id, group, require_saved_revision)
            group["status"] = "applied"
            group["error"] = None
            group.pop("error_category", None)
        except QuestionWriteNotFound:
            group["status"] = "pending"
            group["error_category"] = "question_not_found"
            group["error"] = "关联题目不存在或已移出题库。"
        except TaxonomyReviewScopeUnavailable as exc:
            group["status"] = "pending"
            group["error_category"] = "write_failed"
            group["error"] = str(exc)
        except TaxonomyReviewUndoConflict:
            group["status"] = "pending"
            group["error_category"] = "write_failed"
            group["error"] = "题目已有后续修改，保留现有标签。"
        except Exception as exc:
            group["status"] = "pending"
            group["error_category"] = "write_failed"
            group["error"] = type(exc).__name__

    def _apply_tag_group(
        self, conn: sqlite3.Connection, operation_id: str, group: dict[str, Any],
        require_saved_revision: bool,
    ) -> None:
        question_id = int(group["question_id"])
        stored = self._applied_tag_records(conn, operation_id, question_id)
        if stored:
            self._restore_applied_group(group, stored)
            return
        row = conn.execute(
            """
            SELECT q.id
            FROM questions q
            LEFT JOIN papers p ON p.id = q.paper_id
            WHERE q.id = ?
              AND COALESCE(q.is_deleted, 0) = 0
              AND COALESCE(p.import_status, '') <> 'deleted'
            """,
            (question_id,),
        ).fetchone()
        if row is None:
            raise QuestionWriteNotFound("Question is not active")
        before_revision = question_revision(conn, question_id)
        stored_before = group.get("before_revision")
        if require_saved_revision and not stored_before:
            raise TaxonomyReviewScopeUnavailable("原批次缺少本题确认时的修订号，请人工核对。")
        if stored_before and stored_before != before_revision:
            raise TaxonomyReviewUndoConflict("Question changed before taxonomy tags were applied")
        group["before_revision"] = before_revision
        for tag in group["tags"]:
            existing = conn.execute(
                """
                SELECT id, source, model_name
                FROM question_tags
                WHERE question_id = ? AND tag_type = ? AND tag_value = ?
                ORDER BY id LIMIT 1
                """,
                (question_id, tag["tag_type"], tag["tag_value"]),
            ).fetchone()
            if existing is not None:
                inserted_by_operation = (
                    str(existing["source"] or "") == "taxonomy_review"
                    and str(existing["model_name"] or "") == operation_id
                )
                tag["tag_id"] = int(existing["id"])
                tag["preexisting"] = not inserted_by_operation
                continue
            cursor = conn.execute(
                """
                INSERT INTO question_tags (
                    question_id, tag_type, tag_value, confidence,
                    source, model_name
                ) VALUES (?, ?, ?, NULL, 'taxonomy_review', ?)
                """,
                (question_id, tag["tag_type"], tag["tag_value"], operation_id),
            )
            tag["tag_id"] = int(cursor.lastrowid)
            tag["preexisting"] = False
        conn.execute(
            "UPDATE questions SET updated_at = datetime('now','localtime') WHERE id = ?",
            (question_id,),
        )
        group["after_revision"] = question_revision(conn, question_id)
        self._write_application_ledger(conn, operation_id, group)
        group["after_revision"] = question_revision(conn, question_id)

    @staticmethod
    def _applied_tag_records(
        conn: sqlite3.Connection, operation_id: str, question_id: int
    ) -> list[sqlite3.Row]:
        return conn.execute(
            """
            SELECT proposal_id, question_tag_id, tag_type, tag_value, preexisting,
                   before_revision, after_revision, undo_status
            FROM taxonomy_review_applications
            WHERE operation_id = ? AND question_id = ? AND write_status = 'applied'
            ORDER BY id
            """,
            (operation_id, question_id),
        ).fetchall()

    @staticmethod
    def _restore_applied_group(group: dict[str, Any], rows: Sequence[sqlite3.Row]) -> None:
        group["before_revision"] = rows[0]["before_revision"]
        # Ledger insertion advances the question revision once per tag.
        revision = rows[0]["after_revision"]
        prefix, _, version = str(revision or "").partition(":")
        group["after_revision"] = f"{prefix}:{int(version) + len(rows)}" if version.isdigit() else revision
        group["tags"] = [
            {
                "proposal_id": item["proposal_id"],
                "tag_type": item["tag_type"],
                "tag_value": item["tag_value"],
                "tag_id": item["question_tag_id"],
                "preexisting": bool(item["preexisting"]),
            }
            for item in rows
        ]
        group["status"] = "applied"
        group["error"] = None
        group.pop("error_category", None)
        if all(row["undo_status"] in {"removed", "preserved"} for row in rows):
            group["undo_status"] = "completed"

    @staticmethod
    def _write_application_ledger(
        conn: sqlite3.Connection,
        operation_id: str,
        group: Mapping[str, Any],
    ) -> None:
        for tag in group.get("tags", []):
            conn.execute(
                """
                INSERT INTO taxonomy_review_applications (
                    operation_id, proposal_id, question_id, question_tag_id,
                    tag_type, tag_value, preexisting, before_revision,
                    after_revision, write_status, undo_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'applied', 'available')
                """,
                (
                    operation_id,
                    tag["proposal_id"],
                    int(group["question_id"]),
                    tag.get("tag_id"),
                    tag["tag_type"],
                    tag["tag_value"],
                    1 if tag.get("preexisting") else 0,
                    group.get("before_revision"),
                    group.get("after_revision"),
                ),
            )

    def _resume_undo(self, receipt: dict[str, Any], token: str) -> dict[str, Any]:
        original_status = receipt["status"]
        operation_id = receipt["operation_id"]
        receipt_token = receipt["request_token"]
        with read_model_write_batch(self.write_service.db_path, self.write_service.data_root):
            with connect(self.write_service.db_path, data_root=self.write_service.data_root) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    groups = self._undo_groups(conn, receipt)
                except TaxonomyReviewUndoConflict:
                    if (
                        original_status == "undoing"
                        and not self.governance.undo_committed(
                            operation_id, expected_revision=receipt["taxonomy_revision"]
                        )
                    ):
                        self._restore_application_status(receipt)
                    raise
                if original_status != "undoing":
                    receipt["undo_from_status"] = original_status
                    receipt["status"] = "undoing"
                    receipt["undo_request_token"] = token
                    self._replace_receipt_result(receipt_token, receipt)
                try:
                    undone = self.governance.undo_review_batch(
                        operation_id=operation_id,
                        expected_revision=receipt["taxonomy_revision"],
                        request_token=receipt.get("undo_request_token") or token,
                    )
                except (TaxonomyRevisionConflict, TaxonomyValidationError) as exc:
                    # The governance method returns the committed undo before
                    # checking revisions, so these conflicts precede its write.
                    self._restore_application_status(receipt)
                    raise TaxonomyReviewUndoConflict(str(exc)) from exc
                receipt["undo_taxonomy_revision"] = undone["taxonomy_revision"]
                self._drain_undo(conn, operation_id, groups)
            self._summarize_application(receipt)
            receipt["status"] = "undone"
            receipt["undo_status"] = "completed"
            self._replace_receipt_result(receipt_token, receipt)
            return receipt

    def _restore_application_status(self, receipt: dict[str, Any]) -> None:
        self._summarize_application(receipt)
        receipt["status"] = receipt.pop("undo_from_status", None) or receipt["application"]["status"]
        receipt.pop("undo_request_token", None)
        self._replace_receipt_result(receipt["request_token"], receipt)

    def _undo_groups(self, conn: sqlite3.Connection, receipt: dict[str, Any]) -> list[dict[str, Any]]:
        operation_id = receipt["operation_id"]
        groups = []
        for group in _tag_groups(receipt):
            question_id = int(group["question_id"])
            rows = self._applied_tag_records(conn, operation_id, question_id)
            if not rows:
                if group["status"] == "applied" and any(not tag["preexisting"] for tag in group["tags"]):
                    raise TaxonomyReviewUndoConflict("The recorded tags are no longer available")
                continue
            self._restore_applied_group(group, rows)
            if group.get("undo_status") == "completed":
                continue
            if any(not tag["preexisting"] for tag in group["tags"]):
                if question_revision(conn, question_id) != group["after_revision"]:
                    raise TaxonomyReviewUndoConflict("A question changed after this taxonomy batch")
                for tag in group["tags"]:
                    if tag["preexisting"]:
                        continue
                    belongs = conn.execute(
                        """
                        SELECT 1 FROM question_tags
                        WHERE id = ? AND question_id = ? AND source = 'taxonomy_review' AND model_name = ?
                        """,
                        (tag["tag_id"], question_id, operation_id),
                    ).fetchone()
                    if belongs is None:
                        raise TaxonomyReviewUndoConflict("A taxonomy tag changed after this batch")
            groups.append(group)
        return groups

    @staticmethod
    def _drain_undo(conn: sqlite3.Connection, operation_id: str, groups: Sequence[dict[str, Any]]) -> None:
        for group in groups:
            question_id = int(group["question_id"])
            conn.execute(
                """
                UPDATE taxonomy_review_applications
                SET question_tag_id = CASE WHEN preexisting = 0 THEN NULL ELSE question_tag_id END,
                    undo_status = CASE WHEN preexisting = 1 THEN 'preserved' ELSE 'removed' END,
                    updated_at = datetime('now','localtime')
                WHERE operation_id = ? AND question_id = ? AND write_status = 'applied' AND undo_status = 'available'
                """,
                (operation_id, question_id),
            )
            new_ids = [(tag["tag_id"], question_id, operation_id) for tag in group["tags"] if not tag["preexisting"]]
            if new_ids:
                conn.executemany(
                    "DELETE FROM question_tags WHERE id = ? AND question_id = ? AND source = 'taxonomy_review' AND model_name = ?",
                    new_ids,
                )
                conn.execute(
                    "UPDATE questions SET updated_at = datetime('now','localtime') WHERE id = ?",
                    (question_id,),
                )
            group["undo_status"] = "completed"

    def _replace_receipt_result(
        self,
        token: str,
        result: Mapping[str, Any],
    ) -> None:
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            receipt = state["receipts"].get(token)
            if receipt is None:
                return
            receipt["result"] = copy.deepcopy(dict(result))
            _write_json_atomic(self.review_state_path, state)

    def _apply_terms(
        self,
        terms: Sequence[Mapping[str, Any]],
        *,
        selected_question_ids: Sequence[int],
    ) -> dict[str, Any]:
        selected = _unique_positive_ids(selected_question_ids)
        tags: list[ConfirmedQuestionTag] = []
        for term in terms:
            tag_type = _DIMENSION_TAG_TYPES.get(
                str(term.get("dimension") or "").strip()
            )
            name = str(term.get("name") or "").strip()
            if tag_type and name:
                tags.append(ConfirmedQuestionTag(tag_type, name))
        if not selected or not tags:
            return {
                "status": "not_requested",
                "selected_question_ids": selected,
                "applied_question_ids": [],
                "failures": [],
            }
        applied: list[int] = []
        failures: list[dict[str, Any]] = []
        for question_id in selected:
            try:
                self.write_service.add_tags(question_id, tags=tags)
            except QuestionWriteNotFound:
                failures.append(
                    {
                        "question_id": question_id,
                        "category": "question_not_found",
                        "message": "关联题目不存在或已移出题库。",
                    }
                )
            except Exception:
                failures.append(
                    {
                        "question_id": question_id,
                        "category": "write_failed",
                        "message": "题目标签暂时未能写入，可单独重试。",
                    }
                )
            else:
                applied.append(question_id)
        return {
            "status": _application_status(
                selected_count=len(selected),
                applied_count=len(applied),
                failure_count=len(failures),
            ),
            "selected_question_ids": selected,
            "applied_question_ids": applied,
            "failures": failures,
        }

    def _receipt_replay(
        self,
        token: str,
        fingerprint: str,
    ) -> dict[str, Any] | None:
        state = self._read_state()
        receipt = state["receipts"].get(token)
        if receipt is None:
            return None
        if receipt.get("fingerprint") != fingerprint:
            raise TaxonomyReviewRequestConflict(
                "Request token was already used for a different review command"
            )
        result = receipt.get("result")
        if not isinstance(result, Mapping):
            raise TaxonomyReviewRequestConflict(
                "Stored review receipt is incomplete"
            )
        return copy.deepcopy(dict(result))

    def _remember_receipt(
        self,
        token: str,
        *,
        fingerprint: str,
        command: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> None:
        with _STATE_LOCK:
            state = self._read_state_unlocked()
            existing = state["receipts"].get(token)
            if existing is not None:
                if existing.get("fingerprint") != fingerprint:
                    raise TaxonomyReviewRequestConflict(
                        "Request token was already used for a different review command"
                    )
                return
            state["receipts"][token] = {
                "fingerprint": fingerprint,
                "command": copy.deepcopy(dict(command)),
                "result": copy.deepcopy(dict(result)),
            }
            _write_json_atomic(self.review_state_path, state)

    def _read_state(self) -> dict[str, Any]:
        with _STATE_LOCK:
            return self._read_state_unlocked()

    def _read_state_unlocked(self) -> dict[str, Any]:
        if not self.review_state_path.exists():
            return {"schema_version": 1, "receipts": {}}
        payload = json.loads(self.review_state_path.read_text(encoding="utf-8"))
        if (
            not isinstance(payload, Mapping)
            or payload.get("schema_version") != 1
            or not isinstance(payload.get("receipts"), Mapping)
        ):
            raise RuntimeError("Taxonomy review receipt state is invalid")
        return {
            "schema_version": 1,
            "receipts": copy.deepcopy(dict(payload["receipts"])),
        }


def _tag_groups(receipt: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [group for group in receipt.get("outbox", []) if group.get("tags")]


def _request_token(value: object) -> str:
    token = str(value or "").strip().casefold()
    if re.fullmatch(r"[0-9a-f]{32}", token) is None:
        raise ValueError("request_token must contain 32 hexadecimal characters")
    return token


def _unique_strings(values: Sequence[object]) -> list[str]:
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _unique_positive_ids(values) -> list[int]:
    result: list[int] = []
    for value in values:
        try:
            question_id = int(value)
        except (TypeError, ValueError):
            continue
        if question_id > 0 and question_id not in result:
            result.append(question_id)
    return result


def _application_status(
    *,
    selected_count: int,
    applied_count: int,
    failure_count: int,
) -> str:
    if selected_count <= 0:
        return "not_requested"
    if failure_count <= 0 and applied_count == selected_count:
        return "applied"
    if applied_count > 0:
        return "partial"
    return "failed"


def _fingerprint(payload: Mapping[str, Any]) -> str:
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()



_write_json_atomic = write_json_atomic
