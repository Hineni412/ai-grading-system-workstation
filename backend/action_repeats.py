"""同一个人的操作证据。场次和小问共同定位一次作答，不从教材顺序推测发生时间。"""
from collections import Counter, defaultdict

from backend.error_causes import BLANK, UNKNOWN, mechanism_of
from question_bank.taxonomy.key_step_aspects import ASPECTS
from question_bank.taxonomy.key_step_prerequisites import describe, prerequisites


# 只在错因分析中使用。短码随题变化，标准细项名在所属技能内唯一。
_ASPECTS = {f"aspect:{parent}:{name}": (parent, name)
            for parent, parts in ASPECTS.items() for name, _ in parts}

# 只在已核实的操作上共用跨册统计身份，原评分目标、来源和图谱映射保持不变。
_SHARED = {
    "sk_bnu24_math_g8_upper_1_1_106": "aspect:sk_bnu24_math_g7_upper_4_1_201:线段和差",
    "sk_bnu24_math_g8_upper_7_3_201": "aspect:sk_bnu24_math_g7_lower_2_2_101:角关系判平行",
    "sk_bnu24_math_g8_upper_7_3_202": "sk_bnu24_math_g7_lower_2_3_101",
    "sk_bnu24_math_g8_upper_2_2_105": "sk_bnu24_math_g7_upper_2_1_206",
    "aspect:sk_bnu24_math_g8_upper_5_2_203:写出完整解": "sk_bnu24_math_g8_upper_5_2_207",
}


def repeat_key(key, kind, confirmed):
    if not confirmed or mechanism_of(kind) in {"缺少推理依据或前提", "跳步/省略关键过程", "书写/作图不规范"}:
        return key
    return _SHARED.get(key, key)


def event_action(event):
    return repeat_key(event["skill"], event["kind"], event.get("action_confirmed"))


def aspect_key(check):
    key = f"aspect:{check.get('stable_key')}:{check.get('aspect')}"
    return key if key in _ASPECTS else None


def aspect_parent(key):
    return _ASPECTS[key][0] if key in _ASPECTS else None


def describe_action(key):
    if key not in _ASPECTS:
        return describe(key)
    parent, name = _ASPECTS[key]
    _, volume, chapter = describe(parent)
    return "细项·" + name, volume, chapter


def verified_aspects(step):
    """已核实的细项单独计次。只认标准组合，未做完可以有笔迹证据，但不算具体机制。"""
    if (step.get("teacher_step") or step.get("process_unconfirmed") or step.get("carried_error_from")
            or step.get("state") not in ("met", "independent") or step.get("learning_impact") == "unknown"):
        return {}
    result = {}
    for check in step.get("aspect_checks") or ():
        if not isinstance(check, dict):
            continue
        key = aspect_key(check)
        if not key:
            continue
        state = check.get("state")
        if state == "independent" and (step["state"] != state or step.get("mechanism") in (BLANK, UNKNOWN)):
            continue
        if state not in ("met", "independent") or result.get(key, state) != state:
            state = "uncertain"
        result[key] = state
    return result


def confirmed_mechanism(kind):
    """与成绩中心一致。空白、未做完、仅见结果都不是明确失误机制。"""
    value = mechanism_of(kind)
    return "" if value in {BLANK, UNKNOWN, "做了一半没做完"} else value


def summarize(attempts):
    """同一学生按动作跨场统计。第六项只证明动作本身，不替它指定机制。"""
    by_item = defaultdict(set)
    verified = set()
    for exam, qid, action, state, kind, *proof in attempts:
        if action and state in {"met", "independent", "conflict"}:
            item = action, exam, qid
            by_item[item].add((state, confirmed_mechanism(kind) if state == "independent" else ""))
            if state == "independent" and not kind and proof and proof[0] is True:
                verified.add(item)
    seen, losses = defaultdict(set), defaultdict(dict)
    for (action, exam, qid), values in by_item.items():
        if len(values) != 1:
            continue
        state, kind = next(iter(values))
        if state == "conflict":
            continue
        seen[action].add((exam, qid))
        if state == "independent" and (kind or (action, exam, qid) in verified):
            losses[action][exam, qid] = kind
    return {key: dict(observed=len(seen[key]), errors=len(items), exams=len({e for e, _ in items}),
                      items=items) for key, items in losses.items()}


def evidence(papers, uid):
    """只读原操作行。评分目标下为方便查看而复制的行不能增加次数。"""
    return [event for paper in papers for event in paper.events if event["uid"] == uid and event["skill"]]


def series(events):
    return summarize((e["exam"], e["q"], event_action(e), e["state"], e["kind"], e.get("action_confirmed"))
                     for e in events)


def foundations(papers, uid, axis, subject):
    """只从本人有证据的步骤出发，在各场作答中查同一动作和机制。"""
    rows = evidence(papers, uid)
    totals = series(rows)
    related = set()
    for row in rows:
        if row[axis] == subject or (axis == "skill" and subject in (row.get("performance"), row.get("context_skill"))):
            key = event_action(row)
            if (row["state"] == "independent" and key in totals
                    and (row["exam"], row["q"]) in totals[key]["items"]):
                related.add(key)
    cases = []
    for key, count in totals.items():
        if key not in related:
            continue
        name, volume, _ = describe_action(key)
        kinds = Counter(kind for kind in count["items"].values() if kind)
        breakdown = [{"kind": kind, "errors": n} for kind, n in sorted(kinds.items(), key=lambda p: (-p[1], p[0]))]
        single = len(kinds) == 1 and sum(kinds.values()) == count["errors"]
        cases.append(dict(key=key, name=name, volume=volume, kind=next(iter(kinds)) if single else "",
                          mechanisms=breakdown, pattern="",
                          observed=count["observed"], errors=count["errors"], exams=count["exams"]))
    cases.sort(key=lambda x: (-x["exams"], -x["errors"], x["kind"], x["key"]))
    # 评分目标本身出现了失误，不代表已找到它的基础动作。
    hints = axis == "skill" and not any(c["key"] != subject for c in cases)
    return cases, _candidates(rows, subject) if hints else []


def _candidates(rows, subject):
    """只提示多个不同步骤共同依赖、尚无作答证据的直接先修，不生成失分。"""
    seen = {e["skill"] for e in rows if e["state"] in {"met", "independent", "conflict"}}
    roots = defaultdict(set)
    for e in rows:
        if (e["state"] == "independent" and e.get("method_loss") and not e["pattern"]
                and confirmed_mechanism(e["kind"])):
            roots[e["skill"]].add((e["exam"], e["q"]))
    if subject not in roots:
        return []
    candidates = set(prerequisites(subject)) - seen
    common = set()
    for other, units in roots.items():
        if other != subject and len(units | roots[subject]) >= 2:
            common.update(candidates.intersection(prerequisites(other)))
    return [dict(key=key, name=describe(key)[0], volume=describe(key)[1])
            for key in sorted(common) if 0 < describe(key)[1] < describe(subject)[1]][:3]
