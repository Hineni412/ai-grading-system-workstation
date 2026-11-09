"""Classroom-view filtering shared by the before/after decks (prototype copy
of audit.py classroom(), with server crop URLs instead of base64 assets)."""
from __future__ import annotations


def crop_url(session_id: int, sample: dict) -> str | None:
    key = str(sample.get("key") or "")
    if ":" not in key:
        return None
    result, detail = key.split(":", 1)
    if not (result.isdigit() and detail.isdigit()):
        return None
    return f"/crop?session={session_id}&result={result}&detail={detail}"


def classroom(deck, contents, session_id: int, *, dedupe_figures: bool):
    kept, cards = [], {}
    for cid in deck["card_order"]:
        card = deck["cards"].get(cid)
        if card is None or not card["arranged"]:
            continue
        kept.append(cid)
        c = contents.get(cid) or {}
        card["figures_q"], card["figures_a"] = c.get("figures_q", []), c.get("figures_a", [])
        if dedupe_figures:
            seen = set()
            card["figures_a"] = [f for f in card["figures_a"]
                                 if not (f["src"] in seen or seen.add(f["src"]))]
        for item in card["items"]:
            item.pop("crop_pool", None)
            for part in item["parts"]:
                for step in part["steps"]:
                    step["errors"] = [e for e in step["errors"] if e["included"]]
            item["errors_unplaced"] = [e for e in item["errors_unplaced"] if e["included"]]
            for ec in ([e for p in item["parts"] for s in p["steps"] for e in s["errors"]]
                       + item["errors_unplaced"]):
                ec["samples"] = ec["samples"][:1]
                for smp in ec["samples"]:
                    url = crop_url(session_id, smp)
                    smp["crop"] = url if url else None
        cards[cid] = card
    for v in ("chapter", "paper"):
        for b in deck["views"].get(v) or []:
            b["cards"] = [c for c in b["cards"] if c in cards]
    deck.update(cards=cards, card_order=kept, assets={}, revision=0, view="chapter")
    return deck
