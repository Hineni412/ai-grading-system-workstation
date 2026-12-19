"""Build one paper's comparable evidence without changing grades or report state."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
import hashlib
from math import isclose

from backend.action_repeats import aspect_key, aspect_parent, describe_action, verified_aspects
from backend.class_analysis import _index_saved_error_records
from backend.cause_math import EXPAND, METHODS, METHOD_NAMES, TRANSPOSE, proven_completion, resolve_method, specific_error
from backend.error_causes import BLANK, UNKNOWN, mechanism_of
from backend.mechanism_analysis import confirmed_steps
from backend.overview_findings import _STATES, _text, _titles, _key
from backend.scan_grading.operation_evidence import COORD, coordinate_order, movement_in_work, operation_supported
from backend.session_analysis import resolve_known_question_id
from backend.step_diagnosis import build_session_step_diagnosis, _resolve_snapshot_skill_key
from backend.step_trace import verified_actions, confirmed_errors, PROCESS_ERRORS, _process_skills
from backend.verified_operations import checked_pattern
from integration.data_generation import file_state
from path_manager import resolve_stored_file_path
from question_bank.taxonomy.key_step_prerequisites import catalog

LOST = "independent"
DONE = "met"


@dataclass
class Paper:
    id: int
    members: set[int]
    events: list[dict] = field(default_factory=list)
    missing: list[dict] = field(default_factory=list)
    methods: list[dict] = field(default_factory=list)
    with_steps: set[int] = field(default_factory=set)
    score_import: bool = False
    coverage: Counter = field(default_factory=Counter)
    supporting: dict = field(default_factory=dict)
    answer_states: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    files: dict = field(default_factory=dict)
    version: str = ""


def _safe_key(key, sources):
    if not isinstance(key, str) or not key.startswith("sk_"):
        return None
    active, replacements = sources.get("active", ()), sources.get("replacements", {})
    mapped = _resolve_snapshot_skill_key(key, active, replacements)
    # The grading operation plan also has a bundled vocabulary (especially
    # grade-seven process checks). Never override an explicit retirement.
    if not mapped and active and key not in replacements and key in catalog()[0]:
        return key
    return mapped


def _outcomes(step, meta, sources, imported):
    """Only this operation, never a parent, an entire question or a named topic."""
    raw = meta["record"]
    direct = step["key_steps"] if meta["valid"] and not meta["single"] else []
    if not direct and meta["valid"] and not meta["single"] and len(meta.get("direct", ())) == 1:
        candidate = _safe_key(next(iter(meta["direct"])), sources)
        if candidate:
            direct = [{"key": candidate}]
            if step.get("teacher_step") and raw.get("achievement") in ("full", "none"):
                step = {**step, "explicit_step": True}
    target = _safe_key(direct[0]["key"], sources) if len(direct) == 1 else None
    state = step["state"]
    if raw.get("carried_error_from"):
        state = "carried"
    elif step.get("process_unconfirmed") and state in (LOST, DONE):
        state = "uncertain"
    if state not in (LOST, DONE):
        return {target: (state, "评分记录")} if target else {}
    # 旧记录可能只剩冻结映射。它不能绕过笔迹核对重新引入已排除的动作。
    if target and not step.get("teacher_step") and not operation_supported(target, state, raw.get("student_evidence") or ""):
        target = None
    checks = defaultdict(set)
    for check in step.get("operation_checks", ()):
        if isinstance(check, dict) and (key := _safe_key(check.get("stable_key"), sources)):
            value = check.get("state")
            checks[key].add(value if value in (LOST, DONE, "carried") else "uncertain")
    assigned = target
    method_basis = ""
    if assigned in METHODS:
        # Never let the frozen scoring target overwrite an explicit operation.
        if METHODS.intersection(checks):
            target = None
        else:
            method = resolve_method(assigned, step["goal"], raw.get("student_evidence"),
                                    step.get("reason"), state == LOST)
            target = _safe_key(method, sources) if method else None
            if target and target != assigned:
                method_basis = f"作答显示{METHOD_NAMES[target]} · 原评分点为{METHOD_NAMES[assigned]}"
    aspects = verified_aspects(step)
    if LOST in aspects.values() or any(aspect_parent(k) in (target, assigned) for k in aspects):
        # 细项已经定位，不能再从同一步的评分目标或参考解法补出整项得失。
        target = assigned = None
        method_basis = ""
    normalized = [{**node, "key": target} for node in direct] if target else []
    operations = [dict(stable_key=k, state=next(iter(v)) if len(v) == 1 else "uncertain")
                  for k, v in checks.items()]
    actions = verified_actions({**step, "key_steps": normalized, "operation_checks": operations})
    result = {}
    for key, status in actions.items():
        skill = _safe_key(key, sources)
        if not skill or skill in checks and key not in checks:
            continue
        basis = ("操作证据" if key in checks else "教师逐步确认" if step.get("teacher_step")
                 else "原批注" if key in PROCESS_ERRORS else "评分步骤与笔迹")
        result[skill] = (status, basis)
    for key, values in checks.items():
        if len(values) != 1:
            result[key] = ("conflict", "同问操作判断冲突")
        elif values & {"uncertain", "carried"}:
            result[key] = (next(iter(values)), "操作未确认")
    if (assigned in METHODS and not target and not METHODS.intersection(checks)
            and step.get("learning_impact") != "local" and LOST not in actions.values()):
        if state == LOST:
            result[assigned] = ("method", "解法待核 · 原评分点为" + METHOD_NAMES[assigned])
        else:
            result[assigned] = ("unknown", "未能确认实际消元方法")
    if target and target not in result:
        # A historic step can establish a loss without an excerpt (e.g. missing proof).
        if (state == LOST and step.get("learning_impact") != "local"
                and not any(value[0] == LOST for value in result.values())):
            result[target] = (LOST, "冻结判定点")
        elif state == DONE and proven_completion(target, raw, step):
            result[target] = (DONE, "本步满分 · 算式变形核验")
        elif (state == DONE and raw.get("achievement") == "full"
              and not step.get("key_steps") and raw.get("student_evidence")):
            from question_bank.taxonomy.step_observation import release_step_index, shows_action
            if shows_action(release_step_index(None), target, raw["student_evidence"]):
                result[target] = (DONE, "冻结判定点与笔迹")
        elif imported and state == DONE and raw.get("reason"):
            from question_bank.taxonomy.step_observation import release_step_index, shows_action
            if shows_action(release_step_index(None), target, raw["reason"]):
                result[target] = (DONE, "导入作答证据")
        if target not in result:
            result[target] = ("unknown", "缺少独立操作证据")
    if method_basis and result[target][0] in (LOST, DONE):
        result[target] = (result[target][0], method_basis + " · " + result[target][1])
    return result


def _example(step, skill, kind, ink):
    """Name only the narrow deviations supported by this student's work."""
    if not kind or not skill:
        return ""
    if ink and (verified := checked_pattern(skill, kind, ink)):
        return verified
    if skill == COORD and kind == "审题偏差/抄录错漏" and ink and coordinate_order(ink) == LOST:
        return "横纵坐标顺序颠倒"
    if skill == TRANSPOSE and ink:
        movement = movement_in_work(ink)
        if movement:
            return PROCESS_ERRORS[skill] if movement == LOST and kind == "符号与变向失误" else ""
    if skill == EXPAND:
        pattern = {"符号与变向失误": "去括号时漏变号",
                   "漏项/漏乘/系数失误": "去括号时漏乘括号内的项"}.get(kind)
        if pattern and any(isinstance(c, dict) and c.get("stable_key") == skill and c.get("state") == LOST
                           and c.get("pattern") == pattern for c in step.get("operation_checks") or ()):
            return pattern
    if (skill in PROCESS_ERRORS and skill in set(_process_skills(step))
            and kind == ("符号与变向失误" if skill.endswith("_202") else "漏项/漏乘/系数失误")):
        return PROCESS_ERRORS[skill]
    return specific_error(skill, kind, ink, step.get("reason")) if ink else ""


