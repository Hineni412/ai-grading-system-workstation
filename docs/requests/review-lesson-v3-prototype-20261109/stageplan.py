"""Prototype stage plans: turn a deck item + bank content into reveal stages.

Stage dicts are JSON-safe; player_dom.js renders them by ``kind``.
``tag`` carries the item label (shown once, on the item's first stage) for
multi-item cards.
"""
from __future__ import annotations

import html
import re

from backend.review_lessons.deck import CHOICE_KINDS, FILL_KINDS

esc = lambda v: html.escape(str(v or ""), quote=True)

TIER_RANK = {"不讲": 0, "略讲": 1, "精讲": 2}


def item_tier(rate):
    if rate is None:
        return "略讲"
    if rate >= 0.70:
        return "不讲"
    if rate >= 0.55:
        return "略讲"
    return "精讲"


def card_tier(item_tiers):
    return max(item_tiers, key=lambda t: TIER_RANK[t]) if item_tiers else "略讲"


def _norm_anchor(html_frag: str) -> str:
    text = re.sub(r"<[^>]+>", "", str(html_frag or ""))
    text = re.sub(r"\[\[IMAGE:[^\]]*\]\]", "", text)
    text = re.sub(r"\s+", "", text)
    for a, b in (("＝", "="), ("﹣", "-"), ("−", "-"), ("－", "-"),
                 ("（", "("), ("）", ")"), ("，", ","), ("；", ";"), ("：", ":"),
                 ("＋", "+"), ("×", "*"), ("·", "*"), ("⋅", "*"),
                 ("¹", "1"), ("²", "2"), ("³", "3"), ("⁴", "4")):
        text = text.replace(a, b)
    # ^/_ wrappers come from sup/sub conversion in rendered fallback text;
    # strip them so they carry no matching signal either.
    text = text.replace("_", "").replace("^", "")
    # Parentheses carry no matching signal (bank linearizes (AD+6)2 and 9(dm)
    # differently from deck anchors); drop them on both sides.
    return text.replace("(", "").replace(")", "")


def align_groups(steps: list[dict], blocks: list[dict],
                 text_of) -> tuple[list[dict] | None, list[bool]]:
    """Group deck steps with answer-block ranges via normalized anchor match.

    A matched step closes a group = pending unmatched steps + itself, covering
    blocks from the cursor through its match. Leftover pending steps join the
    final group (with remaining blocks, or appended to the last group when no
    blocks remain). Returns (groups, matched-flags); groups is None when no
    step matched at all.
    """
    norms = [_norm_anchor(text_of(b)) for b in blocks]
    groups: list[dict] = []
    pending: list[int] = []
    matched = [False] * len(steps)
    cursor = 0
    for si, step in enumerate(steps):
        anchors = [a for a in (_norm_anchor(r) for r in step.get("results_html") or ()) if a]
        found = -1
        if anchors:
            for bi in range(cursor, len(blocks)):
                if any(a in norms[bi] for a in anchors):
                    found = bi
                    break
        if found < 0:
            pending.append(si)
            continue
        matched[si] = True
        groups.append({"steps": pending + [si],
                       "blocks": list(range(cursor, found + 1))})
        pending, cursor = [], found + 1
    if pending:
        if cursor < len(blocks):
            groups.append({"steps": pending,
                           "blocks": list(range(cursor, len(blocks)))})
        elif groups:
            groups[-1]["steps"] += pending
    return (groups if any(matched) else None), matched


def regroup_distribution(dist: dict | None) -> dict | None:
    """correct + top5 wrong + 其他 + blank bars."""
    if not dist or not dist.get("groups"):
        return None
    groups = dist["groups"]
    wrong = sorted((g for g in groups if not g.get("blank")),
                   key=lambda g: -int(g.get("count") or 0))
    blank = [g for g in groups if g.get("blank")]
    rows = [{"label": dist.get("answer_html") or "", "count": int(dist.get("correct") or 0),
             "cls": "lp-dist-correct", "note": None}]
    for g in wrong[:5]:
        note = g.get("note") or {}
        note_html = None
        if note.get("pattern") or note.get("explanation"):
            note_html = esc(note.get("pattern") or "") + \
                (f"<small>{esc(note.get('explanation'))}</small>"
                 if note.get("explanation") else "")
        rows.append({"label": g.get("answer_html") or esc(g.get("answer") or ""),
                     "count": int(g.get("count") or 0), "cls": "lp-dist-wrong",
                     "note": note_html})
    rest = wrong[5:]
    if rest:
        n = sum(int(g.get("count") or 0) for g in rest)
        rows.append({"label": f"其他 {len(rest)} 种答案", "count": n,
                     "cls": "lp-dist-other", "note": None})
    if blank:
        n = sum(int(g.get("count") or 0) for g in blank)
        rows.append({"label": blank[0].get("answer_html") or "（空白）", "count": n,
                     "cls": "lp-dist-blank", "note": None})
    return {"total": int(dist.get("total") or 1), "rows": rows}


