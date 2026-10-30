"""Authorized chapter grouping produces proposals; publication needs teacher confirmation."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.files.data_transfer_service import ensure_controlled_path
from question_bank.atomic_files import write_json_atomic
from question_bank.knowledge_graph_release.repository import load_active_release
from question_bank.services.chapter_type_service import (
    ChapterTypeInvalid, authorized_chapter_inputs,
    chapter_model_payload, validate_chapter_result,
)


def run_chapter_type_job(*, context, question_bank_db_path: Path, data_root: Path,
                        ai_service_factory, publication_guard) -> dict[str, Any]:
    authorization = context.payload.get("authorization")
    if not isinstance(authorization, dict):
        raise ChapterTypeInvalid("题型整理缺少费用授权")
    path = Path(data_root) / "question_bank" / "chapter_type_runs" / f"job-{int(context.job_id)}.json"
    ensure_controlled_path(path, Path(data_root) / "question_bank")
    state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {
        "authorization_fingerprint": authorization.get("input_fingerprint"), "requests": [], "status": "pending"}
    if state.get("authorization_fingerprint") != authorization.get("input_fingerprint"):
        raise ChapterTypeInvalid("任务编号对应的题型整理授权发生变化")
    if state.get("status") in {"published", "ready_for_review", "completed"}:
        return dict(state["summary"])
    active = load_active_release(question_bank_db_path)
    if state.get("candidate") and active and active.release_id == state["candidate"]["release_id"]:
        state["status"] = "published"
        write_json_atomic(path, state)
        return dict(state["summary"])
    if any(row.get("status") in {"running", "outcome_unknown", "failed"} for row in state["requests"]):
        for row in state["requests"]:
            if row.get("status") == "running":
                row["status"] = "outcome_unknown"
        state["status"] = "outcome_unknown"
        write_json_atomic(path, state)
        return {"outcome": "outcome_unknown", "volume_id": authorization.get("volume_id"),
            "published_count": 0, "model_calls": len(state["requests"]), "retryable": False,
            "reason": "已有请求结果未知或失败，本次不会自动追加费用；原活动标准保留。"}
    context.raise_if_cancelled()
    with publication_guard():
        base, volume, ready = authorized_chapter_inputs(db_path=question_bank_db_path,
            data_root=data_root, authorization=authorization)
    if not ready:
        return {"outcome": "skipped", "volume_id": authorization.get("volume_id"), "published_count": 0,
                "model_calls": 0, "chapter_summaries": [], "reason": "已授权章节尚未达到实际可用题门槛。"}
    gateway = None
    chapter_results = []
    try:
        for index, (chapter, rows) in enumerate(ready):
            context.raise_if_cancelled()
            payload = chapter_model_payload(base, volume, chapter, rows)
            prior = next((item for item in state["requests"] if item["chapter_id"] == chapter["chapter_id"]), None)
            if prior:
                response = validate_chapter_result(prior["response"], payload)
            else:
                if len(state["requests"]) >= authorization["request_limit"]:
                    raise ChapterTypeInvalid("本次已达到确认请求上限，未追加请求")
                if gateway is None:
                    gateway = ai_service_factory()
                organize = getattr(gateway, "organize_chapter_types", None)
                if not callable(organize):
                    raise ChapterTypeInvalid("题库模型不支持章节题型整理，未发起请求")
                record = {"chapter_id": chapter["chapter_id"], "status": "running"}
                state["requests"].append(record)
                state["status"] = "running"
                write_json_atomic(path, state)
                context.report(index / len(ready), "整理本章题型", f"正在整理第 {index + 1} 个已授权章节。")
                try:
                    raw = organize(payload)
                except Exception:
                    record["status"] = "outcome_unknown"
                    write_json_atomic(path, state)
                    raise ChapterTypeInvalid("题型整理请求结果未知，不自动重发；原活动标准保留。")
                record.update(status="received", response=raw)
                write_json_atomic(path, state)
                try:
                    response = validate_chapter_result(raw, payload)
                except Exception:
                    record["status"] = "failed"
                    write_json_atomic(path, state)
                    raise
                record["status"] = "validated"
                write_json_atomic(path, state)
            chapter_results.append((chapter, rows, response))
        summary = _save_review_proposal(context, data_root, question_bank_db_path, base, authorization, chapter_results, state, publication_guard)
        state.update(status="ready_for_review" if summary["outcome"] == "ready_for_review" else "completed", summary=summary)
        write_json_atomic(path, state)
        write_json_atomic(path.with_name(f"job-{int(context.job_id)}-summary.json"), summary)
        if summary['outcome'] == 'ready_for_review':
            context.report(1.0, "题型建议待确认", "整理提案已保存；教师选择并确认后才发布。")
        else:
            context.report(1.0, "已有题型已匹配", "本次没有新增正式词条。")
        return summary
    except ChapterTypeInvalid as exc:
        state["status"] = "failed"
        write_json_atomic(path, state)
        return {"outcome": "failed", "volume_id": authorization.get("volume_id"), "published_count": 0,
            "model_calls": len(state["requests"]), "chapter_summaries": [], "retryable": False, "reason": str(exc)}

def _save_review_proposal(context, data_root, db_path, base, authorization, chapter_results, state, publication_guard):
    """Use the existing type-pool review/publication contract for chapter proposals."""
    from collections import Counter
    from hashlib import sha256
    from question_bank.services.chapter_type_service import _hash
    from question_bank.solution_evidence.part_assessments import source_input_key
    types, assignments, snapshots, chapters = [], [], {}, []
    nodes = {node["stable_key"]: node for node in base.payload["core_nodes"]}
    for chapter, rows, response in chapter_results:
        chapter_id = str(chapter["chapter_id"])
        ids = {item["type_id"]: "new_" + sha256(
            (chapter_id + ":" + item["type_id"]).encode()).hexdigest()[:20]
            for item in response["types"]}
        counts = Counter(item["primary_type_id"] for item in response["assignments"])
        for item in response["types"]:
            types.append({**item, "type_id": ids[item["type_id"]],
                "question_count": counts[item["type_id"]],
                "section_label": str(nodes.get(item["section_id"], {}).get("display_name") or item["section_id"])})
        for item in response["assignments"]:
            assignments.append({**item,
                "primary_type_id": ids.get(item["primary_type_id"], item["primary_type_id"]),
                "secondary_type_ids": [ids.get(key, key) for key in item["secondary_type_ids"]]})
        for row in rows:
            snapshots[str(row["id"])] = {"revision": row["question_revision"],
                "source_hash": source_input_key(row), "evidence_version_id": row["evidence_version_id"],
                "evidence_hash": row["evidence_hash"], "available": bool(row["available"])}
        chapters.append({"chapter_id": chapter_id, "label": chapter["label"],
            "new_type_count": len(response["types"]), "question_count": len(response["assignments"]),
            "unclassified_count": 0,
            "types": [{"name": item["name"], "question_count": counts[item["type_id"]]}
                      for item in response["types"]]})
    from question_bank.services.pool_type_service import apply_existing_type_assignments
    with publication_guard():
        matched = apply_existing_type_assignments(db_path=db_path, data_root=data_root, base=base,
            assignments=[a for a in assignments if a['primary_type_id'] not in {t['type_id'] for t in types}], snapshots=snapshots)
    result = {"outcome": "ready_for_review" if types else "matched_existing", "matched_existing_count": matched, "volume_id": authorization.get("volume_id"),
        "job_id": int(context.job_id), "base_release_id": base.release_id,
        "candidate_scope": "chapter", "published_count": 0,
        "model_calls": len(state["requests"]), "retryable": False,
        "proposal": {"types": types, "assignments": assignments},
        "question_snapshots": snapshots, "unassigned_question_ids": [], "chapter_summaries": chapters}
    path = Path(data_root) / "question_bank" / "pool_type_runs" / f"job-{int(context.job_id)}.json"
    ensure_controlled_path(path, Path(data_root) / "question_bank")
    write_json_atomic(path, {"input_fingerprint": _hash(authorization), "status": "ready_for_review" if types else "completed",
                             "requests": [], "result": result})
    return result
