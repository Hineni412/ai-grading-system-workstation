from __future__ import annotations

import json
import math
from question_bank.stored_json import load_stored_json
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from itertools import combinations
from types import SimpleNamespace
from pathlib import Path
from typing import Any

from backend.config_generation.score_policy import OBJECTIVE_TYPES
from integration.data_generation import (
    file_state,
    grading_read_token,
    question_bank_read_token,
)
from integration.diagnosis_profile_service import _step_point_observations, _teacher_step_records
from integration.question_tag_projection_service import QuestionTagProjectionService
from integration.result_cache import ResultCache, get_or_compute_versioned
from path_manager import resolve_stored_file_path
from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
from question_bank.question_types import is_type_key
from question_bank.services.question_read_service import _open_direct_read_connection
from question_bank.solution_evidence.evidence_snapshot import (
    load_snapshot,
    snapshot_path,
)

STEP_STATE_LABELS = {
    "independent": "独立失分", "carried": "受前一步影响", "met": "已完成",
    "uncertain": "AI 判不准", "blank": "整题未作答", "unknown": "无逐步记录",
}
STEP_SOURCE_LABELS = {
    "import_diagnosis": "原卷作答诊断（不赋分）",
    "teacher": "教师逐步确认", "ai": "AI 步骤判断",
    "teacher_confirmed_ai": "教师确认总分，步骤为 AI 判断",
}
# 3_3_206 是 3_3_201 在 2026-10 词表中拆出的子键；冻结快照里只挂 3_3_201
# 而题库当前挂 3_3_206 时，视为同一主关键步骤。
_SPLIT_CHILD_OF = {
    "sk_bnu24_math_g8_upper_3_3_206": "sk_bnu24_math_g8_upper_3_3_201",
}


def _release_skill_key_rules(bank) -> tuple[set[str], dict[str, str], str]:
    """Active sk keys plus the replacement chain of the current release."""
    try:
        row = bank.execute(
            "SELECT release_id, payload_json FROM knowledge_graph_releases "
            "WHERE status = 'active'"
        ).fetchone()
    except Exception:
        return set(), {}, ""
    if row is None:
        return set(), {}, ""
    payload = load_stored_json(row["payload_json"])
    active = {
        str(node["stable_key"])
        for node in payload.get("core_nodes") or ()
        if node.get("status") == "active"
    }
    replacements = {
        str(item["retired_key"]): str(item["replacement_key"])
        for item in payload.get("replacements") or ()
    }
    return active, replacements, str(row["release_id"] or "")


def _resolve_snapshot_skill_key(
    key: str, active: set[str], replacements: dict[str, str]
) -> str | None:
    """Follow replacements until an active sk node; None when it lands on kp/nowhere."""
    seen = set()
    while key and key not in seen:
        if key in active and key.startswith("sk_"):
            return key
        seen.add(key)
        key = replacements.get(key, "")
        if key.startswith("kp_"):
            return None
        if not key:
            return None
    return None


@dataclass
class SessionStepDiagnosis:
    summary: dict[str, Any]
    questions: dict[str, list[dict[str, Any]]]
    students: dict[int, dict[str, dict[str, Any]]]
    session_id: int = 0
    session_name: str = ""
    linked_nodes: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=dict)


_STEP_DIAGNOSIS_CACHE = ResultCache(24, max_bytes=32 * 1024 * 1024)


def build_session_step_diagnosis(
    db, session_id: int, *, student_ids: Sequence[int],
    question_bank_path: Path | None = None, include_patterns: bool = False,
    assessment_rows=None,
) -> SessionStepDiagnosis:
    """Current exam display only. No mastery updates, model calls or saved state."""
    from backend.session_analysis import question_bank_db_path

    if assessment_rows is not None:
        return _build_session_step_diagnosis_uncached(
            db, session_id, student_ids=student_ids, question_bank_path=question_bank_path,
            include_patterns=include_patterns, assessment_rows=assessment_rows)
    bank_source = question_bank_path or question_bank_db_path(Path(db.db_path))
    try:
        normalized_student_ids = tuple(int(value) for value in student_ids)
    except (TypeError, ValueError):
        normalized_student_ids = tuple(student_ids)
    key = (
        "session-step-diagnosis",
        str(Path(db.db_path).resolve(strict=False)),
        int(session_id),
        normalized_student_ids,
        bool(include_patterns),
        str(bank_source) if bank_source is not None else "",
    )
    return get_or_compute_versioned(
        _STEP_DIAGNOSIS_CACHE,
        key,
        lambda: session_step_diagnosis_token(db, int(session_id), bank_source),
        lambda: _build_session_step_diagnosis_uncached(
            db,
            int(session_id),
            student_ids=student_ids,
            question_bank_path=question_bank_path,
            include_patterns=include_patterns,
        ),
    )


