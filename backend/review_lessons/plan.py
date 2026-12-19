"""Lesson plan semantics: extract / apply / validate / carry_over.

A plan is the teacher's editable overlay on an immutable source deck:
view choice, per-view card order, tiers, arrangement, part inclusion,
step texts, error-card settings and crop-pool cards added to steps.
"""
from __future__ import annotations

import copy
from collections import defaultdict

from question_bank.services.calculation_layout import reflow_calculation_markup

from .store import LessonError
from .topics import THEME_ORDER, VIEWS, theme_blocks

TIERS = ("精讲", "略讲", "不讲")
DEFAULT_SETTINGS = {"opening": True, "theme_names": True, "recap": False, "praise_names": False}
STALE = "讲评稿与当前来源不一致，请重新载入后再编辑。"


def _item_error_cards(item):
    return [e for p in item["parts"] for s in p["steps"] for e in s["errors"]] \
        + list(item["errors_unplaced"])


def _item_steps(item):
    return [s for p in item["parts"] for s in p["steps"]]


def _error_plan(error):
    return {
        "included": bool(error["included"]),
        "sample": error["samples"][0]["key"] if error["samples"] else None,
        "focus": list(error["focus"]) if error["focus"] else None,
        "title": str(error["title"]),
        "transcript_html": str(error["transcript_html"]),
        "details": [str(d) for d in error["details"]],
        "fix_html": str(error["fix_html"]),
    }


def _sample_selection(item, plan):
    samples = item.get("lesson_samples") or {}
    available = {kind: [s["key"] for s in samples.get(kind, [])]
                 for kind in ("wrong", "comparison")}
    saved = plan.get("samples")
    if saved is None:
        preferred = [e["sample"] for e in plan["errors"].values() if e["included"] and e["sample"]]
        preferred.extend(e["key"] for e in plan["added"] if e["included"])
        default = list(dict.fromkeys([key for key in preferred if key in available["wrong"]]
                                     + available["wrong"]))
        return {"wrong": default[:2], "comparison": next(iter(available["comparison"]), None)}
    return {"wrong": [key for key in saved["wrong"] if key in available["wrong"]],
            "comparison": saved["comparison"] if saved["comparison"] in available["comparison"] else None}


def _variant_selection(card, saved):
    available = [variant["id"] for variant in card.get("variant_candidates", ())]
    return available[:1] if saved is None else [qid for qid in saved if qid in available]


def extract_plan(deck):
    plan = {"view": deck.get("view") if deck.get("view") in VIEWS else "chapter",
            "orders": {}, "cards": {}, "settings": {**DEFAULT_SETTINGS, **(deck.get("settings") or {})}}
    for view in ("chapter", "paper"):
        plan["orders"][view] = {str(b["id"]): list(b["cards"])
                                for b in deck["views"].get(view) or []}
    plan["orders"]["themes"] = {THEME_ORDER: list(deck.get("theme_order", deck["card_order"]))}
    for cid, card in deck["cards"].items():
        items = {}
        for item in card["items"]:
            items[item["id"]] = {
                "parts": {p["key"]: bool(p["included"]) for p in item["parts"]},
                "steps": {s["id"]: {"prompt_html": str(s["prompt_html"]),
                                    "hint_html": str(s["hint_html"]),
                                    "task_html": str(s["task_html"]),
                                    "results_html": [str(r) for r in s["results_html"]]}
                          for s in _item_steps(item)},
                "errors": {e["id"]: _error_plan(e) for e in _item_error_cards(item)},
                "added": [],
            }
            items[item["id"]]["samples"] = item.get("sample_selection") or _sample_selection(item, items[item["id"]])
        plan["cards"][cid] = {"tier": card["tier"],
                              "arranged": bool(card["arranged"]), "items": items,
                              "variants": _variant_selection(card, card.get("variant_ids"))}
    return plan


