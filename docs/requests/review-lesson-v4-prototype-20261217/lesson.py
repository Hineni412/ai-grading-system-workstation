"""Turn final-score records and the current cause-analysis projection into lessons."""

import json
import re
from collections import defaultdict

from answers import distribution, saved_groups
from evidence import Groups, classroom, highlights, overview, v4
from materials import Materials, short

from backend.cause_analysis import load_analysis
from backend.cause_scope import read_data
from backend.config_generation.contract import iter_effective_rubric_item_refs
from backend.review_lessons.presentation_assets import PresentationAssets
from backend.session_analysis import parent_question_id, student_cell_status
from backend.step_diagnosis import _step_evidence_box, build_session_step_diagnosis

OBJECTIVE = {
    "choice",
    "multiple_choice",
    "fill_blank",
    "fill_in_blank",
    "direct_answer",
    "judgement",
    "true_false",
    "single_choice",
}
IMPACTS = {"local": "局部失误", "method": "方法问题"}


def snapshot(grading, sid, students):
    active = {s.result_id: s.student_id for s in students}
    records = {}
    meta = {}
    for rid, blob in grading.execute("SELECT id,raw_json FROM session_results WHERE session_id=?", (sid,)):
        if rid in active:
            details = json.loads(blob or "{}").get("detail_metadata") or {}
            entries = details.values() if isinstance(details, dict) else details
            meta[rid] = {m["question_id"]: m for m in entries if isinstance(m, dict) and "question_id" in m}
    for rid, did, qid in grading.execute(
        """
        SELECT r.id,d.id,d.question_id FROM session_results r JOIN session_details d ON d.result_id=r.id
        WHERE r.session_id=?""",
        (sid,),
    ):
        if rid in active:
            records[active[rid], qid] = f"{rid}:{did}", meta[rid].get(qid, {})
    return records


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
        key, meta = raw.get((uid, qid), (None, {}))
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
        if key and (not record.lost or alternative):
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


def arrange(questions, topics, candidates, materials, imported):
    """Each question has a single owner in both presentation orders."""
    by_id = {q["id"]: q for q in questions}
    chosen = []
    for i, topic in enumerate(topics if not imported else []):
        options = [by_id[cell["q"]] for cell in topic["cells"] if cell["q"] in by_id]
        if not options:
            continue
        anchor = min(options, key=lambda q: (q in chosen, not bool(candidates[q["id"]][0]), q["rate"]))
        if anchor not in chosen:
            chosen.append(anchor)
            anchor["topic"] = i
        for q in options:
            if q["topic"] is None:
                q["topic"] = i

    for segment in ("choice", "fill", "written"):
        pool = [q for q in questions if q["segment"] == segment and q["stem"] and q["rate"] < 100]
        if pool and not imported:
            hardest = min(pool, key=lambda q: q["rate"])
            if hardest not in chosen:
                chosen.append(hardest)
    for q in questions:
        if imported or q["objective"] or q not in chosen:
            continue
        wrong, good = candidates[q["id"]]
        if wrong:
            q["sample"] = materials.sample(wrong, True)
            if q["sample"]:
                q["contrast"] = materials.sample(good, False, exclude_image=q["sample"]["image"])
    references = {}
    for q in questions:
        parent = parent_question_id(q["id"])
        if not imported:
            if parent not in references:
                references[parent] = materials.reference(q["id"])
            q["reference"] = references[parent]
    for q in chosen:
        if not imported:
            q["variant"] = materials.variant(q["id"])


def assemble(db, grading, bank, root, path, sid, scope, identity):
    assets = PresentationAssets(
        {"redact": [r[0] for r in identity if r[0]], "codes": [r[1] for r in identity if r[1]]}
    )
    analysis = load_analysis(db, sid, root / "reports", scope, 8)
    data = read_data(db, root, sid)
    students = [s for s in data.students if s.student_id in analysis.scope.members]
    assert students and len(students) == len(analysis.scope.members)
    groups = Groups(students, scope is not None, data.full_score)
    imported = data.session_kind == "zhixue_import"
    summary, praise = overview(db, root, analysis, data, students, groups)
    topics, issues, improvements = v4(analysis, groups, assets)
    diagnosis = (
        None
        if imported
        else build_session_step_diagnosis(db, sid, student_ids=list(groups.index), question_bank_path=path)
    )
    materials = Materials(db, bank, root, path, sid, assets, diagnosis.questions if diagnosis else {})
    rules = {qid: item for qid, _, _, item in iter_effective_rubric_item_refs(data.rubric)}
    raw = snapshot(grading, sid, students)
    records = defaultdict(dict)
    for student in students:
        for record in student.records:
            records[record.question_id][student.student_id] = record
    questions, candidates, stars = [], {}, set()
    aliases = saved_groups(root, sid)
    for info in data.questions:
        qid = info.question_id
        rows = records[qid]
        maximum = sum(r.max_score for r in rows.values())
        if not maximum:
            continue
        q = materials.question(info, rules.get(qid, {}))
        objective = info.question_type in OBJECTIVE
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
        if imported:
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
        questions.append(q)
    arrange(questions, topics, candidates, materials, imported)
    highlights(students, questions, improvements, stars, groups, praise)
    assert questions
    return {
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
        "aiPrep": {
            "version": 1,
            "followUpByQuestion": {},
            "transitionByTopic": {},
            "mnemonicByQuestion": {},
        },
    }