def session_step_diagnosis_token(
    db, session_id: int, question_bank_path: Path | None
) -> tuple | None:
    """Version/file inputs for build_session_step_diagnosis; None disables cache."""
    grading = grading_read_token(db)
    if grading is None:
        return None
    if question_bank_path is None:
        return (grading, "no-question-bank")
    bank_path = Path(question_bank_path)
    if not bank_path.is_file():
        return None
    qb = question_bank_read_token(bank_path)
    if qb is None:
        return None
    session_row = db.sessions.get_grading_session(int(session_id)) or {}
    raw_rubric = str(session_row.get("rubric_path") or "").strip()
    db_path = Path(db.db_path)
    data_root = (
        db_path.parent.parent if db_path.parent.name == "databases" else None
    )
    if raw_rubric:
        # Mirrors results.ResultRepository._resolve_stored_file_path.
        rubric_state = file_state(
            resolve_stored_file_path(raw_rubric, data_root=data_root)
        )
    else:
        rubric_state = ("rubric", "unset")
    root = bank_path.parent.parent
    return (
        grading,
        qb,
        rubric_state,
        file_state(
            snapshot_path(root / "config" / "uploaded", int(session_id))
        ),
    )


def _step_evidence_box(record: Any) -> dict[str, Any] | None:
    """Validated page-relative box from an AI step record; None when absent/invalid."""
    if not isinstance(record, Mapping):
        return None
    box = record.get("evidence_box")
    if not isinstance(box, Mapping):
        return None
    page = str(box.get("page") or "").strip().lower()
    if page not in {"front", "back"}:
        return None
    try:
        values = {key: float(box.get(key)) for key in ("x", "y", "w", "h")}
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in values.values()):
        return None
    if values["w"] <= 0 or values["h"] <= 0:
        return None
    return {"page": page, **{key: round(values[key], 4) for key in ("x", "y", "w", "h")}}