def teaching_options(item, card, saved=None, *, initial=False):
    studio = item.get("studio") or {}
    samples = studio.get("samples", [])
    available = {s["id"] for s in samples}
    variants = [v["id"] for v in card.get("variant_candidates", [])]
    if saved:
        chosen = [k for k in saved["sampleIds"] if k in available]
        return {**saved, "sampleIds": chosen,
                "displayMode": saved["displayMode"] if len(chosen) == 2 else "single",
                "variantIds": [i for i in saved["variantIds"] if i in variants]}
    old = item.get("sample_selection") or {}
    selected = [k for k in [*(old.get("wrong") or [])[:1], old.get("comparison")] if k in available]
    if not selected:
        wrong = next((s["id"] for s in samples if s["label"] == "错卷"), None)
        other = next((s["id"] for s in samples if s["label"] != "错卷"), None)
        selected = [s for s in (wrong, other) if s] if wrong else []
    included = studio.get("focus", False) if initial else (
        card["arranged"] and card["tier"] != "不讲" and any(p["included"] for p in item["parts"]))
    return {"included": included, "sampleIds": list(dict.fromkeys(selected)),
                "variantIds": card.get("variant_ids", variants[:1]), "countdown": 60, "displayMode": "single",
                "plugins": dict.fromkeys(("chart", "diagnosis", "paper", "steps", "clue", "reference", "variants"), True)}


def initial_plan(source):
    plan = default_plan(source)
    if not source.get("stage"):
        return plan
    for cid, card in source["cards"].items():
        cp = plan["cards"][cid]
        for item in card["items"]:
            ip = cp["items"][item["id"]]
            ip["teaching"] = teaching_options(item, card, initial=True)
            ip["parts"] = dict.fromkeys(ip["parts"], ip["teaching"]["included"])
        cp["arranged"] = any(ip["teaching"]["included"] for ip in cp["items"].values())
        cp["tier"] = "精讲" if cp["arranged"] else "不讲"
    return plan


def default_plan(source):
    return extract_plan(source)


def _added_card(item, entry, sample):
    return {
        "id": entry["id"], "source": "原卷（原因待确认）", "predicted": False,
        "title": str(entry["title"]), "category": "", "count": None,
        "denominator": item["lost"], "details": [], "transcript_html": "",
        "fix_html": "", "samples": [copy.deepcopy(sample)],
        "included": bool(entry["included"]),
        "focus": list(entry["focus"]) if entry["focus"] else None,
        "added": True, "step": entry["step"],
    }


def apply_plan(source, plan):
    deck = copy.deepcopy(source)
    deck["view"] = plan["view"]
    deck["settings"] = {**DEFAULT_SETTINGS, **(plan.get("settings") or {})}
    deck["theme_order"] = list(plan["orders"].get("themes", {}).get(THEME_ORDER, deck["card_order"]))
    for view in ("chapter", "paper"):
        orders = plan["orders"].get(view) or {}
        for block in deck["views"].get(view) or []:
            wanted = orders.get(str(block["id"]))
            if wanted is not None:
                block["cards"] = list(wanted)
    for cid, cplan in plan["cards"].items():
        card = deck["cards"][cid]
        if card.get("stems"):
            card["stems"] = [reflow_calculation_markup(stem) for stem in card["stems"]]
        card["tier"], card["arranged"] = cplan["tier"], bool(cplan["arranged"])
        card["variant_ids"] = _variant_selection(card, cplan.get("variants"))
        for iid, iplan in cplan["items"].items():
            item = next(i for i in card["items"] if i["id"] == iid)
            item["sample_selection"] = _sample_selection(item, iplan)
            for part in item["parts"]:
                part["included"] = bool(iplan["parts"][part["key"]])
            for step in _item_steps(item):
                splan = iplan["steps"][step["id"]]
                step["prompt_html"] = splan["prompt_html"]
                step["hint_html"] = splan["hint_html"]
                step["task_html"] = splan["task_html"]
                step["results_html"] = list(splan["results_html"])
            errmap = {e["id"]: e for e in _item_error_cards(item)}
            for eid, eplan in iplan["errors"].items():
                ec = errmap[eid]
                ec["included"] = bool(eplan["included"])
                ec["focus"] = list(eplan["focus"]) if eplan["focus"] else None
                ec["title"] = eplan["title"]
                ec["transcript_html"] = eplan["transcript_html"]
                ec["details"] = list(eplan["details"])
                ec["fix_html"] = eplan["fix_html"]
                if eplan["sample"]:
                    at = next((k for k, s in enumerate(ec["samples"])
                               if s["key"] == eplan["sample"]), None)
                    if at:
                        ec["samples"].insert(0, ec["samples"].pop(at))
            item["teaching"] = teaching_options(item, card, iplan.get("teaching"))
            by_step = {s["id"]: s for s in _item_steps(item)}
            pool = {x["key"]: x for x in item["crop_pool"]}
            for entry in iplan["added"]:
                by_step[entry["step"]]["errors"].append(
                    _added_card(item, entry, pool[entry["key"]]))
    deck["views"]["themes"] = theme_blocks(deck["cards"], deck["theme_order"])
    return deck


