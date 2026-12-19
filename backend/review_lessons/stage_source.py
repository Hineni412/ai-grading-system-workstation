"""Freeze V4 cohorts and crop geometry with the lesson's score snapshot."""

import re
from collections import defaultdict
from contextlib import nullcontext
from pathlib import Path

from backend.cause_analysis import load_analysis
from backend.config_generation.contract import iter_effective_rubric_item_refs
from backend.session_analysis import parent_question_id, student_cell_status
from backend.step_diagnosis import _step_evidence_box

from .presentation_assets import PresentationAssets
from .stage_answers import distribution, saved_groups
from .stage_evidence import Groups, classroom, highlights, overview, v4
from .stage_materials import Materials, short
from .variants import _read_bank

IMPACTS = {"local": "局部失误", "method": "方法问题"}


def work_boxes(meta, steps):
    raw = [meta.get("answer_evidence_box")]
    raw.extend(r.get("box") for r in meta.get("answer_regions") or [] if isinstance(r, dict))
    raw.extend(r.get("evidence_box") for r in meta.get("step_assessments") or [] if isinstance(r, dict))
    raw.extend(s.get("box") for s in steps)
    return [box for value in raw if (box := _step_evidence_box({"evidence_box": value}))]


def diagnose(q, records, raw, diagnosis, groups, materials, stars, aliases):
    """One first independent loss per person. A carried or uncertain predecessor breaks the chain."""
    qid = q["id"]
    answers, causes, ladder = defaultdict(set), defaultdict(set), defaultdict(set)
    wrong, good, lost = [], [], set()
    full_marks, responses = set(), {}
    for uid, record in records.items():
        entry = raw[qid][uid]
        key, meta = entry["key"], entry["meta"]
        alternative = (
            (meta.get("alternative_solution_summary") or "")
            if (
                meta.get("alternative_solution_detected")
                and record.score >= record.max_score / 2
                and not record.teacher_score_changed
            )
            else ""
        )
        if alternative:
            stars.add(uid)
        steps = diagnosis.get(uid, {}).get(qid, {}).get("steps", [])
        boxes = work_boxes(meta, steps) if not q["objective"] else []
        if key and not q["objective"] and (not record.lost or alternative):
            good.append((key, [], alternative, boxes))
            if not record.lost:
                full_marks.add(key)
        if not record.lost:
            continue
        lost.add(uid)
        blank = student_cell_status(record) == "blank" or record.answer_state in {
            "blank",
            "blank_or_no_valid_work",
            "discarded_only",
        }
        if q["objective"]:
            raw_text = str(record.student_answer or "").strip()
            kind = (
                "空白"
                if blank
                else "无法辨认"
                if record.answer_state == "uncertain"
                else "未记录作答"
                if not raw_text
                else ""
            )
            responses[uid] = kind, raw_text
            groups.loss(uid, record, blank, "")
            continue
        marks = []
        for n, step in enumerate(steps, 1):
            if step["state"] == "independent":
                marks.append(
                    {
                        "step": n,
                        "box": step.get("box"),
                        "tone": "danger",
                        "brief": short(step.get("brief") or step.get("reason"), 58),
                    }
                )
        first = next(((n, e) for n, e in enumerate(steps, 1) if e["state"] != "met"), None)
        reason = ""
        if first and first[1]["state"] == "independent":
            ladder[first[0]].add(uid)
            reason = IMPACTS.get(first[1].get("learning_impact"), "")
        if (
            not reason
            and not record.teacher_score_changed
            and (meta.get("presentation_deduction") or 0) > 0
        ):
            reason = "规范扣分"
        groups.loss(uid, record, blank, reason)
        if blank:
            reason = "空白"
        elif key and record.answer_state not in {"uncertain", "discarded_only", "blank_or_no_valid_work"}:
            wrong.append((key, marks, "", boxes))
        causes[reason or "未细分"].add(uid)
    q.update(group=groups(records), lost=groups(lost))
    q["correct"] = groups(set(records) - lost)
    bid = materials.links.get(qid) or materials.links.get(parent_question_id(qid))
    answers = distribution(q, responses, groups, materials, aliases, materials.hints.get(bid, {}))
    q["causes"] = (
        [{"label": label, "group": groups(ids)} for label, ids in causes.items()]
        if (ladder or "规范扣分" in causes)
        else []
    )
    q["ladder"] = [{"number": n, "group": groups(ids)} for n, ids in sorted(ladder.items())]
    partition = answers if q["objective"] else causes
    assert sum(map(len, partition.values())) == len(lost) == len(set().union(*partition.values()))
    assert sum(map(len, ladder.values())) == len(set().union(*ladder.values()))
    wrong.sort(key=lambda x: (-sum(bool(m["box"]) for m in x[1]), -len(x[1])))
    good.sort(key=lambda x: (not x[2], x[0] not in full_marks))
    return wrong, good


