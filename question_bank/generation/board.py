from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import re
import uuid

from question_bank.database.schema import connect
from question_bank.services.standard_difficulty import difficulty_level
from .training import bank_material
from .weduboard import FORMS, LEVELS, Question, RULES, compact


class Conflict(ValueError):
    pass


def uid():
    return uuid.uuid4().hex


def digest(data):
    return hashlib.sha256(compact(data).encode()).hexdigest()


def row(db, sql, *args):
    item = db.execute(sql, args).fetchone()
    if item is None:
        raise Conflict("记录已失效或不属于当前白板，请刷新")
    return dict(item)


def version(db, node, number):
    return json.loads(row(db, "SELECT content FROM question_content_versions WHERE node_id=? AND version=?",
                          node, number)["content"])


def append_version(db, node, number, data):
    db.execute("INSERT INTO question_content_versions(node_id,version,content,digest) VALUES(?,?,?,?)",
               (node, number, compact(data), digest(data)))
    db.execute("UPDATE lineage_nodes SET head=? WHERE id=?", (number, node))


def card(db, key, expected=None):
    item = row(db, """SELECT c.*, n.head,n.published,n.question_id,n.root_id FROM generation_board_cards c
                   JOIN lineage_nodes n ON n.id=c.node_id WHERE c.id=? AND c.board_id='math' AND c.active=1""", key)
    if expected is not None and expected != item["version"]:
        raise Conflict("这张题卡已更新，请刷新后核对")
    return item


def bump(db):
    db.execute("UPDATE generation_boards SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id='math'")


def add_card(db, node, number, x, y, state, targets=None):
    previous = db.execute("SELECT id FROM generation_board_cards WHERE board_id='math' AND node_id=? AND version=? AND active=1",
                          (node, number)).fetchone()
    if previous:
        if targets is not None:
            db.execute("UPDATE generation_board_cards SET targets=? WHERE id=?", (compact(targets), previous[0]))
            bump(db)
        return previous[0]
    key = uid()
    db.execute("""INSERT INTO generation_board_cards(id,board_id,node_id,version,state,x,y,targets)
               VALUES(?,'math',?,?,?,?,?,?)""", (key, node, number, state, x, y, compact(targets or [])))
    bump(db)
    return key


def bank_snapshot(db, qid):
    q = row(db, """SELECT q.* FROM questions q LEFT JOIN papers p ON q.paper_id=p.id
         WHERE q.id=? AND q.is_deleted=0 AND COALESCE(p.import_status,'')!='deleted'""", qid)
    tags = [r[0] for r in db.execute("""SELECT DISTINCT tag_value FROM question_tags
               WHERE question_id=? AND tag_type='knowledge_point' LIMIT 6""", (qid,))]
    text = q["question_text"]
    stem = re.sub(r"\[\[IMAGE:[^\]]*\]\]", "〔题图〕", text, flags=re.I)
    if len(stem) > 3000 or len(q["answer_text"] or "") > 6500:
        raise ValueError("原题内容较长，请先选取单道题")
    form = next((k for k, name in FORMS.items() if q["question_type"] in (name, k)), "解答")
    options = []
    if form in ("单选", "多选"):
        parts = re.split(r"(?:^|\s+)([A-F])[.、．]\s*", stem)
        if 7 <= len(parts) <= 13:
            options = [dict(label=parts[i], text=parts[i+1].strip()) for i in range(1, len(parts), 2)]
            stem = parts[0].strip()
    level = q["difficulty"] if q["difficulty"] in LEVELS else "中等"
    score = difficulty_level(q["difficulty"])
    if score is not None:
        level = "基础" if score <= 3 else "提高" if score >= 7 else "中等"
    return dict(type=form, stem=stem, options=options, answer=q["answer_text"] or "", explanation="",
                knowledgePoints=[s[:40] for s in tags], level=level, needsFigure=bool(q["has_images"] or "〔题图〕" in stem),
                checks=[], sourceRegionIds=[], sourceNumber=q["question_number"])


