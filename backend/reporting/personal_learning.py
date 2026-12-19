"""Student-only projection for the interactive parent report.

Use final scores for amounts, step diagnoses for attribution and verified
cause events for progress. The caller supplies the report's as-of history.
"""
from __future__ import annotations

import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, replace

from backend.cause_analysis import _groups
from backend.cause_evidence import collect
from backend.cause_scope import read_data
from backend.class_analysis import ClassAnalysisStateStore
from backend.error_causes import BLANK, UNKNOWN, clean_cause_text
from backend.session_analysis import SessionAnalysisData, StudentReportData, question_bank_db_path, student_cell_status
from backend.step_trace import trace_outcomes
from backend.students.recurring_causes import History
from backend.config_generation.score_policy import SOLUTION_TYPES
from question_bank.question_types import is_type_key

_log = logging.getLogger(__name__)


@dataclass
class ExamWork:
    data: SessionAnalysisData
    student: StudentReportData
    items: dict
    events: list
    supporting: dict
    evidence: History | None = None


def read_semester(db, data, reports_dir, root, histories, ids, *, sources=None):
    """One assessment query for the batch. Never match across students by question alone."""
    work = defaultdict(dict)
    if not reports_dir or not root or not ids:
        return work
    scope = defaultdict(set)
    for uid in ids:
        scope[data.session_id].add(uid)
        for row in histories.get(uid, ()):
            if row.get("score") is not None:
                scope[row["session_id"]].add(uid)
    store = ClassAnalysisStateStore(reports_dir)
    bank = question_bank_db_path(db.db_path)
    rows = defaultdict(list)
    try:
        for row in db.results.get_active_assessment_evidence(
                student_ids=sorted(ids), session_ids=sorted(scope), include_diagnostics=False):
            rows[row["session_id"]].append(row)
    except Exception as error:
        _log.warning("personal step records unavailable (%s)", type(error).__name__)
    for sid, members in scope.items():
        try:
            source = data if sid == data.session_id else (sources or {}).get(sid)
            if source is None:
                source = read_data(db, root, sid, members)
            if source.subject != data.subject:
                continue
            for student in source.students:
                if student.student_id in members:
                    personal = replace(source, students=[student], skipped=[], attendance_by_class={})
                    work[student.student_id][sid] = ExamWork(personal, student, {}, [], {})
            items = {}
            solutions = {q.question_id for q in source.questions if q.question_type in SOLUTION_TYPES}
            evidence = {uid: History(uid) for uid in members}

            def record(student, question, item, steps, raw):
                uid = student.student_id
                if question.question_id not in solutions or uid not in evidence:
                    return
                try:
                    evidence[uid].record(student, question, item, steps, raw)
                except Exception as exc:
                    # 丢弃该生这场不完整的跨场材料，保留本场原有统计及其他学生的诊断。
                    evidence.pop(uid)
                    _log.warning("personal cross-exam record unavailable (%s)", type(exc).__name__)

            paper = collect(db, bank, store, source, members, rows[sid], report_items=items, on_record=record)
            for uid in paper.members:
                work[uid][sid].evidence = evidence.get(uid)
            for (uid, q), item in items.items():
                work[uid][sid].items[q] = item
            for event in paper.events:
                entry = work[event["uid"]][sid]
                entry.events.append(event)
                entry.supporting = paper.supporting
        except Exception as error:
            _log.warning("personal exam comparison unavailable (%s)", type(error).__name__)
    return work


def _note(value):
    text = clean_cause_text(str(value or "").strip())
    if len(text) > 120 or re.search(r"学号|姓名|电话|班级|@\w|\d{10,}|https?://", text):
        return ""
    return text


def _scoring(record, item, events):
    """A carried deduction is shown but never used as an independent failure."""
    diff = round(record.max_score - record.score, 4)
    row = dict(q=record.question_id, n=record.score, m=record.max_score,
               status=student_cell_status(record), steps=[], skills=[], local=[],
               work=[], types=[], causes=[], loss={}, sameStep={})
    if diff <= 0:
        return row
    if row["status"] == "blank" or (record.score == 0 and record.answer_state == "blank"):
        row["status"] = "blank"
        row["loss"] = {"blank": diff}
        return row
    grouped = Counter()
    for index, step in enumerate(item.get("steps", ()), 1):
        awarded = step.get("score_awarded")
        if awarded is None:
            continue
        loss = round(step["max_score"] - awarded, 4)
        if loss <= 0:
            continue
        state = "uncertain" if step.get("process_unconfirmed") else step["state"]
        local = step.get("learning_impact") == "local"
        bucket = "local" if local else "independent"
        if state != "independent":
            bucket = "carried" if state == "carried" else "uncertain"
        grouped[bucket] += loss
        linked = [e for e in events if e["step"] == step["step_id"] and e["state"] == "independent"]
        causes = list(dict.fromkeys(e["kind"] for e in linked if e["kind"] not in ("", BLANK, UNKNOWN)))
        row["steps"].append(dict(index=index, loss=loss, state=state, local=local, causes=causes))
        if state != "independent":
            continue
        checked = {e["skill"]: e["state"] for e in events if e["step"] == step["step_id"] and e["skill"]}
        keys = dict.fromkeys(t["key"] for t, outcome in trace_outcomes(step)
                             if checked.get(t["key"], outcome) == "independent" and t["key"].startswith("sk_"))
        for event in linked:
            if event["skill"]:
                keys[event["skill"]] = None
        for key in keys:
            if key not in row["skills"]:
                row["skills"].append(key)
            if local and key not in row["local"]:
                row["local"].append(key)
        if keys or causes:
            note = next((_note(e["note"]) for e in linked if e.get("note")), "")
            row["work"].append(dict(index=index, keys=list(keys), causes=causes, note=note))
    remainder = round(diff - sum(grouped.values()), 4)
    if remainder < 0:
        # A teacher's final score overrides a stale breakdown.
        return _scoring(record, {}, [])
    if remainder:
        grouped["uncertain"] += remainder
    row["loss"] = {k: round(v, 4) for k, v in grouped.items()}
    row["causes"] = list(dict.fromkeys(e["kind"] for e in events
        if e["state"] == "independent" and e["kind"] not in ("", BLANK, UNKNOWN)))
    return row


