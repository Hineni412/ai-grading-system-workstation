"""投影有效失分步骤。讲评名称只在本题显示，不参与个人画像。"""

from __future__ import annotations

from collections import Counter
from typing import Any

from backend.error_causes import BLANK, DIMENSIONS, MECHANISMS, UNKNOWN, clean_cause_text, mechanism_of
from backend.error_patterns import CHOICE_TYPES, FILL_TYPES, kind_for_category
from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps
from backend.session_analysis import parent_question_id


def objective(qtype: str) -> bool:
    return qtype in CHOICE_TYPES or qtype in FILL_TYPES


def blank(record: Any) -> bool:
    if record.answer_state in {"blank", "discarded_only", "answer_discarded", "answer_discarded_by_smudge"}:
        return True
    return not record.student_answer and record.answer_state not in {"uncertain", "clear"} and (
        record.error_category in {"未作答", "作废答案"} or record.answer_state == "blank_or_no_valid_work"
    )


def independent(record: Any) -> bool:
    if not record.lost:
        return False
    if record.failed_steps:
        return any(not step.get("carried_error_from") and step.get("achievement") not in {"full", "equivalent"}
                   for step in record.failed_steps)
    if record.teacher_step_reviewed:
        return False
    return not any(s.get("carried_error_from") for s in record.scoring_steps)


def mechanism_index(data: Any, *, history=None, question_ids=None) -> dict:
    """按题、学生保留每个独立步骤。教师最终分始终来自当前快照。"""
    types = {q.question_id: q.question_type for q in data.questions}
    rubric = data.rubric or {}
    versions = {parent_question_id(str(q.get("question_id") or "")): q.get("source_evidence_version_id")
                for q in rubric.get("questions") or [] if isinstance(q, dict)}
    steps = {}
    out: dict = {}
    for student in data.students:
        for record in student.records:
            qid = record.question_id
            if question_ids is not None and qid not in question_ids or not independent(record):
                continue
            is_blank = blank(record)
            if objective(types.get(qid)):
                explicit_blank = record.answer_state in {"blank", "blank_or_no_valid_work"} or (
                    not record.answer_state and record.error_category == "未作答"
                )
                if not is_blank or not explicit_blank:
                    continue
            if qid not in steps:
                steps[qid] = rubric_scoring_unit_steps(rubric, qid)
            units = [{}] if is_blank else (record.failed_steps or [{}])
            rows = []
            for step in units:
                if step.get("carried_error_from") or step.get("achievement") in {"full", "equivalent"}:
                    continue
                step_id, part_id = step.get("step_id"), step.get("part_id")
                spec = next((s for s in steps[qid] if step_id and s.get("step_id") == step_id
                             and (not part_id or not s.get("part_id") or s["part_id"] == part_id)), {})
                detail = (step.get("reason") if step.get("deduction_source") == "teacher"
                          else step.get("missing_or_error") or step.get("reason"))
                detail = clean_cause_text(detail or record.teacher_comment or record.error_summary
                                          or record.deduction_reason)
                name = mechanism_of(step.get("mechanism"))
                if is_blank:
                    name = BLANK
                elif name == BLANK:
                    name = UNKNOWN
                if not is_blank and "mechanism" not in step and history and not record.teacher_score_changed:
                    for saved in history.get(qid, {}).get(student.student_id, ()):
                        if (saved.get("step_id") == step_id and saved.get("part_id") == part_id
                                and saved.get("manifestation") == (detail or UNKNOWN)
                                and saved.get("student_evidence") == step.get("student_evidence")):
                            name = mechanism_of(saved.get("mechanism"))
                            break
                category, dimension = MECHANISMS[name]
                rows.append({
                    "student_id": student.student_id, "question_id": qid, "step_id": step_id,
                    "part_id": part_id, "step_goal": str(spec.get("core_goal") or spec.get("description") or ""),
                    "evidence_point_ids": spec.get("evidence_point_ids") or [],
                    "evidence_version_id": versions.get(parent_question_id(qid)),
                    "student_evidence": step.get("student_evidence"),
                    "manifestation": detail or (BLANK if is_blank else UNKNOWN),
                    "mechanism": name, "pattern": name, "pattern_status": "fixed",
                    "category": category, "dimension": dimension, "kind": kind_for_category(category),
                    "score": record.score, "max_score": record.max_score, "lost_points": record.lost_points,
                })
            if rows:
                out.setdefault(qid, {})[student.student_id] = rows
    return out


def confirmed_steps(record, rows):
    """只保留已按当前分数校验过且无需复核的步骤。"""
    pending = {(s.get("part_id"), s.get("step_id")) for s in record.scoring_steps + record.failed_steps
               if s.get("achievement") == "uncertain"}
    return [row for row in rows if (row.get("part_id"), row.get("step_id")) not in pending]


def spectrum(rows) -> list[dict]:
    counts = Counter(MECHANISMS[row["pattern"]][1] for row in rows if row.get("pattern") in MECHANISMS)
    total = sum(counts[d] for d in DIMENSIONS)
    return [{"dimension": d, "count": counts[d], "percent": round(100 * counts[d] / total, 1) if total else 0}
            for d in DIMENSIONS]
