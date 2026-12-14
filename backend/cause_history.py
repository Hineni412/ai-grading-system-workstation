"""历史解答题文本重跑入口。默认只读预演，写入须显式传入 apply=True 和内容模型。"""

from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

from backend.class_analysis import (
    ClassAnalysisStateStore, _saved_evidence_members, _step_units, save_summary, summary_sources,
)
from backend.error_causes import BLANK, MECHANISMS, UNKNOWN
from backend.mechanism_analysis import mechanism_index
from backend.question_summary import request_summary, summary_prompt, summary_result, units
from backend.session_analysis import assemble_session_analysis


def _attach_legacy(source, state, data):
    """同一批语可能对应不同旧错因。按学生拆开后再分配无身份的临时编号。"""
    qid = source["question_id"]
    old = {}
    for row in ((state.get("error_records") or {}).get(qid) or {}).get("records") or []:
        parts = [str(row[k]) for k in ("pattern", "manifestation") if row.get(k)]
        old.setdefault(row.get("student_id"), []).extend(parts)
    # 早期考试可能只有讲评分组，没有物化记录。始终读取首次保留的旧版，防止重试把新总结当输入。
    prior = (state.get("mechanism_history") or {}).get(qid) or {}
    saved = prior.get("previous_summary", ((state.get("cause_analysis") or {}).get("questions") or {}).get(qid)) or {}
    original = saved.get("input") or {}
    if original.get("evidence") and not saved.get("local_only_partial"):
        members = _saved_evidence_members(data, original)
        steps = _step_units(original)
        for group in (saved.get("result") or {}).get("groups") or []:
            reason = str(group.get("reason") or "").strip()
            for key in group.get("evidence_ids") or []:
                for sid in members.get(steps.get(key, (key, {}))[0], ()):
                    if reason and reason not in old.setdefault(sid, []):
                        old[sid].append(reason)
    if not old:
        return source
    items, members = [], {}
    for item in source["evidence"]:
        grouped = {}
        for sid in source["evidence_students"][item["id"]]:
            grouped.setdefault("；".join(old.get(sid, ())), []).append(sid)
        for text, students in sorted(grouped.items()):
            key = f"E{len(items) + 1}"
            members[key] = students
            entry = {**item, "id": key, "legacy": text}
            if item.get("failed_steps"):
                entry["failed_steps"] = [{**step, "id": f"{key}.S{i}"}
                                         for i, step in enumerate(item["failed_steps"], 1)]
            items.append(entry)
    return {**source, "evidence": items, "evidence_students": members}


def _classify(source, payload, rows):
    expected = {key for key, _, _, name in units(source) if name != BLANK}
    assignments = {}
    for item in payload["assignments"]:
        key, label = item["id"], item["mechanism"]
        if key not in expected or key in assignments or label not in MECHANISMS or label == BLANK:
            raise ValueError("历史机制绑定无效")
        assignments[key] = label
    if assignments.keys() != expected:
        raise ValueError("历史机制覆盖不全")
    records = []
    for key, item, step, name in units(source):
        if key not in assignments:
            continue
        # 原批改已有有效标签时沿用，历史重跑无权改动评分证据。
        if name != UNKNOWN or "mechanism" in step:
            assignments[key] = name
        for sid in source["evidence_students"][item["id"]]:
            row = next(r for r in rows[sid] if r["step_id"] == step.get("step_id")
                       and r["part_id"] == step.get("part_id"))
            records.append({k: row[k] for k in ("student_id", "step_id", "part_id", "manifestation", "student_evidence")}
                           | {"mechanism": assignments[key]})
    return summary_result(source, payload, assignments=assignments), records


def rerun_history(db, session_id: int, reports_dir: Path, *, data_root=None, apply=False, client=None):
    """每题一次纯文本调用。单题分析与机制映射原子提交，重试跳过输入未变化的成功题。

    db 使用调用方已打开的只读阅卷仓储。此入口不初始化数据库，不打开原卷，不创建模型。
    返回值仅含工作量与题号，可用于未授权阶段的离线估算。
    """
    from backend.reporting.analysis_report_exporter import estimate_prompt_tokens

    if apply and client is None:
        raise ValueError("写入模式需要显式提供模型")
    store = ClassAnalysisStateStore(Path(reports_dir))
    state = store.load(session_id) or {}
    if state.get("read_error"):
        raise ValueError(state["read_error"])
    data = assemble_session_analysis(db, session_id, data_root=data_root, page_only=True, include_answer_evidence=True)
    index = mechanism_index(data)
    result = {"preview": not apply, "call_count": 0, "estimated_tokens": 0, "pending": [],
              "saved": [], "skipped": [], "failed": []}
    for original in summary_sources(data):
        source = _attach_legacy(original, state, data)
        qid = source["question_id"]
        prompt = summary_prompt(source, data, historical=True)
        digest = sha256(json.dumps([source, prompt], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if ((state.get("mechanism_history") or {}).get(qid) or {}).get("digest") == digest:
            result["skipped"].append(qid)
            continue
        result["call_count"] += 1
        result["estimated_tokens"] += estimate_prompt_tokens(prompt) + 1200 + 40 * sum(name != BLANK for _, _, _, name in units(source))
        if not apply:
            result["pending"].append(qid)
            continue
        try:
            payload = request_summary(client, prompt, historical=True)
            summary, records = _classify(source, payload, index[qid])
            save_summary(store, session_id, source, summary, history={"digest": digest, "records": records})
            result["saved"].append(qid)
        except Exception:
            # 不记录模型回执或原始异常，以免将批语写入普通日志。
            result["failed"].append(qid)
    return result


def run_history_batch(grading_db: Path, session_ids, *, reports_dir: Path, data_root: Path,
                      apply=False, client=None) -> dict:
    """显式指定路径和场次。即使授权保存讲评，阅卷库也只以只读方式打开。"""
    from backend.repositories.grading_database import open_grading_repositories

    path = Path(grading_db).resolve(strict=True)
    ids = list(dict.fromkeys(int(value) for value in session_ids))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        db = open_grading_repositories(path, external_connection=conn)
        if not ids or any(sid <= 0 or not db.sessions.get_grading_session(sid) for sid in ids):
            raise ValueError("请指定有效的历史考试编号")
        return {sid: rerun_history(db, sid, reports_dir, data_root=data_root, apply=apply, client=client)
                for sid in ids}


def main():
    parser = argparse.ArgumentParser(description="历史错因纯文本工作量预演。只读，不创建模型。")
    parser.add_argument("--grading-db", type=Path, required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--reports-dir", type=Path, required=True)
    parser.add_argument("--sessions", nargs="+", type=int, required=True)
    args = parser.parse_args()
    result = run_history_batch(args.grading_db, args.sessions, data_root=args.data_root, reports_dir=args.reports_dir)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
