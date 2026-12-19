"""One request per slot. Save each reply before validation; never resend an uncertain call."""
import json
import re
import time

from pydantic import ValidationError

from question_bank.generation import adoption, figures
from question_bank.generation.verification import compare
from question_bank.generation.training import InvalidTraining, validate_training
from question_bank.current_knowledge import CurrentFineTermResolver
from question_bank.generation.board import Board, Conflict, add_card, card, digest, row, run_usage, uid, version
from question_bank.generation.weduboard import (
    Params, Question, RULES, branch, compact, duplicate, repair, safe_text,
)
from backend.jobs.manager import JobCancellationRequested
from .generation_models import GatewayModel as GatewayModel, GenerationDispatch, role_for


def register(manager, path, root, model=None, *, grading_path=None):
    board = Board(path, root)
    dispatch = manager.generation_dispatch = GenerationDispatch(manager, model)
    def run(context):
        rid = context.payload["run_id"]
        result = execute(context, board, dispatch.for_job(rid), grading_path)
        with board.tx() as db:
            result["model_usage"] = run_usage(db, rid)
        return result

    manager.register("question_generation", run)


class Unknown(Exception):
    pass


def prior_stage(db, plan, rid, phase, fingerprint):
    """Only reuse a matching accepted stage from an earlier adoption of this exact version."""
    following = {"blind_verify": "analysis", "analysis": "links"}.get(phase)
    if not following or not plan.get("adopt"):
        return None
    return db.execute("""SELECT a.response FROM generation_attempts a
         JOIN generation_runs r ON r.id=a.run_id
         WHERE r.node_id=? AND r.version=? AND json_extract(r.plan,'$.model')=?
         AND json_extract(r.plan,'$.adopt')=1 AND r.rowid < (SELECT rowid FROM generation_runs WHERE id=?)
         AND a.status='received' AND a.phase=? AND a.message_hash=?
         AND EXISTS(SELECT 1 FROM generation_attempts b WHERE b.run_id=r.id AND b.phase=?)
         ORDER BY a.rowid DESC LIMIT 1""",
         (plan["node"], plan["version"], plan["model"], rid, phase, fingerprint, following)).fetchone()


def invoke(context, board, model, run_id, plan, slot, phase, messages, attempt=0):
    context.raise_if_cancelled()
    fingerprint = digest(messages)
    with board.tx(write=True) as db:
        prior = db.execute("""SELECT * FROM generation_attempts WHERE run_id=? AND slot=? AND phase=? AND attempt=?""",
                           (run_id, slot, phase, attempt)).fetchone()
        if prior:
            if prior["status"] != "received" or prior["message_hash"] != fingerprint:
                raise Unknown()
            return prior["response"]
        run = row(db, "SELECT * FROM generation_runs WHERE id=?", run_id)
        count = row(db, "SELECT count(*) AS n FROM generation_attempts WHERE run_id=?", run_id)
        if run["status"] != "running" or run["expires"] < time.time() or count["n"] >= plan["limit"]:
            raise Conflict("超出已确认范围")
        if plan["phase"] == "check":
            current = card(db, run["card_id"], plan["version"])
            if not current["reviewed"]:
                raise Conflict("已撤销核对")
            saved = prior_stage(db, plan, run_id, phase, fingerprint)
            if saved:
                return saved[0]
        request_id = uid()
        db.execute("""INSERT INTO generation_attempts(id,run_id,slot,phase,attempt,status,message_hash,messages)
                      VALUES(?,?,?,?,?,'sent',?,?)""", (request_id, run_id, slot, phase, attempt, fingerprint, compact(messages)))
    try:
        text, usage = model.send(phase, messages, request_id, context.is_cancel_requested)
        if not isinstance(text, str) or len(text) > 120000:
            raise ValueError("响应大小异常")
        with board.tx(write=True) as db:
            db.execute("UPDATE generation_attempts SET response=?,usage=?,status='received' WHERE id=?",
                       (text, compact({**(usage or {}), "role": role_for(phase),
                                       "model": model.models[role_for(phase)]}), request_id))
    except Exception:
        with board.tx(write=True) as db:
            db.execute("UPDATE generation_attempts SET status='unknown' WHERE id=? AND status='sent'", (request_id,))
        raise Unknown() from None
    return text


