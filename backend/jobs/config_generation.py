from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
import logging
import re
import uuid
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from backend.config_generation.compat import allocate_grading_config_scores
from backend.config_generation.local_facts import fill_missing_stem_summaries
from backend.config_generation.normalization import (
    normalize_new_generated_config_payload,
)
from backend.config_generation.orchestration import (
    SOURCE_OR_MODEL_SCORE_ALLOCATION,
    failed_grading_config_batches,
    failed_grading_config_question_ids,
)
from backend.config_generation.quality import (
    blocking_quality_question_ids,
    collect_generated_config_quality_issues,
    refresh_generated_config_quality_warnings,
)
from backend.config_generation.reference_context import build_reference_context, exam_marking_context
from backend.config_generation.status_projection import project_question_states, resolved_config_question_type
from backend.config_generation.targeted import (
    merge_targeted_failure_draft,
    merge_targeted_regeneration,
)
from backend.config_workspace.deferred_analysis import (
    DeferredAnalysisArtifact,
    DeferredAnalysisArtifactStore,
)
from backend.config_workspace.locks import session_config_lock
from backend.config_workspace.publish import (
    PublishedConfig,
    config_revision,
    load_editor_config,
    publish_generated_config,
    refresh_mapping_after_config_save,
    refresh_template_mapping_from_session,
    remove_published_config,
)
from backend.config_workspace.secure_fs import (
    SecureFilesystemError,
    SecureRootFilesystem,
)
from backend.config_workspace.sources import (
    AmbiguousAssetDecision,
    ConfigSourceError,
    ConfigSourceParseError,
    ConfigSourceRecord,
    ConfigSourceService,
    QuestionDecision,
)
from backend.exam_intake import (
    INTAKE_REQUIRED_KEY,
    classify_intake_result,
    persist_intake_required,
    persist_intake_result,
)
from backend.repositories.access import GradingRepositoryAccess
from path_manager import resolve_stored_file_path
from question_bank.database.schema import connect
from question_bank.parsers.type_detector import question_type_from_rubric
from question_bank.services.duplicate_analysis_copy_service import (
    analysis_source_exact_key,
    ensure_content_index,
    reusable_analysis,
    source_answers_conflict,
    uncertain_image_candidates,
)
from question_bank.services.question_identity import (
    SameQuestionIndex,
    reusable_same_question_analysis,
)
from question_bank.services.source_paper_archive_service import (
    ArchivedSourcePaper,
    archive_source_bytes,
    source_archive_sha_lock,
)
from question_bank.services.source_question_link_service import (
    SourceQuestionLinkService,
    _normalize_question_number,
)
from question_bank.solution_evidence.evidence_snapshot import (
    annotate_rubric_payload,
    build_session_snapshot,
    load_snapshot,
    snapshot_path,
    stage_snapshot_publication,
    validate_rubric_evidence_coverage,
)
from question_bank.taxonomy.curriculum_catalog import curriculum_volume
from question_bank.training_criteria import (
    ConfigQuestionAnalysisSource,
    DeferredAnalysisFailure,
    DeferredCombinedAnalysisBundle,
    DeferredCombinedAnalysisItem,
    DeferredCombinedQuestionAnalysisModule,
    OpenAICombinedAnalysisGateway,
    QuestionAnalysisImage,
    question_analysis_input_from_config_source,
    reused_analysis_item,
)

from .manager import JobCancellationRequested, JobContext
from .question_bank_sync import (
    evaluate_intake_completion,
    run_deferred_question_bank_intake,
)

if TYPE_CHECKING:
    from .store import JobRecord, JobStore


_INPUT_ID = re.compile(r"^[0-9a-f]{32}$")
MAX_CONFIG_GENERATION_INPUT_BYTES = 96 * 1024 * 1024
LOGGER = logging.getLogger(__name__)


def _input_path(upload_config_dir: Path, input_id: str) -> Path:
    clean_id = str(input_id or "").strip().casefold()
    if not _INPUT_ID.fullmatch(clean_id):
        raise ValueError("invalid config generation input id")
    return Path(upload_config_dir) / f"config_generation_input_{clean_id}.json"


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    if len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) > MAX_CONFIG_GENERATION_INPUT_BYTES:
        raise ValueError("config generation input exceeds size limit")
    filesystem = SecureRootFilesystem(path.parent)
    filesystem.write_json_atomic(path, payload)


def can_resume_saved_intake(result: Mapping[str, Any]) -> bool:
    return (
        (result.get("outcome") == "partial"
         or (result.get("outcome") == "failed" and result.get("exam_intake_retryable") is True))
        and result.get("exam_intake_complete") is False
        and int(result.get("total_questions") or 0) > 0
        and result.get("generated_questions") == result.get("total_questions")
        and not result.get("failed_batches")
        and not result.get("uncertain_question_ids")
    )


def can_resume_exam_classification(result: Mapping[str, Any]) -> bool:
    return (result.get("classification_deferred") is True
            and bool(result.get("classification_pending_source_refs") or result.get("exam_intake_failed_source_refs"))
            and (result.get("config_saved") is True or result.get("scoring_draft_available") is True))


def stage_config_source_generation_input(
    upload_config_dir: Path,
    *,
    session_id: int,
    expected_rubric_path: str,
    expected_answer_key_path: str,
    generation_mode: str,
    source_id: str,
    source_revision: str,
    decisions: list[dict[str, Any]],
    expected_question_count: int | None = None,
    use_printed_scores: bool = False,
    score_allocation_request_limit: int = 0,
    example_review_request_limit: int = 0,
    asset_decisions: list[dict[str, Any]] | None = None,
    sync_to_question_bank: bool = False,
    curriculum_volume_id: str | None = None,
    existing_payload: dict[str, Any] | None = None,
    regenerate_question_ids: list[str] | None = None,
    expected_revision: str | None = None,
) -> str:
    input_id = uuid.uuid4().hex
    analysis_artifact_id = (
        DeferredAnalysisArtifactStore.new_artifact_id()
        if sync_to_question_bank
        else ""
    )
    payload: dict[str, Any] = {
            "session_id": int(session_id),
            "expected_rubric_path": str(expected_rubric_path),
            "expected_answer_key_path": str(expected_answer_key_path),
            "generation_mode": str(generation_mode),
            "source_id": str(source_id),
            "source_revision": str(source_revision),
            "decisions": list(decisions),
            "expected_question_count": expected_question_count,
            "use_printed_scores": use_printed_scores,
            "score_allocation_request_limit": score_allocation_request_limit,
            "example_review_request_limit": example_review_request_limit,
            "asset_decisions": list(asset_decisions or []),
            "sync_to_question_bank": bool(sync_to_question_bank),
            "curriculum_volume_id": str(curriculum_volume_id or "").strip(),
            "analysis_artifact_id": analysis_artifact_id,
        }
    if regenerate_question_ids is not None:
        if existing_payload is None or expected_revision is None:
            raise ValueError(
                "targeted regeneration input requires the current configuration"
            )
        payload.update(
            {
                "existing_payload": existing_payload,
                "regenerate_question_ids": list(regenerate_question_ids),
                "expected_revision": str(expected_revision),
            }
        )
    _write_json_atomic(_input_path(upload_config_dir, input_id), payload)
    return input_id


def load_config_generation_input(
    upload_config_dir: Path,
    input_id: str,
) -> dict[str, Any]:
    path = _input_path(upload_config_dir, input_id)
    payload = json.loads(
        SecureRootFilesystem(Path(upload_config_dir)).read_text(
            path,
            encoding="utf-8",
            max_bytes=MAX_CONFIG_GENERATION_INPUT_BYTES,
        )
    )
    if not isinstance(payload, dict):
        raise ValueError("config generation input must contain a JSON object")
    return payload


def read_config_generation_draft(
    upload_config_dir: Path,
    job_id: int,
) -> dict[str, Any] | None:
    path = _draft_path(upload_config_dir, job_id)
    return _read_json_object(path) if path.is_file() else None


def stage_scoring_candidate(upload_config_dir: Path, candidate: dict[str, Any], source_job_id: int) -> str:
    candidate_id = uuid.uuid4().hex
    _write_json_atomic(_input_path(upload_config_dir, candidate_id), {
        "source_job_id": source_job_id, "candidate": candidate,
    })
    return candidate_id


def _load_staged_generation_analysis(
    upload_config_dir: Path, inputs: Mapping[str, Any], session_id: int,
) -> DeferredAnalysisArtifact | None:
    artifact_id = str(inputs.get("analysis_artifact_id") or "")
    if not _INPUT_ID.fullmatch(artifact_id):
        return None
    store = DeferredAnalysisArtifactStore(upload_config_dir)
    if not store.exists(artifact_id):
        return None
    return store.load(
        artifact_id, session_id=session_id, source_id=str(inputs["source_id"]),
        source_revision=str(inputs["source_revision"]),
        curriculum_volume_id=str(inputs["curriculum_volume_id"]),
    )


def _generation_resume_step(
    upload_config_dir: Path,
    job: JobRecord,
    session: Mapping[str, Any],
    draft: Mapping[str, Any] | None,
    *,
    data_root: Path | None,
) -> Literal["analysis", "publication", "mapping", "superseded"]:
    if job.stage == "config_mapping":
        for key, section in (("rubric_path", "rubric"), ("answer_key_path", "answer_key")):
            stored = str(session.get(key) or "")
            expected = Path(upload_config_dir) / f"{section}_job-{job.id}.json"
            if not stored or resolve_stored_file_path(stored, data_root=data_root).resolve() != expected.resolve():
                return "superseded"
        return "mapping"
    if _prepared_generation_publication(draft) is not None:
        return "publication"
    return "analysis"


def _prepared_generation_publication(draft: Mapping[str, Any] | None) -> dict[str, Any] | None:
    meta = (draft or {}).get("meta")
    publication = meta.get("config_publication") if isinstance(meta, dict) else None
    return publication if isinstance(publication, dict) else None


def discard_config_generation_input(upload_config_dir: Path, input_id: str) -> None:
    path = _input_path(upload_config_dir, input_id)
    try:
        SecureRootFilesystem(Path(upload_config_dir)).unlink_many((path,))
    except SecureFilesystemError:
        pass


def cleanup_consumed_config_retry_artifacts(
    upload_config_dir: Path,
    store: JobStore,
    *,
    session_id: int | None = None,
) -> None:
    root = Path(upload_config_dir)
    artifacts = store.consumed_config_retry_artifacts(session_id)
    if not artifacts:
        return
    filesystem = SecureRootFilesystem(root)
    active_input_ids = store.active_config_input_ids()
    draft_paths = tuple(
        _draft_path(root, source_job_id)
        for _artifact_session_id, source_job_id, _input_id in artifacts
    )
    try:
        filesystem.unlink_many(draft_paths)
    except SecureFilesystemError:
        pass
    for input_id in {
        input_id
        for _artifact_session_id, _source_job_id, input_id in artifacts
        if input_id not in active_input_ids
    }:
        discard_config_generation_input(root, input_id)
    service = ConfigSourceService(root)
    for artifact_session_id in sorted({item[0] for item in artifacts}):
        service.cleanup_inactive(
            session_id=artifact_session_id,
            referenced_source_ids=store.referenced_config_source_ids(
                artifact_session_id
            ),
        )


def run_config_generation_job(
    *,
    context: JobContext,
    db: GradingRepositoryAccess,
    upload_config_dir: Path,
    data_root: Path | None = None,
    mapping_output_dir: Path | None = None,
    question_bank_db_path: Path | None = None,
    tagging_ai_service_factory: Callable[[], Any] | None = None,
    taxonomy_governance: Any | None = None,
    question_bank_intake_runner: Callable[..., dict[str, object]] | None = None,
    link_runner: Callable[..., dict[str, object]] | None = None,
    link_gateway_factory: Callable[[], Any] | None = None,
) -> dict[str, object]:
    input_id = str(context.payload.get("input_id") or "")
    mode = str(context.payload.get("mode") or "").strip()
    try:
        result = _run_config_generation_job_impl(
            context=context,
            db=db,
            upload_config_dir=upload_config_dir,
            data_root=data_root,
            mapping_output_dir=mapping_output_dir,
            question_bank_db_path=question_bank_db_path,
            tagging_ai_service_factory=tagging_ai_service_factory,
            taxonomy_governance=taxonomy_governance,
            question_bank_intake_runner=question_bank_intake_runner,
            link_runner=link_runner,
            link_gateway_factory=link_gateway_factory,
        )
    except JobCancellationRequested:
        draft = _draft_path(upload_config_dir, context.job_id)
        if draft.is_file():
            # 草稿概括失败不能挡住任务收尾：无摘要也要把任务标成 cancelled。
            summary: dict[str, object] = {}
            try:
                payload = _read_json_object(draft)
                summary = _summary_from_batch_draft(
                    int(context.payload.get("session_id") or 0), payload
                )
            except Exception:
                LOGGER.exception(
                    "Cancelled config generation job %s draft could not be summarized",
                    context.job_id,
                )
            try:
                context.store.finish(
                    context.job_id,
                    "cancelled",
                    result=summary,
                )
            except Exception:
                LOGGER.exception(
                    "Failed to mark cancelled config generation job %s",
                    context.job_id,
                )
        elif input_id and mode == "retry":
            source_job = context.store.get_job(int(context.payload.get("source_job_id") or 0))
            if source_job is not None:
                context.store.confirm_cancelled(context.job_id, result=source_job.result)
        elif input_id:
            try:
                discard_config_generation_input(upload_config_dir, input_id)
            except Exception:
                LOGGER.exception(
                    "Failed to discard input %s for cancelled config generation job %s",
                    input_id,
                    context.job_id,
                )
        raise
    except BaseException as exc:
        # 清理失败不能掩盖原始错误：任务必须带着真实原因进入终态。
        draft = _draft_path(upload_config_dir, context.job_id)
        if draft.is_file():
            # Paid requests may already have returned. Retain their input and
            # checkpoint so recovery can reuse the results already saved.
            try:
                payload = _read_json_object(draft)
                summary = _summary_from_batch_draft(
                    int(context.payload.get("session_id") or 0), payload
                )
                context.store.fail_config_generation(context.job_id, str(exc), summary)
            except Exception:
                LOGGER.exception(
                    "Failed config generation job %s checkpoint could not be summarized",
                    context.job_id,
                )
        elif input_id and mode == "retry":
            source_job = context.store.get_job(int(context.payload.get("source_job_id") or 0))
            if source_job is not None:
                context.store.fail_config_generation(context.job_id, str(exc), source_job.result)
        elif input_id:
            try:
                discard_config_generation_input(upload_config_dir, input_id)
            except Exception:
                LOGGER.exception(
                    "Failed to discard input %s for failed config generation job %s",
                    input_id,
                    context.job_id,
                )
        if mode == "retry":
            completed = context.store.get_job(context.job_id)
            if completed is not None and completed.status == "succeeded":
                try:
                    cleanup_consumed_config_retry_artifacts(
                        upload_config_dir,
                        context.store,
                        session_id=int(context.payload.get("session_id") or 0),
                    )
                except Exception:
                    LOGGER.exception(
                        "Failed to clean retry artifacts for config generation job %s",
                        context.job_id,
                    )
        raise
    if (input_id and result.get("outcome") == "complete" and result.get("config_saved") is True
            and not can_resume_exam_classification(result)):
        parent = (context.store.get_job(context.payload["source_job_id"])
                  if context.payload.get("scoring_candidate_id") else None)
        if parent is None or not (parent.result.get("classification_running")
                                  or can_resume_exam_classification(parent.result)):
            discard_config_generation_input(upload_config_dir, input_id)
    if mode == "retry" and result.get("outcome") == "complete":
        cleanup_consumed_config_retry_artifacts(
            upload_config_dir,
            context.store,
            session_id=int(context.payload.get("session_id") or 0),
        )
    return result


def preserve_interrupted_config_generation_checkpoints(
    upload_config_dir: Path,
    store: JobStore,
    *,
    mapping_output_dir: Path | None = None,
) -> set[str]:
    """Finish the bound jobs and preserve unfinished work before restart cleanup."""
    from backend.repositories.grading_database import open_grading_repositories

    data_root = _infer_data_root(store.db_path)
    db = open_grading_repositories(store.db_path)
    jobs, _total = store.list_jobs(
        job_types=("config_generation",),
        statuses=("queued", "running"),
        limit=10_000,
        offset=0,
    )
    jobs.extend(store.interrupted_config_mapping_failures())
    protected_inputs: set[str] = set()
    for job in jobs:
        input_id = str(job.payload.get("input_id") or "").strip()
        draft_path = _draft_path(upload_config_dir, job.id)
        if input_id and draft_path.is_file():
            protected_inputs.add(input_id)
        try:
            session_id = _required_int(job.payload, "session_id")
            if job.stage == "config_mapping":
                with session_config_lock(upload_config_dir, session_id):
                    session = db.sessions.get_grading_session(session_id)
                    step = _generation_resume_step(
                        upload_config_dir, job, session or {}, None, data_root=data_root,
                    )
                    if step == "mapping" and session is not None and not session.get("is_deleted"):
                        _refresh_mapping_and_finalize_job(
                            db=db, session_id=session_id, store=store, job_id=job.id,
                            mapping_output_dir=mapping_output_dir or data_root / "templates",
                            summary=dict(job.result),
                        )
                    else:
                        store.finalize_bound_config_generation(
                            job.id, {**job.result, "outcome": "stale",
                                     "mapping_message": "本场评分依据已变化，原任务停止收尾。"},
                        )
                if not can_resume_exam_classification(job.result):
                    protected_inputs.discard(input_id)
                continue
            if job.result.get("classification_running") is True:
                interrupted = dict(job.result)
                draft = read_config_generation_draft(upload_config_dir, job.id) or {}
                _retain_interrupted_classification(interrupted, draft.get("_classification_intake") or {})
                store.finish(job.id, "succeeded", result={
                    **interrupted, "classification_running": False,
                    "exam_intake_error": "补分类中断，可核对本机已收到的返回。",
                })
                continue
            draft = read_config_generation_draft(upload_config_dir, job.id)
            if draft is None and _INPUT_ID.fullmatch(input_id):
                parent_id = job.payload.get("source_job_id")
                parent = store.get_job(parent_id) if isinstance(parent_id, int) and parent_id > 0 else None
                if parent and parent.job_type == job.job_type and parent.payload.get("session_id") == session_id:
                    draft = read_config_generation_draft(upload_config_dir, parent.id)
                    if draft is not None:
                        _write_json_atomic(draft_path, draft)
            if draft is None and _INPUT_ID.fullmatch(input_id):
                inputs = load_config_generation_input(upload_config_dir, input_id)
                artifact = _load_staged_generation_analysis(upload_config_dir, inputs, session_id)
                if artifact is not None:
                    protected_inputs.add(input_id)
                    session = db.sessions.get_grading_session(session_id)
                    bundle = artifact.bundle
                    if inputs.get("regenerate_question_ids"):
                        bundle = bundle.filtered(inputs["regenerate_question_ids"])
                    draft = _deferred_analysis_draft(
                        bundle, exam_title=str((session or {}).get("name") or "待命名试卷"),
                    )
                    _write_json_atomic(draft_path, draft)
            if draft is None:
                continue
            if input_id:
                protected_inputs.add(input_id)
            summary = _summary_from_batch_draft(session_id, draft)
        except FileNotFoundError:
            continue
        except Exception:
            LOGGER.exception(
                "Interrupted config generation job %s draft could not be summarized",
                job.id,
            )
            summary = job.result if job.stage == "config_mapping" else None
        try:
            store.finish(
                job.id,
                "failed",
                error="interrupted by process restart; completed batches were preserved",
                result=summary if isinstance(summary, dict) else {},
            )
        except Exception:
            LOGGER.exception(
                "Failed to mark interrupted config generation job %s as failed",
                job.id,
            )
    return protected_inputs