def _deduplicate(records):
    """Conflict is local to one student, scored item and skill. Keep all source IDs."""
    grouped = defaultdict(list)
    for row in records:
        grouped[row["skill"]].append(row)
    output = []
    for key, items in grouped.items():
        if not key:
            output.extend(items)
            continue
        definite = [e for e in items if e["state"] in (DONE, LOST)]
        states = {e["state"] for e in definite}
        chosen = (definite or [e for e in items if e["state"] == "method"] or items)[0]
        if len(states) > 1 or any(e["state"] == "conflict" for e in items):
            chosen = {**chosen, "state": "conflict", "basis": "同一小问对错冲突", "kind": "", "pattern": ""}
        elif len({e["kind"] for e in definite if e["state"] == LOST}) > 1:
            # 同问同动作出现冲突机制，不把任意一个机制绑定到该动作。
            chosen = {**chosen, "kind": "", "pattern": "", "method_loss": False, "action_confirmed": False}
        elif len({e["pattern"] for e in definite if e["state"] == LOST}) > 1:
            chosen = {**chosen, "pattern": ""}
        chosen = {**chosen, "origins": list(dict.fromkeys(s for e in items for s in e["origins"]))}
        output.append(chosen)
        for row in definite:
            if row["kind"] and row["kind"] != chosen["kind"]:
                output.append({**row, "skill": "", "name": "", "pattern": ""})
    return output