def parse(raw):
    value = json.loads(re.sub(r"^" + r"\x60{3}(?:json)?\s*|\s*\x60{3}$", "", raw.strip(), flags=re.I))
    if not isinstance(value, dict):
        raise ValueError("返回值应为单个对象")
    return value


def generate(call, q, plan, slot, avoid):
    params = Params.model_validate(plan["params"])
    request = branch(q, params, slot, avoid, plan["depth"], plan["image"], plan.get("learning"))
    raw = call("question", request)
    for attempt in range(2):
        try:
            draft = Question.model_validate(parse(raw)).model_dump()
            if draft["type"] != plan["slots"][slot]:
                raise ValueError("题型与计划不一致")
            draft["level"] = params.level(q["level"])
            if duplicate(draft["stem"], avoid):
                draft["checks"].append({"kind": "other", "message": "与母题或已有子题相似，请检查变式幅度"})
            return draft
        except ValueError as error:
            if attempt or not plan["repair"]:
                raise
            safe_text(raw)
            reason = "题目结构、题型、选项或分步给分不符合要求"
            if isinstance(error, ValidationError):
                reason = "请检查 " + "、".join(".".join(map(str, x["loc"])) or "题目内容" for x in error.errors()[:8])
            raw = call("question", repair(request, raw, reason), 1)


def check(call, board, q, plan):
    messages = figures.solve(board.root, q)
    if plan.get("verification_hash") != digest(messages):
        raise Conflict("验题要求已更新，请重新复核")
    result = compare(q, parse(call("blind_verify", messages)))
    if result["passed"]:
        a = parse(call("analysis", adoption.analysis_prompt(q, plan.get("training_context"), figures.image(board.root, q))))
        if "training_context" in plan:
            result["training"] = validate_training(q, a.get("training"))
        resolver = CurrentFineTermResolver.from_active_database(board.path)
        validated = adoption.validate_analysis(resolver, q, a)
        candidates = adoption.link_candidates(resolver, q, a["parts"])
        b = parse(call("links", adoption.links_prompt(q, a["parts"], candidates)))
        result.update(adoption.resolve_analysis(resolver, q, validated, b, candidates))
    return result


def process_slot(call, board, source, plan, run_id, slot, avoid):
    if plan.get("renderer", figures.REVISION) != figures.REVISION:
        raise Conflict("绘图引擎已更新，请重新确认")
    if plan["phase"] == "figure":
        target = plan["drawing"]["target"]
        item = figures.draw(call, board.root, source, **plan["drawing"], run_id=run_id, repair=plan["repair"])
        updated = {**source, "figures": {**source.get("figures", {}), target: item},
                   "figureErrors": dict(source.get("figureErrors", {}))}
        updated["figureErrors"].pop(target, None)
        if target == "stem":
            if updated["figures"].pop("explanation", None):
                updated["figureErrors"]["explanation"] = "题干图已更改，请重画解析图或在编辑中取消"
        return updated
    if plan["params"]:
        draft = generate(call, source, plan, slot, avoid)
        return figures.illustrate(call, board.root, draft, source, plan, run_id)
    return check(call, board, source, plan)


