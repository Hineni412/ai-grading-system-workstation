from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from backend.config_workspace.deferred_analysis import (
    DeferredAnalysisArtifact,
    DeferredAnalysisArtifactStore,
)
from backend.config_workspace.locks import session_config_lock
from backend.config_workspace.publish import (
    LoadedEditorConfig,
    config_revision as current_config_revision,
    load_editor_config,
)
from backend.config_workspace.sources import ConfigSourceRecord, ConfigSourceService, WordImageDecisionError
from backend.exam_intake import INTAKE_REQUIRED_KEY, intake_is_complete, session_intake_details
from path_manager import resolve_stored_file_path
from question_bank.current_knowledge import CurrentFineTermResolver, CurrentKnowledgeResolver
from question_bank.database.schema import connect
from question_bank.parsers.type_detector import question_type_from_rubric
from question_bank.services.question_write_service import QuestionBankWriteService
from question_bank.services.question_projection import read_model_write_batch
from question_bank.services.file_cache import batch_file_reads
from question_bank.services.duplicate_analysis_copy_service import stored_reusable_fields
from question_bank.services.source_question_link_service import (
    SourceQuestionLinkService,
    _normalize_question_number,
    _source_question_id,
)
from question_bank.solution_evidence import (
    SolutionEvidenceRepository,
)
from question_bank.taxonomy.curriculum_catalog import curriculum_volume
from question_bank.training_criteria import (
    ConfirmedQuestionAdoptionLink,
    DeferredCombinedProjectionWriter,
    ExistingTagProjectionWriter,
    QuestionAnalysisInputLoader,
    TrainingCriterionModule,
)
from question_bank.training_criteria.adapters import (
    BankQuestionTypeSuggestionWriter,
)
from question_bank.training_criteria.analysis import source_content_hash_reuse

from .manager import JobCancellationRequested, JobContext
from .question_import import run_question_import_job
from .tagging_sync import _failure, run_tagging_sync_job

if TYPE_CHECKING:
    from .store import JobRecord

QuestionImportRunner = Callable[..., dict[str, object]]
TaggingSyncRunner = Callable[..., dict[str, object]]
LOGGER = logging.getLogger(__name__)
_ADOPTION_FIELDS = {
    "tagged_question_ids": ("tag_status", "tagged_count"),
    "evidence_question_ids": ("evidence_status", "evidence_count"),
    "criteria_question_ids": ("criteria_status", "criteria_count"),
}


class StaleQuestionBankSyncError(RuntimeError):
    """The session source or editable grading configuration changed."""


@dataclass(frozen=True, slots=True)
class _ChildJobContext:
    parent: JobContext
    payload: dict[str, Any]
    progress_start: float
    progress_end: float
    stage: str

    @property
    def job_id(self) -> int:
        return self.parent.job_id

    @property
    def job_type(self) -> str:
        return self.parent.job_type

    @property
    def store(self):
        return self.parent.store

    def report(self, progress: float, _stage: str, detail: str = "") -> None:
        bounded = min(1.0, max(0.0, float(progress)))
        mapped = self.progress_start + (
            (self.progress_end - self.progress_start) * bounded
        )
        self.parent.report(mapped, self.stage, detail)

    @property
    def cancel_requested(self) -> bool:
        return self.parent.cancel_requested

    def raise_if_cancelled(self) -> None:
        self.parent.raise_if_cancelled()


