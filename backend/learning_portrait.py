"""学习肖像只读投影。按场次、班级和评分项计算同水平对照，档案、训练和报告共用。"""

from __future__ import annotations

import logging
import math
import sqlite3
from collections import Counter, defaultdict
from contextlib import ExitStack, closing
from dataclasses import dataclass, replace
from statistics import fmean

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
class ObjectiveScore:
    """选填得分率是完整作答参照，包含未作答，不参与六维判断。"""
    score: float = 0
    maximum: float = 0

    def add(self, other):
        self.score += other.score
        self.maximum += other.maximum

    def rate(self):
        return round(100 * self.score / self.maximum, 1) if self.maximum else None


@dataclass
class Exam:
    session_id: int
    session_name: str
    objective: ObjectiveScore
    class_objective: ObjectiveScore
    unlabeled: bool
    rows: list[dict]
    class_counts: Counter
    related: list[dict]
    matches: dict[str, list[tuple[float, float, float]]]


_LEVEL_WINDOW = .12
_MIN_PEERS = 5
_MIN_ITEMS = 8
_GAP = 6


def _class_matches(responses, selected):
    """同班同题先对照再筛选输出，单人导出也用全班样本。只留下本人结果、同伴均值和权重。"""
    subjects = defaultdict(set)
    for _, outcomes in responses.values():
        for qid, dim in outcomes:
            if dim != _PROCESS:
                subjects[qid].add(dim)
    for uid in selected:
        level, own = responses[uid]
        if level is None:
            continue
        nearby = [items for other, (score, items) in responses.items()
                  if other != uid and score is not None and abs(score - level) <= _LEVEL_WINDOW + 1e-9]
        if len(nearby) < _MIN_PEERS:
            continue
        matched = defaultdict(list)
        for item, value in own.items():
            peers = [items[item] for items in nearby if item in items]
            if len(peers) >= _MIN_PEERS:
                qid, dim = item
                weight = 1 if dim == _PROCESS else 1 / len(subjects[qid])
                matched[dim].append((value, fmean(peers), weight))
        yield uid, dict(matched)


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


def _solution(record, rows, dims, process):
    """失分只定位到有独立失误证据的维度，满分且无连带或待确认步骤才计达成。"""
    if record.lost:
        failed = {_BY_MECHANISM[r["mechanism"]] for r in rows if r["mechanism"] in _BY_MECHANISM}
        if not process:
            failed.discard(_PROCESS)
        return failed, 0
    if any(s.get("carried_error_from") or s.get("achievement") == "uncertain" for s in record.scoring_steps):
        return (), 0
    return dims | {_PROCESS} if process else dims, 1


def project_exam(db, data, index, student_ids, session_id, session_name, *, history=None, features=None):
    """补标状态看整场，选填得分率与六维对照分别按同班同题计算。"""
    if features is None:
        features = data.question_assessments
    types = {q.question_id: q.question_type for q in data.questions}
    items = {}
    selected = {s.student_id: s.class_name for s in data.students if s.student_id in student_ids}
    classrooms = set(selected.values())
    objective_totals = defaultdict(ObjectiveScore)
    occurrences = defaultdict(Counter)
    results = {}
    responses = defaultdict(dict)
    solutions = {}
    labeled = has_solution = False
    for student in data.students:
        uid, group = student.student_id, student.class_name
        own = ObjectiveScore()
        answers, written = {}, {}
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
                if not is_blank:
                    for dim in dims:
                        answers[qid, dim] = record.score / record.max_score
                if record.lost and dims:
                    related.append({"question_id": qid, "kind": "blank" if is_blank else "objective",
                                    "score": record.score, "max_score": record.max_score,
                                    "dimensions": sorted(dims)})
            else:
                has_solution = True
                labeled = labeled or _annotated(record, rows, history)
                if group in classrooms:
                    observed, value = _solution(record, rows, dims, process)
                    for dim in observed:
                        written[qid, dim] = value
            if rows:
                evidence.extend(rows)
                occurrences[group].update({(qid, row["mechanism"]) for row in rows})
        if group in classrooms:
            level = student.student_score / data.full_score if data.full_score and student.student_score is not None else None
            responses[group][uid] = level, answers
            solutions[uid] = written
            if uid in selected:
                results[uid] = own, evidence, objective_ids, related

    unlabeled = has_solution and not labeled
    matches = {}
    for group, students in responses.items():
        if not group:
            continue
        if not unlabeled:
            for uid, (_, answers) in students.items():
                answers.update(solutions[uid])
        matches.update(_class_matches(students, students.keys() & selected.keys()))
    exams = {}
    for uid, (own, evidence, objective_ids, related) in results.items():
        group = selected[uid]
        peers = ObjectiveScore()
        for qid in objective_ids:
            peers.add(objective_totals[group, qid])
        exams[uid] = Exam(session_id, session_name, own, peers, unlabeled, evidence, occurrences[group],
                          related, matches.get(uid, {}))
    return exams


