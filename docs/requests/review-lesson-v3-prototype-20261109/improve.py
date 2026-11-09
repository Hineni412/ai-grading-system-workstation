"""Prototype deck transform + session build for the review-lesson v3 prototype.

Read-only against real data; monkeypatches stay inside this process.
"""
from __future__ import annotations

import copy
import re
import time
from pathlib import Path

from backend.review_lessons.deck import CHOICE_KINDS, FILL_KINDS, build_source_deck
from backend.review_lessons.plan import apply_plan, default_plan
from backend.session_analysis import load_rubric
from integration.question_tag_projection_service import QuestionTagProjectionService
from question_bank.solution_evidence.evidence_snapshot import load_snapshot

import bank_content
import classroom as classroom_view
import deckpatch  # noqa: F401  (applies the process-local evidence patches)
import stageplan
from stageplan import card_tier, item_tier

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DATA = ROOT / "user_data"
GRADING = DATA / "databases" / "grading_system.db"
BANK = DATA / "databases" / "question_bank.db"
REPORTS = DATA / "reports"
SESSIONS = (3, 4, 5, 7, 8, 11)

# --------------------------------------------------------------------------
# Shared read-only sources (created once per process by serve.py)
# --------------------------------------------------------------------------

_DB = None
_BC = None
_GC = None
_MEDIA = None


def configure(db, bc, gc, media):
    global _DB, _BC, _GC, _MEDIA
    _DB, _BC, _GC, _MEDIA = db, bc, gc, media


def _formal_stage_count(card: dict) -> int:
    """Mirror player_dom.cardStages/briefStages stage counts (formal player)."""
    n = 0
    if card["tier"] == "精讲":
        for item in card["items"]:
            if item.get("notice"):
                n += 1
            if item.get("distribution"):
                n += 2
            for part in item["parts"]:
                if not part["included"]:
                    continue
                if part["label"]:
                    n += 1
                for step in part["steps"]:
                    if step["prompt_html"]:
                        n += 1
                    n += 2 * sum(1 for e in step["errors"] if e["included"])
                    if step["hint_html"]:
                        n += 1
                    if step["task_html"] or step["results_html"]:
                        n += 1
            n += 2 * sum(1 for e in item["errors_unplaced"] if e["included"])
    else:
        flat = []
        for item in card["items"]:
            for part in item["parts"]:
                for step in part["steps"]:
                    for e in step["errors"]:
                        if e["included"]:
                            flat.append((item, e))
            for e in item["errors_unplaced"]:
                if e["included"]:
                    flat.append((item, e))
        real = [x for x in flat if not x[1]["predicted"]]
        chosen = (sorted(real, key=lambda x: -(x[1]["count"]
                                              if x[1]["count"] is not None else -1))[:2]
                  if real else flat[:2])
        for item in card["items"]:
            if item.get("notice"):
                n += 1
            if item.get("distribution"):
                n += 2
            n += 2 * sum(1 for x in chosen if x[0] is item)
    if card["answer_html"] or card.get("figures_a"):
        n += 1
    if card["summary_html"]:
        n += 1
    return n


# --------------------------------------------------------------------------
# Bank content resolution per item
# --------------------------------------------------------------------------

def _labels_for(snap_questions: dict, parent: str) -> dict[str, str]:
    q = snap_questions.get(parent) or {}
    parts = ((q.get("evidence") or {}).get("parts") or [])
    return {str(p.get("part_id")): str(p.get("label") or "") for p in parts}


def _part_tag(label: str | None) -> str:
    """Evidence-part label -> classroom tag: '（2）' -> '第（2）问',
    '迁移应用（1）①' -> '第（1）①问'."""
    m = re.search(r"（\s*(\d+)\s*）\s*([①-⑳])?", str(label or ""))
    if not m:
        return ""
    return f"第（{m.group(1)}）{m.group(2) or ''}问"


