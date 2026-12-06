from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from question_bank.parsers.type_detector import split_legacy_question_type

_QUESTION_TYPES = frozenset({"choice", "multi_choice", "fill_blank", "calculation", "proof", "comprehensive"})


def resolved_config_question_type(value: object) -> str | None:
    """Map a saved analysis type to the exam's form, retaining multiple choice."""
    kind, subtype = split_legacy_question_type(value)
    if kind == "解答题":
        return {"计算": "calculation", "证明": "proof"}.get(subtype, "comprehensive")
    return {"选择题": "choice", "多选题": "multi_choice", "填空题": "fill_blank"}.get(kind)


def project_question_states(
    question_ids: Sequence[str],
    payload: Mapping[str, Any] | None,
    *,
    job_status: str = "",
    result: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Project public per-question state from durable generation checkpoints."""

    ordered = list(dict.fromkeys(str(item).strip() for item in question_ids if str(item).strip()))
    known_refs = set(ordered)
    data = dict(payload or {})
    meta = data.get("meta") if isinstance(data.get("meta"), Mapping) else {}
    saved = result or {}
    explicit = saved.get("questions") or meta.get("question_states")
    by_id: dict[str, dict[str, Any]] = {}
    types_by_id: dict[str, str] = {}
    rubric = data.get("rubric") if isinstance(data.get("rubric"), Mapping) else {}
    generated = set()
    for question in rubric.get("questions") or []:
        if isinstance(question, Mapping):
            qid = str(question.get("question_id") or "").strip()
            if qid:
                generated.add(qid)
                question_type = question.get("question_type")
                if isinstance(question_type, str) and question_type in _QUESTION_TYPES:
                    types_by_id[qid] = question_type
    if isinstance(explicit, list):
        for raw in explicit:
            if not isinstance(raw, Mapping):
                continue
            qid = str(raw.get("question_id") or "").strip()
            state = str(raw.get("state") or "").strip()
            if qid and state in {"pending", "running", "passed", "blocked", "failed"}:
                by_id[qid] = _public_state(
                    qid, state, raw.get("reason"), raw.get("retryable"),
                    category=raw.get("category"),
                )
                question_type = raw.get("question_type")
                if isinstance(question_type, str) and question_type in _QUESTION_TYPES:
                    types_by_id[qid] = question_type

    batches = meta.get("batches")
    if isinstance(batches, list):
        for batch in batches:
            if not isinstance(batch, Mapping):
                continue
            status = str(batch.get("status") or "").strip()
            state = "passed" if status == "succeeded" else "failed" if status == "failed" else "running" if status == "running" else "pending"
            reason = str(batch.get("category") or batch.get("error") or "")[:160]
            for qid in batch.get("question_ids") or []:
                clean = str(qid).strip()
                if clean:
                    by_id.setdefault(clean, _public_state(
                        clean, state, reason, state == "failed",
                        category=batch.get("category"),
                    ))

    failed_ids = saved.get("failed_question_ids", meta.get("failed_question_ids")) or []
    failed = {str(item).strip() for item in failed_ids if str(item).strip()}
    for qid in failed:
        if qid not in by_id or by_id[qid]["state"] == "passed":
            by_id[qid] = _public_state(qid, "blocked", "local_validation", True)
    for qid in generated - failed:
        by_id.setdefault(qid, _public_state(qid, "passed", "", False))

    pending_links = set(saved.get("classification_pending_source_refs") or [])
    if saved.get("exam_intake_complete") is False or (
        "exam_intake_complete" not in saved and meta.get("exam_intake_incomplete")
    ):
        refs = saved.get("exam_intake_failed_source_refs", meta.get("exam_intake_failed_source_refs"))
        if refs is None:
            # Older mixed lists may contain both original refs and numeric bank IDs.
            refs = [ref for ref in saved.get("exam_intake_failed_question_ids", meta.get("exam_intake_failed_question_ids")) or []
                    if isinstance(ref, str) and not ref.isdecimal()]
        for raw in refs:
            ref = str(raw).strip()
            qid = ref if ref in known_refs else f"Q{ref}" if ref.isdecimal() else ref
            if qid in known_refs and qid not in pending_links:
                by_id[qid] = _public_state(
                    qid, "blocked", "question_bank_intake",
                    saved.get("exam_intake_retryable", meta.get("exam_intake_retryable")),
                )
    for qid in pending_links.intersection(known_refs) - failed:
        by_id[qid] = _public_state(qid, "passed", "classification_pending", False)

    default_state = "failed" if job_status in {"failed", "cancelled"} else "pending"
    if job_status in {"failed", "cancelled"}:
        for qid, item in by_id.items():
            if item["state"] in {"pending", "running"}:
                by_id[qid] = _public_state(
                    qid, "blocked", "任务已停止，需核对已保存结果", False,
                    category="interrupted",
                )
    return [
        {
            **by_id.get(qid, _public_state(qid, default_state, "", default_state == "failed")),
            "question_type": types_by_id.get(qid),
        }
        for qid in ordered
    ]


def _public_state(
    question_id: str,
    state: str,
    reason: object,
    retryable: object,
    *,
    category: object = "",
) -> dict[str, Any]:
    clean_category = str(category or "")[:80]
    if not re.fullmatch(r"[a-z_]*", clean_category):
        clean_category = ""
    return {
        "question_id": question_id,
        "state": state,
        "reason": str(reason or "")[:160],
        "retryable": bool(retryable),
        "category": clean_category,
    }


__all__ = ["project_question_states"]
