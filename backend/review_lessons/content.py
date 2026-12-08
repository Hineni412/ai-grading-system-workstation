"""Assemble the playable classroom deck from a saved draft and its source."""
from __future__ import annotations

import re
from html import unescape

from .presentation_assets import PresentationAssets
from .samples import sample_image, sample_marks
from .topics import included_items, ordered_cards, recurring_topics
from .variants import selected_variant_content


def classroom_deck(store, draft, media, *, bank_path=None, data_root=None, variants=None,
                   cancel_check=lambda: None, card_id=None):
    """Allowlist the presentation data shared by live preview and offline HTML."""
    deck = store.working_deck(draft)
    context = deck.get("classroom") or {}
    assets = PresentationAssets(context)
    ordered = ordered_cards(deck)
    if card_id is not None:
        ordered = [deck["cards"][card_id]] if included_items(deck["cards"][card_id]) else []
    if variants is None:
        variants = selected_variant_content(deck, bank_path, data_root, cards=ordered) if bank_path else {}
    cards, crops = {}, {}
    for card in ordered:
        cancel_check()
        cid = card["id"]
        content = store.draft_content(draft, cid)
        deep = card["tier"] == "精讲"
        images = content["assets"]
        stem = assets.fragment(content.get("stem_html"), images)
        all_parts = all(part["included"] for item in card["items"] for part in item["parts"])
        items = [_item(item, card["kind"], images, assets) for item in included_items(card)]
        if deep:
            for item, placement in zip(included_items(card), items):
                placement["samples"] = _samples(item, media, draft["session_id"], assets, crops, cancel_check)
        cards[cid] = {key: card[key] for key in ("id", "label", "tier", "rate", "kind")}
        cards[cid].update(
            items=items, stem_html=stem, stems=[] if stem else [assets.fragment(h, images) for h in card["stems"]],
            figures_q=[] if stem else _figures(content["figures_q"], assets),
            figures_a=_figures(content["figures_a"], assets) if all_parts else [],
            solution_html=assets.fragment(card.get("solution_html"), images) if deep and all_parts else "",
            method=_method(card, assets) if deep else "",
            shenzhen_match=bool(deep and card.get("shenzhen_match")),
            variants=_variants(card, variants, assets) if deep else [],
        )

    view = deck["view"]
    blocks = []
    for block in deck["views"][view]:
        ids = [cid for cid in block["cards"] if cid in cards]
        if ids:
            blocks.append(dict(id=block["id"], title=assets.text(block["title"]), cards=ids, kind=block["kind"]))
    agenda = [dict(title=b["title"], questions=[cards[cid]["label"] for cid in b["cards"]]) for b in blocks]
    themes = [dict(title=assets.text(topic["title"], student=True), questions=topic["questions"])
              for topic in recurring_topics(deck)]
    settings = deck["settings"]
    opening = recap = None
    if card_id is None:
        if settings["opening"]:
            opening = dict(stats=context.get("stats") or {}, praise=_praise(context, ordered, settings, assets),
                           themes=themes, agenda=agenda)
        if settings["recap"]:
            recap = dict(themes=themes, agenda=agenda)
    return dict(view=view, blocks=blocks, cards=cards, assets=assets.images, opening=opening, recap=recap,
                title=assets.text(draft["title"]), class_name=assets.text(draft["class_name"] or "全部班级"),
                revision=draft["revision"])


def _figures(figures, assets):
    return list(dict.fromkeys(key for fig in figures if (key := assets.image(fig.get("src")))))


def _phrase(value):
    text = unescape(re.sub(r"<[^>]+>", " ", str(value or "")))
    return re.split(r"[。！？\n]", " ".join(text.split()), maxsplit=1)[0].strip()[:100]


def _method(card, assets):
    method = _phrase(card.get("summary_html"))
    if not method:
        target = next((target["name"] for item in included_items(card) for part in item["parts"] if part["included"]
                       for step in part["steps"] for target in step["keys"]), "")
        if target:
            method = f"写清「{target}」用到的条件和推导依据"
    return assets.text(method)