def run_usage(db, run_id):
    """Read per-stage routing from the immutable plan, even after a settings change."""
    by_role = {}
    for attempt in db.execute("""SELECT a.phase,a.usage,a.status,json_extract(r.plan,'$.models') AS models
        FROM generation_attempts a JOIN generation_runs r ON r.id=a.run_id
        WHERE a.run_id=? ORDER BY a.rowid""", (run_id,)):
        usage = json.loads(attempt["usage"] or "{}")
        models = json.loads(attempt["models"] or "{}")
        phase = attempt["phase"]
        role = ("question_generation" if phase in ("question", "blind_verify", "figure_stem", "figure_explanation") else "general") if models else "legacy"
        item = by_role.setdefault(role, dict(role=role, model=models.get(role, ""), calls=0, tokens=0,
                                             phases=[], unreported=0))
        item["calls"] += 1
        if phase not in item["phases"]:
            item["phases"].append(phase)
        tokens = usage.get("total_tokens") or (
            (usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
            + (usage.get("completion_tokens") or usage.get("output_tokens") or 0))
        item["tokens"] += tokens
        if not tokens:
            item["unreported"] += 1
    return list(by_role.values())


class Board:
    def __init__(self, path: Path, root: Path):
        self.path = path
        self.root = root

    @contextmanager
    def tx(self, *, write=False, publish=False):
        with connect(self.path, data_root=self.root, update_read_models=publish,
                     projection_write_kind="materials" if publish else None) as db:
            db.execute("BEGIN IMMEDIATE" if write or publish else "BEGIN")
            if write:
                db.execute("INSERT OR IGNORE INTO generation_boards(id) VALUES('math')")
            yield db

    def search(self, term, generated):
        with self.tx() as db:
            return [dict(q) for q in db.execute("""SELECT q.id,q.question_number,q.question_type,
                substr(q.question_text,1,140) AS preview,q.origin_type FROM questions q
                LEFT JOIN papers p ON q.paper_id=p.id WHERE q.is_deleted=0 AND COALESCE(p.import_status,'')!='deleted'
                AND (?=0 OR q.origin_type='ai_variant') AND (instr(q.question_text,?)>0 OR q.id=?)
                ORDER BY q.id DESC LIMIT 40""", (generated, term, term))]

    def source(self, qid, x, y, targets=None):
        with self.tx(write=True) as db:
            snap = bank_snapshot(db, qid)
            existing = db.execute("SELECT * FROM lineage_nodes WHERE question_id=?", (qid,)).fetchone()
            if not existing:
                node, number = uid(), 1
                db.execute("""INSERT INTO lineage_nodes(id,root_id,question_id,origin_type,published)
                     SELECT ?,?,id,origin_type,1 FROM questions WHERE id=?""", (node, node, qid))
                append_version(db, node, number, snap)
            else:
                node, number = existing["id"], existing["head"]
                previous = version(db, node, number)
                if existing["origin_type"] == "ai_variant":
                    material = bank_material(previous)
                    current = row(db, "SELECT question_text,answer_text FROM questions WHERE id=?", qid)
                    if (current["question_text"].strip() == material["question_text"].strip() and
                            current["answer_text"] == material["answer_text"]):
                        snap = previous
                if previous != snap:
                    number += 1
                    append_version(db, node, number, snap)
                    db.execute("UPDATE lineage_nodes SET published=? WHERE id=?", (number, node))
            return add_card(db, node, number, x, y, "bank", targets)

    def save(self, expected, layout, points):
        with self.tx(write=True) as db:
            if not db.execute("""UPDATE generation_boards SET layout=? WHERE id='math' AND revision=?""",
                              (compact(layout), expected)).rowcount:
                raise Conflict("白板已更新，请刷新后再调整位置")
            for pos in points:
                db.execute("UPDATE generation_board_cards SET x=?,y=? WHERE board_id='math' AND id=? AND active=1",
                           (pos.x, pos.y, pos.id))
            bump(db)

    def decision(self, key, expected, action, draft=None):
        with self.tx(write=True) as db:
            c = card(db, key, expected)
            if db.execute("""SELECT 1 FROM generation_runs WHERE card_id=? AND version=?
                           AND phase IN ('check','figure') AND status IN ('queued','running')""", (key, expected)).fetchone():
                raise Conflict("这版题正在复核，请等待处理完成或先停止任务")
            if action == "remove":
                db.execute("UPDATE generation_board_cards SET active=0 WHERE id=?", (key,))
            elif c["published"] is not None or expected != c["head"]:
                raise Conflict("此版本已归档，请从题卡继续出题")
            elif action == "edit":
                if not draft:
                    raise ValueError("缺少修订题面")
                data = Question.model_validate({**draft, "checks": []}).model_dump()
                old = version(db, c["node_id"], expected)
                if data["type"] != old["type"]:
                    raise ValueError("如需改变题型请继续出题")
                # Only restore images previously rendered for this node and matching text.
                source = old
                if draft.get("restoreVersion"):
                    if type(draft["restoreVersion"]) is not int:
                        raise ValueError("缺少历史版本")
                    source = version(db, c["node_id"], draft["restoreVersion"])
                if not isinstance(draft.get("figures", {}), dict):
                    raise ValueError("请核对已有配图")
                same = all(data[k] == source[k] for k in ("stem", "options"))
                for target, item in source.get("figures", {}).items():
                    if (same and target in (draft.get("figures") or {}) and
                            (target == "stem" or (data["answer"] == source["answer"] and
                             data["explanation"] == source["explanation"] and
                             ("stem" not in source["figures"] or "stem" in data.get("figures", {}))))):
                        data.setdefault("figures", {})[target] = item
                data["level"] = old["level"]
                append_version(db, c["node_id"], expected + 1, data)
                db.execute("UPDATE generation_board_cards SET reviewed=0,version=version+1 WHERE id=?", (key,))
            elif action in ("review", "unreview"):
                db.execute("UPDATE generation_board_cards SET reviewed=? WHERE id=?", (int(action == "review"), key))
            elif action == "keep":
                db.execute("UPDATE generation_board_cards SET state='kept' WHERE id=?", (key,))
            else:
                raise ValueError("无法执行这个操作")
            db.execute("INSERT INTO generation_reviews(card_id,version,action) VALUES(?,?,?)", (key, expected, action))
            bump(db)

    def snapshot(self):
        with self.tx() as db:
            info = db.execute("SELECT * FROM generation_boards WHERE id='math'").fetchone()
            cards = []
            for item in db.execute("""SELECT c.*,n.question_id,n.root_id,n.published,v.content,d.parent_id,
                   d.parent_version,d.run_id,d.slot,a.result FROM generation_board_cards c
                JOIN lineage_nodes n ON n.id=c.node_id
                JOIN question_content_versions v ON v.node_id=c.node_id AND v.version=c.version
                LEFT JOIN question_derivations d ON d.child_id=c.node_id
                LEFT JOIN generation_checks a ON a.node_id=c.node_id AND a.version=c.version
                WHERE board_id='math' AND c.active=1 ORDER BY c.rowid"""):
                data = dict(item)
                for field in ("content", "targets", "result"):
                    data[field] = json.loads(data[field] or "null")
                cards.append(data)
            runs = []
            for item in db.execute("""SELECT id,card_id,version,status,phase,job_id,
                  json_extract(plan,'$.adopt') AS adopt,json_extract(plan,'$.basket') AS basket,
                  (SELECT a.phase FROM generation_attempts a WHERE a.run_id=r.id ORDER BY a.rowid DESC LIMIT 1) stage
                  FROM generation_runs r WHERE board_id='math' AND submit_token IS NOT NULL
                  ORDER BY status IN ('queued','running') DESC,rowid DESC LIMIT 50"""):
                items = [dict(r) for r in db.execute("SELECT * FROM generation_items WHERE run_id=? ORDER BY slot", (item["id"],))]
                usage = run_usage(db, item["id"])
                runs.append(dict(item, items=items, calls=sum(s["calls"] for s in usage), usage=usage))
            return dict(revision=info["revision"] if info else 0, layout=json.loads(info["layout"]) if info else {},
                        cards=cards, runs=runs, modifiers=[{k:v for k,v in m.items() if k != "extra"} for m in RULES["modifiers"]])

    def history(self, key):
        with self.tx() as db:
            c = card(db, key)
            tree = [dict(r) for r in db.execute("""SELECT n.id,n.head,n.question_id,d.parent_id,d.parent_version,
              substr(json_extract(v.content,'$.stem'),1,80) AS preview FROM lineage_nodes n
              JOIN question_content_versions v ON v.node_id=n.id AND v.version=n.head
              LEFT JOIN question_derivations d ON d.child_id=n.id WHERE n.root_id=? ORDER BY n.rowid""", (c["root_id"],))]
            versions = [dict(version=r[0], content=json.loads(r[1])) for r in db.execute(
                "SELECT version,content FROM question_content_versions WHERE node_id=? ORDER BY version DESC", (c["node_id"],))]
            origin = db.execute("""SELECT r.plan,r.created_at,d.slot FROM generation_runs r JOIN question_derivations d
                        ON r.id=d.run_id WHERE d.child_id=?""", (c["node_id"],)).fetchone()
            provenance = None
            if origin:
                plan = json.loads(origin["plan"])
                provenance = {k:plan[k] for k in ("params", "target", "upstream", "model", "template")}
                provenance["model"] = plan.get("models", {}).get("question_generation", plan["model"])
                provenance.update(slot=origin["slot"], created=origin["created_at"], learning=plan.get("learning"))
            for check in db.execute("""SELECT a.version, a.run_id, r.plan FROM generation_checks a
                    JOIN generation_runs r ON a.run_id=r.id WHERE a.node_id=?""", (c["node_id"],)):
                plan = json.loads(check["plan"])
                entry = next(v for v in versions if v["version"] == check["version"])
                entry["review"] = dict(template=plan["template"], models=plan.get("models"),
                                       usage=run_usage(db, check["run_id"]))
            return dict(tree=tree, versions=versions, origin=provenance)