def run_session_question_bank_sync_job(
    *,
    context: JobContext,
    grading_db: Any,
    question_bank_db_path: Path,
    data_root: Path,
    write_service: QuestionBankWriteService,
    question_import_runner: QuestionImportRunner = run_question_import_job,
    tagging_sync_runner: TaggingSyncRunner = run_tagging_sync_job,
    ai_service_factory: Callable[[], Any],
    taxonomy_governance: Any,
    analysis_artifact_root: Path | None = None,
) -> dict[str, object]:
    """Import an archived session paper, then run governed AI tagging.

    This job adopts a completed analysis into the question bank. It cannot
    publish, replace, or invalidate a grading rubric, and it must not start a
    second tagging run when the analysis artifact is missing.
    """

    payload = context.payload
    session_id = _positive_int(payload.get("session_id"), "session_id")
    source_sha256 = _sha256(
        payload.get("source_paper_sha256"),
        "source_paper_sha256",
    )
    config_revision = str(payload.get("config_revision") or "").strip()
    if not config_revision or len(config_revision) > 256:
        raise ValueError("config_revision must be a nonempty version")
    mode = str(payload.get("mode") or "").strip()
    if mode not in {"sync", "sync_retry", "tag_retry"}:
        raise ValueError("unsupported question-bank sync mode")
    asset_overrides = _asset_overrides(payload.get("asset_overrides"))
    volume = curriculum_volume(volume_id=payload.get("curriculum_volume_id"))
    if volume is None:
        raise ValueError("question-bank sync requires a valid curriculum volume")
    upload_config_dir = analysis_artifact_root or Path(data_root) / "config" / "uploaded"
    link_service = SourceQuestionLinkService(Path(question_bank_db_path))
    link_rollback_changes: list[dict[str, Any]] = []
    import_result: dict[str, object] = {}
    tagging_result: dict[str, object] = {}
    link_result: dict[str, Any] = {}
    result: dict[str, object] = {}
    previous_retry = _sync_retry_source(context) if mode == "tag_retry" else None
    previous_result = dict(previous_retry.result) if previous_retry is not None else {}
    links_checked = False
    expected_question_count = 0
    expected_config_paths: tuple[str, str] = ("", "")
    required = False
    claimed = False
    settled = False
    try:
        loaded, source_path = _load_current_inputs(
            grading_db, session_id=session_id, source_sha256=source_sha256,
            config_revision=config_revision, data_root=Path(data_root),
            require_configured=not bool(payload.get("analysis_artifact_id")),
        )
        expected_config_paths = (
            str(loaded.session.get("rubric_path") or ""),
            str(loaded.session.get("answer_key_path") or ""),
        )
        source_bytes = source_path.read_bytes()
        if hashlib.sha256(source_bytes).hexdigest() != source_sha256:
            raise StaleQuestionBankSyncError("archived source paper changed")
        source_questions = loaded.payload.get("rubric", {}).get("questions", [])
        expected_question_count = len(source_questions) if isinstance(source_questions, list) else 0
        required = bool(session_intake_details(loaded.session).get(INTAKE_REQUIRED_KEY))
        if required and intake_is_complete(loaded.session) and not payload.get("analysis_artifact_id"):
            result = {
                "session_id": session_id, "outcome": "stale",
                "reason": "intake_already_complete", "missing_steps": [], "retryable": False,
            }
            return result
        claimed = context.store.claim_question_bank_sync_state_if_current(
            session_id=session_id, job_id=context.job_id, source_paper_sha256=source_sha256,
            config_revision=config_revision,
            expected_rubric_path=expected_config_paths[0],
            expected_answer_key_path=expected_config_paths[1],
            details={
                "stage": "tagging" if mode == "tag_retry" else "importing",
                "mode": mode,
                INTAKE_REQUIRED_KEY: required,
            },
        )
        if not claimed:
            raise StaleQuestionBankSyncError("question-bank sync ownership changed")
        context.raise_if_cancelled()
        deferred_artifact = _load_deferred_artifact(
            payload, analysis_artifact_root=analysis_artifact_root, session_id=session_id,
            curriculum_volume_id=str(volume["id"]),
        )
        type_overrides = _rubric_type_overrides(loaded)
        if mode == "tag_retry":
            question_ids = _question_ids(payload.get("question_ids"))
            import_result = {
                "outcome": "complete",
                "successful_question_ids": question_ids,
                "failed_question_ids": [],
                "failed_count": 0,
                "retryable": False,
            }
        else:
            context.report(0.03, "question_bank_sync", "staging")
            source_filename = _source_filename(
                payload.get("source_safe_filename"),
                source_path=source_path,
                source_sha256=source_sha256,
            )
            record = None
            if deferred_artifact is not None and analysis_artifact_root is not None:
                record = ConfigSourceService(Path(analysis_artifact_root)).load_for_generation(
                    session_id=session_id, source_id=deferred_artifact.source_id,
                    source_revision=deferred_artifact.source_revision,
                )
            elif ref := next((o for o in asset_overrides if o.get("candidate_id")), None):
                record = ConfigSourceService(upload_config_dir).load(
                    session_id=session_id, source_id=ref["source_id"], require_active=False)
            if record is not None and asset_overrides and record.sha256 != source_sha256:
                raise ValueError("图片决定对应的试卷与本次入库原卷不同。")
            source_answers, asset_overrides = _bank_import_material(record, asset_overrides, source_path.suffix)
            upload = write_service.stage_upload(
                filename=source_filename,
                content=source_bytes,
            )
            request = write_service.create_import_request(upload_id=upload.upload_id)
            import_context = _ChildJobContext(
                parent=context,
                payload={
                    "request_id": request.request_id,
                    "paper_defaults": {
                        "year": str(datetime.now().astimezone().year),
                        "exam_type": "阶段练习",
                        "grade": str(volume["grade"]),
                        "semester": str(volume["semester"]),
                        "textbook_version": str(volume["textbook_version"]),
                    },
                    "asset_overrides": asset_overrides,
                    "type_overrides": type_overrides,
                },
                progress_start=0.05,
                progress_end=0.46,
                stage="question_bank_import",
            )
            import_result = question_import_runner(
                context=import_context,
                question_bank_db_path=Path(question_bank_db_path),
                data_root=Path(data_root),
                write_service=write_service,
                source_answers=source_answers,
            )
            question_ids = _question_ids(
                import_result.get("successful_question_ids"),
                allow_empty=True,
            )

        import_progress = _result(
            session_id=session_id, mode=mode, import_result=import_result,
            tagging_result={}, link_result={},
        )
        if previous_result:
            import_progress = dict(previous_result)
        import_progress["question_count"] = max(expected_question_count, int(import_progress.get("question_count") or 0))
        context.store.record_question_bank_sync_progress(context.job_id, import_progress)
        context.raise_if_cancelled()
        if question_ids and deferred_artifact is None:
            raise ValueError(
                "question-bank intake requires the completed analysis artifact; "
                "refusing a second tagging run"
            )
        candidates = _bank_questions(
            Path(question_bank_db_path),
            question_ids,
            paper_id=_imported_paper_id(import_result),
        )
        if not isinstance(source_questions, list):
            source_questions = []
        answer_questions = loaded.payload.get("answer_key", {}).get(
            "questions", []
        )
        if not isinstance(answer_questions, list):
            answer_questions = []
        confirmed_rubrics = {
            str(item.get("question_id") or "").strip(): item
            for item in source_questions
            if isinstance(item, dict)
            and str(item.get("question_id") or "").strip()
        }
        confirmed_answers = {
            str(item.get("question_id") or "").strip(): item
            for item in answer_questions
            if isinstance(item, dict)
            and str(item.get("question_id") or "").strip()
        }
        link_result = link_service.confirm_imported_questions_for_session(
            grading_session_id=session_id,
            source_questions=[
                item for item in source_questions if isinstance(item, dict)
            ],
            imported_bank_questions=candidates,
            sync_job_id=context.job_id,
            sync_config_revision=config_revision,
            preserve_existing_confirmed=mode == "tag_retry",
        )
        links_checked = "unresolved_question_ids" in link_result
        raw_rollback_changes = link_result.pop("_rollback_changes", [])
        link_rollback_changes = [
            dict(item)
            for item in raw_rollback_changes
            if isinstance(item, dict)
        ]

        legacy_fields = [
            key
            for key, (_, count_key) in _ADOPTION_FIELDS.items()
            if key not in previous_result and int(previous_result.get(count_key) or 0) > 0
        ]
        if legacy_fields:
            from question_bank.services.question_read_service import QuestionBankReadService, QuestionBankSnapshotError

            try:
                saved = QuestionBankReadService(question_bank_db_path, data_root=data_root).session_analysis_status(
                    session_id, include_question_ids=True,
                )
            except QuestionBankSnapshotError:
                LOGGER.warning("Could not verify saved analysis for sync retry job_id=%s", context.job_id)
            else:
                previous_result.update({key: saved[key] for key in legacy_fields})

        def save_adoption_progress(committed: dict[str, object]) -> None:
            nonlocal tagging_result
            tagging_result = committed
            progress = _result(
                session_id=session_id, mode=mode, import_result=import_result,
                tagging_result=committed, link_result=link_result,
            )
            if mode == "tag_retry":
                progress = _merge_tag_retry_result(
                    previous=previous_result, current=progress, retried_question_ids=question_ids,
                    links_checked=links_checked,
                )
            progress["question_count"] = max(expected_question_count, int(progress["question_count"]))
            context.store.record_question_bank_sync_progress(context.job_id, progress)

        if deferred_artifact is not None:
            context.report(0.68, "question_bank_analysis_adoption", "adopting")
            tagging_result = _adopt_deferred_analysis(
                artifact=deferred_artifact, session_id=session_id,
                question_bank_db_path=Path(question_bank_db_path), data_root=Path(data_root),
                link_service=link_service, ai_service_factory=ai_service_factory,
                taxonomy_governance=taxonomy_governance, confirmed_rubrics=confirmed_rubrics,
                confirmed_answers=confirmed_answers, cancel_check=context.raise_if_cancelled,
                target_question_ids=set(question_ids) if mode == "tag_retry" else None,
                on_committed=save_adoption_progress,
            )

        context.raise_if_cancelled()
        result = _result(
            session_id=session_id, mode=mode, import_result=import_result,
            tagging_result=tagging_result, link_result=link_result,
        )
        if mode == "tag_retry":
            result = _merge_tag_retry_result(
                previous=previous_result, current=result, retried_question_ids=question_ids,
                links_checked=links_checked,
            )
        result["question_count"] = max(expected_question_count, int(result["question_count"]))
        context.store.record_question_bank_sync_progress(context.job_id, result)
        with session_config_lock(upload_config_dir, session_id):

            # An owned sync can leave a frozen snapshot only while its source
            # and rubric are current. The database guard also covers the write.
            def freeze() -> None:
                from question_bank.solution_evidence.evidence_snapshot import freeze_session_evidence_snapshot

                context.raise_if_cancelled()
                try:
                    revision = current_config_revision(loaded.session, data_root=Path(data_root))
                except FileNotFoundError as exc:
                    raise StaleQuestionBankSyncError("grading configuration changed") from exc
                if revision != loaded.revision:
                    raise StaleQuestionBankSyncError("grading configuration changed")
                result["evidence_snapshot_frozen"] = False
                if result["linked_count"]:
                    snapshot = freeze_session_evidence_snapshot(
                        Path(question_bank_db_path), grading_session_id=session_id,
                        upload_config_dir=upload_config_dir, data_root=Path(data_root),
                        rubric_path=resolve_stored_file_path(loaded.session.get("rubric_path"), data_root=Path(data_root)),
                        answer_key=loaded.payload.get("answer_key"),
                    )
                    result["evidence_snapshot_frozen"] = snapshot is not None
                _sync_missing_steps(result, expected_question_count)
                if result["outcome"] == "complete" and result["missing_steps"]:
                    result["outcome"] = "partial" if result["imported_count"] else "failed"
                    result["retryable"] = True

            settled = _finish_sync(
                context=context, session_id=session_id, source_sha256=source_sha256,
                config_revision=config_revision, result=result,
                intake_required=required, publish_snapshot=freeze,
                expected_config_paths=expected_config_paths,
            )
            if not settled:
                claimed = False
                raise StaleQuestionBankSyncError("question-bank sync ownership changed")
        if result["outcome"] == "stale":
            raise StaleQuestionBankSyncError("sync inputs changed during finalization")
        link_rollback_changes = []
        if (
            deferred_artifact is not None and result["outcome"] == "complete"
            and not result.get("taxonomy_retry_question_ids")
        ):
            assert analysis_artifact_root is not None
            try:
                DeferredAnalysisArtifactStore(analysis_artifact_root).discard(deferred_artifact.artifact_id)
                result["analysis_artifact_consumed"] = True
            except Exception:
                LOGGER.exception("Could not remove consumed sync artifact for job_id=%s", context.job_id)
        context.report(1.0, "question_bank_sync", str(result["outcome"]))
        return result
    except Exception as exc:
        unresolved_after_rollback = []
        if link_rollback_changes:
            try:
                unresolved_after_rollback = link_service.rollback_imported_question_links(
                    grading_session_id=session_id, sync_job_id=context.job_id,
                    changes=link_rollback_changes,
                )
            except Exception:
                LOGGER.exception("Could not roll back sync links for job_id=%s", context.job_id)
        if not result:
            result = _result(
                session_id=session_id, mode=mode, import_result=import_result,
                tagging_result=tagging_result, link_result=link_result,
            )
            if mode == "tag_retry":
                result = _merge_tag_retry_result(
                    previous=previous_result, current=result,
                    retried_question_ids=_question_ids(payload.get("question_ids"), allow_empty=True),
                    links_checked=links_checked,
                )
        if unresolved_after_rollback:
            removed_refs = set(unresolved_after_rollback)
            result["linked_count"] = max(0, int(result["linked_count"]) - len(removed_refs))
            result["unresolved_question_ids"] = list(dict.fromkeys([
                *result["unresolved_question_ids"], *unresolved_after_rollback,
            ]))
        result["evidence_snapshot_frozen"] = False
        _sync_missing_steps(result, expected_question_count)
        if isinstance(exc, StaleQuestionBankSyncError):
            result.update(outcome="stale", reason=result.get("reason") or _stale_reason(exc), retryable=False)
        else:
            result["outcome"] = _incomplete_sync_outcome(result)
            result["retryable"] = not isinstance(exc, WordImageDecisionError)
            if isinstance(exc, JobCancellationRequested):
                result["reason"] = "cancelled"
            else:
                result["failure_code"] = _safe_sync_failure_code(exc)
                LOGGER.exception("Session question-bank sync failed for job_id=%s", context.job_id)
        if claimed and not settled and not _finish_sync(
            context=context, session_id=session_id, source_sha256=source_sha256,
            config_revision=config_revision, result=result, intake_required=required,
            expected_config_paths=expected_config_paths,
        ):
            result.update(outcome="stale", reason="sync_ownership_changed", retryable=False)
        if isinstance(exc, JobCancellationRequested) and result["outcome"] != "stale":
            raise JobCancellationRequested(str(exc), result=result) from exc
        if result["outcome"] == "failed":
            error = str(exc) if isinstance(exc, WordImageDecisionError) else str(result["failure_code"])
            context.store.finish(context.job_id, "failed", error=error, result=result)
        else:
            context.report(1.0, "question_bank_sync", str(result["outcome"]))
        return result


