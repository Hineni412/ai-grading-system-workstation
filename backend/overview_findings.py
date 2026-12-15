"""成绩总览的独立失分记录。对齐当前分数、讲评证据和本场判定点，只读。"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from typing import Any

from backend.cause_themes import earlier_sessions
from backend.class_analysis import ClassAnalysisStateStore, _index_saved_error_records
from backend.error_causes import BLANK, UNKNOWN
from backend.mechanism_analysis import confirmed_steps
from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps
from backend.session_analysis import (
    SessionAnalysisData, assemble_session_analysis, natural_question_order, parent_question_id,
    question_bank_db_path,
)
from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
from question_bank.solution_evidence.evidence_snapshot import load_snapshot

# 这里的未完成单列为状态，不改变个人报告的固定机制词表。
_STATES = {BLANK: "blank", "做了一半没做完": "unfinished", UNKNOWN: "unknown"}
_NO_INK = re.compile(r"(无|未作答|未见|未写|无有效作答|未见相关笔迹|无相关笔迹|没有|无法识别|无笔迹|未体现|缺失|未提供|空白|N/?A|NULL|[-—…]+)[。：: ]*", re.I)


def _text(value: Any) -> str:
    if not isinstance(value, str) or "data:image/" in value.lower():
        return ""
    return value.strip()


def _key(sid, step):
    return (sid, step.get("part_id"), step.get("step_id"), _text(step.get("student_evidence")))


def _titles(saved: dict) -> dict:
    """讲评标题只给能逐生、逐步对应到唯一一组的当前失误使用。"""
    if saved.get("needs_update") or not saved.get("result"):
        return {}
    source = saved.get("input") or {}
    owners = source.get("evidence_students") or {}
    groups = defaultdict(set)
    for i, group in enumerate(saved["result"].get("groups") or []):
        title = _text(group.get("reason"))
        if title and title not in _STATES:
            for key in group.get("evidence_ids") or []:
                groups[key].add((i, title))
    titles = defaultdict(set)
    for item in source.get("evidence") or []:
        for step in item.get("failed_steps") or [{}]:
            choices = groups.get(step.get("id") or item.get("id"))
            if choices:
                for sid in owners.get(item.get("id"), ()):
                    titles[_key(sid, step)].update(choices)
    return {key: next(iter(choices)) for key, choices in titles.items() if len(choices) == 1}


def _step_index(steps: list, row: dict) -> int | None:
    matches = [i for i, spec in enumerate(steps)
               if row.get("step_id") and row["step_id"] == spec.get("step_id")
               and (not row.get("part_id") or row["part_id"] == spec.get("part_id"))]
    return matches[0] if len(matches) == 1 else None


def _point_details(frozen, steps, resolver):
    """只用本场版本直接关联的技能，不能用整题技能或相同的步骤序号猜测。"""
    anchors = {p["evidence_point_id"]: _text(p.get("answer_anchor"))
               for part in (frozen.get("evidence") or {}).get("parts") or []
               for p in part.get("evidence_points") or [] if p.get("evidence_point_id")}
    links = frozen.get("links") or {}
    out = []
    for step in steps:
        points = step.get("evidence_point_ids") or []
        keys = set()
        for pid in points:
            for link in links.get(pid) or []:
                key = str(link.get("stable_key") or link.get("term_id") or "")
                if (link.get("role") == "direct" and link.get("resolution_status") == "resolved"
                        and key.startswith("sk_")):
                    keys.add(key)
        skill = None
        if len(keys) == 1 and resolver is not None:
            key = next(iter(keys))
            node = resolver.node(key)
            if node:
                label = node.display_name.split("｜")[-1].removeprefix("技能·").strip()
                if label:
                    skill = {"key": key, "label": label}
        refs = [anchors[p] for p in points] if all(anchors.get(p) for p in points) else []
        out.append((skill, refs))
    return out


def project_findings(data: SessionAnalysisData, state: dict, snapshot: dict, resolver) -> dict:
    index = _index_saved_error_records(state, data)
    saved = (state.get("cause_analysis") or {}).get("questions") or {}
    questions = {q.question_id: q for q in data.questions}
    records = {(s.student_id, r.question_id): r for s in data.students for r in s.records if r.lost}
    facts, statuses = [], []
    for qid, members in index.items():
        if qid not in questions:
            continue
        frozen = (snapshot.get("questions") or {}).get(parent_question_id(qid)) or {}
        steps = rubric_scoring_unit_steps(data.rubric or {}, qid)
        details = _point_details(frozen, steps, resolver)
        titles = _titles(saved.get(qid) or {})
        for sid, rows in members.items():
            record = records.get((sid, qid))
            if not record or record.answer_state == "uncertain":
                continue
            base = {"student_id": sid, "question_id": qid, "score": record.score, "max_score": record.max_score}
            states, valid = set(), []
            for row in confirmed_steps(record, rows):
                kind = row["mechanism"]
                if kind in _STATES:
                    states.add(kind)
                    continue
                pos = _step_index(steps, row)
                skill, refs = None, []
                if (pos is not None and row.get("evidence_version_id")
                        and row["evidence_version_id"] == frozen.get("source_evidence_version_id")):
                    skill, refs = details[pos]
                    matching = [s for s in record.failed_steps if _step_index(steps, s) == pos]
                    if record.teacher_score_changed or len(matching) != 1:
                        refs = []
                group, title = titles.get(_key(sid, row), (None, ""))
                ink = _text(row.get("student_evidence"))
                valid.append({
                    **base, "kind": kind, "step": pos, "goal": _text(row.get("step_goal")),
                    "skill": skill, "group": group, "title": title,
                    "ink": "" if _NO_INK.fullmatch(ink) else ink, "refs": refs,
                    "note": _text(row.get("manifestation")),
                })
            if valid:
                facts.extend(valid)
            elif states:
                # 一人一题只占一个状态，不能挤进讲评或反复名单。
                statuses.append({**base, "state": next(label for key, label in _STATES.items() if key in states)})
    return {"facts": facts, "statuses": statuses}


def session_findings(db, session_id: int, reports_dir: Path, class_name: str | None,
                     *, data_root: Path | None):
    data = assemble_session_analysis(db, session_id, data_root=data_root, page_only=True,
                                     include_answer_evidence=True)
    if class_name is not None:
        data = replace(data, students=[s for s in data.students if (s.class_name or "未分班") == (class_name or "未分班")])
    store = ClassAnalysisStateStore(reports_dir)
    state = store.load(session_id) or {}
    snapshot = load_snapshot(data_root / "config" / "uploaded", session_id) if data_root else None
    bank = question_bank_db_path(Path(db.db_path))
    resolver = None
    if bank and snapshot:
        try:
            resolver = CurrentKnowledgeResolver.from_active_database(bank)
        except CurrentKnowledgeUnavailable:
            pass
    return project_findings(data, state, snapshot or {}, resolver), resolver


def build_overview_findings(db, session_id: int, reports_dir: Path, class_name: str | None,
                            *, data_root: Path | None) -> dict:
    result, _ = session_findings(db, session_id, reports_dir, class_name, data_root=data_root)
    store = ClassAnalysisStateStore(reports_dir)
    current = {(r["student_id"], r["kind"]) for r in result["facts"]}
    ids = {sid for sid, _ in current}
    history = []
    for exam in earlier_sessions(db, session_id) if ids else ():
        previous = assemble_session_analysis(db, exam["id"], data_root=data_root, page_only=True,
                                             include_answer_evidence=True)
        previous = replace(previous, students=[s for s in previous.students if s.student_id in ids])
        index = _index_saved_error_records(store.load(exam["id"]) or {}, previous)
        for student in previous.students:
            sid = student.student_id
            matches = defaultdict(set)
            for record in student.records:
                if record.answer_state == "uncertain":
                    continue
                qid = record.question_id
                for row in confirmed_steps(record, index.get(qid, {}).get(sid, [])):
                    if (sid, row["mechanism"]) in current:
                        matches[row["mechanism"]].add(qid)
            for kind, qids in matches.items():
                history.append({"student_id": sid, "kind": kind, "session_id": exam["id"],
                                "session_name": exam["session_name"], "question_ids": natural_question_order(list(qids))})
    return {**result, "history": history}
