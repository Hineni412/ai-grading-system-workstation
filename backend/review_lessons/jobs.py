"""Free classroom export jobs and their frozen input snapshots."""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from backend.file_access import ControlledFileError
from backend.reporting.export_names import safe_filename_fragment
from backend.repositories.grading_database import open_grading_repositories
from backend.media.service import ReviewMediaService
from question_bank.atomic_files import write_json_atomic, write_bytes_atomic

from .content import classroom_deck, ensure_current
from .exporter import render_deck
from .store import LOCK, LessonError, LessonStore, read_json


_EXPORT_LAYOUT_VERSION = 2


def submit_export(store, revision, db, manager, file_service, *, reports_dir, data_root, bank_path):
    with LOCK:
        draft = store.check_revision(revision)
        ensure_current(db, draft, reports_dir=reports_dir, data_root=data_root, bank_path=bank_path)
        jobs, _ = manager.list(session_id=draft["session_id"], job_types=("review_lesson_export",), limit=100)
        for job in jobs:
            payload = job.payload
            # 旧排版的文件保留，新导出按当前排版生成。
            if payload.get("format") != "deck" or payload.get("class_name") != draft["class_name"] \
                    or payload.get("revision") != revision or payload.get("layout_version") != _EXPORT_LAYOUT_VERSION:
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
        write_json_atomic(store.root / "exports" / f"{input_id}.json", draft)
        return manager.submit("review_lesson_export", dict(
            session_id=draft["session_id"], class_name=draft["class_name"],
            revision=revision, input_id=input_id, format="deck", layout_version=_EXPORT_LAYOUT_VERSION,
            report_type="review_lesson_html"))


def run_export(context, *, db_path, reports_dir, data_root, bank_path):
    if context.payload.get("format") != "deck":
        raise LessonError("这份讲评导出任务不是当前格式，请重新导出。", "review_lesson_export_format", 422)
    store = LessonStore(reports_dir, context.payload["session_id"], context.payload["class_name"])
    input_id = context.payload["input_id"]
    # The source-ID parser also validates our identically shaped export UUID.
    store.source_root(input_id)
    draft = read_json(store.root / "exports" / f"{input_id}.json")
    context.raise_if_cancelled()
    context.report(.1, "review_lesson_export", "正在装配已保存的题面与所选原卷")
    db = open_grading_repositories(Path(db_path))
    try:
        media = ReviewMediaService(db, data_root=Path(data_root), exams_dir=Path(data_root) / "exams",
            templates_dir=Path(data_root) / "templates", enable_crop_cache=False)
        deck = classroom_deck(store, draft, media, cancel_check=context.raise_if_cancelled)
        context.report(.85, "review_lesson_export", "正在内嵌公式、图片与课堂交互")
        html = render_deck(deck)
        context.raise_if_cancelled()
        filename = safe_filename_fragment(f"{draft['title']}_{draft['class_name'] or '全部班级'}_讲评课件_v{draft['revision']}", "讲评课件") + ".html"
        target = Path(reports_dir) / "review_lessons" / f"job-{context.job_id}" / filename
        write_bytes_atomic(target, html.encode("utf-8"))
        return dict(file_path=str(target), filename=filename, cards=len(deck["cards"]),
                    samples=len(deck["assets"]), revision=draft["revision"], model_calls=0)
    finally:
        db.close()
