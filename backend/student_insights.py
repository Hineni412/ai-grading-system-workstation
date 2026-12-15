"""看学生页的六维对照和补练建议。全部从已有成绩与评分证据计算。"""
from collections import Counter, defaultdict
from statistics import fmean

from backend.error_causes import PORTRAIT_DIMENSIONS, clean_cause_text

# 教学提示阈值，非统计显著性。只在同一班同一场内寻找相近学生，不向其他班借样本。
_LEVEL_WINDOW = .12
_MIN_PEERS = 5
_MIN_ITEMS = 8
_GAP = 6
_MECHANISMS = {name for names in PORTRAIT_DIMENSIONS.values() for name in names}


def comparisons(exams, uid):
    """先逐项对照，再按学生的考查项汇总。排除本人、缺考和该项没有维度证据的同学。"""
    own = exams[uid]
    result = defaultdict(list)
    if not own.classroom or own.level is None:
        return result
    nearby = [peer for other, peer in exams.items()
              if other != uid and peer.classroom == own.classroom and peer.level is not None
              and abs(peer.level - own.level) <= _LEVEL_WINDOW + 1e-9]
    # 一道题共同考查多维时均分权重。使用全班这一题的维度并集，避免错题因只定位到一维而权重变大。
    subjects = defaultdict(set)
    for peer in exams.values():
        if peer.classroom == own.classroom:
            for question, dim in peer.outcomes:
                if dim != "过程与规范":
                    subjects[question].add(dim)
    for item, value in own.outcomes.items():
        matches = [p.outcomes[item] for p in nearby if item in p.outcomes]
        if len(matches) >= _MIN_PEERS:
            qid, dim = item
            weight = 1 if dim == "过程与规范" else 1 / len(subjects[qid])
            result[dim].append((value, fmean(matches), weight))
    return result


def compare_dimensions(view, comparison_sets):
    """差值以百分点表示，保留原达成率。缺少参照不等于持平，单场仅呈现差值。"""
    dimensions = view["dimensions"]
    for d in dimensions:
        groups = [items[d["dimension"]] for items in comparison_sets if items.get(d["dimension"])]
        pairs = [pair for group in groups for pair in group]
        count = len(pairs)
        weight = sum(w for _, _, w in pairs)
        own = round(100 * sum(v*w for v, _, w in pairs) / weight, 1) if pairs else None
        expected = round(100 * sum(p*w for _, p, w in pairs) / weight, 1) if pairs else None
        gap = round(own - expected, 1) if count >= 3 else None
        # 少量题不能支撑长期判断。每场至少两项才参与方向核对。
        changes = [sum((v-p)*w for v, p, w in group) for group in groups if len(group) >= 2]
        status = "limited"
        if count >= _MIN_ITEMS and len(changes) >= 2:
            status = "mixed"
            same = sum(x * gap > 1e-9 for x in changes)
            if abs(gap) >= _GAP and same * 3 >= len(changes) * 2:
                status = "strong" if gap > 0 else "weak"
        d["comparison"] = {"count": count, "exams": len(groups), "own": own, "expected": expected,
                           "gap": gap, "status": status}

    def priority(i):
        match = dimensions[i]["comparison"]
        rank = {"weak": 0, "strong": 1, "mixed": 2, "limited": 3}
        return rank[match["status"]], match["gap"] is None, -abs(match["gap"] or 0)

    view["focus_index"] = min(range(len(dimensions)), key=priority)
    if not view["session_count"]:
        return
    remarks = []
    for state, label in (("weak", "相对薄弱"), ("strong", "相对较好")):
        names = [d["dimension"] for d in dimensions if d["comparison"]["status"] == state]
        if names:
            remarks.append("、".join(names) + label)
    view["summary"] = "，".join(remarks) or (
        "单场仅看本场差值，暂不判断长期强弱。" if view["session_count"] == 1 else
        "暂无持续明显的强弱差异。" if any(d["comparison"]["status"] == "mixed" for d in dimensions)
        else "可对照的评分项或场次不足，暂不判断强弱。")


def _step_events(diagnosis, uid, exam):
    """只按当前学生、当前小问和同一评分步的原错因匹配补标，绝不从先修或同名分类推断。"""
    from backend.step_trace import PROCESS_ERRORS, trace_targets

    causes = defaultdict(set)
    for row in exam.rows:
        if row.get("step_id") and row["mechanism"] in _MECHANISMS:
            causes[str(row["question_id"]), str(row["step_id"]), row["manifestation"]].add(row["mechanism"])
    for question, item in diagnosis.students.get(uid, {}).items():
        # 同一小问多步涉及同一技能，独立失分优先。证据不全时不能凭部分完成断言改善。
        entries = {}
        for step in item.get("steps", ()):
            direct = step.get("key_steps") or ()
            for t in trace_targets(step):
                if not t["key"].startswith("sk_") or (not t.get("from_process") and len(direct) != 1):
                    continue
                entry = entries.setdefault(t["key"], {
                    "name": t["name"], "lost": False, "unclear": False, "causes": set()})
                if step.get("process_unconfirmed") or step["state"] not in ("met", "independent"):
                    entry["unclear"] = True
                elif step["state"] == "independent":
                    entry["lost"] = True
                    if t.get("from_process"):
                        if cause := PROCESS_ERRORS.get(t["key"]):
                            entry["causes"].add(cause)
                    else:
                        reason = clean_cause_text(step.get("reason"))
                        found = causes.get((str(question), str(step["step_id"]), reason))
                        if reason and found and len(found) == 1:
                            entry["causes"].update(found)
        for key, entry in entries.items():
            if entry["lost"] or not entry["unclear"]:
                yield key, entry["name"], {
                    "session_id": exam.session_id, "session_name": exam.session_name,
                    "question_id": str(question), "lost": entry["lost"], "causes": sorted(entry["causes"]),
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


def inspector_profile(db, reports_dir, sessions, uid, data_root):
    from backend.learning_portrait import ExamReader, profile
    from backend.step_diagnosis import build_session_step_diagnosis

    reader = ExamReader(db, reports_dir, data_root)
    personal, evidence, comparisons_by_exam, single = [], [], [], {}
    with reader.stack:
        for sid, name in sessions.items():
            exams, _, _ = reader.read(sid, name)
            exam = exams.get(uid)
            view = profile(uid, [exam] if exam else [])
            matched, events = {}, []
            if exam:
                personal.append(exam)
                matched = comparisons(exams, uid)
                comparisons_by_exam.append(matched)
                if reader.path:
                    diagnosis = build_session_step_diagnosis(
                        db, sid, student_ids=sorted(exams), question_bank_path=reader.path,
                        use_saved_step_history=True)
                    events = list(_step_events(diagnosis, uid, exam))
                    evidence.extend(events)
            compare_dimensions(view, [matched])
            view["practice"] = practice_items(events)
            single[str(sid)] = {k: v for k, v in view.items() if k not in {"student_id", "spectrum", "timelines"}}
    result = profile(uid, personal)
    compare_dimensions(result, comparisons_by_exam)
    result.update(practice=practice_items(evidence), session_views=single,
                  sessions=[{"session_id": sid, "session_name": name} for sid, name in sessions.items()])
    return result