def _build_session_step_diagnosis_uncached(
    db, session_id: int, *, student_ids: Sequence[int],
    question_bank_path: Path | None = None, include_patterns: bool = False,
    assessment_rows=None,
) -> SessionStepDiagnosis:
    """Current exam display only. No mastery updates, model calls or saved state."""
    from backend.session_analysis import question_bank_db_path

    result = SessionStepDiagnosis(
        {"students": 0, "confirmed_ai_rows": 0, "excluded_teacher_total_only": 0, "hotspots": []},
        {}, {}, int(session_id), "",
    )
    if not student_ids:
        return result
    bank_source = question_bank_path or question_bank_db_path(Path(db.db_path))
    if bank_source is None:
        return result
    bank_path = Path(bank_source).resolve()
    if not bank_path.is_file():
        return result
    rubric = db.results._load_session_rubric(session_id) or {}
    session = db.sessions.get_grading_session(session_id) or {}
    result.session_name = str(session.get("session_name") or session.get("name") or "")
    root = bank_path.parent.parent
    snapshot = load_snapshot(root / "config" / "uploaded", session_id) or {}
    with closing(_open_direct_read_connection(bank_path)) as bank:
        projection = QuestionTagProjectionService(
            bank_path, external_connection=bank, data_root=root,
        ).project_session(grading_session_id=session_id, rubric=rubric)
        try:
            knowledge = CurrentKnowledgeResolver.from_connection(bank)
        except CurrentKnowledgeUnavailable:
            knowledge = None
        goals = {}
        for question in rubric.get("questions") or []:
            for part in question.get("parts") or [{**question, "part_id": question["question_id"]}]:
                for step in part.get("steps") or []:
                    goals[(str(part.get("part_id") or question["question_id"]), str(step["step_id"]))] = step.get("core_goal") or ""
        question_types = {str(question["question_id"]): str(question.get("question_type") or "").strip()
                          for question in rubric.get("questions") or []}
        items = {item.item_ref: item for item in projection.items
                 if question_types.get(item.parent_ref) not in OBJECTIVE_TYPES}
        active_sk, replacements, active_release_id = _release_skill_key_rules(bank)

        def _resolved_skill_keys(frozen: dict[str, Any], pid: str) -> list[str]:
            for role in ('direct', 'supporting_prerequisite'):
                resolved: list[str] = []
                for link in (frozen.get('links') or {}).get(str(pid), ()):
                    key = str(link.get('stable_key') or link.get('term_id') or '')
                    if (link.get('role') != role or link.get('resolution_status') != 'resolved' or not key.startswith('sk_')):
                        continue
                    mapped = _resolve_snapshot_skill_key(key, active_sk, replacements) if active_sk else key
                    if mapped and mapped not in resolved:
                        resolved.append(mapped)
                if resolved:
                    return resolved
            return []

        # 歧义点消歧只发生在冻结链接解析出两个以上当前技能时；把全场所需的
        # (version_id, point) 收集起来按版本一次查询，代替逐点查询。
        current_point_sk: dict[tuple[str, str], set[str]] = {}
        if active_sk and active_release_id:
            needed_points: dict[str, set[str]] = defaultdict(set)
            for item in items.values():
                frozen = (snapshot.get("questions") or {}).get(item.parent_ref) or {}
                for step in item.steps:
                    for pid in step.get("evidence_point_ids") or ():
                        pid = str(pid)
                        if len(_resolved_skill_keys(frozen, pid)) >= 2:
                            version_id = str(
                                frozen.get("source_evidence_version_id") or ""
                            )
                            if version_id:
                                needed_points[version_id].add(pid)
            for version_id, point_ids in needed_points.items():
                marks = ",".join("?" for _ in point_ids)
                point_roles: dict[str, dict[str, set[str]]] = {}
                for row in bank.execute(
                    "SELECT evidence_point_id, stable_key, role "
                    "FROM effective_evidence_point_knowledge_links "
                    f"WHERE evidence_version_id = ? "
                    f"AND evidence_point_id IN ({marks}) "
                    "AND graph_release_id = ? AND role IN ('direct','supporting_prerequisite') "
                    "AND resolution_status = 'resolved' "
                    "AND stable_key LIKE 'sk_%'",
                    (version_id, *sorted(point_ids), active_release_id),
                ):
                    point_roles.setdefault(str(row[0]), {}).setdefault(str(row[2]), set()).add(str(row[1]))
                for pid, roles in point_roles.items():
                    current_point_sk[(version_id, pid)] = roles.get('direct') or roles.get('supporting_prerequisite', set())

        def _point_keys(frozen: dict[str, Any], pid: str) -> list[str]:
            resolved = _resolved_skill_keys(frozen, str(pid))
            if not active_sk:
                return resolved
            if len(resolved) >= 2:
                version_id = str(frozen.get("source_evidence_version_id") or "")
                current = current_point_sk.get((version_id, str(pid)), set())
                picked = [key for key in resolved if key in current]
                picked += [
                    c for c in current
                    if _SPLIT_CHILD_OF.get(c) in resolved and c not in picked
                ]
                if len(picked) == 1:
                    return picked
            return resolved

        def _node_name(key: str) -> str:
            node = knowledge.node(key) if knowledge else None
            name = node.display_name if node else key
            return str(name).split("｜")[-1].removeprefix("技能·")

        info = {}
        for item in items.values():
            frozen = (snapshot.get("questions") or {}).get(item.parent_ref) or {}
            for step in item.steps:
                sid = str(step["step_id"])
                keys = []
                for pid in step.get("evidence_point_ids") or []:
                    for key in _point_keys(frozen, str(pid)):
                        if key not in keys:
                            keys.append(key)
                names = []
                for key in keys:
                    names.append({"key": key, "name": _node_name(key)})
                linked: dict[str, dict[str, Any]] = {}
                for pid in step.get("evidence_point_ids") or []:
                    for link in (frozen.get("links") or {}).get(str(pid), ()):
                        key = str(link.get("stable_key") or "")
                        if (link.get("resolution_status") != "resolved"
                                or not key.startswith(("kp_", "sk_")) or is_type_key(key)):
                            continue
                        if key.startswith("sk_") and active_sk:
                            key = _resolve_snapshot_skill_key(key, active_sk, replacements) or key
                        if key in keys:
                            continue
                        node = linked.setdefault(key, {"key": key, "name": _node_name(key), "direct": False})
                        node["direct"] = node["direct"] or link.get("role") == "direct"
                point_text = "；".join(
                    str(point.get("target") or "")
                    for part in (frozen.get("evidence") or {}).get("parts", ())
                    for point in part.get("evidence_points", ())
                    if point.get("evidence_point_id") in step.get("evidence_point_ids", ()))
                rubric_goal = goals.get((str(step.get("part_id")), sid), "")
                entry = {
                    "step_id": sid, "part_id": str(step.get("part_id") or ""),
                    "goal": rubric_goal or point_text,
                    "score": step.get("step_score") or 0, "key_steps": names,
                    "counts": Counter(),
                }
                result.linked_nodes[(item.item_ref, sid)] = list(linked.values())
                result.questions.setdefault(item.item_ref, []).append(entry)
                info[(item.item_ref, sid)] = entry
        rows = (db.results.get_active_assessment_evidence(student_ids=student_ids, session_ids=[session_id])
                if assessment_rows is None else assessment_rows)
        with db._connect() as grading:
            ai_scores = {int(row[0]): row[1] for row in grading.execute(
                "SELECT d.id, d.ai_score_awarded FROM session_details d "
                "JOIN session_results r ON r.id=d.result_id WHERE r.session_id=?", (session_id,),
            )}
        buckets = defaultdict(lambda: defaultdict(set))
        observed_students = set()
        for row in rows:
            qid, student_id = str(row["question_id"]), int(row["student_id"])
            item = items.get(qid)
            if item is None or not item.steps:
                continue
            state = row.get("assessment_state") or {}
            teacher = _teacher_step_records(item, row)
            source = "teacher" if teacher is not None else "ai"
            records = teacher if teacher is not None else state.get("step_assessments")
            student_items = result.students.setdefault(student_id, {})
            if row.get('diagnosis_source') == 'import_diagnosis':
                from backend.score_import.evidence import diagnostic_step_records
                records = diagnostic_step_records(item, row)
                source = 'import_diagnosis'
            elif teacher is None and row.get("teacher_final_revision") is not None:
                ai = ai_scores.get(int(row["detail_id"]))
                if ai is None or abs(float(ai) - float(row["score_awarded"])) > 1e-9:
                    result.summary["excluded_teacher_total_only"] += 1
                    student_items[qid] = {"availability": "teacher_total_only", "source": None, "steps": []}
                    continue
                source = "teacher_confirmed_ai"
            if not records:
                student_items[qid] = {"availability": "no_records", "source": None, "steps": []}
                continue
            if source == "teacher_confirmed_ai":
                result.summary["confirmed_ai_rows"] += 1
            observed_students.add(student_id)
            states = step_states(item, records)
            if source == 'import_diagnosis':
                for record in records:
                    if record.get('import_state') == 'blank':
                        states[str(record['step_id'])] = 'blank'
            if teacher is None and state.get("answer_is_blank_or_no_valid_work"):
                states = {str(step["step_id"]): "blank" for step in item.steps}
            by_step = {str(record.get("step_id")): record for record in records if isinstance(record, Mapping)}
            # 位置框与简短批注只来自 AI 记录：教师逐步记录不含笔迹坐标。
            ai_records = [
                record for record in (state.get("step_assessments") or [])
                if isinstance(record, Mapping)
            ]
            step_parts = {
                str(step["step_id"]): str(step.get("part_id") or "")
                for step in item.steps
            }

            def _ai_step_record(sid: str) -> Mapping | None:
                part_id = step_parts.get(sid, "")
                matches = [
                    record for record in ai_records
                    if str(record.get("step_id") or "") == sid
                    and (not record.get("part_id") or not part_id
                         or str(record["part_id"]) == part_id)
                ]
                return matches[0] if matches else None

            entries = []
            for sid, status in states.items():
                step_info = info[(qid, sid)]
                step_info["counts"][status] += 1
                if source == "teacher_confirmed_ai" and status == "independent":
                    step_info["counts"]["independent_confirmed_ai"] += 1
                ai_record = _ai_step_record(sid)
                brief = ""
                if source in {"ai", "teacher_confirmed_ai"} and ai_record is not None:
                    brief = str(ai_record.get("brief") or "").strip()
                entries.append({"step_id": sid, "goal": step_info["goal"], "state": status,
                    "key_steps": step_info["key_steps"],
                    "reason": "" if status == "blank" else _step_reason(by_step.get(sid) or {}, source),
                    "box": _step_evidence_box(ai_record),
                    "max_score": step_info["score"],
                    "brief": brief})
                for target in step_info["key_steps"]:
                    bucket = buckets[target["key"]]
                    bucket[status].add(student_id)
                    if status in {"met", "independent"}:
                        bucket["observed"].add(student_id)
                    if source == "teacher_confirmed_ai" and status == "independent":
                        bucket["confirmed_ai"].add(student_id)
            student_items[qid] = {"availability": "available", "scope": "key_steps", "source": source, "steps": entries}
        result.summary["students"] = len(observed_students)
        for key, bucket in buckets.items():
            if not bucket["observed"]:
                continue
            related = [(qid, step) for qid, steps in result.questions.items() for step in steps
                       if any(target["key"] == key for target in step["key_steps"])]
            name = next(target["name"] for _qid, step in related for target in step["key_steps"] if target["key"] == key)
            result.summary["hotspots"].append({
                "key": key, "name": name, "independent": len(bucket["independent"]),
                "observed": len(bucket["observed"]),
                "carried": len(bucket["carried"] - bucket["independent"]),
                "uncertain": len(bucket["uncertain"] - bucket["independent"]),
                "blank": len(bucket["blank"] - bucket["observed"]),
                "confirmed_ai": len(bucket["confirmed_ai"]),
                "questions": sorted({qid for qid, _step in related}),
                "causes_status": "missing", "causes": [], "patterns": [],
            })
        result.summary["hotspots"].sort(key=lambda h: (-h["independent"] / h["observed"], -h["independent"], h["key"]))
        if include_patterns:
            _add_patterns(result.summary["hotspots"], bank, bank_path, knowledge)
    return result


