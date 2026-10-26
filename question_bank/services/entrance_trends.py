"""Saved entrance-trend reports and immutable, explicitly confirmed paid inputs."""
from __future__ import annotations

import json
import math
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from integration.data_generation import data_versions
from question_bank.atomic_files import write_json_atomic
from question_bank.services.entrance_trend_contract import TREND_VERSION, TrendInvalid, plain_text
from question_bank.services.exam_reference import RULE_VERSION
from question_bank.services.pool_type_service import load_pool_question_rows
from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog

JOB_TYPE = "question_entrance_trends"
SUBMIT_LOCK = threading.Lock()  # One local process; prevents concurrent paid submissions.
MAX_INPUT_CHARS = 240_000


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def state_path(data_root: Path, request_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", request_id):
        raise TrendInvalid("分析请求编号无效")
    return Path(data_root) / "question_bank" / "entrance_trends" / "requests" / (request_id + ".json")


def load_request(data_root: Path, request_id: str) -> dict[str, Any]:
    path = state_path(data_root, request_id)
    if not path.is_file():
        raise TrendInvalid("分析准备资料不存在，请重新查看生成范围")
    return json.loads(path.read_text(encoding="utf-8"))


def source_revision(db_path: Path) -> dict[str, Any]:
    versions = data_versions(db_path)
    if versions is None or "materials" not in versions:
        raise TrendInvalid("题库资料版本暂不可读，请稍后重试")
    return {"materials": int(versions["materials"]), "reference_rule": RULE_VERSION,
            "catalog": load_curriculum_catalog()["catalog_id"], "analysis": TREND_VERSION}


def _difficulty(value: object) -> float | None:
    try:
        result = float(value)
    except (ValueError, TypeError):
        return None
    return result if math.isfinite(result) and 1 <= result <= 10 else None


def _catalog() -> list[dict[str, Any]]:
    return [{"id": v["id"], "label": v["label"], "order": v["order"],
             "chapters": [{"id": c["knowledge_id"], "title": c["label"]}
                          for c in v["chapters"] if c.get("kind") == "chapter"]}
            for v in load_curriculum_catalog()["volumes"]]


def prepare_report(service, *, model: str, configured: bool) -> dict[str, Any]:
    """Explicit preparation only. Ordinary page reads never load these question bodies."""
    if not configured:
        raise TrendInvalid("请先在设置中配置可用的内容生成模型")
    revision = source_revision(service.db_path)
    catalog = _catalog()
    profile = service.entrance_profile(catalog[-1]["id"])
    papers = sorted(profile["reference"]["used"], key=lambda p: p["year"])
    if len({p["year"] for p in papers}) < 2:
        raise TrendInvalid("请先星标至少两个年份的深圳中考卷，再生成变化分析")
    occurrences = []
    for position in profile["positions"]:
        for pid, cell in position["cells"].items():
            occurrences.append({
                "paper_id": int(pid), "question_id": int(cell["question_id"]),
                "number": cell["number"], "position": cell["position"],
                "form": position["form"], "points": cell["points"],
                "difficulty": _difficulty(cell["difficulty"]),
            })
    ids = sorted({row["question_id"] for row in occurrences})
    if len(ids) > 90:
        raise TrendInvalid("参照题超过 90 道，超出本次单请求范围；未发送 AI")
    rows = load_pool_question_rows(service.db_path, service.data_root, ids)
    if {row["id"] for row in rows} != set(ids):
        raise TrendInvalid("参照题已变化，请重新准备分析")
    questions = []
    missing_evidence = 0
    for row in rows:
        parts = []
        for part in (row["solution_evidence"].get("parts") or []):
            points = [{"id": p.get("evidence_point_id"), "target": p.get("target"),
                       "observable_evidence": p.get("observable_evidence"),
                       "knowledge": row["point_knowledge"].get(p.get("evidence_point_id"), [])}
                      for p in part.get("evidence_points", [])]
            parts.append({"part_id": str(part.get("part_id") or ""), "label": part.get("label"),
                          "response_mode": part.get("response_mode"), "evidence_points": points})
        missing_evidence += not bool(parts)
        questions.append({"question_id": row["id"], "question_text": plain_text(row["question_text"]),
                          "answer_text": plain_text(row["answer_text"]), "parts": parts})
    counts = []
    for paper in papers:
        cells = [row for row in occurrences if row["paper_id"] == paper["id"]]
        values = [row["difficulty"] for row in cells if row["difficulty"] is not None]
        counts.append({"paper_id": paper["id"], "year": paper["year"],
                       "average_difficulty": round(sum(values) / len(values), 2) if values else None,
                       "difficulty_count": len(values), "question_count": len(cells)})
    stats = {"papers": papers, "structure": profile["structure"], "occurrences": occurrences,
             "difficulty": counts, "gaps": {**profile["gaps"], "missing_evidence": missing_evidence},
             "curriculum": catalog}
    model_input = {
        "papers": [{**p, "question_ids": [r["question_id"] for r in occurrences if r["paper_id"] == p["id"]]}
                   for p in papers],
        "statistics": {"structure": profile["structure"], "difficulty": counts,
                       "occurrences": occurrences, "gaps": stats["gaps"]},
        "questions": questions, "curriculum": catalog,
        "input_scope": "题面文字、答案与已有解题证据；不含原图、学生身份或学生作答。",
    }
    serialized = json.dumps(model_input, ensure_ascii=False, sort_keys=True)
    if len(serialized) > MAX_INPUT_CHARS:
        raise TrendInvalid("参照资料超过单次分析容量；未发送，也不会自动拆成额外付费请求")
    request_id = uuid.uuid4().hex
    preview = {
        "request_id": request_id, "model": model, "question_count": len(ids),
        "years": [p["year"] for p in papers], "input_chars": len(serialized), "request_limit": 1,
        "output_token_limit": 16000, "missing_evidence": missing_evidence,
        "missing_knowledge": profile["gaps"]["missing_knowledge"],
        "image_scope": "使用题面文字与已有解题证据，不发送原图；涉及图形的结论需核对原题。",
        "cost_note": "最多一次模型请求。系统未配置服务单价，费用以当前模型服务商结算为准。",
    }
    write_json_atomic(state_path(service.data_root, request_id), {
        "request_id": request_id, "created_at": now(), "status": "prepared", "confirmed": False,
        "revision": revision,
        "preview": preview, "statistics": stats, "model_input": model_input,
    })
    return preview


def report_path(data_root: Path) -> Path:
    return Path(data_root) / "question_bank" / "entrance_trends" / "latest.json"


def read_report(service, manager) -> dict[str, Any]:
    """One saved report plus cheap version metadata. Does not prepare model input."""
    path = report_path(service.data_root)
    report = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None
    revision = source_revision(service.db_path)
    job = manager.store.find_latest_job_by_payload(job_type=JOB_TYPE, payload_equals={})
    return {"report": report, "stale": bool(report and report["source_revision"] != revision),
            "job_id": job.id if job else None,
            "job_status": job.status if job else None,
            "job_error": job.error if job else None}


def submit_report(service, manager, request_id: str):
    """Confirmation is bound to one saved input and one job, including failed jobs."""
    with SUBMIT_LOCK:
        existing = manager.store.find_latest_job_by_payload(
            job_type=JOB_TYPE, payload_equals={"request_id": request_id})
        if existing is not None:
            return existing
        state = load_request(service.data_root, request_id)
        if state["status"] != "prepared":
            raise TrendInvalid("本次分析已开始或结果未明，请先查看原任务，不要重复发送")
        active = manager.store.find_latest_job_by_payload(
            job_type=JOB_TYPE, payload_equals={}, statuses=("queued", "running"))
        if active:
            raise TrendInvalid("已有趋势分析正在执行，请等待原任务完成")
        if state["revision"] != source_revision(service.db_path):
            raise TrendInvalid("题库资料已变化，请重新查看范围后确认")
        state["confirmed"] = True
        write_json_atomic(state_path(service.data_root, request_id), state)
        return manager.submit(JOB_TYPE, {"request_id": request_id})
