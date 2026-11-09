"""Error-card assembly for a lesson source deck.

Reads only in-memory scope data prepared by deck.py; no writes, no model calls.
"""
from __future__ import annotations

from backend.reporting.analysis_report_exporter import _report_inline_math

REAL_CAUSE_KINDS = {"error", "process", "carry_forward"}
CAUSE_SOURCE = {"error": "整理错因", "process": "整理错因", "carry_forward": "前问延续"}

ITEM_SKIP_AT = 0.60        # 小问得分率 ≥ 60% → 不讲
ITEM_BRIEF_BELOW = 0.55    # 55–60% → 略讲，<55% → 精讲；无得分率按略讲


def item_tier(rate):
    if rate is None:
        return "略讲"
    if rate >= ITEM_SKIP_AT:
        return "不讲"
    if rate >= ITEM_BRIEF_BELOW:
        return "略讲"
    return "精讲"


def _samples(sids, records, label_of, limit=6):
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
    for s in out[:limit]:
        s.pop("_teacher")
    return out[:limit]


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
    placed_steps = set()
    blank_line = {"blank": 0, "review": 0}
    real_cards = []
    for index, cause in enumerate(ctx["qpage"].get("causes") or ()):
        kind = cause.get("kind") or ""
        if kind == "response_state":
            blank_line["blank"] += int(cause.get("count") or 0)
            continue
        if kind == "review":
            blank_line["review"] += int(cause.get("count") or 0)
            continue
        if kind not in REAL_CAUSE_KINDS:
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
            samples=_samples(sorted(sids), records, ctx["label_of"]))
        if picked_sids:
            # 代表错答组的学生样本排前，教师确认顺序在其后保持不变。
            labels = {ctx["label_of"](s) for s in picked_sids}
            card["samples"].sort(key=lambda s: 0 if s.get("label") in labels else 1)
        if step is not None:
            step["errors"].append(card)
            placed_steps.add(step["id"])
        else:
            item["errors_unplaced"].append(card)
        real_cards.append(card)

    # 2) 批改记录：逐步诊断中独立失分且写明原因的步骤。
    diag_entries = {str(e.get("step_id")): e for e in ctx["diag_entries"]}
    for step in steps:
        if step["errors"]:
            continue
        entry = diag_entries.get(step["id"])
        independent = [sid for sid, cell in ctx["diag_students"].items()
                       for se in (cell.get(item["id"]) or {}).get("steps") or ()
                       if str(se.get("step_id")) == step["id"]
                       and se.get("state") == "independent"
                       and str(se.get("reason") or "").strip()]
        if not independent:
            continue
        reasons = list(dict.fromkeys(
            str(se.get("reason")).strip()
            for sid in independent
            for se in (ctx["diag_students"][sid].get(item["id"]) or {}).get("steps") or ()
            if str(se.get("step_id")) == step["id"] and str(se.get("reason") or "").strip()))
        card = _card(
            f"{item['id']}::{step['id']}::record",
            source="批改记录", predicted=False, title="这一步独立失分",
            count=(entry or {}).get("counts", {}).get("independent") or len(independent),
            denominator=denominator, details=reasons[:3],
            samples=_samples(sorted(set(independent)), records, ctx["label_of"]))
        step["errors"].append(card)
        real_cards.append(card)

    # 3) 预测卡：题库往届/候选步骤错法 + 判定点反例（每步至多 2 张）。
    bank_patterns = ctx["bank_patterns"]
    for step in steps:
        if step["errors"]:
            continue
        eps = {str(p) for p in step.get("evidence_point_ids") or ()}
        predicted = []
        for row in bank_patterns:
            if row.get("trigger_kind") != "step" or str(row.get("trigger_value")) not in eps:
                continue
            predicted.append(_card(
                f"{item['id']}::{step['id']}::bank{row['id']}",
                source="题库往届" if row.get("status") == "confirmed" else "题库候选",
                predicted=True, title=str(row.get("pattern") or ""),
                category=str(row.get("category") or ""), denominator=denominator,
                details=[str(row.get("explanation") or "")]))
            if len(predicted) >= 2:
                break
        for pid in step.get("evidence_point_ids") or ():
            if len(predicted) >= 2:
                break
            for text in (ctx["evidence_points"].get(str(pid)) or {}).get("counterexamples") or ():
                if len(predicted) >= 2:
                    break
                predicted.append(_card(
                    f"{item['id']}::{step['id']}::cex{len(predicted)}",
                    source="判定反例", predicted=True, title=str(text),
                    denominator=denominator))
        step["errors"].extend(predicted)

    # 4) 选择题没有选项分布时：题库选项错法与已存选项诊断 → 预测卡。
    if ctx["is_choice"] and not ctx["has_distribution"]:
        letters = {}
        for row in bank_patterns:
            if row.get("trigger_kind") == "option" and str(row.get("trigger_value") or "").strip():
                letters.setdefault(str(row["trigger_value"]).strip(), []).append(row)
        for letter, rows in sorted(letters.items()):
            row = rows[0]
            item["errors_unplaced"].append(_card(
                f"{item['id']}::opt::{letter}",
                source="题库往届" if row.get("status") == "confirmed" else "题库候选",
                predicted=True, title=f"选 {letter} 的可能原因",
                category=str(row.get("category") or ""), denominator=denominator,
                details=[str(row.get("pattern") or ""),
                         str(row.get("explanation") or "")]))
        for letter, note in sorted((ctx["option_analysis"] or {}).items()):
            if letter in letters or not isinstance(note, dict):
                continue
            detail = "；".join(filter(None, [str(note.get("pattern") or ""),
                                             str(note.get("explanation") or "")]))
            item["errors_unplaced"].append(_card(
                f"{item['id']}::opta::{letter}",
                source="选项分析", predicted=True, title=f"选 {letter} 的可能原因",
                category=str(note.get("category") or ""), denominator=denominator,
                details=[detail] if detail else []))

    # 5) 原卷素材池：失分且有截图，按 0 分 / 部分得分分档。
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

    # 6) 默认选中按小问分档：精讲取真实卡前 2（第二张需够人数）否则 1 张预测卡；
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