def step_states(projected, records) -> dict[str, str]:
    # The observation helper filters unlinked points for mastery. Display still
    # needs their dependency status, so give only that calculation a local link.
    links = {pid: tuple(projected.point_links.get(pid) or ()) for pid in projected.evidence_points}
    for pid, values in links.items():
        if not any(link.get("role") == "direct" and link.get("resolution_status") == "resolved"
                   and link.get("stable_key") and float(link.get("weight") or 0) > 0 for link in values):
            links[pid] = ({"role": "direct", "resolution_status": "resolved", "stable_key": pid, "weight": 1},)
    view = SimpleNamespace(steps=projected.steps, evidence_points=projected.evidence_points, point_links=links)
    observed = _step_point_observations(view, records) or []
    achieved = {entry["point_id"]: entry["achieved"] for entry in observed}
    states = {}
    for step in projected.steps:
        sid = str(step["step_id"])
        matches = [record for record in records if isinstance(record, Mapping)
                   and str(record.get("step_id") or "") == sid
                   and (not record.get("part_id") or not step.get("part_id") or record["part_id"] == step["part_id"])]
        if len(matches) != 1:
            states[sid] = "unknown"
            continue
        raw = str(matches[0].get("achievement") or "").lower()
        values = [achieved[pid] for pid in step.get("evidence_point_ids") or () if pid in achieved]
        if raw == "uncertain":
            states[sid] = "uncertain"
        elif values and min(values) < 1:
            states[sid] = "independent"
        elif values:
            states[sid] = "met"
        elif raw in {"none", "partial"}:
            states[sid] = "carried"
        else:
            states[sid] = "unknown"
    return states


