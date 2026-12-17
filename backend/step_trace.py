"""只读卡点溯源。先修边只提供排查方向，不传递任何作答状态。"""
import re
from collections import Counter, defaultdict

from backend.error_causes import ambiguous_transposition, mechanism_of
from question_bank.taxonomy.key_step_prerequisites import describe, prerequisites

STATES = ("independent", "met", "carried", "blank", "uncertain")
SUBSTITUTE = "sk_bnu24_math_g8_upper_5_2_201"
ELIMINATE = "sk_bnu24_math_g8_upper_5_2_202"
METHODS = {SUBSTITUTE, ELIMINATE}

_MOVE_TERM = "sk_bnu24_math_g7_upper_5_2_202"
_CLEAR_DENOMINATORS = "sk_bnu24_math_g7_upper_5_2_201"
PROCESS_ERRORS = {_MOVE_TERM: "移项未变号", _CLEAR_DENOMINATORS: "去分母漏乘整数项"}
_UNCONFIRMED = re.compile(
    r"可能|疑似|不确定|不能确定|无法|看不清|不清楚|待复核|是否|未必|并非|不是|不属于|"
    r"未发现|未见|不存在|没有出现|没有发生|(?:没有|并未|未曾|未)(?:移项|漏乘)|"
    r"注意|避免|不要|若|假如|如果|[?？]"
)
_MOVE_ERROR = re.compile(
    r"(?:移项|移(?:至|到)(?:等号)?[左另右][边侧])(?:时|后|过程中)?[，,]?"
    r"(?:(?:并未|未|没有|没|忘记|忘了|漏)(?:将该项|把该项)?(?:变号|改变符号|变更符号|改符号|变符号)|"
    r"符号(?:未变|没有变|不变|错|有误)|变号(?:错误|有误|出错))"
)
_INTEGER_MISSED = re.compile(
    r"漏乘了?(?:(?:等号|等式)?[左右][边侧])?的?(?:整数项|常数项|无分母项)|"
    r"(?:整数项|常数项|无分母项)[+\-−]?\d*(?:上|也)?(?:漏乘|忘乘|忘记乘|(?:没有|没|未)(?:同时|一起|同)?乘)"
)


def _process_skills(step):
    """只认该步的明确错因。评分要求只能补充去分母语境，不能单独证明做错。"""
    reason, brief = (re.sub(r"\s+", "", str(step.get(field) or "")) for field in ("reason", "brief"))
    if _UNCONFIRMED.search(reason) or _UNCONFIRMED.search(brief):
        return
    text = reason + "；" + brief
    sign_error = step.get("mechanism") == "符号与变向失误" and re.search(r"移项(?:错误|有误|出错)", text)
    if (_MOVE_ERROR.search(text) or sign_error) and not ambiguous_transposition(text):
        yield _MOVE_TERM
    if _INTEGER_MISSED.search(text) and "去括号" not in text and (
        "去分母" in text or "去分母" in str(step.get("goal") or "")
    ):
        yield _CLEAR_DENOMINATORS


def _checks(step):
    checks = {}
    for check in step.get("operation_checks") or ():
        if not isinstance(check, dict):
            continue
        key = check.get("stable_key")
        if not isinstance(key, str) or not key.startswith("sk_"):
            continue
        state = check.get("state")
        if state not in ("met", "independent", "uncertain", "carried") or checks.get(key, state) != state:
            state = "uncertain"
        checks[key] = state
    return checks


def _displaced(key, checks):
    # 评分目标中的参考解法不能与本次实际使用的另一解法同时获得证据。
    return key in METHODS and key not in checks and bool(METHODS.intersection(checks))


