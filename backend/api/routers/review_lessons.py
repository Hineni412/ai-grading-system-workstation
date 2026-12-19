"""The exam-owned lesson workflow embedded in the results center."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response

from backend.api.app import ApiError
from backend.api.dependencies import (
    get_data_root,
    get_grading_db,
    get_job_file_service,
    get_job_manager,
    get_question_bank_db_path,
    get_reports_dir,
)
from backend.api.routers.jobs import _job_response
from backend.api.routers.sessions import _require_session
from backend.api.schemas.review_lessons import (
    LessonExport,
    LessonPreview,
    LessonRefresh,
    LessonRevision,
    LessonSave,
)
from backend.file_access import ControlledFileError
from backend.files.service import JobFileNotFound, JobFileUnavailable
from backend.media.service import ReviewMediaService
from backend.review_lessons.content import classroom_deck
from backend.review_lessons.exporter import render_handout
from backend.review_lessons.jobs import submit_export
from backend.review_lessons.plan import apply_plan, validate_plan
from backend.review_lessons.source import build, source_version
from backend.review_lessons.stage import (
    materials,
    render_stage,
    sample_preview,
    variant_ids,
)
from backend.review_lessons.store import LOCK, LessonError, LessonStore
from backend.review_lessons.variants import live_variant_ids, selected_variant_content

router = APIRouter(prefix="/sessions/{session_id}/review-lesson", tags=["reports"])

_ASSETS = {
    "player.css": "text/css; charset=utf-8",
    "player_dom.js": "text/javascript; charset=utf-8",
    "player.js": "text/javascript; charset=utf-8",
}


@dataclass
class Scope:
    db: object
    store: LessonStore
    session_id: int
    class_name: str
    reports_dir: Path
    data_root: Path
    bank_path: Path

    def build(self, **saved):
        return build(self.db, session_id=self.session_id, class_name=self.class_name,
                     reports_dir=self.reports_dir, data_root=self.data_root, bank_path=self.bank_path,
                     **saved)

    def sync_scores(self, revision):
        return self.store.sync_scores(revision, self.results_version, self.build)

    def results_version(self):
        return source_version(self.db, self.session_id, self.reports_dir, self.bank_path)

    def media(self):
        return ReviewMediaService(self.db, data_root=self.data_root, exams_dir=self.data_root / "exams",
                                  templates_dir=self.data_root / "templates", enable_crop_cache=False)

    def source(self, source_id):
        draft = self.store.load()
        if source_id != draft["source_id"]:
            raise LessonError("讲评来源已变化，请重新加载。", "review_lesson_source_changed", 409)
        return self.store.source_deck(source_id)

    def response(self, draft, *, deck=True, sample_review=()):
        changed = bool(draft and self.results_version() != draft["source_version"])
        working = None
        if deck and draft:
            working = self.store.working_deck(draft)
            working.pop("classroom", None)
            working.pop("stage", None)
            for card in working["cards"].values():
                for item in card["items"]:
                    for field in ("lost_students", "wrong_answers"):
                        item.pop(field, None)
                    for topic in item.get("topics", ()):
                        topic.pop("student_ids", None)
                    for part in item["parts"]:
                        for step in part["steps"]:
                            step.pop("first_loss_students", None)
                    for pool in (item.get("lesson_samples") or {}).values():
                        for sample in pool:
                            sample.pop("marks", None)
                            sample.pop("answer_html", None)
        public_draft = None if draft is None else {
            key: value for key, value in draft.items() if key not in {"backup_slots", "content_source_id"}}
        return {"draft": public_draft, "deck": working, "source_changed": changed,
                    "sample_review": list(sample_review),
                    "can_restore_refresh": self.store.can_restore_refresh(draft),
                    "legacy_draft": self.store.legacy_path.is_file()}


def scope(session_id: int, db: Annotated[object, Depends(get_grading_db)],
          reports_dir: Annotated[Path, Depends(get_reports_dir)], data_root: Annotated[Path, Depends(get_data_root)],
          bank_path: Annotated[Path, Depends(get_question_bank_db_path)], class_name: str = Query(default="")):
    _require_session(db.sessions, session_id)
    try:
        yield Scope(db, LessonStore(reports_dir, session_id, class_name), session_id, class_name, reports_dir, data_root, bank_path)
    except LessonError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


LessonScope = Annotated[Scope, Depends(scope)]
JobManager = Annotated[object, Depends(get_job_manager)]
JobFiles = Annotated[object, Depends(get_job_file_service)]


@router.get("")
def get_lesson(ctx: LessonScope):
    return ctx.response(ctx.store.load(False))


@router.post("")
def create_lesson(ctx: LessonScope):
    return ctx.response(ctx.store.create(ctx.build))


@router.put("")
def save_lesson(request: LessonSave, ctx: LessonScope):
    draft = ctx.store.save(request.revision, request.plan.model_dump(mode="json"))
    return ctx.response(draft, deck=False)


@router.post("/refresh")
def refresh_lesson(request: LessonRefresh, ctx: LessonScope):
    if request.sync_scores:
        draft, _, review = ctx.sync_scores(request.revision)
        return ctx.response(draft, sample_review=review)
    if request.source_id:
        return ctx.response(ctx.store.apply_refresh(request.revision, request.source_id))
    return ctx.store.propose_refresh(request.revision, ctx.build)


@router.post("/restore-before-refresh")
def restore_before_refresh(request: LessonRevision, ctx: LessonScope):
    return ctx.response(ctx.store.restore_before_refresh(request.revision))


@router.get("/cards/{card_id}/content")
def card_content(card_id: str, ctx: LessonScope, source_id: str | None = None):
    draft = ctx.store.load()
    if source_id is not None and source_id != draft["source_id"]:
        raise LessonError("讲评来源已变化，请重新读取题图。", "review_lesson_source_changed", 409)
    if card_id not in draft["plan"]["cards"]:
        raise LessonError("当前讲评来源中没有这张题卡。", status=404)
    return ctx.store.draft_content(draft, card_id)


@router.post("/stage")
def preview_stage(request: LessonPreview, source_id: str, ctx: LessonScope):
    # Editing a plan is independent of autosave. Read only the matching, immutable source.
    source = ctx.source(source_id)
    plan = request.plan.model_dump(mode="json")
    validate_plan(source, plan)
    deck = apply_plan(source, plan)
    variants = selected_variant_content(deck, ctx.bank_path, ctx.data_root, ids=variant_ids(deck))
    html, _, _ = render_stage(deck, ctx.media(), variants, "classroom",
                              start=request.question, page=request.page)
    return JSONResponse({"html": html}, headers={"Cache-Control": "no-store"})


@router.get("/materials")
def variant_materials(source_id: str, question: str, ctx: LessonScope):
    result = materials(ctx.source(source_id), question, ctx.bank_path, ctx.data_root)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/sample")
def preview_sample(source_id: str, question: str, key: str, ctx: LessonScope):
    result = sample_preview(ctx.source(source_id), question, key, ctx.media())
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/classroom")
def classroom_preview(revision: int, ctx: LessonScope, card_id: str | None = None):
    draft = ctx.store.check_revision(revision)
    if card_id is not None and card_id not in draft["plan"]["cards"]:
        raise LessonError("当前讲评来源中没有这张题卡。", status=404)
    media = ctx.media()
    deck = classroom_deck(ctx.store, draft, media, bank_path=ctx.bank_path,
                          data_root=ctx.data_root, card_id=card_id)
    return JSONResponse(deck, headers={"Cache-Control": "no-store"})


@router.get("/handout", response_class=HTMLResponse)
def teacher_handout(revision: int, ctx: LessonScope, download: bool = False):
    draft = ctx.store.check_revision(revision)
    document = render_handout(ctx.store.working_deck(draft), draft)
    headers = {"Cache-Control": "no-store"}
    if download:
        from urllib.parse import quote
        filename = quote(f"教师手持讲评单_v{revision}.html")
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{filename}"
    return HTMLResponse(document, headers=headers)


@router.post("/generation-source")
def generation_source(source_id: str, item_id: str, revision: int, ctx: LessonScope,
                      step_id: str = "", error_id: str = ""):
    import re
    from html import unescape
    from backend.review_lessons.presentation_assets import PresentationAssets
    from question_bank.generation.board import Board, digest
    from question_bank.generation.weduboard import safe_text

    draft = ctx.store.check_revision(revision)
    if draft["source_id"] != source_id or ctx.results_version() != draft["source_version"]:
        raise LessonError("讲评资料已更新，请刷新后再选母题。", "generation_source_changed", 409)
    deck = ctx.store.working_deck(draft)
    item = next((i for c in deck["cards"].values() for i in c["items"] if i["id"] == item_id), None)
    if not item or not item["bank_id"]:
        raise LessonError("请先确认讲评题与题库的关联。", "generation_source_missing", 422)
    # Check full titles before truncation. A label may contain a bare name or
    # candidate code even if it has no explicit identity field.
    privacy = PresentationAssets(deck.get("classroom") or {})
    def clean(value, limit=140):
        text = " ".join(re.sub(r"<[^>]*>", " ", unescape(str(value or ""))).split())
        if not text or privacy.text(text, student=True) != text:
            return ""
        try:
            return safe_text(text)[:limit]
        except ValueError:
            return ""

    selected = None
    targets = []
    for part in item["parts"]:
        for index, step in enumerate(part["steps"], 1):
            # Only the rubric task and evaluated step belong here. results_html
            # may contain the original answer; samples/transcripts belong to pupils.
            criterion = clean(step.get("task_html"))
            step_name = clean(step.get("title")) or "、".join(
                filter(None, (clean(k.get("name")) for k in step.get("keys", []))))
            part_label = clean(part["label"], 30)
            description = " · ".join(filter(None, (part_label, f"第{index}步", step_name)))[:140]
            for error in step["errors"]:
                if error.get("predicted") or (error.get("count") or 0) <= 0 or not error.get("title"):
                    continue
                label = clean(error["title"], 120)
                if not label:
                    continue
                target_id = digest([source_id, revision, item_id, step["id"], error["id"]])
                if (step_id, error_id) == (step["id"], error["id"]):
                    selected = target_id
                targets.append({"id": target_id, "target_step": description, "correct_requirement": criterion,
                                "part": part_label, "point": step["id"], "label": label,
                                "count": error["count"], "revision": revision})
    if (step_id or error_id) and not selected:
        raise LessonError("错因已变化或含个人信息，请重新选择。", "generation_target_changed", 409)
    key = Board(ctx.bank_path, ctx.data_root).source(item["bank_id"], 90, 120, targets)
    return {"card": key, "target": selected}


@router.get("/basket-variants")
def basket_variants(revision: int, ctx: LessonScope):
    draft = ctx.store.check_revision(revision)
    deck = ctx.store.working_deck(draft)
    configured = any(ip.get("teaching") for card in draft["plan"]["cards"].values() for ip in card["items"].values())
    ids = live_variant_ids(deck, ctx.bank_path, ids=variant_ids(deck) if configured else None)
    return JSONResponse({"ids": ids}, headers={"Cache-Control": "no-store"})


@router.post("/exports")
def export_lesson(request: LessonExport, ctx: LessonScope, manager: JobManager,
                  file_service: JobFiles):
    with LOCK:
        draft, synced, review = ctx.sync_scores(request.revision)
        state = ctx.response(draft, deck=synced, sample_review=review)
        if state["source_changed"]:
            raise LessonError("成绩仍在更新，请稍后重试导出。", "review_lesson_source_changed", 409)
        job = _job_response(submit_export(ctx.store, draft, manager, file_service,
                                         bank_path=ctx.bank_path, data_root=ctx.data_root, mode=request.exportMode)).model_dump()
        return {**job, "lesson": state if synced else None}


@router.get("/exports/{job_id}/html", response_class=HTMLResponse)
def preview_lesson(job_id: int, ctx: LessonScope, manager: JobManager, file_service: JobFiles):
    job = manager.get(job_id)
    if not job or job.job_type != "review_lesson_export" or job.payload.get("session_id") != ctx.session_id or job.payload.get("class_name") != ctx.class_name:
        raise LessonError("当前范围没有这份课件。", status=404)
    try:
        file = file_service.resolve(job)
        return HTMLResponse(file.path.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})
    except (ControlledFileError, JobFileNotFound, JobFileUnavailable, OSError) as exc:
        raise LessonError("课件尚未完成或下载副本已清理，请重新预览或导出。", status=409) from exc


@router.get("/assets/{name}")
def player_asset(name: str):
    mime = _ASSETS.get(name)
    if mime is None:
        raise ApiError(404, "review_lesson_asset_missing", "没有这份课堂资源。")
    path = Path(__file__).resolve().parents[3] / "backend" / "review_lessons" / "assets" / name
    if name == "player.css":
        from question_bank.services.calculation_layout import CALCULATION_CSS
        return Response(path.read_text(encoding="utf-8") + CALCULATION_CSS, media_type=mime)
    return Response(path.read_bytes(), media_type=mime)
