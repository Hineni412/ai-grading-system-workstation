"""Adopt locally reviewed part classifications from a JSONL handoff, or undo one batch."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime

from question_bank.essay_tasks import classify_parts, packed, part_layout
from question_bank.services.essay_tasks import current_profile, save_tasks, store_parts
from question_bank.services.question_revision import question_revision


def _rows(path):
    seen = set()
    with path.open(encoding="utf-8-sig") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            qid = row["question_id"]
            if (type(qid) is not int or qid in seen or row.get("source") not in ("ai", "local")
                    or not row.get("revision") or not row.get("evidence_version_id")
                    or not isinstance(row.get("parts"), list)):
                raise ValueError(f"交接文件第 {line_no} 行的题号、来源、版本或小问无效")
            seen.add(qid)
            yield row


def _adopt(conn, bank, root, row, batch, installed, apply):
    qid = row["question_id"]
    eligible = conn.execute(
        """SELECT 1 FROM questions q JOIN papers p ON p.id=q.paper_id
           WHERE q.id=? AND q.question_type='解答题' AND q.is_deleted=0
           AND COALESCE(p.import_status,'')<>'deleted'
           AND NOT EXISTS (SELECT 1 FROM question_duplicate_links d WHERE d.question_id=q.id)""",
        (qid,)).fetchone()
    if not eligible:
        return "不在当前规范题范围"
    old = conn.execute("SELECT parts,source_hash,layout FROM essay_task_records WHERE question_id=? AND active=1",
                       (qid,)).fetchone() if installed else None
    previous = json.loads(old[0]) if old else []
    if any(p.get("batch") == batch for p in previous):
        return "本批已采用"
    profile = current_profile(bank, conn, qid, root)
    if profile.get("evidence_version_id") != row["evidence_version_id"]:
        return "小问版本已更新"
    layout = part_layout(profile["evidence"])
    if not layout:
        return "小问位置待核对"
    # A teacher may have classified one part since this file was reviewed.
    if row["revision"] != question_revision(conn, qid) and not (
            old and old["source_hash"] == profile["evidence_source_hash"] and old["layout"] == packed(layout)
            and any(p.get("source") == "manual" for p in previous)):
        return "题目已更新"
    parts = classify_parts(layout, row["parts"], previous=previous, source=row["source"], batch=batch)
    reviewed = any(p.get("batch") == batch for p in parts)
    if any(p["tasks"] for p in parts) and not reviewed:
        return "保留已有分类"
    if apply and reviewed:
        save_tasks(conn, bank, qid, row["parts"], source=row["source"], data_root=root,
                   expected_hash=profile["evidence_source_hash"], profile=profile, batch=batch)
    if not any(p["tasks"] for p in parts):
        return "尚未判出"
    return "部分已判" if any(p["pending_reason"] for p in parts) else "全部已判"


def _rollback(conn, batch, apply):
    counts = Counter()
    records = conn.execute(
        """SELECT question_id, source_hash, layout, parts, active FROM essay_task_records
           WHERE EXISTS (SELECT 1 FROM json_each(parts) p WHERE json_extract(p.value,'$.batch')=?)""",
        (batch,)).fetchall()
    for qid, source_hash, layout_json, encoded, active in records:
        layout, parts = json.loads(layout_json), json.loads(encoded)
        empty = {p["part_id"]: p for p in classify_parts(layout, [], source="")}
        restored = [p.get("previous") or empty[p["part_id"]] if p.get("batch") == batch else p for p in parts]
        if apply:
            if active:
                store_parts(conn, qid, source_hash, layout, restored)
            else:
                # An obsolete source stays archived when its batch is withdrawn.
                from question_bank.essay_tasks import describe
                summary, _, _ = describe(restored)
                conn.execute("UPDATE essay_task_records SET parts=?,summary=? WHERE question_id=? AND source_hash=? AND layout=?",
                             (packed(restored), summary, qid, source_hash, layout_json))
        counts["可撤回题数"] += 1
        counts["撤回小问数"] += sum(p.get("batch") == batch for p in parts)
    return counts


def run(bank, root, path, batch, *, apply=False, rollback=False):
    from tools.maintain_question_bank import readonly, snapshot
    rows = list(_rows(path)) if not rollback else []
    uri = bank.resolve().as_uri()
    with closing(readonly(bank)) as conn:
        installed = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='essay_task_records'").fetchone())
    if apply and not installed:
        raise ValueError("请先完成题库结构升级")
    report = {"批次": batch, "候选题数": len(rows), "执行": apply, "分类表已安装": installed, "模型请求": 0}
    if apply:
        from update_tools.backup_core import compress_database_snapshot
        target = root / "backups" / ("question_bank_before_essay_tasks_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".db")
        target.parent.mkdir(parents=True, exist_ok=True)
        snapshot(bank, target)
        report["备份"] = str(compress_database_snapshot(target))
    counts = Counter()
    with closing(sqlite3.connect(uri + ("?mode=rw" if apply else "?mode=ro"), uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        if rollback and installed:
            with conn:
                if apply:
                    conn.execute("BEGIN IMMEDIATE")
                counts.update(_rollback(conn, batch, apply))
        for row in rows:
            with conn:
                if apply:
                    conn.execute("BEGIN IMMEDIATE")
                state = _adopt(conn, bank, root, row, batch, installed, apply)
            counts[state] += 1
    report["结果"] = dict(counts)
    return report
