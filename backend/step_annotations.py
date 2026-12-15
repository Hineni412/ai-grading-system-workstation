"""Presentation-only step notes and geometry for reports and classroom slides."""
from __future__ import annotations

import re
from pathlib import Path


ANNOTATION_CSS = Path(__file__).with_name("step-annotations.css").read_text(encoding="utf-8")
ISSUE_STATES = {"independent", "carried", "uncertain"}
_GENERIC = re.compile(
    r"(?:(?:本步|该步|本步骤|步骤|答案|结果|目标|要求|评分点|判定点)?未(?:达成|达到要求|完成)"
    r"|(?:结果|答案)?(?:错误|有误|不正确)|失分|待核对?|按.{0,8}(?:有效)?步骤给分)[。.!！]?"
)


def step_number(index: int) -> str:
    return "①②③④⑤⑥⑦⑧⑨⑩"[index - 1] if 1 <= index <= 10 else str(index)


def step_note(step: dict) -> str:
    note = ""
    for field in ("reason", "brief"):
        text = str(step.get(field) or "").strip()
        if text and not _GENERIC.fullmatch(text) and not text.startswith("卷面依据未达到本步要求"):
            note = text
            break
    if step.get("state") == "carried":
        return "受前一步影响" + ("，" + note if note else "")
    goal = str(step.get("goal") or "").strip()
    return note or (f"核对「{goal}」" if goal else "未记录具体原因")


def group_annotations(notes: list[dict]) -> list[dict]:
    """Group only after mapping to a single image. Keep the individual notes in rubric order."""
    groups = []
    for note in notes:
        for rect in note["boxes"]:
            x, y, w, h = rect
            members = [note]
            for i in range(len(groups) - 1, -1, -1):
                other = groups[i]
                ox, oy, ow, oh = other["rect"]
                iw = max(0, min(x + w, ox + ow) - max(x, ox))
                ih = max(0, min(y + h, oy + oh) - max(y, oy))
                if iw * ih < .65 * min(w * h, ow * oh):
                    continue
                members = groups.pop(i)["members"] + members
                left, top = min(x, ox), min(y, oy)
                w, h = max(x + w, ox + ow) - left, max(y + h, oy + oh) - top
                x, y = left, top
            groups.append(dict(rect=(x, y, w, h), members=members))
    return [
        dict(rect=group["rect"], label="".join(dict.fromkeys(n["label"] for n in group["members"])),
             tone="warning" if all(n["tone"] == "warning" for n in group["members"]) else "danger")
        for group in groups
    ]
