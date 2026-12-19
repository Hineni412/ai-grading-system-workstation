"""成绩和批改记录只读。个人报告负责生成跨场分析，报告和卡点页面共用核验结果。"""
from __future__ import annotations

import json
import logging
import sqlite3
from collections import defaultdict
from pathlib import Path

from backend.cause_evidence import collect
from backend.cause_scope import read_data
from backend.class_analysis import ClassAnalysisStateStore
from backend.config_generation.score_policy import SOLUTION_TYPES
from backend.ops.lock import OpsOperationLock
from backend.students.recurring_causes import History, Review
from question_bank.atomic_files import write_json_atomic
from question_bank.taxonomy.curriculum_catalog import curriculum_volume

_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, sqlite3.Error, RuntimeError)
_log = logging.getLogger(__name__)


class ReviewError(Exception):
    pass


def read_review(db, root, reports, bank, uid, volume):
    if not curriculum_volume(volume_id=volume) or not any(s["id"] == uid for s in db.students.list_students()):
        raise ReviewError("找不到学生或教学学期。")
    attended = {r["session_id"] for r in db.results.get_graded_exam_participation(student_ids=[uid])}
    sessions = [s for s in db.sessions.list_grading_sessions()
                if s["id"] in attended and s.get("curriculum_volume_id") == volume and not s.get("is_deleted")]
    history = History(uid)
    store = ClassAnalysisStateStore(reports)
    batches = defaultdict(list)
    if sessions:
        try:
            for row in db.results.get_active_assessment_evidence(
                    student_ids=[uid], session_ids=[s["id"] for s in sessions], include_diagnostics=False):
                batches[row["session_id"]].append(row)
        except _READ_ERRORS:
            batches.clear()
    for session in sorted(sessions, key=lambda s: s["id"], reverse=True):
        sid = session["id"]
        try:
            rows = batches.get(sid) or db.results.get_active_assessment_evidence(
                student_ids=[uid], session_ids=[sid], include_diagnostics=False)
            data = read_data(db, root, sid, {uid})
            if data.subject.casefold() not in ("数学", "math", "mathematics", "初中数学") or not any(
                    s.student_id == uid for s in data.students):
                history.skipped += 1
                continue
            solutions = {q.question_id for q in data.questions if q.question_type in SOLUTION_TYPES}
            # 隔离单场临时结果，损坏的旧场次不能留下半份记录。
            exam = History(uid)
            paper = collect(db, bank, store, data, {uid}, rows, on_record=exam.record)
            history.exams[sid] = data.session_name
            history.events.extend(paper.events)
            history.private.update(exam.private)
            history.facts.extend(f for f in exam.facts if f.q in solutions)
        except _READ_ERRORS:
            history.skipped += 1
    return Review(history)


def review_from_work(uid, work):
    """只用个人报告截至本场的历史。按场次编号稳定排列，与学情页共用证据版本。"""
    history = History(uid)
    for sid, entry in sorted(work.items(), reverse=True):
        evidence = entry.evidence
        if (evidence is None or evidence.uid != uid or entry.student.student_id != uid
                or entry.data.session_id != sid or entry.data.subject.casefold() not in
                ("数学", "math", "mathematics", "初中数学")):
            history.skipped += 1
            continue
        history.exams[sid] = entry.data.session_name
        history.events.extend(entry.events)
        history.private.update(evidence.private)
        history.facts.extend(evidence.facts)
    return Review(history)


def _restore(path, review):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if payload["revision"] != path.stem or not isinstance(payload["groups"], list):
            raise ValueError
        return review.result(payload["groups"])
    except FileNotFoundError:
        return None
    except (OSError, KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
        raise ReviewError("已有分析无法核对，未重新调用模型。") from exc


def _path(root, review):
    folder = Path(root) / "cache" / "recurring_causes" / str(review.history.uid)
    current = folder / (review.revision + ".json")
    if review.previous_revision and not current.is_file():
        previous = folder / (review.previous_revision + ".json")
        if previous.is_file():
            return previous
    return current


def saved_review(root, review):
    return _restore(_path(root, review), review) or review.result()


def pending_review(root, review):
    # 跳过的场次没有进入证据。只看实际能引用的场次，避免一场缺失拖累其余考试。
    if not root or not review or review.exam_count < 2:
        return False
    try:
        return not _path(root, review).is_file()
    except OSError as exc:
        _log.warning("personal cross-exam cache unavailable (%s)", type(exc).__name__)
        return False


def with_review(root, review, request, cancel_check=None):
    """锁内再查一次。request(None) 仅生成所需正文，已有正文时跳过模型。"""
    if not pending_review(root, review):
        return request(None)
    path = _path(root, review)
    with OpsOperationLock(path.parent, timeout_seconds=0).acquire():
        if path.is_file():
            return request(None)
        response = request(review)
        if cancel_check:
            cancel_check()
        groups = review.validate(response)
        # 仅按本次输入摘要发布。改分、换卷或撤销归属后读取方无法命中旧版本。
        write_json_atomic(path, dict(revision=review.revision, groups=groups))
        return response