def tip_for(q):
    cues = {
        "符号": "变号先圈符号，去括号逐项检查。",
        "代入": "先用括号代入，再把结果代回原式。",
        "漏项": "展开时逐项连线，合并前清点项数。",
        "计算": "一次只做一步，化简后反向验算。",
        "分类": "写出分类依据，逐类检查边界。",
        "审题": "圈出限制条件，最后对照所求。",
        "推理": "先列条件，再写依据，最后下结论。",
        "跳步": "从已知到结论，补上中间的等式或理由。",
        "思路": "先写出已知量与未知量，再找连接它们的关系。",
    }
    for key, cue in cues.items():
        if key in q["cause"]:
            return cue
    if q["cause"]:
        return f"回看「{short(q['cause'], 19)}」，把出错前的一行重新写一遍。"
    if q["method"] or q["model"]:
        return f"先说明为什么能用「{short(q['method'] or q['model'], 18)}」，再动笔。"
    return "圈出题目要求，再把结果代回条件核对。"


def sample_pool(candidates, groups, records, qid, rows):
    people = {entry["key"]: uid for uid, entry in records[qid].items()}
    pool, seen = [], set()
    for candidates_of_kind in candidates:
        for key, marks, alternative, boxes in candidates_of_kind:
            if key in seen:
                continue
            seen.add(key)
            uid = people[key]
            i = groups.index[uid]
            row = rows[uid]
            loss = groups.losses[qid].get(i, {})
            close = loss.get("partial") or loss.get("tag") in {"局部失误", "规范扣分"}
            pool.append(
                {
                    "id": key,
                    "name": groups.roster[i],
                    "cls": groups.profiles[i]["cls"],
                    "score": row.score,
                    "max": row.max_score,
                    "marks": marks,
                    "boxes": boxes,
                    "tag": loss.get("tag", ""),
                    "alternative": alternative,
                    "label": "另解" if alternative else "错卷" if row.lost else "满分卷",
                    "hopeful": bool(
                        row.lost and not loss.get("blank") and (close or groups.profiles[i]["topHalf"])
                    ),
                }
            )
    return pool


def _freeze_materials(questions, assets, previous, contents):
    """A score-only sync may change the audience, never the prepared question or rubric."""
    frozen = {q["id"]: q for q in previous.get("questions", [])}
    for q in questions:
        if old := frozen.get(q["id"]):
            for key in ("stem", "answer", "steps", "method", "hidden", "model", "prerequisite", "reference"):
                q[key] = old[key]
            continue
        content = contents.get(q["parent"], {})
        if not q["stem"] and content.get("stem_html"):
            q["stem"] = assets.fragment(content["stem_html"], content.get("assets"))
        if "<img" not in q["stem"]:
            for figure in content.get("figures_q", []):
                image = assets.image(figure["src"])
                if image:
                    q["stem"] += f'<p><img data-lesson-asset="{image}" alt="题图"></p>'
    if frozen:
        assets.images.update(previous["images"])