def _step_errors(step: dict) -> list[dict]:
    return [e for e in step.get("errors") or () if e.get("included")]


def _unplaced_errors(item: dict) -> list[dict]:
    return [e for e in item.get("errors_unplaced") or () if e.get("included")]


def _all_errors(item: dict) -> list[dict]:
    out = []
    for part in item.get("parts") or ():
        for step in part.get("steps") or ():
            out.extend(_step_errors(step))
    out.extend(_unplaced_errors(item))
    return out


def _err_stages(ec: dict) -> list[dict]:
    if ec.get("predicted"):
        return [{"kind": "errpred", "error": ec}]
    return [{"kind": "error", "error": ec}, {"kind": "errdetail", "error": ec}]


def _formal_explain_html(step: dict) -> str:
    parts = []
    if step.get("task_html"):
        parts.append(f'<div class="lp-task">{step["task_html"]}</div>')
    for r in step.get("results_html") or ():
        parts.append(f'<div class="lp-result-line">{r}</div>')
    return "".join(parts)


def _step_title(step: dict, index: int) -> str:
    names = "、".join(str(t.get("name") or "") for t in step.get("keys") or ()
                     if t.get("name"))
    return f"关键步骤：{names}" if names else f"第 {index} 步"


def choose_error_cards(item: dict, tier: str) -> None:
    """Set ec['included'] per prototype defaults (mutates the error cards)."""
    all_errs = []
    for part in item.get("parts") or ():
        for step in part.get("steps") or ():
            all_errs.extend(step.get("errors") or ())
    all_errs.extend(item.get("errors_unplaced") or ())
    real = sorted((e for e in all_errs if not e.get("predicted")),
                  key=lambda e: -(e.get("count") if e.get("count") is not None else -1))
    chosen: list[dict] = []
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


