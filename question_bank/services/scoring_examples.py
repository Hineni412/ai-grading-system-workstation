"""Read worked examples of an already classified exam task from the local bank."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

from question_bank.services.similar_question_ranker import clean_text
from question_bank.solution_evidence.part_assessments import load_profiles, reading
from question_bank.stored_json import load_stored_json


def task_kinds(parts) -> frozenset[str]:
    return frozenset(task["kind"] for part in parts for task in part.get("tasks", ())
                     if task.get("kind"))


def stem_key(text: str) -> str:
    return clean_text(re.sub(r"〔题图\d+〕|\[图片\]", "", text or ""))


@dataclass(frozen=True)
class ScoringExample:
    stem: str
    answer: str
    approved: bool
    parts: tuple[dict, ...]
    tasks: frozenset[str]


def scoring_examples(db_path: Path, data_root: Path, *, topics: set[str],
                     exclude_stems: set[str], exclude_ids: set[int]) -> dict[str, list[ScoringExample]]:
    """Only read published papers. Verify each current solution against its source.

    A type label alone does not establish that an old solution is still current.
    Never use student work, exam results or model request logs as examples.
    """
    result = defaultdict(list)
    if not topics:
        return result
    with reading(db_path) as conn:
        candidates = conn.execute("""
            SELECT DISTINCT q.id, q.question_text, q.answer_text, t.tag_value,
                            e.parts, e.source_hash
              FROM question_tags t
              JOIN questions q ON q.id=t.question_id
              JOIN papers p ON p.id=q.paper_id
              JOIN essay_task_records e ON e.question_id=q.id AND e.active=1
             WHERE t.tag_type='knowledge_point' AND t.tag_value IN (SELECT value FROM json_each(?))
               AND p.deleted_at IS NULL AND p.import_status='imported'
               AND q.is_deleted=0 AND q.needs_review=0 AND q.needs_image_review=0
               AND q.question_type='解答题' AND length(trim(q.question_text))>0
             ORDER BY q.id
        """, (json.dumps(sorted(topics)),))
        rows = [r for r in candidates if r["id"] not in exclude_ids
                and stem_key(r["question_text"]) not in exclude_stems]
        profiles = load_profiles(db_path, sorted({r["id"] for r in rows}), connection=conn,
                                 verify_source=True, data_root=data_root)
        for row in rows:
            profile = profiles.get(row["id"], {})
            if not profile.get("available") or profile["evidence_source_hash"] != row["source_hash"]:
                continue
            approved = profile["evidence_status"] == "approved"
            answer = str(row["answer_text"] or "").strip()
            if not approved and not answer:
                continue
            try:
                tasks = load_stored_json(row["parts"])
                parts = profile["evidence"]["parts"]
                if [p["part_id"] for p in tasks] != [p["part_id"] for p in parts]:
                    continue
                if any(not (p.get("full_answer") or p.get("canonical_answer"))
                       or not p.get("response_mode") or not p.get("evidence_points")
                       or not all(s.get("target") for s in p["evidence_points"]) for p in parts):
                    continue
                kinds = task_kinds(tasks)
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if kinds:
                result[row["tag_value"]].append(ScoringExample(
                    row["question_text"], answer, approved, tuple(parts), kinds))
    return result
