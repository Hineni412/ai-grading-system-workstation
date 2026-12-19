"""Evidence for optional proofreading. Never used as an admission or grading rule."""
from __future__ import annotations

import json
import re
from pathlib import Path

from question_bank.atomic_files import write_json_atomic


def notes_path(root: Path, paper_id: int) -> Path:
    return root / "question_bank" / "rich_content" / f"paper_{paper_id}.review.json"


def read_notes(root: Path, paper_id: int) -> dict:
    path = notes_path(root, paper_id)
    if not path.is_file():
        return {"pages": {}, "issues": []}
    return json.loads(path.read_text(encoding="utf-8"))


def write_notes(root: Path, paper_id: int, notes: dict) -> None:
    write_json_atomic(notes_path(root, paper_id), notes)


def import_notes(parsed, blocks, rich, unassigned, warnings):
    pages = {}
    issues = []

    def note(text, number=""):
        text = str(text).strip()
        if not text or text.startswith("题号从 "):
            return
        if text.startswith("题号不连续") and rich["answer"] and (
            set(rich["answer"]) == set(rich["question"]) == {q.question_number for q in parsed.questions}
        ):
            return
        if text.startswith("浮动配图归属待核对"):
            pair = re.findall(r"Q(\d+)", text)
            if len(pair) == 2:
                number = pair[1]
                text = f"第 {pair[0]}、{pair[1]} 题之间有浮动配图，请对照原卷查看归属。"
                issues[:] = [issue for issue in issues if not (
                    issue["number"] in pair and "未找到对应图片" in issue["message"])]
        if "未找到对应图片" in text and any(
            "之间有浮动配图" in issue["message"] and number in re.findall(r"\d+", issue["message"])
            for issue in issues
        ):
            return
        if not number and (match := re.match(r"^(?:Q(\d+)\b|第\s*(\d+)\s*题)", text)):
            number = match[1] or match[2]
        page = re.search(r"第\s*(\d+)\s*页", text)
        item = {"number": number, "message": text,
                "page": int(page[1]) if page else pages.get(number, 0)}
        if item not in issues:
            issues.append(item)

    for block in blocks:
        number = block["question_id"][1:]
        if page := (block.get("source_position") or {}).get("page"):
            pages[number] = page
    for reason in parsed.review_reasons:
        note(reason)
    for reason in [*unassigned, *warnings]:
        note(reason)
    for block in blocks:
        number = block["question_id"][1:]
        for reason in [*block.get("pdf_layout_issues", ()), *block.get("material_issues", ())]:
            if reason not in warnings:
                note(reason.replace("，尚未发送 AI", ""), number)
    for item in parsed.questions:
        number = item.question_number
        parts = rich["question"].get(number, [])
        if (re.search(r"如下表|见下表|根据下表|如表所示|下表列出", item.question_text)
                and "<table" not in item.question_text and "[[IMAGE:" not in item.question_text
                and not item.image_paths and not any(
                    "<table" in p.get("text", "") or p.get("image_relationships") or "[[IMAGE:" in p.get("text", "")
                    for p in parts)):
            note(f"第 {number} 题引用表格，未找到对应表格，请查看前后题。", number)
        if (re.search(r"如图(?:所示|[，,。])|见下图", item.question_text)
                and not item.image_paths and not item.has_images
                and not any(p.get("image_relationships") or "[[IMAGE:" in p.get("text", "") for p in parts)):
            note(f"第 {number} 题提到配图，未找到对应图片。", number)
        for part in [*parts, *rich["answer"].get(number, [])]:
            for warning in part.get("parse_warnings") or ():
                if isinstance(warning, str):
                    note(warning, number)
    return {"pages": pages, "issues": issues}