def _safe_sync_failure_code(exc: Exception) -> str:
    if isinstance(exc, WordImageDecisionError):
        return "word_image_decision_unresolved"
    if isinstance(exc, FileNotFoundError):
        return "local_source_file_missing"
    if isinstance(exc, PermissionError):
        return "local_storage_permission_denied"
    if isinstance(exc, ValueError):
        return "local_import_validation_failed"
    if isinstance(exc, OSError):
        return "local_storage_unavailable"
    return "local_import_failed"


def _load_current_inputs(
    grading_db: Any,
    *,
    session_id: int,
    source_sha256: str,
    config_revision: str,
    data_root: Path,
    require_configured: bool = True,
) -> tuple[LoadedEditorConfig, Path]:
    try:
        loaded = load_editor_config(grading_db, session_id)
    except KeyError as exc:
        raise StaleQuestionBankSyncError("grading session is unavailable") from exc
    if require_configured and not loaded.configured:
        raise ValueError("grading configuration is not ready")
    if loaded.configured and loaded.revision != config_revision:
        raise StaleQuestionBankSyncError("grading configuration changed")
    current_source_sha = str(
        loaded.session.get("source_paper_sha256") or ""
    ).strip().casefold()
    if current_source_sha != source_sha256:
        raise StaleQuestionBankSyncError("source paper binding changed")
    source_path = resolve_stored_file_path(
        loaded.session.get("source_paper_path"),
        data_root=data_root,
    )
    if (
        not source_path.is_file()
        or source_path.suffix.casefold() not in {".docx", ".pdf"}
    ):
        raise ValueError("archived source paper is unavailable")
    return loaded, source_path


def _imported_paper_id(import_result: dict[str, object]) -> int | None:
    paper_ids = import_result.get("imported_paper_ids")
    if not isinstance(paper_ids, list) or len(paper_ids) != 1:
        return None
    try:
        paper_id = int(paper_ids[0])
    except (TypeError, ValueError):
        return None
    return paper_id if paper_id > 0 else None


