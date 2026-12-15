"""成绩中心和学生档案的精确本地聚合。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from backend.error_causes import CAUSE_CATEGORIES, MECHANISMS
from backend.learning_portrait import load_exams, profile


def _natural_key(value: Any) -> list[Any]:
    return [int(part) if part.isdigit() else part
            for part in re.split(r"(\d+)", str(value))]


def _session_field(row: Any, name: str) -> Any:
    return row.get(name) if isinstance(row, dict) else getattr(row, name, None)


def _sessions_table(repositories: Any) -> list[dict[str, Any]]:
    """开考期/名称/册次与删除标记；走仓储列表，不直连数据库文件。"""
    rows = repositories.sessions.list_grading_sessions()
    return [{
        "id": int(_session_field(r, "id")),
        "session_name": str(_session_field(r, "session_name") or ""),
        "created_at": str(_session_field(r, "created_at") or ""),
        "curriculum_volume_id": str(_session_field(r, "curriculum_volume_id") or ""),
        "is_deleted": bool(_session_field(r, "is_deleted") or False),
    } for r in rows]


def semester_sessions(repositories: Any, session_id: int) -> list[dict[str, Any]]:
    """同一教材册、未删除的其他场次。"""
    rows = _sessions_table(repositories)
    current = next((r for r in rows if int(r["id"]) == int(session_id)), None)
    if current is None:
        return []
    volume = str(current.get("curriculum_volume_id") or "").strip()
    if not volume:
        return []
    return [r for r in rows
            if int(r["id"]) != int(session_id)
            and not r["is_deleted"]
            and str(r.get("curriculum_volume_id") or "").strip() == volume]


def earlier_sessions(repositories: Any, session_id: int) -> list[dict[str, Any]]:
    """同册内创建时间早于本场次的其他场次，按 (created_at, id) 升序。"""
    rows = _sessions_table(repositories)
    current = next((r for r in rows if int(r["id"]) == int(session_id)), None)
    if current is None:
        return []
    key = (str(current.get("created_at") or ""), int(current["id"]))
    return sorted(
        (r for r in semester_sessions(repositories, session_id)
         if (str(r.get("created_at") or ""), int(r["id"])) < key),
        key=lambda r: (str(r.get("created_at") or ""), int(r["id"])))


def student_profile(db, reports_dir, session_ids, student_id, *, data_root=None, inspector=False):
    """按所选考试、同班、同题、同机制去重。只返回当前学生自己的证据定位。"""
    selected = set(session_ids)
    exams = sorted((r for r in _sessions_table(db) if r["id"] in selected and not r["is_deleted"]),
                   key=lambda r: (r["created_at"], r["id"]))
    sessions = {r["id"]: r["session_name"] for r in exams}
    if inspector:
        from backend.student_insights import inspector_profile

        return inspector_profile(db, reports_dir, sessions, student_id, data_root)
    results = load_exams(db, reports_dir, sessions, {student_id}, data_root=data_root)
    personal = results[student_id]
    by_id = {exam.session_id: exam for exam in personal}
    single = {}
    for sid in sessions:
        view = profile(student_id, [by_id[sid]] if sid in by_id else [])
        # 历次明细在主视图只发一次，单场按场次筛选，保留跨场复现标记。
        single[str(sid)] = {k: v for k, v in view.items() if k not in {"student_id", "spectrum", "timelines"}}
    return {**profile(student_id, personal), "session_views": single,
            "sessions": [{"session_id": sid, "session_name": name} for sid, name in sessions.items()]}


def build_cause_overview(repositories: Any, session_id: int,
                         reports_dir: Path, class_name: str | None,
                         *, data_root: Path | None = None) -> dict[str, Any]:
    """当前学期按固定机制、题型、判定点、关键步骤精确统计。"""
    from backend.class_analysis import ClassAnalysisStateStore, session_error_records, _map_session_error_records
    from backend.error_patterns import session_primary_types
    from backend.session_analysis import (assemble_session_analysis, split_session_analysis_by_class,
                                          question_bank_db_path, parent_question_id)

    store = ClassAnalysisStateStore(Path(reports_dir))
    state = store.load(session_id) or {}
    data = assemble_session_analysis(repositories, int(session_id), data_root=data_root, page_only=True,
                                     include_answer_evidence=True, include_knowledge=True)
    primary = session_primary_types(question_bank_db_path(Path(repositories.db_path)), session_id)
    types = {q.question_id: primary.get(parent_question_id(q.question_id)) or q.question_type
             for q in data.questions}
    groups = split_session_analysis_by_class(data)
    class_names = list(groups)
    scope_group = groups.get(class_name) if class_name else None
    scope_students = (
        list(data.students) if not class_name
        else list(scope_group.students if scope_group is not None else []))
    scope_ids = {int(s.student_id) for s in scope_students}
    mapped = _map_session_error_records(repositories, state, data, sources=None,
                                        question_ids=None, include_skills=True)
    # 关键步骤跨题使用已解析的技能编号。无法解析时只保留本题步骤，避免把不同题的 S1 合在一起。
    skill_names = {}
    bank = question_bank_db_path(Path(repositories.db_path))
    skills = {key for by_question in mapped.values() for rows in by_question.values() for row in rows
              for key in row.get("skill_keys") or ()}
    if bank and skills:
        from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable

        try:
            resolver = CurrentKnowledgeResolver.from_active_database(bank)
            skill_names = {key: node.display_name for key in skills if (node := resolver.node(key))}
        except CurrentKnowledgeUnavailable:
            pass
    acc = {}
    per_student = {}
    crosses = {}

    def cross(axis, identity, label, mechanism, qid, student, example):
        if not identity:
            return
        entry = crosses.setdefault((axis, identity, mechanism), {
            "axis": axis, "label": label, "mechanism": mechanism, "members": set(), "questions": {}})
        entry["members"].add(student)
        members = entry["questions"].setdefault(qid, {})
        members.setdefault(example, set()).add(student)

    for sid in sorted(scope_ids):
        for qid, rows in mapped.get(sid, {}).items():
            for row in rows:
                theme = reason = row["mechanism"]
                tcat = category = row["category"]
                example = row["manifestation"]
                step = row.get("step_goal") or row.get("step_id")
                detail = f"{qid} · {step}" if step else qid
                source = "fixed"
                qtype = types.get(qid) or "解答题"
                qtype = {"choice": "选择题", "single_choice": "选择题", "fill_blank": "填空题",
                         "solution": "解答题", "subjective": "解答题", "proof": "证明题"}.get(qtype, qtype)
                cross("type", qtype, qtype, theme, qid, sid, example)
                linked = [key for key in row.get("skill_keys") or () if key in skill_names]
                for skill in linked:
                    cross("step", skill, skill_names[skill], theme, qid, sid, example)
                if step and not linked:
                    cross("step", (qid, row.get("part_id"), row.get("step_id")), detail, theme, qid, sid, example)
                for point in row.get("evidence_point_ids") or ():
                    cross("point", (row.get("evidence_version_id") or qid, point), f"{qid} · {point}",
                          theme, qid, sid, example)
                for node in data.knowledge_backfill.get(qid, ()):
                    label = node.get("label") or node.get("path") or node.get("name") or node.get("stable_key")
                    cross("knowledge", node.get("stable_key") or label, label, theme, qid, sid, example)
                key = (tcat, theme)
                bucket = acc.setdefault(key, {
                    "students": set(), "questions": {},
                    "manifestations": {},
                })
                bucket["students"].add(sid)
                bucket["questions"].setdefault(qid, set()).add(sid)
                man = bucket["manifestations"].setdefault(detail, {
                    "students": set(), "questions": {},
                    "originals": set(), "examples": {},
                    "source": source, "category": category})
                man["originals"].add(reason)
                if example:
                    man["examples"].setdefault(qid, {}).setdefault(str(example), set()).add(sid)
                man["students"].add(sid)
                man["questions"].setdefault(qid, set()).add(sid)
                per_student.setdefault((sid, key), set()).add(qid)

    earlier_rows = earlier_sessions(repositories, session_id)
    earlier_hits = {}
    for index, exam in enumerate(earlier_rows):
        records = session_error_records(repositories, exam["id"], reports_dir, data_root=data_root,
                                        student_ids=scope_ids, include_skills=False)
        for sid, questions in records.items():
            for qid, rows in questions.items():
                for row in rows:
                    name = row.get("mechanism")
                    if name in MECHANISMS:
                        key = (MECHANISMS[name][0], name)
                        earlier_hits.setdefault((sid, key), {}).setdefault(index, set()).add(qid)

    # 旧场独有、本场未见的学生：同主题只在旧场出现。
    earlier_only: dict[tuple[str, str], set[int]] = {}
    for (sid, key), _hits in earlier_hits.items():
        if sid not in (acc.get(key) or {}).get("students", set()):
            earlier_only.setdefault(key, set()).add(sid)

    student_meta = {int(s.student_id): s for s in scope_students}
    categories_out: list[dict[str, Any]] = []
    highlights: dict[str, Any] = {}
    all_theme_rows: list[dict[str, Any]] = []
    for category in CAUSE_CATEGORIES:
        rows = []
        for (tcat, theme), bucket in sorted(acc.items(),
                                            key=lambda kv: -len(kv[1]["students"])):
            if tcat != category:
                continue
            key = f"{tcat}|{theme}"
            students = []
            for sid in sorted(bucket["students"]):
                s = student_meta.get(sid)
                if s is None:
                    continue
                hits = earlier_hits.get((sid, (tcat, theme))) or {}
                students.append({
                    "student_id": sid,
                    "student_name": str(s.student_name),
                    "class_name": str(s.class_name or ""),
                    "question_ids": sorted(
                        per_student.get((sid, (tcat, theme)), set()),
                        key=_natural_key),
                    "earlier": [{
                        "session_id": int(earlier_rows[i]["id"]),
                        "session_name": str(earlier_rows[i]["session_name"] or ""),
                        "question_ids": sorted(qids, key=_natural_key),
                    } for i, qids in sorted(hits.items())],
                })
            within = sum(1 for st in students if len(st["question_ids"]) >= 2)
            cross = sum(1 for st in students if st["earlier"])
            row = {
                "key": key, "theme": theme, "category": tcat,
                "student_count": len(students),
                "repeat_count": sum(1 for st in students
                                    if len(st["question_ids"]) >= 2 or st["earlier"]),
                "within_count": within,
                "earlier_count": cross,
                "earlier_only_count": len(earlier_only.get((tcat, theme), set())),
                "questions": [
                    {"question_id": qid, "count": len(sids)}
                    for qid, sids in sorted(bucket["questions"].items(),
                                            key=lambda kv: _natural_key(kv[0]))],
                "manifestations": [
                    {"reason": reason,
                     "original_reasons": sorted(man["originals"]),
                     "student_count": len(man["students"]),
                     "questions": [
                         {"question_id": qid, "count": len(sids), "student_ids": sorted(sids),
                          "examples": [{"description": text, "student_ids": sorted(ids)}
                                       for text, ids in man["examples"].get(qid, {}).items()]}
                         for qid, sids in sorted(
                             man["questions"].items(),
                             key=lambda kv: _natural_key(kv[0]))],
                     "source": man["source"]}
                    for reason, man in sorted(
                        bucket["manifestations"].items(),
                        key=lambda kv: -len(kv[1]["students"]))],
                "students": students,
            }
            rows.append(row)
            all_theme_rows.append(row)
        if rows:
            categories_out.append({
                "category": category,
                "student_count": len({sid for (tc, _t), b in acc.items()
                                      if tc == category for sid in b["students"]}),
                "themes": rows,
            })

    # 三类重点：优先选不同主题。
    used_keys: set[str] = set()

    def _pick(rows_sorted: list[dict[str, Any]]) -> str | None:
        chosen = next((r for r in rows_sorted if r["key"] not in used_keys), None)
        chosen = chosen or (rows_sorted[0] if rows_sorted else None)
        if chosen is not None:
            used_keys.add(chosen["key"])
            return chosen["key"]
        return None

    highlights["most_common"] = _pick(sorted(
        all_theme_rows, key=lambda r: -r["student_count"]))
    highlights["most_repeated"] = _pick(sorted(
        all_theme_rows, key=lambda r: -r["repeat_count"]))
    cross_rows = [r for r in all_theme_rows if r["earlier_count"] > 0]
    highlights["cross_exam"] = _pick(sorted(
        cross_rows, key=lambda r: -r["earlier_count"])) if cross_rows else None

    repeat_students = []
    by_student: dict[int, dict[str, Any]] = {}
    for (sid, (tcat, theme)), qids in per_student.items():
        s = student_meta.get(sid)
        if s is None:
            continue
        hits = earlier_hits.get((sid, (tcat, theme))) or {}
        entry = by_student.setdefault(sid, {
            "student_id": sid,
            "student_name": str(s.student_name),
            "class_name": str(s.class_name or ""),
            "within_count": 0, "cross_count": 0, "themes": [],
        })
        if len(qids) >= 2:
            entry["within_count"] += 1
        if hits:
            entry["cross_count"] += 1
        entry["themes"].append({
            "key": f"{tcat}|{theme}", "theme": theme, "category": tcat,
            "question_ids": sorted(qids, key=_natural_key),
            "earlier": [{
                "session_id": int(earlier_rows[i]["id"]),
                "session_name": str(earlier_rows[i]["session_name"] or ""),
                "question_ids": sorted(qs, key=_natural_key),
            } for i, qs in sorted(hits.items())],
        })
    for entry in by_student.values():
        if entry["within_count"] or entry["cross_count"]:
            entry["themes"].sort(key=lambda t: (-len(t["question_ids"]), t["theme"]))
            repeat_students.append(entry)
    repeat_students.sort(key=lambda e: (-e["cross_count"], -e["within_count"],
                                        e["student_name"]))

    session_row = next(
        (r for r in _sessions_table(repositories)
         if int(r["id"]) == int(session_id)), {})
    return {
        "session": {
            "id": int(session_id),
            "name": str(session_row.get("session_name") or ""),
        },
        "class_name": class_name or None,
        "class_names": class_names,
        "crosses": [
            {"axis": item["axis"], "label": item["label"], "mechanism": item["mechanism"],
             "student_count": len(item["members"]),
             "questions": [{"question_id": qid, "count": len(set().union(*details.values())),
                            "student_ids": sorted(set().union(*details.values())),
                            "examples": [{"description": desc, "student_ids": sorted(ids)}
                                         for desc, ids in details.items()]}
                           for qid, details in item["questions"].items()]}
            for item in sorted(crosses.values(), key=lambda v: (-len(v["members"]), v["label"], v["mechanism"]))
        ],
        "earlier_sessions": [{
            "id": int(r["id"]),
            "name": str(r.get("session_name") or ""),
        } for r in earlier_rows],
        "themes_state": {"unmapped_patterns": 0, "total_patterns": len(acc)},
        "students_with_errors": len({
            sid for bucket in acc.values() for sid in bucket["students"]}),
        "categories": categories_out,
        "highlights": highlights,
        "repeat_students": repeat_students,
    }
