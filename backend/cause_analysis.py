"""Read models for the two lenses in the results centre."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
import hashlib
import sqlite3
from pathlib import Path

from backend.action_repeats import confirmed_mechanism, describe_action as describe, foundations, repeat_key, series
from backend.cause_evidence import DONE, LOST, Paper, collect
from backend.cause_scope import Scope, candidates, current_scope, read_data
from backend.class_analysis import ClassAnalysisStateStore
from backend.session_analysis import (infer_data_root, natural_question_order, question_bank_db_path,
                                      session_analysis_token)
from backend.step_diagnosis import session_step_diagnosis_token
from integration.data_generation import file_state
from integration.result_cache import ResultCache, get_or_compute_versioned

_CACHE = ResultCache(12, max_bytes=48 * 1024 * 1024)
_OLD = ResultCache(12, max_bytes=24 * 1024 * 1024)
_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, sqlite3.Error, RuntimeError)


def _digest(value):
    return hashlib.sha256(repr(value).encode()).hexdigest()[:24]


def _case_key(e):
    action = e.get("cause_key") or e["skill"]
    if action and confirmed_mechanism(e["kind"]):
        return _digest((action, e["kind"]))
    return _digest((e["q"], e["step"], action, e["kind"], e["title"] or e["note"]))


def _case_title(row):
    if row["skill"] and confirmed_mechanism(row["kind"]):
        return (row.get("cause_name") or row["name"]) + " · " + row["kind"]
    return (row["pattern"] or row["title"] or row["note"] or row["goal"]
            or row["kind"] or "仅确认本步失分")


def _comparison(papers):
    """Personal counts in the two independent dimensions, for directly linked cases only."""
    questions = defaultdict(set)
    previous = defaultdict(set)
    comparable = set()
    for paper in papers:
        for axis in ("skill", "kind"):
            for row in _events(paper, axis):
                if row[axis] and row["state"] in (LOST, DONE):
                    ref = (row["uid"], axis, row[axis])
                    if paper is not papers[0]:
                        comparable.add(ref if axis == "skill" else (row["uid"], axis, ""))
                    if row["state"] != LOST:
                        continue
                    if paper is papers[0]:
                        questions[ref].add(row["q"])
                    else:
                        previous[ref].add(paper.id)
    return {ref: [len(qs), len(previous[ref]) if (ref if ref[1] == "skill"
                  else (ref[0], "kind", "")) in comparable else None] for ref, qs in questions.items()}


def _status(paper, uid, events, skill):
    if uid not in paper.members:
        return "absent"
    states = {e["state"] for e in events}
    for state in (LOST, "conflict", "method", DONE, "uncertain", "carried", "blank", "unknown"):
        if state in states:
            if state == "unknown" and any(e["ink"] for e in events):
                return "unverified"
            return state
    if uid not in paper.with_steps and (skill or not any(e["kind"] and e["uid"] == uid for e in paper.events)):
        return "import_only" if paper.score_import else "no_steps"
    return "unseen"


def _groups(events, current):
    past, done, conflicts = set(), set(), set()
    items = defaultdict(set)
    for e in events:
        uid = e["uid"]
        if e["exam"] != current:
            if e["state"] == LOST:
                past.add(uid)
        elif e["state"] == LOST:
            items[uid].add(e["q"])
        elif e["state"] == DONE:
            done.add(uid)
        elif e["state"] in ("conflict", "method"):
            conflicts.add(uid)
    lost = set(items)
    repeated = {uid for uid, qs in items.items() if len(qs) > 1}
    return dict(all=lost, repeat=repeated, again=past & lost, both=past & repeated,
                better=(past & done) - lost - conflicts, pending=(past & conflicts) - lost,
                absent=past - done - lost - conflicts, history=lost | past,
                observed=(done - conflicts) | lost, completed=done - lost - conflicts)


def _events(paper, axis):
    """成绩中心只读投影。保留操作本身，并在有直接证据的评分目标下展示失分。"""
    if axis == "kind":
        yield from paper.answer_states
    for event in paper.events:
        yield event
        target = event.get("performance")
        if axis == "skill" and target and event["skill"] and event["state"] == LOST:
            yield {**event, "skill": target, "name": event["performance_name"],
                   "cause_key": event["skill"], "cause_name": event["name"]}


@dataclass
class Analysis:
    scope: Scope
    papers: list[Paper]
    revision: str

    @property
    def current(self):
        return self.papers[0]

    def index(self, axis):
        grouped = defaultdict(list)
        for paper in self.papers:
            for e in _events(paper, axis):
                if e[axis] and (axis == "skill" or e["state"] == LOST):
                    grouped[e[axis]].append(e)
        return grouped

    def rows(self, axis):
        rows = []
        # A mechanism has no "met" event. Its baseline requires a known
        # mechanism for that student, not necessarily the same mistake.
        known = [(p.id, {e["uid"] for e in _events(p, axis) if e["kind"]})
                 for p in self.papers[1:]] if axis == "kind" else []
        for key, events in self.index(axis).items():
            sets = _groups(events, self.current.id)
            if not sets["all"] and not (axis == "skill" and sets["history"]):
                continue
            cells = defaultdict(set)
            subtitles = Counter()
            terms = set()
            for e in events:
                if e["exam"] != self.current.id or e["state"] != LOST:
                    continue
                cells[e["q"]].add(e["uid"])
                terms.update([e["goal"], e["name"], e["kind"], e["pattern"], e["title"]])
                label = (e["kind"] or e["pattern"] or e["title"]) if axis == "skill" else e["name"]
                if label:
                    subtitles[label] += 1
            names = [name for name, _ in subtitles.most_common(2)]
            if axis == "skill":
                comparable = len({e["exam"] for e in events if e["exam"] != self.current.id
                                  and e["state"] in (LOST, DONE) and e["uid"] in sets["observed"]})
            else:
                comparable = sum(bool(ids & sets["all"]) for _, ids in known)
            rows.append(dict(key=key, name=events[0]["name"] if axis == "skill" else key,
                             comparable=comparable,
                             volume=describe(key)[1] if axis == "skill" else 0,
                             subtitle="、".join(names), terms=sorted(terms - {""}),
                             cells={q: len(cells[q]) for q in natural_question_order(list(cells))},
                             counts={k: len(v) for k, v in sets.items()}))
        return sorted(rows, key=lambda r: (-r["counts"]["all"], -r["counts"]["again"],
                                           -r["counts"]["repeat"], -r["counts"]["better"], r["key"]))

    def summary(self):
        return dict(revision=self.revision, current_revision=_digest((self.scope.members, self.current)),
                    classes=self.scope.classes, total=len(self.scope.members),
                    skipped=self.scope.skipped, exams=[e.info() for e in self.scope.exams],
                    known=len({r["uid"] for r in self.current.events if r["kind"]}),
                    warnings=self.scope.warnings, missing=len(self.current.missing),
                    methods=len(self.current.methods),
                    coverage=[dict(p.coverage) for p in self.papers],
                    skill=self.rows("skill"), kind=self.rows("kind"))

    def selection(self, axis, key):
        if axis not in ("skill", "kind"):
            raise LookupError
        events = self.index(axis).get(key)
        if not events:
            raise LookupError
        sets = _groups(events, self.current.id)
        if not sets["history"] or (axis == "kind" and not sets["all"]):
            raise LookupError
        return events, sets

    def detail(self, axis, key):
        missing = self.current.methods if axis == "methods" else self.current.missing if axis == "missing" else []
        if axis in ("missing", "methods"):
            events, sets = [], {"all": {m["uid"] for m in missing}}
            ids = sets["all"]
        else:
            events, sets = self.selection(axis, key)
            ids = sets["history"] | sets["observed"]
        facts = []
        counts = _comparison(self.papers) if events else {}
        original = defaultdict(list)
        for paper in self.papers:
            for event in paper.events:
                if event["uid"] in ids and event["skill"]:
                    original[event["uid"]].append(event)
        totals = {uid: series(rows) for uid, rows in original.items()}
        for e in events:
            if e["uid"] not in ids:
                continue
            fact = dict(e)
            if e["state"] == LOST and e["skill"]:
                action = e.get("cause_key", e["skill"])
                fact["cause_key"] = action
                fact["cause_name"] = e.get("cause_name") or e["name"]
                count = totals.get(e["uid"], {}).get(repeat_key(action, e["kind"], e.get("action_confirmed")))
                fact["repeated"] = bool(count and count["exams"] > 1 and e["exam"] == self.current.id
                                        and count["items"].get((e["exam"], e["q"])) == confirmed_mechanism(e["kind"]))
            if e["state"] == LOST and e["exam"] == self.current.id and e["kind"]:
                fact.update(case_id=_case_key(e), label=_case_title(e))
                if e["skill"]:
                    fact["comparison"] = [*counts[e["uid"], "skill", e["skill"]],
                                          *counts[e["uid"], "kind", e["kind"]]]
            facts.append(fact)
        bases = self.bases(key, sets["all"]) if axis == "skill" else []
        current = defaultdict(list)
        for event in events:
            if event["exam"] == self.current.id:
                current[event["uid"]].append(event)
        return dict(revision=self.revision, events=facts, bases=bases,
                    reasons={uid: _status(self.current, uid, current[uid], True)
                             for uid in sets.get("absent", set()) | sets.get("pending", set())}
                    if axis == "skill" else {},
                    members=[self.scope.members[uid] for uid in sorted(ids)],
                    groups={k: sorted(v) for k, v in sets.items()},
                    missing=missing)

    def bases(self, root, members):
        verified = defaultdict(set)
        names = {}
        for event in self.current.events:
            if (event.get("performance") == root and event["state"] == LOST
                    and event["uid"] in members and event["skill"] != root):
                key = event["skill"]
                verified[key].add(event["uid"])
                names[key] = event["name"]
        return [dict(key=key, name=names[key], path=[root], volume=describe(key)[1],
                     ids=sorted(ids), observed=len(ids))
                for key, ids in sorted(verified.items(), key=lambda pair: (-len(pair[1]), pair[0]))]


def _sources(db, root, store, bank, exams):
    keys = []
    for e in exams:
        token = session_analysis_token(db, e.id, root, bank)
        steps = session_step_diagnosis_token(db, e.id, bank)
        if token is None or steps is None:
            return None
        keys.append((e, token, steps, file_state(store._path(e.id))))
    return _digest(keys)


def _cached(cache, key, token, compute, papers):
    result = get_or_compute_versioned(cache, key, token, compute)
    # The actual archives and scan paths used by old papers are known only
    # after matching the original grading batches and their student assignments.
    if any(file_state(path) != stamp for paper in papers(result) for path, stamp in paper.files.items()):
        cache.clear()
        return get_or_compute_versioned(cache, key, token, compute)
    return result


def _papers(db, root, bank, store, scope, exams, data, ids, limit=None, current=True):
    inputs = []
    if current:
        inputs.append((scope.current, data))
    for exam in exams:
        try:
            previous = read_data(db, root, exam.id, ids)
        except _READ_ERRORS:
            scope.warnings.append(f"{exam.name} 无法读取，未纳入对比。")
            continue
        if previous.subject != data.subject or not any(s.student_id in ids for s in previous.students):
            continue
        inputs.append((exam, previous))
        if limit and len(inputs) == limit + int(current):
            break
    batches = defaultdict(list)
    if ids and inputs:
        try:
            for row in db.results.get_active_assessment_evidence(
                    student_ids=sorted(ids), session_ids=[exam.id for exam, _ in inputs], include_diagnostics=False):
                batches[row["session_id"]].append(row)
        except _READ_ERRORS:
            # A damaged old exam cannot hide the current paper.
            batches.clear()
            for exam, _ in inputs:
                try:
                    batches[exam.id] = db.results.get_active_assessment_evidence(
                        student_ids=sorted(ids), session_ids=[exam.id], include_diagnostics=False)
                except _READ_ERRORS:
                    scope.warnings.append(f"{exam.name} 逐步记录读取不完整。")
    papers, selected = [], []
    for exam, source in inputs:
        try:
            paper = collect(db, bank, store, source, ids, batches[exam.id], root=root)
        except _READ_ERRORS:
            paper = collect(db, None, store, source, ids, batches[exam.id], root=root)
            scope.warnings.append(f"{exam.name} 无法核对历史步骤，已保留机制。")
        scope.warnings.extend(f"{exam.name} · {w}" for w in paper.warnings)
        selected.append(exam)
        papers.append(paper)
    return selected, papers


def load_analysis(db, sid, reports_dir, class_name, limit):
    root = infer_data_root(Path(db.db_path))
    store = ClassAnalysisStateStore(Path(reports_dir))
    bank = question_bank_db_path(Path(db.db_path))
    scope, data = current_scope(db, root, sid, class_name)
    exams = candidates(scope.current, db.sessions.list_grading_sessions()) if scope.members else []
    ids = set(scope.members)
    key = (str(db.db_path), str(store.state_dir), sid, class_name, limit, tuple(sorted(ids)))

    def compute():
        local = Scope(scope.current, scope.classes, scope.members, scope.skipped, warnings=list(scope.warnings))
        selected, papers = _papers(db, root, bank, store, local, exams, data, ids, limit)
        local.exams = selected
        if len(selected) == limit + 1 and sum(e.time == selected[-1].time for e in exams) > 1:
            local.warnings.append("对比范围边界有同一时间的考试，请核对入选场次。")
        return Analysis(local, papers, _digest((local, papers)))

    return _cached(_CACHE, key, lambda: _sources(
        db, root, store, bank, [scope.current, *exams]), compute, lambda result: result.papers)

def _previous_books(db, reports_dir, analysis, members):
    """Restrict every lookup to the intersection established on the current paper."""
    scope = analysis.scope
    ids = set(scope.members) & members
    if not ids:
        return [], [], []
    exams = candidates(scope.current, db.sessions.list_grading_sessions(), earlier_volumes=True)
    if not exams:
        return [], [], []
    root = infer_data_root(Path(db.db_path))
    store = ClassAnalysisStateStore(Path(reports_dir))
    bank = question_bank_db_path(Path(db.db_path))
    key = (analysis.revision, tuple(sorted(ids)), str(db.db_path))

    def compute():
        local = Scope(scope.current, [], {}, 0)
        data = read_data(db, root, scope.current.id)
        selected, papers = _papers(db, root, bank, store, local, exams, data, ids, current=False)
        return selected, papers, local.warnings

    return _cached(_OLD, key, lambda: _sources(db, root, store, bank, exams), compute, lambda result: result[1])


def _selected_members(analysis, axis, key, base):
    _, sets = analysis.selection(axis, key)
    if not base:
        return sets["history"] | sets["observed"]
    if axis == "skill":
        for node in analysis.bases(key, sets["all"]):
            if node["key"] == base:
                return set(node["ids"])
    raise LookupError


def prior_members(db, reports_dir, analysis, key, base):
    ids = _selected_members(analysis, "skill", key, base)
    exams, papers, warnings = _previous_books(db, reports_dir, analysis, ids)
    by_book = defaultdict(set)
    for exam, paper in zip(exams, papers, strict=True):
        for row in paper.events:
            if row["state"] == LOST and row["skill"] == base and row["uid"] in ids:
                by_book[exam.info()["order"]].add(row["uid"])
    dated = set().union(*by_book.values())
    return dict(revision=analysis.revision, ids=sorted(dated & ids), warnings=warnings,
                books={order: sorted(members) for order, members in sorted(by_book.items())},
                exams=len(exams), history_revision=_digest((exams, papers)))


def history(db, reports_dir, analysis, axis, key, base, uid, older, related=""):
    if uid not in _selected_members(analysis, axis, key, base):
        raise LookupError
    # A student can change lenses only through a directly observed link on
    # this very row. A graph edge or another student's link is insufficient.
    other = "kind" if axis == "skill" else "skill"
    links = {}
    for paper in analysis.papers:
        for event in _events(paper, axis):
            if (event["uid"] == uid and event[axis] == (base or key)
                    and event[other] and event["state"] == LOST):
                links.setdefault(event[other], event["name"] if other == "skill" else event["kind"])
    if related and related not in links:
        raise LookupError
    dimension, subject = (other, related) if related else (axis, base or key)
    extras, papers, warnings = _previous_books(db, reports_dir, analysis, {uid}) if older else ([], [], [])
    slots = []
    for exam, paper in zip([*analysis.scope.exams, *extras], [*analysis.papers, *papers], strict=True):
        events = [e for e in _events(paper, dimension) if e["uid"] == uid and e[dimension] == subject]
        status = _status(paper, uid, events, dimension == "skill")
        slots.append({**exam.info(), "events": events, "status": status, "older": exam in extras})
    cases, candidates = foundations([*analysis.papers, *papers], uid, dimension, subject)
    return dict(revision=analysis.revision, warnings=warnings, slots=slots, related=links,
                patterns=cases, candidates=candidates,
                content_volume=describe(subject)[1] if dimension == "skill" else 0,
                history_revision=_digest((slots, cases, candidates)))
