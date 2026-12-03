"""Post-splitting duplicate pre-check for a config source.

Runs the same bank matching the generation job performs before model calls
(exact content key, uncertain-image stem match, near-duplicate hint) and
reports per-question results from the existing identities and wording
statistics maintained at question-bank writes. Reads never rebuild them.
"""
from __future__ import annotations

import html
import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from typing import Any

from question_bank.models.question import normalize_identity_text
from question_bank.taxonomy.curriculum_catalog import infer_curriculum_volume_from_text

from .sources import ConfigSourceService

_IMAGE_MARKER = re.compile(r"\[\[IMAGE:[^\]|]*?(?:\|[^\]]*)?\]\]", re.I | re.S)
_SUP_TAG = re.compile(r"<sup[^>]*>(.*?)</sup\s*>", re.I | re.S)
_SUB_TAG = re.compile(r"<sub[^>]*>(.*?)</sub\s*>", re.I | re.S)
_HTML_TAG = re.compile(r"<[^>]+>")

_SAME_SESSION_REASON = "题库中的相同题目来自本场考试此前的入库，不算重复。"

_REASON_BY_KIND = {
    "exact_reusable": "题库已有相同题目，生成时将复用已有分析，不调用 AI。",
    "exact_needs_analysis": "题库已有同题，但旧分析无法复用。请在本题选择按本卷材料重新分析，确认本次费用后发送。",
    "image_uncertain": "题库存在相同题干的带图题，图片内容需人工核对。",
    "answer_conflict": "参考答案与题库候选不同。请先对照题目，确认是否为同一题。",
    "same_session": _SAME_SESSION_REASON,
}


