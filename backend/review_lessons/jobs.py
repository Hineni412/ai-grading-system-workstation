"""Free classroom export jobs and their frozen input snapshots."""
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from backend.file_access import ControlledFileError
from backend.files.session_originals import originals_state
from backend.media.service import ReviewMediaService
from backend.reporting.export_names import safe_filename_fragment
from backend.repositories.grading_database import open_grading_repositories
from question_bank.atomic_files import write_bytes_atomic, write_json_atomic

from .content import classroom_deck
from .exporter import render_deck
from .stage import render_stage, variant_ids
from .store import LessonError, LessonStore, read_json
from .variants import selected_variant_content

_EXPORT_LAYOUT_VERSION = 6


def submit_export(store, draft, manager, file_service, *, bank_path, data_root, mode=None):
    """The caller holds the lesson lock across score sync and submission."""
    revision = draft["revision"]
    original_state = originals_state(data_root, draft["session_id"])
    version = sha256(json.dumps([draft["source_version"], original_state], ensure_ascii=False).encode()).hexdigest()
    jobs, _ = manager.list(session_id=draft["session_id"], job_types=("review_lesson_export",), limit=100)
    for job in jobs:
        payload = job.payload
        if payload.get("exportMode") != mode or payload.get("format") != "deck" or payload.get("class_name") != draft["class_name"] \
                or payload.get("revision") != revision or payload.get("layout_version") != _EXPORT_LAYOUT_VERSION \
                or payload.get("source_version") != version:
            continue
        if job.status in {"queued", "running"}:
            return job
        if job.status == "succeeded":
            try:
                file_service.resolve(job)
                return job
            except ControlledFileError:
                pass
    input_id = uuid4().hex
    deck = store.working_deck(draft)
    variants = selected_variant_content(deck, bank_path, data_root, ids=variant_ids(deck) if mode else None)
    write_json_atomic(store.root / "exports" / f"{input_id}.json", {**draft, "variant_content": variants})
    return manager.submit("review_lesson_export", {
        "session_id": draft["session_id"], "class_name": draft["class_name"],
        "revision": revision, "input_id": input_id, "exportMode": mode, "format": "deck", "layout_version": _EXPORT_LAYOUT_VERSION, "source_version": version,
        "report_type": "review_lesson_html"})


def run_export(context, *, db_path, reports_dir, data_root, bank_path):
    if context.payload.get("format") != "deck":
        raise LessonError("这份讲评导出任务不是当前格式，请重新导出。", "review_lesson_export_format", 422)
    store = LessonStore(reports_dir, context.payload["session_id"], context.payload["class_name"])
    input_id = context.payload["input_id"]
    # The source-ID parser also validates our identically shaped export UUID.
    store.source_root(input_id)
    draft = read_json(store.root / "exports" / f"{input_id}.json")
    if context.payload.get("layout_version") != _EXPORT_LAYOUT_VERSION:
        # An already queued export used the privacy choices available at submission.
        draft["plan"]["settings"] = {**(draft["plan"].get("settings") or {}), "theme_names": False}
    context.raise_if_cancelled()
    context.report(.1, "review_lesson_export", "正在装配题面、答案与高频错答")
    db = open_grading_repositories(Path(db_path))
    try:
        media = ReviewMediaService(db, data_root=Path(data_root), exams_dir=Path(data_root) / "exams",
            templates_dir=Path(data_root) / "templates", enable_crop_cache=False)
        mode = context.payload.get("exportMode")
        if mode:
            html, cards, samples = render_stage(store.working_deck(draft), media, draft["variant_content"],
                                                mode, cancel=context.raise_if_cancelled)
        else:
            deck = classroom_deck(store, draft, media, bank_path=bank_path, data_root=data_root,
                                  variants=draft.get("variant_content"), cancel_check=context.raise_if_cancelled)
            html = render_deck(deck)
            cards, samples = len(deck["cards"]), len(deck["assets"])
        context.report(.85, "review_lesson_export", "正在内嵌公式、图片与课堂交互")
        context.raise_if_cancelled()
        label = "课堂讲评" if mode == "share" else f"{draft['title']}_{draft['class_name'] or '全部班级'}_讲评课件"
        suffix = f"-{mode}" if mode else ""
        filename = safe_filename_fragment(f"{label}_v{draft['revision']}{suffix}", "讲评课件") + ".html"
        target = Path(reports_dir) / "review_lessons" / f"job-{context.job_id}" / filename
        write_bytes_atomic(target, html.encode("utf-8"))
        return {"file_path": str(target), "filename": filename, "cards": cards,
                    "samples": samples, "revision": draft["revision"], "model_calls": 0}
    finally:
        db.close()