def _bank_questions(
    db_path: Path,
    question_ids: list[int],
    *,
    paper_id: int | None = None,
) -> list[dict[str, Any]]:
    if not question_ids:
        return []
    placeholders = ",".join("?" for _ in question_ids)
    if paper_id is None:
        with connect(db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT id, question_number, question_text, source_file
                FROM questions
                WHERE COALESCE(is_deleted, 0) = 0
                  AND id IN ({placeholders})
                ORDER BY id
                """,
                question_ids,
            ).fetchall()
        return [dict(row) for row in rows]
    with connect(db_path) as conn:
        # Reused questions carry this paper's own number in the occurrence
        # record, not the canonical row's number.
        rows = conn.execute(
            f"""
            SELECT q.id,
                   COALESCE(occ.question_number, q.question_number) AS question_number,
                   q.question_text, q.source_file
            FROM questions q
            LEFT JOIN paper_question_occurrences occ
              ON occ.question_id = q.id AND occ.paper_id = ?
            WHERE COALESCE(q.is_deleted, 0) = 0
              AND q.id IN ({placeholders})
            ORDER BY q.id
            """,
            [int(paper_id), *question_ids],
        ).fetchall()
    return [dict(row) for row in rows]


def _result(
    *,
    session_id: int,
    mode: str,
    import_result: dict[str, object],
    tagging_result: dict[str, object],
    link_result: dict[str, object],
) -> dict[str, object]:
    successful_ids = _question_ids(
        tagging_result.get("successful_question_ids"),
        allow_empty=True,
    )
    failed_ids = _question_ids(
        tagging_result.get("failed_question_ids"),
        allow_empty=True,
    )
    imported_ids = _question_ids(
        import_result.get("successful_question_ids"),
        allow_empty=True,
    )
    unresolved = list(dict.fromkeys([
        str(item)
        for item in [
            *link_result.get("unresolved_question_ids", []),
            *tagging_result.get("unresolved_question_ids", []),
        ]
        if str(item).strip()
    ]))
    import_complete = str(import_result.get("outcome") or "") == "complete"
    tagging_complete = str(tagging_result.get("outcome") or "") == "complete"
    unresolved_count = max(len(unresolved), int(link_result.get("unresolved") or 0))
    if import_complete and tagging_complete and unresolved_count == 0:
        outcome = "complete"
    elif successful_ids or (mode != "tag_retry" and imported_ids):
        outcome = "partial"
    else:
        outcome = "failed"
    review_count = max(0, int(tagging_result.get("review_count") or 0))
    proposal_ids = [
        str(item)
        for item in tagging_result.get("proposal_ids", [])
        if str(item).strip()
    ] if isinstance(tagging_result.get("proposal_ids"), list) else []
    taxonomy_review_ids = _question_ids(
        tagging_result.get("taxonomy_review_question_ids"),
        allow_empty=True,
    )
    taxonomy_retry_ids = _question_ids(
        tagging_result.get("taxonomy_retry_question_ids"),
        allow_empty=True,
    )
    taxonomy_review_source_refs = list(
        dict.fromkeys(
            str(item or "").strip()
            for item in tagging_result.get("taxonomy_review_source_refs", [])
            if str(item or "").strip()
        )
    )
    failed_count = max(
        len(failed_ids),
        int(import_result.get("failed_count") or 0),
        int(tagging_result.get("failed_count") or 0),
    )
    result: dict[str, object] = {
        "session_id": session_id,
        "outcome": outcome,
        "import_complete": import_complete,
        "imported_count": len(imported_ids),
        "question_count": max(
            len(imported_ids),
            int(tagging_result.get("requested_count") or 0),
            len(successful_ids) + len(failed_ids),
        ),
        "tagged_count": max(
            0,
            int(tagging_result.get("tagged_count") or 0),
        ),
        "complete_tagged_count": max(
            int(tagging_result.get("complete_tagged_count") or 0),
            len(successful_ids),
        ),
        "evidence_count": max(
            0,
            int(tagging_result.get("evidence_count") or 0),
        ),
        "criteria_count": max(
            0,
            int(tagging_result.get("criteria_count") or 0),
        ),
        **{key: tagging_result[key] for key in _ADOPTION_FIELDS if key in tagging_result},
        "criteria_failed_question_ids": _question_ids(
            tagging_result.get("criteria_failed_question_ids"),
            allow_empty=True,
        ),
        "linked_count": int(link_result.get("confirmed") or 0),
        "reused_count": max(
            int(tagging_result.get("reused_count") or 0),
            int(import_result.get("analysis_reused_count") or 0),
        ),
        "new_question_count": max(
            0,
            len(imported_ids)
            - int(import_result.get("exact_duplicate_count") or 0),
        ),
        "failed_count": failed_count,
        "successful_question_ids": successful_ids,
        "failed_question_ids": failed_ids,
        "failures": list(tagging_result.get('failures') or []),
        "unresolved_question_ids": unresolved,
        "review_count": review_count,
        "proposal_ids": proposal_ids,
        "taxonomy_review_count": len(taxonomy_review_ids),
        "taxonomy_review_question_ids": taxonomy_review_ids,
        "taxonomy_review_source_refs": taxonomy_review_source_refs,
        "taxonomy_retry_question_ids": taxonomy_retry_ids,
        "retryable": bool(
            taxonomy_retry_ids
            or (
                failed_count
                and (
                    import_result.get("retryable")
                    or tagging_result.get("retryable")
                )
            )
        ),
    }
    if import_result.get("restore_required") is True:
        result.update(
            failure_category="duplicate_in_trash",
            restore_required=True,
            restore_paper_id=import_result.get("restore_paper_id"),
        )
    return result


def _merge_tag_retry_result(
    *,
    previous: Mapping[str, Any],
    current: dict[str, object],
    retried_question_ids: list[int],
    links_checked: bool,
) -> dict[str, object]:
    """Report the whole paper after a retry, not only the retried subset."""

    if not previous:
        return current

    retried = set(retried_question_ids)
    previous_success = set(_question_ids(previous.get("successful_question_ids"), allow_empty=True))
    current_success = set(_question_ids(current.get("successful_question_ids"), allow_empty=True)) & retried
    current_failures = set(_question_ids(current.get("failed_question_ids"), allow_empty=True)) & retried
    evaluated_ids = current_success | current_failures
    successful_ids = sorted((previous_success - evaluated_ids) | current_success)
    previous_failures = set(_question_ids(previous.get("failed_question_ids"), allow_empty=True))
    failed_ids = sorted((previous_failures - evaluated_ids) | current_failures)
    question_count = max(
        int(previous.get("question_count") or 0),
        int(previous.get("imported_count") or 0),
        int(current.get("question_count") or 0),
        len(successful_ids) + len(failed_ids),
    )
    proposal_ids = list(dict.fromkeys([
        *(
            str(item).strip()
            for item in previous.get("proposal_ids", [])
            if str(item).strip()
        ),
        *(
            str(item).strip()
            for item in current.get("proposal_ids", [])
            if str(item).strip()
        ),
    ]))
    taxonomy_review_ids = sorted(
        (
            set(_question_ids(
                previous.get("taxonomy_review_question_ids"),
                allow_empty=True,
            ))
            - evaluated_ids
        )
        | set(_question_ids(
            current.get("taxonomy_review_question_ids"),
            allow_empty=True,
        ))
    )
    taxonomy_retry_ids = sorted(
        (
            set(_question_ids(
                previous.get("taxonomy_retry_question_ids"),
                allow_empty=True,
            ))
            - evaluated_ids
        )
        | set(_question_ids(
            current.get("taxonomy_retry_question_ids"),
            allow_empty=True,
        ))
    )
    criteria_failed_ids = sorted(
        (
            set(_question_ids(
                previous.get("criteria_failed_question_ids"),
                allow_empty=True,
            ))
            - evaluated_ids
        )
        | set(_question_ids(
            current.get("criteria_failed_question_ids"),
            allow_empty=True,
        ))
    )
    links = current if links_checked else previous
    unresolved = list(links.get("unresolved_question_ids") or [])
    failed_count = len(failed_ids)
    complete = (
        question_count > 0
        and len(successful_ids) == question_count
        and failed_count == 0
        and not unresolved
    )
    merged = {
        **current,
        "outcome": "complete" if complete else (
            "partial" if successful_ids else "failed"
        ),
        "imported_count": max(
            int(previous.get("imported_count") or 0),
            int(current.get("imported_count") or 0),
        ),
        "question_count": question_count,
        "complete_tagged_count": len(successful_ids),
        "criteria_failed_question_ids": criteria_failed_ids,
        "linked_count": int(links.get("linked_count") or 0),
        "failed_count": failed_count,
        "failures": [
            item for item in previous.get('failures', [])
            if isinstance(item, dict) and item.get('question_id') not in evaluated_ids
        ] + list(current.get('failures') or []),
        "successful_question_ids": successful_ids,
        "failed_question_ids": failed_ids,
        "unresolved_question_ids": unresolved,
        "review_count": len(proposal_ids),
        "proposal_ids": proposal_ids,
        "taxonomy_review_count": len(taxonomy_review_ids),
        "taxonomy_review_question_ids": taxonomy_review_ids,
        "taxonomy_retry_question_ids": taxonomy_retry_ids,
        "retryable": bool(failed_ids or taxonomy_retry_ids),
    }
    unverified_counts = []
    for ids_key, (_, count_key) in _ADOPTION_FIELDS.items():
        previous_count = int(previous.get(count_key) or 0)
        before = set(_question_ids(previous.get(ids_key), allow_empty=True))
        after = set(_question_ids(current.get(ids_key), allow_empty=True)) & retried
        if ids_key not in previous and previous_count:
            # The legacy aggregate may overlap the new writes by an unknown amount.
            merged.pop(ids_key, None)
            merged[count_key] = max(previous_count, len(after))
            unverified_counts.append(count_key)
        else:
            known_ids = before | after
            merged[ids_key] = sorted(known_ids)
            merged[count_key] = len(known_ids)
    merged["unverified_counts"] = unverified_counts
    return merged


def _sync_retry_source(context: JobContext) -> JobRecord | None:
    retry_of_job_id = context.payload.get("retry_of_job_id")
    if isinstance(retry_of_job_id, int) and retry_of_job_id > 0:
        previous = context.store.get_job(retry_of_job_id)
        if previous is not None and previous.job_type == context.job_type and all(
            previous.payload.get(key) == context.payload.get(key)
            for key in ("session_id", "source_paper_sha256", "config_revision")
        ):
            return previous
    return None


def _load_deferred_artifact(
    payload: dict[str, Any],
    *,
    analysis_artifact_root: Path | None,
    session_id: int,
    curriculum_volume_id: str,
) -> DeferredAnalysisArtifact | None:
    fields = {
        "artifact_id": str(payload.get("analysis_artifact_id") or "").strip(),
        "content_hash": str(payload.get("analysis_artifact_hash") or "").strip(),
        "source_id": str(payload.get("analysis_source_id") or "").strip(),
        "source_revision": str(
            payload.get("analysis_source_revision") or ""
        ).strip(),
    }
    if not any(fields.values()):
        return None
    if not all(fields.values()) or analysis_artifact_root is None:
        raise ValueError("deferred question analysis hand-off is incomplete")
    artifact = DeferredAnalysisArtifactStore(Path(analysis_artifact_root)).load(
        fields["artifact_id"],
        session_id=session_id,
        source_id=fields["source_id"],
        source_revision=fields["source_revision"],
        curriculum_volume_id=curriculum_volume_id,
        expected_content_hash=fields["content_hash"],
    )
    if artifact.bundle.status != "succeeded":
        raise ValueError("deferred question analysis is not complete")
    return artifact


def _adopt_deferred_analysis(
    *,
    artifact: DeferredAnalysisArtifact,
    session_id: int,
    question_bank_db_path: Path,
    data_root: Path,
    link_service: SourceQuestionLinkService,
    ai_service_factory: Callable[[], Any],
    taxonomy_governance: Any,
    confirmed_rubrics: dict[str, dict[str, Any]] | None = None,
    confirmed_answers: dict[str, dict[str, Any]] | None = None,
    cancel_check: Callable[[], None] | None = None,
    target_question_ids: set[int] | None = None,
    on_committed: Callable[[dict[str, object]], None] | None = None,
) -> dict[str, object]:
    links = {
        str(item.get("source_question_id") or "").strip(): item
        for item in link_service.list_links(session_id)
        if str(item.get("status") or "") == "confirmed"
    }
    return _adopt_deferred_analysis_with_links(
        artifact=artifact,
        session_id=session_id,
        question_bank_db_path=question_bank_db_path,
        data_root=data_root,
        links=links,
        ai_service_factory=ai_service_factory,
        taxonomy_governance=taxonomy_governance,
        confirmed_rubrics=confirmed_rubrics,
        confirmed_answers=confirmed_answers,
        cancel_check=cancel_check,
        target_question_ids=target_question_ids,
        on_committed=on_committed,
    )


def _adopt_deferred_analysis_with_links(
    *,
    artifact: DeferredAnalysisArtifact,
    session_id: int,
    question_bank_db_path: Path,
    data_root: Path,
    links: dict[str, dict[str, Any]],
    ai_service_factory: Callable[[], Any],
    taxonomy_governance: Any,
    confirmed_rubrics: dict[str, dict[str, Any]] | None = None,
    confirmed_answers: dict[str, dict[str, Any]] | None = None,
    cancel_check: Callable[[], None] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    saved_adoptions: Mapping[str, dict[str, Any]] | None = None,
    target_question_ids: set[int] | None = None,
    on_committed: Callable[[dict[str, object]], None] | None = None,
) -> dict[str, object]:
    if cancel_check is not None:
        cancel_check()
    linked_items = [
        (item, links.get(item.source_question_ref))
        for item in artifact.bundle.items
    ]
    if target_question_ids is not None:
        linked_items = [
            (item, link) for item, link in linked_items
            if isinstance(link, dict) and int(link["bank_question_id"]) in target_question_ids
        ]
    requested_count = len(linked_items) if target_question_ids is None else len(target_question_ids)
    bank_ids = [
        int(link["bank_question_id"])
        for _item, link in linked_items
        if isinstance(link, dict)
    ]
    if not bank_ids:
        return {
            "outcome": "failed",
            "requested_count": requested_count,
            "tagged_count": 0,
            "evidence_count": 0,
            "criteria_count": 0,
            "successful_question_ids": [],
            "failed_question_ids": sorted(target_question_ids or ()),
            "failed_count": requested_count,
            "review_count": 0,
            "proposal_ids": [],
            "taxonomy_review_count": 0,
            "taxonomy_review_question_ids": [],
            "taxonomy_review_source_refs": [],
            "taxonomy_retry_question_ids": [],
            "retryable": True,
        }
    missing_target_ids = sorted((target_question_ids or set()) - set(bank_ids))
    # A receipt covers one accepted A result at one confirmed bank question.
    # Changed items and unresolved writes still go through the normal writer.
    adopted = {}
    for item, link in linked_items:
        saved = (saved_adoptions or {}).get(item.source_question_ref)
        if (saved and link and saved["question_id"] == link["bank_question_id"]
                and saved["analysis_hash"] == item.to_checkpoint_dict()["content_hash"]):
            adopted[item.source_question_ref] = saved


    # Confirmed links come from the already-initialized import/source-link flow.
    cancellation: JobCancellationRequested | None = None
    with (
        batch_file_reads(data_root),
        source_content_hash_reuse(),
        taxonomy_governance.read_batch() if hasattr(taxonomy_governance, 'read_batch') else nullcontext(),
        read_model_write_batch(question_bank_db_path, data_root, require_ready=True),
        connect(question_bank_db_path, data_root=data_root, update_read_models=False) as connection,
    ):
        connection.execute("BEGIN IMMEDIATE")
        ai_service = ai_service_factory()
        loader = QuestionAnalysisInputLoader(
            db_path=question_bank_db_path,
            data_root=data_root,
            external_connection=connection,
        )
        pending = [(item, link) for item, link in linked_items if item.source_question_ref not in adopted]
        adoption_ids = sorted({
            int(link["bank_question_id"])
            for item, link in pending
            if isinstance(link, dict) and item.reused_from_question_id != int(link["bank_question_id"])
        })
        load_failures: dict[int, str] = {}
        provisional = loader.load(
            adoption_ids,
            curriculum_volume_id=artifact.curriculum_volume_id,
            load_failures=load_failures,
        ) if adoption_ids else ()
        # Keep the full allowed-id list and its receipt fingerprint. Materialize
        # definitions only for links already present in a classified saved result.
        # No-match decisions retain every definition for their original review key.
        knowledge_ids = {
            int(link['bank_question_id']): {
                *(candidate.fine_term_id for candidate in item.knowledge_candidates),
                str(item.question_type_labels['primary_type_id']),
                *item.question_type_labels['secondary_type_ids'],
            }
            for item, link in pending if isinstance(link, dict) and item.question_type_labels
            and item.question_type_labels.get('primary_type_id')
        }
        contracts = ai_service.taxonomy_contracts(
            {item.question_id: item.tagging_context for item in provisional},
            **({'knowledge_ids': knowledge_ids} if knowledge_ids else {}),
        ) if provisional else {}
        questions = {
            item.question_id: replace(
                item, taxonomy_contract=contracts.get(item.question_id, {})
            )
            for item in provisional
        }
        reused_ids = sorted({
            int(item.reused_from_question_id)
            for item, link in pending
            if isinstance(link, dict) and item.reused_from_question_id is not None
            and item.reused_from_question_id != int(link["bank_question_id"])
        })
        reused_fields: dict[int, dict[str, Any]] = {}
        for question_id in reused_ids:
            try:
                reused_fields[question_id] = stored_reusable_fields(
                    question_bank_db_path, question_id, connection=connection)
            except ValueError:
                LOGGER.warning("canonical fields unavailable for question %s", question_id)
        mapping_repository = CurrentFineTermResolver(CurrentKnowledgeResolver.from_connection(connection))
        baseline_result = {
            "status": "current_standard",
            "release_id": mapping_repository.release_id,
        }
        bank_write_service = QuestionBankWriteService(
            question_bank_db_path,
            data_root=data_root,
        )
        tag_writer = ExistingTagProjectionWriter(
            write_service=bank_write_service,
            tagging_service=ai_service,
            allow_classification_gaps=True,
            connection=connection,
        )
        writer = DeferredCombinedProjectionWriter(
            tag_writer=tag_writer,
            mapping_repository=mapping_repository,
            evidence_repository=SolutionEvidenceRepository(question_bank_db_path, data_root=data_root),
            taxonomy_governance=taxonomy_governance,
            criterion_module=TrainingCriterionModule(question_bank_db_path, data_root=data_root),
            connection=connection,
            question_type_writer=BankQuestionTypeSuggestionWriter(
                write_service=bank_write_service,
            ),
        )
        adoption_results: list[dict[str, Any]] = []
        missing_links = 0
        unresolved_source_refs: list[str] = []
        try:
            with bank_write_service.tag_analysis_batch(connection=connection, question_inputs=questions):
                for index, (item, raw_link) in enumerate(linked_items):
                    if cancel_check is not None:
                        cancel_check()
                    if on_progress is not None:
                        on_progress(index, len(linked_items))
                    if not isinstance(raw_link, dict):
                        missing_links += 1
                        unresolved_source_refs.append(item.source_question_ref)
                        continue
                    if item.source_question_ref in adopted:
                        adoption_results.append(dict(adopted[item.source_question_ref]))
                        continue
                    bank_question_id = int(raw_link["bank_question_id"])
                    # The canonical row already owns its products. An older import
                    # may instead have created a separate row for this paper-local
                    # source reference. Adopt the saved source result through the
                    # same confirmed-link seam as other parsed/normalized imports.
                    if item.reused_from_question_id == bank_question_id:
                        adoption_results.append(
                            {
                                "question_id": bank_question_id,
                                "source_question_ref": item.source_question_ref,
                                "tag_status": "reused",
                                "evidence_status": "reused",
                                "criteria_status": "reused",
                                "reused_from_question_id": bank_question_id,
                            }
                        )
                        continue
                    question = questions.get(bank_question_id)
                    if question is None:
                        reason_code = load_failures[bank_question_id]
                        adoption_results.append({
                            'question_id': bank_question_id,
                            'source_question_ref': item.source_question_ref,
                            'tag_status': 'failed',
                            'tag_error_category': 'validation',
                            'evidence_status': 'failed',
                            'evidence_error_category': 'validation',
                            'criteria_status': 'failed',
                            'criteria_error_category': 'validation',
                            'input_error_code': reason_code,
                            'message': _failure(bank_question_id, 'validation', reason_code=reason_code)['message'],
                        })
                        continue
                    if item.reused_from_question_id is not None:
                        # Older checkpoints omitted whole-question fields. Recover
                        # them from the canonical row through the same local writer.
                        fields = reused_fields.get(int(item.reused_from_question_id))
                        if fields is None:
                            missing_links += 1
                            unresolved_source_refs.append(item.source_question_ref)
                            continue
                        item = item.with_reused_fields(question, **fields)
                    adoption_results.append(
                        writer.adopt_linked(
                            item,
                            question=question,
                            link=ConfirmedQuestionAdoptionLink(
                                source_question_ref=item.source_question_ref,
                                bank_question_id=bank_question_id,
                                confirmed_by=f"question-bank-sync:{session_id}",
                            ),
                            confirmed_rubric=(confirmed_rubrics or {}).get(
                                item.source_question_ref
                            ),
                            confirmed_answer=(confirmed_answers or {}).get(
                                item.source_question_ref
                            ),
                        )
                    )
        except JobCancellationRequested as exc:
            # Finished fields stay available for a free local continuation.
            cancellation = exc
        if on_committed is not None:
            connection.commit()
            on_committed(_committed_adoption_summary(adoption_results, requested_count, unresolved_source_refs))
    # Draft checkpoints use paper-local question numbers. Only release their
    # original requests after adopting those exact items at confirmed bank IDs.
    from question_bank.training_criteria.repository import AnalysisResponseArchive
    archive = AnalysisResponseArchive(data_root)
    accepted = {row["source_question_ref"] for row in adoption_results
                if row["tag_status"] in {"succeeded", "reused"}
                and row["evidence_status"] in {"succeeded", "reused"}
                and row["criteria_status"] in {"succeeded", "not_requested", "reused"}
                and not row.get("taxonomy_retry_required")}
    items_by_ref = {item.source_question_ref: item for item in artifact.bundle.items}
    for request in artifact.bundle.requests:
        if request.status in {"succeeded", "partial"}:
            adopted_ids = [items_by_ref[ref].analysis_question_id for ref in request.source_question_refs
                           if ref in accepted]
            archive.release_applied(artifact.bundle.operation_id, request.request_id, adopted_ids)
    if cancellation is None and on_progress is not None:
        on_progress(len(linked_items), len(linked_items))
    # A successful write is not proof that all required analysis fields exist.
    # Reuse the bank's write-side completion rules after its projections commit.
    from backend.score_import.context import is_import_session_data_root
    evaluated = evaluate_intake_completion(
        allow_supplemental=is_import_session_data_root(data_root, session_id),
        question_bank_db_path=question_bank_db_path,
        data_root=data_root,
        adoption_results=adoption_results,
        requested_count=requested_count,
        unresolved_link_count=missing_links,
    )
    successful_ids = evaluated['successful_question_ids']
    failed_ids = evaluated['failed_question_ids']
    committed = _committed_adoption_summary(adoption_results, requested_count, unresolved_source_refs)
    criteria_failed_ids = [
        int(item["question_id"])
        for item in adoption_results
        if item.get("criteria_status") == "failed"
    ]
    taxonomy_audit = tag_writer.audit_summary(
        artifact.bundle.operation_id,
        [int(item["question_id"]) for item in adoption_results],
    )
    observed_proposals = [
        dict(item)
        for item in taxonomy_audit.get("proposals", [])
        if isinstance(item, dict)
    ]
    proposal_ids = list(
        dict.fromkeys(
            str(item.get("proposal_id") or item.get("id") or "").strip()
            for item in observed_proposals
            if str(item.get("proposal_id") or item.get("id") or "").strip()
        )
    )
    proposal_ids = list(
        dict.fromkeys(
            [
                *proposal_ids,
                *(
                    str(proposal_id or "").strip()
                    for item in adoption_results
                    for proposal_id in item.get("taxonomy_proposal_ids", [])
                    if str(proposal_id or "").strip()
                ),
            ]
        )
    )
    evidence_taxonomy_review_ids = [
        int(item["question_id"])
        for item in adoption_results
        if item.get("taxonomy_review_required") is True
    ]
    taxonomy_retry_ids = [
        int(item["question_id"])
        for item in adoption_results
        if item.get("taxonomy_retry_required") is True
    ]
    tag_taxonomy_review_ids = [
        int(item["question_id"])
        for item in adoption_results
        if item.get("tag_status") == "needs_taxonomy_review"
    ]
    taxonomy_review_ids = list(
        dict.fromkeys(
            [
                *(
                    int(question_id)
                    for question_id in taxonomy_audit.get(
                        "proposal_question_ids", []
                    )
                ),
                *tag_taxonomy_review_ids,
                *evidence_taxonomy_review_ids,
            ]
        )
    )
    taxonomy_review_id_set = set(taxonomy_review_ids)
    taxonomy_review_source_refs = list(
        dict.fromkeys(
            str(item.get("source_question_ref") or "").strip()
            for item in adoption_results
            if int(item["question_id"]) in taxonomy_review_id_set
            and str(item.get("source_question_ref") or "").strip()
        )
    )
    reused_ids = [
        int(item["question_id"])
        for item in adoption_results
        if item.get("tag_status") == "reused"
    ]
    failed_count = evaluated['failed_count'] + len(missing_target_ids)
    outcome = evaluated['outcome']
    tagging_result = {
        **committed,
        "outcome": outcome,
        "reused_count": len(reused_ids),
        "reused_question_ids": reused_ids,
        "complete_tagged_count": len(successful_ids),
        "criteria_failed_question_ids": criteria_failed_ids,
        "successful_question_ids": successful_ids,
        "failed_question_ids": sorted(set(failed_ids) | set(missing_target_ids)),
        "failed_count": failed_count,
        "review_count": len(proposal_ids),
        "proposal_ids": proposal_ids,
        "taxonomy_review_count": len(taxonomy_review_ids),
        "taxonomy_review_question_ids": taxonomy_review_ids,
        "taxonomy_review_source_refs": taxonomy_review_source_refs,
        "taxonomy_retry_question_ids": taxonomy_retry_ids,
        "retryable": failed_count > 0 or bool(taxonomy_retry_ids),
        "mapping_baseline": baseline_result,
        "adoption_results": adoption_results,
        "failures": [
            _failure(int(item['question_id']), 'validation', reason_code=str(item['input_error_code']))
            for item in adoption_results if item.get('input_error_code')
        ] + evaluated['completeness_failures'],
    }
    if on_committed is not None:
        on_committed(tagging_result)
    if cancellation is not None:
        raise cancellation
    return tagging_result


def _committed_adoption_summary(
    adoption_results: Sequence[Mapping[str, Any]],
    requested_count: int,
    unresolved_source_refs: Sequence[str],
) -> dict[str, object]:
    result = {
        "outcome": "partial",
        "requested_count": requested_count,
        "unresolved_question_ids": list(unresolved_source_refs),
        "retryable": True,
    }
    for ids_key, (status_key, count_key) in _ADOPTION_FIELDS.items():
        question_ids = sorted({
            int(item["question_id"]) for item in adoption_results if item.get(status_key) in {"succeeded", "reused"}
        })
        result[ids_key] = question_ids
        result[count_key] = len(question_ids)
    return result


def evaluate_intake_completion(
    *,
    question_bank_db_path: Path,
    data_root: Path,
    adoption_results: list[dict[str, Any]],
    requested_count: int,
    unresolved_link_count: int = 0,
    taxonomy_retry_ids: Sequence[int] = (),
    allow_supplemental: bool = False,
) -> dict[str, Any]:
    """Mark per-item intake completion and derive the intake outcome.

    Mutates each adoption item with ``intake_complete`` plus, for saved
    questions that still miss required fields, ``missing_required_fields``
    and ``completeness_error``. Can be re-run on the same result after a
    link step wrote additional fields.
    """
    from question_bank.services.repair_preview import repair_preview
    from question_bank.services.question_read_service import QuestionBankReadService
    saved_ids = sorted({int(item['question_id']) for item in adoption_results
        if item.get('tag_status') in {'succeeded', 'needs_taxonomy_review', 'reused'}
        and item.get('evidence_status') in {'succeeded', 'needs_taxonomy_review', 'reused'}
        and item.get('criteria_status') in {'succeeded', 'not_requested', 'reused'}})
    completion = repair_preview(
        QuestionBankReadService(question_bank_db_path, data_root=data_root), 'all', saved_ids,
    ) if saved_ids else {'items': [], 'completion_by_question': {}}
    gaps = {int(item['id']): item for item in completion['items']}
    for item in adoption_results:
        qid = int(item['question_id'])
        state = completion['completion_by_question'].get(qid, {})
        item['intake_complete'] = state.get('workflow') in {'complete', 'awaiting_classification'}
        gap = gaps.get(qid, {})
        item.pop('supplemental_fields', None)
        if allow_supplemental and gap.get('supplemental_fields') and qid in saved_ids:
            item['supplemental_fields'] = gap['supplemental_fields']
            item['intake_complete'] = True
        if qid in saved_ids and not item['intake_complete']:
            item['missing_required_fields'] = [field for field in gap.get('missing', [])
                if not (gap.get('no_match') or {}).get(field)]
            item['completeness_error'] = gap.get('attention_reason') or gap.get('blocked_reason') or '必出资料未完整保存'
        else:
            item.pop('missing_required_fields', None)
            item.pop('completeness_error', None)
    successful_ids = [
        int(item["question_id"])
        for item in adoption_results
        if item.get("tag_status")
        in {"succeeded", "needs_taxonomy_review", "reused"}
        and item.get("evidence_status")
        in {"succeeded", "needs_taxonomy_review", "reused"}
        and item.get("criteria_status")
        in {"succeeded", "not_requested", "reused"}
        and item.get('intake_complete') is True
    ]
    failed_ids = [
        int(item["question_id"])
        for item in adoption_results
        if item.get("tag_status")
        not in {"succeeded", "needs_taxonomy_review", "reused"}
        or item.get("evidence_status")
        not in {"succeeded", "needs_taxonomy_review", "reused"}
        or item.get("criteria_status")
        not in {"succeeded", "not_requested", "reused"}
        or item.get('intake_complete') is not True
    ]
    tagged_count = sum(
        item.get("tag_status") in {"succeeded", "reused"} for item in adoption_results
    )
    evidence_count = sum(
        item.get("evidence_status") in {"succeeded", "reused"} for item in adoption_results
    )
    failed_count = len(failed_ids) + unresolved_link_count
    if failed_count == 0 and len(successful_ids) == requested_count:
        outcome = "complete"
    elif successful_ids or tagged_count or evidence_count:
        outcome = "partial"
    else:
        outcome = "failed"
    return {
        "completion": completion,
        "successful_question_ids": successful_ids,
        "failed_question_ids": failed_ids,
        "failed_count": failed_count,
        "outcome": outcome,
        "retryable": failed_count > 0 or bool(taxonomy_retry_ids),
        "completeness_failures": [
            dict(question_id=int(item['question_id']),
                source_question_ref=item['source_question_ref'], category='validation',
                reason_code='required_analysis_incomplete', message=item['completeness_error'],
                missing_required_fields=item['missing_required_fields'])
            for item in adoption_results if item.get('completeness_error')],
    }


def run_deferred_question_bank_intake(
    *,
    context: JobContext,
    session_id: int,
    artifact: DeferredAnalysisArtifact,
    source_filename: str,
    source_content: bytes,
    question_bank_db_path: Path,
    data_root: Path,
    ai_service_factory: Callable[[], Any],
    taxonomy_governance: Any,
    asset_overrides: list[dict[str, Any]] | None = None,
    type_overrides: Mapping[str, str] | None = None,
    confirmed_duplicates: Mapping[str, int | None] | None = None,
    source_record: ConfigSourceRecord | None = None,
    intake_receipt: dict[str, Any] | None = None,
    question_import_runner: QuestionImportRunner = run_question_import_job,
) -> dict[str, object]:
    """Import and adopt completed analysis before score publication, without grading links.

    Teacher-confirmed asset placements and question types follow the import,
    matching the regular sync path.
    """

    if not artifact.bundle.source_fingerprints:
        raise ValueError("deferred question analysis has no source questions")
    clean_filename = Path(str(source_filename or "")).name
    if Path(clean_filename).suffix.casefold() not in {".docx", ".pdf"}:
        raise ValueError("question-bank intake source type is unsupported")
    content = bytes(source_content)
    if not content:
        raise ValueError("question-bank intake source is empty")
    volume = curriculum_volume(volume_id=artifact.curriculum_volume_id)
    if volume is None:
        raise ValueError("question-bank intake requires a valid curriculum volume")
    validated_asset_overrides = _asset_overrides(asset_overrides)
    clean_type_overrides = {
        str(number).strip(): str(question_type).strip()
        for number, question_type in dict(type_overrides or {}).items()
        if str(number).strip() and str(question_type).strip()
    }
    clean_confirmed_duplicates = {
        str(number).strip(): int(bank_id) if bank_id is not None else None
        for number, bank_id in dict(confirmed_duplicates or {}).items()
        if str(number).strip() and (bank_id is None or (str(bank_id).strip().isdigit() and int(bank_id) > 0))
    }
    # Analysis already bound reused results to a canonical bank question.
    # Carry that identity through import, whose parsed text can differ from
    # the analysis source after Word/PDF normalization.
    for item in artifact.bundle.items:
        number = _normalize_question_number(item.source_question_ref)
        if item.reused_from_question_id is None:
            if item.resolved_question_type:
                clean_type_overrides[number] = item.resolved_question_type
            continue
        bank_id = int(item.reused_from_question_id)
        if number in clean_confirmed_duplicates and clean_confirmed_duplicates[number] != bank_id:
            raise ValueError("已保存的复用题目与同题确认不一致，请先核对题目。")
        clean_confirmed_duplicates[number] = bank_id

    receipt = intake_receipt if intake_receipt is not None else {}
    import_result = receipt.get("import")
    if import_result:
        paper_id = _imported_paper_id(import_result)
        with connect(question_bank_db_path) as conn:
            paper_exists = conn.execute("SELECT 1 FROM papers WHERE id=? AND import_status!='deleted'", (paper_id,)).fetchone()
        if not paper_exists:
            import_result = None
            receipt.clear()
    if not import_result:
        source_answers, validated_asset_overrides = _bank_import_material(
            source_record, validated_asset_overrides, Path(clean_filename).suffix)
        write_service = QuestionBankWriteService(
            Path(question_bank_db_path),
            data_root=Path(data_root),
        )
        upload = write_service.stage_upload(filename=clean_filename, content=content)
        request = write_service.create_import_request(upload_id=upload.upload_id)
        import_context = _ChildJobContext(
            parent=context,
            payload={
                "request_id": request.request_id,
                "paper_defaults": {
                    "year": str(datetime.now().astimezone().year),
                    "exam_type": "阶段练习",
                    "grade": str(volume["grade"]),
                    "semester": str(volume["semester"]),
                    "textbook_version": str(volume["textbook_version"]),
                },
                "asset_overrides": validated_asset_overrides,
                "type_overrides": clean_type_overrides,
                "confirmed_duplicates": clean_confirmed_duplicates,
            },
            progress_start=0.91,
            progress_end=0.95,
            stage="question_bank_intake",
        )
        import_result = question_import_runner(
            context=import_context,
            question_bank_db_path=Path(question_bank_db_path),
            data_root=Path(data_root),
            write_service=write_service,
            source_answers=source_answers,
        )
        if import_result.get("outcome") == "complete" and _imported_paper_id(import_result):
            receipt["import"] = {key: import_result[key] for key in (
                "outcome", "imported_paper_ids", "successful_question_ids", "exact_duplicate_count", "analysis_reused_count",
            ) if key in import_result}
    context.raise_if_cancelled()
    question_ids = _question_ids(
        import_result.get("successful_question_ids"),
        allow_empty=True,
    )
    candidates = _bank_questions(
        Path(question_bank_db_path),
        question_ids,
        paper_id=_imported_paper_id(import_result),
    )
    matcher = SourceQuestionLinkService(Path(question_bank_db_path))
    match_result = matcher.match_imported_questions(
        source_questions=[
            {"question_id": item.source_question_ref}
            for item in artifact.bundle.items
        ],
        imported_bank_questions=candidates,
    )
    raw_matches = match_result.get("matches")
    matches = {
        str(source_ref): {"bank_question_id": int(bank_question_id)}
        for source_ref, bank_question_id in (
            raw_matches.items() if isinstance(raw_matches, dict) else []
        )
    }
    if matches:
        context.report(0.95, "question_bank_analysis_adoption", "正在准备保存标签与判定资料。")
    elif not candidates:
        context.report(0.95, "question_bank_intake", "本次试卷题目未能写入题库。")

    def report_adoption(completed: int, total: int) -> None:
        context.report(
            0.95 + 0.02 * completed / max(1, total),
            "question_bank_analysis_adoption",
            f"正在保存标签与判定资料：已处理 {completed}/{total} 题。",
        )

    tagging_result = _adopt_deferred_analysis_with_links(
        artifact=artifact,
        session_id=session_id,
        question_bank_db_path=Path(question_bank_db_path),
        data_root=Path(data_root),
        links=matches,
        ai_service_factory=ai_service_factory,
        taxonomy_governance=taxonomy_governance,
        cancel_check=context.raise_if_cancelled,
        on_progress=report_adoption if matches else None,
        saved_adoptions=receipt.get("adopted"),
    )
    items_by_ref = {item.source_question_ref: item for item in artifact.bundle.items}
    receipt["adopted"] = {
        row["source_question_ref"]: {**row, "analysis_hash": items_by_ref[row["source_question_ref"]].to_checkpoint_dict()["content_hash"]}
        for row in tagging_result.get("adoption_results", ())
        if row.get("tag_status") in {"succeeded", "reused", "needs_taxonomy_review"}
        and row.get("evidence_status") in {"succeeded", "reused", "needs_taxonomy_review"}
        and row.get("criteria_status") in {"succeeded", "reused", "not_requested"}
    }
    result = _result(
        session_id=session_id,
        mode="sync",
        import_result=import_result,
        tagging_result=tagging_result,
        link_result=match_result,
    )
    result["linked_count"] = 0
    result["provisional_match_count"] = int(match_result.get("confirmed") or 0)
    result["config_link_pending"] = True
    # The exam intake selects B targets and rechecks completeness from these.
    result["adoption_results"] = list(tagging_result.get("adoption_results") or [])
    result["requested_count"] = int(tagging_result.get("requested_count") or 0)
    result["imported_question_ids"] = _question_ids(
        import_result.get("successful_question_ids"),
        allow_empty=True,
    )
    analysis_incomplete_count = max(
        0,
        len(artifact.bundle.source_fingerprints) - len(artifact.bundle.items),
    )
    result["analysis_incomplete_count"] = analysis_incomplete_count
    if analysis_incomplete_count:
        result["failed_count"] = max(
            int(result.get("failed_count") or 0),
            analysis_incomplete_count,
        )
        result["outcome"] = (
            "partial"
            if int(result.get("imported_count") or 0) > 0
            else "failed"
        )
    return result


def _sync_missing_steps(result: dict[str, object], expected_count: int) -> None:
    count = max(expected_count, int(result.get("question_count") or 0))
    missing_fields = {
        field for row in result.get("failures") or [] if isinstance(row, Mapping)
        for field in row.get("missing_required_fields") or []
    }
    missing = []
    if count == 0 or not result.get("imported_count") or not result.get("import_complete"):
        missing.append("questions")
    for key, step in (("tagged_count", "tags"), ("evidence_count", "evidence"), ("criteria_count", "criteria")):
        field_gap = step in missing_fields or step == "tags" and bool(missing_fields & {"difficulty", "types", "attributes"})
        saved_count = max(int(result.get(key) or 0), int(result.get("complete_tagged_count") or 0))
        if field_gap or (key not in (result.get("unverified_counts") or []) and saved_count < count):
            missing.append(step)
    linked = int(result.get("linked_count") or 0)
    if not linked or linked < (expected_count or count) or result.get("unresolved_question_ids"):
        missing.append("links")
    missing.extend(field for field in ("knowledge_points", "skills") if field in missing_fields)
    if not result.get("evidence_snapshot_frozen"):
        missing.append("snapshot")
    result["missing_steps"] = missing


def interrupted_sync_result(progress: Mapping[str, object]) -> dict[str, object]:
    result = {
        **progress,
        "outcome": _incomplete_sync_outcome(progress),
        "linked_count": 0,
        "evidence_snapshot_frozen": False,
        "reason": "process_restart",
        "retryable": True,
    }
    _sync_missing_steps(result, int(result.get("question_count") or 0))
    return result


def _incomplete_sync_outcome(result: Mapping[str, object]) -> str:
    saved = ("imported_count", "tagged_count", "evidence_count", "criteria_count")
    return "partial" if any(result.get(key) for key in saved) else "failed"


def _finish_sync(
    *,
    context: JobContext,
    session_id: int,
    source_sha256: str,
    config_revision: str,
    result: dict[str, object],
    intake_required: bool,
    expected_config_paths: tuple[str, str],
    publish_snapshot: Callable[[], None] | None = None,
) -> bool:
    def terminal_fields(changed: str | None) -> tuple[str, dict[str, object], str | None]:
        if changed is not None:
            result.update(outcome="stale", reason=changed, retryable=False)
        elif publish_snapshot is not None:
            publish_snapshot()
        if result["outcome"] == "stale" and publish_snapshot is not None:
            result["linked_count"] = 0
            result["evidence_snapshot_frozen"] = False
            _sync_missing_steps(result, int(result.get("question_count") or 0))
        outcome = str(result["outcome"])
        state = {"complete": "ready", "partial": "partial", "failed": "failed", "stale": "not_started"}[outcome]
        details = {
            key: result[key] for key in (
                "outcome", "question_count", "imported_count", "new_question_count", "reused_count",
                "tagged_count", "evidence_count", "criteria_count", "linked_count", "failed_count",
                "review_count", "unresolved_question_ids", "evidence_snapshot_frozen", "missing_steps",
                "retryable", "reason", "failure_code",
            ) if key in result
        }
        details[INTAKE_REQUIRED_KEY] = intake_required
        error = "本次考试同步题库未完成。" if outcome == "failed" else None
        return state, details, error

    return context.store.transition_question_bank_sync_state_if_owned(
        session_id=session_id, job_id=context.job_id, source_paper_sha256=source_sha256,
        config_revision=config_revision, expected_config_paths=expected_config_paths,
        finish=terminal_fields,
    )


def _stale_reason(exc: StaleQuestionBankSyncError) -> str:
    return {
        "grading configuration changed": "grading_configuration_changed",
        "source paper binding changed": "source_binding_changed",
        "archived source paper changed": "archived_source_changed",
        "source paper changed before question-bank import": "source_content_changed",
        "question-bank sync ownership changed": "sync_ownership_changed",
    }.get(str(exc), "sync_inputs_changed")


def _question_ids(value: object, *, allow_empty: bool = False) -> list[int]:
    if not isinstance(value, list):
        if allow_empty and value is None:
            return []
        raise ValueError("question_ids must be a list")
    result: list[int] = []
    seen: set[int] = set()
    for item in value:
        question_id = _positive_int(item, "question_id")
        if question_id not in seen:
            result.append(question_id)
            seen.add(question_id)
    if not result and not allow_empty:
        raise ValueError("question_ids must not be empty")
    return result


def _positive_int(value: object, field: str) -> int:
    try:
        clean = int(value or 0)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a positive integer") from exc
    if clean <= 0:
        raise ValueError(f"{field} must be a positive integer")
    return clean


def _sha256(value: object, field: str) -> str:
    clean = str(value or "").strip().casefold()
    if len(clean) != 64 or any(char not in "0123456789abcdef" for char in clean):
        raise ValueError(f"{field} must be sha256")
    return clean


def _rubric_type_overrides(loaded: LoadedEditorConfig) -> dict[str, str]:
    """Map rubric (LLM) question types onto normalized bank question numbers."""
    payload = loaded.payload if isinstance(loaded.payload, dict) else {}
    rubric = payload.get("rubric")
    questions = rubric.get("questions") if isinstance(rubric, dict) else None
    overrides: dict[str, str] = {}
    if not isinstance(questions, list):
        return overrides
    for item in questions:
        if not isinstance(item, dict):
            continue
        number = _normalize_question_number(_source_question_id(item))
        question_type = question_type_from_rubric(item.get("question_type"), include_subtype=True)
        if number and question_type:
            overrides[number] = question_type
    return overrides


def _bank_import_material(record, overrides, source_suffix):
    if record is not None:
        if overrides and (record.suffix == ".docx" or str(record.answer_safe_filename or "").lower().endswith(".docx")):
            return record.bank_source_material(asset_overrides=overrides), []
        return record.bank_source_material(), overrides
    if overrides and (source_suffix.lower() == ".docx" or any(o.get("candidate_id") for o in overrides)):
        raise WordImageDecisionError("图片决定缺少可核对的来源快照，请在来源中确认具体图片后重新入库。")
    return {}, overrides


def _asset_overrides(value: object) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("asset overrides must be a list")
    overrides: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("asset override must be an object")
        digest = _sha256(item.get("sha256"), "asset override sha256")
        action = str(item.get("action") or "").strip()
        question_number = item.get("question_number")
        asset_kind = item.get("asset_kind")
        if action == "bind":
            if (
                not isinstance(question_number, str)
                or not question_number.strip().isdigit()
                or asset_kind not in {"question", "answer"}
            ):
                raise ValueError("asset override binding target is invalid")
            overrides.append(
                {
                    "sha256": digest,
                    "action": "bind",
                    "question_number": question_number.strip(),
                    "asset_kind": str(asset_kind),
                }
            )
        elif action == "ignore":
            if question_number is not None or asset_kind is not None:
                raise ValueError("ignored asset override cannot have a target")
            overrides.append(
                {
                    "sha256": digest,
                    "action": "ignore",
                    "question_number": None,
                    "asset_kind": None,
                }
            )
        else:
            raise ValueError("asset override action is invalid")
        if any(key in item for key in ("candidate_id", "source_id", "source_revision")):
            cid, source = str(item.get("candidate_id", "")), str(item.get("source_id", ""))
            if not re.fullmatch(r"[AP][1-9]\d*", cid) or not re.fullmatch(r"[0-9a-f]{32}", source):
                raise ValueError("图片决定缺少有效的来源或图片编号。")
            overrides[-1].update(candidate_id=cid, source_id=source,
                                 source_revision=_sha256(item.get("source_revision"), "source revision"))
    return overrides


def _source_filename(
    value: object,
    *,
    source_path: Path,
    source_sha256: str,
) -> str:
    candidate = str(value or "").strip()
    candidate_path = Path(candidate)
    if (
        candidate
        and candidate_path.name == candidate
        and candidate_path.suffix.casefold() == source_path.suffix.casefold()
        and candidate_path.suffix.casefold() in {".docx", ".pdf"}
    ):
        return candidate

    stem = source_path.stem
    for digest_suffix in (source_sha256, source_sha256[:12]):
        marker = f"_{digest_suffix}"
        if stem.casefold().endswith(marker.casefold()):
            stem = stem[: -len(marker)]
            break
    return f"{stem or 'source-paper'}{source_path.suffix.casefold()}"