def receive(db, plan, run_id, slot, result):
    from question_bank.generation.board import append_version
    if plan["phase"] == "figure":
        key = plan["card"]
        c = card(db, key, plan["version"])
        if c["head"] != c["version"] or c["published"]:
            raise Conflict("配图对应的草稿已更新")
        append_version(db, c["node_id"], c["version"] + 1, result)
        db.execute("UPDATE generation_board_cards SET reviewed=0,version=version+1 WHERE id=?", (key,))
    elif plan["phase"] == "check":
        key = plan["card"]
        if not card(db, key, plan["version"])["reviewed"]:
            raise Conflict("已撤销核对")
        db.execute("INSERT INTO generation_checks VALUES(?,?,?,?)",
                   (plan["node"], plan["version"], run_id, compact(result)))
    else:
        node = uid()
        root = row(db, "SELECT root_id FROM lineage_nodes WHERE id=?", plan["node"])["root_id"]
        db.execute("INSERT INTO lineage_nodes(id,root_id,origin_type) VALUES(?,?,'ai_variant')", (node, root))
        append_version(db, node, 1, result)
        db.execute("INSERT INTO question_derivations VALUES(?,?,?,?,?)",
                   (node, plan["node"], plan["version"], run_id, slot))
        y = plan["y"]
        x = plan["x"] + 602
        while db.execute("""SELECT 1 FROM generation_board_cards c JOIN question_content_versions v
                          ON v.node_id=c.node_id AND v.version=c.version WHERE c.active=1 AND abs(c.x-?)<535
                          AND abs(c.y-?)<CASE WHEN json_extract(v.content,'$.figures') IS NOT NULL OR ?
                                             THEN 645 ELSE 350 END""", (x, y, bool(result.get("figures")))).fetchone():
            y += 660 if result.get("figures") else 390
        key = add_card(db, node, 1, x, y, "draft")
        if plan["replaces"]:
            db.execute("""UPDATE generation_board_cards SET active=0 WHERE id=? AND state='draft'
                AND NOT EXISTS (SELECT 1 FROM question_derivations WHERE parent_id=generation_board_cards.node_id)""",
                       (plan["replaces"],))
    db.execute("UPDATE generation_items SET card_id=?,status='received',error=NULL WHERE run_id=? AND slot=?",
               (key, run_id, slot))


def recover(board, rid):
    """Read durable replies only. This path has no model or gateway dependency."""
    with board.tx() as db:
        run = row(db, "SELECT * FROM generation_runs WHERE id=? AND board_id='math'", rid)
        if run["status"] not in ("partial", "failed", "unknown", "cancelled"):
            raise Conflict("当前任务不需要本地接收")
        plan = json.loads(run["plan"])
        if digest(plan) != run["plan_hash"] or plan["prompt_hash"] != digest(RULES):
            raise Conflict("原计划的命题规则已变化")
        source = version(db, plan["node"], plan["version"])
        replies = {(r["slot"], r["phase"], r["attempt"]): r for r in db.execute(
            "SELECT * FROM generation_attempts WHERE run_id=? AND status='received'", (rid,))}
    avoid = list(plan["avoid"])
    count = 0
    for slot in range(len(plan["slots"])):
        def read(phase, msgs, attempt=0):
            saved = replies.get((slot,phase,attempt))
            if not saved:
                accepted = prior_stage(db, plan, rid, phase, digest(msgs))
                if accepted:
                    return accepted[0]
            if not saved or saved["message_hash"] != digest(msgs):
                raise ValueError("没有完整匹配的回执")
            return saved["response"]
        try:
            with board.tx(write=True) as db:
                item = row(db, "SELECT * FROM generation_items WHERE run_id=? AND slot=?", rid, slot)
                if item["status"] == "received":
                    if plan["params"]:
                        prev = row(db, "SELECT child_id FROM question_derivations WHERE run_id=? AND slot=?", rid, slot)
                        avoid.append(version(db, prev["child_id"], 1)["stem"][:300])
                    continue
                if plan["phase"] == "check" and db.execute(
                    "SELECT 1 FROM generation_checks WHERE node_id=? AND version=?", (plan["node"],plan["version"])
                ).fetchone():
                    continue
                result = process_slot(read, board, source, plan, rid, slot, avoid)
                receive(db, plan, rid, slot, result)
            if plan["params"]:
                avoid.append(result["stem"][:300])
            count += 1
        except (ValueError, KeyError, TypeError):
            continue
    with board.tx(write=True) as db:
        db.execute("""UPDATE generation_runs SET status='done' WHERE id=? AND NOT EXISTS (
                   SELECT 1 FROM generation_items WHERE run_id=? AND status!='received')""", (rid,rid))
    return {"received": count}


def add_to_basket(board, qid, grading_path):
    from question_bank.services.assembly_workspace_service import AssemblyWorkspaceService
    workspace = AssemblyWorkspaceService(board.root)
    draft = workspace.load_draft()
    if qid in draft.basket_ids:
        return
    # Publishing a teacher-selected question is a manual basket operation.
    workspace.add_questions(expected_revision=draft.revision, question_ids=[qid])


