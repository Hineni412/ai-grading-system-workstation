"""学习肖像只读投影。一次按班汇总，档案和报告共享同一份机会与证据。"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from dataclasses import dataclass, field

from integration.data_generation import file_state
from integration.result_cache import ResultCache, get_or_compute_versioned
from backend.error_causes import BLANK, PORTRAIT_DIMENSIONS, UNKNOWN
from backend.mechanism_analysis import blank, confirmed_steps, objective, spectrum
from backend.scan_grading.solution_answer_guard import part_requires_process
from backend.session_analysis import infer_data_root, parent_question_id, question_bank_db_path, session_analysis_token

_EXAMS = ResultCache(64, max_bytes=64 * 1024 * 1024)
_BY_MECHANISM = {name: dim for dim, names in PORTRAIT_DIMENSIONS.items() for name in names}
_CONCEPT, _READ, _MODEL, _CALC, _REASON, _PROCESS = PORTRAIT_DIMENSIONS


def _features(data, bank):
    result = dict(data.question_assessments)
    if bank and data.rubric:
        projection = bank.project_session(
            grading_session_id=data.session_id, rubric=data.rubric,
            include_assessment=False, include_learning_features=True,
        )
        for item in projection.items:
            result[item.item_ref] = {**item.assessment, "tags": item.tags}
    return result


def _subject_dimensions(item, qtype):
    values = item.get("features", item)
    tags = item.get("tags", ())
    if hasattr(tags, "values"):
        tags = [tag for group in tags.values() for tag in group]
    tags = set(tags)

    def positive(name, threshold=1):
        value = values.get(name)
        return isinstance(value, (int, float)) and value >= threshold

    dims = set()
    if positive("knowledge") or tags.intersection({"概念辨析", "概念理解"}):
        dims.add(_CONCEPT)
    if positive("hidden") or positive("trap") or tags.intersection({"读图", "识图", "几何直观"}):
        dims.add(_READ)
    if (positive("cases") or positive("context") or positive("param_dynamic") or positive("solo", 3)
            or tags.intersection({"模型观念", "抽象能力", "应用意识"})):
        dims.add(_MODEL)
    if positive("computation") or "运算能力" in tags:
        dims.add(_CALC)
    if positive("reasoning") or "推理能力" in tags:
        dims.add(_REASON)
    if not dims and not values:
        if qtype in {"calculation", "计算题"}:
            dims.add(_CALC)
        elif qtype in {"proof", "证明题"}:
            dims.add(_REASON)
    return dims


@dataclass
class Counts:
    opportunities: Counter = field(default_factory=Counter)
    attained: Counter = field(default_factory=Counter)
    errors: Counter = field(default_factory=Counter)
    score: float = 0
    maximum: float = 0

    def add(self, other):
        self.opportunities.update(other.opportunities)
        self.attained.update(other.attained)
        self.errors.update(other.errors)
        self.score += other.score
        self.maximum += other.maximum

    def observe(self, dimensions, fraction):
        for dim in dimensions:
            self.opportunities[dim] += 1
            self.attained[dim] += fraction

    def rate(self):
        return round(100 * self.score / self.maximum, 1) if self.maximum else None

    def attainment_rate(self, dim):
        n = self.opportunities[dim]
        return round(100 * self.attained[dim] / n, 1) if n else None


@dataclass
class Exam:
    session_id: int
    session_name: str
    own: Counts
    peers: Counts
    unlabeled: bool
    rows: list[dict]
    class_counts: Counter
    related: list[dict]
    # 名单页按同班、同场、同一评分项比较。只保留本人的结果，参照学生不进入接口。
    classroom: str = ""
    level: float | None = None
    outcomes: dict = field(default_factory=dict)


def _annotated(record, rows, history):
    if any("mechanism" in step for step in record.failed_steps + record.scoring_steps):
        return True
    if any(row["mechanism"] in _BY_MECHANISM for row in rows):
        return True
    # 历史补标也可能明确得出“原因未明”。只认可仍匹配当前作答的记录。
    if not history or not rows or record.teacher_score_changed:
        return False
    saved = (history.get(record.question_id) or {}).get("records") or ()
    fields = ("student_id", "part_id", "step_id", "manifestation", "student_evidence", "mechanism")
    return any(all(item.get(k) == row.get(k) for k in fields) for item in saved for row in rows)


def _solution(counts, record, rows, dims, process):
    """每个评分项至多观察一次。只有整项达成才有证据证明所有考查维均达成。"""
    if record.lost:
        errors = [_BY_MECHANISM[r["mechanism"]] for r in rows if r["mechanism"] in _BY_MECHANISM]
        counts.errors.update(errors)
        failed = set(errors)
        if not process:
            failed.discard(_PROCESS)
        counts.observe(failed, 0)
        return failed, 0
    elif not any(s.get("carried_error_from") or s.get("achievement") == "uncertain"
                 for s in record.scoring_steps):
        counts.observe(dims, 1)
        if process:
            counts.observe((_PROCESS,), 1)
        return dims | {_PROCESS} if process else dims, 1
    return (), 0


def project_exam(db, data, index, student_ids, session_id, session_name, *, history=None, features=None):
    """按评分项聚合本班与个人。先为整场判定补标状态，旧场仍保留选填和空白。"""
    if features is None:
        features = data.question_assessments
    types = {q.question_id: q.question_type for q in data.questions}
    items = {}
    selected = {s.student_id: s.class_name for s in data.students if s.student_id in student_ids}
    classrooms = set(selected.values())
    totals = defaultdict(Counts)
    objective_totals = defaultdict(Counts)
    occurrences = defaultdict(Counter)
    results = {}
    levels = {}
    process_counts = {}
    labeled = has_solution = False
    for student in data.students:
        uid, group = student.student_id, student.class_name
        own = Counts()
        solutions = Counts()
        answers, written = {}, {}
        maximum = getattr(data, "full_score", 0)
        grade = getattr(student, "student_score", None)
        levels[uid] = (grade / maximum if maximum and grade is not None else None)
        evidence, objective_ids, related = [], [], []
        for record in student.records:
            qid = record.question_id
            if record.max_score <= 0 or record.answer_state == "uncertain":
                continue
            if qid not in items:
                qtype = types.get(qid)
                item = features.get(qid) or features.get(parent_question_id(qid)) or {}
                items[qid] = (objective(qtype), _subject_dimensions(item, qtype),
                              part_requires_process(data.rubric, qid))
            is_objective, dims, process = items[qid]
            if types.get(qid) in {"judgement", "true_false", "direct_answer"}:
                continue
            rows = index.get(qid, {}).get(uid, ())
            if rows:
                rows = confirmed_steps(record, rows)
            is_blank = record.lost and blank(record)
            if is_objective:
                rows = [r for r in rows if r["mechanism"] == BLANK]
                objective_ids.append(qid)
                for target in (own, objective_totals[group, qid]):
                    target.score += record.score
                    target.maximum += record.max_score
            if is_objective or is_blank:
                value = 0 if is_blank else record.score / record.max_score
                own.observe(dims, value)
                if not is_blank:
                    for dim in dims:
                        answers[qid, dim] = value
                if record.lost and dims:
                    related.append({"question_id": qid, "kind": "blank" if is_blank else "objective",
                                    "score": record.score, "max_score": record.max_score,
                                    "dimensions": sorted(dims)})
            else:
                has_solution = True
                labeled = labeled or _annotated(record, rows, history)
                if group in classrooms:
                    observed, value = _solution(solutions, record, rows, dims, process)
                    for dim in observed:
                        written[qid, dim] = value
            if rows:
                evidence.extend(rows)
                occurrences[group].update({(qid, row["mechanism"]) for row in rows})
        if group in classrooms:
            process_counts[uid] = (group, own, solutions)
            if uid in selected:
                results[uid] = own, evidence, objective_ids, related, answers, written

    unlabeled = has_solution and not labeled
    for group, own, solutions in process_counts.values():
        if not unlabeled:
            own.add(solutions)
        totals[group].add(own)
    exams = {}
    for uid, (own, evidence, objective_ids, related, answers, written) in results.items():
        group = selected[uid]
        total = totals[group]
        peers = Counts(total.opportunities, total.attained, total.errors)
        for qid in objective_ids:
            item = objective_totals[group, qid]
            peers.score += item.score
            peers.maximum += item.maximum
        if not unlabeled:
            answers.update(written)
        exams[uid] = Exam(session_id, session_name, own, peers, unlabeled, evidence, occurrences[group],
                          related, group, levels[uid], answers)
    return exams


def _summary(dimensions, states, total, counts, related):
    if not total:
        return "所选考试暂无有效成绩。", 0
    available = [i for i, d in enumerate(dimensions) if d["sufficient"]]
    if not available:
        focus = max(range(6), key=lambda i: dimensions[i]["error_count"])
        text = "各维度均不足 3 个评分项，暂未充分考查"
        if len(states["unlabeled_sessions"]) == total:
            text = "解答题均未补标，选填与未作答的考查样本也不足"
        return text + "。", focus
    # 达成率相同时优先看相对本班落后更多的一维。
    focus = min(available, key=lambda i: (dimensions[i]["score"], dimensions[i]["delta"] or 0))
    d = dimensions[focus]
    if d["score"] == 100:
        text = "已充分考查的维度均达到 100%"
    else:
        text = f'{d["dimension"]}达成率最低，为 {d["score"]:g}%'
        gap = d["delta"]
        if gap is not None:
            text += (f'，比本班{"高" if gap > 0 else "低"} {abs(gap):g} 个百分点' if gap else "，与本班持平")
        top = max(d["mechanisms"], key=counts.__getitem__)
        if counts[top]:
            text += f'，其中“{top}”{counts[top]} 次'
        else:
            losses = Counter(r["kind"] for r in related if d["dimension"] in r["dimensions"])
            if losses:
                text += "，其中" + "、".join(
                    f"{label} {losses[kind]} 题" for kind, label in (("objective", "选填失分"), ("blank", "未作答"))
                    if losses[kind]
                )
    if states["unlabeled_sessions"]:
        text += f'，有 {len(states["unlabeled_sessions"])} 场未计已作答解答题'
    return text + "。", focus


def profile(student_id, exams, *, previous=()):
    own, peers = Counts(), Counts()
    rows, missing, related = [], [], []
    timelines = {}
    seen = {r["mechanism"] for exam in previous for r in exam.rows}
    for exam in exams:
        session = {"session_id": exam.session_id, "session_name": exam.session_name}
        if exam.unlabeled:
            missing.append(session)
        own.add(exam.own)
        peers.add(exam.peers)
        related.extend({**session, **r} for r in exam.related)
        events = {}
        for row in exam.rows:
            name, qid = row["mechanism"], row["question_id"]
            if (name, qid) not in events:
                event = {**session, "question_id": qid, "previous": name in seen,
                         "class_count": exam.class_counts[qid, name], "details": []}
                events[name, qid] = event
                timelines.setdefault(name, []).append(event)
            events[name, qid]["details"].append({"step_id": row["step_id"], "text": row["manifestation"]})
        seen.update(timelines)
        rows.extend(exam.rows)

    counts = Counter(r["mechanism"] for r in rows)
    states = {"blank_count": counts[BLANK], "unknown_count": counts[UNKNOWN], "unlabeled_sessions": missing}
    total = sum(own.errors.values())
    dimensions = [{
        "dimension": dim, "mechanisms": list(names), "score": own.attainment_rate(dim),
        "opportunity_count": own.opportunities[dim], "error_count": own.errors[dim],
        "error_share": round(100 * own.errors[dim] / total, 1) if total else 0,
        "sufficient": own.opportunities[dim] >= 3, "class_score": peers.attainment_rate(dim),
        "class_sufficient": peers.opportunities[dim] >= 3,
    } for dim, names in PORTRAIT_DIMENSIONS.items()]
    scores = []
    for d in dimensions:
        if d["sufficient"]:
            scores.append(d["score"])
        if d["class_sufficient"]:
            scores.append(d["class_score"])
        d["delta"] = round(d["score"] - d["class_score"], 1) if d["sufficient"] and d["class_sufficient"] else None
    low = min(scores, default=0)
    summary, focus = _summary(dimensions, states, len(exams), counts, related)
    result = {
        "student_id": student_id, "session_count": len(exams), "spectrum": spectrum(rows),
        "timelines": [{"mechanism": key, "events": values} for key, values in timelines.items()],
        "dimensions": dimensions, "honest_states": states, "related_losses": related,
        "summary": summary, "focus_index": focus, "scale_start": 50 if low >= 60 else 20 if low >= 30 else 0,
    }
    if own.maximum:
        result["objective_summary"] = {"score_rate": own.rate(), "class_score_rate": peers.rate()}
    return result


class ExamReader:
    """按场复用所有班级的汇总。一次读取范围只在未命中时打开题库。"""

    def __init__(self, db, reports_dir, data_root):
        from backend.class_analysis import ClassAnalysisStateStore

        self.db = db
        self.root = data_root or infer_data_root(db.db_path)
        self.store = ClassAnalysisStateStore(reports_dir) if reports_dir is not None else None
        self.path = question_bank_db_path(db.db_path)
        self.stack = ExitStack()
        self.bank = None

    def _bank(self):
        if self.path is not None and self.bank is None:
            from integration.question_tag_projection_service import QuestionTagProjectionService

            conn = self.stack.enter_context(closing(sqlite3.connect(
                self.path.resolve().as_uri() + "?mode=ro", uri=True, isolation_level=None,
            )))
            conn.row_factory = sqlite3.Row
            self.bank = QuestionTagProjectionService(self.path, external_connection=conn)
        return self.bank

    def features(self, data):
        try:
            return _features(data, self._bank())
        except (OSError, sqlite3.Error):
            # 题库临时不可读，仍可显示已知机制和成绩，不缓存本次缺失的特征。
            return None

    def read(self, sid, name, *, with_data=False):
        from backend.class_analysis import _index_saved_error_records
        from backend.session_analysis import assemble_session_analysis

        path = self.store._path(sid) if self.store else None
        key = (str(self.db.db_path), sid, name, str(path), str(self.root), str(self.path))
        cacheable = True

        def version():
            if not cacheable:
                return None
            token = session_analysis_token(self.db, sid, self.root, self.path)
            return (token, file_state(path) if path else None) if token is not None else None

        def assemble():
            return assemble_session_analysis(self.db, sid, data_root=self.root, page_only=True,
                                             include_answer_evidence=True)

        data = None

        def compute():
            nonlocal data, cacheable
            data = assemble()
            state = (self.store.load(sid) if self.store else None) or {}
            index = _index_saved_error_records(state, data)
            students = {s.student_id for s in data.students}
            features = self.features(data)
            cacheable = features is not None and not state.get("read_error")
            exams = project_exam(self.db, data, index, students, sid, name,
                                 history=state.get("mechanism_history"), features=features)
            return exams, index

        exams, index = get_or_compute_versioned(_EXAMS, key, version, compute)
        if with_data and data is None:
            data = assemble()
        return exams, index, data


def report_exam(db, reports_dir, sid, data_root):
    reader = ExamReader(db, reports_dir, data_root)
    with reader.stack:
        name = (db.sessions.get_grading_session(sid) or {}).get("session_name") or ""
        return reader.read(sid, name, with_data=True)


def load_exams(db, reports_dir, sessions, student_ids, *, data_root):
    results = defaultdict(list)
    reader = ExamReader(db, reports_dir, data_root)
    with reader.stack:
        for sid, name in sessions.items():
            exams, _, _ = reader.read(sid, name)
            for uid in student_ids:
                if uid in exams:
                    results[uid].append(exams[uid])
    return results
