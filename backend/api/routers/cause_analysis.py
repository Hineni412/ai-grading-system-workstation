"""Scoped, read-only drill-downs. A stale selection must never resolve to a different roster."""
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response

from backend.api.app import ApiError
from backend.api.dependencies import get_grading_db, get_reports_dir
from backend.api.routers.sessions import _require_active_session
from backend.cause_analysis import history, load_analysis, prior_members

router = APIRouter(prefix="/sessions/{session_id}/class-analysis/cause-analysis")


def _analysis(session_id: int, response: Response, class_name: str = "",
              limit: str = Query("3", pattern="^(1|3)$"),
              db=Depends(get_grading_db), reports_dir: Path = Depends(get_reports_dir)):
    _require_active_session(db.sessions, session_id)
    response.headers["Cache-Control"] = "no-store"
    return load_analysis(db, int(session_id), reports_dir, class_name, int(limit))


def _checked(revision: str, data=Depends(_analysis)):
    if revision != data.revision:
        raise ApiError(409, "cause_revision_changed", "成绩或范围有变化，请重新加载。")
    return data


def _selected(fn, *args):
    try:
        return fn(*args)
    except LookupError as exc:
        raise ApiError(404, "cause_not_found", "当前范围内没有这条记录。") from exc


@router.get("")
def overview(data=Depends(_analysis)):
    return data.summary()


@router.get("/detail")
def detail(axis: Literal["skill", "kind", "missing", "methods"], key: str, data=Depends(_checked)):
    return _selected(data.detail, axis, key)


@router.get("/prerequisites")
def prerequisites(key: str, base: str, data=Depends(_checked), db=Depends(get_grading_db),
                  reports_dir: Path = Depends(get_reports_dir)):
    return _selected(prior_members, db, reports_dir, data, key, base)


@router.get("/history")
def student_history(axis: Literal["skill", "kind"], key: str, student_id: int, base: str = "",
                    older: bool = True, related: str = "", data=Depends(_checked), db=Depends(get_grading_db),
                    reports_dir: Path = Depends(get_reports_dir)):
    return _selected(history, db, reports_dir, data, axis, key, base, student_id, older, related)