def _valid_focus(value):
    return isinstance(value, list) and len(value) == 4 and all(
        isinstance(x, (int, float)) and not isinstance(x, bool)
        and 0 <= x <= 1 for x in value)


def _require(condition):
    if not condition:
        raise LessonError(STALE)


def _require_str(value):
    _require(isinstance(value, str))


def validate_plan(source, plan):
    """Raises LessonError on any structural or content mismatch with the source."""
    _require(isinstance(plan, dict))
    _require(plan.get("view") in VIEWS)
    orders, cards = plan.get("orders"), plan.get("cards")
    _require(isinstance(orders, dict) and isinstance(cards, dict))
    _require(set(cards) == set(source.get("cards") or {}))
    settings = plan.get("settings", DEFAULT_SETTINGS)
    _require(isinstance(settings, dict) and settings.keys() <= DEFAULT_SETTINGS.keys()
             and all(isinstance(v, bool) for v in settings.values()))
    themes = orders.get("themes", {THEME_ORDER: source["card_order"]})
    _require(isinstance(themes, dict) and set(themes) == {THEME_ORDER}
             and _matches_order(themes[THEME_ORDER], source["card_order"]))
    for view in ("chapter", "paper"):
        view_orders = orders.get(view)
        _require(isinstance(view_orders, dict))
        blocks = source["views"].get(view) or []
        _require(set(view_orders) == {str(b["id"]) for b in blocks})
        for block in blocks:
            _require(_matches_order(view_orders[str(block["id"])], block["cards"]))
    for cid, cplan in cards.items():
        card = source["cards"][cid]
        _require(isinstance(cplan, dict))
        _require(cplan.get("tier") in TIERS)
        _require(isinstance(cplan.get("arranged"), bool))
        variants = cplan.get("variants")
        if variants is not None:
            _require(isinstance(variants, list) and len(variants) <= 2
                     and all(type(qid) is int for qid in variants)
                     and len(set(variants)) == len(variants)
                     and variants == _variant_selection(card, variants))
        items = cplan.get("items")
        src_items = {i["id"]: i for i in card["items"]}
        _require(isinstance(items, dict) and set(items) == set(src_items))
        for iid, iplan in items.items():
            _validate_item(src_items[iid], iplan)
            if settings := iplan.get("teaching"):
                _require(settings == teaching_options(src_items[iid], card, settings))
                for key in ("sampleIds", "variantIds"):
                    _require(len(settings[key]) == len(set(settings[key])))


def _matches_order(wanted, expected):
    return (isinstance(wanted, list) and all(isinstance(x, str) for x in wanted)
            and sorted(wanted) == sorted(expected))