def _item_bank(item: dict, parent: str, labels: dict[str, str], ep: str | None,
               item_count: int = 1):
    """Resolve bank sections for one item; None when unusable.

    Only multi-item cards slice by evidence-part label; a single exam item
    always uses the whole 分析/解答 sections.
    """
    bid = item.get("bank_id")
    if not bid:
        return None, "无题库关联"
    entry = bank_content.bank_entry(int(bid), _BC, BANK, DATA)
    if entry is None:
        return None, "题库无解析内容"
    kind = item.get("kind") or ""
    is_obj = kind in CHOICE_KINDS | FILL_KINDS
    single = item_count == 1
    # Multi-part exam question but no snapshot labels -> cannot slice safely.
    sliced_failed = bool(not single and item_count > 1 and not labels)
    multi = (not single) and (len(labels) > 1 or not labels)
    target = ep if ep in labels else (next(iter(labels)) if len(labels) == 1 else None)
    bank = {"entry": entry, "fenxi": None, "jieda": None,
            "sliced_failed": sliced_failed, "align": None}
    if sliced_failed:
        return bank, ""

    def pick(section: str):
        if single or not labels:
            return list(entry.get(section) or [])
        return bank_content.part_slice(entry, section, labels, target)

    if is_obj:
        fenxi = pick("分析")
        jieda = pick("解答")
        if multi and (fenxi is None or jieda is None):
            bank["sliced_failed"] = True
            bank["fenxi"], bank["jieda"] = None, None
        else:
            bank["fenxi"], bank["jieda"] = fenxi or [], jieda or []
    else:
        jieda = pick("解答")
        if multi and jieda is None:
            bank["sliced_failed"] = True
            bank["jieda"] = None
        else:
            bank["jieda"] = bank_content.split_br_blocks(entry, jieda or [])
            if bank["jieda"]:
                steps = [s for p in item["parts"] for s in p["steps"]]
                bank["align"] = stageplan.align_groups(
                    steps, bank["jieda"],
                    lambda b: bank_content.match_text(entry, b))
    return bank, ""


# --------------------------------------------------------------------------
# Transform
# --------------------------------------------------------------------------

def _render_error_text(item: dict) -> None:
    """Render included error-card title/details through the inline-math
    pipeline so <sub>/<sup>/_(..)/^(..) show as formulas, not raw text."""
    ecs = []
    for part in item.get("parts") or ():
        for step in part.get("steps") or ():
            ecs.extend(step.get("errors") or ())
    ecs.extend(item.get("errors_unplaced") or ())
    seen = set()
    for e in ecs:
        if not e.get("included") or id(e) in seen:
            continue
        seen.add(id(e))
        if e.get("title"):
            e["title"] = bank_content.inline_math_html(e["title"])
        if e.get("details"):
            e["details"] = [bank_content.inline_math_html(d)
                            for d in e["details"]]


def transform(planned: dict, contents: dict, ctx: dict) -> tuple[dict, dict]:
    deck = copy.deepcopy(planned)
    stats = {"steps_matched": 0, "steps_total": 0, "cards_dianping": 0,
             "fallback_cards": [], "arranged_after": 0,
             "path_rich": 0, "path_text": 0, "_path_bids": {}}
    multi_cards = {cid for cid, c in deck["cards"].items() if len(c["items"]) > 1}

    for cid in deck["card_order"]:
        card = deck["cards"][cid]
        labels = ctx["labels"].get(cid) or {}
        ep_map = ctx["evidence_part"]
        stages_all = []
        skip_labels = []
        card_fallback = []
        card_has_bank = False
        card_full_entry = None
        for item in card["items"]:
            tier = item_tier(item.get("rate"))
            item["_tier"] = tier
            ep = ep_map.get(item["id"])
            bank, why = _item_bank(item, cid, labels, ep, len(card["items"]))
            item["_tag"] = (_part_tag(labels.get(ep) if ep else None)
                            or _part_tag(item.get("label"))) \
                if len(card["items"]) > 1 else ""
            if bank and bank.get("sliced_failed") and bank.get("entry"):
                card_full_entry = bank["entry"]
            if bank and bank.get("entry") and item.get("bank_id"):
                stats["_path_bids"][int(item["bank_id"])] = \
                    bank["entry"].get("path") or "rich"
            if tier != "不讲":
                stageplan.choose_error_cards(item, tier)
                _render_error_text(item)
                stages, info = stageplan.item_stages(item, tier, bank, cid in multi_cards)
                if info["fallback"]:
                    card_fallback.append(f"{item['id']}({info['reason']})")
                if info.get("total"):
                    stats["steps_total"] += info["total"]
                    stats["steps_matched"] += info["matched"]
                entry = (bank or {}).get("entry") or {}
                if entry.get("解答") or entry.get("分析"):
                    card_has_bank = True
                stages_all.append((item, stages))
            else:
                m = re.search(r"（[^）]*）\s*$", item.get("label") or "")
                skip_labels.append(m.group(0).strip() if m else (item.get("label") or item["id"]))
                for part in item["parts"]:
                    for step in part["steps"]:
                        for e in step["errors"]:
                            e["included"] = False
                for e in item["errors_unplaced"]:
                    e["included"] = False
        tiers = [i["_tier"] for i in card["items"]]
        card["tier"] = card_tier(tiers)
        card["arranged"] = card["tier"] != "不讲"
        if not card["arranged"]:
            continue
        stats["arranged_after"] += 1
        proto = {"tier": card["tier"], "stage_count": 0, "items": [], "skip": ""}
        if skip_labels:
            proto["skip"] = "".join(skip_labels) + "问得分率较高，略过"
        for item, stages in stages_all:
            proto["items"].append({"id": item["id"], "label": item.get("label") or "",
                                   "stages": stages})
            proto["stage_count"] += len(stages)
        # 方法要点 = 点评, once per card, last stage
        dp_parts = []
        seen_bid = set()
        for item in card["items"]:
            bid = item.get("bank_id")
            if bid and bid not in seen_bid:
                seen_bid.add(bid)
                entry = bank_content.bank_entry(int(bid), _BC, BANK, DATA)
                if entry and entry.get("点评"):
                    dp_parts.append(bank_content.section_html(entry, entry["点评"]))
        if dp_parts:
            proto["summary_html"] = "".join(dp_parts)
            proto["stage_count"] += 1
            stats["cards_dianping"] += 1
        # 完整解答 once per card when a multi-part slice failed
        if card_full_entry and card_full_entry.get("解答"):
            proto["full_answer_html"] = bank_content.section_html(
                card_full_entry, card_full_entry["解答"])
            proto["stage_count"] += 1
        # 完整答案 only when no item got bank explanation at all
        c_figs = (contents.get(cid) or {}).get("figures_a") or []
        if not card_has_bank and (card.get("answer_html") or c_figs):
            seen = set()
            proto["answer_html"] = card.get("answer_html") or ""
            proto["answer_figs"] = [f for f in c_figs
                                    if not (f["src"] in seen or seen.add(f["src"]))]
            proto["stage_count"] += 1
        card["proto"] = proto
        if card_fallback:
            stats["fallback_cards"].append({"id": cid, "label": card["label"],
                                             "reasons": card_fallback})

    # drop un-arranged cards and rebuild order/views
    kept = [cid for cid in deck["card_order"] if deck["cards"][cid]["arranged"]]
    deck["cards"] = {cid: deck["cards"][cid] for cid in kept}
    deck["card_order"] = kept
    for v in ("chapter", "paper"):
        for b in deck["views"].get(v) or []:
            b["cards"] = [c for c in b["cards"] if c in deck["cards"]]
    deck["view"] = "chapter"
    stats["arranged_after"] = len(kept)
    for path in stats.pop("_path_bids").values():
        stats["path_" + path] = stats.get("path_" + path, 0) + 1
    return deck, stats


