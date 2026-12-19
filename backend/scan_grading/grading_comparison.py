"""Opt-in, local grading experiments. Only anonymous, allow-listed observations leave the run."""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from threading import Lock
from uuid import uuid4

from backend.error_causes import MECHANISMS
from backend.files.data_transfer_service import ensure_controlled_path
from backend.llm.usage import usage_fields
from question_bank.atomic_files import write_json_atomic
from question_bank.taxonomy.key_step_aspects import ASPECTS

_STATES = {"met", "independent", "carried", "uncertain"}
_MODELS = re.compile(r"(?:[a-z0-9.-]+/)?(?:gpt|o[1-9]|claude|gemini|deepseek|qwen|glm|codex|kimi|doubao|grok)"
                     r"(?:[-.][a-z0-9]+){0,12}", re.I)


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     default=str).encode()).hexdigest()[:24]


def _versions(*paths):
    here = Path(__file__).parent
    return _digest([(here / p).read_text(encoding="utf8") for p in paths])


def _number(value):
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return value
    return None


def _measure(response, payload, started, agent):
    def field(obj, name):
        return obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)

    model = str(field(response, "model") or (payload or {}).get("model") or "")
    token = usage_fields(response)
    billed = currency = None
    for source in (response, field(response, "usage")):
        for name in ("billed_cost", "total_cost", "cost"):
            billed = _number(field(source, name))
            if billed is not None:
                unit = field(source, "currency") or field(response, "currency")
                currency = unit if unit in ("CNY", "USD", "EUR", "GBP") else None
                break
        if billed is not None:
            break
    if agent is None:
        elapsed = round((time.monotonic() - started) * 1000)
    else:
        # Replaying a saved reply is not the time the worker spent answering.
        state = agent.read(field(response, "id"))
        elapsed = round((datetime.fromisoformat(state["completed_at"])
                         - datetime.fromisoformat(state["created_at"])).total_seconds() * 1000)
    return {
        "model": model if _MODELS.fullmatch(model) and len(model) <= 80 else "other-" + _digest(model),
        "timing": "queue_to_reply" if agent is not None else "api_request",
        "elapsed_ms": _number(elapsed),
        "tokens": token if any(token.values()) else None, "cost": billed, "currency": currency,
    }


def _actions(step):
    for field in ("operation_checks", "aspect_checks"):
        for item in step.get(field) or ():
            key, state = item.get("stable_key"), item.get("state")
            if not re.fullmatch(r"sk_bnu24_math_g[1-9]_(?:upper|lower)_\d{1,3}_\d{1,3}_\d{3}", str(key)):
                continue
            aspect = item.get("aspect")
            if state not in _STATES or (aspect and aspect not in {name for name, _ in ASPECTS.get(key, ())}):
                continue
            yield {"key": key, "state": state, "aspect": aspect or None}


def _point(step, steps):
    status, cause = step.get("achievement"), step.get("mechanism")
    source = step.get("carried_error_from")
    return {
        "score": _number(step.get("score_awarded")),
        "status": status if status in ("full", "equivalent", "none", "uncertain") else None,
        "mechanism": cause if cause in MECHANISMS else None,
        "carried": bool(source),
        "from": next((i for i, s in enumerate(steps, 1) if source and s.get("step_id") == source
                      and s.get("part_id") == step.get("part_id")), None),
        "actions": list(_actions(step)),
    }


_FAILURE_CODES = frozenset({
    "invalid_model_score", "empty_steps", "unknown_step", "wrong_part", "duplicate_step",
    "missing_step", "step_total", "answer_only", "step_evidence", "step_reason", "step_score",
    "invalid_step", "missing_question_result", "missing_model_score", "missing_answer_field",
    "request_timeout", "response_format_error", "duplicate_question_result", "invalid_objective_score_scale",
    "question_type_mismatch", "objective_region_not_found", "paper_key_mismatch", "missing_paper_result",
})


def _failures(rubric, items):
    """同一请求可以有数个不同原因。仅留场内评分项序位与白名单类别。"""
    from backend.grading_workflow import rubric_scoring_item_scores
    from .ai_batch_grading_service import _question_sort_key

    order = sorted(rubric_scoring_item_scores(rubric), key=_question_sort_key)
    units = {qid: n for n, qid in enumerate(order, 1)}
    for item in items:
        codes = item.get("detail_failures") or {}
        for qid in item.get("target_detail_question_ids") or [item.get("question_id")]:
            reason = codes.get(qid, item.get("reason"))
            yield {"unit": units.get(qid), "reason": reason if reason in _FAILURE_CODES else "other"}


