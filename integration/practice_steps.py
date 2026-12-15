"""Selected exam point records shared by published statistics and personal papers."""
from collections import defaultdict

from question_bank.question_types import is_type_key


def key_step_type_evidence(service, profile, *, assessment_rows=None, volume_id=None, include_chains=True):
    """Prepare the existing step diagnosis once in the semester publish job."""
    student_ids = [int(student["student_id"]) for student in profile.get("students") or []]
    scope = profile.get("exam_scope") or {}
    sessions = scope.get("sessions") or [{"session_id": sid} for sid in scope.get("session_ids", ())]
    session_ids = [int(session["session_id"]) for session in sessions]
    if not student_ids or not session_ids:
        return {"students": profile.get("students") or [], "sessions": sessions, "rows": {}}
    from backend.step_diagnosis import build_session_step_diagnosis
    by_session = {}
    if assessment_rows is not None:
        for row in assessment_rows:
            by_session.setdefault(int(row["session_id"]), []).append(row)
    diagnoses = [
        build_session_step_diagnosis(
            service.db, session_id, student_ids=student_ids,
            question_bank_path=service.question_bank_db_path,
            assessment_rows=by_session.get(session_id, []) if assessment_rows is not None else None,
        )
        for session_id in session_ids
    ]
    from backend.students.exam_evidence import confirmed_bank_question_links, lookup_bank_question_id
    links = confirmed_bank_question_links(service.question_bank_db_path, session_ids)
    bank_ids = sorted({bank_id for session_id in session_ids for diagnosis in diagnoses
                       if diagnosis.session_id == session_id
                       for student_items in diagnosis.students.values()
                       for qid in student_items
                       if (bank_id := lookup_bank_question_id(links, session_id, qid)) is not None})
    type_by_bank: dict[int, str] = {}
    if bank_ids:
        marks = ",".join("?" for _ in bank_ids)
        tag_sql = (
            "SELECT question_id,tag_value FROM question_tags "
            "WHERE tag_type='knowledge_point' AND tag_value LIKE 'kp\\_%' ESCAPE '\\' "
            f"AND question_id IN ({marks}) ORDER BY id"
        )
        if service.question_bank_connection is not None:
            tag_rows = service.question_bank_connection.execute(tag_sql, bank_ids).fetchall()
        else:
            from contextlib import closing
            from question_bank.services.question_read_service import _open_direct_read_connection
            with closing(_open_direct_read_connection(service.question_bank_db_path)) as bank:
                tag_rows = bank.execute(tag_sql, bank_ids).fetchall()
        for row in tag_rows:
            type_by_bank.setdefault(int(row["question_id"]), str(row["tag_value"]))
    rows = {}
    steps = {}
    order = 0
    for diagnosis in diagnoses:
        for student_id, student_items in diagnosis.students.items():
            for qid, item in student_items.items():
                bank_id = lookup_bank_question_id(links, diagnosis.session_id, str(qid))
                type_key = type_by_bank.get(bank_id or -1)
                if not type_key:
                    continue
                for step in item.get("steps") or []:
                    state = str(step.get("state") or "")
                    if state not in {"independent", "met"}:
                        continue
                    step_id = str(step.get("step_id") or "")
                    uid = (diagnosis.session_id, str(qid), step_id)
                    if uid not in steps:
                        steps[uid] = (
                            type_key,
                            tuple((str(target["key"]), str(target.get("name") or target["key"]))
                                  for target in diagnosis.type_steps.get((qid, step_id), step.get("key_steps") or [])
                                  if target.get("key")),
                            tuple((str(node["key"]), str(node["name"]), bool(node["direct"]))
                                  for node in diagnosis.linked_nodes.get((qid, step_id), ())))
                    if steps[uid][1] or steps[uid][2]:
                        rows.setdefault(str(student_id), []).append((order, *uid, state))
                        order += 1
    if not include_chains:
        return {"steps": steps, "rows": rows}
    from backend.step_trace import observations
    traces = {str(student): list(observations(diagnoses, student)) for student in student_ids}
    stuck_counts = {}
    for student, entries in traces.items():
        lost = defaultdict(set)
        for exam, qid, key, _, state, *_ in entries:
            if state == "independent":
                lost[key].add((exam, qid))
        stuck_counts[student] = sum(len(items) >= 2 for items in lost.values())
    return {"students": profile.get("students") or [], "sessions": sessions, "rows": rows, "traces": traces,
            "steps": steps, "stuck_counts": stuck_counts}


def personal_exam_steps(student, evidence, metadata, forms):
    """Retain direct losses by type and the latest observed outcome of each skill."""
    events = defaultdict(list)
    parts = {}
    times = {}
    tiers = {}
    for point in student.get("weak_points", ()):
        typ = point.get("knowledge_key")
        if not is_type_key(typ):
            continue
        tiers[typ] = point.get("tier")
        for ref in point.get("source_question_refs", ()):
            if not ref.get("session_id") or ref.get("source_kind") == "training":
                continue
            session = int(ref["session_id"])
            qid = str(ref.get("question_id") or "")
            at = str(ref.get("occurred_at") or "")
            part = ref.get("assessment") or {}
            times[session] = at
            parts[session, qid] = part
            single = (forms.get(ref.get("bank_question_id")) in {"选择题", "填空题"}
                      or metadata.get(str(session), {}).get(qid, {}).get("is_single_result"))
            if (not part.get("eligible") or not part.get("part_difficulty") or part.get("difficulty_source") != "formula"
                    or (not single and part.get("granularity") not in {"step", "part"})
                    or ref.get("score_awarded") is None or not ref.get("full_score")):
                continue
            failed = ref["score_awarded"] < ref["full_score"]
            if not failed or part.get("loss_scope") != "local_only":
                events[typ].append((at, failed))
    latest = defaultdict(dict)
    step_attempts = defaultdict(lambda: defaultdict(dict))
    for _, session, qid, step, state in evidence.get("rows", {}).get(str(student["student_id"]), ()):
        at = times.get(session)
        part = parts.get((session, qid), {})
        if not at or part.get("loss_scope") == "local_only" or state not in {"independent", "met"}:
            continue
        typ, skills, _ = evidence["steps"][session, qid, step]
        failed = state == "independent"
        if failed and part.get("difficulty_source") == "formula" and part.get("part_difficulty"):
            events[typ].append((at, True))
        for key, _ in skills:
            if not key.startswith("sk_"):
                continue
            latest[typ][key] = max(latest[typ].get(key, ("", False)), (at, failed))
            attempts = step_attempts[typ][key]
            attempts[session] = max(attempts.get(session, ("", False)), (at, failed))
    losses = {typ for typ, refs in events.items() if any(f for _, f in refs)
              and (tiers.get(typ) in {"weak", "unsteady"} or max(refs)[1])}
    return {"loss_types": sorted(losses), "step_results": dict(latest),
            "step_attempts": {typ: {key: sorted(attempts.values()) for key, attempts in skills.items()}
                              for typ, skills in step_attempts.items()}}