def finish_adoption(context, board, plan, result, grading_path):
    if not result["passed"]:
        return "复核有分歧，请查看依据并修订"
    context.raise_if_cancelled()
    context.report(.88, "question_generation", "正在入库")
    try:
        saved = adoption.publish(board, plan["card"], plan["version"], plan["model"])
    except Conflict as exc:
        return str(exc)
    except Exception:
        return "标注已保存，入库未完成，请重试入库"
    if "duplicate" in saved:
        return f"已有相同题面 #{saved['duplicate']}，请核对后选用原题"
    if plan["basket"]:
        context.raise_if_cancelled()
        try:
            add_to_basket(board, saved["id"], grading_path)
        except Exception:
            return "已入库，未加篮。请重新打开组卷篮确认后再试。"
    return None


def execute(context, board, model, grading_path=None):
    rid = context.payload["run_id"]
    with board.tx(write=True) as db:
        run = row(db, "SELECT * FROM generation_runs WHERE id=?", rid)
        plan = json.loads(run["plan"])
        if (not run["confirmation"] or not run["submit_token"] or not model or model.profile != plan["model"]
                or plan["prompt_hash"] != digest(RULES) or digest(plan) != run["plan_hash"]):
            raise Conflict("请求计划无效")
        if not db.execute("""UPDATE generation_runs SET status='running',job_id=? WHERE id=? AND status='queued'""",
                          (context.job_id, rid)).rowcount:
            return {"status": run["status"]}
        q = version(db, plan["node"], plan["version"])
    status = "failed"
    ok = 0
    total = len(plan["slots"])
    avoid = list(plan["avoid"])
    try:
        for slot in range(total):
            context.raise_if_cancelled()
            context.report(slot / total, "question_generation", f"数学题 {slot+1}/{total}")
            with board.tx() as db:
                item = row(db, "SELECT * FROM generation_items WHERE run_id=? AND slot=?", rid, slot)
                if item["status"] == "received":
                    if plan["params"]:
                        previous = row(db, "SELECT child_id FROM question_derivations WHERE run_id=? AND slot=?", rid, slot)
                        avoid.append(version(db, previous["child_id"], 1)["stem"][:300])
                    ok += 1
                    continue
            def call(phase, msgs, attempt=0):
                if phase.startswith("figure_"):
                    context.report(slot / total, "question_generation", "正在绘制" + figures.LABEL[phase[7:]])
                if plan.get("adopt"):
                    progress, label = {"blind_verify": (.12,"复核答案"), "analysis": (.4,"分析判定点"),
                                       "links": (.68,"关联教材知识")}[phase]
                    context.report(progress, "question_generation", label)
                return invoke(context, board, model, rid, plan, slot, phase, msgs, attempt)
            try:
                draft = process_slot(call, board, q, plan, rid, slot, avoid)
                with board.tx(write=True) as db:
                    receive(db, plan, rid, slot, draft)
                if plan["params"]:
                    avoid.append(draft["stem"][:300])
                elif plan.get("adopt"):
                    problem = finish_adoption(context, board, plan, draft, grading_path)
                    if problem:
                        with board.tx(write=True) as db:
                            db.execute("UPDATE generation_items SET error=? WHERE run_id=?", (problem, rid))
                        status = "partial"
                        return {"status": status, "received": 1, "total": 1, "needs_review": True}
                ok += 1
            except (ValueError, KeyError, TypeError) as exc:
                message = str(exc) if isinstance(exc, (InvalidTraining, figures.FigureError)) else "题目或分析未通过校验，请核对版本和题型"
                with board.tx(write=True) as db:
                    db.execute("""UPDATE generation_items SET status='failed',error=? WHERE run_id=? AND slot=?""",
                               (message, rid, slot))
        status = "done" if ok == total else "partial" if ok else "failed"
    except JobCancellationRequested:
        status = "cancelled"
        raise
    except Unknown:
        status = "unknown"
    except Exception:
        # Job errors are public. Keep business content and provider details out of them.
        raise RuntimeError("接收中断，请打开生题任务检查已保存的回执") from None
    finally:
        with board.tx(write=True) as db:
            db.execute("UPDATE generation_runs SET status=? WHERE id=?", (status, rid))
    return {"status": status, "received": ok, "total": total}
