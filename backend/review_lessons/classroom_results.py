"""Read-only opening-screen and praise data from the existing score analysis."""
from __future__ import annotations

from collections import defaultdict

from backend.session_analysis import BAND_CUTOFFS, _PASS_CUTOFF, assemble_session_analysis


def prior_exam(db, session_id):
    """Most recent completed exam in the same volume preceding this one."""
    current = db.sessions.get_grading_session(session_id) or {}
    if not current.get("created_at"):
        return None
    key = (current["created_at"], session_id)
    return max((row for row in db.sessions.list_grading_sessions()
                if row.get("created_at") and row.get("status") == "completed" and row.get("has_results")
                and (row["created_at"], row["id"]) < key
                and (row.get("curriculum_volume_id") or "") == (current.get("curriculum_volume_id") or "")),
               key=lambda row: (row["created_at"], row["id"]), default=None)


def opening_results(db, data, full, data_root, records):
    roster = {str(s.student_id): {"name": s.student_name, "code": s.student_code, "class_name": s.class_name}
              for s in data.students}
    # Use the full exam roster for redaction, including when preparing a single class.
    redact = sorted({s.student_name for s in full.students if s.student_name})
    codes = sorted({s.student_code for s in full.students if s.student_code})
    for skipped in full.skipped:
        if skipped.get("student_name"):
            redact.append(str(skipped["student_name"]))
        if skipped.get("student_code"):
            codes.append(str(skipped["student_code"]))
    stats = {"present": len(data.students), "full_score": data.full_score or None,
             **{key: data.stats.get(key) for key in ("avg", "median", "max", "min", "pass_rate")}}
    praise = []
    prior = prior_exam(db, data.session_id)
    if prior and data.full_score > 0:
        previous = assemble_session_analysis(db, prior["id"], data_root=data_root,
                                             page_only=True, include_question_details=False)
        if previous.full_score > 0:
            by_id = {s.student_id: s for s in previous.students}
            for line, cutoff in (("跨优秀线", BAND_CUTOFFS[0]), ("跨及格线", _PASS_CUTOFF)):
                members = []
                for student in data.students:
                    old = by_id.get(student.student_id)
                    if old is None or old.class_name != student.class_name:
                        continue
                    if old.student_score / previous.full_score < cutoff / 100 <= student.student_score / data.full_score:
                        members.append(student.student_id)
                if members:
                    praise.append(dict(label=line, student_ids=members))

    classes = defaultdict(list)
    for student in data.students:
        classes[student.class_name].append(student)
    for peers in classes.values():
        peers.sort(key=lambda s: -s.student_score)
    for qid, rows in records.items():
        alternative, rare = [], []
        for peers in classes.values():
            scored = [rows[s.student_id] for s in peers if s.student_id in rows and rows[s.student_id]["max"] > 0]
            rare_full = scored and sum(not r["lost"] for r in scored) / len(scored) <= .3
            upper_half_cutoff = peers[max(0, len(peers) // 2 - 1)].student_score
            for student in peers:
                row = rows.get(student.student_id)
                if not row or row["max"] <= 0:
                    continue
                if row["alternative"] and row["score"] >= row["max"] / 2:
                    alternative.append(student.student_id)
                elif rare_full and not row["lost"] and student.student_score < upper_half_cutoff:
                    rare.append(student.student_id)
        for label, members in (("另解亮点", alternative), ("黑马满分", rare)):
            if members:
                praise.append(dict(label=label, item_id=qid, student_ids=members))
    return dict(stats=stats, praise=praise, roster=roster, redact=redact, codes=codes)