def _add_patterns(hotspots, bank, bank_path, knowledge) -> None:
    from question_bank.services.error_pattern_service import pattern_skill_index

    if not hotspots or not bank.execute("SELECT 1 FROM sqlite_master WHERE name='question_error_patterns'").fetchone():
        return
    by_key = {hotspot["key"]: hotspot for hotspot in hotspots}
    by_question = defaultdict(list)
    for row in bank.execute("SELECT * FROM question_error_patterns WHERE trigger_kind='step' AND status='confirmed'"):
        by_question[int(row["question_id"])].append(dict(row))
    for qid, rows in by_question.items():
        index = pattern_skill_index(bank, bank_path, qid, rows, knowledge=knowledge)
        for row in rows:
            try:
                occurrences = json.loads(row.get("occurrences_json") or "[]")
            except (ValueError, TypeError):
                occurrences = []
            actual = len(occurrences) if isinstance(occurrences, list) else 0
            for key in index.get(int(row["id"]), {}).get("skill_keys", ()):
                if key in by_key:
                    by_key[key]["patterns"].append({"pattern": str(row.get("pattern") or ""),
                        "actual": actual, "question_id": qid})
    for hotspot in hotspots:
        hotspot["patterns"].sort(key=lambda pattern: (-pattern["actual"], pattern["pattern"]))