def verified_actions(step):
    """Only actions evidenced on this scoring step. Never expand a prerequisite."""
    if step.get("process_unconfirmed") or step.get("state") not in ("met", "independent"):
        return {}
    checks = _checks(step)
    actions = {key: state for key, state in checks.items()
               if state == "met" or state == "independent" == step["state"]}
    if step["state"] == "independent":
        for key in _process_skills(step):
            if key not in checks:
                actions[key] = "independent"
    if step.get("explicit_step") and len(step.get("key_steps", ())) == 1:
        key = step["key_steps"][0]["key"]
        # A local execution error cannot also prove failure of its broader goal.
        if (key not in checks and not _displaced(key, checks) and (key not in PROCESS_ERRORS or step.get("teacher_step")) and
                (step["state"] == "met" or
                 (step.get("learning_impact") != "local" and "independent" not in actions.values()))):
            actions[key] = step["state"]
    return actions


def trace_outcomes(step):
    """Use one reading of a scored step across the graph, its sources and the portrait."""
    state = step.get("state")
    if state not in STATES or (step.get("process_unconfirmed") and state in {"independent", "met"}):
        return
    actions = verified_actions(step)
    checks = _checks(step)
    for target in step.get("key_steps") or ():
        key = target["key"]
        if _displaced(key, checks) or checks.get(key) in {"uncertain", "carried"}:
            continue
        yield target, actions.pop(key, state)
    for key, outcome in actions.items():
        yield {"key": key, "name": describe(key)[0], "from_process": True}, outcome


def trace_targets(step):
    return tuple(target for target, _ in trace_outcomes(step))


def observations(diagnoses, student_id):
    """按评分步骤保留来源，后续按学生或场次与小问去重。"""
    for diagnosis in diagnoses:
        for qid, item in diagnosis.students.get(int(student_id), {}).items():
            for step in item.get("steps", ()):
                state = step.get("state")
                if state not in STATES:
                    continue
                sid = str(step["step_id"])
                outcomes = list(trace_outcomes(step))
                process = tuple((t["key"], t["name"]) for t, result in outcomes
                                if t.get("from_process") and result == "independent")
                for target, outcome in outcomes:
                    key = target["key"]
                    if key.startswith("sk_"):
                        added = bool(target.get("from_process"))
                        links = diagnosis.supporting.get((qid, sid, key), ())
                        if process and not added:
                            links = (*links, *process)
                        yield (diagnosis.session_id, str(qid), key, target.get("name") or key, outcome,
                               links, mechanism_of(step.get("mechanism")) if outcome == "independent" else "",
                               added and outcome == "independent")


def _buckets(rows, personal):
    names, supports = {}, defaultdict(set)
    records = defaultdict(lambda: defaultdict(set))
    mechanisms = defaultdict(lambda: defaultdict(set))
    for student, entries in rows.items():
        for exam, qid, key, name, state, links, mechanism, from_process in entries:
            if not key.startswith("sk_") or state not in STATES:
                continue
            names[key] = name
            for parent, label in links:
                supports[key].add(parent)
                names.setdefault(parent, label)
            unit = (exam, qid) if personal else student
            records[key][state].add(unit)
            if from_process:
                records[key]["process"].add(unit)
            if mechanism:
                mechanisms[key][mechanism].add(unit)
    return names, supports, records, mechanisms


def _color(fails, observed, shared, root_fails, personal, root, volume):
    if not observed:
        return "check"
    if not fails:
        return "ok"
    if personal:
        return "hot" if fails >= 2 else "warn"
    if not root and fails * 10 <= observed:
        return "ok"
    frequent = fails * 100 >= observed * (25 if not root and volume in (1, 2) else 30)
    overlap = shared >= 2 and shared * 3 >= min(fails, root_fails)
    return "hot" if frequent and (root or overlap) else "warn"


