"""只读卡点溯源。先修边只提供排查方向，不传递任何作答状态。"""
import re
from collections import Counter, defaultdict

from backend.action_repeats import (
    aspect_parent, confirmed_mechanism, describe_action, repeat_key, summarize, verified_aspects,
)
from backend.error_causes import BLANK, UNKNOWN, ambiguous_transposition, mechanism_of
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


def _partial(step):
    return {aspect_parent(k) for k in verified_aspects(step)}


def confirmed_errors(step):
    """可独立计次的原始动作。标签、待核状态和仅有错答都不能补证。"""
    if (step.get("state") != "independent" or step.get("process_unconfirmed") or step.get("carried_error_from")
            or step.get("learning_impact") == "unknown"
            or (step.get("mechanism") and not confirmed_mechanism(step["mechanism"]))):
        return set()
    return {key for key, state in _checks(step).items() if state == "independent"}


def verified_actions(step):
    """Only actions evidenced on this scoring step. Never expand a prerequisite."""
    if step.get("process_unconfirmed") or step.get("carried_error_from") or step.get("state") not in ("met", "independent"):
        return {}
    checks = _checks(step)
    actions = {key: state for key, state in checks.items()
               if state == "met" or state == "independent" == step["state"]}
    if step["state"] == "independent":
        for key in _process_skills(step):
            if key not in checks:
                actions[key] = "independent"
    if (step.get("explicit_step") and len(step.get("key_steps", ())) == 1
            and "independent" not in verified_aspects(step).values()):
        key = step["key_steps"][0]["key"]
        # A local execution error cannot also prove failure of its broader goal.
        if (key not in checks and key not in _partial(step) and not _displaced(key, checks)
                and (key not in PROCESS_ERRORS or step.get("teacher_step")) and
                (step["state"] == "met" or
                 (step.get("learning_impact") != "local" and "independent" not in actions.values()))):
            actions[key] = step["state"]
    return actions


def record_pattern(step, ink):
    """只把已核对的错法名称传给卡点链路，不把学生笔迹、评语写进学期缓存。"""
    if step.get("state") != "independent" or step.get("teacher_step") or step.get("process_unconfirmed"):
        return
    kind = mechanism_of(step.get("mechanism"))
    if kind in (BLANK, UNKNOWN):
        return
    losses = [key for key, state in verified_actions(step).items() if state == "independent"]
    if len(losses) == 1 and "independent" not in verified_aspects(step).values():
        from backend.cause_evidence import _example
        pattern = _example(step, losses[0], kind, ink if isinstance(ink, str) else "")
        if pattern:
            step["action_pattern"] = (losses[0], pattern)


def trace_outcomes(step):
    """Use one reading of a scored step across the graph, its sources and the portrait."""
    state = "carried" if step.get("carried_error_from") else step.get("state")
    if state not in STATES or (step.get("process_unconfirmed") and state in {"independent", "met"}):
        return
    actions = verified_actions(step)
    checks = _checks(step)
    partial = _partial(step)
    for target in step.get("key_steps") or ():
        key = target["key"]
        if key in partial and key not in actions:
            continue
        if _displaced(key, checks) or checks.get(key) in {"uncertain", "carried"}:
            continue
        yield target, actions.pop(key, state)
    for key, outcome in actions.items():
        yield {"key": key, "name": describe(key)[0], "from_process": True}, outcome


def trace_targets(step):
    return tuple(target for target, _ in trace_outcomes(step))


def diagnostic_outcomes(step):
    # 细项只扩展溯源视图，不向评分目标、训练记录或掌握度写入新技能。
    yield from trace_outcomes(step)
    for key, state in verified_aspects(step).items():
        if state in ("independent", "met"):
            yield {"key": key, "name": describe_action(key)[0], "from_process": True}, state


def observations(diagnoses, student_id):
    """按评分步骤保留来源，后续按学生或场次与小问去重。"""
    for diagnosis in diagnoses:
        for qid, item in diagnosis.students.get(int(student_id), {}).items():
            steps = [(step, list(diagnostic_outcomes(step))) for step in item.get("steps", ())
                     if step.get("state") in STATES]
            # 同一问可能有多个评分步骤。目录中的先修关系不能串用另一评分步的失败动作。
            checked = {t["key"] for _, outcomes in steps for t, result in outcomes
                       if t.get("from_process") and result == "independent"}
            for step, outcomes in steps:
                sid = str(step["step_id"])
                process = tuple((t["key"], t["name"]) for t, result in outcomes
                                if t.get("from_process") and result == "independent")
                action, pattern = step.get("action_pattern") or (None, "")
                losses = ([k for k, result in verified_actions(step).items() if result == "independent"]
                          if step["state"] == "independent" else [])
                checked_losses = confirmed_errors(step)
                aspects = [key for key, _ in process if aspect_parent(key)]
                losses.extend(aspects)
                checked_losses.update(aspects)
                for target, outcome in outcomes:
                    key = target["key"]
                    if key.startswith("sk_") or aspect_parent(key):
                        added = bool(target.get("from_process"))
                        links = diagnosis.supporting.get((qid, sid, key), ())
                        if checked and not added:
                            links = tuple(link for link in links if link[0] not in checked)
                            if len(step.get("key_steps") or ()) == 1 and len(process) == 1:
                                links += process
                        kind = confirmed_mechanism(step.get("mechanism")) if outcome == "independent" and len(losses) <= 1 else ""
                        yield (diagnosis.session_id, str(qid), key, target.get("name") or key, outcome,
                               links, kind, added and outcome == "independent", sid,
                               pattern if key == action and kind and not step.get("process_unconfirmed") else "",
                               losses == [key], key in checked_losses)


