"""Persist part classifications and their teacher-facing filter index together."""
from __future__ import annotations

import json

from question_bank.essay_tasks import classify_parts, describe, packed, part_layout
from question_bank.solution_evidence.part_assessments import load_profiles


def current_profile(db_path, conn, qid, data_root=None):
    profile = load_profiles(db_path, [qid], connection=conn, data_root=data_root).get(qid, {})
    return profile if profile.get("available") else {}


def synchronize_profiles(conn, profiles, question_ids):
    """Called by the existing evidence writer, including a teacher's part edits."""
    if not question_ids:
        return
    active = conn.execute(
        "SELECT question_id,source_hash,layout FROM essay_task_records WHERE active=1 "
        "AND question_id IN (SELECT value FROM json_each(?))", (packed(list(question_ids)),))
    for qid, source_hash, layout in active.fetchall():
        profile = profiles.get(qid, {})
        if (profile.get("available") and source_hash == profile.get("evidence_source_hash")
                and layout == packed(part_layout(profile["evidence"]))):
            continue
        conn.execute("UPDATE essay_task_records SET active=0 WHERE question_id=? AND active=1", (qid,))


def store_parts(conn, qid, source_hash, layout, parts):
    encoded = packed(parts)
    shape = packed(layout)
    old = conn.execute("SELECT id,parts,active FROM essay_task_records WHERE question_id=? "
                       "AND source_hash=? AND layout=?", (qid, source_hash, shape)).fetchone()
    if old and old[2] and old[1] == encoded:
        return False
    summary, hits, whole = describe(parts)
    conn.execute("UPDATE essay_task_records SET active=0 WHERE question_id=? AND active=1 AND "
                 "(source_hash<>? OR layout<>?)", (qid, source_hash, shape))
    record_id = conn.execute(
        """INSERT INTO essay_task_records(question_id,source_hash,layout,parts,summary)
           VALUES(?,?,?,?,?) ON CONFLICT(question_id,source_hash,layout) DO UPDATE SET
           parts=excluded.parts,summary=excluded.summary,active=1 RETURNING id""",
        (qid, source_hash, shape, encoded, summary)).fetchone()[0]
    conn.execute("DELETE FROM essay_task_hits WHERE record_id=?", (record_id,))
    conn.executemany("INSERT INTO essay_task_hits(record_id,term,whole,labels) VALUES(?,?,?,?)",
                     ((record_id, term, int(term in whole), packed(labels)) for term, labels in hits.items()))
    return True


def save_tasks(conn, db_path, qid, incoming, *, source, data_root=None, expected_hash="",
               expected_layout=None, batch="", profile=None):
    question = conn.execute("SELECT question_type FROM questions WHERE id=? AND is_deleted=0", (qid,)).fetchone()
    if question is None or question[0] != "解答题":
        raise ValueError("仅可为在用解答题保存解答任务")
    profile = profile if profile is not None else current_profile(db_path, conn, qid, data_root)
    if not profile:
        raise ValueError("当前小问资料不可用")
    source_hash = profile["evidence_source_hash"]
    layout = part_layout(profile["evidence"])
    if not layout:
        raise ValueError("小问标识缺失或重复，请先核对解题资料")
    if (expected_hash and expected_hash != source_hash) or (expected_layout is not None and expected_layout != layout):
        raise ValueError("题面或小问已变化，请重新核对")
    row = conn.execute("SELECT parts,active FROM essay_task_records WHERE question_id=? AND source_hash=? "
                       "AND layout=?", (qid, source_hash, packed(layout))).fetchone()
    if row and not row[1]:
        checked = load_profiles(db_path, [qid], connection=conn, data_root=data_root, verify_source=True).get(qid, {})
        if not checked.get("available") or checked.get("evidence_source_hash") != source_hash:
            raise ValueError("原题内容已变化，请先更新解题资料")
    previous = json.loads(row[0]) if row else []
    parts = classify_parts(layout, incoming, previous=previous, source=source, batch=batch)
    if source == "manual" and not incoming:
        raise ValueError("请选择要修订的小问")
    if batch:
        before = {p["part_id"]: p for p in previous}
        for p in parts:
            prior = before.get(p["part_id"])
            if p.get("batch") == batch and prior and prior.get("batch") != batch:
                p["previous"] = prior
    return store_parts(conn, qid, source_hash, layout, parts)


def add_matching_labels(conn, summaries, terms):
    for qid, term, labels in conn.execute(
            "SELECT r.question_id,h.term,h.labels FROM essay_task_records r JOIN essay_task_hits h "
            "ON r.id=h.record_id WHERE r.active=1 AND r.question_id IN (SELECT value FROM json_each(?)) "
            "AND h.term IN (SELECT value FROM json_each(?))", (packed(list(summaries)), packed(terms))):
        summaries[qid]["matches"][term] = json.loads(labels)


def task_details(conn, db_path, qid, data_root=None):
    row = conn.execute("SELECT parts FROM essay_task_records WHERE question_id=? AND active=1", (qid,)).fetchone()
    if row:
        return [{k: v for k, v in part.items() if k not in ("previous", "batch")} for part in json.loads(row[0])]
    profile = current_profile(db_path, conn, qid, data_root)
    return classify_parts(part_layout(profile.get("evidence", {})), [], source="") if profile else []


def add_filter(where, params, terms, mode):
    for term in dict.fromkeys(terms):
        where.append("q.id IN (SELECT r.question_id FROM essay_task_hits h JOIN essay_task_records r "
                     "ON r.id=h.record_id WHERE r.active=1 AND h.term=?" +
                     (" AND h.whole=1)" if mode == "all" else ")"))
        params.append(term)
