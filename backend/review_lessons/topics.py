"""Classroom order and topics shared by the player export and teacher handout."""
from __future__ import annotations

from collections import defaultdict


VIEWS = ("chapter", "paper", "themes")
THEME_ORDER = "theme-order"


def included_items(card):
    return [item for item in card["items"] if any(part["included"] for part in item["parts"])]


def is_arranged(card):
    return card["arranged"] and card["tier"] != "不讲" and bool(included_items(card))


def _topics(cards, order, *, all_items=False):
    by_topic = {}
    for cid in order:
        for item in cards[cid]["items"] if all_items else included_items(cards[cid]):
            for topic in item.get("topics", ()):
                entry = by_topic.setdefault(topic["key"], {**topic, "cards": {}})
                entry["cards"][cid] = None
    return sorted(by_topic.values(), key=lambda t: (t["kind"] != "cause", -len(t["cards"])))


def theme_blocks(cards, order):
    """Each block shares one actual topic, including when two topics overlap."""
    arranged = [cid for cid in order if is_arranged(cards[cid])]
    remaining = set(arranged)
    blocks = []
    for topic in _topics(cards, arranged):
        members = [cid for cid in topic["cards"] if cid in remaining]
        if len(members) >= 2:
            blocks.append(_block(topic["key"], topic["title"], members))
            remaining.difference_update(members)
    assigned = set(arranged) - remaining
    supplement = [cid for cid in order if cid not in assigned]
    if supplement:
        blocks.append(_block("theme-supplement", "补充题", supplement, kind="supplement"))
    return blocks


def _block(key, title, members, *, kind="block"):
    return dict(id=key, title=title, cards=members, rate=None, kind=kind, volume="")


def ordered_cards(deck):
    return [deck["cards"][cid] for block in deck["views"][deck["view"]] for cid in block["cards"]
            if is_arranged(deck["cards"][cid])]


def recurring_topics(deck):
    """Rank observed cross-question causes by affected students, once per cause."""
    order, all_cards = deck["card_order"], deck["cards"]
    affected = defaultdict(set)
    for cid in order:
        for item in all_cards[cid]["items"]:
            for topic in item.get("topics", ()):
                affected[topic["key"]].update(topic.get("student_ids", ()))
    groups = [topic for topic in _topics(all_cards, order, all_items=True)
              if topic["kind"] == "cause" and len(topic["cards"]) > 1 and affected[topic["key"]]]
    groups.sort(key=lambda t: (-len(affected[t["key"]]), -len(t["cards"])))
    return [dict(title=topic["title"], questions=[all_cards[cid]["label"] for cid in topic["cards"]],
                 student_ids=sorted(affected[topic["key"]])) for topic in groups[:4]]
