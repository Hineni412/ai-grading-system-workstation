"""Assemble the playable classroom deck from a saved draft and its source."""
from __future__ import annotations

import base64

from .plan import apply_plan
from .source import source_version
from .store import LessonError


def ensure_current(db, draft, *, reports_dir, data_root, bank_path):
    current = source_version(db, reports_dir, data_root, bank_path, draft["session_id"])
    if current != draft["source_version"]:
        raise LessonError("成绩、错因或题库来源已变化。请先预览来源更新；已保存讲评仍保留。", "review_lesson_source_changed", 409)


def _crop_key(sample):
    try:
        result_id, detail_id = (int(x) for x in str(sample.get("key") or "").split(":"))
    except (ValueError, TypeError):
        return None
    return result_id, detail_id


def classroom_deck(store, draft, media, *, cancel_check=lambda: None):
    """Playable deck: arranged cards only, default samples as embedded assets."""
    source = store.source_deck(draft["source_id"])
    deck = apply_plan(source, draft["plan"])
    kept = []
    for cid in deck["card_order"]:
        card = deck["cards"].get(cid)
        if card is None or not card["arranged"]:
            continue
        if not any(p["included"] for i in card["items"] for p in i["parts"]):
            continue
        kept.append(cid)
    cards = {}
    assets = {}
    for cid in kept:
        cancel_check()
        card = deck["cards"][cid]
        content = store.source_content(draft["source_id"], cid)
        card["figures_q"], card["figures_a"] = content["figures_q"], content["figures_a"]
        card["assets"] = dict(content.get("assets") or {})
        assets.update(content.get("assets") or {})
        for item in card["items"]:
            item.pop("crop_pool", None)
            for part in item["parts"]:
                for step in part["steps"]:
                    step["errors"] = [e for e in step["errors"] if e["included"]]
            item["errors_unplaced"] = [e for e in item["errors_unplaced"] if e["included"]]
            for ec in ([e for p in item["parts"] for s in p["steps"] for e in s["errors"]]
                       + item["errors_unplaced"]):
                ec["samples"] = ec["samples"][:1]
                for sample in ec["samples"]:
                    parsed = _crop_key(sample)
                    if parsed is None:
                        continue
                    key = sample["key"]
                    if key not in assets:
                        cancel_check()
                        try:
                            blob = media.render_detail_crop(
                                int(draft["session_id"]), parsed[0], parsed[1], outline=False)
                        except (OSError, ValueError, LookupError, RuntimeError) as exc:
                            raise LessonError(
                                f"{sample['label']}原卷无法读取，请回到第 {card['label']} 题"
                                "更换默认样本或取消这张错因卡。",
                                "review_lesson_image_missing", 409) from exc
                        assets[key] = "data:image/jpeg;base64," + base64.b64encode(blob).decode()
                    sample["crop"] = "asset:" + key
        cards[cid] = card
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
