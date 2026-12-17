"""看学生页在共用的六维肖像上附加补练建议，按名单发布。"""
import json
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

from backend.error_causes import PORTRAIT_DIMENSIONS, clean_cause_text
from backend.learning_portrait import ExamReader, student_views

_MECHANISMS = {name for names in PORTRAIT_DIMENSIONS.values() for name in names}


def _step_events(diagnosis, uid, exam):
    """只按当前学生、当前小问和同一评分步的原错因匹配补标，绝不从先修或同名分类推断。"""
    from backend.step_trace import PROCESS_ERRORS, verified_actions
    from question_bank.taxonomy.key_step_prerequisites import describe

    causes = defaultdict(set)
    for row in exam.rows:
        if row.get("step_id") and row["mechanism"] in _MECHANISMS:
            causes[str(row["question_id"]), str(row["step_id"]), row["manifestation"]].add(row["mechanism"])
    for question, item in diagnosis.students.get(uid, {}).items():
        # 同小问判定冲突的动作不计入失分或改善。
        entries = {}
        for step in item.get("steps", ()):
            names = {t["key"]: t["name"] for t in step.get("key_steps", ())}
            for key, outcome in verified_actions(step).items():
                entry = entries.setdefault(key, {
                    "name": names.get(key) or describe(key)[0], "states": set(), "causes": set()})
                entry["states"].add(outcome)
                if outcome == "independent":
                    if key in PROCESS_ERRORS and not step.get("teacher_step"):
                        entry["causes"].add(PROCESS_ERRORS[key])
                    else:
                        reason = clean_cause_text(step.get("reason"))
                        found = causes.get((str(question), str(step["step_id"]), reason))
                        if reason and found and len(found) == 1:
                            entry["causes"].update(found)
        for key, entry in entries.items():
            if len(entry["states"]) == 1:
                yield key, entry["name"], {
                    "session_id": exam.session_id, "session_name": exam.session_name,
                    "question_id": str(question), "lost": "independent" in entry["states"], "causes": sorted(entry["causes"]),
                }


def practice_items(events):
    """输入按考试先后排列。跨卷复现、同卷多处失分与后续完成分开显示。"""
    history = defaultdict(list)
    names, order = {}, {}
    for key, name, event in events:
        order.setdefault(event["session_id"], len(order))
        names[key] = name
        history[key].append(event)
    result = []
    for key, items in history.items():
        losses = [x for x in items if x["lost"]]
        if not losses:
            continue
        last = losses[-1]
        exams = {x["session_id"] for x in losses}
        improved = items[-1]["session_id"] != last["session_id"]
        status = "improved" if improved else "priority" if len(exams) >= 2 else "retest"
        counts = Counter(c for x in losses for c in x["causes"])
        recent = {c: order[x["session_id"]] for x in losses for c in x["causes"]}
        causes = sorted(counts, key=lambda c: (-counts[c], -recent[c], c))
        result.append({"key": key, "name": names[key], "status": status,
                       "losses": len(losses), "exam_count": len(exams),
                       "cause": causes[0] if causes else "", "cause_count": counts[causes[0]] if causes else 0,
                       "events": items[::-1]})
    return sorted(result, key=lambda r: (
        -r["exam_count"], -r["losses"], -order[r["events"][0]["session_id"]], r["name"]))


def _inspector_inputs(reader, sessions, student_ids, *, check_cancelled=None):
    """逐场读取，整份步骤诊断用完即释放，只保留每人自己的记录和同水平对照值。"""
    from backend.step_diagnosis import build_session_step_diagnosis

    inputs = {uid: {} for uid in student_ids}
    with reader.stack:
        for sid, name in sessions.items():
            if check_cancelled:
                check_cancelled()
            exams, _, _ = reader.read(sid, name)
            present = inputs.keys() & exams.keys()
            if not present:
                continue
            diagnosis = build_session_step_diagnosis(
                reader.db, sid, student_ids=sorted(exams), question_bank_path=reader.path,
                use_saved_step_history=True) if reader.path else None
            for uid in present:
                exam = exams[uid]
                events = list(_step_events(diagnosis, uid, exam)) if diagnosis else []
                inputs[uid][sid] = exam, events
            del diagnosis
    return inputs


def _inspector_view(sessions, uid, inputs):
    result = student_views(sessions, uid, [exam for exam, _ in inputs.values()])
    evidence = []
    for sid in sessions:
        events = inputs[sid][1] if sid in inputs else []
        evidence.extend(events)
        result["session_views"][str(sid)]["practice"] = practice_items(events)
    result["practice"] = practice_items(evidence)
    return result


def _scope(sessions):
    return "peer-v1:" + ",".join(map(str, sessions))


def inspector_responses(service, resolved, check_cancelled):
    """随名单发布每人的完整肖像。任一成绩变化都可能改变同班其他人的对照。"""
    sessions = {int(row["id"]): str(row.get("session_name") or "") for row in sorted(
        resolved.sessions, key=lambda r: (str(r.get("created_at") or ""), int(r["id"])))}
    if not sessions or not resolved.students:
        return
    reader = ExamReader(service.db, service.data_root / "reports", service.data_root)
    inputs = _inspector_inputs(reader, sessions, (int(s["id"]) for s in resolved.students),
                               check_cancelled=check_cancelled)
    if not reader.complete:
        return
    scope = _scope(sessions)
    for uid, items in inputs.items():
        check_cancelled()
        view = _inspector_view(sessions, uid, items)
        yield f"standing-portrait:{uid}", scope, json.dumps(
            view, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def inspector_profile(db, reports_dir, sessions, uid, data_root, *, volume=None, published_only=False):
    reader = ExamReader(db, reports_dir, data_root)
    if (volume and reader.path and reader.root == reader.path.parent.parent and reports_dir
            and Path(reports_dir) == reader.root / "reports"):
        from integration.data_generation import grading_read_token
        from integration.semester_mastery_store import SemesterMasteryStore

        try:
            token = grading_read_token(db)
            saved = None
            if token and token[0] == "live":
                saved = SemesterMasteryStore(reader.path).read_standing_portrait(
                    db.db_path, volume, uid, _scope(sessions))
            if saved is not None:
                view = json.loads(saved)
                if (isinstance(view, dict) and view.get("student_id") == uid
                        and view.get("sessions") == [{"session_id": sid, "session_name": name}
                                                     for sid, name in sessions.items()]):
                    return view
        except (OSError, sqlite3.Error, ValueError, EOFError):
            # 旧库或临时不可读的发布行仍走原来的只读计算。
            pass
    if published_only:
        return None
    inputs = _inspector_inputs(reader, sessions, [uid])
    return _inspector_view(sessions, uid, inputs[uid])