def collect_student_key_step_repeats(
    diagnoses: Sequence[SessionStepDiagnosis], student_id: int,
) -> dict[str, list[dict[str, Any]]]:
    """Aggregate one student's repeated key-step losses without changing scoring state."""
    stats: dict[str, dict[str, Any]] = {}
    for diagnosis in diagnoses:
        for question_id, item in (diagnosis.students.get(int(student_id)) or {}).items():
            for step in item.get("steps") or []:
                state = str(step.get("state") or "")
                if state not in {"independent", "met", "carried", "blank"}:
                    continue
                for target in step.get("key_steps") or []:
                    key = str(target.get("key") or "")
                    if not key:
                        continue
                    entry = stats.setdefault(key, {
                        "key": key, "name": str(target.get("name") or key),
                        "fails": 0, "mets": 0, "carried": 0, "blank": 0,
                        "_items": {}, "_met_items": set(), "_carried_items": set(),
                        "_blank_items": set(),
                    })
                    item_key = (diagnosis.session_id, str(question_id))
                    if state == "independent":
                        entry["_items"][item_key] = {
                            "session_id": diagnosis.session_id,
                            "session_name": diagnosis.session_name,
                            "question_id": str(question_id),
                            "step_id": str(step.get("step_id") or ""),
                            "goal": str(step.get("goal") or ""),
                            "reason": str(step.get("reason") or ""),
                            "source": item.get("source"),
                        }
                    elif state == "met":
                        entry["_met_items"].add(item_key)
                    elif state == "carried":
                        entry["_carried_items"].add(item_key)
                    else:
                        entry["_blank_items"].add(item_key)
    repeated, singles = [], []
    for entry in stats.values():
        entry["fails"] = len(entry["_items"])
        entry["mets"] = len(entry["_met_items"])
        entry["carried"] = len(entry["_carried_items"])
        entry["blank"] = len(entry["_blank_items"])
        entry["items"] = sorted(
            entry.pop("_items").values(),
            key=lambda item: (item["session_id"], item["question_id"], item["step_id"]),
        )
        for private in ("_met_items", "_carried_items", "_blank_items"):
            entry.pop(private)
        if entry["fails"] >= 2:
            repeated.append(entry)
        elif entry["fails"] == 1:
            singles.append(entry)
    repeated.sort(key=lambda item: (-item["fails"], -item["mets"], item["name"]))
    singles.sort(key=lambda item: (item["name"], item["key"]))
    return {"repeated": repeated, "singles": singles}