def _buckets(rows, personal):
    names, supports = {}, defaultdict(set)
    records = defaultdict(lambda: defaultdict(set))
    mechanisms = defaultdict(lambda: defaultdict(set))
    for student, entries in rows.items():
        for exam, qid, key, name, state, links, mechanism, from_process, *_ in entries:
            if not (key.startswith("sk_") or aspect_parent(key)) or state not in STATES:
                continue
            names[key] = describe_action(key)[0] if not name or name.startswith("sk_") else name
            for parent, label in links:
                supports[key].add(parent)
                names.setdefault(parent, describe_action(parent)[0] if not label or label.startswith("sk_") else label)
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


def _loss_sources(rows, current_exam):
    """只连接本人的同场、同问、同一评分步骤记录的失败动作。先修目录不提供证据。"""
    sources = defaultdict(list)
    for student, entries in rows.items():
        # 旧学期缓存的第 11 项只表示动作唯一，不能当作第 12 项的独立操作证据。
        counts = summarize((e[0], e[1], repeat_key(e[2], e[6], len(e) > 11 and e[11]),
                            e[4], e[6], len(e) > 11 and e[11])
                           for e in entries if len(e) >= 10 and e[8]
                           and (e[4] == "met" or (len(e) > 11 and e[11])
                                or (e[10] if len(e) > 10 else e[7] or e[9])))
        process = defaultdict(dict)
        for exam, qid, key, _, state, _, mechanism, added, *detail in entries:
            if added and state == "independent" and len(detail) >= 2 and detail[0]:
                process[exam, qid, detail[0], mechanism][key] = detail[1]
        seen = set()
        for exam, qid, root, _, state, links, mechanism, added, *detail in entries:
            if state != "independent" or (current_exam is not None and exam != current_exam):
                continue
            sid, pattern = detail[:2] if len(detail) >= 2 else ("", "")
            actions = process.get((exam, qid, sid, mechanism), {})
            matched = [k for k, _ in links if not added and k != root and k in actions]
            for key in matched or [root]:
                if (exam, qid, root, key) in seen:
                    continue
                seen.add((exam, qid, root, key))
                name = actions.get(key, pattern)
                confirmed = key in actions or (key == root and len(detail) > 3 and detail[3])
                total = counts.get(repeat_key(key, mechanism, confirmed))
                valid = sid and total and total["items"].get((exam, qid)) == confirmed_mechanism(mechanism)
                sources[root].append({
                    "student_id": str(student), "session_id": exam, "question_id": str(qid),
                    "key": key, "mechanism": confirmed_mechanism(mechanism),
                    "pattern": name if valid else "", "repeated": bool(valid and total["exams"] > 1),
                })
    return sources



def trace(rows, student_names=None, *, personal=False, current_exam=None):
    """班级按学生去重，个人按场次和小问去重。本场视角仅替换根节点的口径。"""
    names, supports, records, mechanisms = _buckets(rows, personal)
    sources = _loss_sources(rows, current_exam)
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
        default, volume, chapter = describe_action(key)
        counts = records[key]
        lost = counts["independent"]
        seen = lost | counts["met"]
        repeated = [] if personal else sorted((
            {"student_id": student, "student_name": (student_names or {}).get(student, student),
             "fails": len(items)}
            for student, items in failures[key].items() if len({exam for exam, _ in items}) >= 2
        ), key=lambda item: (-item["fails"], item["student_name"], item["student_id"]))
        return {
            "key": key, "name": names.get(key, default), "chapter": chapter, "volume": volume,
            "parents": list(prerequisites(aspect_parent(key) or key, supports[key], name=names.get(key, ""))),
            "independent": len(lost), "met": len(counts["met"] - lost), "observed": len(seen),
            "process_count": len(counts["process"]), "causes": sources.get(key, []),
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
                len({exam for exam, _ in failed}) if personal else len(failed),
                observed, shared, len(lost), personal, key == root, node["volume"])}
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