def trace(rows, student_names=None, *, personal=False, current_exam=None):
    """班级按学生去重，个人按场次和小问去重。本场视角仅替换根节点的口径。"""
    names, supports, records, mechanisms = _buckets(rows, personal)
    root_records = records
    if current_exam is not None:
        selected = {student: [row for row in items if row[0] == current_exam]
                    for student, items in rows.items()}
        root_records = _buckets(selected, False)[2]
    questions = defaultdict(set)
    failures = defaultdict(lambda: defaultdict(set))
    for student, entries in rows.items():
        for exam, qid, key, _, state, *_ in entries:
            if state in STATES:
                questions[key].add((exam, qid))
            if state == "independent":
                failures[key][student].add((exam, qid))

    def stats(key):
        default, volume, chapter = describe(key)
        counts = records[key]
        lost = counts["independent"]
        seen = lost | counts["met"]
        repeated = [] if personal else sorted((
            {"student_id": student, "student_name": (student_names or {}).get(student, student),
             "fails": len(items)}
            for student, items in failures[key].items() if len(items) >= 2
        ), key=lambda item: (-item["fails"], item["student_name"], item["student_id"]))
        return {
            "key": key, "name": names.get(key, default), "chapter": chapter, "volume": volume,
            "parents": list(prerequisites(key, supports[key], name=names.get(key, ""))),
            "independent": len(lost), "met": len(counts["met"] - lost), "observed": len(seen),
            "process_count": len(counts["process"]),
            "carried": len(counts["carried"] - lost), "blank": len(counts["blank"] - seen),
            "uncertain": len(counts["uncertain"] - lost),
            "mechanisms": dict(Counter({m: len(ids) for m, ids in mechanisms[key].items()}).most_common()),
            "repeated_students": repeated,
            "questions": [{"session_id": exam, "question_id": qid} for exam, qid in sorted(questions[key])],
        }

    nodes, paths = {}, {}
    for root, counts in sorted(root_records.items()):
        lost = counts["independent"]
        if not lost and current_exam is None:
            continue
        path = paths[root] = {}
        pending = [root]
        while pending:
            key = pending.pop()
            if key in path:
                continue
            if key not in nodes:
                nodes[key] = stats(key)
            node = nodes[key]
            pending.extend(node["parents"])
            failed = counts["independent"] if key == root else records[key]["independent"]
            observed = len(failed | counts["met"]) if key == root else node["observed"]
            shared = len(failed & lost)
            path[key] = {"shared": shared, "tone": _color(
                len(failed), observed, shared, len(lost), personal, key == root, node["volume"])}
    return {"nodes": nodes, "paths": paths}


def exam_trace(db, bank_path, volume, diagnosis, student_names):
    """限定在本场选中学生和同一教学学期。缺少学期归属时只读本卷。"""
    from backend.step_diagnosis import build_session_step_diagnosis

    from integration.diagnosis_profile_service import DiagnosisProfileService

    names = {str(k): name for k, name in student_names.items()}
    rows = {sid: list(observations([diagnosis], sid)) for sid in names}
    if volume:
        service = DiagnosisProfileService(db.db_path, bank_path, grading_db=db, data_root=bank_path.parent.parent)
        published = service._read_semester_publication(
            lambda store, revision: store.read_key_step_evidence(volume, revision, lambda _: names),
            volume_id=volume)
        if published is not None and not service.stale_semester_publication:
            for sid, entries in published["traces"].items():
                rows[sid].extend(row for row in entries if row[0] != diagnosis.session_id)
            return trace(rows, names, current_exam=diagnosis.session_id)
    sessions = [s["id"] for s in db.sessions.list_grading_sessions()
                if s.get("curriculum_volume_id") == volume and s["id"] != diagnosis.session_id] if volume else []
    if sessions:
        grouped = defaultdict(list)
        for row in db.results.get_active_assessment_evidence(
                student_ids=list(student_names), session_ids=sessions):
            grouped[int(row["session_id"])].append(row)
        for session, entries in grouped.items():
            other = build_session_step_diagnosis(
                db, session, student_ids=list(student_names), question_bank_path=bank_path,
                assessment_rows=entries, use_saved_step_history=True)
            for sid in names:
                rows[sid].extend(observations([other], sid))
    return trace(rows, names, current_exam=diagnosis.session_id)