def _validate_item(item, iplan):
    _require(isinstance(iplan, dict))
    parts, steps = iplan.get("parts"), iplan.get("steps")
    errors, added = iplan.get("errors"), iplan.get("added")
    _require(isinstance(parts, dict)
             and set(parts) == {p["key"] for p in item["parts"]}
             and all(isinstance(v, bool) for v in parts.values()))
    src_steps = {s["id"]: s for s in _item_steps(item)}
    _require(isinstance(steps, dict) and set(steps) == set(src_steps))
    for sid, splan in steps.items():
        _require(isinstance(splan, dict))
        for key in ("prompt_html", "hint_html", "task_html"):
            _require_str(splan.get(key))
        results = splan.get("results_html")
        _require(isinstance(results, list)
                 and len(results) == len(src_steps[sid]["results_html"])
                 and all(isinstance(x, str) for x in results))
    src_errors = {e["id"]: e for e in _item_error_cards(item)}
    _require(isinstance(errors, dict) and set(errors) == set(src_errors))
    for eid, eplan in errors.items():
        ec = src_errors[eid]
        _require(isinstance(eplan, dict))
        _require(isinstance(eplan.get("included"), bool))
        sample = eplan.get("sample")
        if sample is not None:
            _require(isinstance(sample, str)
                     and sample in {s["key"] for s in ec["samples"]})
        if eplan.get("focus") is not None:
            _require(_valid_focus(eplan["focus"]))
        for key in ("title", "transcript_html", "fix_html"):
            _require_str(eplan.get(key))
        details = eplan.get("details")
        _require(isinstance(details, list) and len(details) == len(ec["details"])
                 and all(isinstance(x, str) for x in details))
    _require(isinstance(added, list))
    pool_keys = {x["key"] for x in item["crop_pool"]}
    seen = set()
    for entry in added:
        _require(isinstance(entry, dict))
        aid = entry.get("id")
        _require(isinstance(aid, str) and aid not in seen and aid not in src_errors)
        seen.add(aid)
        _require(entry.get("step") in src_steps)
        _require(isinstance(entry.get("key"), str) and entry["key"] in pool_keys)
        _require(isinstance(entry.get("included"), bool))
        if entry.get("focus") is not None:
            _require(_valid_focus(entry["focus"]))
        _require_str(entry.get("title"))
    samples = iplan.get("samples")
    if samples is not None:
        _require(isinstance(samples, dict) and set(samples) == {"wrong", "comparison"})
        wrong = samples["wrong"]
        _require(isinstance(wrong, list) and len(wrong) <= 3
                 and all(isinstance(key, str) for key in wrong) and len(set(wrong)) == len(wrong))
        _require(samples["comparison"] is None or isinstance(samples["comparison"], str))
        _require(samples == _sample_selection(item, iplan))


def carry_over(old_plan, new_source):
    """Re-express a saved plan on a refreshed source.

    Keeps view, per-block order, tiers, arrangement, part inclusion and step
    texts. Error-card settings and added cards reset to the new defaults;
    their previous counts are reported for teacher review.
    """
    plan = extract_plan(new_source)
    plan["settings"].update((old_plan or {}).get("settings") or {})
    old_cards = (old_plan or {}).get("cards") or {}
    if (old_plan or {}).get("view") in VIEWS:
        plan["view"] = old_plan["view"]
    old_orders = (old_plan or {}).get("orders") or {}
    old_order = (old_orders.get("themes") or {}).get(THEME_ORDER, [])
    new_order = new_source["card_order"]
    plan["orders"]["themes"][THEME_ORDER] = ([cid for cid in old_order if cid in new_order]
                                             + [cid for cid in new_order if cid not in old_order])
    for view in ("chapter", "paper"):
        flat = [cid for lst in (old_orders.get(view) or {}).values() for cid in lst]
        for block in new_source["views"].get(view) or []:
            members = set(block["cards"])
            kept = [cid for cid in flat if cid in members]
            new_ids = [cid for cid in block["cards"] if cid not in flat]
            plan["orders"][view][str(block["id"])] = kept + new_ids
    errors_to_review = 0
    for cid, cplan in plan["cards"].items():
        old_c = old_cards.get(cid)
        if not isinstance(old_c, dict):
            continue
        if old_c.get("tier") in TIERS:
            cplan["tier"] = old_c["tier"]
        if isinstance(old_c.get("arranged"), bool):
            cplan["arranged"] = old_c["arranged"]
        old_items = old_c.get("items") or {}
        card = new_source["cards"][cid]
        cplan["variants"] = _variant_selection(card, old_c.get("variants"))
        src_items = {item["id"]: item for item in card["items"]}
        for iid, iplan in cplan["items"].items():
            old_i = old_items.get(iid)
            if not isinstance(old_i, dict):
                continue
            if old_i.get("teaching"):
                iplan["teaching"] = teaching_options(src_items[iid], card, old_i["teaching"])
            iplan["samples"] = _sample_selection(src_items[iid], old_i)
            old_parts = old_i.get("parts") or {}
            for pkey in iplan["parts"]:
                if isinstance(old_parts.get(pkey), bool):
                    iplan["parts"][pkey] = old_parts[pkey]
            old_steps = old_i.get("steps") or {}
            for sid in iplan["steps"]:
                old_s = old_steps.get(sid)
                if not isinstance(old_s, dict):
                    continue
                for key in ("prompt_html", "hint_html", "task_html"):
                    if isinstance(old_s.get(key), str):
                        iplan["steps"][sid][key] = old_s[key]
                old_results = old_s.get("results_html")
                if isinstance(old_results, list) and \
                        len(old_results) == len(iplan["steps"][sid]["results_html"]):
                    iplan["steps"][sid]["results_html"] = list(old_results)
            errors_to_review += sum(
                1 for e in (old_i.get("errors") or {}).values()
                if isinstance(e, dict) and e.get("included"))
            errors_to_review += len(old_i.get("added") or [])
    return plan, errors_to_review