class GradingComparison:
    """Pass one instance per experimental arm. Sample numbers are local ordinals only."""

    def __init__(self):
        self._samples = {}
        self._versions = {
            "prompt": _versions("scoring_prompt_rules.py", "compact_grading_prompt.py", "operation_labels.py",
                                "ai_batch_grading_service.py", "objective_batch_recognition_service.py"),
            "validation": _versions("solution_answer_guard.py", "operation_evidence.py", "operation_diagnostics.py",
                                    "../cause_math.py", "../verified_operations.py", "../media/image_preprocessor.py",
                                    "../llm/structured_output.py",
                                    "../error_causes.py", "../../question_bank/taxonomy/key_step_matching.py",
                                    "../../question_bank/taxonomy/key_step_aspects.py",
                                    "../../question_bank/taxonomy/linked_operations.py",
                                    "../../question_bank/taxonomy/catalogs/key_step_cues.json"),
        }

    def grade(self, number, **params):
        """Use the live batch entry point. Paused requests are measured only on completed replay."""
        from .agent_exchange import AgentGradingClient
        from .ai_batch_grading_service import run_ai_batch_grading

        if type(number) is not int or not 1 <= number <= 9999 or number in self._samples:
            raise ValueError("请为每份样本指定不同的顺序号")
        if len(params["paper_groups"]) != 1:
            raise ValueError("每份对照样本只能包含一名学生")
        client = params["llm_client"]
        agent = client._queue if isinstance(client, AgentGradingClient) else None
        lock, receipts = Lock(), []

        def observe(response, payload, started, targets, images, mode):
            # No free text, credentials, student fields, source paths, images or model replies.
            receipt = {"scope": _digest(list(targets)), "mode": mode}
            try:
                receipt["material"] = _digest([hashlib.sha256(img).hexdigest() for img in images])
                receipt.update(_measure(response, payload, started, agent))
            except (ValueError, OSError, TypeError, KeyError, AttributeError, ArithmeticError):
                receipt["unavailable"] = True
            with lock:
                receipts.append(receipt)

        result = run_ai_batch_grading(**params, comparison_observer=observe)
        if result.paused:
            return result
        graded = next(iter(result.results_by_paper_key.values()))
        metadata = graded.raw_json["detail_metadata"]
        units, structure = [], []
        for detail in graded.grading_details:
            meta = metadata.get(detail.question_id, {})
            steps = meta.get("step_assessments") or []
            structure.append([detail.question_id, [(s.get("part_id"), s.get("step_id")) for s in steps]])
            units.append({
                "score": _number(detail.score_awarded),
                "review": bool(meta.get("needs_human_review") or meta.get("need_review")),
                "steps": [_point(step, steps) for step in steps],
            })
            diagnostics = meta.pop("_operation_diagnostics", None)
            if diagnostics is not None:
                units[-1]["diagnostics"] = diagnostics
            if meta.get("single_result_from_score"):
                units[-1]["single_result_from_score"] = True
        self._samples[number] = {
            "sample": number, "structure": _digest(structure), "failed": len(result.fallback_items),
            "failures": list(_failures(params["rubric"], result.fallback_items)) if result.fallback_items else [],
            "basis": _digest([params["rubric"], params["answer_key"]]),
            "requests": sorted(receipts, key=lambda r: r["scope"]), "units": units,
        }
        return result

    def snapshot(self):
        return {"schema": 1, "versions": dict(self._versions),
                "samples": [deepcopy(self._samples[n]) for n in sorted(self._samples)]}

    def save(self, data_root):
        if not self._samples:
            raise ValueError("没有完成的对照样本")
        path = Path(data_root) / "grading_comparisons" / f"{uuid4().hex}.json"
        ensure_controlled_path(path, Path(data_root))
        write_json_atomic(path, self.snapshot())
        return path


def differences(before, after):
    """Compare only matching samples and scoring units, never align by score or by student name."""
    if before["schema"] != 1 or after["schema"] != 1 or not before["samples"]:
        raise ValueError("对照版本不支持或没有样本")
    changed = []
    for a, b in zip(before["samples"], after["samples"], strict=True):
        def signature(row):
            return (row["sample"], row["basis"], row["structure"],
                    sorted(set((r["scope"], r["material"]) for r in row["requests"])))

        if (any(s["failed"] or not s["requests"] or any(r.get("unavailable") for r in s["requests"])
                for s in (a, b)) or signature(a) != signature(b)):
            raise ValueError("样本、图片、评分依据或步骤范围不一致，或有请求未完成")
        for n, (x, y) in enumerate(zip(a["units"], b["units"], strict=True), 1):
            fields = [k for k in ("score", "review") if x[k] != y[k]]
            points = {}
            for j, (p, q) in enumerate(zip(x["steps"], y["steps"], strict=True), 1):
                if p != q:
                    points[j] = [k for k in p if p[k] != q[k]]
            if fields or points:
                changed.append({"sample": a["sample"], "unit": n, "fields": fields, "steps": points})
    return changed