def _plain_text(text: object, *, limit: int) -> str:
    """Reduce stored markup to plain text the UI can render as a string."""
    cleaned = _SUP_TAG.sub(lambda m: "^" + m.group(1), str(text or ""))
    cleaned = _SUB_TAG.sub(lambda m: "_" + m.group(1), cleaned)
    cleaned = _HTML_TAG.sub("", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = _IMAGE_MARKER.sub("[图]", cleaned)
    cleaned = normalize_identity_text(cleaned)
    return cleaned[:limit]


def _plain_excerpt(text: object, *, limit: int = 80) -> str:
    return _plain_text(text, limit=limit)


def _session_linked_bank_ids(conn: Any, session_id: int) -> set[int]:
    return {
        int(row["bank_question_id"])
        for row in conn.execute(
            """SELECT DISTINCT bank_question_id FROM grading_question_links
               WHERE grading_session_id = ? AND status <> 'rejected'""",
            (str(session_id),),
        )
    }


def _bank_question_meta(conn: Any, question_ids: set[int]) -> dict[int, dict[str, Any]]:
    if not question_ids:
        return {}
    marks = ",".join("?" for _ in question_ids)
    rows = conn.execute(
        f"""SELECT q.id, q.question_number, q.question_text, q.answer_text,
                   p.title AS paper_title
            FROM questions q LEFT JOIN papers p ON p.id = q.paper_id
            WHERE q.id IN ({marks})""",
        sorted(question_ids),
    ).fetchall()
    return {int(row["id"]): dict(row) for row in rows}


def _source_same_questions(conn: Any, keys: list[str], *, bank_path: Path, data_root: Path) -> Any:
    """按已保存的文字身份限定同题候选，代表题仍沿用原排名规则。"""
    from question_bank.services.duplicate_analysis_copy_service import content_index_lookup
    from question_bank.services.question_identity import SameQuestionIndex, _text_identity_map, text_identity_from_exact_key
    from question_bank.services.question_projection import attach_projection

    wanted = {identity for key in keys if (identity := text_identity_from_exact_key(key))}
    index = SameQuestionIndex(exact=content_index_lookup(conn, keys))
    attach_projection(conn, bank_path, data_root)
    if not wanted:
        return index
    digests = sorted(hashlib.sha256(value.encode("utf-8")).hexdigest() for value in wanted)
    marks = ",".join("?" for _ in digests)
    rows = conn.execute(f"""SELECT idx.question_id, idx.content_key
        FROM proj.question_original_identity original
        JOIN question_content_index idx ON idx.question_id=original.question_id
        JOIN questions q ON q.id=idx.question_id LEFT JOIN papers p ON p.id=q.paper_id
        WHERE original.text_key IN ({marks}) AND COALESCE(q.is_deleted,0)=0
            AND COALESCE(p.import_status,'')<>'deleted'""", digests).fetchall()
    index.text.update(_text_identity_map(conn, rows, wanted=wanted))
    return index


def _source_near_candidate_ids(conn: Any, questions: list[tuple[str, str]]) -> dict[str, list[int]]:
    """查写入时保存的长度和字符频次，只排除原相似度不可能达到 0.7 的题。"""
    from question_bank.services.similarity_service import question_text_profile

    targets = []
    for reference, text in questions:
        profile = question_text_profile(text)
        if profile.normalized:
            targets.append({"ref": reference, "length": len(profile.normalized),
                            "grams": len(profile.ngrams), "counts": list(profile.char_counts.items())})
    if not targets:
        return {}
    import numpy as np
    from itertools import groupby

    profiles = conn.execute("""SELECT question_id,normalized_length,ngram_count
        FROM proj.question_wording_profile WHERE normalized_length>0 ORDER BY question_id""").fetchall()
    if not profiles:
        return {}
    positions = {int(row[0]): index for index, row in enumerate(profiles)}
    lengths = np.array([row[1] for row in profiles], dtype=np.int64)
    grams = np.array([row[2] for row in profiles], dtype=np.int64)
    wanted: dict[str, list[tuple[int, int]]] = {}
    for target_index, target in enumerate(targets):
        for character, count in target["counts"]:
            wanted.setdefault(character, []).append((target_index, count))
    shared = np.zeros((len(targets), len(profiles)), dtype=np.int64)
    rows = conn.execute("""SELECT character,question_id,occurrences FROM proj.question_wording_character
        WHERE character IN (SELECT value FROM json_each(?)) ORDER BY character,question_id""",
        (json.dumps(sorted(wanted), ensure_ascii=False),))
    for character, entries in groupby(rows, key=lambda row: row[0]):
        posting = [(positions[int(row[1])], int(row[2])) for row in entries if int(row[1]) in positions]
        if not posting:
            continue
        indices, counts = np.asarray(posting, dtype=np.int64).T
        for target_index, count in wanted[character]:
            shared[target_index, indices] += np.minimum(counts, count)
    result: dict[str, list[int]] = {}
    for index, target in enumerate(targets):
        common = shared[index]
        sequence_bound = 2.0 * common / (lengths + target["length"])
        gram_upper = np.minimum(np.minimum(common, grams), target["grams"])
        jaccard_bound = gram_upper / (grams + target["grams"] - gram_upper)
        selected = np.flatnonzero(np.maximum(sequence_bound, jaccard_bound) >= 0.69995)
        result[target["ref"]] = [int(profiles[position][0]) for position in selected]
    return result



def _source_near_questions(conn: Any, question_ids: list[int]) -> list[dict[str, Any]]:
    if not question_ids:
        return []
    rows = conn.execute("""SELECT q.id,q.question_text,q.question_type,
            q.question_number,p.title AS paper_title FROM questions q LEFT JOIN papers p ON p.id=q.paper_id
            WHERE q.id IN (SELECT value FROM json_each(?)) AND COALESCE(q.is_deleted,0)=0
                AND COALESCE(p.import_status,'')<>'deleted' ORDER BY q.id""", (json.dumps(question_ids),))
    return [{"id": int(row["id"]), **{key: str(row[key] or "") for key in
             ("question_text", "question_type", "question_number", "paper_title")}} for row in rows]


def _source_uncertain_images(conn: Any, sources: tuple[Any, ...]) -> dict[str, int]:
    from question_bank.services.duplicate_analysis_copy_service import _exam_original_text

    targets = {}
    for source in sources:
        if not any(image.role == "question" for image in source.question.images):
            continue
        stem = normalize_identity_text(re.sub(r"\[\[IMAGE:.*?\]\]", "",
            _exam_original_text({"question_text": source.question.tagging_context.question_text}), flags=re.I | re.S))
        if stem:
            targets[source.source_question_ref] = hashlib.sha256(stem.encode("utf-8")).hexdigest()
    if not targets:
        return {}
    rows = conn.execute("""SELECT w.image_stem_key,MIN(q.id) FROM proj.question_wording_profile w
        JOIN questions q ON q.id=w.question_id LEFT JOIN papers p ON p.id=q.paper_id
        WHERE w.image_stem_key IN (SELECT value FROM json_each(?)) AND COALESCE(q.is_deleted,0)=0
            AND COALESCE(p.import_status,'')<>'deleted'
            AND (q.has_images=1 OR (q.image_paths IS NOT NULL AND q.image_paths NOT IN ('','[]')))
        GROUP BY w.image_stem_key""", (json.dumps(sorted(set(targets.values()))),)).fetchall()
    matches = dict(rows)
    return {reference: int(matches[key]) for reference, key in targets.items() if key in matches}


def source_duplicate_preview(
    *,
    service: ConfigSourceService,
    session_id: int,
    session_name: str,
    question_bank_db_path: Path,
    data_root: Path,
    same_session_bank_ids: Iterable[int] = (),
) -> dict[str, Any]:
    """Classify each active-source question against the question bank.

    Raises ``ConfigSourceError`` subclasses for source problems; any other
    failure propagates to the router which answers with an unavailable 5xx —
    duplicate checking is advisory and never writes bank data or projections.
    """
    # Deferred imports keep the heavy matching pipeline out of the request
    # module's import graph.
    from backend.jobs.config_generation import config_analysis_source_questions
    from question_bank.importers.batch_importer import (
        _DuplicateIndex,
        _near_duplicate_hint,
    )
    from question_bank.parsers.paper_text import ParsedQuestion
    from question_bank.services.duplicate_analysis_copy_service import (
        _final_choice_letters,
        analysis_source_exact_key,
        source_answers_conflict,
    )
    from question_bank.services.question_identity import (
        reusable_same_question_analysis,
    )

    record = service.load_active_record(session_id=session_id, question_media_only=True)
    result: dict[str, Any] = {
        "source_id": record.source_id,
        "source_revision": record.source_revision,
        "items": [],
    }
    if not record.private_blocks:
        return result
    prepared = service.prepare_generation_input(record, (), "batched", ())
    # The exact key never reads volume metadata; it only feeds the analysis
    # input's tagging context, so an unresolved volume falls back to a neutral
    # id instead of blocking the pre-check.
    volume = infer_curriculum_volume_from_text(
        " ".join(
            item for item in (str(session_name or ""), record.safe_filename) if item
        )
    )
    volume_id = str(volume["id"]) if isinstance(volume, dict) else "unresolved"
    sources, blocks = config_analysis_source_questions(
        prepared.confirmed_blocks,
        prepared.question_images,
        curriculum_volume_id=volume_id,
        volume=volume if isinstance(volume, dict) else {},
    )
    bank_path = Path(question_bank_db_path)
    if not sources or not bank_path.is_file():
        return result
    keys: dict[str, str] = {}
    for source in sources:
        key = analysis_source_exact_key(source.question, data_root=data_root)
        if key:
            keys[source.source_question_ref] = key
    if not keys:
        return result

    # Application startup checks the schema. A preview must not repeat database
    # initialization, integrity checks or knowledge-tag backfills on every read.
    with closing(sqlite3.connect(bank_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        # Same stem text, options and formulas merge at import even when the
        # picture encodings differ; preview reports them like exact matches.
        same_questions = _source_same_questions(conn, list(keys.values()), bank_path=bank_path, data_root=data_root)
        uncertain = _source_uncertain_images(
            conn,
            tuple(
                source
                for source in sources
                if same_questions.match(keys.get(source.source_question_ref, "")) is None
            ),
        )
        near_candidates = _source_near_candidate_ids(conn, [
            (source.source_question_ref, str(block.get("question_text") or ""))
            for source, block in zip(sources, blocks, strict=True)
            if same_questions.match(keys.get(source.source_question_ref, "")) is None
            and source.source_question_ref not in uncertain
        ])
        linked_ids = _session_linked_bank_ids(conn, session_id) | {
            int(item) for item in same_session_bank_ids
        }
        matched_ids = {
            int(question_id)
            for question_id in uncertain.values()
        } | {
            match.question_id
            for source in sources
            if (match := same_questions.match(keys.get(source.source_question_ref, ""))) is not None
        }
        meta = _bank_question_meta(conn, matched_ids)

        def item(
            source: Any,
            kind: str,
            bank_id: int,
            *,
            similarity: float = 1.0,
            reason: str = "",
            bank_answer: str | None = None,
        ) -> dict[str, Any]:
            info = meta.get(int(bank_id), {})
            entry = {
                "question_id": source.source_question_ref,
                "kind": kind,
                "matched_question_id": int(bank_id),
                "matched_paper_title": str(info.get("paper_title") or ""),
                "matched_question_number": str(info.get("question_number") or ""),
                "similarity": float(similarity),
                "matched_question_excerpt": _plain_excerpt(
                    info.get("question_text")
                ),
                "reason": reason or _REASON_BY_KIND.get(kind, ""),
            }
            if kind == "answer_conflict" and bank_answer is not None:
                entry["bank_answer_text"] = _plain_text(bank_answer, limit=300)
                if _IMAGE_MARKER.search(bank_answer):
                    return entry
                letters = _final_choice_letters(bank_answer)
                # The override teachers apply when they pick the bank answer:
                # bare option letters when the bank marks a final choice,
                # otherwise the full cleaned answer text.
                entry["suggested_answer_override"] = (
                    "".join(sorted(letters))
                    if letters
                    else _plain_text(bank_answer, limit=20000)
                )
            return entry

        items: list[dict[str, Any]] = []
        for source, block in zip(sources, blocks, strict=True):
            reference = source.source_question_ref
            key = keys.get(reference)
            match = same_questions.match(key or "")
            exact_id = match.question_id if match is not None else None
            uncertain_id = uncertain.get(reference)
            if uncertain_id is not None and int(uncertain_id) in linked_ids:
                items.append(item(source, "same_session", int(uncertain_id)))
                continue
            if uncertain_id is not None:
                items.append(item(source, "image_uncertain", int(uncertain_id)))
                continue
            if exact_id is not None:
                bank_id = int(exact_id)
                same_session = bank_id in linked_ids
                bank_answer = str(meta.get(bank_id, {}).get("answer_text") or "")
                if (not same_session or source.question.answer_semantic_source == "images"
                        or _IMAGE_MARKER.search(bank_answer)) and source_answers_conflict(
                    bank_answer, source.question, data_root=data_root,
                    bank_question_number=meta.get(bank_id, {}).get("question_number", ""),
                ):
                    items.append(
                        item(
                            source,
                            "answer_conflict",
                            bank_id,
                            bank_answer=bank_answer,
                        )
                    )
                    continue
                if same_session:
                    items.append(item(source, "same_session", bank_id))
                    continue
                if (
                    reusable_same_question_analysis(
                        bank_path,
                        match=match,
                        target_question=source.question,
                        data_root=data_root,
                    )
                    is not None
                ):
                    items.append(item(source, "exact_reusable", bank_id))
                else:
                    items.append(item(source, "exact_needs_analysis", bank_id))
                continue
            candidate_ids = near_candidates.get(reference, [])
            if not candidate_ids:
                continue
            duplicate_index = _DuplicateIndex(
                data_root=data_root, questions=_source_near_questions(conn, candidate_ids),
            )
            hint = _near_duplicate_hint(
                ParsedQuestion(
                    question_number=str(block.get("question_number") or reference),
                    question_text=str(block.get("question_text") or ""),
                    source_file=str(record.safe_filename),
                    page_range="",
                    answer_text=str(block.get("answer_text") or "") or None,
                    question_type=str(block.get("question_type") or "") or None,
                ),
                duplicate_index,
            )
            if hint is None:
                continue
            bank_id = int(hint["matched_question_id"])
            if bank_id in linked_ids:
                items.append(item(source, "same_session", bank_id))
                continue
            if bank_id not in meta:
                meta.update(_bank_question_meta(conn, {bank_id}))
            hint_kind = str(hint.get("match_kind") or "")
            items.append(
                item(
                    source,
                    hint_kind if hint_kind in {"variant", "suspected"} else "suspected",
                    bank_id,
                    similarity=float(hint.get("similarity") or 0.0),
                    reason=str(hint.get("reason") or ""),
                )
            )
    result["items"] = items
    return result


__all__ = ["source_duplicate_preview"]