def capture(deck, db, data, results, state, root, path, reports_dir, scope, resolver, contents):
    """Keep evidence private in the source. Only the picker sees member metadata."""
    if not data.students or not data.full_score:
        deck.pop("stage", None)
        return
    sid, students = data.session_id, data.students
    items = {i["id"]: i for card in deck["cards"].values() for i in card["items"]}
    assets = PresentationAssets(deck["classroom"])
    analysis = load_analysis(db, sid, reports_dir, scope or None, 8)
    groups = Groups(students, bool(scope), data.full_score)
    imported = data.session_kind == "zhixue_import"
    summary, praise = overview(db, root, analysis, data, students, groups)
    topics, issues, improvements = v4(analysis, groups, assets)
    diagnosis = results["diagnosis"]
    with _read_bank(path) if Path(path).is_file() else nullcontext() as bank:
        materials = Materials(bank, root, path, assets, items.values(), resolver)
        questions, pools, stars = _questions(
            data,
            results["records_by_question"],
            saved_groups(state),
            materials,
            diagnosis,
            groups,
            issues,
            items,
            imported,
        )
    _freeze_materials(questions, assets, deck.get('stage', {}), contents)
    highlights(students, questions, improvements, stars, groups, praise)
    deck["stage"] = {
        "sid": sid,
        "scope": classroom(scope) if scope else "全部班级",
        "imported": imported,
        "overview": summary,
        "praise": praise,
        "topics": topics,
        "questions": questions,
        "groups": groups.rows,
        "audience": groups.classroom_data(),
        "images": assets.images,
        "pools": pools,
    }
    priority = {cell["q"]: t for t in reversed(topics) for cell in t["cells"]}
    focus = {q["id"] for q in questions if q["heat"] != "cool" or q["id"] in priority}
    if all(q["heat"] == "cool" for q in questions):
        focus = {q["id"] for q in sorted(questions, key=lambda q: q["rate"])[:3]}
    for q in questions:
        qid = q["id"]
        item = items[qid]
        topic = priority.get(qid)
        if topic:
            members = {e["q"]: groups.rows[e["group"]]["people"] for e in topic["cells"]}[qid]
            item["topics"] = [
                {
                    "key": "v4-" + topic["title"],
                    "kind": "cause",
                    "title": topic["title"],
                    "student_ids": [students[i].student_id for i in members],
                },
                *[t for t in item.get("topics", []) if not t["key"].startswith("v4-")],
            ]
        item["studio"] = {
            "focus": qid in focus,
            "cause": q["cause"],
            "segment": q["segment"],
            "chart": bool(q["answers"]),
            "steps": bool(q["steps"]),
            "reference": bool(q["reference"]),
            "clue": any(q[k] for k in ("hidden", "method", "model", "prerequisite")),
            "samples": [
                {k: v for k, v in s.items() if k not in ("marks", "boxes", "alternative")}
                for s in pools[qid]
            ],
        }


def _questions(data, raw, aliases, materials, diagnosis, groups, issues, items, imported):
    rules = {qid: item for qid, _, _, item in iter_effective_rubric_item_refs(data.rubric)}
    records = defaultdict(dict)
    for student in data.students:
        for record in student.records:
            records[record.question_id][student.student_id] = record
    questions, candidates, stars = [], {}, set()
    for info in data.questions:
        qid = info.question_id
        rows = records[qid]
        maximum = sum(r.max_score for r in rows.values())
        if not maximum or qid not in items:
            continue
        q = materials.question(info, rules.get(qid, {}))
        objective = items[qid]["distribution"] is not None
        problem = next((entry for entry in issues[qid] if entry[0] == "kind"), None)
        label = re.sub(r"\(P(\d+)\)", r"（\1）", qid.removeprefix("Q"))
        percent = 100 * sum(r.score for r in rows.values()) / maximum
        q.update(
            id=qid,
            parent=parent_question_id(qid),
            heat="hot" if percent < 55 else "warm" if percent < 75 else "cool",
            label=f"第 {label} 题",
            kind=info.question_type,
            objective=objective,
            segment=("choice" if "choice" in info.question_type else "fill") if objective else "written",
            points=info.max_score,
            rate=round(percent, 1),
            topic=None,
            cause=problem[1] if problem else "",
            causeGroup=groups(problem[2]) if problem else None,
        )
        if imported or objective:
            q["steps"] = []
        q["tip"] = tip_for(q)
        q["standouts"] = groups.standouts(qid, rows, percent, objective)
        candidates[qid] = diagnose(
            q,
            rows,
            raw,
            diagnosis.students if diagnosis else {},
            groups,
            materials,
            stars,
            aliases.get(qid, []),
        )
        candidates[qid] = [] if imported else sample_pool(candidates[qid], groups, raw, qid, rows)
        if not q["stem"]:
            q["stem"] = materials.assets.fragment(items[qid].get("stem_html"))
        q["reference"] = materials.reference(qid)
        questions.append(q)
    return questions, candidates, stars