class StuckChainLayout:
    """卡点链路的节点目录与排版，学生链路和题型链路共用。

    只作显示。连线来自同一评分步骤的共同关联，不表示失分原因；不改变评分、掌握度或反复卡点口径。
    节点按册、章、节排先后，同一节内关键步骤在知识点之前；可由其他路径代替的直连线不画；
    更早册的节点排在分隔线左侧各列，其余节点从分隔线右侧第一列起排。
    """

    def __init__(self, current_volume_order: int | None) -> None:
        self.current_volume_order = current_volume_order
        self.names: dict[str, str] = {}
        self.teach: dict[str, tuple] = {}
        self.earlier: dict[str, bool] = {}

    def step_keys(self, key_steps, linked_nodes) -> tuple[str, ...]:
        """一个评分步骤进入链路的节点，按教学先后排列。

        关键步骤全部进入；关联节点只收更早册的内容和直接考查的知识点。
        """
        from question_bank.taxonomy.curriculum_catalog import stable_key_teaching_position

        keys = set()
        for target in (*key_steps, *linked_nodes):
            key = str(target["key"])
            position = stable_key_teaching_position(key)
            before = (position is not None and self.current_volume_order is not None
                      and position[0] < self.current_volume_order)
            if "direct" in target and (position is None or not (
                    before or (key.startswith("kp_") and target["direct"]))):
                continue
            self.names[key] = str(target["name"])
            self.earlier[key] = before
            self.teach[key] = (*(position or (self.current_volume_order or 0, 99, 0)),
                               0 if key.startswith("sk_") else 1, key)
            keys.add(key)
        return tuple(sorted(keys, key=self.teach.__getitem__))

    def layout(self, red: set[str], pair_weights: Mapping[tuple[str, str], int]) -> dict[str, Any]:
        """从没有红色上游的红色节点起排出不交叉的树形；pair_weights 的键为（先学, 后学）。"""
        names, teach, earlier = self.names, self.teach, self.earlier
        succ: dict[str, set[str]] = defaultdict(set)
        for (a, b) in pair_weights:
            succ[a].add(b)
        reach_memo: dict[str, set[str]] = {}

        def reach(key: str) -> set[str]:
            if key not in reach_memo:
                found: set[str] = set()
                for child in succ.get(key, ()):
                    found.add(child)
                    found |= reach(child)
                reach_memo[key] = found
            return reach_memo[key]

        reduced = {
            key: sorted((child for child in children
                         if not any(child in reach(other) for other in children if other != child)),
                        key=teach.__getitem__)
            for key, children in succ.items()
        }
        roots = sorted((key for key in red if not any(key in reach(other) for other in red if other != key)),
                       key=teach.__getitem__)

        def children_of(key: str) -> list[tuple[str, int]]:
            """下游节点及连线次数；与上游同名的节点并入上游，只画一次。"""
            found: dict[str, int] = {}
            for child in reduced.get(key, ()):
                if names[child] == names[key]:
                    for grand, count in children_of(child):
                        found.setdefault(grand, count)
                else:
                    found.setdefault(child, pair_weights[(key, child)])
            return sorted(found.items(), key=lambda pair: teach[pair[0]])

        nodes: list[dict[str, Any]] = []
        next_row = 0.0

        def place(key: str, parent: int | None, depth: int, earlier_run: int, count: int | None) -> float:
            nonlocal next_row
            earlier_run += earlier[key]
            node = {
                "id": len(nodes), "key": key, "name": names[key], "parent": parent, "n": count,
                "earlier": earlier[key], "_depth": depth, "_earlier_run": earlier_run,
            }
            nodes.append(node)
            rows = [place(child, node["id"], depth + 1, earlier_run, n) for child, n in children_of(key)]
            if rows:
                node["row"] = (rows[0] + rows[-1]) / 2
            else:
                node["row"] = next_row
                next_row += 1
            return node["row"]

        for root in roots:
            place(root, None, 0, 0, None)
            next_row += 0.5
        earlier_cols = max((node["_earlier_run"] for node in nodes if node["earlier"]), default=0)
        for node in nodes:
            depth, run = node.pop("_depth"), node.pop("_earlier_run")
            node["col"] = depth if node["earlier"] else earlier_cols + depth - run
        return {
            "earlier_cols": earlier_cols,
            "cols": max((node["col"] for node in nodes), default=-1) + 1,
            "rows": max(next_row - 0.5, 0), "nodes": nodes,
        }


def collect_student_stuck_chains(
    diagnoses: Sequence[SessionStepDiagnosis], student_id: int, current_volume_order: int | None,
) -> dict[str, Any]:
    """学生卡点链路：在至少 2 道小问独立失分的关键步骤或知识点为起点，连到同一步里一起失分的后学内容。"""
    catalog = StuckChainLayout(current_volume_order)
    fails: dict[str, dict[tuple, dict[str, Any]]] = defaultdict(dict)
    mets: dict[str, set] = defaultdict(set)
    pairs: dict[tuple[str, str], set] = defaultdict(set)
    for diagnosis in diagnoses:
        student_items = diagnosis.students.get(int(student_id)) or {}
        for question_id, entries in diagnosis.questions.items():
            item = student_items.get(question_id) or {}
            if item.get("availability") != "available":
                continue
            steps = {str(step.get("step_id")): step for step in item.get("steps") or []}
            item_key = (diagnosis.session_id, str(question_id))
            for entry in entries:
                step = steps.get(str(entry["step_id"]))
                if step is None or step.get("state") not in {"independent", "met"}:
                    continue
                keys = catalog.step_keys(
                    entry["key_steps"], diagnosis.linked_nodes.get((question_id, str(entry["step_id"])), ()))
                if step["state"] == "met":
                    for key in keys:
                        mets[key].add(item_key)
                    continue
                record = {
                    "session_id": diagnosis.session_id, "session_name": diagnosis.session_name,
                    "question_id": str(question_id), "step_id": str(entry["step_id"]),
                    "goal": str(step.get("goal") or ""), "reason": str(step.get("reason") or ""),
                    "source": item.get("source"),
                }
                for key in keys:
                    fails[key][item_key] = record
                for pair in combinations(keys, 2):
                    pairs[pair].add(item_key)
    chains = catalog.layout(
        {key for key, items in fails.items() if len(items) >= 2},
        {pair: len(items) for pair, items in pairs.items()})
    for node in chains["nodes"]:
        node["fails"] = len(fails[node["key"]])
        node["mets"] = len(mets[node["key"]])
        node["items"] = sorted(
            fails[node["key"]].values(),
            key=lambda item: (item["session_id"], item["question_id"], item["step_id"]))
    return chains