def _run_config_generation_job_impl(
    *,
    context: JobContext,
    db: GradingRepositoryAccess,
    upload_config_dir: Path,
    data_root: Path | None = None,
    mapping_output_dir: Path | None = None,
    question_bank_db_path: Path | None = None,
    tagging_ai_service_factory: Callable[[], Any] | None = None,
    taxonomy_governance: Any | None = None,
    question_bank_intake_runner: Callable[..., dict[str, object]] | None = None,
    link_runner: Callable[..., dict[str, object]] | None = None,
    link_gateway_factory: Callable[[], Any] | None = None,
) -> dict[str, object]:
    session_id = _required_int(context.payload, "session_id")
    from backend.score_import.context import is_import_session_data_root
    import_mode = is_import_session_data_root(data_root, session_id)
    session = db.sessions.get_grading_session(session_id)
    if session is None or bool(int(session.get("is_deleted") or 0)):
        raise ValueError("grading session is unavailable")
    config_root = _infer_data_root(Path(db.db_path))
    resolved_data_root = data_root or config_root
    mode = str(context.payload.get("mode") or "").strip()
    if mode not in {"generate", "retry", "regenerate_questions"}:
        raise ValueError("unsupported config generation mode")

    existing_payload: dict[str, Any] | None = None
    resume_step = "analysis"
    local_only = bool(context.payload.get("local_only"))
    resuming_targeted = False
    if mode in {"generate", "regenerate_questions"}:
        input_id = str(context.payload.get("input_id") or "")
    else:
        source_job_id = _required_int(context.payload, "source_job_id")
        source_job = context.store.get_job(source_job_id)
        if (
            source_job is None
            or source_job.job_type != "config_generation"
            or (source_job.status not in {"succeeded", "failed", "cancelled"}
                and not (context.payload.get("scoring_candidate_id") and source_job.result.get("scoring_draft_available")))
            or _required_int(source_job.payload, "session_id") != session_id
            or str(source_job.payload.get("generation_mode") or "batched") not in {"batched", "per_question"}
        ):
            raise ValueError("config generation source job is not retryable")
        if context.payload.get("classification_only") is True:
            return _resume_exam_classification(
                context=context, source_job=source_job, session_id=session_id,
                upload_config_dir=upload_config_dir, data_root=resolved_data_root,
                question_bank_db_path=question_bank_db_path, taxonomy_governance=taxonomy_governance,
                link_runner=link_runner, link_gateway_factory=link_gateway_factory,
            )
        source_outcome = source_job.result.get("outcome")
        resuming_targeted = (
            source_job.payload.get("mode") == "regenerate_questions"
            or source_job.payload.get("resume_regenerate_questions") is True
        )
        resume_step = _generation_resume_step(
            upload_config_dir, source_job, session, None,
            data_root=config_root,
        )
        if resume_step == "superseded":
            raise ValueError("本场评分依据已变化，原任务停止收尾。")
        if resume_step == "mapping":
            with session_config_lock(upload_config_dir, session_id):
                current = db.sessions.get_grading_session(session_id)
                if not current or current.get("is_deleted") or _generation_resume_step(
                    upload_config_dir, source_job, current, None,
                    data_root=config_root,
                ) != "mapping":
                    raise ValueError("本场评分依据已变化，原任务停止收尾。")
                summary = dict(source_job.result)
                _refresh_mapping_and_finalize_job(
                    db=db, session_id=session_id, store=context.store, job_id=source_job_id,
                    mapping_output_dir=mapping_output_dir or resolved_data_root / "templates",
                    summary=summary,
                )
                return summary
        existing_payload = read_config_generation_draft(upload_config_dir, source_job_id)
        ancestor = source_job
        while existing_payload is None:
            parent_id = ancestor.payload.get("source_job_id")
            if not isinstance(parent_id, int) or not 0 < parent_id < ancestor.id:
                break
            parent = context.store.get_job(parent_id)
            if (
                parent is None or parent.job_type != "config_generation"
                or parent.payload.get("session_id") != session_id
                or parent.payload.get("input_id") != source_job.payload.get("input_id")
            ):
                break
            existing_payload = read_config_generation_draft(upload_config_dir, parent.id)
            ancestor = parent
        candidate_id = context.payload.get("scoring_candidate_id")
        if candidate_id:
            staged = load_config_generation_input(upload_config_dir, candidate_id)
            if staged["source_job_id"] != source_job_id or not source_job.result.get("scoring_draft_available"):
                raise ValueError("本场赋分草稿已变化。")
            existing_payload = staged["candidate"]
        resume_step = _generation_resume_step(
            upload_config_dir, source_job, session, existing_payload,
            data_root=config_root,
        )
        # Keep accepting legacy partial checkpoints that predate structured
        # failed_batches. The public route still validates the exact selected
        # failure scope before creating a retry job.
        retry_failed_batches = source_outcome == "partial"
        raw_requested_retry_ids = context.payload.get("retry_question_ids")
        requested_retry_ids = {
            str(item).strip()
            for item in (
                raw_requested_retry_ids
                if isinstance(raw_requested_retry_ids, list)
                else []
            )
            if str(item).strip()
        }
        raw_source_uncertain_ids = source_job.result.get("uncertain_question_ids")
        source_uncertain_ids = {
            str(item).strip()
            for item in (
                raw_source_uncertain_ids
                if isinstance(raw_source_uncertain_ids, list)
                else []
            )
            if str(item).strip()
        }
        retry_uncertain_results = (
            source_outcome == "partial"
            and bool(context.payload.get("confirm_uncertain_retry"))
            and bool(source_uncertain_ids)
            and requested_retry_ids == source_uncertain_ids
        )
        retry_score_allocation = (
            source_outcome == "partial"
            and bool(source_job.result.get("score_allocation_pending"))
            and not bool(source_job.result.get("failed_batches"))
        )
        resume_complete_draft = (
            source_outcome == "complete"
            and source_job.status in {"failed", "cancelled"}
        )
        resume_saved_intake = (
            local_only and not requested_retry_ids and not context.payload.get("confirm_uncertain_retry")
            and can_resume_saved_intake(source_job.result)
        )
        if not (retry_failed_batches or retry_uncertain_results or retry_score_allocation
                or resume_complete_draft or resume_saved_intake):
            raise ValueError("config generation source job is not retryable")
        input_id = str(source_job.payload.get("input_id") or "")
        if existing_payload is None:
            raise ValueError("config generation checkpoint is unavailable")
        # Continuing a complete checkpoint is a local action even for an
        # older request that did not send the local_only flag.
        local_only = local_only or resume_complete_draft or retry_score_allocation
        if resuming_targeted and (not local_only or context.payload.get("confirm_uncertain_retry")):
            raise ValueError("所选题目的恢复只使用已保存的分析。")

    inputs = load_config_generation_input(upload_config_dir, input_id)
    if _required_int(inputs, "session_id") != session_id:
        raise ValueError("config generation input does not belong to session")
    sync_to_question_bank = bool(
        context.payload.get("sync_to_question_bank")
        or inputs.get("sync_to_question_bank")
    )
    if not sync_to_question_bank:
        raise ValueError(
            "旧的评分依据生成方式已停用，请用“分析并入库”重新生成。"
        )
    curriculum_volume_id = str(
        inputs.get("curriculum_volume_id") or ""
    ).strip()
    volume = curriculum_volume(volume_id=curriculum_volume_id)
    if volume is None:
        raise ValueError("curriculum volume must be confirmed before question analysis")
    curriculum_volume_id = str(volume["id"])
    expected_rubric_path = str(inputs.get("expected_rubric_path") or "")
    expected_answer_key_path = str(inputs.get("expected_answer_key_path") or "")
    if (
        str(session.get("rubric_path") or "") != expected_rubric_path
        or str(session.get("answer_key_path") or "") != expected_answer_key_path
    ):
        raise ValueError("session config changed before generation started")
    intake_receipt = (existing_payload or {}).pop("_bank_intake_receipt", {}) if mode == "retry" else {}
    score_receipt = (existing_payload or {}).pop("_score_allocation_receipt", {}) if mode == "retry" else {}
    if resume_step == "publication":
        assert existing_payload is not None
        if question_bank_db_path is None:
            raise ValueError("题库不可用，评分依据待发布。")
        prepared = _prepared_generation_publication(existing_payload)
        assert prepared is not None
        artifact = _load_staged_generation_analysis(upload_config_dir, inputs, session_id)
        if artifact is None or artifact.content_hash != prepared["artifact_hash"]:
            raise ValueError("待发布评分依据的原分析资料已变化。")
        bundle = artifact.bundle
        targeted_refs = inputs.get("regenerate_question_ids")
        if targeted_refs:
            bundle = bundle.filtered(targeted_refs)
        if bundle.status != "succeeded":
            raise ValueError("待发布评分依据的原分析资料尚未完成。")
        context.raise_if_cancelled()
        with session_config_lock(upload_config_dir, session_id):
            _write_json_atomic(_draft_path(upload_config_dir, context.job_id), existing_payload)
        if context.payload.get("scoring_candidate_id"):
            discard_config_generation_input(upload_config_dir, context.payload["scoring_candidate_id"])
        return _publish_config_generation(
            context=context, db=db, upload_config_dir=upload_config_dir,
            data_root=data_root, mapping_output_dir=mapping_output_dir,
            question_bank_db_path=question_bank_db_path, session_id=session_id, inputs=inputs,
            source_service=ConfigSourceService(upload_config_dir), source_id=str(inputs["source_id"]),
            source_revision=str(inputs["source_revision"]), payload=existing_payload, bundle=bundle,
        )
    targeted_mode = mode == "regenerate_questions" or resuming_targeted
    if targeted_mode:
        raw_existing_payload = inputs.get("existing_payload")
        if not isinstance(raw_existing_payload, dict):
            raise ValueError("targeted regeneration is missing the current configuration")
        existing_payload = raw_existing_payload
        loaded = load_editor_config(db, session_id)
        if loaded.revision != str(inputs.get("expected_revision") or ""):
            raise ValueError("session config changed before regeneration started")
    if not targeted_mode:
        persist_intake_required(db, session_id)
    generation_mode = str(
        context.payload.get("generation_mode")
        or inputs.get("generation_mode")
        or "batched"
    ).strip()
    if generation_mode == "per_question":
        generation_mode = "batched"
    if generation_mode != "batched":
        raise ValueError(
            "旧的评分依据生成方式已停用，请用“分析并入库”重新生成。"
        )
    staged_generation_mode = inputs.get("generation_mode")
    staged_mode = str(staged_generation_mode or "").strip()
    if staged_mode == "per_question":
        staged_mode = "batched"
    if staged_generation_mode is not None and staged_mode != generation_mode:
        raise ValueError("config generation mode changed")

    source_record: ConfigSourceRecord | None = None
    source_id = str(context.payload.get("source_id") or inputs.get("source_id") or "").strip()
    source_revision = str(
        context.payload.get("source_revision") or inputs.get("source_revision") or ""
    ).strip()
    if bool(source_id) != bool(source_revision):
        raise ValueError("config source identity is incomplete")
    source_service: ConfigSourceService | None = None
    decisions: list[QuestionDecision] = []
    if source_id:
        if (
            source_id != str(inputs.get("source_id") or "").strip()
            or source_revision != str(inputs.get("source_revision") or "").strip()
        ):
            raise ValueError("config source identity changed")
        source_service = ConfigSourceService(Path(upload_config_dir))
        source_record = source_service.load_for_generation(
            session_id=session_id,
            source_id=source_id,
            source_revision=source_revision,
        )
        if not local_only:
            source_record.require_analysis_layout()
        raw_decisions = inputs.get("decisions")
        if not isinstance(raw_decisions, list):
            raise ValueError("config source decisions are invalid")
        for item in raw_decisions:
            if not isinstance(item, dict):
                raise ValueError("config source decisions are invalid")
            bank_match = item.get("bank_match")
            if bank_match is not None and bank_match not in {
                "same", "different", "reanalyze",
            }:
                raise ValueError("config source decisions are invalid")
            bank_question_id = item.get("bank_question_id")
            if bank_question_id is not None and (
                not isinstance(bank_question_id, int)
                or isinstance(bank_question_id, bool)
                or bank_question_id <= 0
            ):
                raise ValueError("config source decisions are invalid")
            if bank_match == "same" and bank_question_id is None:
                raise ValueError("config source decisions are invalid")
            decisions.append(
                QuestionDecision(
                    question_id=str(item.get("question_id") or ""),
                    excluded=bool(item.get("excluded")),
                    question_type=(
                        str(item.get("question_type"))
                        if item.get("question_type") is not None
                        else None
                    ),
                    answer_confirmed=item.get("answer_confirmed") is True,
                    answer_override=(
                        str(item.get("answer_override"))
                        if item.get("answer_override") is not None
                        else None
                    ),
                    bank_match=bank_match,
                    bank_question_id=bank_question_id,
                )
            )
        raw_asset_decisions = inputs.get("asset_decisions", [])
        if not isinstance(raw_asset_decisions, list):
            raise ValueError("config ambiguous asset decisions are invalid")
        asset_decisions: list[AmbiguousAssetDecision] = []
        for item in raw_asset_decisions:
            if not isinstance(item, dict):
                raise ValueError("config ambiguous asset decisions are invalid")
            asset_decisions.append(
                AmbiguousAssetDecision(
                    candidate_id=str(item.get("candidate_id") or ""),
                    action=str(item.get("action") or ""),  # type: ignore[arg-type]
                    question_id=(
                        str(item.get("question_id"))
                        if item.get("question_id") is not None
                        else None
                    ),
                    asset_kind=(
                        str(item.get("asset_kind"))
                        if item.get("asset_kind") is not None
                        else None
                    ),  # type: ignore[arg-type]
                )
            )
        prepared = source_service.prepare_generation_input(
            source_record, decisions, generation_mode, asset_decisions
        )
        confirmed_blocks = list(prepared.confirmed_blocks)
        question_images = prepared.question_images
        document_text = prepared.document_text
    else:
        confirmed_blocks = inputs.get("confirmed_blocks")
        question_images = inputs.get("question_images")
        document_text = str(inputs.get("document_text") or "")
    if not isinstance(confirmed_blocks, list) or (
        generation_mode == "batched" and not confirmed_blocks
    ):
        raise ValueError("confirmed_blocks must be a non-empty list")
    if question_images is not None and not isinstance(question_images, dict):
        raise ValueError("question_images must be an object")

    context.raise_if_cancelled()
    context.report(0.05, "config_generation", "starting")

    def report(progress: float, stage: str, detail: str = "") -> None:
        context.report(progress, stage, detail)

    # The retry chain uses the same staged source, decisions and curriculum volume.
    # Keep its bank receipts private, next to the draft rather than in the rubric.
    question_bank_intake_runner = question_bank_intake_runner or partial(
        run_deferred_question_bank_intake, intake_receipt=intake_receipt,
    )

    def checkpoint(value: dict[str, Any], *, check_cancel: bool = True) -> None:
        with session_config_lock(Path(upload_config_dir), session_id):
            current_session = db.sessions.get_grading_session(session_id)
            if (
                current_session is None
                or bool(int(current_session.get("is_deleted") or 0))
                or str(current_session.get("rubric_path") or "") != expected_rubric_path
                or str(current_session.get("answer_key_path") or "")
                != expected_answer_key_path
            ):
                raise ValueError("session config changed while generation was running")
            if source_service is not None:
                source_service.load_for_generation(
                    session_id=session_id,
                    source_id=source_id,
                    source_revision=source_revision,
                )
            stored = {**value, "_bank_intake_receipt": intake_receipt} if intake_receipt else value
            if score_receipt:
                stored = {**stored, "_score_allocation_receipt": score_receipt}
            _write_json_atomic(_draft_path(upload_config_dir, context.job_id), stored)
        if check_cancel:
            context.raise_if_cancelled()

    def score_rubric(rubric_payload: dict[str, Any], scoring_blocks: list[dict[str, Any]]) -> bool:
        from backend.config_generation.exam_score_allocation import allocate_exam_scores, request_exam_scores
        from backend.config_generation.exam_workload import exam_workloads

        def request_scores(plan: dict[str, Any]) -> dict[int, float]:
            fingerprint = hashlib.sha256(json.dumps(plan, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
            if score_receipt:
                if fingerprint == score_receipt.get("fingerprint") and "points" in score_receipt:
                    return {point["id"]: point["score"] for point in score_receipt["points"]}
                raise ValueError("上次配分没有可复用的结果，请在本场赋分核对。")
            if local_only or inputs.get("score_allocation_request_limit") != 1 or tagging_ai_service_factory is None:
                raise ValueError("本机没有可复用的配分结果，请在本场赋分核对。")
            service = tagging_ai_service_factory()
            score_receipt["fingerprint"] = fingerprint
            checkpoint(rubric_payload)
            scores = request_exam_scores(service._protocol_adapter(), str(service.model), plan,
                                         operation_id=f"exam-scores-{input_id}", should_stop=context.is_cancel_requested)
            score_receipt["points"] = [{"id": index, "score": score} for index, score in scores.items()]
            checkpoint(rubric_payload, check_cancel=False)
            return scores

        return allocate_exam_scores(
            rubric_payload, scoring_blocks, profiles=exam_workloads(scoring_items),
            reuse_receipt=bool(score_receipt),
            use_printed_scores=inputs.get("use_printed_scores") is True, request_scores=request_scores,
        )

    analysis_artifact: DeferredAnalysisArtifact | None = None
    intake_classified: dict[str, Any] | None = None
    intake_result: dict[str, Any] | None = None
    scoring_ready = False
    local_quality_retry_refs: tuple[str, ...] = ()
    targeted_source_refs: tuple[str, ...] = ()
    intake_artifact: DeferredAnalysisArtifact | None = None
    if (
        source_record is None
        or tagging_ai_service_factory is None
        or taxonomy_governance is None
    ):
        raise ValueError(
            "旧的评分依据生成方式已停用，请用“分析并入库”重新生成。"
        )
    evidence_reported_count = 0
    analysis_artifact_id = str(
        inputs.get("analysis_artifact_id") or ""
    ).strip().casefold()
    if not _INPUT_ID.fullmatch(analysis_artifact_id):
        raise ValueError("deferred question analysis identity is invalid")
    artifact_store = DeferredAnalysisArtifactStore(Path(upload_config_dir))
    previous_artifact = (
        _load_previous_analysis_artifact(
            context=context,
            artifact_store=artifact_store,
            upload_config_dir=Path(upload_config_dir),
            session_id=session_id,
            source_id=source_id,
            source_revision=source_revision,
            curriculum_volume_id=curriculum_volume_id,
            current_job_id=int(context.job_id),
        )
        if targeted_mode and not resuming_targeted
        else _load_staged_generation_analysis(upload_config_dir, inputs, session_id)
    )
    retry_source_refs = (
        _retry_source_refs(context.payload)
        if mode == "retry"
        else None
    )
    local_quality_retry_refs = (
        _local_quality_retry_source_refs(
            existing_payload,
            retry_source_refs,
        )
        if mode == "retry"
        else ()
    )
    if local_only and (
        mode != "retry" or previous_artifact is None
        or context.payload.get("confirm_uncertain_retry")
        or (local_quality_retry_refs and not resuming_targeted)
    ):
        raise ValueError("本地恢复只处理已有分析结果；本次未调用模型。")

    if previous_artifact and previous_artifact.artifact_id == analysis_artifact_id:
        analysis_artifact = previous_artifact

    def save_analysis(bundle: DeferredCombinedAnalysisBundle) -> DeferredAnalysisArtifact:
        nonlocal analysis_artifact
        if analysis_artifact is None or analysis_artifact.bundle is not bundle:
            analysis_artifact = artifact_store.save(
                artifact_id=analysis_artifact_id, session_id=session_id, source_id=source_id,
                source_revision=source_revision, curriculum_volume_id=curriculum_volume_id, bundle=bundle,
            )
        return analysis_artifact

    def evidence_checkpoint(bundle: DeferredCombinedAnalysisBundle) -> None:
        nonlocal evidence_reported_count
        save_analysis(bundle)
        draft_bundle = bundle
        if targeted_mode and targeted_source_refs:
            draft_bundle = bundle.filtered(targeted_source_refs)
        draft = _deferred_analysis_draft(draft_bundle, exam_title=str(session.get("name") or "待命名试卷"))
        checkpoint(draft, check_cancel=False)
        running_refs = set(bundle.running_source_refs)
        completed_refs = (
            {item.source_question_ref for item in bundle.items}
            | {
                item.source_question_ref
                for item in bundle.failures
            }
            | set(bundle.uncertain_source_refs)
        ) - running_refs
        completed_count = len(completed_refs)
        total_count = len(bundle.source_fingerprints)
        if completed_count > evidence_reported_count and total_count > 0:
            evidence_reported_count = completed_count
            succeeded_count = len(
                {
                    item.source_question_ref
                    for item in bundle.items
                    if item.source_question_ref in completed_refs
                }
            )
            pending_count = max(0, completed_count - succeeded_count)
            context.report(
                0.08 + 0.76 * (completed_count / total_count),
                "question_analysis",
                (
                    f"题目分析已完成 {completed_count}/{total_count} 题；"
                    f"成功 {succeeded_count} 题，待处理 {pending_count} 题。"
                ),
            )

    sources: tuple[ConfigQuestionAnalysisSource, ...] = ()
    if not resuming_targeted and not (
        not targeted_mode and previous_artifact is not None
        and previous_artifact.bundle.status == "succeeded"
        and not local_quality_retry_refs
    ):
        tagging_service = tagging_ai_service_factory()
        sources = _config_analysis_sources(
            confirmed_blocks,
            question_images or {},
            curriculum_volume_id=curriculum_volume_id,
            tagging_service=tagging_service,
            volume=volume,
        )
        from question_bank.training_criteria.repository import AnalysisResponseArchive
        archive = AnalysisResponseArchive(resolved_data_root)
        gateway = None if local_only else OpenAICombinedAnalysisGateway(
            protocol_adapter=tagging_service._protocol_adapter(),
            model_name=str(tagging_service.model),
            deferred_links=True,
            response_archive=archive,
            import_mode=import_mode,
            exam_marking=None if import_mode else {
                source.question.question_id: exam_marking_context(block)
                for source, block in zip(sources, confirmed_blocks, strict=True)
            },
            retry_timeouts_twice=(context.payload.get("retry_analysis_timeouts") is True
                                  or context.payload.get("retry_analysis_transient_errors") is True),
            retry_server_errors=context.payload.get("retry_analysis_transient_errors") is True,
        )
        analysis_module = DeferredCombinedQuestionAnalysisModule(
            gateway=gateway,
            response_archive=archive,
            taxonomy_governance=taxonomy_governance,
            should_stop=context.is_cancel_requested,
        )
        if mode == "retry" and previous_artifact and not targeted_mode:
            bundle = previous_artifact.bundle
            redo = set(context.payload.get("reanalyze_duplicate_ids") or ())
            blocked = {item.source_question_ref for item in bundle.failures
                       if item.category == "duplicate_analysis_missing" and item.source_question_ref not in redo}
            if blocked:
                candidates = _reused_analysis_items(
                    question_bank_db_path, data_root=resolved_data_root,
                    sources=tuple(source for source in sources if source.source_question_ref in blocked),
                    operation_id=bundle.operation_id, decisions=decisions,
                )
                recovered = {ref: item for ref, item in candidates.items()
                             if isinstance(item, DeferredCombinedAnalysisItem)}
                if recovered:
                    bundle = replace(bundle, items=(*bundle.items, *recovered.values()),
                                     failures=tuple(f for f in bundle.failures if f.source_question_ref not in recovered))
                    evidence_checkpoint(bundle)
                    previous_artifact = analysis_artifact
                    if retry_source_refs:
                        retry_source_refs = [ref for ref in retry_source_refs if ref not in recovered]
    if resuming_targeted:
        if previous_artifact is None:
            raise ValueError("所选题目的分析存档不可用。本次未调用模型。")
        targeted_source_refs = tuple(inputs["regenerate_question_ids"])
        if previous_artifact.bundle.filtered(targeted_source_refs).status != "succeeded":
            raise ValueError("所选题目的分析尚未完整保存。本次未调用模型。")
        analysis_bundle = previous_artifact.bundle
    elif targeted_mode:
        targeted_source_refs = _targeted_source_refs(inputs, sources)
        targeted_ref_set = set(targeted_source_refs)
        selected_sources = tuple(
            item
            for item in sources
            if item.source_question_ref in targeted_ref_set
        )
        previous_bundle = (
            previous_artifact.bundle
            if previous_artifact is not None
            else None
        )
        if previous_bundle is not None and previous_bundle.running_source_refs:
            context.report(
                0.08,
                "question_analysis",
                "正在核对上次中断的题目分析结果。",
            )
            previous_bundle = analysis_module.resume_interrupted(
                previous_bundle,
                sources=_scoped_analysis_sources(
                    sources,
                    {
                        ref
                        for ref, _fingerprint in (
                            previous_bundle.source_fingerprints
                        )
                    },
                ),
                curriculum_volume_id=curriculum_volume_id,
                checkpoint=evidence_checkpoint,
            )
        if previous_bundle is None:
            context.report(
                0.08,
                "question_analysis",
                f"正在分析题目：0/{len(selected_sources)}。",
            )
            analysis_bundle = analysis_module.analyze(
                operation_id=f"config:{session_id}:{analysis_artifact_id}",
                curriculum_volume_id=curriculum_volume_id,
                sources=selected_sources,
                reused_items=_reused_analysis_items(
                    (
                        Path(question_bank_db_path)
                        if question_bank_db_path is not None
                        else None
                    ),
                    data_root=(
                        Path(data_root)
                        if data_root is not None
                        else _infer_data_root(Path(db.db_path))
                    ),
                    sources=selected_sources,
                    operation_id=f"config:{session_id}:{analysis_artifact_id}",
                    decisions=decisions,
                    reanalyze_refs=context.payload.get("reanalyze_duplicate_ids") or (),
                ),
                checkpoint=evidence_checkpoint,
            )
        else:
            previous_scope = {
                ref
                for ref, _fingerprint in previous_bundle.source_fingerprints
            }
            prior_success = {
                item.source_question_ref
                for item in previous_bundle.items
            }
            issues_by_ref = _targeted_quality_issue_map(
                existing_payload,
                targeted_source_refs,
            )
            repairable = targeted_ref_set.issubset(prior_success) and all(
                issues_by_ref.get(ref) for ref in targeted_source_refs
            )
            if repairable:
                context.report(
                    0.08,
                    "question_analysis",
                    "正在重新分析本地结构检查未通过的题目。",
                )
                analysis_bundle = analysis_module.reanalyze_selected(
                    previous_bundle,
                    sources=_scoped_analysis_sources(
                        sources,
                        previous_scope,
                    ),
                    curriculum_volume_id=curriculum_volume_id,
                    source_refs=list(targeted_source_refs),
                    validation_issues_by_ref=issues_by_ref,
                    repair_attempts_by_ref=_quality_repair_attempts_by_ref(
                        existing_payload,
                        targeted_source_refs,
                    ),
                    checkpoint=evidence_checkpoint,
                )
            else:
                context.report(
                    0.08,
                    "question_analysis",
                    (
                        "正在重新生成教师选定的 "
                        f"{len(targeted_source_refs)} 题。"
                    ),
                )
                analysis_bundle = analysis_module.regenerate_selected(
                    previous_bundle,
                    sources=_scoped_analysis_sources(
                        sources,
                        previous_scope | targeted_ref_set,
                    ),
                    curriculum_volume_id=curriculum_volume_id,
                    source_refs=list(targeted_source_refs),
                    reused_items=_reused_analysis_items(
                        (
                            Path(question_bank_db_path)
                            if question_bank_db_path is not None
                            else None
                        ),
                        data_root=(
                            Path(data_root)
                            if data_root is not None
                            else _infer_data_root(Path(db.db_path))
                        ),
                        sources=selected_sources,
                        operation_id=(
                            f"config:{session_id}:{analysis_artifact_id}"
                        ),
                        decisions=decisions,
                        reanalyze_refs=context.payload.get("reanalyze_duplicate_ids") or (),
                    ),
                    checkpoint=evidence_checkpoint,
                )
    elif previous_artifact is None:
        if mode == "retry" and existing_payload is not None:
            raise ValueError(
                "题目分析断点已丢失；为避免重复调用模型，"
                "本次未自动重新分析全部题目。"
            )
        context.report(
            0.08,
            "question_analysis",
            f"正在分析题目：0/{len(sources)}。",
        )
        analysis_bundle = analysis_module.analyze(
            operation_id=f"config:{session_id}:{analysis_artifact_id}",
            curriculum_volume_id=curriculum_volume_id,
            sources=sources,
            reused_items=_reused_analysis_items(
                (
                    Path(question_bank_db_path)
                    if question_bank_db_path is not None
                    else None
                ),
                data_root=(
                    Path(data_root)
                    if data_root is not None
                    else _infer_data_root(Path(db.db_path))
                ),
                sources=sources,
                operation_id=f"config:{session_id}:{analysis_artifact_id}",
                decisions=decisions,
                reanalyze_refs=context.payload.get("reanalyze_duplicate_ids") or (),
            ),
            checkpoint=evidence_checkpoint,
        )
    elif previous_artifact.bundle.running_source_refs:
        context.report(
            0.08,
            "question_analysis",
            "正在核对上次中断的题目分析结果。",
        )
        analysis_bundle = analysis_module.resume_interrupted(
            previous_artifact.bundle,
            sources=sources,
            curriculum_volume_id=curriculum_volume_id,
            checkpoint=evidence_checkpoint,
        )
    elif local_quality_retry_refs:
        context.report(
            0.08,
            "question_analysis",
            "正在重新分析本地结构检查未通过的题目。",
        )
        analysis_bundle = analysis_module.reanalyze_selected(
            previous_artifact.bundle,
            sources=sources,
            curriculum_volume_id=curriculum_volume_id,
            source_refs=local_quality_retry_refs,
            validation_issues_by_ref=_quality_issues_by_ref(
                existing_payload,
                local_quality_retry_refs,
            ),
            repair_attempts_by_ref=_quality_repair_attempts_by_ref(
                existing_payload,
                local_quality_retry_refs,
            ),
            checkpoint=evidence_checkpoint,
        )
    elif previous_artifact.bundle.status != "succeeded" and retry_source_refs != []:
        from backend.llm.diagnostics import JsonlDiagnosticJournal
        context.report(
            0.08,
            "question_analysis",
            "正在重试教师选定的未完成题目。",
        )
        analysis_bundle = analysis_module.retry_failed(
            previous_artifact.bundle,
            sources=sources,
            curriculum_volume_id=curriculum_volume_id,
            retry_source_refs=retry_source_refs,
            retry_uncertain=bool(
                context.payload.get("confirm_uncertain_retry")
            ),
            local_only=local_only,
            continue_unsent=context.payload.get("continue_unsent") is True,
            reanalyze_duplicate_ids=context.payload.get("reanalyze_duplicate_ids") or (),
            same_staged_input=True,
            saved_response=JsonlDiagnosticJournal().saved_response,
            checkpoint=evidence_checkpoint,
        )
    else:
        analysis_bundle = previous_artifact.bundle
    context.raise_if_cancelled()
    if (inputs.get("example_review_request_limit", 0) and not import_mode
            and not local_only and sources and analysis_bundle.status == "succeeded"):
        from backend.config_generation.example_review import review_exam_examples

        save_analysis(analysis_bundle)
        analysis_bundle = review_exam_examples(
            bundle=analysis_bundle, sources=sources, blocks=confirmed_blocks,
            images=question_images or {}, db_path=question_bank_db_path, data_root=resolved_data_root,
            service=tagging_service, inputs=inputs, save_analysis=save_analysis, context=context,
            save_input=lambda: _write_json_atomic(_input_path(upload_config_dir, input_id), inputs),
            selected=targeted_source_refs if targeted_mode else None,
        )
    artifact = save_analysis(analysis_bundle)
    exam_title = str(session.get("name") or "待命名试卷")
    compose_bundle = analysis_bundle
    intake_artifact = artifact
    if targeted_mode:
        # Intake/composition run against the targeted sub-bundle while the
        # persisted artifact keeps the union scope for later regenerations.
        targeted_bundle = analysis_bundle.filtered(targeted_source_refs)
        compose_bundle = targeted_bundle
        intake_artifact = DeferredAnalysisArtifact(
            artifact_id=artifact.artifact_id,
            session_id=artifact.session_id,
            source_id=artifact.source_id,
            source_revision=artifact.source_revision,
            curriculum_volume_id=artifact.curriculum_volume_id,
            bundle=targeted_bundle,
            content_hash=artifact.content_hash,
        )
    analysis_reused_refs = [
        item.source_question_ref
        for item in compose_bundle.items
        if item.reused_from_question_id is not None
    ]
    if compose_bundle.status != "succeeded":
        failure_draft = _deferred_analysis_draft(
            compose_bundle,
            exam_title=exam_title,
        )
        payload = (
            merge_targeted_failure_draft(
                existing_payload=existing_payload or {},
                failure_draft=failure_draft,
                targeted_source_refs=targeted_source_refs,
            )
            if targeted_mode
            else failure_draft
        )
        checkpoint(payload)
    else:
        structure = compose_bundle.compose_generated_config(
            exam_title=exam_title,
        )
        structure_meta = structure.setdefault("meta", {})
        if isinstance(structure_meta, dict):
            structure_meta["analysis_reused_question_ids"] = list(
                analysis_reused_refs
            )
            structure_meta["question_states"] = [
                {
                    "question_id": item.source_question_ref,
                    "state": "passed",
                    "question_type": resolved_config_question_type(item.resolved_question_type),
                }
                for item in compose_bundle.items
            ]
        normalize_new_generated_config_payload(structure)
        from backend.equation_policy import configure_equation_parts

        scoring_items = compose_bundle.items if import_mode else _exam_scoring_items(
            compose_bundle.items, question_bank_db_path,
        )
        configure_equation_parts(structure, scoring_items, confirmed_blocks, question_images or {},
                                 import_mode=import_mode)
        refresh_generated_config_quality_warnings(structure)
        blocked_ids = blocking_quality_question_ids(structure)
        if blocked_ids:
            # Do not spend a second model request allocating scores for a
            # structure that is already known to be invalid.  The exact
            # evidence issues are persisted below and become the repair
            # contract for the next targeted request.
            if targeted_mode:
                payload = merge_targeted_regeneration(
                    existing_payload=existing_payload or {},
                    regenerated_structure=structure,
                    targeted_question_ids=targeted_source_refs,
                    targeted_source_refs=targeted_source_refs,
                )
                meta = payload.setdefault("meta", {})
                if not isinstance(meta, dict):
                    payload["meta"] = meta = {}
                quality_warnings = [
                    str(item)
                    for item in meta.get("warnings") or []
                    if str(item).startswith("[质量检查-阻断]")
                ]
                meta["failed_question_ids"] = list(blocked_ids)
                meta["failed_batches"] = [
                    {
                        "batch_id": "本地校验",
                        "question_ids": list(blocked_ids),
                        "status": "failed",
                        "category": "local_validation",
                        "error": (
                            "；".join(quality_warnings[:3])
                            or "评分标准未通过本地业务校验"
                        )[:600],
                    }
                ]
            else:
                payload = structure
        else:
            if not sources and not local_only and any(b.get("_original_pdf_answer_crop") for b in confirmed_blocks):
                sources, _ = config_analysis_source_questions(
                    confirmed_blocks, question_images or {}, curriculum_volume_id=curriculum_volume_id, volume=volume,
                )
            intake_result = _run_exam_paper_intake(
                context=context,
                session_id=session_id,
                analysis_artifact=intake_artifact,
                source_record=source_record,
                question_bank_db_path=question_bank_db_path,
                data_root=resolved_data_root,
                tagging_ai_service_factory=tagging_ai_service_factory,
                taxonomy_governance=taxonomy_governance,
                question_bank_intake_runner=question_bank_intake_runner,
                source_service=source_service,
                asset_decisions=asset_decisions,
                type_overrides=_intake_type_overrides(confirmed_blocks),
                confirmed_duplicates=_intake_confirmed_duplicates(decisions),
            )
            intake_classified = _exam_intake_status(intake_result)
            adopted = intake_classified["adoption_results"]
            scoring_ready = (
                not targeted_mode and not intake_result.get("unresolved_question_ids")
                and len(adopted) == len(compose_bundle.items)
                and {row["source_question_ref"] for row in adopted}
                    == {item.source_question_ref for item in compose_bundle.items}
                and all(row.get("evidence_status") == "reused"
                        or (row.get("evidence_status") in {"succeeded", "needs_taxonomy_review"}
                            and row.get("source_evidence_version_id")) for row in adopted)
            )
            if not scoring_ready and adopted:
                intake_classified = _classify_exam_paper_intake(
                    context=context, session_id=session_id, intake_result=intake_result,
                    question_bank_db_path=Path(question_bank_db_path), data_root=resolved_data_root,
                    taxonomy_governance=taxonomy_governance, source_questions=sources,
                    link_runner=link_runner, link_gateway_factory=link_gateway_factory,
                )
            if not targeted_mode and not scoring_ready:
                persist_intake_result(db, session_id, intake_classified)
            if not intake_classified["complete"] and not scoring_ready:
                payload = (
                    merge_targeted_regeneration(
                        existing_payload=existing_payload or {},
                        regenerated_structure=structure,
                        targeted_question_ids=targeted_source_refs,
                        targeted_source_refs=targeted_source_refs,
                    )
                    if targeted_mode
                    else structure
                )
                meta = payload.setdefault("meta", {})
                if not isinstance(meta, dict):
                    payload["meta"] = meta = {}
                meta["exam_intake_incomplete"] = True
                meta["exam_intake_category"] = intake_classified["category"]
                meta["exam_intake_failed_question_ids"] = list(
                    intake_classified["failed_question_ids"]
                )
                meta["exam_intake_failed_source_refs"] = list(
                    intake_classified.get("exam_intake_failed_source_refs") or []
                )
                meta["exam_intake_retryable"] = bool(
                    intake_classified["retryable"]
                )
                meta["exam_intake_error"] = intake_classified["message"]
                meta["structure_source"] = "judgment_points"
            else:
                context.raise_if_cancelled()
                if targeted_mode:
                    payload = merge_targeted_regeneration(
                        existing_payload=existing_payload or {},
                        regenerated_structure=structure,
                        targeted_question_ids=targeted_source_refs,
                        targeted_source_refs=targeted_source_refs,
                    )
                    meta = payload.setdefault("meta", {})
                    if not isinstance(meta, dict):
                        payload["meta"] = meta = {}
                    meta["structure_source"] = "judgment_points"
                    checkpoint(payload)
                else:
                    meta = structure.setdefault("meta", {})
                    if not isinstance(meta, dict):
                        structure["meta"] = meta = {}
                    meta["structure_source"] = "judgment_points"
                    if import_mode:
                        payload = structure
                    else:
                        model_scoring_authorized = inputs.get("score_allocation_request_limit") == 1
                        if inputs.get("use_printed_scores") and not model_scoring_authorized:
                            from backend.document_parsing.question_blocks import printed_question_scores
                            meta["printed_question_scores"] = printed_question_scores(confirmed_blocks)
                        payload = allocate_grading_config_scores(
                            structure, confirmed_blocks, document_text, report=report,
                            q_images=question_images or None, checkpoint=checkpoint,
                            score_rubric=score_rubric if model_scoring_authorized or not inputs.get("use_printed_scores") else None,
                        )
    fill_missing_stem_summaries(payload, confirmed_blocks)
    if not targeted_mode:
        normalize_new_generated_config_payload(payload)
        if import_mode:
            from backend.score_import.source_scores import prepare_import_criteria
            payload = prepare_import_criteria(payload)
            checkpoint(payload)
    refresh_generated_config_quality_warnings(payload)
    _refresh_quality_repair_state(
        payload,
        previous_payload=existing_payload,
        retried_refs=(
            targeted_source_refs if targeted_mode else local_quality_retry_refs
        ),
    )
    quality_blocked_ids = (
        () if targeted_mode else blocking_quality_question_ids(payload)
    )
    if quality_blocked_ids and not failed_grading_config_question_ids(payload):
        meta = payload.setdefault("meta", {})
        quality_warnings = [
            str(item)
            for item in meta.get("warnings") or []
            if str(item).startswith("[质量检查-阻断]")
        ]
        failure = {
            "batch_id": "本地校验",
            "question_ids": quality_blocked_ids,
            "status": "failed",
            "category": "local_validation",
            "error": (
                "；".join(quality_warnings[:3])
                or "评分标准未通过本地业务校验"
            )[:600],
        }
        meta["failed_question_ids"] = quality_blocked_ids
        meta["failed_batches"] = [failure]
    context.raise_if_cancelled()
    failed_ids = failed_grading_config_question_ids(payload)
    uncertain_ids = _deferred_uncertain_question_ids(payload)
    score_allocation = _score_allocation_summary(payload)
    summary_blocks = (
        [block for block in confirmed_blocks if block.get("question_id") in targeted_source_refs]
        if targeted_mode else confirmed_blocks
    )
    total_questions = _question_count(payload, summary_blocks)
    summary = _summary(
        session_id,
        total_questions,
        failed_ids,
        uncertain_ids=uncertain_ids,
        analysis_meta=payload.get("meta"),
        total_batch_count=_batch_count(payload),
        failed_batches=failed_grading_config_batches(payload),
        local_json_repairs=_local_json_repairs(payload),
        local_structure_repairs=_local_structure_repairs(payload),
        **score_allocation,
        retryable_mode=True,
        analysis_reused_question_ids=_analysis_reused_question_ids(payload),
    )
    if analysis_artifact is not None and summary["failed_batches"]:
        summary["analysis_checkpoint_hash"] = analysis_artifact.content_hash
    taxonomy_review_ids = _taxonomy_review_question_ids(payload)
    if attempts := inputs.get("example_review_batches"):
        summary["example_review"] = {
            "requests": len(attempts),
            "questions": sum(len(row["refs"]) for row in attempts),
            "updated": sum(row["updated"] for row in attempts),
            "fallback": sum(row["fallback"] for row in attempts),
        }
    summary["taxonomy_review_count"] = len(taxonomy_review_ids)
    summary["taxonomy_review_question_ids"] = taxonomy_review_ids
    summary["question_bank_sync_requested"] = sync_to_question_bank
    summary["question_bank_sync_state"] = (
        "waiting_for_config" if sync_to_question_bank else "not_requested"
    )
    if intake_classified is not None:
        _apply_intake_summary(summary, intake_classified)
        if scoring_ready:
            summary["classification_pending_source_refs"] = intake_classified["classification_pending_source_refs"]
    summary["questions"] = project_question_states(
        [
            str(block.get("question_id") or "").strip()
            for block in confirmed_blocks
            if isinstance(block, dict) and block.get("question_id")
        ],
        payload,
        job_status="succeeded",
        result=summary,
    )
    repair_meta = payload.get("meta") if isinstance(payload, dict) else None
    stagnated_ids = (
        list(repair_meta.get("quality_repair_stagnated_question_ids") or [])
        if isinstance(repair_meta, dict)
        else []
    )
    if stagnated_ids:
        summary["quality_repair_stagnated_question_ids"] = stagnated_ids
        summary["retryable"] = False
    intake_incomplete = bool(
        (intake_classified is not None and not intake_classified["complete"] and not scoring_ready)
        or (
            isinstance(repair_meta, dict)
            and repair_meta.get("exam_intake_incomplete")
        )
    )
    manual_scoring = (
        not import_mode and scoring_ready and not failed_ids and not uncertain_ids
        and score_allocation["score_allocation_failed"]
    )
    if manual_scoring:
        summary.update(scoring_draft_available=True, outcome="partial", retryable=True)
    elif scoring_ready:
        summary.update(outcome="complete", retryable=False)
    if not manual_scoring and (
        failed_ids
        or uncertain_ids
        or bool(score_allocation["score_allocation_pending"])
        or intake_incomplete
    ):
        if (
            sync_to_question_bank
            and intake_classified is None
            and analysis_artifact is not None
            and source_record is not None
            and question_bank_db_path is not None
            and tagging_ai_service_factory is not None
            and taxonomy_governance is not None
        ):
            resolved_data_root = (
                Path(data_root)
                if data_root is not None
                else _infer_data_root(Path(db.db_path))
            )
            intake_asset_overrides: list[dict[str, Any]] | None = None
            asset_overrides_blocked = False
            try:
                intake_asset_overrides = _resolve_intake_asset_overrides(
                    source_service,
                    source_record,
                    asset_decisions,
                )
            except (ConfigSourceError, ValueError):
                LOGGER.exception(
                    "Failed to resolve asset decision overrides "
                    "for session_id=%s",
                    session_id,
                )
                asset_overrides_blocked = True
            if asset_overrides_blocked:
                summary["question_bank_sync_state"] = "blocked"
                summary["question_bank_sync_error"] = (
                    "图片归属决定已失效，试卷未写入题库；"
                    "请回到复核页重新确认图片归属后重新提交。"
                )
            else:
                try:
                    intake_result = question_bank_intake_runner(
                        context=context,
                        session_id=session_id,
                        artifact=intake_artifact or analysis_artifact,
                        source_filename=source_record.safe_filename,
                        source_content=source_record.private_source_bytes,
                        source_record=source_record,
                        question_bank_db_path=Path(question_bank_db_path),
                        data_root=resolved_data_root,
                        ai_service_factory=tagging_ai_service_factory,
                        taxonomy_governance=taxonomy_governance,
                        asset_overrides=intake_asset_overrides,
                        type_overrides=_intake_type_overrides(confirmed_blocks),
                        confirmed_duplicates=_intake_confirmed_duplicates(decisions),
                    )
                except JobCancellationRequested:
                    raise
                except Exception:
                    summary["question_bank_sync_state"] = "intake_failed"
                    summary["question_bank_sync_error"] = (
                        "题目分析结果已保留，但试卷暂时没有写入题库；"
                        "评分依据草稿已保留，重试时会按原来源继续收敛。"
                    )
                else:
                    # The intake has already adopted questions; persist the
                    # classified intake (with intake_question_ids) so the
                    # session state reflects the partial import and
                    # duplicate previews can mark this exam's own questions
                    # as same-session before publish.
                    classified = classify_intake_result(intake_result)
                    classified["intake_question_ids"] = (
                        _intake_question_ids_from_result(intake_result))
                    if not targeted_mode:
                        persist_intake_result(db, session_id, classified)
                    imported_count = max(
                        0,
                        int(intake_result.get("imported_count") or 0),
                    )
                    tagged_count = max(
                        0,
                        int(intake_result.get("tagged_count") or 0),
                    )
                    evidence_count = max(
                        0,
                        int(intake_result.get("evidence_count") or 0),
                    )
                    summary.update(
                        {
                            "question_bank_sync_state": (
                                "ready_for_config_link"
                                if str(intake_result.get("outcome") or "")
                                == "complete"
                                else "partial"
                            ),
                            "question_bank_imported_count": imported_count,
                            "question_bank_tagged_count": tagged_count,
                            "question_bank_evidence_count": evidence_count,
                            "question_bank_failed_count": max(
                                0,
                                int(intake_result.get("failed_count") or 0),
                            ),
                            "question_bank_config_link_pending": True,
                        }
                    )
        checkpoint(payload)
        return summary

    if intake_classified is None or (not scoring_ready and not intake_classified["complete"]) or question_bank_db_path is None:
        raise ValueError("本次入库尚未完成，无法发布评分依据。")

    adopted = [
        {key: item[key] for key in ("source_question_ref", "question_id", "evidence_status", "source_evidence_version_id")
         if key in item}
        for item in intake_classified["adoption_results"]
    ]
    if manual_scoring:
        # Validate the rubric and pin the adopted versions before a teacher edits the draft.
        _, versions, _ = _prepare_intake_publication(
            copy.deepcopy(payload), adopted, compose_bundle,
            question_bank_db_path=Path(question_bank_db_path), data_root=resolved_data_root,
            session_id=session_id, job_id=context.job_id, previous_snapshot=None,
        )
        for row in adopted:
            row["source_evidence_version_id"] = versions[row["source_question_ref"]]
        for row in intake_result["adoption_results"]:
            row["source_evidence_version_id"] = versions[row["source_question_ref"]]
    if scoring_ready:
        summary["classification_deferred"] = True
        payload["_classification_intake"] = intake_result
    payload.setdefault("meta", {})["scoring_draft" if manual_scoring else "config_publication"] = {
        "artifact_hash": artifact.content_hash,
        "adopted": adopted,
        "summary": summary,
    }
    checkpoint(payload)
    if manual_scoring:
        summary["classification_running"] = True
        context.report(0.81, "question_bank_links", "本场赋分可填写，正在补分类", result=summary)
    else:
        summary = _publish_config_generation(
            context=context, db=db, upload_config_dir=upload_config_dir,
            data_root=data_root, mapping_output_dir=mapping_output_dir,
            question_bank_db_path=question_bank_db_path, session_id=session_id,
            inputs=inputs, source_service=source_service, source_id=source_id,
            source_revision=source_revision, payload=payload, bundle=compose_bundle,
            finish_job=not scoring_ready,
        )
    if not scoring_ready:
        return summary
    versions = {row["source_question_ref"]: row.get("source_evidence_version_id") for row in adopted}
    for row in intake_result["adoption_results"]:
        row["source_evidence_version_id"] = versions[row["source_question_ref"]]
    return _complete_exam_classification(
        context=context, session_id=session_id, summary=summary, intake_result=intake_result,
        upload_config_dir=upload_config_dir, question_bank_db_path=question_bank_db_path,
        data_root=resolved_data_root, taxonomy_governance=taxonomy_governance,
        source_questions=sources, link_runner=link_runner, link_gateway_factory=link_gateway_factory, scoring_payload=payload,
    )


def _publish_config_generation(
    *,
    context: JobContext,
    db: GradingRepositoryAccess,
    upload_config_dir: Path,
    data_root: Path | None,
    mapping_output_dir: Path | None,
    question_bank_db_path: Path,
    session_id: int,
    inputs: Mapping[str, Any],
    source_service: ConfigSourceService | None,
    source_id: str,
    source_revision: str,
    payload: dict[str, Any],
    bundle: DeferredCombinedAnalysisBundle,
    finish_job: bool = True,
) -> dict[str, object]:
    prepared = _prepared_generation_publication(payload)
    assert prepared is not None
    summary = dict(prepared["summary"])
    expected_rubric_path = str(inputs.get("expected_rubric_path") or "")
    expected_answer_key_path = str(inputs.get("expected_answer_key_path") or "")
    from backend.score_import.context import is_import_session_data_root
    from question_bank.services.question_projection import read_model_write_batch

    import_mode = is_import_session_data_root(data_root, session_id)
    targeted_mode = bool(inputs.get("regenerate_question_ids"))
    publication: PublishedConfig | None = None
    archived: ArchivedSourcePaper | None = None
    resolved_data_root = (
        Path(data_root)
        if data_root is not None
        else _infer_data_root(Path(db.db_path))
    )
    resolved_mapping_output_dir = (
        Path(mapping_output_dir)
        if mapping_output_dir is not None
        else resolved_data_root / "templates"
    )
    with session_config_lock(Path(upload_config_dir), session_id):
        current_session = db.sessions.get_grading_session(session_id)
        if (
            current_session is None
            or bool(int(current_session.get("is_deleted") or 0))
            or str(current_session.get("rubric_path") or "")
            != expected_rubric_path
            or str(current_session.get("answer_key_path") or "")
            != expected_answer_key_path
        ):
            raise ValueError("session config changed while generation was running")
        config_root = _infer_data_root(Path(db.db_path))
        if targeted_mode and config_revision(current_session, data_root=config_root) != inputs.get("expected_revision"):
            raise ValueError("session config changed before regeneration publication")
        final_source: ConfigSourceRecord | None = None
        if source_service is not None:
            final_source = source_service.load_for_generation(
                session_id=session_id,
                source_id=source_id,
                source_revision=source_revision,
            )
        context.raise_if_cancelled()
        archive_guard = (
            source_archive_sha_lock(
                content=final_source.private_source_bytes,
                data_root=resolved_data_root,
            )
            if final_source is not None
            else nullcontext()
        )
        link_service = SourceQuestionLinkService(Path(question_bank_db_path))
        link_changes = []
        bound = False
        with archive_guard:
            try:
                previous_snapshot = load_snapshot(Path(upload_config_dir), session_id)
                snapshot, versions, adopted_questions = _prepare_intake_publication(
                    payload, prepared["adopted"], bundle,
                    question_bank_db_path=Path(question_bank_db_path), data_root=resolved_data_root,
                    session_id=session_id, job_id=context.job_id, previous_snapshot=previous_snapshot,
                )
                for row in prepared["adopted"]:
                    row["source_evidence_version_id"] = versions[row["source_question_ref"]]
                if not finish_job:
                    for row in payload["_classification_intake"]["adoption_results"]:
                        row["source_evidence_version_id"] = versions[row["source_question_ref"]]
                    _write_json_atomic(_draft_path(upload_config_dir, context.job_id), payload)
                if final_source is not None:
                    archived = archive_source_bytes(
                        filename=final_source.safe_filename,
                        content=final_source.private_source_bytes,
                        data_root=resolved_data_root,
                    )
                context.raise_if_cancelled()
                publication = publish_generated_config(
                    Path(upload_config_dir),
                    payload,
                    job_id=context.job_id,
                    preserve_scores=(
                        targeted_mode or import_mode or prepared.get("teacher_confirmed") is True
                        or payload["meta"].get("score_allocation_mode") == SOURCE_OR_MODEL_SCORE_ALLOCATION
                    ),
                    allow_unknown_scores=import_mode,
                )
                context.raise_if_cancelled()
                revision = config_revision({
                    "id": session_id, "rubric_path": str(publication.rubric_path),
                    "answer_key_path": str(publication.answer_key_path),
                }, data_root=_infer_data_root(Path(db.db_path)))
                with read_model_write_batch(Path(question_bank_db_path), resolved_data_root):
                    link_result = link_service.confirm_imported_questions_for_session(
                        grading_session_id=session_id,
                        source_questions=(
                            {"question_id": ref, "bank_question_id": entry["bank_question_id"]}
                            for ref, entry in adopted_questions.items()
                        ),
                        imported_bank_questions=({"id": entry["bank_question_id"]} for entry in adopted_questions.values()),
                        sync_job_id=context.job_id,
                        sync_config_revision=revision,
                        preserve_existing_confirmed=True,
                    )
                link_changes = link_result["_rollback_changes"]
                confirmed_links = {
                    str(link["source_question_id"]): int(link["bank_question_id"])
                    for link in link_service.list_links(session_id) if link["status"] == "confirmed"
                }
                if any(confirmed_links.get(ref) != entry["bank_question_id"]
                       for ref, entry in adopted_questions.items()):
                    raise ValueError("本次入库题目与本场已确认的题库题不一致，评分依据未发布。")
                linked_count = sum(
                    question["question_id"] in confirmed_links
                    for question in payload["rubric"]["questions"]
                )
                summary["question_bank_sync_state"] = "ready"
                summary["question_bank_linked_count"] = linked_count
                summary["question_bank_unresolved_question_ids"] = []
                stage_snapshot_publication(
                    Path(upload_config_dir), session_id, Path(db.db_path),
                    previous=previous_snapshot, candidate=snapshot, versions=versions,
                    operations={ref: f"generation:{context.job_id}" for ref in versions},
                )
                context.report(0.98, "config_generation", "binding")
                context.raise_if_cancelled()
                bound = context.store.finish_config_generation_and_bind(
                    context.job_id,
                    session_id=session_id,
                    expected_rubric_path=expected_rubric_path,
                    expected_answer_key_path=expected_answer_key_path,
                    rubric_path=str(publication.rubric_path),
                    answer_key_path=str(publication.answer_key_path),
                    source_paper_path=(archived.stored_path if archived else None),
                    source_paper_sha256=(archived.sha256 if archived else None),
                    question_bank_sync_details={
                        INTAKE_REQUIRED_KEY: True, "intake_category": "complete",
                        "job_id": context.job_id, "config_revision": revision,
                        "source_paper_sha256": archived.sha256 if archived else "",
                        "linked_count": linked_count, "unresolved_question_ids": [],
                        "classification_pending_source_refs": summary.get("classification_pending_source_refs", []),
                    },
                    scoring_parent_job_id=(context.payload.get("source_job_id")
                                           if context.payload.get("scoring_candidate_id") else None),
                    result=summary,
                )
                if not bound:
                    context.raise_if_cancelled()
                    raise ValueError(
                        "session config changed while generation was running"
                    )
                _refresh_mapping_and_finalize_job(
                    db=db,
                    session_id=session_id,
                    store=context.store,
                    job_id=context.job_id,
                    mapping_output_dir=resolved_mapping_output_dir,
                    summary=summary,
                    finish_job=finish_job,
                )
            except BaseException:
                if not bound and link_changes:
                    try:
                        link_service.rollback_imported_question_links(
                            grading_session_id=session_id, sync_job_id=context.job_id, changes=link_changes,
                        )
                    except Exception:
                        LOGGER.exception("Could not roll back intake links for session_id=%s", session_id)
                if publication is not None:
                    created = {str(path): path for path in publication.created_paths}
                    referenced = context.store.referenced_config_paths(set(created))
                    remove_published_config(
                        Path(upload_config_dir),
                        tuple(
                            path
                            for value, path in created.items()
                            if value not in referenced
                        ),
                    )
                if archived is not None and not archived.reused:
                    referenced_archives = context.store.referenced_source_paper_paths(
                        {archived.stored_path}
                    )
                    if archived.stored_path not in referenced_archives:
                        try:
                            from backend.files.storage_ledger import track_storage_files
                            with track_storage_files(archived.physical_path):
                                archived.physical_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                raise
    return summary


def _resolve_intake_asset_overrides(
    source_service: ConfigSourceService | None,
    source_record: ConfigSourceRecord,
    asset_decisions: Sequence[AmbiguousAssetDecision],
) -> list[dict[str, Any]] | None:
    if source_service is None or not asset_decisions:
        return None
    return list(
        source_service.resolve_asset_decision_overrides(
            source_record,
            asset_decisions,
        )
    )


def _intake_confirmed_duplicates(
    decisions: Sequence[QuestionDecision],
) -> dict[str, int | None]:
    """Map confirmed same questions to bank IDs and confirmed different questions to None."""
    confirmed: dict[str, int | None] = {}
    for decision in decisions or ():
        number = _normalize_question_number(decision.question_id)
        if not number:
            continue
        if decision.bank_match == "different":
            confirmed[number] = None
        elif decision.bank_match == "same" and decision.bank_question_id:
            confirmed[number] = int(decision.bank_question_id)
    return confirmed


def _intake_type_overrides(
    confirmed_blocks: list[dict[str, Any]],
) -> dict[str, str]:
    """Keep explicit teacher decisions, including before older checkpoints had a resolved type."""
    overrides: dict[str, str] = {}
    for block in confirmed_blocks:
        if not isinstance(block, dict) or block.get("question_type_confirmed") is not True:
            continue
        number = _normalize_question_number(block.get("question_id"))
        question_type = question_type_from_rubric(block.get("question_type"), include_subtype=True)
        if number and question_type:
            overrides[number] = question_type
    return overrides


def _intake_question_ids_from_result(
    intake_result: Mapping[str, Any],
) -> list[int]:
    ids = {
        int(item["question_id"])
        for item in (intake_result.get("adoption_results") or [])
        if isinstance(item, dict) and int(item.get("question_id") or 0) > 0
    }
    for item in (intake_result.get("failures") or []):
        if isinstance(item, dict) and int(item.get("question_id") or 0) > 0:
            ids.add(int(item["question_id"]))
    for item in (intake_result.get("failed_question_ids") or []):
        if int(item or 0) > 0:
            ids.add(int(item))
    # imported_question_ids covers every question this intake wrote,
    # including needs-analysis placeholders for un-analysed items.
    for item in (intake_result.get("imported_question_ids") or []):
        if int(item or 0) > 0:
            ids.add(int(item))
    return sorted(ids)


def _run_exam_paper_intake(
    *,
    context: JobContext,
    session_id: int,
    analysis_artifact: DeferredAnalysisArtifact | None,
    source_record: ConfigSourceRecord | None,
    question_bank_db_path: Path | None,
    data_root: Path,
    tagging_ai_service_factory: Callable[[], Any] | None,
    taxonomy_governance: Any | None,
    question_bank_intake_runner: Callable[..., dict[str, object]] | None,
    source_service: ConfigSourceService | None = None,
    asset_decisions: Sequence[AmbiguousAssetDecision] = (),
    type_overrides: Mapping[str, str] | None = None,
    confirmed_duplicates: Mapping[str, int | None] | None = None,
) -> dict[str, Any]:
    if (
        analysis_artifact is None
        or source_record is None
        or question_bank_db_path is None
        or tagging_ai_service_factory is None
        or taxonomy_governance is None
    ):
        return {"outcome": "failed", "failure_code": "intake_inputs_missing", "retryable": True}
    resolved_data_root = Path(data_root)
    try:
        asset_overrides = _resolve_intake_asset_overrides(
            source_service,
            source_record,
            asset_decisions,
        )
    except (ConfigSourceError, ValueError):
        LOGGER.exception(
            "Failed to resolve asset decision overrides for session_id=%s",
            session_id,
        )
        return {"outcome": "failed", "failure_code": "asset_decisions_stale", "retryable": True,
                "intake_message": "图片归属决定已失效，试卷未写入题库；请回到复核页重新确认后提交。"}
    intake_runner = question_bank_intake_runner or run_deferred_question_bank_intake
    context.report(0.72, "question_bank_intake", "正在把分析结果写入题库判定点")
    try:
        return intake_runner(
            context=context,
            session_id=session_id,
            artifact=analysis_artifact,
            source_filename=source_record.safe_filename,
            source_content=source_record.private_source_bytes,
            source_record=source_record,
            question_bank_db_path=Path(question_bank_db_path),
            data_root=resolved_data_root,
            ai_service_factory=tagging_ai_service_factory,
            taxonomy_governance=taxonomy_governance,
            asset_overrides=asset_overrides,
            type_overrides=type_overrides,
            confirmed_duplicates=confirmed_duplicates,
        )
    except JobCancellationRequested:
        raise
    except Exception as exc:
        LOGGER.warning("Exam intake failed for session_id=%s (%s)", session_id, type(exc).__name__)
        return {"outcome": "failed", "failure_code": "intake_failed", "retryable": True,
                "intake_message": f"本地入库失败（{type(exc).__name__}）。分析结果已保留，可以继续保存入库资料。"}


def _retain_interrupted_classification(summary, intake_result):
    if not summary.get("classification_pending_source_refs"):
        summary["classification_pending_source_refs"] = list(dict.fromkeys(
            row["source_question_ref"] for row in intake_result.get("adoption_results", ())))


def _pending_classification_receipts(archive, job_ids, pending, knowledge):
    """Keep paid returns separate from the set of questions eligible for a new send."""
    received, unknown = set(), set()
    for job_id in job_ids:
        for request_id, reference in archive.link_requests(job_id).items():
            if not request_id.startswith(("knowledge_link:", "intake-completion:")):
                continue
            scope = knowledge if request_id.startswith("knowledge_link:") else pending
            remaining = scope.intersection(map(int, reference["question_sources"]))
            if not remaining:
                continue
            record = archive.load_link_return(job_id, reference)
            state = archive.state(record)
            if state == "received":
                received.update(remaining.difference(map(int, record.get("applied_members", ()))))
            elif state == "outcome_unknown" and request_id.startswith("intake-completion:"):
                unknown.update(remaining)
    return received, unknown


def _classify_exam_paper_intake(
    *, context: JobContext, session_id: int, intake_result: dict[str, Any],
    question_bank_db_path: Path, data_root: Path, taxonomy_governance: Any,
    source_questions: Sequence[ConfigQuestionAnalysisSource],
    link_runner: Callable[..., dict[str, object]] | None,
    link_gateway_factory: Callable[[], Any] | None,
) -> dict[str, Any]:
    resolved_data_root = Path(data_root)
    from question_bank.services.repair_preview import intake_link_plan, missing_link_question_ids
    from question_bank.training_criteria.repository import AnalysisResponseArchive
    from backend.jobs.question_bank_repair import run_missing_link_requests
    adoption_results = list(intake_result.get("adoption_results") or [])
    saved_ids = sorted({int(item['question_id']) for item in adoption_results
        if item.get('evidence_status') in {'succeeded', 'needs_taxonomy_review', 'reused'}
        and item.get('criteria_status') in {'succeeded', 'not_requested', 'reused'}})
    evaluated = _refresh_intake_link_completion(
        question_bank_db_path=question_bank_db_path, data_root=resolved_data_root,
        intake_result=intake_result, adoption_results=adoption_results,
    )
    link_items = evaluated["completion"].get("enrichment", [])
    link_ids = missing_link_question_ids(link_items)
    authorization = context.payload.get("link_authorization")
    local_only = context.payload.get("local_only") is True
    source_job_id = context.payload.get("source_job_id")
    # A saved-but-unapplied B/六册 return can be blocked for new requests.
    # Free recovery needs its own pending ids, independent of paid eligibility.
    recovery_ids = saved_ids
    archive = AnalysisResponseArchive(resolved_data_root)
    receipt_jobs = [context.job_id]
    link_outcome = {}
    unsent_ids = set()
    interrupted = set()
    invalid = set()
    held_ids: set[int] = set()
    confirmed_ids = set((authorization or {}).get('uncertain_question_ids') or ())
    authorized_scope = set(saved_ids)
    if isinstance(source_job_id, int) and source_job_id > 0:
        from backend.jobs.knowledge_link_job import recover_knowledge_links
        from question_bank.services.intake_classification import recover_completion
        latest_receipts: dict[int, tuple[int, str]] = {}
        source_job = context.store.get_job(source_job_id)
        if local_only and source_job is not None:
            unsent_ids.update(exam_classification_result(source_job, context.store).get('intake_link_question_ids') or ())
        if local_only and authorization and source_job is not None:
            pending_ids = set(exam_classification_result(source_job, context.store).get('intake_link_question_ids') or ())
            authorized_scope = confirmed_ids or pending_ids
            if authorization.get('include_pending_links') is True:
                authorized_scope = confirmed_ids | pending_ids
        while (
            source_job is not None
            and source_job.job_type == "config_generation"
            and source_job.payload.get("session_id") == session_id
            and source_job.payload.get("input_id") == context.payload.get("input_id")
        ):
            context.raise_if_cancelled()
            receipt_jobs.append(source_job.id)
            try:
                receipts = archive.link_requests(source_job.id)
                for request_id, reference in receipts.items():
                    if request_id.startswith('knowledge_link:') and set(map(int, reference['question_sources'])) & set(saved_ids):
                        record = archive.load_link_return(source_job.id, reference)
                        state = archive.state(record)
                        if (state == 'outcome_unknown' or (state == 'received' and
                                record.get('request', {}).get('confirmed_retry_job_id'))
                                or (state == 'applied' and record.get('confirmed_retry_job_id'))):
                            for qid in map(int, reference['question_sources']):
                                entry = (int(record.get('created_at_ns') or 0), state)
                                if qid not in latest_receipts or entry > latest_receipts[qid]:
                                    latest_receipts[qid] = entry
                if receipts and recovery_ids and local_only:
                    recover_knowledge_links(
                        context=replace(context, payload={**context.payload, "question_ids": recovery_ids}),
                        source_job_id=source_job.id, question_bank_db_path=Path(question_bank_db_path),
                        data_root=resolved_data_root, taxonomy_governance=taxonomy_governance,
                    )
                    restored = recover_completion(
                        Path(question_bank_db_path), resolved_data_root, recovery_ids,
                        source_job_id=source_job.id, taxonomy_governance=taxonomy_governance,
                    )
                    invalid.update(row['question_id'] for row in restored['remaining'] if row.get('state') == 'invalid')
                    evaluated = _refresh_intake_link_completion(
                        question_bank_db_path=Path(question_bank_db_path), data_root=resolved_data_root,
                        intake_result=intake_result, adoption_results=adoption_results,
                    )
                    link_items = evaluated["completion"].get("enrichment", [])
                    link_ids = missing_link_question_ids(link_items)
            except JobCancellationRequested:
                raise
            except Exception:
                LOGGER.exception("Could not receive saved intake links from job_id=%s", source_job.id)
                # An unreadable original receipt cannot authorize a fresh paid send.
                authorized_scope.clear()
                interrupted.update(recovery_ids)
            parent_id = source_job.payload.get("source_job_id")
            if not isinstance(parent_id, int) or not 0 < parent_id < source_job.id:
                break
            source_job = context.store.get_job(parent_id)
        held_ids.update(qid for qid, (_, state) in latest_receipts.items() if state == 'outcome_unknown')
    pinned = defaultdict(set)
    for row in adoption_results:
        if row.get("source_evidence_version_id"):
            pinned[row["question_id"]].add(row["source_evidence_version_id"])
    current = {item["id"]: item.get("evidence_version_id") for item in link_items}
    send_ids = [qid for qid in link_ids if qid in authorized_scope and (qid not in held_ids or qid in confirmed_ids)
                and (qid not in pinned or pinned[qid] == {current.get(qid)})]
    if (
        send_ids
        and link_runner is not None
        and link_gateway_factory is not None
        and isinstance(authorization, dict)
        and authorization.get("confirmed") is True
    ):
        context.report(0.82, "question_bank_links", "正在补关联与缺项分类")
        try:
            # Old bank records can keep the whole PDF crop. For this import the
            # model reads the material attached to the successfully adopted question.
            pdf_material = {s.source_question_ref: s.question for s in source_questions
                            if s.question.original_pdf_answer_crop}
            source_materials = {item["question_id"]: pdf_material[item["source_question_ref"]]
                                for item in adoption_results if item["question_id"] in link_ids
                                and item.get("source_question_ref") in pdf_material}
            link_outcome = run_missing_link_requests(
                context=context,
                question_bank_db_path=Path(question_bank_db_path),
                data_root=resolved_data_root,
                link_runner=link_runner,
                link_gateway_factory=link_gateway_factory,
                taxonomy_governance=taxonomy_governance,
                items=link_items,
                link_ids=send_ids,
                source_materials=source_materials,
                expected_versions={qid: current[qid] for qid in send_ids if qid in pinned},
                authorization={
                    **({"uncertain_question_ids": sorted(confirmed_ids)} if confirmed_ids else {}),
                    "retry_uncertain_once": authorization.get("retry_uncertain_once") is True,
                    "retry_timeouts_twice": authorization.get("retry_timeouts_twice") is True,
                    "request_limit": int(authorization.get("request_limit") or 0),
                    "confirmed": True,
                    "completion_version": 1,
                    "classification_request_limit": int(
                        authorization.get("classification_request_limit") or 0
                    ),
                },
            ) or {}
            unsent_ids.difference_update(send_ids)
            held_ids.difference_update(link_outcome.get("received_resend_question_ids") or ())
            held_ids.update(link_outcome.get("uncertain_question_ids") or ())
            evaluated = _refresh_intake_link_completion(
                question_bank_db_path=question_bank_db_path, data_root=resolved_data_root,
                intake_result=intake_result, adoption_results=adoption_results,
            )
            link_items = evaluated["completion"].get("enrichment", [])
        except JobCancellationRequested:
            raise
        except Exception:
            interrupted.update(send_ids)
            LOGGER.exception(
                "knowledge-link step failed for session_id=%s", session_id
            )
    # Enrichment changes neither the frozen grading criteria nor the admission decision.
    classified = _exam_intake_status(intake_result)
    classified["intake_question_notes"] = [
        {'question_id': row['source_question_ref'], 'kind': 'required', 'reason': row['completeness_error']}
        for row in adoption_results if row.get('completeness_error')
    ]
    followup = link_outcome.get("classification_completion") or {}
    for outcome in (link_outcome, followup):
        unsent_ids.update(outcome.get("not_sent") or ())
    # A later successful receipt (including a six-volume match) can resolve
    # an earlier missing reply. Never offer it for a second paid send.
    pending = {item["id"] for item in link_items}
    knowledge = {item["id"] for item in link_items if "knowledge_points" in item["missing"]}
    received, unknown = _pending_classification_receipts(archive, receipt_jobs, pending, knowledge)
    invalid.update(followup.get("invalid_question_ids") or ())
    held = (held_ids & knowledge) - received
    uncertain = (unknown | set(followup.get("uncertain_question_ids") or ())) & pending
    unsent = sorted((unsent_ids & pending) - received - uncertain - held - interrupted - invalid)
    if unsent:
        classified["intake_link_question_ids"] = unsent
        classified["intake_link_plan"] = intake_link_plan(len(unsent))
        classified["intake_link_source_refs"] = [row["source_question_ref"] for row in adoption_results
                                                 if row["question_id"] in unsent]
    if held:
        classified["intake_uncertain_link_question_ids"] = sorted(held)
        classified["intake_uncertain_link_plan"] = intake_link_plan(len(held))
    for row in adoption_results:
        qid, ref = row["question_id"], row["source_question_ref"]
        if qid in invalid:
            kind, reason = "invalid", "分类返回未通过核对，原记录已保留。"
        elif qid in received and qid in pending:
            kind, reason = "saved", "分类返回已保存在本机，可免费核对。"
        elif qid in uncertain or qid in held:
            kind, reason = "uncertain", "分类请求结果未知，重发可能重复计费。"
        elif qid in unsent:
            kind, reason = "unsent", "分类请求尚未发送。"
        elif qid in interrupted:
            kind, reason = "interrupted", "分类中断，可免费核对本机记录。"
        else:
            continue
        classified["intake_question_notes"].append({"question_id": ref, "kind": kind, "reason": reason})
        if ref not in classified["classification_pending_source_refs"]:
            classified["classification_pending_source_refs"].append(ref)
    return classified


def _has_pending_first_pass_fields(adoption: Mapping[str, Any]) -> bool:
    fields = set(adoption.get("classification_pending_fields") or [])
    if adoption.get("intake_complete") is True:
        return False
    return bool(fields)


def _exam_intake_status(intake_result: dict[str, Any]) -> dict[str, Any]:
    classified = classify_intake_result(intake_result)
    classified["adoption_results"] = adopted = list(intake_result.get("adoption_results") or ())
    classified["intake_question_ids"] = _intake_question_ids_from_result(intake_result)
    failed_ids = set(intake_result.get("failed_question_ids") or ())
    classified["exam_intake_failed_source_refs"] = list(dict.fromkeys([
        *(row["source_question_ref"] for row in adopted if row["question_id"] in failed_ids),
        *(intake_result.get("unresolved_question_ids") or ()),
    ]))
    classified["classification_pending_source_refs"] = list(dict.fromkeys([
        *classified["exam_intake_failed_source_refs"],
        *(row["source_question_ref"] for row in adopted if _has_pending_first_pass_fields(row)),
    ]))
    if intake_result.get("intake_message"):
        classified["message"] = intake_result["intake_message"]
    return classified


def _complete_exam_classification(
    *, context: JobContext, session_id: int, summary: dict[str, Any], intake_result: dict[str, Any],
    upload_config_dir: Path, question_bank_db_path: Path, data_root: Path, taxonomy_governance: Any,
    source_questions: Sequence[ConfigQuestionAnalysisSource],
    link_runner: Callable[..., dict[str, object]] | None,
    link_gateway_factory: Callable[[], Any] | None, scoring_payload: dict[str, Any],
) -> dict[str, Any]:
    try:
        classified = _classify_exam_paper_intake(
            context=context, session_id=session_id, intake_result=intake_result,
            question_bank_db_path=question_bank_db_path, data_root=data_root,
            taxonomy_governance=taxonomy_governance, source_questions=source_questions,
            link_runner=link_runner, link_gateway_factory=link_gateway_factory,
        )
        _apply_intake_summary(summary, classified)
        summary["classification_pending_source_refs"] = classified["classification_pending_source_refs"]
        _refresh_saved_exam_links(upload_config_dir, session_id, question_bank_db_path, data_root,
                                  classified["adoption_results"])
    except JobCancellationRequested:
        _retain_interrupted_classification(summary, intake_result)
        summary["exam_intake_error"] = "已停止补分类，已保存的评分资料可继续使用。"
    except Exception:
        _retain_interrupted_classification(summary, intake_result)
        LOGGER.exception("Could not complete classification for session_id=%s", session_id)
        summary["exam_intake_error"] = "补分类尚未完成，已保存的评分资料可继续使用。"
    summary["classification_running"] = False
    summary["outcome"] = "complete" if summary.get("config_saved") else "partial"
    summary["retryable"] = False
    if summary.get("config_saved"):
        summary["question_bank_sync_state"] = "ready"
    summary.pop("questions", None)
    summary["questions"] = project_question_states(
        [row["source_question_ref"] for row in intake_result["adoption_results"]],
        scoring_payload, job_status="succeeded", result=summary,
    )
    with session_config_lock(upload_config_dir, session_id):
        current = context.store.get_job(context.job_id)
        if current is not None and current.result.get("config_saved") is True:
            summary.update({key: current.result[key] for key in (
                "config_saved", "scoring_draft_available", "score_allocation_pending",
                "score_allocation_failed", "score_allocation_error", "score_allocation_failure_category",
            ) if key in current.result})
            summary.update(outcome="complete", question_bank_sync_state="ready")
        context.store.finish(context.job_id, "succeeded", result=summary)
    return summary


def exam_classification_result(job: JobRecord, store: JobStore) -> dict[str, Any]:
    if not job.payload.get("scoring_candidate_id"):
        return job.result
    parent = store.get_job(int(job.payload["source_job_id"]))
    if parent is None or not parent.result.get("classification_deferred"):
        return job.result
    keys = {key for key in parent.result
            if key == "questions" or key.startswith(("classification_", "exam_intake_", "intake_"))}
    return {**job.result, **{key: parent.result[key] for key in keys if key != "classification_running"}}


def _resume_exam_classification(
    *, context: JobContext, source_job: JobRecord, session_id: int,
    upload_config_dir: Path, data_root: Path, question_bank_db_path: Path | None, taxonomy_governance: Any,
    link_runner: Callable[..., dict[str, object]] | None, link_gateway_factory: Callable[[], Any] | None,
) -> dict[str, Any]:
    previous_result = exam_classification_result(source_job, context.store)
    if not can_resume_exam_classification(previous_result) or question_bank_db_path is None:
        raise ValueError("本场没有待核对的补分类记录。")
    prior = source_job
    while True:
        payload = read_config_generation_draft(upload_config_dir, prior.id)
        intake_result = (payload or {}).get("_classification_intake")
        if isinstance(intake_result, dict):
            break
        parent_id = prior.payload.get("source_job_id")
        parent = context.store.get_job(parent_id) if isinstance(parent_id, int) and 0 < parent_id < prior.id else None
        if (parent is None or parent.job_type != "config_generation"
                or parent.payload.get("session_id") != session_id
                or parent.payload.get("input_id") != source_job.payload.get("input_id")):
            break
        prior = parent
    if payload is None or not isinstance(intake_result, dict):
        raise ValueError("本场补分类记录不可用，已保存的评分依据可继续使用。")
    source_questions = ()
    if context.payload.get("link_authorization"):
        inputs = load_config_generation_input(upload_config_dir, str(source_job.payload["input_id"]))
        service = ConfigSourceService(upload_config_dir)
        record = service.load_for_generation(session_id=session_id, source_id=inputs["source_id"],
                                             source_revision=inputs["source_revision"])
        if record.suffix == ".pdf":
            prepared = service.prepare_generation_input(
                record, [QuestionDecision(**d) for d in inputs["decisions"]], "batched",
                [AmbiguousAssetDecision(**d) for d in inputs.get("asset_decisions") or ()],
            )
            volume_id = inputs["curriculum_volume_id"]
            source_questions, _ = config_analysis_source_questions(
                prepared.confirmed_blocks, prepared.question_images,
                curriculum_volume_id=volume_id, volume=curriculum_volume(volume_id=volume_id) or {},
            )
    summary = {**previous_result, "classification_running": True}
    _write_json_atomic(_draft_path(upload_config_dir, context.job_id), payload)
    context.report(0.81, "question_bank_links", "正在核对补分类记录", result=summary)
    return _complete_exam_classification(
        context=context, session_id=session_id, summary=summary, intake_result=intake_result,
        upload_config_dir=upload_config_dir, question_bank_db_path=question_bank_db_path, data_root=data_root,
        taxonomy_governance=taxonomy_governance, source_questions=source_questions, link_runner=link_runner,
        link_gateway_factory=link_gateway_factory, scoring_payload=payload,
    )


def _refresh_saved_exam_links(upload_config_dir, session_id, bank_path, data_root, adopted):
    from question_bank.services.classification_publish import intake_descendant

    with session_config_lock(upload_config_dir, session_id):
        frozen = load_snapshot(upload_config_dir, session_id)
        if not frozen:
            return
        bindings = {row["source_question_ref"]: (row["question_id"], row.get("source_evidence_version_id"))
                    for row in adopted}
        entries = {ref: entry for ref, entry in frozen["questions"].items()
                   if entry.get("usable") and (entry.get("bank_question_id"), entry.get("source_evidence_version_id"))
                   == bindings.get(ref) and entry.get("source_evidence_version_id")}
        if not entries:
            return
        current = build_session_snapshot(
            bank_path, data_root=data_root,
            source_to_bank={ref: entry["bank_question_id"] for ref, entry in entries.items()},
            source_versions={ref: entry["source_evidence_version_id"] for ref, entry in entries.items()},
        )
        releases = {(current["questions"][ref].get("graph_release_id"), entry.get("graph_release_id"))
                    for ref, entry in entries.items()}
        compatible = {(new, old) for new, old in releases if not old or new == old}
        if releases - compatible:
            with connect(bank_path, data_root=data_root) as conn:
                compatible.update((new, old) for new, old in releases - compatible
                                  if new and intake_descendant(conn, new, old))
        changed = False
        for ref, entry in entries.items():
            updated = current["questions"][ref]
            if (not updated.get("usable") or not _same_intake_obligations(entry["evidence"], updated["evidence"])
                    or (updated["graph_release_id"], entry.get("graph_release_id")) not in compatible):
                continue
            for point_id, links in updated["links"].items():
                saved = entry["links"].get(point_id, [])
                existing = {(link["stable_key"], link["role"]) for link in saved}
                resolved = {(link["stable_key"], link["role"]): link for link in links
                            if link["resolution_status"] == "resolved" and link["weight"] > 0}
                # Only extend a frozen point. Copy the normalized weights together
                # so the original direct link does not retain its full weight.
                if existing < resolved.keys() and not any(link["source_kind"] == "teacher" for link in saved):
                    entry["links"][point_id] = list(resolved.values())
                    entry["graph_release_id"] = updated["graph_release_id"]
                    changed = True
        if changed:
            graph_ids = {q.get("graph_release_id") for q in frozen["questions"].values() if q.get("usable")}
            if len(graph_ids) == 1:
                frozen["graph_release_id"] = graph_ids.pop()
            _write_json_atomic(snapshot_path(upload_config_dir, session_id), frozen)


def _refresh_intake_link_completion(
    *, question_bank_db_path: Path, data_root: Path,
    intake_result: dict[str, Any], adoption_results: list[dict[str, Any]], allow_supplemental: bool = False,
) -> dict[str, Any]:
    evaluated = evaluate_intake_completion(
        allow_supplemental=allow_supplemental,
        question_bank_db_path=question_bank_db_path, data_root=data_root,
        adoption_results=adoption_results,
        requested_count=int(intake_result.get("requested_count") or 0),
        unresolved_link_count=len(intake_result.get("unresolved_question_ids") or []),
        taxonomy_retry_ids=list(intake_result.get("taxonomy_retry_question_ids") or []),
    )
    intake_result.update(
        {key: evaluated[key] for key in (
            "successful_question_ids", "failed_question_ids", "failed_count", "outcome", "retryable",
        )},
        failures=[
            failure for failure in intake_result.get("failures") or []
            if failure.get("reason_code") != "required_analysis_incomplete"
        ] + evaluated["completeness_failures"],
    )
    return evaluated


def _apply_intake_summary(
    summary: dict[str, object],
    classified: Mapping[str, Any],
) -> None:
    complete = bool(classified.get("complete"))
    summary["question_bank_sync_state"] = (
        "ready" if complete else str(classified.get("state") or "failed")
    )
    summary["exam_intake_complete"] = complete
    summary["exam_intake_category"] = str(classified.get("category") or "")
    summary["exam_intake_error"] = (
        "" if complete else str(classified.get("message") or "")
    )
    summary["exam_intake_failed_question_ids"] = list(
        classified.get("failed_question_ids") or []
    )
    summary["exam_intake_failed_source_refs"] = list(
        classified.get("exam_intake_failed_source_refs") or []
    )
    summary["intake_question_notes"] = list(classified.get("intake_question_notes") or [])
    summary["intake_uncertain_link_question_ids"] = list(classified.get("intake_uncertain_link_question_ids") or [])
    summary["intake_uncertain_link_plan"] = classified.get("intake_uncertain_link_plan")
    summary["intake_link_question_ids"] = list(classified.get("intake_link_question_ids") or [])
    summary["intake_link_plan"] = classified.get("intake_link_plan")
    summary["intake_link_source_refs"] = list(classified.get("intake_link_source_refs") or [])
    summary["exam_intake_retryable"] = bool(classified.get("retryable"))
    summary["question_bank_imported_count"] = int(
        classified.get("imported_count") or 0
    )
    summary["question_bank_tagged_count"] = int(classified.get("tagged_count") or 0)
    summary["question_bank_evidence_count"] = int(
        classified.get("criteria_count") or 0
    )
    if not complete:
        summary["outcome"] = (
            "partial" if int(classified.get("imported_count") or 0) > 0 else "failed"
        )
        summary["retryable"] = bool(classified.get("retryable"))
        summary["question_bank_sync_error"] = str(classified.get("message") or "")


def _prepare_intake_publication(
    payload: dict[str, Any],
    adoption_results: Sequence[Mapping[str, Any]],
    bundle: DeferredCombinedAnalysisBundle,
    *,
    question_bank_db_path: Path,
    data_root: Path,
    session_id: int,
    job_id: int,
    previous_snapshot: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, str], dict[str, Any]]:
    adoption = {item["source_question_ref"]: item for item in adoption_results}
    refs = {item.source_question_ref for item in bundle.items}
    if not refs or adoption.keys() != refs:
        raise ValueError("本次评分依据缺少对应的入库题目。")
    stored_versions = {
        ref: str(item.get("source_evidence_version_id") or "")
        for ref, item in adoption.items() if item.get("source_evidence_version_id") or item["evidence_status"] != "reused"
    }
    if not all(stored_versions.values()):
        raise ValueError("本次评分依据缺少对应的入库判定版本。")
    snapshot = build_session_snapshot(
        question_bank_db_path, data_root=data_root,
        source_to_bank={ref: int(item["question_id"]) for ref, item in adoption.items()},
        source_versions=stored_versions,
    )
    updated = snapshot["questions"]
    versions = {}
    for item in bundle.items:
        ref = item.source_question_ref
        entry = updated[ref]
        if not entry["usable"] or not _same_intake_obligations(
            item.solution_evidence.to_dict(), entry["evidence"],
        ):
            raise ValueError(f"{ref} 的本次判定资料无法与评分依据对应。")
        versions[ref] = entry["source_evidence_version_id"]

    rubric = payload["rubric"]
    changed_questions = [q for q in rubric["questions"] if q["question_id"] in refs]
    scoped_rubric = {"questions": changed_questions}
    annotate_rubric_payload(scoped_rubric, snapshot, session_id, answer_key=payload["answer_key"])
    if len(changed_questions) != len(refs) or validate_rubric_evidence_coverage(scoped_rubric, snapshot):
        raise ValueError("本次生成的评分步骤与入库判定点无法对应，评分依据未发布。")
    for question in changed_questions:
        question["evidence_edit_operation_id"] = f"generation:{job_id}"
    for question in payload["answer_key"]["questions"]:
        ref = question["question_id"]
        if ref in versions:
            question["source_evidence_version_id"] = versions[ref]

    old_questions = (previous_snapshot or {}).get("questions") or {}
    published_refs = {q["question_id"] for q in rubric["questions"]}
    snapshot["questions"] = {
        **{ref: entry for ref, entry in old_questions.items() if ref in published_refs},
        **updated,
    }
    return snapshot, versions, updated


def _same_intake_obligations(source: Mapping[str, Any], stored: Mapping[str, Any]) -> bool:
    def without_links(evidence):
        return [
            {**part, "evidence_points": [
                {key: value for key, value in point.items() if key != "fine_term_links"}
                for point in part["evidence_points"]
            ]}
            for part in evidence["parts"]
        ]

    return without_links(source) == without_links(stored)


def _exam_scoring_items(items, bank_path):
    """补齐旧题已确认的作答任务，仅用于本次组装和赋分，不写入入库对象。"""
    reused = {item.reused_from_question_id for item in items
              if item.reused_from_question_id is not None and not item.essay_tasks}
    if not reused or not bank_path or not Path(bank_path).is_file():
        return items
    import sqlite3
    from contextlib import closing

    from question_bank.essay_tasks import packed, part_layout

    with closing(sqlite3.connect(Path(bank_path).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='essay_task_records'").fetchone():
            return items
        rows = {
            (qid, layout): tuple(json.loads(parts))
            for qid, layout, parts in conn.execute(
                "SELECT question_id, layout, parts FROM essay_task_records WHERE active=1 "
                "AND question_id IN (SELECT value FROM json_each(?))", (packed(sorted(reused)),)
            )
        }
    result = []
    for item in items:
        if item.reused_from_question_id in reused and not item.essay_tasks:
            layout = packed(part_layout(item.solution_evidence_payload))
            tasks = rows.get((item.reused_from_question_id, layout))
            if tasks:
                item = replace(item, essay_tasks=tasks)
        result.append(item)
    return tuple(result)


def _reused_analysis_items(
    question_bank_db_path: Path | None,
    *,
    data_root: Path,
    sources: tuple[ConfigQuestionAnalysisSource, ...],
    operation_id: str,
    decisions: Sequence[QuestionDecision] = (),
    reanalyze_refs: Sequence[str] = (),
    update_index: bool = True,
) -> dict[str, DeferredCombinedAnalysisItem | DeferredAnalysisFailure]:
    """Match parsed sources to canonical bank questions before model calls.

    A source whose full content is identical to a bank question carries the
    canonical's stored analysis into the bundle, so a fully duplicated paper
    issues no model request at all. Missing stored analysis remains a local
    pending item; neither a lookup error nor a reuse error authorizes a call.

    Teacher duplicate decisions are honored here: ``different``/``reanalyze``
    skip matching entirely (normal model analysis), while ``same`` reuses the
    confirmed bank question's analysis even when the exact key cannot prove
    identity on its own.
    """
    if not sources or question_bank_db_path is None:
        return {}
    bank_path = Path(question_bank_db_path)
    if not bank_path.is_file():
        return {}
    decision_by_ref = {
        str(item.question_id): item for item in decisions
    }
    confirmed_same = {
        reference: int(decision.bank_question_id)
        for reference, decision in decision_by_ref.items()
        if decision.bank_match == "same" and decision.bank_question_id
    }
    matched_sources = tuple(
        source for source in sources
        if decision_by_ref.get(source.source_question_ref) is None
        or decision_by_ref[source.source_question_ref].bank_match is None
    )
    result: dict[str, DeferredCombinedAnalysisItem | DeferredAnalysisFailure] = {}
    for source in sources:
        bank_id = confirmed_same.get(source.source_question_ref)
        if bank_id is None:
            continue
        reference = source.source_question_ref
        try:
            reused = reusable_analysis(
                bank_path,
                bank_question_id=bank_id,
                target_question=source.question,
                data_root=data_root,
                teacher_confirmed_same=True,
            )
            if reused is None:
                raise ValueError("duplicate analysis unavailable")
            result[reference] = reused_analysis_item(
                source=source,
                bank_question_id=bank_id,
                evidence=reused["evidence"],
                evidence_payload=reused["evidence_payload"],
                model_name=str(reused["model_name"] or "question-bank-reuse"),
                fine_term_links=tuple(reused["fine_term_links"]),
                operation_id=operation_id,
                bank_question_type=reused["question_type"],
                tag_analysis=reused["tag_analysis"],
                question_type_labels=reused["question_type_labels"],
            )
        except Exception:
            category = _unusable_duplicate_category(bank_path, data_root, bank_id, source)
            if category == "duplicate_analysis_missing" and reference in reanalyze_refs:
                continue
            local_id = hashlib.sha256(
                f"{operation_id}:reuse:{reference}:{bank_id}".encode()
            ).hexdigest()
            result[reference] = DeferredAnalysisFailure(
                source_question_ref=reference,
                analysis_question_id=int(source.question.question_id),
                request_id=local_id,
                batch_hash=local_id,
                category=category,
                validation_error=_duplicate_review_message(category),
            )
    keys: dict[str, str] = {}
    for source in matched_sources:
        try:
            key = analysis_source_exact_key(
                source.question,
                data_root=data_root,
            )
        except Exception:
            LOGGER.exception(
                "exact-duplicate key failed for source %s",
                source.source_question_ref,
            )
            raise ValueError("题目查重未完成，请检查来源后重试；尚未调用模型") from None
        if key:
            keys[source.source_question_ref] = key
    if not keys:
        return result
    try:
        from question_bank.database.schema import initialize_database

        if update_index:
            initialize_database(bank_path)
        with connect(bank_path) as conn:
            if update_index:
                ensure_content_index(conn, data_root=data_root)
            same_questions = SameQuestionIndex.load(conn, keys=list(keys.values()))
            uncertain_images = uncertain_image_candidates(conn, tuple(source for source in matched_sources
                if same_questions.match(keys.get(source.source_question_ref, "")) is None))
    except Exception:
        LOGGER.exception("exact-duplicate index lookup failed")
        raise ValueError("题库查重索引暂不可用；尚未调用模型") from None
    matches = {
        reference: match
        for reference, key in keys.items()
        if (match := same_questions.match(key)) is not None
    }
    if not matches and not uncertain_images:
        return result
    for source in matched_sources:
        uncertain = source.source_question_ref in uncertain_images
        match = matches.get(source.source_question_ref)
        bank_id = match.question_id if match is not None else uncertain_images.get(source.source_question_ref)
        if bank_id is None:
            continue
        try:
            if uncertain:
                raise ValueError("diagram identity requires checking")
            reused = reusable_same_question_analysis(
                bank_path,
                match=match,
                target_question=source.question,
                data_root=data_root,
            )
            if reused is None:
                raise ValueError("duplicate analysis unavailable")
            result[source.source_question_ref] = reused_analysis_item(
                source=source,
                bank_question_id=int(bank_id),
                evidence=reused["evidence"],
                evidence_payload=reused["evidence_payload"],
                model_name=str(reused["model_name"] or "question-bank-reuse"),
                fine_term_links=tuple(reused["fine_term_links"]),
                operation_id=operation_id,
                bank_question_type=reused["question_type"],
                tag_analysis=reused["tag_analysis"],
                question_type_labels=reused["question_type_labels"],
            )
        except Exception:
            reference = source.source_question_ref
            category = ("duplicate_content_uncertain" if uncertain else
                        _unusable_duplicate_category(bank_path, data_root, bank_id, source))
            if category == "duplicate_analysis_missing" and reference in reanalyze_refs:
                continue
            local_id = hashlib.sha256(f"{operation_id}:reuse:{reference}:{bank_id}".encode()).hexdigest()
            result[reference] = DeferredAnalysisFailure(
                source_question_ref=reference,
                analysis_question_id=int(source.question.question_id),
                request_id=local_id,
                batch_hash=local_id,
                category=category,
                validation_error=_duplicate_review_message(category),
            )
    return result


def _unusable_duplicate_category(bank_path, data_root, bank_id, source):
    from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader
    canonical = QuestionAnalysisInputLoader(db_path=bank_path, data_root=data_root).load((bank_id,))
    if not canonical or source_answers_conflict(
        canonical[0].tagging_context.answer_text, source.question, data_root=data_root,
        bank_question_number=canonical[0].tagging_context.question_number,
    ):
        return "duplicate_content_uncertain"
    return "duplicate_analysis_missing"


def _duplicate_review_message(category: str) -> str:
    return ("请在本卷题卡对照两份参考答案及配图，确认是否为同一题。"
            if category == "duplicate_content_uncertain" else
            "旧题的评分资料无法复用。请在费用确认处确认按本卷材料分析。")


def preview_config_duplicate_reanalysis(prepared, decisions, *, bank_path, data_root, volume_id, question_ids=None):
    blocks = tuple(block for block in prepared.confirmed_blocks
                   if question_ids is None or block["question_id"] in question_ids)
    sources, _ = config_analysis_source_questions(
        blocks, prepared.question_images, curriculum_volume_id=volume_id,
        volume=curriculum_volume(volume_id=volume_id) or {},
    )
    reuse = _reused_analysis_items(bank_path, data_root=data_root, sources=sources, decisions=decisions,
                                  operation_id="duplicate-reanalysis-preview", update_index=False)
    uncertain = [ref for ref, item in reuse.items() if isinstance(item, DeferredAnalysisFailure)
                 and item.category == "duplicate_content_uncertain"]
    if uncertain:
        raise ConfigSourceParseError("material_unconfirmed", f"请逐题核对 {'、'.join(uncertain)} 的参考答案或配图。")
    return [ref for ref, item in reuse.items() if isinstance(item, DeferredAnalysisFailure)
            and item.category == "duplicate_analysis_missing"]


def config_analysis_source_questions(
    confirmed_blocks: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    question_images: dict[str, Any],
    *,
    curriculum_volume_id: str,
    volume: dict[str, Any],
) -> tuple[tuple[ConfigQuestionAnalysisSource, ...], tuple[dict[str, Any], ...]]:
    """Build the provisional analysis sources shared by generation and the
    duplicate pre-check (normalized blocks returned aligned by index)."""
    provisional: list[ConfigQuestionAnalysisSource] = []
    normalized_blocks: list[dict[str, Any]] = []
    for index, raw_block in enumerate(confirmed_blocks, start=1):
        if not isinstance(raw_block, dict):
            raise ValueError("confirmed question block is invalid")
        source_ref = str(raw_block.get("question_id") or "").strip()
        if not source_ref:
            raise ValueError("confirmed question id is missing")
        block = dict(raw_block)
        block.setdefault("grade", str(volume.get("grade") or ""))
        block.setdefault("semester", str(volume.get("semester") or ""))
        block.setdefault(
            "textbook_version",
            str(volume.get("textbook_version") or ""),
        )
        block["reference_solution"] = build_reference_context(block)
        images = _config_analysis_images(question_images.get(source_ref))
        if not any(
            str(block.get(key) or "").strip()
            for key in ("question_text", "text", "content", "stem")
        ) and any(image.role == "question" for image in images):
            block["question_text"] = "题目内容见随附图像"
        question = question_analysis_input_from_config_source(
            block,
            question_id=index,
            curriculum_volume_id=curriculum_volume_id,
            images=images,
        )
        normalized_blocks.append(block)
        provisional.append(ConfigQuestionAnalysisSource(source_ref, question))
    if len({item.source_question_ref for item in provisional}) != len(provisional):
        raise ValueError("confirmed question ids are duplicated")
    return tuple(provisional), tuple(normalized_blocks)


def _config_analysis_sources(
    confirmed_blocks: list[dict[str, Any]],
    question_images: dict[str, Any],
    *,
    curriculum_volume_id: str,
    tagging_service: Any,
    volume: dict[str, Any],
) -> tuple[ConfigQuestionAnalysisSource, ...]:
    provisional, _ = config_analysis_source_questions(
        confirmed_blocks,
        question_images,
        curriculum_volume_id=curriculum_volume_id,
        volume=volume,
    )
    contracts = tagging_service.taxonomy_contracts(
        {item.question.question_id: item.question.tagging_context for item in provisional}
    )
    resolved: list[ConfigQuestionAnalysisSource] = []
    for item in provisional:
        contract = contracts.get(item.question.question_id)
        if not isinstance(contract, dict):
            raise ValueError("question taxonomy shortlist is unavailable")
        resolved.append(replace(item, question=replace(item.question, taxonomy_contract=contract)))
    return tuple(resolved)


def _config_analysis_images(value: Any) -> tuple[QuestionAnalysisImage, ...]:
    if value is None:
        return ()
    if not isinstance(value, dict):
        raise ValueError("question image bundle is invalid")
    result: list[QuestionAnalysisImage] = []
    for role in ("question", "answer"):
        raw_encoded = value.get(role)
        if raw_encoded is None:
            continue
        encoded_values = (
            [raw_encoded]
            if isinstance(raw_encoded, str)
            else raw_encoded
            if isinstance(raw_encoded, list)
            else None
        )
        if (
            not isinstance(encoded_values, list)
            or not encoded_values
            or len(encoded_values) > 32
            or any(not isinstance(item, str) or not item for item in encoded_values)
        ):
            raise ValueError("question image body is invalid")
        for encoded in encoded_values:
            try:
                content = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError):
                raise ValueError("question image body is invalid") from None
            result.append(
                QuestionAnalysisImage(
                    role=role,  # type: ignore[arg-type]
                    mime_type=_image_mime_type(content),
                    content=content,
                )
            )
    return tuple(result)


def _image_mime_type(content: bytes) -> str:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("question image type is unsupported")


def _deferred_analysis_draft(
    bundle: DeferredCombinedAnalysisBundle,
    *,
    exam_title: str,
) -> dict[str, Any]:
    failed_refs = list(bundle.failed_source_refs)
    uncertain_refs = list(bundle.uncertain_source_refs)
    held = bundle.held_source_refs
    unsent = set(bundle.missing_source_refs) | held | {
        failure.source_question_ref for failure in bundle.failures if failure.category in {"not_sent", "channel_paused"}
    }
    taxonomy_review_refs = list(bundle.taxonomy_review_source_refs)
    internal_failure_by_ref: dict[str, Any] = {}
    for failure in bundle.failures:
        internal_failure_by_ref.setdefault(
            failure.source_question_ref,
            failure,
        )
    for reference in failed_refs:
        internal_failure_by_ref.setdefault(reference, None)
    grouped_refs: dict[tuple[str, str], list[str]] = {}
    for reference in failed_refs:
        failure = internal_failure_by_ref[reference]
        category = (
            str(failure.category)
            if failure is not None
            else "first_batch_rejected" if reference in held else "not_sent"
        )
        detail = (
            str(failure.validation_error or "")
            if failure is not None
            else ""
        )
        grouped_refs.setdefault((category, detail), []).append(reference)
    category_copy = {
        "first_batch_rejected": ("first_batch_rejected", "首批同一位置缺少必填字段，后续题目尚未发送。"),
        "channel_paused": ("channel_paused", "渠道暂停，这些题目尚未发送。"),
        "not_sent": ("not_sent", "本题尚未发送，可按首次分析继续。"),
        "incomplete_response": ("incomplete_response", "已收到不完整的返回，需要确认后才能重新分析。"),
        "result_validation": ("model_output_contract", "本题已返回，需修复不合格的字段。"),
        "missing_result": ("missing_result", "本批已收到回复，但没有能对应到这道题的结果，重新分析需单独确认。"),
        "response_archive": ("local_storage", "付费回执未能保存，已暂停后续请求。"),
        "combined_response_contract": (
            "model_response_parse",
            "模型已返回，但题号或结果列表不完整。",
        ),
        "combined_item_contract": (
            "model_output_contract",
            "模型已返回，但题目分析对象缺少必要字段。",
        ),
        "tag_contract": (
            "model_output_contract",
            "模型已返回，但标签字段不符合约定。",
        ),
        "tag_normalization": (
            "model_output_contract",
            "模型已返回，但标签内容无法安全规范化。",
        ),
        "solution_evidence_contract": (
            "model_output_contract",
            "模型已返回，但拆分点字段或标识不符合约定。",
        ),
        "evidence_granularity_insufficient": (
            "evidence_granularity_insufficient",
            "模型已返回，但把多个可独立给分的推导步骤合并成了一个评分点；重试会重新分析本题。",
        ),
        "solution_evidence_terms": (
            "model_output_contract",
            "模型已返回，但拆分点引用了本题候选范围外的知识词。",
        ),
        "solution_evidence_candidates": (
            "model_output_contract",
            "模型已返回，但拆分点引用的知识候选无法建立安全快照。",
        ),
        "taxonomy_retrieval_insufficient": (
            "local_validation",
            "本题没有召回到可用知识候选，已在调用模型前停止，未产生本题模型费用。",
        ),
        "evidence_validation": (
            "model_output_contract",
            "拆分点未通过本地校验；旧记录未保留具体失败阶段。",
        ),
        "parse": (
            "model_response_parse",
            "模型已返回，但结果 JSON 无法解析。无法从原请求恢复时，需确认费用后重新分析本题。",
        ),
        "model": (
            "model_request",
            "模型请求或返回处理失败，未自动重试。",
        ),
        "authentication": (
            "service_config",
            "分析服务设置有误（密钥、权限或参数），请检查模型配置。",
        ),
        "invalid_request": (
            "service_config",
            "分析服务设置有误（密钥、权限或参数），请检查模型配置。",
        ),
        "parameter_incompatible": (
            "service_config",
            "分析服务设置有误（密钥、权限或参数），请检查模型配置。",
        ),
        "rate_limit": (
            "model_transport",
            "模型请求过于频繁，请稍后再试。",
        ),
        "timeout": (
            "model_transport",
            "模型服务或网络请求失败，可稍后重试。",
        ),
        "connection": (
            "model_transport",
            "模型服务或网络请求失败，可稍后重试。",
        ),
        "server_transient": (
            "model_transport",
            "模型服务或网络请求失败，可稍后重试。",
        ),
        "cancelled": (
            "cancelled",
            "题目尚未发送或任务已取消，可以安全重试。",
        ),
        "analysis_incomplete": (
            "local_validation",
            "题目分析未完成且没有出站请求记录，可以安全重试。",
        ),
        "duplicate_content_uncertain": (
            "duplicate_content_uncertain",
            "题库中存在相同题干的带图题，但图片内容尚不能确定相同，需先在题库中核对后再生成。",
        ),
        "duplicate_analysis_missing": (
            "duplicate_analysis_missing",
            "题库已存在相同题目，但已存分析缺失、失效或无法复用，本次未入库。",
        ),
    }
    failed_batches = []
    for index, ((internal_category, detail), question_ids) in enumerate(
        grouped_refs.items(),
        start=1,
    ):
        public_category, error = category_copy.get(
            internal_category,
            (
                "model_output_contract",
                "模型已返回，但拆分点未通过本地安全校验。",
            ),
        )
        failed_batches.append(
            {
                "batch_id": f"解题证据分析-{index}",
                "question_ids": question_ids,
                "status": "failed",
                "category": public_category,
                "error": (
                    f"{error} 具体位置：{detail}"
                    if detail
                    else error
                )[:600],
            }
        )
    warnings: list[str] = []
    if failed_refs:
        warnings.append("部分题目的拆分点分析失败")
    if uncertain_refs:
        warnings.append("部分模型请求结果未知，需要教师决定是否重新发起新分析")
    question_states = []
    approved_types = {
        item.source_question_ref: resolved_config_question_type(item.resolved_question_type)
        for item in bundle.items
    }
    running_refs = set(bundle.running_source_refs)
    uncertain_set = set(uncertain_refs)
    failure_by_ref = {item.source_question_ref: item for item in bundle.failures}
    for source_ref, _fingerprint in bundle.source_fingerprints:
        failure = failure_by_ref.get(source_ref)
        if source_ref in running_refs:
            state, reason, retryable = "running", "", False
        elif source_ref in uncertain_set:
            state, reason, retryable = "failed", "outcome_unknown", True
        elif source_ref in unsent:
            state, reason, retryable = "pending", "尚未发送", False
        elif failure is not None:
            reuse_blocked = failure.category in {"duplicate_analysis_missing", "duplicate_content_uncertain"}
            state = "blocked" if failure.category == "local_validation" or reuse_blocked else "failed"
            reason = failure.validation_error if reuse_blocked else failure.category
            retryable = not reuse_blocked
        elif source_ref in approved_types:
            state, reason, retryable = "passed", "", False
        else:
            state, reason, retryable = "pending", "", False
        question_states.append({
            "question_id": source_ref,
            "state": state,
            "reason": reason,
            "retryable": retryable,
            "category": failure.category if failure is not None else "",
            "question_type": approved_types.get(source_ref),
        })
    return {
        "rubric": {
            "exam_title": str(exam_title or "待命名试卷"),
            "total_score": 0,
            "questions": [],
        },
        "answer_key": {"questions": []},
        "meta": {
            "warnings": warnings,
            "generation_mode": "judgment_points_structure",
            "structure_source": "judgment_points",
            "structure_generation_model_requests": len(
                {item.request_id for item in bundle.requests}
            ),
            "failed_question_ids": failed_refs,
            "not_sent_question_ids": [ref for ref in failed_refs if ref in unsent],
            "first_batch_pending_ids": sorted(bundle.blocking_source_refs),
            "failed_batches": failed_batches,
            "analysis_total_questions": len(bundle.source_fingerprints),
            "uncertain_question_ids": uncertain_refs,
            "needs_teacher_resolution": bool(uncertain_refs),
            "taxonomy_review_question_ids": taxonomy_review_refs,
            "taxonomy_review_count": len(taxonomy_review_refs),
            "score_allocation_pending": False,
            "question_states": question_states,
            "analysis_reused_question_ids": [
                item.source_question_ref
                for item in bundle.items
                if item.reused_from_question_id is not None
            ],
        },
    }


def _retry_source_refs(payload: dict[str, Any]) -> list[str] | None:
    raw = payload.get("retry_question_ids")
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise ValueError("retry question ids are invalid")
    values = [str(item or "").strip() for item in raw]
    if not values or any(not item for item in values):
        raise ValueError("retry question ids are invalid")
    return values


def _targeted_source_refs(
    inputs: dict[str, Any],
    sources: tuple[ConfigQuestionAnalysisSource, ...],
) -> tuple[str, ...]:
    raw = inputs.get("regenerate_question_ids")
    if not isinstance(raw, list):
        raise ValueError("targeted regeneration question ids are invalid")
    cleaned = [str(item or "").strip() for item in raw]
    refs = list(dict.fromkeys(value for value in cleaned if value))
    if not refs or len(refs) != len(cleaned):
        raise ValueError("targeted regeneration question ids are invalid")
    available = {item.source_question_ref for item in sources}
    missing = [ref for ref in refs if ref not in available]
    if missing:
        raise ValueError(
            "重新生成的题目不在本次试卷来源中：" + "、".join(missing)
        )
    return tuple(refs)


def _scoped_analysis_sources(
    sources: tuple[ConfigQuestionAnalysisSource, ...],
    refs: set[str],
) -> tuple[ConfigQuestionAnalysisSource, ...]:
    return tuple(
        item for item in sources if item.source_question_ref in refs
    )


def _targeted_quality_issue_map(
    payload: dict[str, Any] | None,
    source_refs: tuple[str, ...],
) -> dict[str, tuple[dict[str, str], ...]]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    if not isinstance(meta, dict) or not isinstance(
        meta.get("quality_issues"), list
    ):
        return {}
    try:
        return _quality_issues_by_ref(payload, source_refs)
    except ValueError:
        return {}


def _load_previous_analysis_artifact(
    *,
    context: JobContext,
    artifact_store: DeferredAnalysisArtifactStore,
    upload_config_dir: Path,
    session_id: int,
    source_id: str,
    source_revision: str,
    curriculum_volume_id: str,
    current_job_id: int,
) -> DeferredAnalysisArtifact | None:
    """Locate the session's most recent analysis artifact for targeted
    regeneration by chaining through the latest generation job's input."""

    source_job = context.store.find_latest_config_generation_job(
        session_id=session_id,
        source_id=source_id,
        source_revision=source_revision,
        generation_mode="batched",
        modes=frozenset({"generate", "retry", "regenerate_questions"}),
        exclude_job_id=current_job_id,
    )
    if source_job is None:
        return None
    previous_input_id = str(source_job.payload.get("input_id") or "")
    try:
        staged = load_config_generation_input(upload_config_dir, previous_input_id)
        artifact_id = str(
            staged.get("analysis_artifact_id") or ""
        ).strip().casefold()
        if not _INPUT_ID.fullmatch(artifact_id) or not artifact_store.exists(
            artifact_id
        ):
            return None
        return artifact_store.load(
            artifact_id,
            session_id=session_id,
            source_id=source_id,
            source_revision=source_revision,
            curriculum_volume_id=curriculum_volume_id,
        )
    except Exception:
        LOGGER.warning(
            "Previous deferred analysis artifact is unavailable for "
            "session_id=%s; selected questions will be analyzed fresh",
            session_id,
            exc_info=True,
        )
        return None


def _local_quality_retry_source_refs(
    payload: dict[str, Any] | None,
    requested_refs: list[str] | None,
) -> tuple[str, ...]:
    if not isinstance(payload, dict):
        return ()
    failed_refs = failed_grading_config_question_ids(payload)
    if not failed_refs:
        return ()
    selected = list(failed_refs if requested_refs is None else requested_refs)
    meta = payload.get("meta")
    failed_batches = meta.get("failed_batches") if isinstance(meta, dict) else None
    if not isinstance(failed_batches, list):
        return ()
    local_refs = {
        str(question_id).strip()
        for batch in failed_batches
        if isinstance(batch, dict)
        and str(batch.get("category") or "") == "local_validation"
        for question_id in batch.get("question_ids") or []
        if str(question_id).strip()
    }
    if not selected or not set(selected).issubset(local_refs):
        return ()
    repair_state = meta.get("quality_repair_state")
    repair_state = repair_state if isinstance(repair_state, dict) else {}
    blocked_refs = []
    for reference in selected:
        state = repair_state.get(reference)
        if not isinstance(state, dict):
            continue
        attempts = int(state.get("attempts") or 0)
        if bool(state.get("stagnated")) or attempts >= 2:
            blocked_refs.append(reference)
    if blocked_refs:
        raise ValueError(
            "以下题目的定向修复没有取得进展，系统已停止继续调用模型以避免重复费用："
            + "、".join(blocked_refs)
            + "。请先人工调整评分标准，再继续。"
        )
    return tuple(dict.fromkeys(selected))


def _quality_issues_by_ref(
    payload: dict[str, Any] | None,
    source_refs: tuple[str, ...],
) -> dict[str, tuple[dict[str, str], ...]]:
    if not isinstance(payload, dict):
        raise ValueError("本地质量问题记录已丢失，未继续调用模型。")
    meta = payload.get("meta")
    raw_issues = meta.get("quality_issues") if isinstance(meta, dict) else None
    if not isinstance(raw_issues, list):
        raise ValueError("本地质量问题记录已丢失，未继续调用模型。")
    selected = set(source_refs)
    grouped: dict[str, list[dict[str, str]]] = {
        reference: [] for reference in source_refs
    }
    allowed_fields = ("question_id", "code", "path", "expected", "actual", "message")
    for raw_issue in raw_issues:
        if not isinstance(raw_issue, dict):
            continue
        question_id = str(raw_issue.get("question_id") or "").strip()
        if question_id not in selected:
            continue
        grouped[question_id].append(
            {
                field: str(raw_issue.get(field) or "")[:600]
                for field in allowed_fields
            }
        )
    missing = [reference for reference, issues in grouped.items() if not issues]
    if missing:
        raise ValueError(
            "以下题目的具体质量问题记录已丢失，未继续调用模型："
            + "、".join(missing)
        )
    return {
        reference: tuple(issues)
        for reference, issues in grouped.items()
    }


def _quality_repair_attempts_by_ref(
    payload: dict[str, Any] | None,
    source_refs: tuple[str, ...],
) -> dict[str, int]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    raw_state = meta.get("quality_repair_state") if isinstance(meta, dict) else None
    state = raw_state if isinstance(raw_state, dict) else {}
    result: dict[str, int] = {}
    for reference in source_refs:
        item = state.get(reference)
        previous_attempts = (
            int(item.get("attempts") or 0)
            if isinstance(item, dict)
            else 0
        )
        result[reference] = previous_attempts + 1
    return result


def _quality_issue_signature(issues: list[dict[str, str]]) -> str:
    stable = [
        {
            key: str(issue.get(key) or "")
            for key in ("code", "path", "expected", "actual")
        }
        for issue in issues
    ]
    stable.sort(key=lambda item: json.dumps(item, ensure_ascii=False, sort_keys=True))
    return hashlib.sha256(
        json.dumps(stable, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _refresh_quality_repair_state(
    payload: dict[str, Any],
    *,
    previous_payload: dict[str, Any] | None,
    retried_refs: tuple[str, ...],
) -> None:
    meta = payload.setdefault("meta", {})
    if not isinstance(meta, dict):
        return
    previous_meta = (
        previous_payload.get("meta")
        if isinstance(previous_payload, dict)
        else None
    )
    previous_state_raw = (
        previous_meta.get("quality_repair_state")
        if isinstance(previous_meta, dict)
        else None
    )
    previous_state = (
        previous_state_raw if isinstance(previous_state_raw, dict) else {}
    )
    grouped: dict[str, list[dict[str, str]]] = {}
    for issue in collect_generated_config_quality_issues(payload):
        question_id = str(issue.get("question_id") or "").strip()
        if question_id:
            grouped.setdefault(question_id, []).append(issue)
    retried = set(retried_refs)
    next_state: dict[str, dict[str, Any]] = {}
    for question_id, issues in grouped.items():
        signature = _quality_issue_signature(issues)
        old = previous_state.get(question_id)
        old = old if isinstance(old, dict) else {}
        previous_attempts = int(old.get("attempts") or 0)
        was_retried = question_id in retried
        attempts = previous_attempts + 1 if was_retried else previous_attempts
        stagnated = bool(
            was_retried
            and old.get("issue_signature")
            and str(old.get("issue_signature")) == signature
        )
        next_state[question_id] = {
            "attempts": attempts,
            "issue_signature": signature,
            "stagnated": stagnated,
        }
    meta["quality_repair_state"] = next_state
    meta["quality_repair_stagnated_question_ids"] = [
        question_id
        for question_id, state in next_state.items()
        if bool(state.get("stagnated"))
    ]


def _refresh_mapping_and_finalize_job(
    *,
    db: GradingRepositoryAccess,
    session_id: int,
    store: JobStore,
    job_id: int,
    mapping_output_dir: Path,
    summary: dict[str, object],
    finish_job: bool = True,
) -> None:
    result = refresh_mapping_after_config_save(
        db, session_id,
        lambda: refresh_template_mapping_from_session(db, session_id, output_root=mapping_output_dir),
    )
    summary.update(asdict(result))
    if finish_job:
        store.finalize_bound_config_generation(job_id, summary)
    else:
        summary["classification_running"] = True
        store.update_progress(job_id, progress=0.81, stage="question_bank_links",
                              detail="评分依据已保存，正在补分类", result=summary)


def _required_int(payload: dict[str, Any], field_name: str) -> int:
    value = payload.get(field_name)
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an integer") from exc


def _draft_path(upload_config_dir: Path, job_id: int) -> Path:
    return Path(upload_config_dir) / f"config_generation_draft_job_{int(job_id)}.json"


def _read_json_object(path: Path) -> dict[str, Any]:
    payload = json.loads(
        SecureRootFilesystem(path.parent).read_text(
            path,
            encoding="utf-8",
            max_bytes=MAX_CONFIG_GENERATION_INPUT_BYTES,
        )
    )
    if not isinstance(payload, dict):
        raise ValueError("config generation draft must contain a JSON object")
    return payload


def _question_count(
    payload: dict[str, Any],
    confirmed_blocks: list[dict[str, Any]],
) -> int:
    confirmed_ids = {
        str(block.get("question_id") or "").strip()
        for block in confirmed_blocks
        if isinstance(block, dict) and str(block.get("question_id") or "").strip()
    }
    if confirmed_ids:
        return len(confirmed_ids)
    batch_ids = _batch_question_ids(payload)
    if batch_ids:
        return len(batch_ids)
    rubric = payload.get("rubric")
    questions = rubric.get("questions") if isinstance(rubric, dict) else None
    return len(questions) if isinstance(questions, list) else len(confirmed_blocks)


def _batch_question_ids(payload: dict[str, Any]) -> set[str]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    batches = meta.get("batches") if isinstance(meta, dict) else None
    return {
        str(qid).strip()
        for batch in batches or []
        if isinstance(batch, dict)
        for qid in batch.get("question_ids") or []
        if str(qid).strip()
    }


def _batch_count(payload: dict[str, Any]) -> int:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    batches = meta.get("batches") if isinstance(meta, dict) else None
    if not isinstance(batches, list):
        return 0
    return sum(
        1
        for batch in batches
        if isinstance(batch, dict)
        and any(str(qid).strip() for qid in batch.get("question_ids") or [])
    )


def _taxonomy_review_question_ids(payload: dict[str, Any]) -> list[str]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    raw = meta.get("taxonomy_review_question_ids") if isinstance(meta, dict) else None
    if not isinstance(raw, list):
        return []
    return list(
        dict.fromkeys(
            str(item or "").strip()
            for item in raw
            if str(item or "").strip()
        )
    )


def _summary(
    session_id: int,
    total_questions: int,
    failed_ids: list[str],
    *,
    uncertain_ids: list[str] | None = None,
    analysis_meta: Mapping[str, Any] | None = None,
    total_batch_count: int = 0,
    failed_batches: list[dict[str, Any]] | None = None,
    local_json_repairs: list[dict[str, Any]] | None = None,
    local_structure_repairs: list[dict[str, Any]] | None = None,
    score_allocation_pending: bool = False,
    score_allocation_failed: bool = False,
    score_allocation_error: str = "",
    score_allocation_failure_category: str = "",
    retryable_mode: bool = True,
    analysis_reused_question_ids: Sequence[str] | None = None,
) -> dict[str, object]:
    meta = analysis_meta or {}
    not_sent = list(meta.get("not_sent_question_ids") or [])
    unsent_set = set(not_sent)
    failed_ids = [qid for qid in failed_ids if qid not in unsent_set]
    failed_count = len(failed_ids)
    clean_uncertain = list(uncertain_ids or [])
    clean_batches = list(failed_batches or [])
    is_partial = bool(failed_count or not_sent or clean_uncertain or score_allocation_pending)
    result: dict[str, object] = {
        "session_id": session_id,
        "outcome": "partial" if is_partial else "complete",
        "total_questions": total_questions,
        "generated_questions": max(
            0,
            total_questions - failed_count - len(not_sent) - len(clean_uncertain),
        ),
        "total_batch_count": max(0, int(total_batch_count)),
        "failed_count": failed_count,
        "failed_question_ids": failed_ids,
        "not_sent_question_ids": not_sent,
        "first_batch_pending_ids": list(meta.get("first_batch_pending_ids") or []),
        "failed_batch_count": len(clean_batches),
        "failed_batches": clean_batches,
        "local_json_repairs": list(local_json_repairs or []),
        "local_structure_repairs": list(local_structure_repairs or []),
        "score_allocation_pending": bool(score_allocation_pending),
        "score_allocation_failed": bool(score_allocation_failed),
        "score_allocation_error": str(score_allocation_error or "")[:300],
        "score_allocation_failure_category": str(
            score_allocation_failure_category or ""
        )[:80],
        "retryable": bool(
            retryable_mode and (failed_count or not_sent or score_allocation_pending)
        ),
        "uncertain_retry_available": bool(retryable_mode and clean_uncertain),
        "analysis_reused_question_ids": [
            str(question_id)
            for question_id in (analysis_reused_question_ids or [])
            if str(question_id)
        ],
    }
    if clean_uncertain:
        result.update(
            {
                "uncertain_count": len(clean_uncertain),
                "uncertain_question_ids": clean_uncertain,
                "needs_teacher_resolution": True,
            }
        )
    return result


def _analysis_reused_question_ids(payload: dict[str, Any]) -> list[str]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    if not isinstance(meta, dict):
        return []
    return [
        str(value).strip()
        for value in (meta.get("analysis_reused_question_ids") or [])
        if str(value).strip()
    ]


def _score_allocation_summary(payload: dict[str, Any]) -> dict[str, object]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    if not isinstance(meta, dict):
        return {
            "score_allocation_pending": False,
            "score_allocation_failed": False,
            "score_allocation_error": "",
            "score_allocation_failure_category": "",
        }
    return {
        "score_allocation_pending": bool(meta.get("score_allocation_pending")),
        "score_allocation_failed": bool(meta.get("score_allocation_failed")),
        "score_allocation_error": str(meta.get("score_allocation_error") or ""),
        "score_allocation_failure_category": str(
            meta.get("score_allocation_failure_category") or ""
        ),
    }


def _local_json_repairs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    batches = meta.get("batches") if isinstance(meta, dict) else None
    reports: list[dict[str, Any]] = []
    for batch in batches or []:
        if not isinstance(batch, dict):
            continue
        repair = batch.get("local_json_repair")
        if not isinstance(repair, dict) or not bool(repair.get("repaired")):
            continue
        reports.append(
            {
                "batch_id": str(batch.get("batch_id") or ""),
                "question_ids": [str(qid) for qid in batch.get("question_ids") or []],
                "operations": [str(item) for item in repair.get("operations") or []],
            }
        )
    return reports


def _local_structure_repairs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    batches = meta.get("batches") if isinstance(meta, dict) else None
    reports: list[dict[str, Any]] = []
    for batch in batches or []:
        if not isinstance(batch, dict):
            continue
        operations = batch.get("local_structure_repairs")
        if not isinstance(operations, list) or not operations:
            continue
        reports.append(
            {
                "batch_id": str(batch.get("batch_id") or ""),
                "question_ids": [
                    str(qid) for qid in batch.get("question_ids") or []
                ],
                "operations": [str(item)[:200] for item in operations[:100]],
            }
        )
    score_operations = (
        meta.get("score_allocation_local_structure_repairs")
        if isinstance(meta, dict)
        else None
    )
    if isinstance(score_operations, list) and score_operations:
        rubric = payload.get("rubric") if isinstance(payload, dict) else None
        questions = rubric.get("questions") if isinstance(rubric, dict) else None
        reports.append(
            {
                "batch_id": "统一配分",
                "question_ids": [
                    str(item.get("question_id") or "")
                    for item in questions or []
                    if isinstance(item, dict)
                    and str(item.get("question_id") or "")
                ],
                "operations": [
                    str(item)[:200] for item in score_operations[:100]
                ],
            }
        )
    return reports


def _summary_from_batch_draft(
    session_id: int,
    payload: dict[str, Any],
) -> dict[str, object]:
    publication = _prepared_generation_publication(payload)
    if publication is not None:
        return {**publication["summary"], "publication_pending": True}
    failed_ids = failed_grading_config_question_ids(payload)
    uncertain_ids = _deferred_uncertain_question_ids(payload)
    meta = payload.get("meta") if isinstance(payload, dict) else None
    total_questions = (
        int(meta.get("analysis_total_questions") or 0)
        if isinstance(meta, dict)
        else 0
    )
    summary = _summary(
        session_id,
        total_questions or _question_count(payload, []),
        failed_ids,
        uncertain_ids=uncertain_ids,
        analysis_meta=payload.get("meta"),
        total_batch_count=_batch_count(payload),
        failed_batches=failed_grading_config_batches(payload),
        local_json_repairs=_local_json_repairs(payload),
        local_structure_repairs=_local_structure_repairs(payload),
        **_score_allocation_summary(payload),
        retryable_mode=True,
        analysis_reused_question_ids=_analysis_reused_question_ids(payload),
    )
    question_ids = [
        str(item.get("question_id") or "").strip()
        for item in (meta.get("question_states") or [])
        if isinstance(item, dict) and str(item.get("question_id") or "").strip()
    ] if isinstance(meta, dict) else []
    if not question_ids:
        question_ids = _batch_question_ids(payload)
    summary["questions"] = project_question_states(question_ids, payload)
    return summary


def _deferred_uncertain_question_ids(payload: dict[str, Any]) -> list[str]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    raw = meta.get("uncertain_question_ids") if isinstance(meta, dict) else None
    if not isinstance(raw, list):
        return []
    return list(
        dict.fromkeys(
            str(item or "").strip()
            for item in raw
            if str(item or "").strip()
        )
    )


def _infer_data_root(db_path: Path) -> Path:
    parent = Path(db_path).parent
    return parent.parent if parent.name == "databases" else parent
