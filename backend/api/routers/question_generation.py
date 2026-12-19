from pathlib import Path
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from backend.api.app import ApiError
from backend.api.dependencies import get_data_root, get_job_manager, get_question_bank_db_path
from backend.jobs.manager import JobManager
from question_bank.generation import adoption, figures, plans
from question_bank.generation.board import Board, Conflict, row
from question_bank.generation.weduboard import Params


def protect(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        yield
    except figures.FigureError as exc:
        raise ApiError(422, "figure_invalid", str(exc)) from exc
    except Conflict as exc:
        raise ApiError(409, "generation_conflict", str(exc)) from exc
    except ValidationError as exc:
        raise ApiError(422, "generation_invalid", "请核对文字长度、题型、答案与分步给分") from exc
    except (ValueError, OSError) as exc:
        raise ApiError(422, "generation_invalid", "请检查题面、目标、图形条件和隐私信息") from exc


router = APIRouter(prefix="/api/question-generation", dependencies=[Depends(protect)])


def workspace(path: Path = Depends(get_question_bank_db_path), root: Path = Depends(get_data_root)):
    return Board(path, root)


Workspace = Annotated[Board, Depends(workspace)]
Manager = Annotated[JobManager, Depends(get_job_manager)]
Key = Annotated[str, Field(pattern="^[a-f0-9]{32}$")]
Coordinate = Annotated[float, Field(ge=-1000000, le=1000000, allow_inf_nan=False)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Point(Strict):
    id: Key
    x: Coordinate
    y: Coordinate


class Layout(Strict):
    revision: int
    points: list[Point] = Field(max_length=2000)
    x: Coordinate
    y: Coordinate
    zoom: float = Field(ge=.25, le=2)
    ink: list[list[tuple[Coordinate, Coordinate]]] = Field(default_factory=list, max_length=300)


class Source(Strict):
    id: int = Field(gt=0)
    x: Coordinate
    y: Coordinate


class Card(Strict):
    card: Key
    version: int = Field(gt=0)


class Decision(Card):
    action: Literal["edit", "review", "unreview", "remove", "keep"]
    draft: dict | None = None


class Plan(Card):
    phase: Literal["generate", "replace", "check", "figure"]
    figure_target: Literal["stem", "explanation"] | None = None
    instruction: str = Field(default="", max_length=300)
    params: Params | None = None
    target: str | None = Field(default=None, max_length=128)
    repair: bool = False


class Confirm(Strict):
    id: Key
    plan_hash: str = Field(pattern="^[a-f0-9]{64}$")


class Adoption(Card):
    model: str = Field(min_length=1, max_length=256)
    basket: bool = False
    submit_token: Key


class Submit(Confirm):
    confirmation_id: Key
    submit_token: Key


def routes(manager):
    dispatch = getattr(manager, "generation_dispatch", None)
    return dispatch.current() if dispatch else None


def profile(manager):
    selected = routes(manager)
    return selected.profile if selected else None


@router.get("/board")
def read(board: Workspace, manager: Manager):
    state = board.snapshot()
    # Do not retry a request on reconnect. Mark abandoned job records for reconciliation.
    for run in state["runs"]:
        if run["status"] in ("queued", "running"):
            if not run["job_id"]:
                with board.tx() as db:
                    created = row(db, "SELECT unixepoch(created_at) AS created FROM generation_runs WHERE id=?", run["id"])
                if time.time() - created["created"] < 60:
                    continue
            job = manager.get(run["job_id"]) if run["job_id"] else None
            if not job or job.status in ("cancelled", "failed", "interrupted", "paused"):
                with board.tx(write=True) as db:
                    state_name = "unknown" if run["calls"] else "cancelled"
                    db.execute("UPDATE generation_runs SET status=? WHERE id=? AND job_id IS ? AND status IN ('queued','running')",
                               (state_name, run["id"], run["job_id"]))
                    run["status"] = state_name
    selected = routes(manager)
    return {**state, "model": selected.profile if selected else None,
            "models": selected.models if selected else None}


@router.patch("/board")
def save(body: Layout, board: Workspace):
    if sum(map(len, body.ink)) > 40000:
        raise ApiError(422, "ink_limit", "请先整理画布笔迹")
    board.save(body.revision, body.model_dump(exclude={"points", "revision"}), body.points)
    return {"revision": body.revision + 1}


@router.get("/sources")
def search(board: Workspace, term: str = Query("", max_length=120), generated: bool = False):
    return {"items": board.search(term.strip(), generated)}


@router.post("/sources")
def source(body: Source, board: Workspace):
    return {"card": board.source(body.id, body.x, body.y)}


@router.get("/figures/{sha}")
def figure_asset(sha: str, board: Workspace):
    return Response(figures.pixels(board.root, sha), media_type="image/png",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/history/{key}")
def history(key: str, board: Workspace):
    return board.history(key)


@router.post("/decisions")
def decide(body: Decision, board: Workspace):
    board.decision(body.card, body.version, body.action, body.draft)
    return {"ok": True}


@router.post("/plans")
def plan(body: Plan, board: Workspace, manager: Manager):
    return plans.prepare(board, body, routes(manager))


@router.post("/adoptions", status_code=202)
def adopt(body: Adoption, board: Workspace, manager: Manager):
    """One explicit teacher action authorizes just this version and at most three calls."""
    selected = routes(manager)
    if not selected or body.model != selected.profile:
        raise Conflict("模型配置已改变，请刷新后再采用")
    with board.tx() as db:
        old = db.execute("""SELECT id,job_id,card_id,version,json_extract(plan,'$.basket') AS basket
            FROM generation_runs WHERE submit_token=?""", (body.submit_token,)).fetchone()
        if old:
            if (old["card_id"], old["version"], old["basket"]) != (body.card, body.version, body.basket):
                raise Conflict("提交凭据与采用版本不符")
            return dict(run_id=old["id"], job_id=old["job_id"])
    intent = Plan(card=body.card, version=body.version, phase="check")
    plan = plans.prepare(board, intent, selected, adopt=True, basket=body.basket)
    auth = plans.confirm(board, plan["id"], plan["plan_hash"], selected.profile)
    request = Submit(id=plan["id"], plan_hash=plan["plan_hash"], submit_token=body.submit_token, **auth)
    return plans.submit(board, manager, request, selected)


@router.post("/confirm")
def confirm(body: Confirm, board: Workspace, manager: Manager):
    return plans.confirm(board, body.id, body.plan_hash, profile(manager))


@router.post("/runs", status_code=202)
def run(body: Submit, board: Workspace, manager: Manager):
    return plans.submit(board, manager, body, routes(manager))


@router.get("/submitted")
def submitted(submit_token: str, board: Workspace):
    with board.tx() as db:
        return row(db, "SELECT id AS run_id,job_id,status FROM generation_runs WHERE submit_token=?", submit_token)


@router.post("/runs/{rid}/receive")
def receive(rid: str, board: Workspace):
    from backend.jobs.question_generation import recover
    return recover(board, rid)


@router.post("/runs/{rid}/cancel")
def cancel(rid: str, board: Workspace, manager: Manager):
    with board.tx() as db:
        run = row(db, "SELECT job_id FROM generation_runs WHERE id=? AND status IN ('queued','running')", rid)
    if not run["job_id"]:
        raise Conflict("任务正在受理，请稍后再试")
    return {"ok": manager.cancel(run["job_id"])}


@router.post("/publications")
def publish(body: Card, board: Workspace, manager: Manager):
    return adoption.publish(board, body.card, body.version, profile(manager))
