from __future__ import annotations

import copy
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

ProgressReporter = Callable[[float, str, str], None]
CheckpointWriter = Callable[[dict[str, Any]], None]
RubricScorer = Callable[[dict[str, Any], list[dict[str, Any]]], bool]
SOURCE_OR_MODEL_SCORE_ALLOCATION = "source_or_model_scores"


@dataclass(frozen=True)
class ConfigGenerationPolicy:
    """Business rules consumed explicitly by the score-allocation path."""

    validate_image_inputs: Callable[
        [list[dict[str, Any]], dict[str, Any] | None], None
    ]
    normalize_payload: Callable[[dict[str, Any]], None]
    apply_local_question_facts: Callable[
        [dict[str, Any], list[dict[str, Any]]], None
    ]
    attach_reference_answer_images: Callable[
        [dict[str, Any], dict[str, Any] | None], None
    ]
    refresh_quality_warnings: Callable[[dict[str, Any]], None]
    validate_final_payload: Callable[[dict[str, Any]], None]
    force_total_score: Callable[[dict[str, Any], float], None]


class _BatchSchemaMismatch(ValueError):
    pass


class ConfigGenerationOrchestrator:
    """Score allocation and validation over a fixed rubric structure."""

    def __init__(
        self,
        policy: ConfigGenerationPolicy,
        *,
        report: ProgressReporter | None = None,
    ) -> None:
        self._policy = policy
        self._report = report

    def allocate_scores_for_structure(
        self,
        structure_payload: dict[str, Any],
        question_blocks: list[dict[str, Any]],
        doc_text: str,
        *,
        q_images: dict[str, Any] | None = None,
        checkpoint: CheckpointWriter | None = None,
        score_rubric: RubricScorer | None = None,
    ) -> dict[str, Any]:
        """Allocate scores without asking the model to regenerate structure.

        The caller supplies the complete rubric and answer projection and can
        authorize a scorer. Otherwise the local score policy applies.
        """

        if not isinstance(structure_payload, dict):
            raise TypeError("评分结构必须是一个对象。")
        locked_blocks = [copy.deepcopy(block) for block in question_blocks]
        if not locked_blocks:
            raise ValueError("至少需要一道已确认题目。")
        _validate_unique_question_ids(locked_blocks)
        self._policy.validate_image_inputs(locked_blocks, q_images)

        payload = copy.deepcopy(structure_payload)
        self._policy.apply_local_question_facts(payload, locked_blocks)
        self._policy.normalize_payload(payload)
        self._policy.apply_local_question_facts(payload, locked_blocks)
        expected_ids = [
            str(block.get("question_id") or "").strip()
            for block in locked_blocks
        ]
        _validate_exact_batch_payload(payload, expected_ids)
        self._policy.refresh_quality_warnings(payload)
        if failed_grading_config_batches(payload):
            raise ValueError("证据结构仍有失败题目，不能进行整卷统一配分。")

        meta = payload.setdefault("meta", {})
        if not isinstance(meta, dict):
            payload["meta"] = meta = {}
        existing_source = str(meta.get("structure_source") or "").strip()
        meta["structure_source"] = (
            existing_source if existing_source else "solution_evidence"
        )
        meta["structure_generation_model_requests"] = 0
        return self._score_completed_draft_once(
            payload,
            locked_blocks,
            q_images=q_images,
            checkpoint=checkpoint,
            score_rubric=score_rubric,
        )

    def _score_completed_draft_once(
        self,
        existing_payload: dict[str, Any],
        question_blocks: list[dict[str, Any]],
        *,
        q_images: dict[str, Any] | None,
        checkpoint: CheckpointWriter | None,
        score_rubric: RubricScorer | None,
    ) -> dict[str, Any]:
        """Keep a draft available for manual scoring if allocation fails."""
        if failed_grading_config_batches(existing_payload):
            raise ValueError("仍有失败批次，不能完成本地配分。")
        incoming_meta = (
            existing_payload.get("meta")
            if isinstance(existing_payload, dict)
            else None
        )
        if isinstance(incoming_meta, dict) and not bool(
            incoming_meta.get("score_allocation_pending")
        ):
            if bool(incoming_meta.get("score_allocation_ai_success")) or str(
                incoming_meta.get("score_allocation_mode") or ""
            ) in {"local_step_weighted", "printed_question_scores", SOURCE_OR_MODEL_SCORE_ALLOCATION}:
                return copy.deepcopy(existing_payload)
        use_printed = isinstance(incoming_meta, dict) and bool(incoming_meta.get("printed_question_scores"))
        allocation_mode = "printed_question_scores" if use_printed else "local_step_weighted"
        if score_rubric is not None:
            allocation_mode = SOURCE_OR_MODEL_SCORE_ALLOCATION
        if self._report:
            self._report(
                0.88,
                "本场赋分",
                "正在核对分值并配分。" if score_rubric is not None or use_printed
                else "正在根据评分步骤结构为整卷配置 100 分。",
            )
        payload = copy.deepcopy(existing_payload)
        try:
            model_used = self._finalize_completed_draft(
                payload,
                question_blocks,
                q_images=q_images,
                score_rubric=score_rubric,
            )
        except Exception as exc:
            if not use_printed:
                payload = copy.deepcopy(existing_payload)
            meta = payload.setdefault("meta", {})
            if not isinstance(meta, dict):
                payload["meta"] = meta = {}
            meta["score_allocation_mode"] = allocation_mode
            meta["score_allocation_ai_success"] = False
            meta["score_allocation_pending"] = True
            meta["score_allocation_failed"] = True
            meta["score_allocation_failure_category"] = "local_validation"
            meta["score_allocation_error"] = _safe_local_allocation_message(exc)
            self._policy.attach_reference_answer_images(payload, q_images)
            if self._report:
                self._report(
                    0.91,
                    "配分需要核对",
                    "评分依据已保存在草稿中，可以在本场赋分调整。",
                )
            if checkpoint:
                checkpoint(copy.deepcopy(payload))
            return payload
        meta = payload.setdefault("meta", {})
        if not isinstance(meta, dict):
            payload["meta"] = meta = {}
        meta["score_allocation_mode"] = allocation_mode
        meta["score_allocation_ai_success"] = model_used
        meta["score_allocation_pending"] = False
        meta["score_allocation_failed"] = False
        for key in (
            "score_allocation_error",
            "score_allocation_failure_category",
            "score_allocation_local_json_repair",
            "score_allocation_local_score_repairs",
            "score_allocation_local_structure_repairs",
        ):
            meta.pop(key, None)
        if checkpoint:
            checkpoint(copy.deepcopy(payload))
        return payload

    def _finalize_completed_draft(
        self,
        payload: dict[str, Any],
        question_blocks: list[dict[str, Any]],
        *,
        q_images: dict[str, Any] | None,
        score_rubric: RubricScorer | None,
    ) -> bool:
        if failed_grading_config_batches(payload):
            raise ValueError("仍有失败批次，不能完成本地发布。")
        _validate_unique_question_ids(question_blocks)
        self._policy.apply_local_question_facts(payload, question_blocks)
        self._policy.normalize_payload(payload)
        self._policy.apply_local_question_facts(payload, question_blocks)
        expected_ids = [
            str(block.get("question_id") or "").strip()
            for block in question_blocks
        ]
        _validate_exact_batch_payload(payload, expected_ids)
        model_used = False
        if score_rubric is None:
            self._policy.force_total_score(payload, 100.0)
        else:
            model_used = score_rubric(payload, question_blocks)
        self._policy.attach_reference_answer_images(payload, q_images)
        self._policy.refresh_quality_warnings(payload)
        self._policy.validate_final_payload(payload)
        return model_used