def apply_step_diagnosis(page_data: dict, diagnosis: SessionStepDiagnosis, *, student_names: Mapping[int, str] | None = None) -> None:
    """Merge saved cause members with current independent failures, by student."""
    page_data["step_diagnosis"] = diagnosis.summary
    questions = {question["question_id"]: question for question in page_data.get("questions") or []}
    for qid, question in questions.items():
        question["key_steps"] = diagnosis.questions.get(qid, [])
    for hotspot in diagnosis.summary["hotspots"]:
        repeated_fails: dict[int, set[str]] = defaultdict(set)
        for student_id, student_items in diagnosis.students.items():
            for qid in hotspot["questions"]:
                for step in (student_items.get(qid) or {}).get("steps") or []:
                    if (step.get("state") == "independent"
                            and any(target.get("key") == hotspot["key"] for target in step.get("key_steps") or [])):
                        repeated_fails[int(student_id)].add(str(qid))
        hotspot["repeated_students"] = sorted((
            {"student_id": str(student_id),
             "student_name": str((student_names or {}).get(student_id) or f"学生 {student_id}"),
             "fails": len(question_ids)}
            for student_id, question_ids in repeated_fails.items() if len(question_ids) >= 2),
            key=lambda item: (-item["fails"], item["student_name"], item["student_id"]))
        merged = {}
        mapped, unclassified = False, False
        for qid in hotspot["questions"]:
            question = questions.get(qid) or {}
            for cause in question.get("causes") or []:
                if cause.get("category") == "未作答" or cause.get("kind") in {"response_state", "carry_forward", "review"}:
                    continue
                ids = cause.get("step_ids") or ([cause["step_id"]] if cause.get("step_id") else [])
                if not ids:
                    unclassified = True
                    continue
                mapped = True
                members = {int(sid) for evidence in cause.get("evidence") or [] for sid in evidence.get("student_ids") or []}
                eligible, examples = set(), set()
                for student_id in members:
                    student_item = diagnosis.students.get(student_id, {}).get(qid) or {}
                    for step in student_item.get("steps") or []:
                        if step["state"] == "independent" and step["step_id"] in ids and any(target["key"] == hotspot["key"] for target in step["key_steps"]):
                            eligible.add(student_id)
                            if step["reason"]:
                                examples.add(step["reason"])
                if not eligible:
                    continue
                reason = str(cause.get("reason") or "")
                entry = merged.setdefault(reason, {"reason": reason, "category": str(cause.get("category") or ""),
                    "members": set(), "questions": set(), "examples": set()})
                entry["members"].update(eligible)
                entry["questions"].add(qid)
                entry["examples"].update(examples)
        hotspot["causes_status"] = "partial" if mapped and unclassified else "ready" if mapped else "unclassified" if unclassified else "missing"
        hotspot["causes"] = sorted(({"reason": entry["reason"], "category": entry["category"],
            "count": len(entry["members"]), "questions": sorted(entry["questions"]),
            "examples": sorted(entry["examples"])[:3]} for entry in merged.values()),
            key=lambda entry: (-entry["count"], entry["reason"]))


def _step_reason(record, source: str) -> str:
    if source == "teacher" and record.get("deduction_source") == "teacher":
        return str(record.get("teacher_note") or "教师逐步扣分，未记录具体原因").strip()
    return str(record.get("missing_or_error") or record.get("reason") or "").strip()
