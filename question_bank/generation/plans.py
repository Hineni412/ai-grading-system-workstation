"""Immutable single-parent request plans. Only opaque identifiers enter the job store."""
import base64
from io import BytesIO
import json
import re
import time

from PIL import Image

from question_bank.services.asset_path_service import resolve_question_bank_asset_path
from . import figures
from .board import Conflict, card, digest, row, uid, version
from .training import training_context
from .weduboard import Params, RULES, branch, compact, unresolved


def figure(board, db, source, question):
    if question.get("figures", {}).get("stem"):
        return figures.image(board.root, question)
    if not source["question_id"] or not question["needsFigure"]:
        raise ValueError("没有可附带的母题图")
    q = row(db, "SELECT * FROM questions WHERE id=? AND is_deleted=0", source["question_id"])
    # Only an explicitly embedded stem asset is eligible. Never guess from answer assets.
    paths = re.findall(r"\[\[IMAGE:([^|\]]+)", q["question_text"], re.I)
    if len(paths) != 1 or source["version"] != source["head"]:
        raise ValueError("当前版本没有唯一可确认的题图，请填写图形条件")
    path = resolve_question_bank_asset_path(paths[0], data_root=board.root)
    if not path.is_file() or path.stat().st_size > 4_000_000:
        raise ValueError("题图不存在或超过 4 MB")
    out = BytesIO()
    with Image.open(path) as im:
        if im.width * im.height > 12_000_000:
            raise ValueError("题图尺寸过大")
        im.thumbnail((1800, 1800))
        im.convert("RGB").save(out, format="JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def learning_context(target):
    if not target:
        return None
    context = {"observed_error": target["label"],
               "training_requirement": "设计必须用到目标步骤的变式，不能绕过这一易错点。",
               "assessment_focus": "解析中单独说明该步骤的判定依据。"}
    for key in ("target_step", "correct_requirement"):
        if target.get(key):
            context[key] = target[key]
    return context


def prepare(board, request, routes, *, adopt=False, basket=False):
    if not routes:
        raise Conflict("生题模型未启用。可以整理母题，当前不会发出请求。")
    with board.tx(write=True) as db:
        c = card(db, request.card, request.version)
        profile = routes.profile
        key, phase = uid(), request.phase
        q = version(db, c["node_id"], c["version"])
        params = request.params
        drawing = None
        target = None
        image = None
        replaced = None
        if phase == "generate":
            if not params:
                raise ValueError("缺少出题要求")
            if c["state"] == "draft":
                raise Conflict("请先保留草稿")
            if request.target:
                target = next((x for x in json.loads(c["targets"]) if x["id"] == request.target), None)
                if not target:
                    raise Conflict("错因已改变，请重新选择")
                params = Params.model_validate({**params.model_dump(), "goal": "。".join(
                    filter(None, [params.goal.strip(), "针对以下易错步骤设计变式：" + target["label"]]))})
            if params.send_figure:
                image = figure(board, db, c, q)
            if q.get("needsFigure") and not (params.figure_conditions.strip() or image):
                raise ValueError("源题含图，请填写已确认的图形条件或附图")
            slots = params.plan()
        elif phase == "figure":
            if c["published"] or not request.figure_target:
                raise Conflict("请在未入库的变式上选择配图位置")
            origin = row(db, """SELECT r.plan FROM generation_runs r JOIN question_derivations d
                             ON d.run_id=r.id WHERE d.child_id=?""", c["node_id"])
            original = json.loads(origin["plan"])["params"]
            params = None
            drawing = dict(target=request.figure_target, settings={
                "grade": original["grade"], "figure_instruction": request.instruction,
                "reuse_stem": True, "figure_conditions": original.get("figure_conditions", "")})
            slots = [figures.LABEL[request.figure_target]]
        elif phase == "replace":
            if c["state"] == "bank":
                raise Conflict("已入库题请使用继续出题")
            previous = row(db, """SELECT d.*,r.plan,r.card_id FROM question_derivations d
                 JOIN generation_runs r ON r.id=d.run_id WHERE d.child_id=?""", c["node_id"])
            replaced = c["id"]
            c = card(db, previous["card_id"], previous["parent_version"])
            old = json.loads(previous["plan"])
            target = old["target"]
            params = Params.model_validate({**old["params"], "type_mix": {q["type"]: 1}})
            slots = params.plan()
            q = version(db, c["node_id"], c["version"])
            image = old["image"]
        else:
            params = None
            if c["published"] or (not adopt and not c["reviewed"]):
                raise Conflict("请先核对当前草稿，补齐必需的题图条件")
            if unresolved(q):
                raise Conflict("请先修订题目，解决条件不足、歧义或超纲提示后再复核")
            if db.execute("SELECT 1 FROM generation_checks WHERE node_id=? AND version=?",
                          (c["node_id"], c["version"])).fetchone():
                raise Conflict("本版已有验题记录，请查看结果或修订后再验")
            slots = [q["type"]]
        depth = row(db, """WITH RECURSIVE chain(n) AS (SELECT ? UNION ALL
                    SELECT d.parent_id FROM question_derivations d JOIN chain ON d.child_id=chain.n)
                    SELECT count(*)-1 AS depth FROM chain""", c["node_id"])["depth"]
        avoid = [q["stem"][:1000]]
        learning = learning_context(target)
        if params:
            for r in db.execute("""SELECT v.content FROM question_derivations d JOIN lineage_nodes n ON n.id=d.child_id
                      JOIN question_content_versions v ON v.node_id=n.id AND v.version=n.head
                      WHERE d.parent_id=? ORDER BY d.rowid DESC LIMIT 9""", (c["node_id"],)):
                avoid.append(json.loads(r[0])["stem"][:1000])
            preview = branch(q, params, 0, avoid, depth, image, learning)
            count = sum(m != "off" for m in (params.stem_figure, params.explanation_figure))
            limit = len(slots) * (1 + count) * (1 + int(request.repair))
        elif drawing:
            preview = figures.request(q, **drawing)
            limit = 1 + int(request.repair)
        else:
            preview = figures.solve(board.root, q)
            if isinstance(preview[1]["content"], list):
                image = preview[1]["content"][1]["image_url"]["url"]
            limit = 3
        plan = dict(upstream=RULES["commit"], template="BRANCH_SYSTEM" if params else "independent_solve_v1+A+B",
                    prompt_hash=digest(RULES), model=profile, models=routes.models, params=params.model_dump() if params else None,
                    target=target, image=image, depth=depth, avoid=avoid, replaces=replaced,
                    phase=phase, card=c["id"], node=c["node_id"], version=c["version"], source_hash=digest(q),
                    slots=slots, repair=bool((params or drawing) and request.repair), limit=limit, x=c["x"], y=c["y"])
        if params or drawing or image:
            plan["renderer"] = figures.REVISION
        if drawing:
            plan.update(drawing=drawing, template="FIGURE_SYSTEM")
        if learning:
            plan["learning"] = learning
        if phase == "check":
            plan["verification_hash"] = digest(preview)
            plan["training_context"] = training_context(db, c["node_id"])
        if adopt:
            plan.update(adopt=True, basket=basket)
        hashed = digest(plan)
        db.execute("""INSERT INTO generation_runs(id,board_id,card_id,node_id,version,plan,plan_hash,phase,status,expires)
                    VALUES(?,'math',?,?,?,?,?,?,'planned',?)""",
                   (key, c["id"], c["node_id"], c["version"], compact(plan), hashed, phase, int(time.time())+900))
        return dict(id=key, plan_hash=hashed, model=profile, models=routes.models, slots=slots, limit=limit, attached=bool(image),
                    image=image, system=preview[0]["content"],
                    figure_plan=({key: plan["params"][key] for key in
                                  ("stem_figure","explanation_figure","figure_instruction","reuse_stem")} if params else None),
                    preview=preview[1]["content"] if not image else preview[1]["content"][0]["text"],
                    goal=params.goal if params else "", learning=learning,
                    preferences=params.preferences() if params else "")


def current(db, run_id, hashed, profile):
    run = row(db, "SELECT * FROM generation_runs WHERE id=? AND board_id='math'", run_id)
    plan = json.loads(run["plan"])
    if (run["plan_hash"] != hashed or digest(plan) != hashed or plan["model"] != profile
            or plan.get("renderer", figures.REVISION) != figures.REVISION
            or plan["prompt_hash"] != digest(RULES) or run["expires"] < time.time()):
        raise Conflict("计划过期或模型配置已变化，请重新预估")
    c = card(db, run["card_id"], run["version"])
    if c["head"] != c["version"] or (run["phase"] == "check" and not plan.get("adopt") and not c["reviewed"]):
        raise Conflict("母题或核对状态已改变，请重新确认")
    if plan["target"] and plan["target"] not in json.loads(c["targets"]):
        raise Conflict("讲评资料已更新，请重新确认")
    return run, plan


def confirm(board, run_id, hashed, profile):
    with board.tx(write=True) as db:
        run, _ = current(db, run_id, hashed, profile)
        token = run["confirmation"] or uid()
        db.execute("UPDATE generation_runs SET confirmation=? WHERE id=?", (token, run_id))
        return dict(confirmation_id=token)


def submit(board, manager, request, routes):
    profile = routes.profile if routes else None
    with board.tx(write=True) as db:
        existing = db.execute("SELECT * FROM generation_runs WHERE submit_token=?", (request.submit_token,)).fetchone()
        if existing:
            if (request.id, request.plan_hash, request.confirmation_id) != (
                    existing["id"], existing["plan_hash"], existing["confirmation"]):
                raise Conflict("提交凭据与计划不符")
            return dict(run_id=request.id, job_id=existing["job_id"])
        run, plan = current(db, request.id, request.plan_hash, profile)
        if run["status"] != "planned" or run["confirmation"] != request.confirmation_id:
            raise Conflict("请确认本次请求，已受理的任务不能重复提交")
        if run["phase"] == "check" and db.execute(
            "SELECT 1 FROM generation_checks WHERE node_id=? AND version=?", (run["node_id"], run["version"])
        ).fetchone():
            raise Conflict("此版本已复核，不再重复发送")
        if db.execute("""SELECT 1 FROM generation_runs WHERE board_id='math'
                      AND status IN ('queued','running') AND (card_id=? OR (phase!='check' AND ?!='check'))""",
                      (run["card_id"], run["phase"])).fetchone():
            raise Conflict("该题已有任务正在处理")
        if plan.get("adopt"):
            c = card(db, run["card_id"], run["version"])
            if c["published"]:
                raise Conflict("该题已经入库，请刷新")
            db.execute("UPDATE generation_board_cards SET reviewed=1 WHERE id=?", (c["id"],))
            db.execute("INSERT INTO generation_reviews(card_id,version,action) VALUES(?,?,?)",
                       (c["id"], c["version"], "adopt_basket" if plan["basket"] else "adopt"))
        db.execute("UPDATE generation_runs SET status='queued',submit_token=? WHERE id=?", (request.submit_token, request.id))
        db.executemany("INSERT INTO generation_items(run_id,slot,kind,status) VALUES(?,?,?,'pending')",
                       [(request.id, i, t) for i,t in enumerate(plan["slots"])])
    try:
        job = manager.generation_dispatch.submit(request.id, routes)
    except Exception:
        with board.tx(write=True) as db:
            db.execute("UPDATE generation_runs SET status='failed' WHERE id=? AND status='queued'", (request.id,))
        raise
    with board.tx(write=True) as db:
        db.execute("UPDATE generation_runs SET job_id=? WHERE id=?", (job.id, request.id))
    return dict(run_id=request.id, job_id=job.id)
