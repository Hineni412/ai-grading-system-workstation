"""独立的关键步骤作答记录。只发布来源定位和对错，不复制笔迹或参与评分。"""
from collections import defaultdict
from contextlib import closing, nullcontext
import json
import sqlite3

from question_bank.current_knowledge import CurrentKnowledgeResolver
from question_bank.mastery.current import CurrentMasteryCalculator, _parse_datetime
from question_bank.question_types import is_type_key
from question_bank.taxonomy.key_step_prerequisites import describe


def _training_actions(service, volume, session_ids, students):
    if not volume or not students:
        return
    path = service.question_bank_db_path
    connection = service.question_bank_connection
    with (nullcontext(connection) if connection is not None else
          closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True))) as bank:
        if connection is None:
            bank.row_factory = sqlite3.Row
        if not bank.execute("SELECT 1 FROM training_evidence_records WHERE status='active' LIMIT 1").fetchone():
            return
        calculator = CurrentMasteryCalculator(path, CurrentKnowledgeResolver.from_connection(bank),
                                              read_connection=bank)
        records = calculator.training_observations(
            exclude_evidence_ids=frozenset(), allowed_student_ids=frozenset(map(str, students)),
            curriculum_volume_id=volume, semester_session_ids=frozenset(session_ids))
        ids = {r.activity[1] for items in records.values() for r in items if r.observed_step}
        if not ids:
            return
        pages = defaultdict(list)
        for student, submission, revision, batch, page in bank.execute(
                "SELECT s.student_id,s.submission_id,s.revision,s.batch_id,p.scan_page_id "
                "FROM training_submissions s JOIN training_submission_pages p "
                "ON s.submission_id=p.submission_id AND s.batch_id=p.batch_id "
                "WHERE s.submission_id IN (SELECT value FROM json_each(?)) "
                "AND p.state='assigned' AND s.status='ready' ORDER BY p.claimed_page_number,p.scan_page_id",
                (json.dumps(sorted(ids)),)):
            pages[str(student), submission, revision].append((batch, page))
        for (student, key), items in records.items():
            for record in items:
                if not record.observed_step or not record.occurred_at:
                    continue
                _, submission, revision = record.activity
                yield (student, key, record.activity, record.response_key, record.occurred_at,
                       "met" if record.achieved_points == record.total_points else "independent",
                       record.type_keys, pages[student, submission, revision])


def _exam_actions(diagnoses, times, fallback_types):
    from backend.step_trace import verified_actions

    for diagnosis in diagnoses:
        session = diagnosis.session_id
        at = _parse_datetime(times.get(str(session)))
        if at is None:
            continue
        for student, questions in diagnosis.students.items():
            for qid, item in questions.items():
                types = item.get("type_keys") or fallback_types.get((str(student), session, qid), ())
                for step in item.get("steps", ()):
                    for key, state in verified_actions(step).items():
                        yield (str(student), key, ("exam", session), (str(qid),), at, state, types, ())


def summarize_actions(actions, names=None):
    """Resolve duplicates before grouping by activity. A later part in one paper is not a retest."""
    grouped = defaultdict(dict)
    for student, key, activity, part, at, state, types, pages in actions:
        if not key.startswith("sk_") or state not in {"met", "independent"}:
            continue
        units = grouped[student, key]
        unit = units.setdefault((activity, part), (at, set(), set(), pages))
        unit[1].add(state)
        unit[2].update(types)
    result = defaultdict(list)
    for (student, key), units in grouped.items():
        events, activities, failed = [], set(), set()
        latest = last_loss = None
        for (activity, part), (at, states, types, pages) in sorted(
                units.items(), key=lambda row: (row[1][0], row[0]), reverse=True):
            if len(states) != 1:
                continue
            lost = "independent" in states
            if latest is None:
                latest = at
            activities.add(activity)
            if lost:
                failed.add(activity)
                if last_loss is None:
                    last_loss = at
            events.append(dict(session_id=activity[1] if activity[0] == "exam" else None,
                               question_id=" · ".join(part), lost=lost,
                               occurred_at=at.isoformat(), type_keys=sorted(types), pages=pages))
        if not events:
            continue
        losses = sum(e["lost"] for e in events)
        # Tied timestamps cannot establish which activity came later.
        improved = last_loss is not None and last_loss < latest
        status = ("improved" if improved else "repeated" if len(failed) > 1 else
                  "multiple" if losses > 1 else "single" if losses else
                  "consistent" if len(activities) > 1 else "observed")
        name, volume, chapter = describe(key)
        if names and (label := names.get(key)) and not label.startswith("sk_"):
            name = label
        result[student].append(dict(key=key, name=name, volume=volume, chapter=chapter,
                                    status=status, activities=len(activities), failed=len(failed),
                                    losses=losses, events=events))
    return dict(result)


def semester_step_mastery(service, diagnoses, profile, volume, session_ids, students):
    from itertools import chain
    from question_bank.taxonomy.step_observation import release_step_index
    from question_bank.current_knowledge import CurrentKnowledgeUnavailable
    try:
        resolver = (CurrentKnowledgeResolver.from_connection(service.question_bank_connection)
                    if service.question_bank_connection is not None
                    else CurrentKnowledgeResolver.from_active_database(service.question_bank_db_path))
    except CurrentKnowledgeUnavailable:
        resolver = None
    names = release_step_index(resolver).names
    times = service.mastery_session_times(exam_scope=profile.get("exam_scope") or {})
    fallback = defaultdict(set)
    for student in profile.get("students", ()):
        for point in student.get("weak_points", ()):
            if is_type_key(point.get("knowledge_key")):
                for ref in point.get("source_question_refs", ()):
                    fallback[str(student["student_id"]), ref.get("session_id"), ref.get("question_id")].add(
                        point["knowledge_key"])
    actions = chain(_exam_actions(diagnoses, times, fallback),
                    _training_actions(service, volume, session_ids, students))
    return summarize_actions((row for row in actions if row[1] in names), names)
