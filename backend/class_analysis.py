"""错因整理与个人报告共用的错因保存、读取和统计。"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.error_causes import BLANK
from backend.mechanism_analysis import independent, mechanism_index, objective, blank
from backend.question_summary import request_summary, summary_prompt, summary_result, units
from backend.jobs.manager import (
    ActiveJobExistsError,
    JobContext,
    JobManager,
)
from backend.jobs.store import JobRecord
from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories

LOGGER = logging.getLogger(__name__)

from backend.report_results import (
    resolve_result_state,
)

CLASS_ANALYSIS_JOB_TYPE = "class_analysis_generate"
CLASS_ANALYSIS_STATE_DIRNAME = ".class_analysis"
CLASS_ANALYSIS_REPORT_KEY = "class:session"
NARRATIVE_CACHE_DIRNAME = ".analysis_narrative_cache"


def _cause_text(record: Any) -> str:
    from backend.error_causes import clean_cause_text

    parts = []
    seen = set()
    for label, value in (("扣分理由", record.deduction_reason), ("错因", record.error_summary),
                         ("错误类别", record.error_category), ("教师批语", record.teacher_comment)):
        text = clean_cause_text(value)
        if text and text not in seen:
            seen.add(text)
            parts.append(f"{label}：{text}")
    return "\n".join(parts) or "未记录具体错因"


def assemble_cause_data(db: Any, session_id: int, *, data_root: Path | None = None, include_markup: bool = True) -> Any:
    """复用成绩快照、作答文字和已绑定题目，跳过报告图片与题库回填。"""
    from backend.session_analysis import (
        assemble_session_analysis,
        enrich_personal_questions,
    )
    repositories = as_grading_repositories(db)
    data = assemble_session_analysis(repositories, session_id, data_root=data_root,
                                     page_only=True, include_answer_evidence=True)
    enrich_personal_questions(repositories, data, data_root, include_images=False, include_markup=include_markup)
    return data


def _cause_rubric(data: Any, question_id: str) -> dict[str, Any]:
    from backend.session_analysis import parent_question_id
    allowed = {"question_id", "question_type", "part_id", "max_score", "stem_summary", "question_text",
               "text", "parts", "deduction_policy", "proof_obligations", "steps", "canonical_answer",
               "step_id", "description", "evidence", "evidence_required", "score", "points",
               "deduction_rules", "answer_only", "final_answer_required", "equivalent_answers",
               "part_score", "step_score", "core_goal", "required_elements", "allow_alternative_methods",
               "presentation_rules", "rule_id", "rule", "max_deduction", "require_final_answer",
               "answer_only_max_score", "response_mode", "accepted_forms", "answer"}

    def project(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: project(item) for key, item in value.items() if key in allowed}
        if isinstance(value, list):
            return [project(item) for item in value]
        return value

    return {key: value for q in data.rubric.get("questions", []) if isinstance(q, dict)
            and parent_question_id(str(q.get("question_id") or "")) == parent_question_id(question_id)
            for key, value in project(q).items()}


def _rubric_step_lookup(
    steps: list[dict[str, Any]], step_id: Any, part_id: Any,
) -> dict[str, Any] | None:
    """按 step_id 定位评分步骤；双方都带 part_id 时还必须相同。"""
    for step in steps:
        if str(step.get("step_id") or "") != str(step_id or ""):
            continue
        if part_id and step.get("part_id") and str(step["part_id"]) != str(part_id):
            continue
        return step
    return None


def _cause_evidence(student: Any, record: Any, data: Any = None, *, by_step: bool = True,
                    previous: list[Any] | None = None, steps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from backend.error_causes import clean_cause_text
    if previous is None:
        from backend.session_analysis import natural_question_order, parent_question_id
        parent = parent_question_id(record.question_id)
        siblings = {item.question_id: item for item in student.records
                    if parent_question_id(item.question_id) == parent}
        order = natural_question_order(siblings)
        previous = [siblings[qid] for qid in order[:order.index(record.question_id)]]
    evidence = {
        "text": _cause_text(record), "student_answer": record.student_answer,
        "evidence_steps": record.evidence_steps, "missing_steps": record.missing_steps,
        "teacher_confirmed": record.teacher_confirmed,
        "previous_answers": [{"question_id": item.question_id, "student_answer": item.student_answer,
                              "text": _cause_text(item), "evidence_steps": item.evidence_steps}
                             for item in previous],
    }
    teacher_comment = clean_cause_text(getattr(record, "teacher_comment", None))
    if getattr(record, "answer_state", ""):
        evidence["answer_state"] = record.answer_state
    if record.teacher_confirmed and teacher_comment:
        evidence["teacher_comment"] = teacher_comment
    rubric = getattr(data, "rubric", None)
    if by_step and getattr(record, "failed_steps", None) and isinstance(rubric, dict):
        if steps is None:
            from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps
            steps = rubric_scoring_unit_steps(rubric, record.question_id)
        units = []
        for failed in record.failed_steps:
            step = _rubric_step_lookup(steps, failed.get("step_id"), failed.get("part_id"))
            step = step or {}
            unit = dict(failed)
            if step.get("core_goal") is not None:
                unit["core_goal"] = step["core_goal"]
            if step.get("step_score") is not None:
                unit["step_score"] = step["step_score"]
            units.append(unit)
        if units:
            evidence["failed_steps"] = units
    return evidence


def _evidence_key(evidence: dict[str, Any]) -> str:
    item = {key: value for key, value in evidence.items() if key != "id"}
    if isinstance(item.get("failed_steps"), list):
        item["failed_steps"] = [
            {key: value for key, value in step.items() if key != "id"}
            if isinstance(step, dict) else step
            for step in item["failed_steps"]
        ]
    return json.dumps(item, ensure_ascii=False, sort_keys=True)




def _numbered_evidence(item: dict[str, Any], index: int) -> dict[str, Any]:
    """证据 id 为 E{n}；独立扣分步骤单元为 E{n}.S{k}，供模型逐步引用。"""
    evidence_id = f"E{index}"
    entry = {"id": evidence_id, **item}
    steps = entry.get("failed_steps")
    if isinstance(steps, list) and steps:
        entry["failed_steps"] = [
            {**unit, "id": f"{evidence_id}.S{step_index}"} if isinstance(unit, dict) else unit
            for step_index, unit in enumerate(steps, start=1)
        ]
    return entry


def build_cause_inputs(
    data: Any, *, by_step: bool = True,
    question_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """全场共用逐题输入；只有批语、作答及前问证据都相同才合并，不发送身份。

    by_step 为兼容判定保留 False 口径（v3 输入形状）：不带 failed_steps。
    """
    from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps
    from backend.session_analysis import natural_question_order, parent_question_id

    evidence: dict[str, dict[str, dict[str, Any]]] = {}
    members: dict = {}
    rubric = getattr(data, "rubric", None)
    parent_by_question: dict[str, str] = {}
    steps_by_question: dict[str, list[dict[str, Any]]] = {}
    for student in data.students:
        siblings_by_parent: dict[str, dict[str, Any]] = {}
        for record in student.records:
            qid = record.question_id
            if qid not in parent_by_question:
                parent_by_question[qid] = parent_question_id(qid)
            siblings_by_parent.setdefault(parent_by_question[qid], {})[qid] = record
        ordered_siblings: dict[str, list[str]] = {}
        for record in student.records:
            qid = record.question_id
            if (question_ids is not None and qid not in question_ids) or not record.lost:
                continue
            if not independent(record):
                continue
            parent = parent_by_question[qid]
            siblings = siblings_by_parent[parent]
            if parent not in ordered_siblings:
                ordered_siblings[parent] = natural_question_order(siblings)
            order = ordered_siblings[parent]
            previous = [siblings[earlier] for earlier in order[:order.index(qid)]]
            if by_step and getattr(record, "failed_steps", None) and isinstance(rubric, dict) and qid not in steps_by_question:
                steps_by_question[qid] = rubric_scoring_unit_steps(rubric, qid)
            item = _cause_evidence(student, record, data, by_step=by_step,
                                   previous=previous, steps=steps_by_question.get(qid))
            if blank(record):
                item.pop("failed_steps", None)
                item["answer_state"] = "blank"
            key = _evidence_key(item)
            evidence.setdefault(qid, {})[key] = item
            members.setdefault(qid, {}).setdefault(key, []).append(student.student_id)

    return [{
        "question_id": info.question_id, "max_score": info.max_score,
        "stem_summary": info.stem_summary, "canonical_answer": info.canonical_answer,
        "question_text": info.question_text, "reference_analysis": info.reference_analysis,
        "rubric": _cause_rubric(data, info.question_id),
        "evidence_students": {f"E{i}": sorted(members[info.question_id][key])
                              for i, key in enumerate(sorted(evidence[info.question_id]), start=1)},
        "evidence": [_numbered_evidence(item, index) for index, (_key, item) in
                     enumerate(sorted(evidence[info.question_id].items()), start=1)],
    } for info in data.questions if evidence.get(info.question_id)]


def display_cause_inputs(data: Any, state: Any, *, question_ids: set[str] | None = None) -> list[dict[str, Any]]:
    """按当前最终分构造本地兜底。存量讲评沿用原证据编号。"""
    return build_cause_inputs(data, question_ids=question_ids)


def _step_units(source: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    """{单元 id: (所属证据 id, 单元)}：按步骤拆分产生的可引用单元。"""
    units: dict[str, tuple[str, dict[str, Any]]] = {}
    for item in source.get("evidence") or []:
        for unit in item.get("failed_steps") or []:
            if isinstance(unit, dict) and isinstance(unit.get("id"), str) and unit["id"]:
                units[unit["id"]] = (item["id"], unit)
    return units


def _merge_overlapping(sets: list[set[str]]) -> list[set[str]]:
    """有交集的键集并成一组；输入集合不被修改。"""
    merged: list[set[str]] = []
    for keyset in sets:
        overlap = [group for group in merged if group & keyset]
        for group in overlap:
            keyset |= group
            merged.remove(group)
        merged.append(set(keyset))
    return merged


def apply_cause_results(
    page: dict[str, Any] | None, data: Any, all_inputs: list[dict[str, Any]],
    state: Any, *, session_id: int | None = None,
    question_bank_path: Path | None = None,
    option_only: bool = False,
    include_evidence_details: bool = True,
    include_mechanism_members: bool = False,
) -> dict[str, Any]:
    """按保存结果和学生归属投影到当前班级，更新提醒不阻止展示和统计。"""
    from backend.error_causes import CAUSE_CATEGORIES
    from backend.error_patterns import CHOICE_TYPES, session_bank_context
    from backend.session_analysis import parent_question_id

    stored = ((state or {}).get("cause_analysis") or {}).get("questions") or {}
    bank_map: dict[str, int] = {}
    if session_id is not None and question_bank_path is not None:
        bank_context = session_bank_context(question_bank_path, int(session_id), include_related=False)
        bank_map = {parent: int(ctx["bank_id"]) for parent, ctx in bank_context.items()}
    types = {q.question_id: q.question_type for q in data.questions}
    sources = {src["question_id"]: src for src in all_inputs}
    from backend.error_patterns import answer_hints

    hints = answer_hints(question_bank_path, bank_map.values())
    for question in (page or {}).get("questions", []):
        qid = question["question_id"]
        if objective(types.get(qid)):
            bank_id = bank_map.get(parent_question_id(qid))
            question["bank_question_id"] = bank_id
            question["answer_hints"] = hints.get(bank_id, {})
            question["causes"] = []
            question["causes_grouped"] = True
    # 保留存量讲评只读展示。新选择、填空仅统计作答。
    sources = {qid: src for qid, src in sources.items()
               if not objective(types.get(qid)) or (stored.get(qid) or {}).get("result")}
    if option_only:
        # 成绩导入考试只整理有题库链接的选择题；其余题目不计入待整理。
        option_qtypes = {
            str(info.question_id): str(info.question_type or "")
            for info in getattr(data, "questions", [])
        }
        sources = {
            question_id: source
            for question_id, source in sources.items()
            if option_qtypes.get(question_id) in CHOICE_TYPES
            and parent_question_id(question_id) in bank_map
        }
    counts = {"current": 0, "stale": 0, "missing": 0}
    failed_ids, failed_update_ids = [], []
    times, origins = [], set()
    question_pages = {item["question_id"]: item for item in (page or {}).get("questions", [])}
    prepared_records = _index_saved_error_records(state, data, all_inputs, question_ids=set(question_pages))
    lost_students: dict[str, set[int]] = {}
    for student in data.students:
        for record in student.records:
            if record.lost and record.question_id in question_pages:
                lost_students.setdefault(record.question_id, set()).add(student.student_id)
    for question_id, source in sources.items():
        saved = stored.get(question_id) or {}
        has_result = isinstance(saved.get("result"), dict)
        question_state = resolve_result_state(saved if has_result else None, "causes")["status"]
        if not has_result and not any(name != BLANK for _, _, _, name in units(source)):
            question_state = "current"
        counts[question_state] += 1
        if _cause_attempt_failed(saved):
            failed_ids.append(question_id)
            if has_result and not saved.get("local_only_partial"):
                failed_update_ids.append(question_id)
        if not has_result:
            saved = {"input": source, "result": summary_result(source)}
        else:
            times.append(saved.get("generated_at") or "")
            origins.add(saved.get("origin") or "model")
        by_step = _saved_uses_step_evidence(saved)
        display_source = (saved["input"] if isinstance(saved.get("input"), dict)
                          and saved["input"].get("evidence") else source)
        question = question_pages.get(question_id)
        if question is None:
            continue
        members_by_id = _saved_evidence_members(data, display_source, by_step=by_step)
        evidence = {item["id"]: item for item in display_source["evidence"]}
        step_lookup = _step_units(display_source)

        def details(member_ids: list[str]) -> list[dict[str, Any]]:
            result = []
            for key in member_ids:
                evidence_id, unit = step_lookup.get(key, (key, {}))
                item = evidence.get(evidence_id)
                if item is None:
                    continue
                members = members_by_id.get(evidence_id, set()) & active_ids
                if not members:
                    continue
                visible = (
                    {field: value for field, value in item.items() if field != "id"}
                    if include_evidence_details else {"text": ""}
                )
                visible["student_ids"] = sorted(members)
                if include_evidence_details and unit.get("step_id") and question_state != "stale":
                    visible["matched_step"] = {
                        "part_id": str(unit.get("part_id") or ""),
                        "step_id": str(unit["step_id"]),
                    }
                result.append(visible)
            return result

        saved_rows = prepared_records.get(question_id, {})
        active_ids = lost_students.get(question_id, set())
        causes = []
        for group in saved["result"].get("groups") or []:
            items = details(group.get("evidence_ids") or [])
            members = {sid for item in items for sid in item["student_ids"]}
            if members:
                cause = {"reason": group["reason"], "count": len(members), "evidence": items}
                if group.get("kind") is not None:
                    cause["kind"] = group["kind"]
                    if include_evidence_details:
                        cause["manifestations"] = [
                            {"description": variant.get("description") or "",
                             "source_question_id": variant.get("source_question_id"),
                             "evidence": visible}
                            for variant in group.get("manifestations") or []
                            if (visible := details(variant.get("evidence_ids") or []))
                        ]
                if not include_evidence_details:
                    member_ids = sorted({sid for entry in items for sid in entry["student_ids"]})
                    cause["evidence"] = [{"text": "", "student_ids": member_ids}] if member_ids else []
                if group.get("category"):
                    cause["category"] = group["category"]
                if group.get("step_id"):
                    cause["step_id"] = group["step_id"]
                if group.get("step_ids"):
                    cause["step_ids"] = group["step_ids"]
                if group.get("pattern_status"):
                    cause["pattern_status"] = group["pattern_status"]
                if group.get("standard_cause_id"):
                    cause["standard_cause_id"] = group["standard_cause_id"]
                if group.get("reserve_cause_id"):
                    cause["reserve_cause_id"] = group["reserve_cause_id"]
                cause["teacher_edited"] = bool(group.get("teacher_edited"))
                causes.append(cause)
        question["causes"] = sorted(causes, key=lambda item: -item["count"])
        category_members: dict[str, set[int]] = {}
        mechanism_members: dict[str, set[int]] = {}
        for student_id, rows in saved_rows.items():
            if student_id not in active_ids:
                continue
            for row in rows:
                category = str(row.get("category") or "")
                if category:
                    category_members.setdefault(category, set()).add(student_id)
                # 跨题讲评沿用当前独立失分的固定机制，空白和原因未明不组成通病。
                if include_mechanism_members and row["dimension"]:
                    mechanism_members.setdefault(row["mechanism"], set()).add(student_id)
        if include_mechanism_members:
            question["mechanism_members"] = {name: sorted(ids) for name, ids in mechanism_members.items()}
        category_order = {name: index for index, name in enumerate(CAUSE_CATEGORIES)}
        question["cause_category_counts"] = [
            {"category": category, "count": len(members)}
            for category, members in sorted(
                category_members.items(),
                key=lambda kv: (-len(kv[1]), category_order.get(kv[0], len(category_order)), kv[0]),
            )
        ]
        question["bank_question_id"] = bank_map.get(parent_question_id(question_id))
        if include_evidence_details:
            question["cause_review"] = {
                "positive": details(saved["result"].get("positive_ids") or []),
                "uncertain": details(saved["result"].get("uncertain_ids") or []),
            }
        question["causes_grouped"] = True
        question["summary_local"] = not has_result or bool(
            saved.get("local_only_partial") or saved["result"].get("local_sparse")
        )
        question["state"] = question_state if has_result else "current"
        question["causes_legacy"] = any(not group.get("kind") for group in saved["result"].get("groups") or [])
        question["causes_by_step"] = by_step
    total = len(sources)
    displayable = counts["current"] + counts["stale"]
    incomplete = sum(bool((stored.get(qid) or {}).get("local_only_partial")) for qid in sources)
    return {"status": ("ready" if displayable == total and not incomplete else
                       "partial" if displayable or failed_ids else "not_generated"),
            "pending_questions": counts["missing"] + incomplete,
            "total_questions": total,
            "question_states": {
                "current": counts["current"],
                "stale": counts["stale"],
                "failed": len(failed_ids),
            },
             "failed_questions": len(failed_ids),
             "failed_question_ids": failed_ids,
             "failed_update_question_ids": failed_update_ids,
            "stale": counts["stale"] > 0,
            "generated_at": max(times, default="") or None,
            "origin": "assistant" if origins == {"assistant"} else "model" if origins else None}


def apply_answer_distribution(
    page: dict[str, Any] | None, data: Any, state: Any, *, choice_overview: bool = False,
    diagnosis_overview: bool = False,
) -> None:
    """选择/填空题失分学生按识别出的作答文字归组；本地统计，不调用模型。

    写法相同才合并；填空题可沿用已存整理结果里的同义写法（answer_aliases）
    再合并一层。失分记录没有识别到作答文字时不写出该字段，页面沿用分数段。
    成绩总览只返回单选题的错误选项及学生编号。
    """
    from backend.error_patterns import (
        CHOICE_TYPES,
        FILL_TYPES,
        extract_canonical_option,
        is_blank_answer,
        normalize_option_answer,
        normalize_wrong_answer,
    )

    if not isinstance(page, dict):
        return
    question_pages = {
        str(item.get("question_id") or ""): item
        for item in page.get("questions") or []
        if isinstance(item, dict)
    }
    stored = ((state or {}).get("cause_analysis") or {}).get("questions") or {}
    question_types = CHOICE_TYPES if choice_overview else CHOICE_TYPES | FILL_TYPES
    question_ids = {info.question_id for info in data.questions
                    if info.question_type in question_types and info.question_id in question_pages}
    rubric_questions = {}
    if choice_overview:
        from backend.scan_grading.objective_batch_recognition_service import _choice_option_labels

        rubric_questions = {item.get("question_id"): item for item in (data.rubric.get("questions") or [])
                            if isinstance(item, dict)}
    records: dict[str, list[tuple[int, Any]]] = {}
    for student in data.students:
        for record in student.records:
            if record.question_id in question_ids and isinstance(record.score, (int, float)):
                records.setdefault(record.question_id, []).append(
                    (int(student.student_id), record))
    for info in data.questions:
        qtype = str(info.question_type or "")
        if info.question_id not in question_ids:
            continue
        question = question_pages[info.question_id]
        entries = records.get(info.question_id) or []
        if not entries:
            continue
        canonical = (
            (normalize_option_answer(info.canonical_answer)
             or extract_canonical_option(info.canonical_answer))
            if qtype in CHOICE_TYPES
            else normalize_wrong_answer(info.canonical_answer)
        )
        keyed: list[tuple[int, str, str]] = []
        for student_id, record in entries:
            if not record.lost:
                continue
            raw = str(record.student_answer or "").strip()
            if blank(record):
                keyed.append((student_id, "", ""))
                continue
            if is_blank_answer(raw):
                raw = "未能识别"
            option = normalize_option_answer(raw) if qtype in CHOICE_TYPES else ""
            key = option or ("" if choice_overview else normalize_wrong_answer(raw))
            keyed.append((student_id, key, raw))
        if not keyed:
            continue
        if choice_overview:
            if len(canonical) != 1:
                continue
            members_by_option: dict[str, set[int]] = {}
            for student_id, option, _raw in keyed:
                if len(option) == 1 and option != canonical:
                    members_by_option.setdefault(option, set()).add(student_id)
            labels = _choice_option_labels(rubric_questions.get(info.question_id, {}))
            if not labels:
                labels = sorted(set("ABCD").union(canonical, members_by_option))
            if canonical in labels and any(option in members_by_option for option in labels):
                question["wrong_choice_options"] = [
                    {"option": option, "student_ids": sorted(members_by_option.get(option) or ())}
                    for option in labels if option != canonical
                ]
            continue
        # 填空题沿用已存整理结果的同义写法归并；有重叠的组并成一组。
        merged_of: dict[str, str] = {}
        if qtype in FILL_TYPES:
            saved = stored.get(info.question_id) or {}
            result = saved.get("result") if isinstance(saved, dict) else None
            present = {key for _sid, key, _raw in keyed if key}
            sets: list[set[str]] = []
            for entry in (result or {}).get("answer_aliases") or []:
                if not isinstance(entry, list):
                    continue
                keys = {str(key) for key in entry if str(key) in present}
                if len(keys) >= 2:
                    sets.append(keys)
            for group in _merge_overlapping(sets):
                representative = sorted(group)[0]
                for key in group:
                    merged_of[key] = representative
        grouped: dict[str, dict[str, Any]] = {}
        for student_id, key, raw in keyed:
            group_key = merged_of.get(key, key) if key else ""
            bucket = grouped.setdefault(group_key, {"students": [], "raws": [], "keys": set()})
            bucket["students"].append(student_id)
            bucket["raws"].append(raw)
            bucket["keys"].add(key)
        groups = []
        for group_key, bucket in grouped.items():
            counts: dict[str, int] = {}
            for raw in bucket["raws"]:
                counts[raw] = counts.get(raw, 0) + 1
            answer = (
                min(counts, key=lambda text: (-counts[text], len(text), text))
                if counts else ""
            )
            group = {
                "answer": "" if group_key == "" else answer,
                "blank": group_key == "",
                "student_ids": sorted(set(bucket["students"])),
                "merged_by_ai": len(bucket["keys"]) >= 2,
                "reference_hint": (question.get("answer_hints") or {}).get(group_key),
                "matches_answer": bool(
                    group_key and canonical and canonical in bucket["keys"]),
            }
            if len(counts) > 1:
                group["variants"] = sorted(
                    ({"answer": text, "count": count}
                     for text, count in counts.items()),
                    key=lambda item: (-item["count"], item["answer"]),
                )
            groups.append(group)
        groups.sort(key=lambda item: (
            item["blank"], -len(item["student_ids"]), item["answer"]))
        if diagnosis_overview:
            # 整卷表沿用单题归组，只返回首个非空错答及人数，不附带逐生名单、批语或变体。
            lead = next((
                group for group in groups
                if not group["blank"] and not group["matches_answer"]
                and group["answer"] not in ("", "未能识别")
            ), None)
            question["answer_overview"] = {
                "answer": lead["answer"] if lead else "",
                "count": len(lead["student_ids"]) if lead else 0,
                "blank": sum(len(group["student_ids"]) for group in groups if group["blank"]),
            }
            continue
        question["answer_distribution"] = {
            "correct": sum(1 for _sid, record in entries if not record.lost),
            "total": len(entries),
            "groups": groups,
        }


def _cause_attempt_failed(saved: dict[str, Any]) -> bool:
    return bool(saved.get("last_generation_failed", saved.get("failed")))


def cause_question_needs_attempt(
    saved: dict[str, Any], *, retry_failed: bool, regenerate_existing: bool,
) -> bool:
    """预估和执行共用。已有正文须由教师明确选择更新。"""
    if saved.get("local_only_partial"):
        return retry_failed or regenerate_existing
    if isinstance(saved.get("result"), dict):
        return regenerate_existing
    return retry_failed or not _cause_attempt_failed(saved)


def summary_sources(data):
    if data.session_kind == "zhixue_import":
        return []
    eligible = {q.question_id for q in data.questions if not objective(q.question_type)}
    return [source for source in build_cause_inputs(data, question_ids=eligible)
            if any(name != BLANK for _, _, _, name in units(source))]


def save_summary(store, session_id, source, result, *, failed=False, history=None):
    """按题合并后一次原子写入。失败保留上一份成功结果和全部旧资料。"""
    with _save_lock:
        state = store.load(session_id) or {}
        analysis = state.get("cause_analysis") or {}
        questions = dict(analysis.get("questions") or {})
        qid = source["question_id"]
        previous = questions.get(qid) or {}
        entry = {
            "input": {**source, "by_step": True}, "result": result,
            "generated_at": _now_iso(), "origin": "local" if failed or result.get("local_sparse") else "model",
            "failed": failed, "local_only_partial": failed, "needs_update": False,
        }
        if failed and previous.get("result") and not previous.get("local_only_partial"):
            entry = {**previous, "last_generation_failed": True}
        questions[qid] = entry
        fields = {"cause_analysis": {**analysis, "questions": questions}}
        if history is not None:
            # 只存首份旧讲评用于回退。已有历史映射不递归嵌套。
            prior = (state.get("mechanism_history") or {}).get(qid) or {}
            history["previous_summary"] = prior.get("previous_summary", previous)
            fields["mechanism_history"] = {**(state.get("mechanism_history") or {}), qid: history}
        store.save(session_id, **fields)


def run_cause_analysis(
    context: Any, *, db: Any, data_root: Path | None, store: Any,
    llm_client_factory: Callable[[], Any] | None, retry_failed: bool = True,
    regenerate_existing: bool = False, progress_band=(0.0, 1.0), progress_stage="class_analysis",
) -> dict:
    """每道有证据的解答小问最多请求一次。工作线程只读，主线程按题保存。"""
    session_id = int(context.payload["session_id"])
    state = store.load(session_id) or {}
    if state.get("read_error"):
        raise ValueError(state["read_error"])
    saved = (state.get("cause_analysis") or {}).get("questions") or {}
    data = assemble_cause_data(db, session_id, data_root=data_root, include_markup=False)
    pending = [source for source in summary_sources(data) if cause_question_needs_attempt(
        saved.get(source["question_id"]) or {}, retry_failed=retry_failed, regenerate_existing=regenerate_existing)]
    done, failed = [], []
    if pending:
        try:
            client = llm_client_factory() if llm_client_factory else None
        except Exception:
            context.raise_if_cancelled()
            client = None
        config = getattr(getattr(client, "config_gateway", None), "execution_snapshot", None)
        limit = max(1, int(getattr(config, "max_in_flight", 1)))

        def summarize(source):
            context.raise_if_cancelled()
            if client is None:
                raise ValueError("单题讲评模型不可用")
            return summary_result(source, request_summary(client, summary_prompt(source, data)))

        with ThreadPoolExecutor(max_workers=min(limit, len(pending)), thread_name_prefix="question-summary") as pool:
            jobs = {pool.submit(summarize, source): source for source in pending}
            for count, job in enumerate(as_completed(jobs), 1):
                context.raise_if_cancelled()
                source = jobs[job]
                qid = source["question_id"]
                try:
                    result = job.result()
                except Exception:
                    context.raise_if_cancelled()
                    failed.append(qid)
                    result = summary_result(source)
                try:
                    save_summary(store, session_id, source, result, failed=qid in failed)
                    if qid not in failed:
                        done.append(qid)
                except (OSError, ValueError):
                    if qid not in failed:
                        failed.append(qid)
                lo, hi = progress_band
                context.report(lo + (hi - lo) * count / len(pending), progress_stage,
                               f"单题讲评 {count}/{len(pending)}")
    return {"session_id": session_id, "kind": "causes", "failed_questions": len(failed),
            "saved_question_ids": sorted(done), "failed_question_ids": sorted(failed),
            "status": "partial" if failed else "ready"}


def _saved_uses_step_evidence(saved: dict[str, Any]) -> bool:
    source = saved.get("input") if isinstance(saved.get("input"), dict) else {}
    if isinstance(source.get("by_step"), bool):
        return source["by_step"]
    return any(isinstance(item, dict) and item.get("failed_steps")
               for item in source.get("evidence") or [])


def _saved_evidence_members(
    data: Any, source: dict[str, Any], *, by_step: bool | None = None,
) -> dict[str, set[int]]:
    """读保存的成员编号；早期输入仅按当时证据形状补对应，不校验新旧。"""
    allowed = {student.student_id for student in data.students}
    explicit = source.get("evidence_students")
    if isinstance(explicit, dict):
        return {str(key): {value for value in values if isinstance(value, int) and value in allowed}
                for key, values in explicit.items() if isinstance(values, (list, tuple, set))}
    evidence = [item for item in source.get("evidence") or [] if isinstance(item, dict)]
    if by_step is None:
        by_step = source.get("by_step") if isinstance(source.get("by_step"), bool) else any(item.get("failed_steps") for item in evidence)
    out: dict[str, set[int]] = {str(item.get("id") or ""): set() for item in evidence}
    prepared = []
    for item in evidence:
        saved = {key: value for key, value in item.items() if key not in ("id", "student_ids")}
        if not by_step:
            saved.pop("failed_steps", None)
        structured = any(key in saved for key in ("student_answer", "evidence_steps", "previous_answers"))
        prepared.append((str(item.get("id") or ""), _evidence_key(saved) if structured else None, saved.get("text")))
    uses_structured_evidence = any(key is not None for _, key, _ in prepared)
    has_answer_state = any("answer_state" in item for item in evidence)
    question_id = str(source.get("question_id") or "")
    for student in data.students:
        for record in student.records:
            if record.question_id != question_id or not record.lost:
                continue
            current = _cause_evidence(student, record, data, by_step=by_step)
            if not has_answer_state:
                current.pop("answer_state", None)
            current_key = _evidence_key(current) if uses_structured_evidence else None
            for evidence_id, saved_key, saved_text in prepared:
                matches = saved_key == current_key if saved_key is not None else saved_text == current["text"]
                if matches:
                    out[evidence_id].add(student.student_id)
    return out


def _index_saved_error_records(state: Any, data: Any, sources: list[dict[str, Any]] | None = None,
                               *, question_ids: set[str] | None = None) -> dict:
    # 旧讲评保留原文。个人、学情、跨题统计只读取固定机制。
    historical = {}
    for qid, saved in ((state or {}).get("mechanism_history") or {}).items():
        for row in saved.get("records") or []:
            historical.setdefault(qid, {}).setdefault(row["student_id"], []).append(row)
    return mechanism_index(data, history=historical, question_ids=question_ids)


def student_error_map(
    state: Any, student: Any, sources: list[dict[str, Any]] | None, data: Any,
    *, _prepared: dict | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """按学生与题目编号读取已存错因；改动提醒不排除旧归类。"""
    index = _index_saved_error_records(state, data, sources) if _prepared is None else _prepared
    out: dict[str, list[dict[str, Any]]] = {}
    for record in student.records:
        if not record.lost:
            continue
        rows = index.get(record.question_id, {}).get(student.student_id, [])
        if rows:
            out[record.question_id] = [
                {**row, "score": record.score, "max_score": record.max_score,
                 "lost_points": record.lost_points}
                for row in rows
            ]
    return out


def collect_student_error_index(store: Any, session_ids: Iterable[int], *, db: Any,
                                data_root: Path | None = None) -> dict[int, dict[str, dict[str, set[int]]]]:
    """跨场次历史错因索引：{student_id: {"categories": {大类: {场次id}}, "patterns": {错法名: {场次id}}}}。

    历史场次同样直接读取已保存归类，按当前选择的学生和失分范围统计。
    """
    index: dict[int, dict[str, dict[str, set[int]]]] = {}
    for sid in session_ids:
        students = session_error_records(db, sid, store.state_dir.parent, data_root=data_root)
        for questions in students.values():
            for row in (row for rows in questions.values() for row in rows):
                student_id = row.get("student_id")
                if not isinstance(student_id, int):
                    continue
                entry = index.setdefault(student_id, {"categories": {}, "patterns": {}})
                category = row.get("category")
                if category:
                    entry["categories"].setdefault(str(category), set()).add(int(sid))
                pattern = row.get("pattern")
                if pattern:
                    entry["patterns"].setdefault(str(pattern), set()).add(int(sid))
    return index


def _map_session_error_records(
    db: Any, state: dict, data: Any, *, sources: list[dict[str, Any]] | None,
    question_ids: set[str] | None, include_skills: bool,
) -> dict[int, dict[str, list[dict[str, Any]]]]:
    prepared = _index_saved_error_records(state, data, sources, question_ids=question_ids)
    out: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for student in data.students:
        mapped = student_error_map(state, student, sources, data, _prepared=prepared)
        if mapped:
            out[int(student.student_id)] = mapped
    if include_skills:
        _enrich_error_record_skills(data, out, db)
    return out


def diagnosis_session_error_records(
    db: Any, session_id: int, reports_dir: Path, *, data_root: Path,
) -> dict[int, dict[str, list[dict[str, Any]]]]:
    return session_error_records(db, session_id, reports_dir, data_root=data_root)


def session_error_records(
    db: Any, session_id: int, reports_dir: Path,
    *, data_root: Path | None = None, student_ids: set[int] | None = None,
    include_skills: bool = True, pattern_names: set[str] | None = None,
) -> dict[int, dict[str, list[dict[str, Any]]]]:
    """按当前最终分和批改文字计算。不依赖讲评任务或报告是否已生成。"""
    from dataclasses import replace
    from backend.session_analysis import assemble_session_analysis

    state = ClassAnalysisStateStore(Path(reports_dir)).load(int(session_id)) or {}
    data = assemble_session_analysis(db, int(session_id), data_root=data_root, page_only=True,
                                     include_answer_evidence=True)
    if student_ids is not None:
        data = replace(data, students=[student for student in data.students if student.student_id in student_ids])
    result = _map_session_error_records(db, state, data, sources=None, question_ids=None, include_skills=include_skills)
    if pattern_names is None:
        return result
    return {sid: {qid: matches for qid, rows in questions.items()
                  if (matches := [row for row in rows if row["pattern"] in pattern_names])}
            for sid, questions in result.items()}


def _enrich_error_record_skills(data: Any, out: dict[int, dict[str, list[dict[str, Any]]]], db: Any) -> None:
    """给物化记录补充技能链接；任何失败只跳过补充，绝不丢记录。"""
    try:
        from backend.session_analysis import parent_question_id, question_bank_db_path
        from question_bank.solution_evidence.knowledge_links import load_point_links
        from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps

        bank_path = question_bank_db_path(Path(db.db_path))
        rubric = getattr(data, "rubric", None)
        if bank_path is None or not isinstance(rubric, dict):
            return
        rubric_questions = {
            str(question.get("question_id") or ""): question
            for question in rubric.get("questions") or []
            if isinstance(question, dict)
        }
        version_by_qid = {
            source_qid: next(
                (str(question.get("source_evidence_version_id") or "")
                 for qid, question in rubric_questions.items()
                 if parent_question_id(qid) == parent_question_id(source_qid)
                 and question.get("source_evidence_version_id")),
                "",
            )
            for source_qid in {
                str(row.get("question_id") or "")
                for by_question in out.values() for rows in by_question.values() for row in rows
            }
        }
        versions = {version for version in version_by_qid.values() if version} | {
            str(row.get("evidence_version_id") or "")
            for by_question in out.values() for rows in by_question.values() for row in rows
            if row.get("evidence_version_id")
        }
        if not versions:
            return
        grouped = load_point_links(bank_path, sorted(versions), None)
        question_point_ids = {
            qid: list(dict.fromkeys(
                str(point)
                for step in rubric_scoring_unit_steps(rubric, qid)
                for point in step.get("evidence_point_ids") or []
            ))
            for qid in version_by_qid
        }

        def direct_keys(version_id: str, point_ids: Iterable[str]) -> list[str]:
            return sorted({
                str(link.stable_key)
                for point_id in point_ids
                for link in grouped.get(version_id, {}).get(str(point_id), ())
                if link.role == "direct" and link.resolution_status == "resolved"
                and str(link.stable_key or "").startswith("sk_")
            })

        rows = [
            row
            for by_question in out.values() for entries in by_question.values() for row in entries
        ]
        enriched: list[tuple[dict[str, Any], list[str], str | None]] = []
        for row in rows:
            if row.get("evidence_version_id") and row.get("evidence_point_ids"):
                enriched.append((
                    row,
                    direct_keys(str(row["evidence_version_id"]), row["evidence_point_ids"]),
                    "step",
                ))
                continue
            keys = direct_keys(
                version_by_qid.get(str(row.get("question_id") or ""), ""),
                question_point_ids.get(str(row.get("question_id") or ""), []),
            )
            enriched.append((row, keys if len(keys) == 1 else [], "question" if len(keys) == 1 else None))
        for row, keys, basis in enriched:
            row["skill_keys"] = keys
            row["skill_basis"] = basis
    except Exception:
        LOGGER.warning("enrich error record skills failed", exc_info=True)


def question_category_counts(
    records_by_student: dict[int, dict[str, list[dict[str, Any]]]],
    student_ids: Iterable[int] | None = None,
) -> dict[str, list[tuple[str, int]]]:
    """{question_id: [(大类, 学生数)]}：每大类按去重学生数统计，降序。"""
    from backend.error_causes import CAUSE_CATEGORIES

    allowed = {int(sid) for sid in student_ids} if student_ids is not None else None
    per_question: dict[str, dict[str, set[int]]] = {}
    for sid, by_question in (records_by_student or {}).items():
        try:
            student_id = int(sid)
        except (TypeError, ValueError):
            continue
        if allowed is not None and student_id not in allowed:
            continue
        for qid, rows in (by_question or {}).items():
            buckets = per_question.setdefault(str(qid), {})
            for row in rows or []:
                category = str(row.get("category") or "").strip()
                if category:
                    buckets.setdefault(category, set()).add(student_id)
    order = {name: index for index, name in enumerate(CAUSE_CATEGORIES)}
    return {
        qid: sorted(
            ((category, len(members)) for category, members in buckets.items()),
            key=lambda item: (-item[1], order.get(item[0], len(order)), item[0]),
        )
        for qid, buckets in per_question.items()
    }


def class_question_preview(
    db: GradingRepositoryAccess, session_id: int, question_id: str, *, source_service: Any,
    current_part_only: bool = False,
) -> dict[str, Any]:
    """按需读取考试绑定的原题，复用配置页图文投影及图片读取入口。"""
    from backend.config_workspace.sources import _project_config_rich_blocks
    from question_bank.services.stem_printing import clean_stem_text
    from backend.question_id_contract import canonical_part_id, question_id_coordinates
    from backend.review.question_preview import (
        printed_part_number,
        review_display_text,
        select_review_question_blocks,
    )
    from backend.session_analysis import (
        infer_data_root,
        load_rubric,
        parent_question_id,
    )

    repositories = as_grading_repositories(db)
    session = repositories.sessions.get_grading_session(session_id) or {}
    root = infer_data_root(repositories.db_path)
    parent = parent_question_id(question_id)
    coordinates = question_id_coordinates(question_id) if current_part_only else None
    part_index = coordinates[1] if coordinates else None
    bound_source = str(session.get("source_paper_sha256") or "").strip()
    original = None
    if bound_source:
        try:
            original = source_service.load_active_question_public(
                session_id=session_id, question_id=parent, expected_sha256=bound_source,
            )
        except (OSError, ValueError, RuntimeError):
            pass
    if original is not None and part_index is None:
        content = original["rich_content"]
        return {
            "question_id": question_id,
            "parent_question_id": parent,
            "text": original["question_preview"],
            "rich_content": {**content, "answer_blocks": [], "answer_block_count": 0,
                             "available": bool(content["question_blocks"])},
            "notice": "",
        }

    rubric = load_rubric(session, root)
    question = next((item for item in rubric.get("questions", []) if isinstance(item, dict)
                     and parent_question_id(str(item.get("question_id") or "")) == parent), {})
    text = next((str(question[key]).strip() for key in ("question_html", "question_text", "text", "stem")
                 if question.get(key)), "")
    full_text = bool(text)
    text = text or str(question.get("stem_summary") or "")
    options = question.get("options")
    if isinstance(options, dict):
        text += "\n" + "\n".join(f"{label}. {value}" for label, value in options.items())
    elif isinstance(options, list):
        text += "\n" + "\n".join(str(value) for value in options)
    text = clean_stem_text(review_display_text(text))
    blocks = _project_config_rich_blocks(text, calculation_stem=True)
    notice = ("原文件预览不可用，显示考试配置中的题目文字。" if full_text else
              "未找到可预览的完整原题，以下仅为已保存的题干摘要。")
    if part_index is not None:
        part_id = canonical_part_id(parent, part_index)
        parts = [item for item in question.get("parts", []) if isinstance(item, dict)]
        part = next((item for item in parts if item.get("part_id") == part_id), {})
        part_number = printed_part_number(str(part.get("part_label") or part.get("label") or ""), part_index)
        source_blocks = original["rich_content"]["question_blocks"] if original else []
        selected = select_review_question_blocks(source_blocks, part_number, part_count=len(parts)) if part_number else []
        if selected:
            notice = ""
        elif part_number:
            selected = select_review_question_blocks(blocks, part_number, part_count=len(parts))
        if selected:
            text = "\n".join(block["text"] for block in selected)
            blocks = selected
        else:
            fields = ("question_html", "question_text", "text", "stem", "stem_summary")
            part_text = next((review_display_text(str(part[field])) for field in fields if part.get(field)), "")
            part_text = clean_stem_text(part_text)
            text = part_text if part_text != text else ""
            blocks = _project_config_rich_blocks(text)
            notice = ("显示考试配置中保存的小问内容。" if blocks else
                      "现有资料无法单独显示这小问的原题。")
    return {
        "question_id": question_id,
        "parent_question_id": parent,
        "text": text,
        "rich_content": {"available": bool(blocks), "question_block_count": len(blocks),
                         "answer_block_count": 0, "question_blocks": blocks, "answer_blocks": []},
        "notice": notice,
    }

# 状态文件 status 取值：ready / failed / not_configured；None 表示从未生成。
_STATE_STATUSES = frozenset({"ready", "failed", "not_configured"})

_save_lock = threading.RLock()  # 审核一批历史分组时，持锁核对后仍通过 store.save 原子替换。


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class ClassAnalysisStateStore:
    """每场次一个状态文件；旧格式原地读取，损坏时提示并保留原文件。"""

    def __init__(self, reports_dir: Path) -> None:
        self.state_dir = Path(reports_dir) / CLASS_ANALYSIS_STATE_DIRNAME

    def _path(self, session_id: int) -> Path:
        return self.state_dir / f"{int(session_id)}.json"

    @staticmethod
    def _default() -> dict[str, Any]:
        return {
            "auto_generate": True,
            "status": None,
            "generated_at": None,
            "small_sample": False,
            "cause_analysis": None,
            "error_records": {},
            "option_analysis": {},
            "answer_patterns": {},
        }

    def load(self, session_id: int) -> dict[str, Any] | None:
        try:
            payload = json.loads(self._path(session_id).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {**self._default(), "read_error": "保存的错因和报告文件无法读取，原文件已保留。"}
        if not isinstance(payload, dict):
            return {**self._default(), "read_error": "保存的错因和报告内容无法读取，原文件已保留。"}
        state = self._default()
        state.update({key: value for key, value in payload.items() if key not in {"version", "results_version"}})
        if state["status"] not in _STATE_STATUSES:
            state["status"] = None
        state["auto_generate"] = bool(state["auto_generate"])
        return state

    def save(self, session_id: int, **fields: Any) -> dict[str, Any]:
        """合并写入（保留未提及字段，如 auto_generate 开关），原子替换。"""
        with _save_lock:
            state = self.load(session_id) or self._default()
            if state.get("read_error"):
                raise ValueError(state["read_error"])
            state.update(fields)
            self.state_dir.mkdir(parents=True, exist_ok=True)
            target = self._path(session_id)
            temp = target.with_name(f".{target.stem}.tmp")
            from backend.files.storage_ledger import track_storage_paths
            from integration.data_generation import notify_source_file_write

            with track_storage_paths(self.state_dir.parent.parent, target, temp):
                try:
                    temp.write_text(
                        json.dumps(state, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    os.replace(temp, target)
                except OSError:
                    temp.unlink(missing_ok=True)
                    raise
                notify_source_file_write(self.state_dir)
            return state

    def set_auto_generate(self, session_id: int, enabled: bool) -> dict[str, Any]:
        return self.save(session_id, auto_generate=bool(enabled))


def submit_class_analysis_generate(
    *,
    manager: JobManager,
    session_id: int,
    mode: str = "manual",
    regenerate_existing: bool = False,
) -> JobRecord:
    """提交「AI 整理」管线 job；已有 queued/running 同类 job 时直接复用返回。"""
    payload = {
        "session_id": int(session_id),
        "kind": "pipeline",
        "mode": "auto" if mode == "auto" else "manual",
        "regenerate_existing": bool(regenerate_existing) and mode != "auto",
    }
    try:
        return manager.submit_unique_active(CLASS_ANALYSIS_JOB_TYPE, payload)
    except ActiveJobExistsError:
        jobs, _total = manager.list(
            session_id=int(session_id),
            job_types=(CLASS_ANALYSIS_JOB_TYPE,),
            statuses=("queued", "running"),
            limit=1,
        )
        if jobs:
            return jobs[0]
        raise


def run_class_analysis_generate(
    context: JobContext,
    *,
    db_path: Path,
    reports_dir: Path,
    data_root: Path | None,
    llm_client_factory: Callable[[], Any] | None,
    exporter_factory: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """错因整理与个人报告的统一整理任务。"""
    if context.payload.get("session_id") is None:
        raise ValueError("session_id is required")
    if str(context.payload.get("kind") or "") != "pipeline":
        raise ValueError(
            f"unsupported class_analysis_generate kind: {context.payload.get('kind')!r}"
        )
    # 延迟导入：backend.report_pipeline 反向引用本模块的整理与状态函数。
    from backend.report_pipeline import run_report_pipeline

    return run_report_pipeline(
        context,
        db_path=Path(db_path),
        reports_dir=Path(reports_dir),
        data_root=data_root,
        llm_client_factory=llm_client_factory,
        exporter_factory=exporter_factory,
    )