def _row(paper, uid, qid, label, **values):
    return dict(dict(uid=uid, exam=paper.id, q=qid, skill="", name="", state=LOST, kind="",
                     step="", origins=[], basis="", source=label, goal="", refs=[], ink="", note="",
                     version="", points=[], pattern="", title="", image=""), **values)


def _saved_operations(uid, qid, row, record, sources):
    """No projected steps. Reuse only self-contained checks on the original scored work."""
    data = row.get("assessment_state") or {}
    if (not sources.get("active") or record.teacher_confirmed or row.get("teacher_final_revision") is not None
            or row.get("diagnosis_source") or not record.scoring_steps
            or data.get("answer_only_correct") or data.get("answer_is_blank_or_no_valid_work")
            or record.answer_state in {"uncertain", "discarded_only", "blank_or_no_valid_work"}):
        return {}
    saved = record.scoring_steps
    ids = [str(r.get("step_id") or "") for r in saved]
    if not all(ids) or len(set(ids)) != len(ids):
        return {}
    try:
        if not isclose(sum(float(r["score_awarded"]) for r in saved), record.score, abs_tol=1e-6):
            return {}
    except (TypeError, ValueError, KeyError):
        return {}
    steps = []
    for sid, r in zip(ids, saved):
        if (not _text(r.get("student_evidence")) or r.get("achievement") not in ("none", "full")
                or r.get("carried_error_from") or r.get("learning_impact") == "unknown"
                or (r.get("part_id") and r["part_id"] != qid)):
            continue
        checks = {"operation_checks": [], "aspect_checks": []}
        for field, selected in checks.items():
            for check in r.get(field) or ():
                if not isinstance(check, dict) or not _safe_key(check.get("stable_key"), sources):
                    continue
                if not operation_supported(check.get("stable_key"), check.get("state"), r["student_evidence"]):
                    continue
                if check.get("state") == LOST and (r["achievement"] != "none" or not r.get("missing_or_error")):
                    continue
                if (check.get("previous_step_id") and check["previous_step_id"] not in ids
                        or any(s not in ids for s in check.get("source_step_ids") or ())):
                    continue
                selected.append(check)
        if not any(checks.values()):
            continue
        sources["records"][uid, qid, sid] = dict(record=r, original=sid, part=r.get("part_id"),
            valid=False, single=False, points=[], version="", refs=[], remapped=False)
        steps.append(dict(step_id=sid, state=LOST if r["achievement"] == "none" else DONE,
                          key_steps=[], goal="", **checks, mechanism=r.get("mechanism"),
                          learning_impact=r.get("learning_impact"),
                          brief=_text(r.get("brief")),
                          reason=_text(r.get("missing_or_error") or r.get("reason"))))
    return dict(source="ai", steps=steps, operations_only=True) if steps else {}


