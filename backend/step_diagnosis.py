from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from pathlib import Path
from typing import Any

from backend.config_generation.contract import iter_effective_rubric_item_refs
from backend.config_generation.score_policy import OBJECTIVE_TYPES
from backend.scan_grading.operation_evidence import operation_supported
from integration.data_generation import (
    file_state,
    grading_read_token,
    question_bank_read_token,
)
from integration.diagnosis_profile_service import _observed_step_points, _teacher_step_records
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
from question_bank.stored_json import load_stored_json
from question_bank.taxonomy.linked_operations import (
    FORMULA, RATIONALIZE, SPECIFIC_FORMULAS, TOTAL, observed_work,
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
_RELEASE_RULES = ResultCache(4, max_bytes=2 * 1024 * 1024)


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
    # A student page can span dozens of exams under one standard. Key the
    # parsed rules by the actual stored body, even if a release ID was reused.
    raw = row["payload_json"]
    text = isinstance(raw, str)
    fingerprint = hashlib.sha256(raw.encode("utf-8") if text else raw).digest()
    active, replacements = _RELEASE_RULES.get_or_compute(
        (text, fingerprint), lambda: _parse_release_rules(raw),
    )
    return active, replacements, str(row["release_id"] or "")


def _parse_release_rules(raw: str | bytes) -> tuple[set[str], dict[str, str]]:
    from question_bank.taxonomy.key_step_prerequisites import release_prerequisites

    payload = load_stored_json(raw)
    labels = {
        str(node["stable_key"]): str(node.get("display_name") or "").split("｜")[-1]
        for node in payload.get("core_nodes") or ()
        if node.get("status") == "active"
    }
    replacements = {
        str(item["retired_key"]): str(item["replacement_key"])
        for item in payload.get("replacements") or ()
    }
    release_prerequisites(labels)
    return set(labels), replacements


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


def _resolved_skill_keys(links, active_sk: set[str], replacements: dict[str, str]) -> list[str]:
    for role in ("direct", "supporting_prerequisite"):
        resolved = []
        for link in links:
            key = str(link.get("stable_key") or link.get("term_id") or "")
            if link.get("role") != role or link.get("resolution_status") != "resolved" or not key.startswith("sk_"):
                continue
            mapped = _resolve_snapshot_skill_key(key, active_sk, replacements) if active_sk else key
            if mapped and mapped not in resolved:
                resolved.append(mapped)
        if resolved:
            return resolved
    return []


def _observed_targets(targets, anchored, record, status):
    """合问中的参考方法和汇总分不能单独证明学生用了该方法或在此失误。"""
    ink = str(record.get("student_evidence") or "")
    checks = {c.get("stable_key"): c.get("state") for c in record.get("operation_checks") or ()
              if isinstance(c, Mapping)}
    keep = []
    for target in targets:
        key = target["key"]
        if key == FORMULA and SPECIFIC_FORMULAS.intersection(checks):
            continue
        if not operation_supported(key, status, ink):
            continue
        if key in anchored:
            if not observed_work(key, ink):
                continue
            if key in {RATIONALIZE, TOTAL} and checks.get(key) != status:
                continue
            if status == "independent" and checks.get(key) != status and (
                    "independent" in checks.values() or record.get("learning_impact") == "local"):
                continue
        keep.append(target)
    return keep


def _key_step_name(key: str, knowledge) -> str:
    from question_bank.taxonomy.key_step_prerequisites import describe
    node = knowledge.node(key) if knowledge else None
    name = node.display_name if node else describe(key)[0] if key.startswith("sk_") else "历史知识点"
    return str(name).split("｜")[-1].removeprefix("技能·")


def restore_imported_step_labels(
    page_data: dict[str, Any], rubric: Mapping[str, Any], *,
    session_id: int, bank_path: Path, question_id: str,
) -> None:
    """Resolve old whole-question import labels from this exam's saved analysis."""
    from question_bank.solution_evidence.knowledge_links import load_point_links
    from question_bank.solution_evidence.part_assessments import rubric_step_matches_point

    display = next((q for q in page_data.get("questions", ()) if q["question_id"] == question_id), None)
    question = next((q for q in rubric.get("questions", ()) if q["question_id"] == question_id), None)
    if not display or not question or not display.get("key_steps"):
        return
    parts = question.get("parts") or ()
    if len(parts) != 1 or parts[0].get("evidence_part_id") != question_id:
        return
    steps = parts[0].get("steps") or ()
    if not steps or any(len(step.get("evidence_point_ids") or ()) != 1 for step in steps):
        return

    snapshot = load_snapshot(bank_path.parent.parent / "config" / "uploaded", session_id)
    frozen = (snapshot or {}).get("questions", {}).get(question_id) or {}
    if not frozen.get("usable"):
        return
    by_point = {step["evidence_point_ids"][0]: step for step in steps}
    frozen_ids = {point["evidence_point_id"] for part in frozen["evidence"]["parts"]
                  for point in part["evidence_points"]}
    if len(by_point) != len(steps) or by_point.keys() <= frozen_ids:
        return
    with closing(_open_direct_read_connection(bank_path)) as bank:
        matches = []
        for row in bank.execute(
            "SELECT evidence_version_id, evidence_json FROM question_solution_evidence_versions "
            "WHERE question_id=? AND source_kind='combined_model' AND source_reference LIKE ?",
            (frozen["bank_question_id"], f"deferred-linked:config:{session_id}:%:{question_id}:%"),
        ):
            evidence = load_stored_json(row["evidence_json"])
            points = {point["evidence_point_id"]: point for part in evidence["parts"]
                      for point in part["evidence_points"]}
            if points.keys() == by_point.keys() and all(
                rubric_step_matches_point(step, points[pid]) for pid, step in by_point.items()
            ):
                matches.append(str(row["evidence_version_id"]))
        if len(matches) != 1:
            return
        try:
            knowledge = CurrentKnowledgeResolver.from_connection(bank)
        except CurrentKnowledgeUnavailable:
            return
        active, replacements, release_id = _release_skill_key_rules(bank)
        links = load_point_links(bank_path, matches, release_id, connection=bank).get(matches[0], {})
    step_links = {
        step["step_id"]: _resolved_skill_keys(
            [{"stable_key": link.stable_key, "role": link.role, "resolution_status": link.resolution_status}
             for link in links.get(pid, ()) if link.role == "direct"],
            active, replacements,
        ) for pid, step in by_point.items()
    }
    display["key_steps"] = [
        {**step, "key_steps": [{"key": key, "name": _key_step_name(key, knowledge)}
                               for key in step_links[step["step_id"]]]}
        if step["step_id"] in step_links else step
        for step in display["key_steps"]
    ]


@dataclass
class SessionStepDiagnosis:
    summary: dict[str, Any]
    questions: dict[str, list[dict[str, Any]]]
    students: dict[int, dict[str, dict[str, Any]]]
    session_id: int = 0
    session_name: str = ""
    linked_nodes: dict[tuple[str, str], list[dict[str, Any]]] = field(default_factory=dict)
    changed_step_questions: set[str] = field(default_factory=set)
    supporting: dict[tuple[str, str, str], tuple] = field(default_factory=dict)
    type_steps: dict[tuple[str, str], list] = field(default_factory=dict)


_STEP_DIAGNOSIS_CACHE = ResultCache(24, max_bytes=32 * 1024 * 1024)
_UNRESOLVED_STEP_HISTORY = (None, {})


def build_session_step_diagnosis(
    db, session_id: int, *, student_ids: Sequence[int],
    question_bank_path: Path | None = None, include_patterns: bool = False,
    assessment_rows=None, use_saved_step_history: bool = False,
    question_projection=None, cause_sources=None,
) -> SessionStepDiagnosis:
    """Current exam display only. No mastery updates, model calls or saved state."""
    from backend.session_analysis import question_bank_db_path

    if assessment_rows is not None or question_projection is not None or cause_sources is not None:
        return _build_session_step_diagnosis_uncached(
            db, session_id, student_ids=student_ids, question_bank_path=question_bank_path,
            include_patterns=include_patterns, assessment_rows=assessment_rows,
            use_saved_step_history=use_saved_step_history, question_projection=question_projection,
            cause_sources=cause_sources)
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
        use_saved_step_history,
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
            use_saved_step_history=use_saved_step_history,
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


def _match_saved_steps(earlier, current) -> dict[str, str]:
    def same_requirement(old, new):
        return (
            old.get("core_goal") and old["core_goal"] == new.get("core_goal")
            and all(set(old.get(key) or ()) == set(new.get(key) or ())
                    for key in ("required_elements", "counterexamples"))
            and set(old.get("equivalent_rules") or ()) <= set(new.get("equivalent_rules") or ())
            and (old.get("answer_kind") or "fixed") == (new.get("answer_kind") or "fixed")
            and all((old.get(key) or None) == (new.get(key) or None) for key in (
                "observable_evidence", "answer_anchor", "justification", "deduction_rules",
            ))
        )

    candidates = {
        str(old["step_id"]): [str(new["step_id"]) for new in current if same_requirement(old, new)]
        for old in earlier
    }
    usage = Counter(sid for choices in candidates.values() for sid in choices)
    return {old_id: choices[0] for old_id, choices in candidates.items()
            if len(choices) == 1 and usage[choices[0]] == 1}


def _graded_rubric_paths(grading, session_id, before_edit, root, result_groups):
    """Use the rubric from the grading job when available, with the legacy generation fallback."""
    receipts = dict(grading.execute(
        "SELECT json_extract(result_json, '$.last_event.run_id'), "
        "json_extract(payload_json, '$.expected_rubric_path') FROM jobs WHERE job_type='grading_run' "
        "AND CAST(json_extract(payload_json, '$.session_id') AS INTEGER)=? "
        "AND json_extract(result_json, '$.last_event.run_id') IS NOT NULL "
        "AND json_extract(payload_json, '$.expected_rubric_path') IS NOT NULL ORDER BY id",
        (session_id,),
    ).fetchall())
    batches = {}
    recorded_results = set()
    for result_id, run_id, started_at, fingerprint, mode, recorded_at in grading.execute(
        "SELECT r.id, g.id, g.started_at, g.config_fingerprint, g.grading_mode, i.updated_at FROM grading_runs g "
        "JOIN grading_run_items i ON i.run_id=g.id AND i.status='graded' "
        "JOIN session_results r ON r.id=i.result_id AND r.session_id=g.session_id "
        "WHERE g.session_id=? AND g.started_at<=r.graded_at ORDER BY i.updated_at DESC, g.id DESC",
        (session_id,),
    ):
        if result_id in before_edit:
            recorded_results.add(result_id)
            # Legacy hybrid runs could publish the final sheets after the run ended.
            if mode in {"hybrid_batch", "full_paper"} or recorded_at >= before_edit[result_id]:
                batches.setdefault(result_id, (run_id, started_at, fingerprint))

    sources = dict.fromkeys(recorded_results)
    receipt_paths = {}
    for run_id, stored in receipts.items():
        try:
            receipt_paths[run_id] = resolve_stored_file_path(stored, data_root=root)
        except ValueError:
            continue
    for result_id, (run_id, started_at, _) in batches.items():
        if run_id in receipt_paths:
            sources[result_id] = (receipt_paths[run_id], started_at)

    # A batch of individual pages must use each student's own legacy cutoff.
    legacy_groups = defaultdict(list)
    for result_id, (run_id, _, _) in batches.items():
        if run_id not in receipts:
            legacy_groups[result_groups.get(result_id)].append(result_id)
    for legacy in legacy_groups.values():
        if len({batches[r][2] for r in legacy}) != 1:
            continue
        first_batch = min(batches[r][1] for r in legacy)
        job = grading.execute(
            "SELECT id FROM jobs WHERE job_type='config_generation' AND status='succeeded' "
            "AND CAST(json_extract(payload_json, '$.session_id') AS INTEGER)=? "
            "AND json_extract(result_json, '$.outcome')='complete' AND finished_at<? "
            "ORDER BY finished_at DESC, id DESC LIMIT 1", (session_id, first_batch),
        ).fetchone()
        if job is not None:
            archive = root / "config" / "uploaded" / f"rubric_job-{job[0]}.json"
            sources.update(dict.fromkeys(legacy, (archive, first_batch)))
    return sources


def _saved_item_points(bank, session_id, cutoff, item, question, old_part):
    """Read the point identities and dependencies used by the earlier rubric."""
    from question_bank.solution_evidence.part_assessments import match_rubric_parts

    version_id = question.get("source_evidence_version_id")
    steps = old_part["steps"]
    if version_id and all(step.get("evidence_point_ids") for step in steps):
        if (version_id == item.assessment.get("evidence_version_id")
                and all(set(step["evidence_point_ids"]) <= item.evidence_points.keys() for step in steps)):
            return item.evidence_points, steps
        row = bank.execute(
            "SELECT evidence_json FROM question_solution_evidence_versions "
            "WHERE question_id=? AND evidence_version_id=?",
            (item.bank_question_id, version_id),
        ).fetchone()
        if row is not None:
            try:
                evidence = load_stored_json(row[0])
            except ValueError:
                return {}, ()
            if isinstance(evidence, Mapping):
                points = {point["evidence_point_id"]: point for part in evidence.get("parts", ())
                          for point in part["evidence_points"]}
                if all(set(step["evidence_point_ids"]) <= points.keys() for step in steps):
                    return points, steps
        return {}, ()

    parts = []
    for row in bank.execute(
        "SELECT evidence_json FROM question_solution_evidence_versions WHERE question_id=? "
        "AND source_kind='combined_model' AND source_reference LIKE ? AND created_at<?",
        (item.bank_question_id, f"deferred-linked:config:{session_id}:%:{item.parent_ref}:%", cutoff),
    ):
        try:
            evidence = load_stored_json(row[0])
        except ValueError:
            continue
        if isinstance(evidence, Mapping) and (part := match_rubric_parts(question, evidence).get(item.item_ref)):
            parts.append(part)
    if len(parts) != 1:
        return {}, ()
    by_goal = {point["target"]: point for point in parts[0]["evidence_points"]}
    return ({point["evidence_point_id"]: point for point in by_goal.values()},
            [{**step, "evidence_point_ids": [by_goal[step["core_goal"]]["evidence_point_id"]]}
             for step in steps])


def _saved_step_history(grading, bank, session, root, rubric, items, rows, *, individual_pages, cause_sources=None):
    """Recover legacy scan step identities for the on-screen diagnosis."""
    raw_path = session.get("rubric_path")
    if not raw_path:
        return {}
    try:
        path = resolve_stored_file_path(raw_path, data_root=root)
        saved_at = datetime.fromtimestamp(path.stat().st_mtime).isoformat(" ", timespec="seconds")
    except (OSError, ValueError):
        return {}
    before_edit, rows_by_result = {}, defaultdict(dict)
    for row in rows:
        ref, graded_at = str(row["question_id"]), str(row.get("graded_at") or "")
        item = items.get(ref)
        state = row.get("assessment_state") or {}
        if (not item or not item.steps or not ("" < graded_at < saved_at)
                or row.get("diagnosis_source") == "import_diagnosis"
                or not (state.get("step_assessments") or state.get("teacher_review"))):
            continue
        result_id = int(row["result_id"])
        before_edit[result_id] = graded_at
        rows_by_result[result_id][ref] = state.get("step_assessments") or ()
    if not before_edit:
        return {}

    session_id = int(session["id"])
    groups = {int(row["result_id"]): row["student_id"] for row in rows} if individual_pages else {}
    sources = _graded_rubric_paths(grading, session_id, before_edit, root, groups)
    current_parts = {ref: (parent, part) for ref, parent, _, part in iter_effective_rubric_item_refs(rubric)}
    by_source = defaultdict(list)
    for result_id, source in sources.items():
        by_source[source].append(result_id)
    history = {}
    for source, result_ids in by_source.items():
        if source is not None and source[0] == path:
            continue
        archive = {}
        if source is not None:
            if cause_sources is not None:
                cause_sources.setdefault("files", {})[source[0]] = file_state(source[0])
            try:
                payload = json.loads(source[0].read_text(encoding="utf-8"))
                if isinstance(payload, Mapping):
                    archive = {(ref, parent): (q, part) for ref, parent, q, part in iter_effective_rubric_item_refs(payload)}
            except (OSError, ValueError):
                pass
        recovered = {}
        for ref in {ref for result_id in result_ids for ref in rows_by_result[result_id]}:
            parent, new_part = current_parts[ref]
            old_question, old_part = archive.get((ref, parent), ({}, {}))
            old_steps, new_steps = old_part.get("steps") or (), new_part.get("steps") or ()
            remap = (_match_saved_steps(old_steps, new_steps)
                     if old_part.get("response_mode") == new_part.get("response_mode") else {})
            if (len(remap) == len(old_steps) == len(new_steps)
                    and list(remap) == [str(step["step_id"]) for step in new_steps]
                    and all(old == new for old, new in remap.items())):
                continue
            recovered[ref] = _UNRESOLVED_STEP_HISTORY
            if not remap:
                continue
            item = items[ref]
            linked = {step["step_id"] for step in item.steps if step["evidence_point_ids"]
                      and set(step["evidence_point_ids"]) <= item.evidence_points.keys()}
            remap = {old_id: new_id for old_id, new_id in remap.items() if new_id in linked}
            if not remap:
                continue
            points, steps = _saved_item_points(bank, session_id, source[1], item, old_question, old_part)
            if points:
                historical_item = SimpleNamespace(
                    steps=tuple({**step, "part_id": ref} for step in steps),
                    point_links={}, evidence_points=points,
                )
                recovered[ref] = (historical_item, remap)
        history.update({(result_id, ref): recovered[ref] for result_id in result_ids
                        for ref in rows_by_result[result_id] if ref in recovered})
    for result_id in before_edit.keys() - sources.keys():
        # Some legacy scans predate the batch ledger. A missing step identity is
        # still evidence of a different rubric; do not attach the overlapping IDs.
        for ref, records in rows_by_result[result_id].items():
            saved_ids = {str(record["step_id"]) for record in records
                         if isinstance(record, Mapping) and record.get("step_id")}
            if saved_ids and saved_ids != {step["step_id"] for step in items[ref].steps}:
                history[(result_id, ref)] = _UNRESOLVED_STEP_HISTORY
    return history


def _build_session_step_diagnosis_uncached(
    db, session_id: int, *, student_ids: Sequence[int],
    question_bank_path: Path | None = None, include_patterns: bool = False,
    assessment_rows=None, use_saved_step_history: bool = False,
    question_projection=None, cause_sources=None,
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
        projection = question_projection if question_projection is not None else QuestionTagProjectionService(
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
        if cause_sources is not None:
            # Private provenance stays out of the grade report and its shared cache.
            cause_sources.update(active=active_sk, replacements=replacements, records={},
                                 versions={str(q.get("question_id")): q.get("source_evidence_version_id")
                                           for q in rubric.get("questions") or ()})

        def frozen_skill_keys(frozen: dict[str, Any], pid: str) -> list[str]:
            return _resolved_skill_keys((frozen.get("links") or {}).get(pid, ()), active_sk, replacements)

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
                        if len(frozen_skill_keys(frozen, pid)) >= 2:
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
            resolved = frozen_skill_keys(frozen, str(pid))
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

        info = {}
        anchored = {}
        for item in items.values():
            frozen = (snapshot.get("questions") or {}).get(item.parent_ref) or {}
            moves = getattr(item, "operation_moves", {})
            for step in item.steps:
                sid = str(step["step_id"])
                keys, type_keys = [], []
                points = set(step.get("evidence_point_ids") or ())
                anchored[item.item_ref, sid] = {key for token in getattr(item, "operation_anchors", ())
                                                for key, _, p in [token.partition(":")] if p in points}
                for pid in step.get("evidence_point_ids") or []:
                    links = (frozen.get("links") or {}).get(str(pid), ())
                    direct = [link for link in links if link.get("role") == "direct"]
                    targets = _point_keys(frozen, str(pid))
                    for key in targets:
                        if key not in type_keys:
                            type_keys.append(key)
                    # 题型统计沿用原有解析。先修关系单独保存，不据此推定学生作答。
                    if not _resolved_skill_keys(direct, active_sk, replacements):
                        continue
                    parents = _resolved_skill_keys(
                        [link for link in links if link.get("role") == "supporting_prerequisite"],
                        active_sk, replacements)
                    for key in targets:
                        if key == RATIONALIZE and pid in moves:
                            continue
                        if key not in keys:
                            keys.append(key)
                        if parents:
                            ref = (item.item_ref, sid, key)
                            result.supporting[ref] = tuple(dict.fromkeys((
                                *result.supporting.get(ref, ()),
                                *((parent, _key_step_name(parent, knowledge)) for parent in parents))))
                if points.intersection(moves.values()) and RATIONALIZE not in keys:
                    keys.append(RATIONALIZE)
                result.type_steps[item.item_ref, sid] = [
                    {"key": key, "name": _key_step_name(key, knowledge)} for key in type_keys]
                names = [{"key": key, "name": _key_step_name(key, knowledge)} for key in keys]
                linked: dict[str, dict[str, Any]] = {}
                for pid in step.get("evidence_point_ids") or []:
                    for link in (frozen.get("links") or {}).get(str(pid), ()):
                        key = str(link.get("stable_key") or "")
                        if (link.get("resolution_status") != "resolved"
                                or not key.startswith(("kp_", "sk_")) or is_type_key(key)):
                            continue
                        if key.startswith("sk_") and active_sk:
                            key = _resolve_snapshot_skill_key(key, active_sk, replacements) or key
                        if key in type_keys:
                            continue
                        node = linked.setdefault(key, {"key": key, "name": _key_step_name(key, knowledge), "direct": False})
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
        if assessment_rows is not None:
            rows = list(assessment_rows)
        else:
            from backend.score_import.context import is_import_session_data_root

            if is_import_session_data_root(root, session_id):
                rows = db.results.get_active_assessment_evidence(student_ids=student_ids, session_ids=[session_id])
            else:
                rows = db.results.get_active_assessment_rows(
                    student_ids=list(student_ids), session_ids=[session_id],
                    include_diagnostics=False,
                    question_ids=tuple(qid for qid, item in items.items() if item.steps),
                )
        with db._connect() as grading:
            locked_details = [int(row["detail_id"]) for row in rows
                              if row.get("teacher_final_revision") is not None and row.get("detail_id") is not None]
            ai_scores = {
                int(row[0]): row[1] for row in grading.execute(
                    "SELECT id, ai_score_awarded FROM session_details "
                    "WHERE id IN (SELECT value FROM json_each(?))", (json.dumps(locked_details),),
                )
            } if locked_details else {}
            history = (_saved_step_history(grading, bank, session, root, rubric, items, rows,
                                           individual_pages=assessment_rows is not None, cause_sources=cause_sources)
                       if use_saved_step_history else {})
        result.changed_step_questions = {ref for _, ref in history}
        buckets = defaultdict(lambda: defaultdict(set))
        observed_students = set()
        for row in rows:
            qid, student_id = str(row["question_id"]), int(row["student_id"])
            item = items.get(qid)
            if item is None or not item.steps:
                continue
            state = row.get("assessment_state") or {}
            ai_records = state.get("step_assessments") or []
            historical = history.get((int(row.get("result_id") or 0), qid))
            old_item, remap = historical if historical is not None else (None, {})
            teacher = _teacher_step_records(item, row)
            assessed_item, display_ids = item, None
            if teacher is None and old_item is not None:
                teacher = _teacher_step_records(old_item, row)
                if teacher is not None:
                    assessed_item, display_ids = old_item, remap
            source = "teacher" if teacher is not None else "ai"
            records = teacher if teacher is not None else ai_records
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
            if historical is not None and source in {"ai", "teacher_confirmed_ai"}:
                assessed_item, display_ids = old_item, remap
            if not records or assessed_item is None:
                student_items[qid] = {"availability": "no_records", "source": None, "steps": []}
                continue
            states = step_states(assessed_item, records)
            if source == 'import_diagnosis':
                for record in records:
                    if record.get('import_state') == 'blank':
                        states[str(record['step_id'])] = 'blank'
            if teacher is None and state.get("answer_is_blank_or_no_valid_work"):
                states = dict.fromkeys(states, "blank")
            by_step = {str(record.get("step_id")): record for record in records if isinstance(record, Mapping)}
            # 位置框与简短批注只来自 AI 记录：教师逐步记录不含笔迹坐标。
            step_parts = {
                str(step["step_id"]): str(step.get("part_id") or "")
                for step in assessed_item.steps
            }

            def _ai_step_record(sid: str) -> Mapping | None:
                part_id = step_parts.get(sid, "")
                matches = [
                    record for record in ai_records
                    if isinstance(record, Mapping) and str(record.get("step_id") or "") == sid
                    and (not record.get("part_id") or not part_id
                         or str(record["part_id"]) == part_id)
                ]
                return matches[0] if matches else None

            entries = []
            assessed_scores = {str(step["step_id"]): step.get("step_score") or 0 for step in assessed_item.steps}
            for sid, status in states.items():
                display_id = sid if display_ids is None else display_ids.get(sid)
                if display_ids is not None and (display_id is None or status == "unknown"):
                    continue
                step_info = info[(qid, display_id)]
                step_info["counts"][status] += 1
                if source == "teacher_confirmed_ai" and status == "independent":
                    step_info["counts"]["independent_confirmed_ai"] += 1
                ai_record = (_ai_step_record(sid)
                             if historical is None or assessed_item is old_item else None)
                brief = ""
                if source in {"ai", "teacher_confirmed_ai"} and ai_record is not None:
                    brief = str(ai_record.get("brief") or "").strip()
                record = by_step.get(sid) or {}
                targets = step_info["key_steps"]
                if source != "teacher" and status in {"met", "independent"}:
                    targets = _observed_targets(targets, anchored[qid, display_id], record, status)
                if cause_sources is not None:
                    frozen = (snapshot.get("questions") or {}).get(item.parent_ref) or {}
                    current = next(s for s in item.steps if str(s["step_id"]) == display_id)
                    points = current.get("evidence_point_ids") or ()
                    version = frozen.get("source_evidence_version_id")
                    expected = cause_sources["versions"].get(item.parent_ref)
                    valid = bool(frozen.get("usable") and version and (not expected or expected == version)
                                 and points and all(p in item.evidence_points for p in points))
                    direct = {link.get("stable_key") or link.get("term_id") for p in points
                              for link in (frozen.get("links") or {}).get(str(p), ())
                              if link.get("role") == "direct" and link.get("resolution_status") == "resolved"}
                    if step_info["key_steps"] and not targets:
                        direct = set()
                    if set(points).intersection(getattr(item, "operation_moves", {})):
                        direct.discard(RATIONALIZE)
                    cause_sources["records"][student_id, qid, display_id] = dict(
                        record=record, original=sid, valid=valid, single=item.is_single_result, direct=direct,
                        points=points, version=version, part=step_parts.get(sid, ""),
                        remapped=display_ids is not None,
                        refs=[item.evidence_points[p].get("answer_anchor") for p in points
                              if valid and item.evidence_points[p].get("answer_anchor")])
                entries.append({"step_id": display_id, "goal": step_info["goal"], "state": status,
                    "key_steps": targets,
                    "mechanism": record.get("mechanism"),
                    "reason": "" if status == "blank" else _step_reason(record, source),
                    "box": _step_evidence_box(ai_record),
                    "max_score": assessed_scores[sid],
                    "score_awarded": record.get("score_awarded"),
                    "brief": brief})
                # Preserve verified actions separately from the awarded step. A teacher
                # step replaces the AI judgement, including its operation annotations.
                if (record.get("carried_error_from") or record.get("achievement") == "uncertain"
                        or (status == "independent" and record.get("learning_impact") == "unknown")
                        or (teacher is None and any(state.get(flag) for flag in (
                            "need_review", "needs_human_review", "answer_only_correct",
                            "answer_discarded_by_smudge", "prompt_injection_detected")))):
                    entries[-1]["process_unconfirmed"] = True
                if not entries[-1].get("process_unconfirmed") and status in {"independent", "met"}:
                    entries[-1]["operation_checks"] = [
                        c for c in record.get("operation_checks") or ()
                        if isinstance(c, Mapping) and operation_supported(
                            c.get("stable_key"), c.get("state"), str(record.get("student_evidence") or ""))]
                    entries[-1]["teacher_step"] = source == "teacher"
                    if (source != "teacher" and record.get("aspect_checks")
                            and str(record.get("student_evidence") or "").strip()
                            and not (record.get("need_review") or record.get("needs_human_review"))
                            and (status == "met" or record.get("missing_or_error"))):
                        entries[-1]["aspect_checks"] = record["aspect_checks"]
                    entries[-1]["explicit_step"] = (
                        not item.is_single_result and len(targets) == 1 and len(step_info["key_steps"]) == 1
                        and record.get("achievement") in {"full", "none"}
                        and (source == "teacher" or bool(str(record.get("student_evidence") or "").strip())))
                    if entries[-1]["explicit_step"] and status == "met" and source != "teacher":
                        from question_bank.taxonomy.step_observation import release_step_index, shows_action
                        key = step_info["key_steps"][0]["key"]
                        entries[-1]["explicit_step"] = shows_action(
                            release_step_index(knowledge), key, record["student_evidence"])
                    entries[-1]["learning_impact"] = record.get("learning_impact")
                    if status == "independent" and source != "teacher":
                        from backend.step_trace import record_pattern
                        record_pattern(entries[-1], record.get("student_evidence"))
                for target in targets:
                    bucket = buckets[target["key"]]
                    bucket[status].add(student_id)
                    if status in {"met", "independent"}:
                        bucket["observed"].add(student_id)
                    if source == "teacher_confirmed_ai" and status == "independent":
                        bucket["confirmed_ai"].add(student_id)
            if not entries:
                student_items[qid] = {"availability": "no_records", "source": None, "steps": []}
                continue
            if source == "teacher_confirmed_ai":
                result.summary["confirmed_ai_rows"] += 1
            observed_students.add(student_id)
            student_items[qid] = {"availability": "available", "scope": "key_steps", "source": source,
                                  "type_keys": [k for k in item.tags.get("knowledge_point", ()) if is_type_key(k)],
                                  "steps": entries}
        result.summary["students"] = len(observed_students)
        for key, bucket in buckets.items():
            if not bucket["observed"]:
                continue
            related = [(qid, step) for qid, steps in result.questions.items() for step in steps
                       if (qid not in result.changed_step_questions or step["counts"])
                       and any(target["key"] == key for target in step["key_steps"])]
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
    observed = _observed_step_points(projected, records) or {}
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
        values = [observed[pid][0] for pid in step.get("evidence_point_ids") or () if pid in observed]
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
    from backend.action_repeats import aspect_parent, describe_action, repeat_key
    from backend.step_trace import confirmed_errors, diagnostic_outcomes

    stats: dict[str, dict[str, Any]] = {}
    for diagnosis in diagnoses:
        for question_id, item in (diagnosis.students.get(int(student_id)) or {}).items():
            for step in item.get("steps") or []:
                state = str(step.get("state") or "")
                if state not in {"independent", "met", "carried", "blank", "uncertain"}:
                    continue
                for target, state in diagnostic_outcomes(step):
                    key = str(target.get("key") or "")
                    if not (key.startswith("sk_") or aspect_parent(key)):
                        continue
                    observed = repeat_key(key, step.get("mechanism"), aspect_parent(key) or key in confirmed_errors(step))
                    if observed != key or not target.get("name") or str(target["name"]).startswith("sk_"):
                        target = {**target, "name": describe_action(observed)[0]}
                        key = observed
                    entry = stats.setdefault(key, {
                        "key": key, "name": str(target.get("name") or key),
                        "fails": 0, "mets": 0, "carried": 0, "blank": 0,
                        "_items": {}, "_met_items": set(), "_carried_items": set(),
                        "_blank_items": set(), "_uncertain_items": set(),
                    })
                    item_key = (diagnosis.session_id, str(question_id))
                    if state == "independent":
                        reason = str(step.get("reason") or "")
                        if target.get("from_process"):
                            brief = str(step.get("brief") or "")
                            if brief and brief not in reason:
                                reason = "，".join(filter(None, (brief, reason)))
                        entry["_items"][item_key] = {
                            "session_id": diagnosis.session_id,
                            "session_name": diagnosis.session_name,
                            "question_id": str(question_id),
                            "step_id": str(step.get("step_id") or ""),
                            "goal": str(step.get("goal") or ""),
                            "reason": reason,
                            "source": item.get("source"),
                        }
                    elif state == "met":
                        entry["_met_items"].add(item_key)
                    elif state == "carried":
                        entry["_carried_items"].add(item_key)
                    elif state == "uncertain":
                        entry["_uncertain_items"].add(item_key)
                    else:
                        entry["_blank_items"].add(item_key)
    repeated, singles = [], []
    for entry in stats.values():
        entry["fails"] = len(entry["_items"])
        lost = set(entry["_items"])
        entry["mets"] = len(entry["_met_items"] - lost)
        entry["carried"] = len(entry["_carried_items"] - lost)
        entry["blank"] = len(entry["_blank_items"] - lost - entry["_met_items"])
        entry["uncertain"] = len(entry.pop("_uncertain_items") - lost)
        entry["items"] = sorted(
            entry.pop("_items").values(),
            key=lambda item: (item["session_id"], item["question_id"], item["step_id"]),
        )
        for private in ("_met_items", "_carried_items", "_blank_items"):
            entry.pop(private)
        if len({item["session_id"] for item in entry["items"]}) >= 2:
            repeated.append(entry)
        elif entry["fails"]:
            singles.append(entry)
    repeated.sort(key=lambda item: (-item["fails"], -item["mets"], item["name"]))
    singles.sort(key=lambda item: (item["name"], item["key"]))
    return {"repeated": repeated, "singles": singles}


class StuckChainLayout:
    """题型链路的节点目录与排版。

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
    *, repeats=None,
) -> dict[str, Any]:
    """保留旧版重复卡点目录。新版图使用独立的先修边，不再生成知识点共现边。"""
    from backend.action_repeats import aspect_parent
    from backend.step_trace import observations, trace
    from question_bank.taxonomy.curriculum_catalog import stable_key_teaching_position

    repeated = (repeats or collect_student_key_step_repeats(diagnoses, student_id))["repeated"]
    nodes = []
    for index, entry in enumerate(repeated):
        position = stable_key_teaching_position(aspect_parent(entry["key"]) or entry["key"])
        earlier = bool(current_volume_order and position and position[0] < current_volume_order)
        nodes.append({**entry, "id": index, "parent": None, "n": None,
                      "col": 0, "row": index, "earlier": earlier})
    return {"earlier_cols": 0, "cols": int(bool(nodes)), "rows": len(nodes), "nodes": nodes,
            "trace": trace({str(student_id): list(observations(diagnoses, student_id))}, personal=True)}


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
                if not ids or qid in diagnosis.changed_step_questions:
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
