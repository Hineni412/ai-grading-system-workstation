"""Error-card assembly for a lesson source deck.

Reads only in-memory scope data prepared by deck.py; no writes, no model calls.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256

from backend.step_annotations import ISSUE_STATES, step_note
from backend.error_patterns import is_blank_answer, normalize_option_answer, normalize_wrong_answer
from backend.reporting.analysis_report_exporter import _report_inline_math

REAL_CAUSE_KINDS = {"error", "process", "carry_forward"}
CAUSE_SOURCE = {"error": "整理错因", "process": "整理错因", "carry_forward": "前问延续"}

ITEM_SKIP_AT = 0.60        # 小问得分率 ≥ 60% → 不讲
ITEM_BRIEF_BELOW = 0.55    # 55–60% → 略讲，<55% → 精讲；无得分率按略讲
FREQUENT_LIMIT = 3
UNUSABLE_ANSWERS = {"blank", "blank_or_no_valid_work", "discarded_only", "uncertain", "unreadable"}


def item_tier(rate):
    if rate is None:
        return "略讲"
    if rate >= ITEM_SKIP_AT:
        return "不讲"
    if rate >= ITEM_BRIEF_BELOW:
        return "略讲"
    return "精讲"


def _samples(sids, records, label_of, preferred_keys, limit=6):
    """lost>0 且有原卷截图的作答样本；教师确认优先，再按得分高者优先。"""
    out = []
    for sid in sids:
        rec = records.get(sid)
        if not rec or rec["crop"] is None or not rec["lost"]:
            continue
        out.append({"key": rec["key"], "label": label_of(sid), "crop": rec["crop"],
                    "score": rec["score"], "max": rec["max"],
                    "_teacher": bool(rec["teacher"])})
    out.sort(key=lambda s: (not s["_teacher"], -float(s["score"] or 0)))
    kept = out[:limit] + [s for s in out[limit:] if s["key"] in preferred_keys]
    for s in kept:
        s.pop("_teacher")
    return kept


def classroom_wrong_answers(page, records, label_of, *, choice, objective, canonical):
    """Rank observed wrong answers within one scoring item and class scope."""
    causes = [(cause, {sid for entry in cause.get("evidence") or ()
                       for sid in entry.get("student_ids") or ()})
              for cause in page.get("causes") or ()]
    unusable = {sid for cause, members in causes
                if cause.get("kind") == "response_state" for sid in members}
    needs_review = {sid for cause, members in causes
                    if cause.get("kind") == "review" for sid in members}
    observed = {
        sid: rec["answer"] for sid, rec in records.items()
        if rec["lost"] and sid not in unusable and rec["answer_state"] not in UNUSABLE_ANSWERS
        and (sid not in needs_review or (objective and rec["answer_state"] == "clear"))
        and not is_blank_answer(rec["answer"])
        and (not choice or normalize_option_answer(rec["answer"]))
    }
    ranked = []
    classified = set()

    def add(members, title=""):
        members = sorted(members & observed.keys())
        if not members:
            return
        classified.update(members)
        counts = Counter(observed[sid] for sid in members)
        answer = min(counts, key=lambda text: (-counts[text], len(text), text))
        ranked.append((members, normalize_option_answer(answer) if choice else answer, title))

    distribution = page.get("answer_distribution")
    if distribution:
        for group in distribution["groups"]:
            members = set(group["student_ids"])
            if group.get("blank") or group.get("matches_answer"):
                classified.update(members)
            else:
                add(members)
    elif not objective:
        for cause, members in causes:
            if cause.get("kind") in REAL_CAUSE_KINDS:
                add(members, title=cause["reason"])

    # Without a saved grouping, only combine responses whose observed answers
    # match. Keep long written responses intact when comparing them.
    answers = defaultdict(set)
    if choice:
        canonical = normalize_option_answer(canonical)
    elif objective:
        canonical = normalize_wrong_answer(canonical)
    for sid, answer in observed.items():
        if sid in classified:
            continue
        if choice:
            key = normalize_option_answer(answer)
        elif objective:
            key = normalize_wrong_answer(answer)
        else:
            key = "".join(answer.split())
        if key and (not objective or key != canonical):
            answers[key].add(sid)
    for members in answers.values():
        add(members)

    ranked.sort(key=lambda group: (-len(group[0]), group[1], group[2]))
    frequent, other = [], []
    for members, answer, title in ranked:
        group = {"answer_html": _report_inline_math(answer), "count": len(members), "student_ids": members}
        if title:
            group["title"] = title
        if len(members) < 2 or len(frequent) >= FREQUENT_LIMIT:
            other.append(group)
            continue
        if not choice:
            # A sample must belong to this group and show the response printed
            # beside it. If its original is unavailable, the transcript stays.
            matching = [sid for sid in members if observed[sid] == answer]
            samples = _samples(matching, records, label_of, (), limit=1)
            if samples:
                group["sample"] = samples[0]
        frequent.append(group)
    return {"frequent": frequent, "other": other}


def attach_classroom_evidence(item, *, page, records, diagnosis, label_of, preferred_keys):
    """Read current final-score evidence for the diagnosis and anonymous sample picker."""
    steps = [step for part in item["parts"] for step in part["steps"]]
    by_step = {step["id"]: (index, step) for index, step in enumerate(steps, 1)}
    first = defaultdict(list)
    item["lost_students"] = [sid for sid, record in records.items() if record["lost"]]
    evidence = {}
    for sid, record in records.items():
        cell = (diagnosis.get(sid) or {}).get(item["id"]) or {}
        evidence[sid] = entries = {str(e["step_id"]): e for e in cell.get("steps", ())
                                   if str(e["step_id"]) in by_step}
        if not 0 < record["score"] < record["max"] or record["answer_state"] in UNUSABLE_ANSWERS:
            continue
        for step_id in by_step:
            state = (entries.get(step_id) or {}).get("state")
            if state == "independent":
                first[step_id].append(sid)
                break
            if state != "met":
                break
    for step_id, (_, step) in by_step.items():
        step["first_loss_students"] = first[step_id]

    # 单题讲评标题只描述本题。跨题分组与通病名单共用固定机制。
    topics = {}
    for title, members in page.get("mechanism_members", {}).items():
        key = "cause-" + sha256(title.encode()).hexdigest()[:20]
        topics[key] = dict(key=key, kind="cause", title=title, student_ids=members)
    for step in steps:
        for target in step.get("keys") or ():
            key = "step-" + sha256(target["key"].encode()).hexdigest()[:20]
            topics.setdefault(key, dict(key=key, kind="step", title=target["name"], student_ids=[]))
    item["topics"] = list(topics.values())

    preferred = set(preferred_keys)
    relevant = {sid for cause in page.get("causes", ())
                if item.get("distribution") is None and cause.get("kind") in {"error", "process"} and cause.get("reason")
                for entry in cause.get("evidence") or () for sid in entry.get("student_ids") or ()}
    frequent = {sid for group in item["wrong_answers"]["frequent"] for sid in group["student_ids"]}
    wrong, comparison = [], []
    for sid, record in records.items():
        if not record["key"] or record["max"] <= 0 or not record["crop"]:
            continue
        answer = record["answer"] if record["answer_state"] not in UNUSABLE_ANSWERS else ""
        alternative = record["alternative"] and record["score"] >= record["max"] / 2
        marks = []
        for step_id, e in evidence[sid].items():
            index, _ = by_step[step_id]
            if e.get("state") not in ISSUE_STATES:
                continue
            marks.append(dict(step=index, box=e.get("box"), brief=step_note(e),
                              tone="warning" if e["state"] == "uncertain" else "danger"))
        sample = dict(key=record["key"], label=label_of(sid), score=record["score"], max=record["max"],
                      answer_html=_report_inline_math(answer), marks=marks, alternative=alternative)
        score_key = (not record["teacher"], -record["score"])
        if record["lost"] and record["answer_state"] not in UNUSABLE_ANSWERS:
            wrong.append(((sid not in frequent, sid not in relevant, *score_key), sample))
        if (not record["lost"] or alternative) and record["answer_state"] not in UNUSABLE_ANSWERS:
            comparison.append(((not alternative, record["lost"], *score_key), sample))
    item["lesson_samples"] = {}
    for name, pool in (("wrong", wrong), ("comparison", comparison)):
        ordered = [sample for _, sample in sorted(pool, key=lambda row: row[0])]
        item["lesson_samples"][name] = ordered[:12] + [s for s in ordered[12:] if s["key"] in preferred]


def _card(card_id, *, source, predicted, title, category="", count=None,
          denominator=None, details=(), transcript_html="", fix_html="",
          samples=(), included=False):
    return {
        "id": card_id, "source": source, "predicted": bool(predicted),
        "title": title, "category": category or "", "count": count,
        "denominator": denominator, "details": list(details),
        "transcript_html": transcript_html, "fix_html": fix_html,
        "samples": list(samples), "included": bool(included), "focus": None,
    }


def _cause_transcript(cause):
    """Representative transcript: the evidence group with most students
    (teacher-confirmed breaks ties), not the first/teacher entry."""
    entries = [e for e in cause.get("evidence") or ()
               if str(e.get("student_answer") or "").strip()]
    if not entries:
        return "", set()
    entries.sort(key=lambda e: (-len(e.get("student_ids") or []),
                                0 if e.get("teacher_confirmed") else 1))
    picked = entries[0]
    return (_report_inline_math(str(picked.get("student_answer") or "")),
            set(picked.get("student_ids") or ()))


def attach_error_cards(item, ctx):
    """Populate step errors / errors_unplaced / blank_line / crop_pool in place."""
    steps = [step for part in item["parts"] for step in part["steps"]]
    step_ids = {step["id"] for step in steps}
    by_step = {step["id"]: step for step in steps}
    records = ctx["records"]          # sid -> {key,score,max,lost,teacher,crop}
    denominator = sum(1 for r in records.values() if r["lost"])
    item["errors_unplaced"] = []

    # 1) 整理错因 → real cards at the first existing step, else item level.
    preferred = ctx.get("preferred_keys", ())
    blank_line = {"blank": 0, "review": 0}
    for index, cause in enumerate(ctx["qpage"].get("causes") or ()):
        kind = cause.get("kind") or ""
        if kind == "response_state":
            blank_line["blank"] += int(cause.get("count") or 0)
            continue
        if kind == "review":
            blank_line["review"] += int(cause.get("count") or 0)
            continue
        if ctx["objective"] or kind not in REAL_CAUSE_KINDS:
            continue
        sids = {sid for e in cause.get("evidence") or () for sid in e.get("student_ids") or ()}
        target = next((s for s in (cause.get("step_ids") or ()) if str(s) in step_ids), None)
        # 单步评分项（选择/填空及单步解答）的整题错因落到唯一的那一步。
        if target is None and len(steps) == 1:
            target = steps[0]["id"]
        details = [str(m.get("description") or "")
                   for m in (cause.get("manifestations") or [])[:2]
                   if str(m.get("description") or "").strip()]
        step = by_step.get(str(target)) if target is not None else None
        # 落在步骤上的卡不显示订正——该步随后的讲解承担订正；整题层面卡的订正为完整答案。
        fix = "" if step is not None else item["answer_html"]
        transcript_html, picked_sids = _cause_transcript(cause)
        card = _card(
            f"{item['id']}::{target or 'unplaced'}::cause{index}",
            source=CAUSE_SOURCE.get(kind, "整理错因"), predicted=False,
            title=str(cause.get("reason") or "未命名错因"),
            category=str(cause.get("category") or ""),
            count=cause.get("count"), denominator=denominator,
            details=details, transcript_html=transcript_html,
            fix_html=fix,
            samples=_samples(sorted(sids), records, ctx["label_of"], preferred))
        if picked_sids:
            # 代表错答组的学生样本排前，教师确认顺序在其后保持不变。
            labels = {ctx["label_of"](s) for s in picked_sids}
            card["samples"].sort(key=lambda s: 0 if s.get("label") in labels else 1)
        if step is not None:
            step["errors"].append(card)
        else:
            item["errors_unplaced"].append(card)

    # 解答题统一消费单题结果或本地降级结果，不另外追加预测卡。
    # 2) 原卷素材池：失分且有截图，按 0 分 / 部分得分分档。
    pool = [rec for rec in
            (dict(records[sid], label=ctx["label_of"](sid)) for sid in records)
            if rec["lost"] and rec["crop"] and rec["key"]]
    item["crop_pool"] = [
        {"key": rec["key"], "label": rec["label"], "crop": rec["crop"],
         "score": rec["score"], "max": rec["max"],
         "band": "zero" if float(rec["score"] or 0) == 0 else "part"}
        for rec in sorted(pool, key=lambda r: (float(r["score"] or 0) != 0,
                                               -float(r["score"] or 0)))]
    item["blank_line"] = blank_line

    # 3) 默认选中按小问分档：精讲取真实卡前 2（第二张需够人数）否则 1 张预测卡；
    #    略讲取真实卡前 1；不讲不选。
    tier = item_tier(item.get("rate"))
    all_errs = [e for p in item["parts"] for s in p["steps"] for e in s["errors"]] \
        + list(item["errors_unplaced"])
    real = sorted((e for e in all_errs if not e.get("predicted")),
                  key=lambda e: -(e.get("count") if e.get("count") is not None else -1))
    chosen = []
    if tier == "精讲":
        if real:
            chosen.append(real[0])
            if len(real) > 1 and real[1].get("count") is not None and \
                    real[1]["count"] >= max(3, (item.get("lost") or 0) / 3):
                chosen.append(real[1])
        else:
            pred = next((e for e in all_errs if e.get("predicted")), None)
            if pred is not None:
                chosen.append(pred)
    elif tier == "略讲" and real:
        chosen.append(real[0])
    keep = {e["id"] for e in chosen}
    for e in all_errs:
        e["included"] = e["id"] in keep