def failed_grading_config_batches(
    payload: dict[str, Any],
) -> list[dict[str, Any]]:
    meta = payload.get("meta") if isinstance(payload, dict) else None
    value = meta.get("failed_batches") if isinstance(meta, dict) else None
    return copy.deepcopy(value) if isinstance(value, list) else []


def failed_grading_config_question_ids(
    payload: dict[str, Any],
) -> list[str]:
    meta = payload.get("meta") if isinstance(payload, dict) else {}
    if not isinstance(meta, dict):
        return []
    raw_ids = meta.get("failed_question_ids")
    if isinstance(raw_ids, list):
        return list(
            dict.fromkeys(
                str(qid).strip()
                for qid in raw_ids
                if str(qid).strip()
            )
        )
    failures = meta.get("failed_questions")
    if not isinstance(failures, list):
        return []
    return list(
        dict.fromkeys(
            str(failure.get("question_id") or "").strip()
            for failure in failures
            if isinstance(failure, dict)
            and str(failure.get("question_id") or "").strip()
        )
    )


def _validate_unique_question_ids(
    question_blocks: list[dict[str, Any]],
) -> None:
    ids = [
        str(block.get("question_id") or "").strip()
        for block in question_blocks
    ]
    if any(not qid for qid in ids) or len(set(ids)) != len(ids):
        raise ValueError("已确认题目必须包含唯一且非空的题号。")


def _validate_exact_batch_payload(
    payload: dict[str, Any],
    question_ids: list[str],
    *,
    require_canonical_answer: bool = True,
) -> None:
    if not isinstance(payload, dict):
        raise _BatchSchemaMismatch("批次结果顶层不是 JSON 对象。")
    rubric = payload.get("rubric")
    answer_key = payload.get("answer_key")
    questions = (
        rubric.get("questions") if isinstance(rubric, dict) else None
    )
    answers = (
        answer_key.get("questions")
        if isinstance(answer_key, dict)
        else None
    )
    if not isinstance(questions, list) or not isinstance(answers, list):
        raise _BatchSchemaMismatch(
            "批次结果缺少 rubric.questions 或 answer_key.questions。"
        )
    rubric_ids = [
        str(item.get("question_id") or "").strip()
        for item in questions
        if isinstance(item, dict)
    ]
    answer_ids = [
        str(item.get("question_id") or "").strip()
        for item in answers
        if isinstance(item, dict)
    ]
    if (
        len(rubric_ids) != len(questions)
        or len(answer_ids) != len(answers)
        or rubric_ids != question_ids
        or answer_ids != question_ids
        or len(set(rubric_ids)) != len(rubric_ids)
    ):
        raise _BatchSchemaMismatch(
            "批次结果题号缺失、重复、越界或顺序不一致。"
        )
    for question in questions:
        if (
            not isinstance(question.get("parts"), list)
            or not question["parts"]
        ):
            raise _BatchSchemaMismatch("批次评分结构不完整。")
    for answer in answers:
        if (
            require_canonical_answer
            and "canonical_answer" not in answer
        ):
            raise _BatchSchemaMismatch("批次答案结构不完整。")


def _safe_local_allocation_message(exc: Exception) -> str:
    message = str(exc or "").strip()
    if isinstance(exc, ValueError) and message:
        return f"配分需要核对。{message[:300]}"
    return "配分结果暂不可用，请在本场赋分核对。"
