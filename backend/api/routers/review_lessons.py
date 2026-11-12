"""The exam-owned lesson workflow embedded in the results center."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Depends, Query
from fastapi.responses import HTMLResponse, Response

from backend.api.app import ApiError
from backend.api.dependencies import (
    get_grading_db, get_reports_dir, get_data_root, get_question_bank_db_path,
    get_job_manager, get_job_file_service,
)
from backend.api.routers.sessions import _require_session
from backend.api.routers.jobs import _job_response
from backend.api.schemas.review_lessons import LessonRevision, LessonSave, LessonRefresh
from backend.review_lessons.store import LessonStore, LessonError
from backend.review_lessons.source import build, source_version
from backend.review_lessons.plan import apply_plan
from backend.review_lessons.jobs import submit_export
from backend.file_access import ControlledFileError
from backend.files.service import JobFileNotFound, JobFileUnavailable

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

    def build(self):
        return build(self.db, session_id=self.session_id, class_name=self.class_name,
            reports_dir=self.reports_dir, data_root=self.data_root, bank_path=self.bank_path)

    def env(self):
        return dict(reports_dir=self.reports_dir, data_root=self.data_root, bank_path=self.bank_path)

    def response(self, draft, *, deck=True):
        changed = bool(draft and source_version(self.db, **self.env(), session_id=self.session_id) != draft["source_version"])
        working = None
        if deck and draft:
            working = apply_plan(self.store.source_deck(draft["source_id"]), draft["plan"])
        return dict(draft=draft, deck=working, source_changed=changed,
                    can_restore_refresh=(self.store.root / "before-refresh.json").is_file(),
                    legacy_draft=self.store.legacy_path.is_file())


def scope(session_id: int, class_name: str = Query(default=""), db=Depends(get_grading_db),
          reports_dir: Path = Depends(get_reports_dir), data_root: Path = Depends(get_data_root),
          bank_path: Path = Depends(get_question_bank_db_path)):
    _require_session(db.sessions, session_id)
    try:
        yield Scope(db, LessonStore(reports_dir, session_id, class_name), session_id, class_name, reports_dir, data_root, bank_path)
    except LessonError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from exc


@router.get("")
def get_lesson(ctx: Scope = Depends(scope)):
    return ctx.response(ctx.store.load(False))


@router.post("")
def create_lesson(ctx: Scope = Depends(scope)):
    return ctx.response(ctx.store.create(ctx.build))


@router.put("")
def save_lesson(request: LessonSave, ctx: Scope = Depends(scope)):
    draft = ctx.store.save(request.revision, request.plan.model_dump(mode="json"))
    return ctx.response(draft, deck=False)


@router.post("/refresh")
def refresh_lesson(request: LessonRefresh, ctx: Scope = Depends(scope)):
    if request.source_id:
        return ctx.response(ctx.store.apply_refresh(request.revision, request.source_id))
    return ctx.store.propose_refresh(request.revision, ctx.build)


@router.post("/restore-before-refresh")
def restore_before_refresh(request: LessonRevision, ctx: Scope = Depends(scope)):
    return ctx.response(ctx.store.restore_before_refresh(request.revision))


@router.get("/cards/{card_id}/content")
def card_content(card_id: str, ctx: Scope = Depends(scope)):
    draft = ctx.store.load()
    if card_id not in draft["plan"]["cards"]:
        raise LessonError("当前讲评来源中没有这张题卡。", status=404)
    return ctx.store.source_content(draft["source_id"], card_id)


@router.post("/exports")
def export_lesson(request: LessonRevision, ctx: Scope = Depends(scope), manager=Depends(get_job_manager),
                  file_service=Depends(get_job_file_service)):
    return _job_response(submit_export(ctx.store, request.revision, ctx.db, manager, file_service, **ctx.env()))


@router.get("/exports/{job_id}/html", response_class=HTMLResponse)
def preview_lesson(job_id: int, ctx: Scope = Depends(scope), manager=Depends(get_job_manager), file_service=Depends(get_job_file_service)):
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