def _comparison(exams, dim):
    groups = [exam.matches[dim] for exam in exams if exam.matches.get(dim)]
    pairs = [pair for group in groups for pair in group]
    count = len(pairs)
    weight = sum(w for _, _, w in pairs)
    own = round(100 * sum(v*w for v, _, w in pairs) / weight, 1) if pairs else None
    expected = round(100 * sum(p*w for _, p, w in pairs) / weight, 1) if pairs else None
    gap = round(own - expected, 1) if count >= 3 else None
    # 每场至少两项才参与方向核对，单场不作长期判断。
    changes = [sum((v-p)*w for v, p, w in group) for group in groups if len(group) >= 2]
    status = "limited"
    if count >= _MIN_ITEMS and len(changes) >= 2:
        status = "mixed"
        same = sum(x * gap > 1e-9 for x in changes)
        if abs(gap) >= _GAP and same * 3 >= len(changes) * 2:
            status = "strong" if gap > 0 else "weak"
    return {"count": count, "exams": len(groups), "own": own, "expected": expected,
            "gap": gap, "status": status}


def _summary(dimensions, session_count):
    if not session_count:
        return "所选考试暂无有效成绩。"
    remarks = []
    for state, label in (("weak", "相对薄弱"), ("strong", "相对较好")):
        names = [d["dimension"] for d in dimensions if d["comparison"]["status"] == state]
        if names:
            remarks.append("、".join(names) + label)
    return "，".join(remarks) or (
        "单场仅看本场差值，暂不判断长期强弱。" if session_count == 1 else
        "暂无持续明显的强弱差异。" if any(d["comparison"]["status"] == "mixed" for d in dimensions)
        else "可对照的评分项或场次不足，暂不判断强弱。")


def profile(student_id, exams, *, previous=()):
    own, peers = ObjectiveScore(), ObjectiveScore()
    rows, missing, related = [], [], []
    timelines = {}
    seen = {r["mechanism"] for exam in previous for r in exam.rows}
    for exam in exams:
        session = {"session_id": exam.session_id, "session_name": exam.session_name}
        if exam.unlabeled:
            missing.append(session)
        own.add(exam.objective)
        peers.add(exam.class_objective)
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
    errors = Counter(_BY_MECHANISM[row["mechanism"]] for row in rows if row["mechanism"] in _BY_MECHANISM)
    total = sum(errors.values())
    dimensions = [{
        "dimension": dim, "mechanisms": list(names), "comparison": _comparison(exams, dim),
        "error_count": errors[dim], "error_share": round(100 * errors[dim] / total, 1) if total else 0,
    } for dim, names in PORTRAIT_DIMENSIONS.items()]

    def priority(i):
        match = dimensions[i]["comparison"]
        rank = {"weak": 0, "strong": 1, "mixed": 2, "limited": 3}
        return rank[match["status"]], match["gap"] is None, -abs(match["gap"] or 0)

    largest_gap = max(abs(d["comparison"]["gap"] or 0) for d in dimensions)
    result = {
        "student_id": student_id, "session_count": len(exams), "spectrum": spectrum(rows),
        "timelines": [{"mechanism": key, "events": values} for key, values in timelines.items()],
        "dimensions": dimensions, "honest_states": states, "related_losses": related,
        "summary": _summary(dimensions, len(exams)), "focus_index": min(range(len(dimensions)), key=priority),
        "radar_span": max(10, math.ceil(largest_gap / 5) * 5),
    }
    if own.maximum:
        result["objective_summary"] = {"score_rate": own.rate(), "class_score_rate": peers.rate()}
    return result


def student_views(sessions, uid, personal):
    """学期和各场始终共用同一计算。题目明细只发一次，切到单场仍能看到跨场复现标记。"""
    by_id = {exam.session_id: exam for exam in personal}
    single = {}
    for sid in sessions:
        view = profile(uid, [by_id[sid]] if sid in by_id else [])
        single[str(sid)] = {k: v for k, v in view.items() if k not in {"student_id", "spectrum", "timelines"}}
    return {**profile(uid, personal), "session_views": single,
            "sessions": [{"session_id": sid, "session_name": name} for sid, name in sessions.items()]}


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
        self.complete = True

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
        # 临时缺少题库特征或错因时，当前页仍能看成绩，但不能把降级结果发布到学期缓存。
        self.complete &= cacheable
        if with_data and data is None:
            data = assemble()
        return exams, index, data


def report_exam(db, reports_dir, sid, data_root):
    reader = ExamReader(db, reports_dir, data_root)
    with reader.stack:
        name = (db.sessions.get_grading_session(sid) or {}).get("session_name") or ""
        return reader.read(sid, name, with_data=True)


def load_exams(db, reports_dir, sessions, student_ids, *, data_root, sources=None):
    results = defaultdict(list)
    reader = ExamReader(db, reports_dir, data_root)
    with reader.stack:
        for sid, name in sessions.items():
            try:
                exams, _, data = reader.read(sid, name)
            except Exception as exc:
                if sources is None:
                    raise
                # 报告只把往场当作辅助材料，单场不可读不应中断其他场次与本场正文。
                logging.getLogger(__name__).warning("personal prior exam unavailable (%s)", type(exc).__name__)
                continue
            # Reuse a cold read only for this report. A warm projection requires no class read.
            if sources is not None and data is not None:
                sources[sid] = replace(data, students=[s for s in data.students if s.student_id in student_ids],
                                       skipped=[], attendance_by_class={})
            for uid in student_ids:
                if uid in exams:
                    results[uid].append(exams[uid])
    return results
