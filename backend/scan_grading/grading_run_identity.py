"""批改配置指纹、答卷内容指纹和同一批次的答卷去重。"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class CandidatePaper:
    source_label: str
    student_id: int
    paper_fingerprint: str
    paper_id: int | None = None


@dataclass(frozen=True, slots=True)
class CandidateDecision:
    source_label: str
    student_id: int
    paper_fingerprint: str
    action: str
    reason: str = ""
    paper_id: int | None = None


def paper_fingerprint(front: Any, back: Any) -> str:
    """对正反面原图内容做稳定 SHA-256（含长度分隔，避免拼接歧义）。

    容忍 ``None`` 或缺失文件（单页答卷或路径异常）：缺失位置以定长占位参与哈希，
    保证同一份答卷指纹稳定、不同内容指纹不同，且不因缺页抛错中断批改。
    """
    digest = hashlib.sha256()
    for path in (front, back):
        if path is None:
            digest.update(b"\x00" * 8)
            continue
        candidate = Path(path)
        try:
            data = candidate.read_bytes()
        except OSError:
            digest.update(b"\xff" * 8)
            continue
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


AGENT_MODEL = "external-agent"
AGENT_FINGERPRINT_PREFIX = "agent-v1:"


def grading_config_fingerprint(
    *,
    rubric: Mapping[str, Any],
    answer_key: Mapping[str, Any],
    answer_regions: Sequence[Mapping[str, Any]],
    grading_mode: object,
    grading_model: object,
    reasoning_effort: str | None = None,
    external_agent: bool = False,
) -> str:
    """对影响批改结果的配置做稳定哈希；并发/RPM 等运行参数不参与。"""
    from backend.question_id_contract import canonicalize_question_document

    payload = {
        "rubric": canonicalize_question_document(rubric),
        "answer_key": canonicalize_question_document(answer_key),
        "answer_regions": sorted(
            # The optional blank reference is resolved at request time. Its path
            # is not part of the saved answer-region geometry used for resuming.
            ({key: value for key, value in item.items() if key != "blank_template_path"} for item in answer_regions),
            key=lambda item: (
                str(item.get("page") or ""),
                int(item.get("region_order") or 0),
                str(item.get("mapped_question_id") or ""),
            ),
        ),
        "grading_mode": str(grading_mode),
        "grading_model": str(grading_model or ""),
    }
    if reasoning_effort:
        payload["reasoning_effort"] = reasoning_effort
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    # Keep existing API run hashes valid. The execution route must survive a restart,
    # even if the active profile or the latest job changes.
    return (AGENT_FINGERPRINT_PREFIX if external_agent else "") + hashlib.sha256(encoded).hexdigest()


def classify_student_candidates(
    candidates: Sequence[CandidatePaper],
) -> list[CandidateDecision]:
    fingerprints_by_student: dict[int, set[str]] = {}
    for candidate in candidates:
        fingerprints_by_student.setdefault(candidate.student_id, set()).add(
            candidate.paper_fingerprint
        )

    primary_emitted: set[tuple[int, str]] = set()
    decisions: list[CandidateDecision] = []
    for candidate in candidates:
        key = (candidate.student_id, candidate.paper_fingerprint)
        distinct = fingerprints_by_student.get(candidate.student_id, set())

        if len(distinct) > 1:
            action, reason = "conflict", "同一学生出现多份不同内容的答卷"
        elif key in primary_emitted:
            action, reason = "skipped_duplicate", "本批次内重复的同一份答卷"
        else:
            primary_emitted.add(key)
            action, reason = "grade", ""

        decisions.append(
            CandidateDecision(
                source_label=candidate.source_label,
                student_id=candidate.student_id,
                paper_fingerprint=candidate.paper_fingerprint,
                action=action,
                reason=reason,
                paper_id=candidate.paper_id,
            )
        )
    return decisions