def _error_groups(item):
    groups = defaultdict(list)
    entries = [(s["id"], e) for s in _item_steps(item) for e in s["errors"]]
    entries.extend((None, e) for e in item["errors_unplaced"])
    for step_id, error in entries:
        # Sorted cause positions are not stable when the number of students changes.
        key = (step_id, error["source"], error["category"], error["title"])
        if error["predicted"]:
            key += (error["id"],)
        groups[key].append(error)
    return groups


def _sync_item_choices(old_item, new_item, plan):
    old_groups = _error_groups(old_item)
    kept = set()
    needs_review = False
    before = plan["errors"]
    plan["errors"] = {}
    for key, current in _error_groups(new_item).items():
        previous = old_groups.get(key, [])
        match = previous[0] if len(previous) == len(current) == 1 else None
        for error in current:
            settings = _error_plan(error)
            plan["errors"][error["id"]] = settings
            if match is None:
                settings["included"] = False
                continue
            kept.add(match["id"])
            saved = before[match["id"]]
            settings["included"] = saved["included"]
            for field in ("title", "transcript_html", "details", "fix_html"):
                if saved[field] != match[field]:
                    settings[field] = saved[field]
            sample = saved["sample"]
            if sample and any(s["key"] == sample for s in error["samples"]):
                settings["sample"] = sample
                settings["focus"] = saved["focus"]
            elif sample and saved["included"]:
                settings["included"] = False
                needs_review = True

    valid_samples = {sample["key"] for sample in new_item["crop_pool"]}
    added = plan["added"]
    plan["added"] = [entry for entry in added if entry["key"] in valid_samples]
    return (needs_review or any(e["included"] for eid, e in before.items() if eid not in kept)
            or any(entry["included"] for entry in added if entry["key"] not in valid_samples))


def sync_score_plan(plan, old_deck, new_deck):
    """Keep the teaching plan and retire only choices whose evidence changed."""
    updated = copy.deepcopy(plan)
    updated["settings"] = {**DEFAULT_SETTINGS, **(updated.get("settings") or {})}
    updated["orders"].setdefault("themes", {THEME_ORDER: list(new_deck["card_order"])})
    review_items = []
    for cid in new_deck["card_order"]:
        card = new_deck["cards"][cid]
        cplan = updated["cards"][cid]
        cplan["variants"] = _variant_selection(card, cplan.get("variants"))
        for previous, current in zip(old_deck["cards"][cid]["items"], new_deck["cards"][cid]["items"]):
            item_plan = cplan["items"][current["id"]]
            for part in current["parts"]:
                item_plan["parts"].setdefault(part["key"], part["included"])
            if teaching := item_plan.get("teaching"):
                item_plan["teaching"] = teaching_options(current, card, teaching)
                if teaching != item_plan["teaching"]:
                    review_items.append(current["label"])
            saved_samples = item_plan.get("samples")
            item_plan["samples"] = _sample_selection(current, item_plan)
            if (_sync_item_choices(previous, current, item_plan)
                    or (saved_samples is not None and saved_samples != item_plan["samples"])):
                review_items.append(current["label"])
    return updated, review_items
