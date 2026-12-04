"""Assemble the playable classroom deck from a saved draft and its source."""
from __future__ import annotations

import base64

from .plan import apply_plan


def _crop_key(sample):
    try:
        result_id, detail_id = (int(x) for x in str(sample.get("key") or "").split(":"))
    except (ValueError, TypeError):
        return None
    return result_id, detail_id


def classroom_deck(store, draft, media, *, cancel_check=lambda: None):
    """Embed only the material displayed by the offline classroom player."""
    source = store.source_deck(draft["source_id"])
    deck = apply_plan(source, draft["plan"])
    kept = []
    for cid in deck["card_order"]:
        card = deck["cards"].get(cid)
        if card is None or not card["arranged"] or card["tier"] == "不讲":
            continue
        if not any(p["included"] for i in card["items"] for p in i["parts"]):
            continue
        kept.append(cid)
    cards = {}
    assets = {}
    for cid in kept:
        cancel_check()
        card = deck["cards"][cid]
        content = store.draft_content(draft, cid)
        stem = content.get("stem_html") or ""
        if stem:
            assets.update({key: uri for key, uri in content.get("assets", {}).items()
                           if key.startswith("bank-stem:")})
        items = []
        for item in card["items"]:
            placed = {key: item[key] for key in ("id", "label")}
            placed["parts"] = [{"included": p["included"]} for p in item["parts"]]
            if any(p["included"] for p in item["parts"]):
                placed.update(answer_html=item["answer_html"], lost=item["lost"])
                wrong = item.get("wrong_answers") or {}
                placed["wrong_answers"] = {
                    "frequent": [_embed_sample(group, card["kind"], draft, media, assets, cancel_check)
                                 for group in wrong.get("frequent", ())],
                    "other": [{key: value for key, value in group.items() if key != "student_ids"}
                              for group in wrong.get("other", ())],
                }
            items.append(placed)
        cards[cid] = {key: card[key] for key in ("id", "label", "arranged", "tier", "rate", "kind", "stems")}
        cards[cid].update(items=items, stem_html=stem,
                          figures_q=[] if stem else content["figures_q"], figures_a=content["figures_a"])
    for view in ("chapter", "paper"):
        for block in deck["views"].get(view) or []:
            block["cards"] = [cid for cid in block["cards"] if cid in cards]
    deck["cards"] = cards
    deck["card_order"] = kept
    deck["assets"] = assets
    deck["title"] = draft["title"]
    deck["class_name"] = draft["class_name"] or "全部班级"
    deck["revision"] = draft["revision"]
    deck["view"] = deck.get("view") if deck.get("view") in ("chapter", "paper") else "chapter"
    return deck


def _embed_sample(group, kind, draft, media, assets, cancel_check):
    group = dict(group)
    group.pop("student_ids", None)
    sample = group.pop("sample", None)
    parsed = _crop_key(sample) if sample and kind != "choice" else None
    if parsed is None:
        return group
    key = sample["key"]
    if key not in assets:
        cancel_check()
        try:
            blob = media.render_detail_crop(int(draft["session_id"]), *parsed, outline=False)
        except (OSError, ValueError, LookupError, RuntimeError):
            return group
        assets[key] = "data:image/jpeg;base64," + base64.b64encode(blob).decode()
    group["sample"] = {"crop": "asset:" + key, "label": sample["label"]}
    return group