def _item_events(paper, uid, qid, item, mech, titles, sources, raw, lost):
    rows = []
    source = item.get("source") or ""
    imported = source == "import_diagnosis"
    seen = set()
    local = {}
    for step in item.get("steps", ()):
        step_id = step["step_id"]
        meta = sources["records"][uid, qid, step_id]
        original = meta["original"]
        record = meta["record"]
        if source != "teacher" and (record.get("need_review") or record.get("needs_human_review")):
            step = {**step, "process_unconfirmed": True}
            mech = [r for r in mech if r["step_id"] != original]
        matches = [r for r in mech if r["step_id"] == original and (
            not r["part_id"] or not meta["part"] or r["part_id"] == meta["part"])]
        match = matches[0] if len(matches) == 1 else {}
        kind = mechanism_of(match.get("mechanism"))
        if kind in _STATES:
            kind = ""
        ink = _text(record.get("student_evidence"))
        if step.get("aspect_checks"):
            step = {**step, "aspect_checks": [
                c for c in step["aspect_checks"] if ink and not imported and source != "teacher"
                and not record.get("carried_error_from") and isinstance(c, dict)
                and c.get("stable_key") and _safe_key(c["stable_key"], sources) == c["stable_key"]]}
        title = titles.get(_key(uid, match), (None, ""))[1] if match and not meta["remapped"] else ""
        results = _outcomes(step, meta, sources, imported)
        if item.get("operations_only"):
            keys = {_safe_key(c["stable_key"], sources) for c in step["operation_checks"]}
            results = {key: (value[0], "原作答操作证据 · 未关联判定点")
                       for key, value in results.items() if key in keys}
        aspects = verified_aspects(step)
        for key, state in aspects.items():
            results[key] = (state, "细项证据 · 不计整项得失")
        losses = [k for k, v in results.items() if v[0] == LOST]
        checked_losses = {_safe_key(key, sources) for key in confirmed_errors(step)} if ink else set()
        checked_losses.update(key for key, state in aspects.items() if state == LOST)
        # 另存本次作答的评分目标，局部失误不能据此给整步增加独立失分。
        targets = [_safe_key(t.get("key"), sources) for t in step.get("key_steps", ())]
        target = targets[0] if len(targets) == 1 and meta["valid"] and not meta["single"] else None
        context = {}
        if (target and losses == [target] and step.get("learning_impact") == "method"
                and not step.get("process_unconfirmed")):
            context["method_loss"] = True
        # 评分目标只说明该动作出现在哪里。已做对的方法或局部笔误都不追加整步失分。
        if target and len(losses) == 1 and losses[0] != target and not item.get("operations_only"):
            context["context_skill"] = target
            context["performance_name"] = step["key_steps"][0]["name"]
        if (target and results.get(target, ("",))[0] == "unknown" and not item.get("operations_only")):
            context["performance_name"] = step["key_steps"][0]["name"]
            if target not in METHODS and step.get("learning_impact") != "local":
                context["performance"] = target
        # A local slip can illustrate a mechanism without adding a failure
        # to the entire method. Keep these examples separate from linked ones.
        if (kind and step["state"] == LOST and step.get("learning_impact") == "local"
                and len(results) == 1 and not step.get("process_unconfirmed")):
            action, (status, _) = next(iter(results.items()))
            if status == "unknown" and (pattern := _example(step, action, kind, ink)):
                local[id(match)] = dict(pattern=pattern, local_action=action,
                                        basis="局部错法 · 不计为整步失分", ink=ink, note=step["reason"])
        for key, (state, basis) in results.items():
            if state in (LOST, "method") and not lost and not imported:
                continue
            linked = kind if state == LOST and len(losses) == 1 else ""
            if linked:
                seen.add(id(match))
            name = next((s["name"] for s in step["key_steps"] if s["key"] == key), describe_action(key)[0])
            origins = [original]
            for check in step.get("aspect_checks" if key in aspects else "operation_checks", ()):
                if not isinstance(check, dict):
                    continue
                identity = aspect_key(check) if key in aspects else _safe_key(check.get("stable_key"), sources)
                if identity == key:
                    origins.extend(check.get("source_step_ids") or [])
                    if check.get("previous_step_id"):
                        origins.append(check["previous_step_id"])
            for parent, _ in sources["supporting"].get((qid, step_id, key), ()):
                if prior := _safe_key(parent, sources):
                    paper.supporting.setdefault(key, set()).add(prior)
            rows.append(_row(
                paper, uid, qid, source, state=state, skill=key, name=name, kind=linked, step=step_id,
                action_confirmed=state == LOST and key in checked_losses,
                origins=origins, goal=step["goal"], ink=ink, note=step["reason"], title=title if linked else "",
                basis=basis + (" · 旧细则匹配" if meta["remapped"] else ""),
                version=str(meta["version"] or ""), points=list(meta["points"]), refs=meta["refs"],
                pattern="" if key in aspects else _example(step, key, linked, ink),
                image=raw.get("diagnosis_evidence_url") or "",
                **(context if state == LOST else {})))
    for r in mech:
        if id(r) not in seen and r["mechanism"] not in _STATES:
            evidence = local.get(id(r), dict(ink=_text(r["student_evidence"]), note=r["manifestation"],
                                             basis="明确机制，未唯一关联步骤"))
            rows.append(_row(paper, uid, qid, source or "mechanism", kind=r["mechanism"],
                             step=r["step_id"] or "", goal=r["step_goal"],
                             title=titles.get(_key(uid, r), (None, ""))[1], **evidence))
    return _deduplicate(rows)