def _item(item, kind, images, assets):
    parts = [p for p in item["parts"] if p["included"]]
    steps = [step for part in parts for step in part["steps"]]
    lost = sum(len(s.get("first_loss_students") or ()) for s in steps)
    diagnosis = []
    for index, step in enumerate(steps, 1):
        counts = step.get("counts") or {}
        observed = sum(counts.get(key, 0) for key in ("met", "independent", "carried", "blank"))
        if observed:
            diagnosis.append(dict(label=f"第 {index} 步", met=counts.get("met", 0), total=observed,
                                  first=len(step.get("first_loss_students") or ())))
    errors = [*item["errors_unplaced"], *(e for step in steps for e in step["errors"])]
    errors.sort(key=lambda e: (e["predicted"], not e["included"], -(e.get("count") or 0)))
    dist = item.get("distribution") or {}
    groups = []
    for group in sorted(dist.get("groups", ()), key=lambda g: (-g["count"], g["answer"]))[:8]:
        note = group.get("note") or {}
        # Free-form correct answers stay covered until the answer beat. All choices use neutral bars.
        answer = "其他同类作答" if kind == "fill" and group.get("matches_answer") else group["answer_html"]
        correct = bool(group.get("matches_answer"))
        groups.append(dict(answer_html=assets.fragment(answer, student=True), count=group["count"], correct=correct,
                           revealed_html=assets.fragment(group["answer_html"], student=True) if correct else "",
                           blank=group["blank"], tag=assets.text(note.get("category"), student=True)))
    wrong = item.get("wrong_answers") or {}
    fallback = [dict(answer_html=assets.fragment(g["answer_html"], student=True), count=g["count"],
                     tag=assets.text(g.get("title"), student=True), blank=False)
                for g in [*wrong.get("frequent", ()), *wrong.get("other", ())][:6]]
    note = next((e.get("title") for e in errors if not e["predicted"] and e.get("count")
                 and e["source"] != "批改记录"), "")
    avoid = note or next((g["tag"] for g in groups if g["tag"]), "")
    if not avoid and kind != "solution":
        avoid = next((_phrase(s["hint_html"]) for s in steps if s["hint_html"]), "")
    solution = []
    for index, step in enumerate(steps, 1):
        html = [assets.fragment(fragment, images) for fragment in step["results_html"] if fragment]
        if html:
            solution.append(dict(label=assets.text(step.get("title") or f"第 {index} 步"), html=html))
    counts = item.get("blank_line") or {}
    return dict(id=item["id"], label=item["label"], rate=item.get("rate"), lost=item["lost"], distribution=groups or fallback,
                wrong_answers=fallback,
                distribution_total=dist.get("total") or item.get("attempts"), has_distribution=bool(groups),
                diagnosis=diagnosis, first_total=lost, blank=counts.get("blank") or None,
                review=counts.get("review") or None, avoid=assets.text(avoid, student=True),
                answer_html=assets.fragment(item["answer_html"], images), solution=solution)


def _samples(item, media, sid, assets, crops, cancel_check):
    selection = item["sample_selection"]
    out = {"wrong": [], "comparison": []}
    for kind in out:
        keys = selection["wrong"] if kind == "wrong" else [selection["comparison"]]
        source = {s["key"]: s for s in (item.get("lesson_samples") or {}).get(kind, ())}
        for key in keys:
            if key not in source:
                continue
            sample = source[key]
            if key not in crops:
                cancel_check()
                crops[key] = sample_image(media, sid, key)
            uri, layout = crops[key]
            image = assets.image(uri)
            answer = assets.fragment(sample["answer_html"], student=True)
            if image or answer:
                label = "错卷样本" if kind == "wrong" else ("另解亮点卷" if sample["alternative"] else "满分卷")
                out[kind].append(dict(label=label, image=image, answer_html=answer,
                                      marks=sample_marks(sample["marks"], layout, assets.text)))
    return out


def _variants(card, variants, assets):
    candidates = {row["id"]: row for row in card.get("variant_candidates", ())}
    output = []
    for qid in card.get("variant_ids", ()):
        variant = variants.get(str(qid))
        if variant:
            kind = candidates[qid]["match"]
            output.append(dict(label=kind, stem_html=assets.fragment(variant["stem_html"], variant["assets"]),
                               answer_html=assets.fragment(variant["answer_html"], variant["assets"])))
    return output


def visible_praise(context, cards):
    labels = {item["id"]: item["label"] for card in cards for item in included_items(card)}
    return [(entry, labels.get(entry.get("item_id"))) for entry in context.get("praise", ())
            if "item_id" not in entry or entry["item_id"] in labels]


def _praise(context, cards, settings, assets):
    roster = context.get("roster") or {}
    output = []
    for entry, question in visible_praise(context, cards)[:6]:
        members = entry["student_ids"]
        names = [roster.get(str(sid), {}).get("name", "") for sid in members] if settings["praise_names"] else []
        output.append(dict(label=assets.text(entry["label"]), question=question, count=len(members), names=list(filter(None, names))))
    return output
