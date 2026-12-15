"""Assemble the playable classroom deck from a saved draft and its source."""
from __future__ import annotations

import re
from html import unescape

from backend.step_annotations import group_annotations, step_number
from .presentation_assets import PresentationAssets
from .samples import sample_image, sample_marks
from .topics import included_items, ordered_cards, recurring_topics
from .variants import selected_variant_content


_ANSWER_PART = re.compile(r"(?:\A|<br\s*/?>|；)\s*(?:【小题\s*)?[（(](\d+)[）)]】?\s*", re.I)
_PART_LABEL = re.compile(r"[（(](\d+)[）)]$")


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
        items = []
        for item in included_items(card):
            samples = (_samples(item, media, draft["session_id"], assets, crops, cancel_check)
                       if deep and card["kind"] != "choice" else None)
            for part in item["parts"]:
                if part["included"]:
                    items.append(_item(item, part, card["kind"], images, assets, samples))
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
    settings = deck["settings"]
    opening = theme_diagnosis = recap = None
    if card_id is None:
        if settings["opening"]:
            praise_names = settings["theme_names"] and settings["praise_names"]
            opening = dict(stats=context.get("stats") or {}, praise=_praise(context, ordered, praise_names, assets),
                           agenda=agenda)
        themes = _diagnostic_topics(deck, context, draft["class_name"], assets)
        if settings["opening"] or themes:
            theme_diagnosis = dict(themes=themes)
        if settings["recap"]:
            recap = dict(corrections=[
                dict(question=card["label"], parts=[item["label"] for item in card["items"] if item["subquestion"]])
                for card in cards.values()
            ])
    return dict(view=view, blocks=blocks, cards=cards, assets=assets.images, opening=opening, recap=recap,
                theme_diagnosis=theme_diagnosis,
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


def _short_note(assets, value, limit):
    cleaned = " ".join(unescape(re.sub(r"<[^>]+>", " ", str(value or ""))).split())
    cleaned = assets.text(cleaned, student=True)
    return cleaned if len(cleaned) <= limit else cleaned[:limit - 1] + "…"


def _wrong_answer_rows(item, assets):
    wrong = item.get("wrong_answers") or {}
    return [dict(answer_html=assets.fragment(group["answer_html"], student=True), count=group["count"],
                 tag=_short_note(assets, group.get("title"), 44), blank=False)
            for group in [*wrong.get("frequent", ()), *wrong.get("other", ())]]


def _distribution(item, kind, fallback, images, assets):
    dist = item.get("distribution") or {}
    correct = dist.get("correct")
    reference = assets.fragment(dist.get("answer_html") or item["answer_html"], images)
    if kind == "solution":
        return fallback[:6], None, "", item.get("attempts"), False
    groups = []
    for group in sorted(dist.get("groups", ()), key=lambda row: (-row["count"], row["answer"]))[:6]:
        note = group.get("note") or {}
        answer = group["answer_html"]
        if group.get("matches_answer"):
            answer = "与参考作答相同但未判为答对"
        groups.append(dict(answer_html=assets.fragment(answer, student=True), count=group["count"],
                           blank=group["blank"], correct=False,
                           tag=_short_note(assets, note.get("pattern") or note.get("reason") or note.get("category"), 44),
                           explanation=_short_note(assets, note.get("explanation"), 65)))
    groups = groups or fallback[:6]
    total = dist.get("total") or item.get("attempts")
    if correct is not None:
        remaining = (total or 0) - correct - sum(group["count"] for group in groups)
        if remaining > 0:
            groups.append(dict(answer_html="其他或无法归类的作答", count=remaining, correct=False))
        reveal = reference if kind == "choice" else ""
        groups.insert(0, dict(answer_html=reveal or "答对", count=correct, correct=True, blank=False))
    return groups, correct, reference, total, bool(dist.get("groups") or correct is not None)


def _specific_causes(errors, assets):
    causes = {}
    for error in sorted(errors, key=lambda entry: -(entry.get("count") or 0)):
        if error["predicted"] or error["source"] not in {"整理错因", "前问延续"} or not error.get("count"):
            continue
        title = _short_note(assets, error["title"], 44)
        if title and title not in causes:
            example = next((detail for detail in error["details"] if detail.strip()), error["transcript_html"])
            causes[title] = dict(title=title, count=error["count"], example=_short_note(assets, example, 65))
    return list(causes.values())[:3]


def _reference_for_part(item, part):
    answer = item["answer_html"]
    if len(item["parts"]) == 1:
        return answer, ""
    labels = [_PART_LABEL.search(entry["label"]) for entry in item["parts"]]
    markers = list(_ANSWER_PART.finditer(answer))
    if (not markers or markers[0].start() != 0 or not all(labels)
            or [int(match[1]) for match in markers] != [int(match[1]) for match in labels]):
        return "", answer
    index = item["parts"].index(part)
    end = markers[index + 1].start() if index + 1 < len(markers) else len(answer)
    return answer[markers[index].end():end].strip(), ""


def _item(item, part, kind, images, assets, samples):
    combined = len(item["parts"]) > 1
    steps = part["steps"]
    lost = sum(len(s.get("first_loss_students") or ()) for s in steps)
    diagnosis = []
    for index, step in enumerate(steps, 1):
        counts = step.get("counts") or {}
        observed = sum(counts.get(key, 0) for key in ("met", "independent", "carried", "blank"))
        if observed:
            diagnosis.append(dict(label=f"第 {index} 步", met=counts.get("met", 0), total=observed,
                                  first=len(step.get("first_loss_students") or ())))
    errors = [e for step in steps for e in step["errors"]]
    if not combined:
        errors.extend(item["errors_unplaced"])
    errors.sort(key=lambda e: (e["predicted"], not e["included"], -(e.get("count") or 0)))
    fallback = _wrong_answer_rows(item, assets) if not combined else []
    groups, correct, reference, total, has_distribution = (
        _distribution(item, kind, fallback, images, assets) if not combined else ([], None, "", None, False))
    note = next((e.get("title") for e in errors if not e["predicted"] and e.get("count")
                 and e["source"] != "批改记录"), "")
    avoid = note or next((g["tag"] for g in groups if g.get("tag")), "")
    if not avoid and kind != "solution":
        avoid = next((_phrase(s["hint_html"]) for s in steps if s["hint_html"]), "")
    solution = []
    for index, step in enumerate(steps, 1):
        html = [assets.fragment(fragment, images) for fragment in step["results_html"] if fragment]
        if html:
            solution.append(dict(label=assets.text(step.get("title") or f"第 {index} 步"), html=html))
    counts = (item.get("blank_line") or {}) if not combined else {}
    answer, shared_answer = _reference_for_part(item, part)
    placement = dict(id=f"{item['id']}::{part['key']}" if combined else item["id"],
                     label=part["label"] or item["label"], subquestion=bool(part["label"]),
                     rate=item.get("rate") if not combined else None, lost=item["lost"], distribution=groups,
                     wrong_answers=fallback[:6], correct=correct, correct_answer_html=reference,
                     distribution_total=total, has_distribution=has_distribution, diagnosis=diagnosis,
                     causes=_specific_causes(errors, assets) if kind == "solution" else [], first_total=lost,
                     blank=counts.get("blank") or None, review=counts.get("review") or None,
                     avoid=_short_note(assets, avoid, 65), answer_html=assets.fragment(answer, images),
                     shared_answer_html=assets.fragment(shared_answer, images), solution=solution,
                     analysis_html=[assets.fragment(step["hint_html"], images) for step in steps
                                    if kind in {"choice", "fill"} and step.get("hint_html")])
    if samples is not None:
        selected = _part_samples(samples, item, steps) if combined else samples
        placement["samples"] = {kind: [_annotated_sample(sample) for sample in pool]
                                for kind, pool in selected.items()}
    return placement


def _annotated_sample(sample):
    # 合并给分题要先按小问筛选、重编号，再合并同处的笔迹框。
    notes = [dict(mark, label=step_number(mark["step"])) for mark in sample["marks"]]
    return dict(sample, marks=notes, frames=group_annotations(notes))


def _part_samples(samples, item, steps):
    displayed = {step["id"]: number for number, step in enumerate(steps, 1)}
    original = (step for part in item["parts"] for step in part["steps"])
    numbers = {index: displayed[step["id"]] for index, step in enumerate(original, 1) if step["id"] in displayed}
    return {kind: [{**sample, "label": sample["label"] + " · 整题题区",
                    "marks": [dict(mark, step=numbers[mark["step"]]) for mark in sample["marks"]
                              if mark["step"] in numbers]} for sample in pool] for kind, pool in samples.items()}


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


def _diagnostic_topics(deck, context, class_name, assets):
    roster = context.get("roster") or {}
    output = []
    for topic in recurring_topics(deck):
        names = []
        if deck["settings"]["theme_names"]:
            for sid in topic["student_ids"]:
                student = roster.get(str(sid), {})
                if name := student.get("name"):
                    group = assets.text(student.get("class_name"))
                    names.append(f"{name}（{group}）" if not class_name and group else name)
        output.append(dict(title=assets.text(topic["title"], student=True), questions=topic["questions"],
                           count=len(topic["student_ids"]), names=names))
    return output


def _praise(context, cards, show_names, assets):
    roster = context.get("roster") or {}
    output = []
    for entry, question in visible_praise(context, cards)[:6]:
        members = entry["student_ids"]
        names = [roster.get(str(sid), {}).get("name", "") for sid in members] if show_names else []
        output.append(dict(label=assets.text(entry["label"]), question=question, count=len(members), names=list(filter(None, names))))
    return output