def _needs_review(row, item):
    state = row.get("assessment_state") or {}
    return (item.get("source") != "teacher" and any(state.get(k) for k in
            ("need_review", "needs_human_review", "prompt_injection_detected", "answer_discarded_by_smudge")))


def _available_scans(db, root, paper):
    available = set()
    for row in db.papers.get_session_paper_identities(paper.id):
        if row["student_id"] not in paper.members or row["match_status"] != "matched":
            continue
        for side in ("front_image", "back_image"):
            if not row[side]:
                continue
            try:
                path = resolve_stored_file_path(row[side], data_root=root)
                paper.files[path] = file_state(path)
                if path.is_file():
                    available.add(row["student_id"])
            except (ValueError, OSError):
                continue
    return available


def collect(db, bank, store, data, ids, assessments, *, root=None, report_items=None, on_record=None):
    students = {s.student_id: s for s in data.students if s.student_id in ids}
    paper = Paper(data.session_id, set(students), score_import=data.session_kind == "zhixue_import")
    if not students:
        return paper
    filtered = replace(data, students=list(students.values()))
    state = store.load(paper.id) or {}
    if state.get("read_error"):
        paper.warnings.append("旧讲评文件不可用，仅采用批改记录。")
    try:
        history = _index_saved_error_records(state, filtered)
        comments = (state.get("cause_analysis") or {}).get("questions") or {}
        titles = {qid: _titles(saved) for qid, saved in comments.items() if isinstance(saved, dict)}
    except (ValueError, TypeError, KeyError, AttributeError):
        history, titles = _index_saved_error_records({}, filtered), {}
        paper.warnings.append("旧讲评格式无法核对，已忽略补标。")
    scans = _available_scans(db, root, paper) if root else set()
    selected = {}
    questions = {q.question_id: q.max_score for q in data.questions}
    for row in assessments:
        uid = int(row["student_id"])
        if uid not in students or row["result_id"] != students[uid].result_id:
            continue
        q = str(row["question_id"])
        qid = resolve_known_question_id(q, questions) or q
        selected[uid, qid] = {**row, "question_id": qid}
    paper.version = hashlib.sha256(repr(sorted((
        (uid, qid, r.get("result_id"), r.get("detail_id"), r.get("graded_at"),
         r.get("score_awarded"), r.get("teacher_final_revision"), r.get("teacher_final_scan_batch_id"),
         r.get("import_diagnosis_state"), r.get("import_diagnosis_usable"))
        for (uid, qid), r in selected.items()))).encode()).hexdigest()
    sources = {"files": paper.files}
    by_student = {}
    if bank:
        diagnosis = build_session_step_diagnosis(
            db, paper.id, student_ids=sorted(students), question_bank_path=bank,
            use_saved_step_history=data.session_kind != "zhixue_import",
            assessment_rows=list(selected.values()), cause_sources=sources)
        sources["supporting"] = diagnosis.supporting
        by_student = diagnosis.students
    if not sources.get("active"):
        paper.warnings.append("缺少有效的技能图谱，保留可核对的失误机制。")
    for uid, s in students.items():
        records = {r.question_id: r for r in s.records}
        qids = dict.fromkeys([*records, *by_student.get(uid, {})])
        for qid in qids:
            r = records.get(qid)
            item = by_student.get(uid, {}).get(qid, {})
            raw = selected.get((uid, qid), {})
            imported = raw.get("diagnosis_source") == "import_diagnosis"
            lost = bool(raw.get("diagnosis_is_wrong") if imported else r and r.lost)
            if not r and not imported:
                continue
            if not item and r:
                item = _saved_operations(uid, qid, raw, r, sources)
            invalid = (_needs_review(raw, item) or (r and r.answer_state == "uncertain")
                       or (imported and not raw.get("import_diagnosis_usable")))
            # Zhixue also writes final-score locks. Those locks alone say nothing
            # about a teacher replacing or discarding a step-by-step judgement.
            import_only = (data.session_kind == "zhixue_import" and not imported
                           and not item.get("steps") and not item.get("source"))
            total_only = not import_only and (item.get("availability") == "teacher_total_only"
                          or (raw.get("teacher_final_revision") is not None and not imported and not item.get("source")))
            mechanisms = []
            if r and lost and not invalid and not total_only and not imported:
                mechanisms = confirmed_steps(r, history.get(qid, {}).get(uid, ()))
            events = _item_events(paper, uid, qid, item, mechanisms, titles.get(qid, {}),
                                  sources, raw, lost)
            if invalid:
                events = [{**event, "state": "uncertain", "basis": "待复核", "kind": "", "pattern": ""}
                          for event in events if event["skill"]]
            # The personal report needs the scoring breakdown behind these same
            # decisions. Keep it out of the shared cause index and its digest.
            if report_items is not None and item and not invalid and not total_only:
                report_items[uid, qid] = item
            # 只给本次个人分析读取有效步骤，沿用历史细则的步骤映射，不把作答放入共享缓存。
            if on_record and r and raw and not invalid and not total_only:
                steps = {step["step_id"]: sources.get("records", {}).get((uid, qid, step["step_id"]), {}).get("record", {})
                         for step in item.get("steps", ())}
                on_record(s, r, item, steps, raw)
            paper.events.extend(events)
            # 三种作答状态只参与错误类型查阅，不进入独立步骤、已归因或评分统计。
            for entry in mechanisms:
                if entry["mechanism"] in _STATES and not invalid and not total_only:
                    paper.answer_states.append(_row(
                        paper, uid, qid, "mechanism", kind=entry["mechanism"],
                        step=entry.get("step_id") or "", goal=entry.get("step_goal") or "",
                        note=entry.get("manifestation") or "", ink=_text(entry.get("student_evidence"))))
            unresolved = next((e for e in events if e["state"] == "method"), None)
            if unresolved:
                paper.methods.append(dict(uid=uid, q=qid, reason=unresolved["basis"],
                                          image=unresolved["image"], ink=unresolved["ink"],
                                          note=unresolved["note"], goal=unresolved["goal"]))
            stats = paper.coverage
            stats["items"] += 1
            stats["scan"] += int(uid in scans)
            stats["card"] += int(bool(raw.get("diagnosis_evidence_url")))
            stats["steps"] += int(bool(item.get("steps")))
            if item.get("steps"):
                paper.with_steps.add(uid)
            stats["resolved"] += int(any(e["skill"] for e in events))
            stats["lost"] += int(any(e["skill"] and e["state"] == LOST for e in events))
            stats["done"] += int(any(e["state"] == DONE for e in events))
            known = any(e["kind"] for e in events)
            stats["known"] += int(known)
            if not any(e["skill"] and e["state"] in (LOST, DONE) for e in events):
                blocker = ("review" if invalid else "import_only" if import_only else
                           "total" if total_only else "no_steps" if not item.get("steps")
                           else "no_target" if not any(e["skill"] for e in events) else "unverified")
                stats[blocker] += 1
            if lost and not known:
                kinds = {r["mechanism"] for r in mechanisms}
                reason = ("待核对" if invalid else "导入成绩，暂无过程诊断" if import_only else
                          "教师仅改总分" if total_only else
                          BLANK if BLANK in kinds or any(e["state"] == "blank" for e in events) else
                          "做了一半没做完" if "做了一半没做完" in kinds else
                          "受前一步影响" if any(e["state"] == "carried" for e in events) else
                          "消元方法待核对" if unresolved else
                          "仅确认本步失分" if any(e["state"] == LOST for e in events) else
                          "步骤无法唯一对应" if item.get("steps") else "缺少逐步记录" if not r or not r.scoring_steps else UNKNOWN)
                paper.missing.append(dict(uid=uid, q=qid, reason=reason,
                                          image=raw.get("diagnosis_evidence_url") or ""))
    return paper
