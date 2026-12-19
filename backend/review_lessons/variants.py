"""Read published bank questions for classroom variations."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path

from question_bank.recommendation.target_matching import load_question_facets
from question_bank.services.question_projection import same_type_question_ids
from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable
from question_bank.services.stem_printing import clean_stem_text

from . import solution
from .topics import ordered_cards


def _read_bank(path):
    connection = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    connection.execute("PRAGMA query_only=ON")
    connection.row_factory = sqlite3.Row
    return closing(connection)


def _live_questions(connection, ids):
    if not ids:
        return {}
    return {row["id"]: dict(row) for row in connection.execute(
        """SELECT q.id, q.difficulty, q.question_text, q.answer_text, q.question_number, p.title
           FROM questions q LEFT JOIN papers p ON p.id=q.paper_id
           WHERE q.is_deleted=0 AND COALESCE(p.import_status,'')<>'deleted'
           AND q.id IN (SELECT value FROM json_each(?))""", (json.dumps(sorted(ids)),))}


def attach_variants(cards, bank_path, data_root, resolver=None):
    for card in cards.values():
        card["variant_candidates"] = []
        card["shenzhen_match"] = False
    linked = {item["bank_id"] for card in cards.values() for item in card["items"] if item.get("bank_id")}
    if not linked or not Path(bank_path).is_file():
        return
    type_keys = {item["type_key"] for card in cards.values() for item in card["items"] if item.get("type_key")}
    step_keys = {key for card in cards.values() for key in card.get("key_steps", ())}
    by_type, by_step = defaultdict(set), defaultdict(set)
    with _read_bank(bank_path) as connection:
        try:
            matches = set(same_type_question_ids(connection, bank_path, data_root))
        except (QuestionBankSnapshotUnavailable, sqlite3.OperationalError):
            matches = set()
        for row in connection.execute(
                """SELECT question_id,tag_value FROM question_tags WHERE tag_type='knowledge_point'
                   AND tag_value IN (SELECT value FROM json_each(?))""", (json.dumps(sorted(type_keys)),)):
            by_type[row["tag_value"]].add(row["question_id"])
        if resolver and step_keys:
            facets = load_question_facets(bank_path, resolver, association_skill_keys=sorted(step_keys),
                                          include_practice_observations=False)
            for qid, facet in facets.items():
                for key in step_keys.intersection(facet["skill_keys"]):
                    by_step[key].add(qid)
        available = _live_questions(connection, (set().union(*by_type.values(), *by_step.values()) | linked))
    for card in cards.values():
        source = {i["bank_id"] for i in card["items"] if i.get("bank_id")}
        if not source:
            continue
        card["shenzhen_match"] = bool(matches.intersection(source))
        types = {qid for item in card["items"] for qid in by_type.get(item.get("type_key"), ())}
        steps = {qid for key in card.get("key_steps", ()) for qid in by_step.get(key, ())}
        difficulty = (available.get(card.get("bank_id")) or {}).get("difficulty")
        candidates = [_candidate(available[qid], qid in types, qid in steps, difficulty)
                      for qid in (types | steps).difference(linked) & available.keys()
                      if available[qid]["question_text"]]
        candidates.sort(key=lambda row: row.pop("_sort"))
        card["variant_candidates"] = candidates[:10]


def _candidate(row, same_type, same_step, difficulty):
    number = str(row.get("question_number") or "").strip()
    title = str(row.get("title") or "").strip()
    label = " · ".join(part for part in (title, f"第 {number} 题" if number else "") if part)
    try:
        gap = abs(float(row["difficulty"]) - float(difficulty))
    except (TypeError, ValueError):
        gap = float("inf")
    return {"id": row["id"], "difficulty": row.get("difficulty"), "label": label or f"题库题 {row['id']}",
                "preview": " ".join(solution.IMAGE_MARK.sub("", clean_stem_text(row["question_text"])).split())[:100],
                "match": "同主题型、同关键步骤" if same_type and same_step else "同主题型" if same_type else "同关键步骤",
                "_sort": (not (same_type and same_step), not same_type, gap, row["id"])}


def selected_variant_ids(deck, cards=None):
    return list(dict.fromkeys(qid for card in (ordered_cards(deck) if cards is None else cards) if card["tier"] == "精讲"
                              for qid in card.get("variant_ids", ())))


def live_variant_ids(deck, bank_path, *, ids=None):
    if ids is None:
        ids = selected_variant_ids(deck)
    if not ids or not Path(bank_path).is_file():
        return []
    with _read_bank(bank_path) as connection:
        live = _live_questions(connection, ids)
    return [qid for qid in ids if qid in live]


def selected_variant_content(deck, bank_path, data_root, *, cards=None, ids=None):
    if ids is None:
        ids = selected_variant_ids(deck, cards)
    if not ids or not Path(bank_path).is_file():
        return {}
    with _read_bank(bank_path) as connection:
        rows = _live_questions(connection, ids)
    output = {}
    for qid, row in rows.items():
        entry = solution.bank_entry(qid, row, bank_path, data_root)
        stem = solution.stem_preview(qid, bank_path, data_root, bank_entry=entry)
        answer = solution.section_html(entry, entry["解答"] or entry["pre"])
        output[str(qid)] = {
            "stem_html": stem["stem_html"] or solution.inline_math_html(clean_stem_text(row["question_text"])),
            "answer_html": answer or solution.inline_math_html(row["answer_text"]),
            "assets": {**stem["assets"], **entry["assets"]},
        }
    return output
