"""Read explicit source answers and flag conflicting values on the same question."""

from __future__ import annotations

import re
from typing import Any

from question_bank.parsers.paper_markup import INLINE_IMAGE_MARKER, strip_inline_html
from question_bank.parsers.paper_numbering import MAIN_QUESTION_MARKER


def choice_answer_from_text(value: str) -> str:
    values = _choice_answer_values(value)
    return values[0] if values else ""


def _choice_answer_values(value: str) -> list[str]:
    text = strip_inline_html(str(value or "")).strip()
    text = MAIN_QUESTION_MARKER.sub("", text)
    values = re.findall(
        r"(?:故\s*选|选择|选\s*[:：]|答\s*案\s*(?:是|为|选)?\s*[:：]?"
        r"|答\s*[:：]|【答案】)\s*[:：]?\s*([A-Da-d]+)(?![A-Za-z])",
        text,
    )
    bare = re.fullmatch(
        r"\s*([A-Da-d]+)\s*[。．.；;]?\s*",
        text,
    )
    if bare:
        values.append(bare.group(1))
    return list(dict.fromkeys(value.upper() for value in values))


def apply_answer_evidence(block: dict[str, Any], sources: list[dict[str, Any]]) -> None:
    """Keep explicit answer locations, and never silently choose a conflicting result."""
    kind = block.get("question_type")
    if kind not in {"choice", "fill_blank"}:
        return
    evidence = []
    for source in sources:
        text = strip_inline_html(INLINE_IMAGE_MARKER.sub(" ", str(source.get("text") or ""))).strip()
        if kind == "choice":
            values = _choice_answer_values(text)
        else:
            values = [clean_local_answer_text(value) for value in re.findall(
                r"(?:【答案】|故答案为\s*[:：]?|答案(?:是|为)\s*[:：]?)\s*([^。\n；;【]+)", text
            )]
        for value in values:
            if value:
                evidence.append({**{key: value for key, value in source.items() if key != "text"}, "value": value})
    values = list(dict.fromkeys(re.sub(r"\s+", "", e["value"]) for e in evidence))
    block["answer_evidence"] = evidence
    if len(values) > 1:
        block.update(canonical_answer="", accepted_forms=[], local_answer_trusted=False, needs_review=True)
        block.setdefault("parse_warnings", []).append(
            f"{block['question_id']} 同题答案不一致（{'、'.join(values)}），请核对答案与解析。"
        )
    elif kind == "choice" and values:
        canonical = values[0]
        block["canonical_answer"] = canonical
        block["accepted_forms"] = [canonical]
        block["local_answer_trusted"] = bool(re.fullmatch(r"[A-D]", canonical))
        block["needs_review"] = not block["local_answer_trusted"]
        if not block.get("answer_text"):
            block["answer_text"] = canonical
    elif kind == "choice" and block.get("canonical_answer"):
        block.update(local_answer_trusted=False, needs_review=True)
        block["answer_evidence"] = [{"kind": "sequence", "value": block["canonical_answer"]}]
        block.setdefault("parse_warnings", []).append("答案仅按出现顺序推测，未找到同题的明确题号或表格关系，请核对。")
    if not block.get("canonical_answer") and not block.get("answer_text") and not block.get("analysis"):
        block["needs_review"] = True


def clean_local_answer_text(value: Any) -> str:
    text = str(value or "").strip()
    text = re.sub(r"^[：:，,、;\s]+|[。．，,、;\s]+$", "", text)
    text = text.replace("°", "").strip() if re.fullmatch(r"[\d.]+°", text) else text
    text = re.sub(r"\s+", " ", text).strip()
    if not text or text in {"解", "如下", "见解析"}:
        return ""
    return text[:120]
