from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

from backend.repositories.access import GradingRepositoryAccess
from question_bank.services.source_question_link_service import SourceQuestionLinkService
from backend.question_id_contract import question_id_coordinates


def confirmed_bank_question_links(
    question_bank_db_path: Path, session_ids: list[int],
) -> dict[tuple[int, str], int]:
    path = Path(question_bank_db_path)
    if not session_ids or not path.exists():
        return {}
    links: dict[tuple[int, str], int] = {}
    try:
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except (OSError, sqlite3.Error):
        return {}
    try:
        conn.row_factory = sqlite3.Row
        service = SourceQuestionLinkService(path, external_connection=conn)
        for session_id in session_ids:
            try:
                session_links = service.list_links(session_id)
            except (OSError, sqlite3.Error, ValueError):
                continue
            for link in session_links:
                source_id = str(link.get("source_question_id") or "").strip()
                bank_id = link.get("bank_question_id")
                if link.get("status") == "confirmed" and source_id and bank_id is not None:
                    links[(session_id, source_id)] = int(bank_id)
    finally:
        conn.close()
    return links


def lookup_bank_question_id(links, session_id: int, question_id: str) -> int | None:
    bank_id = links.get((session_id, question_id))
    if bank_id is not None:
        return bank_id
    coordinates = question_id_coordinates(question_id)
    if coordinates is None or coordinates[1] is None:
        return None
    return links.get((session_id, f"Q{coordinates[0]}"))


def student_exam_evidence(
    db: GradingRepositoryAccess,
    question_bank_db_path: Path,
    student_ids: list[int],
    curriculum_volume_id: str | None = None,
) -> list[dict]:
    if not student_ids:
        return []
    rows = db.results.get_active_assessment_evidence(student_ids=student_ids)
    if curriculum_volume_id is not None:
        session_ids = {
            int(item["id"]) for item in db.sessions.list_grading_sessions()
            if curriculum_volume_id and item.get("curriculum_volume_id") == curriculum_volume_id
            and not item.get("is_deleted")
        }
        rows = [row for row in rows if int(row["session_id"]) in session_ids]
    links = confirmed_bank_question_links(
        question_bank_db_path, sorted({int(row["session_id"]) for row in rows}),
    )
    return [dict(row, bank_question_id=lookup_bank_question_id(
        links, int(row["session_id"]), str(row.get("question_id") or ""),
    )) for row in rows]


def student_key_step_pages(service, volume_id, students, assessment_rows, *, projections=None):
    """Format one student's page or a semester publication from the same exam records."""
    from backend.step_diagnosis import (
        build_session_step_diagnosis, collect_student_key_step_repeats, collect_student_stuck_chains,
    )
    from backend.step_trace import diagnostic_outcomes
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume

    by_session = defaultdict(list)
    evidence = {}
    for row in assessment_rows:
        session_id = int(row["session_id"])
        by_session[session_id].append(row)
        evidence[int(row["student_id"]), session_id, str(row["question_id"])] = row
    links = confirmed_bank_question_links(service.question_bank_db_path, sorted(by_session))
    diagnoses = [
        build_session_step_diagnosis(
            service.db, session_id, student_ids=sorted({int(row["student_id"]) for row in rows}),
            question_bank_path=service.question_bank_db_path, assessment_rows=rows,
            question_projection=projections.get(session_id) if projections is not None else None,
            use_saved_step_history=True,
        )
        for session_id, rows in sorted(by_session.items())
    ]
    volume = curriculum_volume(volume_id=volume_id) if volume_id else None
    volume_order = int(volume["order"]) if volume else None
    for student in students:
        sid = int(student["id"])
        repeats = collect_student_key_step_repeats(diagnoses, sid)
        chains = collect_student_stuck_chains(diagnoses, sid, volume_order, repeats=repeats)
        trace = chains.pop("trace")
        # 过关的先修也能核对作答。与独立失分明细分开，避免进入错题和报告。
        passed = {key for key, node in trace["nodes"].items() if node["met"] and not node["independent"]}
        completed = defaultdict(list)
        for diagnosis in diagnoses:
            for qid, item in diagnosis.students.get(sid, {}).items():
                seen = set()
                for step in item.get("steps", ()):
                    for target, outcome in diagnostic_outcomes(step):
                        key = target["key"]
                        if outcome == "met" and key in passed and key not in seen:
                            seen.add(key)
                            completed[key].append({
                                "session_id": diagnosis.session_id, "session_name": diagnosis.session_name,
                                "question_id": str(qid), "step_id": step["step_id"],
                                "goal": step["goal"], "reason": step.get("reason") or "",
                                "source": item.get("source"),
                            })
        detail = {**repeats, "trace": trace, "chains": chains, "completed": dict(completed)}
        for item in _key_step_items(detail):
            exam, qid = item["session_id"], item["question_id"]
            row = evidence.get((sid, exam, qid))
            if row is not None:
                item["bank_question_id"] = lookup_bank_question_id(links, exam, qid)
                item["evidence_url"] = row.get("diagnosis_evidence_url") or (
                    f"/api/sessions/{exam}/results/{int(row['result_id'])}/details/{int(row['detail_id'])}/crop")
        yield sid, {"student": student, **detail}


def _key_step_items(detail):
    for items in detail.get("completed", {}).values():
        yield from items
    for group in (detail["repeated"], detail["singles"], detail["chains"]["nodes"]):
        for entry in group:
            yield from entry["items"]


def apply_original_availability(detail, data_root):
    """Original pages may have been cleared since the diagnosis was published."""
    from backend.files.session_originals import originals_state

    sessions = {item["session_id"] for item in _key_step_items(detail) if item.get("evidence_url")}
    cleared = {sid for sid in sessions if originals_state(data_root, sid) in {"clearing", "cleared"}}
    if cleared:
        for item in _key_step_items(detail):
            if item["session_id"] in cleared:
                item["evidence_url"] = None