def prepare(session_id: int) -> dict:
    """Build before/after decks + stats for one session (cached by serve.py)."""
    db, bc, gc = _DB, _BC, _GC
    t0 = time.time()
    writes_before = (gc.total_changes if gc is not None else 0) + bc.total_changes
    meta, deck_src, contents = build_source_deck(
        db, session_id=session_id, class_name="", reports_dir=REPORTS,
        data_root=DATA, bank_path=BANK, bank_connection=bc)
    session_row = db.sessions.get_grading_session(session_id) or {}
    rubric = load_rubric(session_row, DATA)
    projection = QuestionTagProjectionService(
        BANK, external_connection=bc, data_root=DATA).project_session(
        grading_session_id=session_id, rubric=rubric)
    ep_map = {it.item_ref: (it.assessment or {}).get("evidence_part_id")
              for it in projection.items}
    snap = load_snapshot(DATA / "config" / "uploaded", session_id) or {}
    snap_qs = snap.get("questions") or {}
    labels_map = {parent: _labels_for(snap_qs, parent) for parent in deck_src["cards"]}
    planned = apply_plan(deck_src, default_plan(deck_src))
    before = classroom_view.classroom(copy.deepcopy(planned), contents, session_id, dedupe_figures=False)
    before["title"], before["class_name"] = meta["title"], "全部班级"
    ctx = {"labels": labels_map, "evidence_part": ep_map}
    after_planned, stats = transform(planned, contents, ctx)
    after = classroom_view.classroom(after_planned, contents, session_id, dedupe_figures=True)
    after["title"], after["class_name"] = meta["title"], "全部班级"
    arranged_before = sum(1 for c in before["cards"].values() if c["arranged"])
    stages_before = sum(_formal_stage_count(c) for c in before["cards"].values())
    stages_after = sum((c.get("proto") or {}).get("stage_count", 0)
                       for c in after["cards"].values())
    stats.update({
        "session": session_id, "title": meta["title"],
        "students": meta["student_count"],
        "arranged_before": arranged_before, "arranged_after": stats["arranged_after"],
        "stages_before": stages_before, "stages_after": stages_after,
        "build_secs": round(time.time() - t0, 1),
        "writes_delta": ((gc.total_changes if gc is not None else 0) + bc.total_changes
                         - writes_before),
    })
    return {"meta": meta, "before": before, "after": after, "stats": stats}