def _progress(events, sid, uid, records, order):
    """Require two distinct earlier losses and an uncontested success on this step."""
    gains = []
    for key, items in events.items():
        if uid not in _groups(items, sid)["better"] or any(
                key in r["skills"] for r in records.values() if r["s"] == sid):
            continue
        before, now = {}, {}
        for e in items:
            ref = f'{e["exam"]}:{e["q"]}'
            row = records.get(ref)
            if not row or row["status"] == "blank":
                continue
            done = e["exam"] == sid and e["state"] == "met"
            if not done and (e["exam"] == sid or e["state"] != "independent" or row["n"] >= row["m"]):
                continue
            number = re.fullmatch(r"S(\d+)", str(e["step"]))
            (now if done else before)[ref] = dict(
                ref=ref, index=int(number[1]) if number else None,
                note=_note(e["goal"] if done else e["note"] or e["kind"]),
                teacher=done and e["source"] == "teacher")
        if len(before) >= 2 and now:
            past = sorted(before.values(), key=lambda r: -order[records[r["ref"]]["s"]])
            name = next(e["name"] for e in items if e["exam"] == sid and e["state"] == "met")
            gains.append(dict(name=name, before=past, now=list(now.values())))
    return sorted(gains, key=lambda g: -len(g["before"]))


def summarize(data, student, history, work, portrait, diagnoses):
    from backend.reporting.personal_portrait import _clean_label

    uid, sid = student.student_id, data.session_id
    catalog = {t["knowledge_key"]: _clean_label(t["knowledge_point"])
               for t in data.knowledge_structure.get("catalog", ())
               if t.get("knowledge_point") and is_type_key(t.get("knowledge_key") or "")}
    references = defaultdict(list)
    for key, track in (portrait or {}).get("track", {}).items():
        if key in catalog:
            for cell in track["cells"]:
                for part in cell["qs"]:
                    references[cell["sid"], part["q"]].append(key)
    order = {h["session_id"]: i for i, h in enumerate(history) if h.get("score") is not None}
    order[sid] = len(order)
    records, names = {}, {}
    losses, done, events, parents = (defaultdict(dict) for _ in range(4))
    for exam in order:
        source = work.get(exam)
        if source and (source.student.student_id != uid or source.data.session_id != exam):
            continue
        pupil = student if exam == sid else source.student if source else None
        if not pupil:
            continue
        by_question = defaultdict(list)
        for e in source.events if source else ():
            if e["uid"] != uid or e["exam"] != exam:
                continue
            by_question[e["q"]].append(e)
            key = e["skill"]
            if key:
                names[key] = e["name"]
                events[key][exam, e["q"], e["step"], e["state"]] = e
                if e["state"] == "met":
                    done[key][f'{exam}:{e["q"]}'] = exam
                for parent in source.supporting.get(key, ()):
                    parents[key][parent] = None
        for record in pupil.records:
            if record.max_score <= 0:
                continue
            q = record.question_id
            item = source.items.get(q, {}) if source else (diagnoses or {}).get(q, {})
            row = _scoring(record, item, by_question[q])
            row["s"] = exam
            row["types"] = list(dict.fromkeys(k for k in
                [*references[exam, q], *item.get("type_keys", ())] if k in catalog))
            ref = f"{exam}:{q}"
            records[ref] = row
            for step in item.get("steps", ()):
                for target, _ in trace_outcomes(step):
                    names.setdefault(target["key"], target["name"])
            for key in row["skills"]:
                losses[key][ref] = exam
    skills = {}
    for key, failed in losses.items():
        last = max(order[s] for s in failed.values())
        disputed = {e["exam"] for e in events[key].values() if e["state"] in ("conflict", "method")}
        later = [ref for ref, s in done[key].items() if ref in records and order[s] > last and s not in disputed]
        status = ("improved" if later else "repeat" if len(set(failed.values())) > 1
                  else "multiple" if len(failed) > 1 else "once")
        linked = Counter(c for ref in failed for c in {
            cause for step in records[ref]["work"] if key in step["keys"] for cause in step["causes"]})
        prior = [dict(key=p, name=names[p], lost=len(losses.get(p, {})), met=len(done[p]))
                 for p in parents[key] if p in names and (losses.get(p) or done[p])]
        skills[key] = dict(name=names[key], status=status, later=later[-1] if later else None,
                           met=len(done[key]), mechanisms=linked, parents=prior, missing=[])
        for ref, exam in failed.items():
            if exam == sid:
                records[ref]["sameStep"][key] = [r for r, s in failed.items() if s != sid]
    topics = {}
    for r in records.values():
        for key in r["types"]:
            topics.setdefault(key, dict(name=catalog[key], series=[], state=""))
    for key, t in topics.items():
        by_session = defaultdict(list)
        for r in records.values():
            if key in r["types"]:
                by_session[r["s"]].append(r["n"] >= r["m"])
        series = [[s, "full" if all(flags) else "part"] for s, flags in by_session.items()]
        n = sum(state != "full" for _, state in series)
        t.update(series=series, status="fixed" if n and series[-1][1] == "full" else "repeat" if n >= 2 else "")
    gains = _progress({k: list(v.values()) for k, v in events.items()}, sid, uid, records, order)
    return dict(records=records, topics=topics, skills=skills, gains=gains)