def item_stages(item: dict, tier: str, bank: dict | None, multi_item: bool) -> tuple[list[dict], dict]:
    """Emit the reveal-stage list for one expanded item.

    bank: {"entry", "fenxi", "jieda", "sliced_failed", "align"} or None.
    """
    stages: list[dict] = []
    info = {"fallback": False, "reason": "", "matched": 0, "total": 0}
    tag = (item.get("_tag") or item.get("label") or "") if multi_item else ""
    is_obj = item.get("kind") in CHOICE_KINDS | FILL_KINDS
    entry = (bank or {}).get("entry")

    def bank_html(blocks):
        from bank_content import section_html
        return section_html(entry, blocks) if blocks else ""

    have_bank = bool(entry) and bool((bank or {}).get("jieda"))

    dist = regroup_distribution(item.get("distribution"))
    if dist:
        stages.append({"kind": "dist", "dist": dist})

    if tier == "精讲":
        if is_obj:
            flat = [(p, s) for p in item.get("parts") or () for s in p.get("steps") or ()]
            if flat:
                stages.append({"kind": "prompt", "title": "想一想",
                               "html": flat[0][1].get("prompt_html") or "先说出答案，再说理由。"})
            for _p, step in flat:
                for ec in _step_errors(step):
                    stages.extend(_err_stages(ec))
            if have_bank:
                fenxi = bank_html(bank.get("fenxi"))
                if fenxi:
                    stages.append({"kind": "explain", "title": "思路", "html": fenxi})
                stages.append({"kind": "explain", "title": "讲解",
                               "html": bank_html(bank.get("jieda"))})
            else:
                info["fallback"] = True
                info["reason"] = "题库无客观题解析" if entry else "无题库关联"
                for _p, step in flat:
                    stages.append({"kind": "explain", "title": "讲解",
                                   "html": _formal_explain_html(step)})
        else:
            parts = item.get("parts") or []
            flat = [(p, s) for p in parts for s in p.get("steps") or ()]
            groups, matched = (bank or {}).get("align") or (None, None)
            aligned = have_bank and matched is not None
            if aligned:
                info["matched"] = sum(1 for m in matched if m)
                info["total"] = len(matched)
            if not aligned:
                info["fallback"] = True
                if not entry:
                    info["reason"] = "无题库关联"
                elif bank.get("sliced_failed"):
                    info["reason"] = "题库小问切分失败"
                else:
                    info["reason"] = "题库无解答内容"
            # flat index of each part's first step -> part key
            part_first = {}
            seen = set()
            for pi, (part, _step) in enumerate(flat):
                if part.get("key") not in seen:
                    seen.add(part.get("key"))
                    part_first[pi] = part.get("key")

            def emit_prompt(si):
                pk = part_first.get(si)
                if pk and pk not in emitted:
                    emitted.add(pk)
                    stages.append({"kind": "prompt", "title": "想一想",
                                   "html": flat[si][1].get("prompt_html")
                                   or "这一问从哪里入手？"})

            emitted = set()
            if aligned and groups:
                for g in groups:
                    for si in g["steps"]:
                        emit_prompt(si)
                        for ec in _step_errors(flat[si][1]):
                            stages.extend(_err_stages(ec))
                    names = []
                    for si in g["steps"]:
                        for t in flat[si][1].get("keys") or ():
                            nm = str(t.get("name") or "")
                            if nm and nm not in names:
                                names.append(nm)
                    title = ("关键步骤：" + "、".join(names)) if names \
                        else f"第 {g['steps'][0] + 1} 步"
                    stages.append({"kind": "explain", "title": title,
                                   "html": bank_html(
                                       [bank["jieda"][i] for i in g["blocks"]])})
            elif aligned:  # no step matched -> one whole-part explanation
                for pi, (part, step) in enumerate(flat):
                    emit_prompt(pi)
                    for ec in _step_errors(step):
                        stages.extend(_err_stages(ec))
                stages.append({"kind": "explain", "title": "本问解答",
                               "html": bank_html(bank.get("jieda"))})
            else:  # fallback: formal step content
                for pi, (part, step) in enumerate(flat):
                    emit_prompt(pi)
                    for ec in _step_errors(step):
                        stages.extend(_err_stages(ec))
                    stages.append({"kind": "explain", "title": _step_title(step, pi + 1),
                                   "html": _formal_explain_html(step)})
    else:  # 略讲
        if is_obj:
            blocks = []
            fenxi = bank_html(bank.get("fenxi")) if bank else ""
            jieda = bank_html(bank.get("jieda")) if bank else ""
            if fenxi:
                blocks.append('<div class="lp-sub">思路</div>' + fenxi)
            if jieda:
                blocks.append('<div class="lp-sub">解答</div>' + jieda)
            if blocks:
                stages.append({"kind": "explain", "title": "思路与讲解", "html": "".join(blocks)})
            else:
                info["fallback"] = True
                info["reason"] = "题库无客观题解析" if entry else "无题库关联"
                stages.append({"kind": "explain", "title": "讲解",
                               "html": "".join(_formal_explain_html(s)
                                               for p in item.get("parts") or ()
                                               for s in p.get("steps") or ())})
        else:
            if have_bank:
                stages.append({"kind": "explain", "title": "本问解答",
                               "html": bank_html(bank.get("jieda"))})
            else:
                info["fallback"] = True
                if not entry:
                    info["reason"] = "无题库关联"
                elif bank.get("sliced_failed"):
                    info["reason"] = "题库小问切分失败"
                else:
                    info["reason"] = "题库无解答内容"
                stages.append({"kind": "explain", "title": "本问解答",
                               "html": "".join(_formal_explain_html(s)
                                               for p in item.get("parts") or ()
                                               for s in p.get("steps") or ())})
        errs = sorted(_all_errors(item), key=lambda e: -(e.get("count") or -1))[:1]
        if errs:
            ins = []
            for ec in errs:
                ins.extend(_err_stages(ec))
            at = next((i for i, s in enumerate(stages) if s["kind"] == "explain"), len(stages))
            stages[at:at] = ins

    if tier == "精讲":
        unplaced = []
        for ec in _unplaced_errors(item):
            unplaced.extend(_err_stages(ec))
        if unplaced:
            at = max((i for i, s in enumerate(stages) if s["kind"] == "explain"),
                     default=len(stages))
            stages[at:at] = unplaced

    for s in stages:
        s.pop("tag", None)
    if tag and stages:
        stages[0]["tag"] = tag
    return stages, info
