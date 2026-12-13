"""教学错因、具体错因与真实表现。按小问保留归类，按班级和同册考试统计。"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.teaching_causes import (
    CAUSE_THEME_PROMPT as CAUSE_THEME_PROMPT,
    MAX_PROMPT, assignment, batches, observations, pending, request, resolve,
)
from backend.cause_equivalence import attach_terms, detail_for

LOGGER = logging.getLogger(__name__)

_THEME_KINDS = frozenset({"error", "process"})
_CATEGORY_ORDER = [
    "概念理解", "计算与化简", "审题与条件", "方法与思路", "过程与依据", "书写与规范",
]
_MAX_THEME_LEN = 20


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _natural_key(value: Any) -> list[Any]:
    return [int(part) if part.isdigit() else part
            for part in re.split(r"(\d+)", str(value))]


def _themes_state(state: dict[str, Any] | None) -> dict[str, Any]:
    payload = ((state or {}).get("cause_themes") or {})
    patterns = payload.get("patterns")
    return {
        "patterns": dict(patterns) if isinstance(patterns, dict) else {},
        "groups": dict(payload.get("groups") or {}),
        "classified_at": payload.get("classified_at"),
    }


def _theme_reason(group: dict[str, Any]) -> str:
    return str(group.get("reason") or "").strip() if str(group.get("kind") or "") in _THEME_KINDS else ""


def _allowed_reasons(state: dict[str, Any] | None) -> set[str]:
    """cause_analysis 已存结果里 error/process 组的错法名集合。"""
    out: set[str] = set()
    questions = (((state or {}).get("cause_analysis") or {}).get("questions") or {})
    for saved in questions.values():
        result = (saved or {}).get("result") or {}
        for group in result.get("groups") or []:
            if isinstance(group, dict) and (reason := _theme_reason(group)):
                out.add(reason)
    return out


def session_patterns(state: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """本场已整理的错法：reason → {category, students(set), questions(set), example}。

    来源为 error_records 物化行（只含 error/process 两类错法，按保存组口径过滤）。
    """
    allowed = _allowed_reasons(state)
    out: dict[str, dict[str, Any]] = {}
    envelopes = ((state or {}).get("error_records") or {})
    for question_id, envelope in envelopes.items():
        rows = envelope.get("records") if isinstance(envelope, dict) else None
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            kind = str(row.get("kind") or "")
            if kind and kind not in _THEME_KINDS:
                continue
            reason = str(row.get("pattern") or row.get("reason") or "").strip()
            if not reason or (allowed and reason not in allowed):
                continue
            entry = out.setdefault(reason, {
                "category": "",
                "_cat_votes": {},
                "students": set(),
                "questions": set(),
                "example": "",
            })
            category = str(row.get("category") or "").strip()
            if category:
                votes = entry["_cat_votes"]
                votes[category] = votes.get(category, 0) + 1
            sid = row.get("student_id")
            if isinstance(sid, int):
                entry["students"].add(sid)
            entry["questions"].add(str(row.get("question_id") or question_id))
            if not entry["example"]:
                text = str(row.get("description") or row.get("manifestation") or reason)
                entry["example"] = text.strip()[:40]
    for entry in out.values():
        votes = entry.pop("_cat_votes")
        if votes:
            entry["category"] = max(votes.items(), key=lambda kv: kv[1])[0]
    return out


def _session_field(row: Any, name: str) -> Any:
    return row.get(name) if isinstance(row, dict) else getattr(row, name, None)


def _sessions_table(repositories: Any) -> list[dict[str, Any]]:
    """开考期/名称/册次与删除标记；走仓储列表，不直连数据库文件。"""
    rows = repositories.sessions.list_grading_sessions()
    return [{
        "id": int(_session_field(r, "id")),
        "session_name": str(_session_field(r, "session_name") or ""),
        "created_at": str(_session_field(r, "created_at") or ""),
        "curriculum_volume_id": str(_session_field(r, "curriculum_volume_id") or ""),
        "is_deleted": bool(_session_field(r, "is_deleted") or False),
    } for r in rows]


def semester_sessions(repositories: Any, session_id: int) -> list[dict[str, Any]]:
    """同一教材册、未删除的其他场次。"""
    rows = _sessions_table(repositories)
    current = next((r for r in rows if int(r["id"]) == int(session_id)), None)
    if current is None:
        return []
    volume = str(current.get("curriculum_volume_id") or "").strip()
    if not volume:
        return []
    return [r for r in rows
            if int(r["id"]) != int(session_id)
            and not r["is_deleted"]
            and str(r.get("curriculum_volume_id") or "").strip() == volume]


def earlier_sessions(repositories: Any, session_id: int) -> list[dict[str, Any]]:
    """同册内创建时间早于本场次的其他场次，按 (created_at, id) 升序。"""
    rows = _sessions_table(repositories)
    current = next((r for r in rows if int(r["id"]) == int(session_id)), None)
    if current is None:
        return []
    key = (str(current.get("created_at") or ""), int(current["id"]))
    return sorted(
        (r for r in semester_sessions(repositories, session_id)
         if (str(r.get("created_at") or ""), int(r["id"])) < key),
        key=lambda r: (str(r.get("created_at") or ""), int(r["id"])))


def _snapshot(store, sid):
    from question_bank.solution_evidence.evidence_snapshot import load_snapshot

    folder = getattr(store, "state_dir", None)
    if folder:
        try:
            return (load_snapshot(folder.parent.parent / "config" / "uploaded", sid) or {}).get("questions")
        except (ValueError, OSError, TypeError):
            LOGGER.warning("teaching skill snapshot unavailable for session %s", sid)
    return {}


def _types(repositories, sid):
    from backend.error_patterns import session_primary_types
    from backend.session_analysis import question_bank_db_path

    path = getattr(repositories, "db_path", None)
    return session_primary_types(question_bank_db_path(path), sid) if path else {}


def _standard_terms(repositories):
    from backend.cause_catalog import load_catalog
    from backend.session_analysis import question_bank_db_path

    path = getattr(repositories, "db_path", None)
    return load_catalog(question_bank_db_path(path)) if path else {}


def _reference_library(store, repositories, session_id, current=()):
    standards = _standard_terms(repositories)
    attach_terms(current, standards)
    # 只读取已有分组，不改历史场次。跨册复用数学操作；学生历史统计仍限定同册。
    library = []
    for row in reversed(sorted(_sessions_table(repositories), key=lambda x: x["created_at"])):
        sid = row["id"]
        if sid == session_id or row["is_deleted"]:
            continue
        state = store.load(sid) or {}
        if not state.get("error_records") or state.get("read_error"):
            continue
        try:
            items = observations(state, _snapshot(store, sid), _types(repositories, sid))
            attach_terms(items.values(), standards)
            library.extend((item, assignment(state, item)) for item in items.values())
        except (TypeError, ValueError, AttributeError):
            LOGGER.warning("teaching references unavailable for session %s", sid)
    return library


def teaching_mapping(state):
    """新映射按小问、大类和原错因取值。旧场次与教师修改仍按原接口读取。"""
    mapping = _themes_state(state)["patterns"]
    if (state.get("cause_themes") or {}).get("groups"):
        for item in observations(state).values():
            mapping[(item.qid, item.category, item.reason)] = assignment(state, item)
    return mapping


def _commit_batch(store, session_id, batch, updates):
    from backend.class_analysis import _save_lock

    with _save_lock:
        current = store.load(session_id) or {}
        live = observations(current)
        saved = _themes_state(current)
        accepted = {}
        for original in batch:
            key = original.key
            item = live.get(key)
            if (key not in updates or not item or item.digest != original.digest
                    or not pending(current, {key: item})):
                continue
            accepted[key] = updates[key]
        if accepted:
            groups = {key: row for key, row in saved["groups"].items() if key in live}
            saved.update(groups={**groups, **accepted}, classified_at=_now_iso())
            store.save(session_id, cause_themes=saved)
        return accepted


def classify_cause_themes(*, store: Any, repositories: Any, session_id: int,
                          client: Any, check_cancelled=None, manual=True) -> dict[str, Any]:
    """分批增量整理。缺项、冲突、失败保留原错因，下一次只补待整理分组。"""
    state = store.load(session_id) or {}
    items = observations(state, _snapshot(store, session_id), _types(repositories, session_id))
    todo = pending(state, items, upgrade=manual)
    if not todo:
        return {"status": "skipped"}
    excluded = {v.key for v in todo}
    library = [(item, assignment(state, item)) for item in items.values() if item.key not in excluded]
    library.extend(_reference_library(store, repositories, session_id, items.values()))
    completed = calls = failures = 0
    for batch in batches(todo):
        if check_cancelled:
            check_cancelled()
        try:
            prompt, fmt, inputs, selected = request(batch, library)
            calls += 1
            raw = client.json_from_text(prompt, response_format=fmt)
            updates = resolve(raw, inputs, selected)
        except Exception:
            failures += 1
            LOGGER.warning("teaching classification failed for session %s batch %s", session_id, calls)
            continue
        if check_cancelled:
            check_cancelled()
        try:
            accepted = _commit_batch(store, session_id, batch, updates)
        except Exception:
            failures += 1
            LOGGER.warning("teaching result save failed for session %s batch %s", session_id, calls)
            continue
        completed += len(accepted)
        library[0:0] = [(v, accepted[v.key]) for v in batch if v.key in accepted]
    left = len(todo) - completed
    return {"status": "ready" if not left else "partial" if completed else "failed",
            "classified": completed, "pending": left, "call_count": calls, "failed_batches": failures}


def run_teaching_stage(context, store, db, session_id, get_client):
    try:
        context.raise_if_cancelled()
        client = get_client()
        if client is None:
            return {"status": "not_configured"}
        return classify_cause_themes(
            store=store, repositories=db, session_id=session_id, client=client,
            check_cancelled=context.raise_if_cancelled, manual=context.payload.get("mode") != "auto")
    except Exception:
        context.raise_if_cancelled()
        LOGGER.warning("teaching classification unavailable for session %s", session_id)
        return {"status": "failed"}


def _with_missing_cause_members(
    state: dict[str, Any], *, data: Any, repositories: Any, session_id: int,
    regenerate_existing: bool,
) -> dict[str, Any]:
    """只投影可能增加待归类错法的旧正文，用于手动确认的费用预估。"""
    from backend.class_analysis import (
        build_cause_inputs, cause_questions_to_restore_members, cause_rows_from_saved,
    )
    from backend.session_analysis import assemble_session_analysis

    if not (state.get("cause_analysis") or {}).get("questions") or regenerate_existing:
        return state
    eligible = {record.question_id for student in data.students for record in student.records
                if record.lost and not (record.teacher_step_reviewed and not record.failed_steps)}
    eligible.intersection_update(info.question_id for info in data.questions)
    missing = cause_questions_to_restore_members(state, eligible, regenerate_existing=regenerate_existing)
    mapped = _themes_state(state)["patterns"]
    candidates = {qid: saved for qid, saved in missing.items()
                  if any(isinstance(group, dict) and (reason := _theme_reason(group)) and reason not in mapped
                         for group in saved["result"].get("groups") or [])}
    if not candidates:
        return state

    # 已附成员编号的旧输入直接复用；其余只补读相关题目及前问的作答文字。
    needs_evidence = tuple(sorted(
        qid for qid, saved in candidates.items()
        if not isinstance(source := saved.get("input"), dict)
        or not isinstance(source.get("evidence_students"), dict)
    ))
    if needs_evidence:
        data = assemble_session_analysis(repositories, session_id, page_only=True,
                                         include_answer_evidence=True, evidence_question_ids=needs_evidence)
    without_input = {qid for qid, saved in candidates.items() if not isinstance(saved.get("input"), dict)}
    sources = {source["question_id"]: source for source in build_cause_inputs(data, question_ids=without_input)} if without_input else {}
    records = dict(state.get("error_records") or {})
    for qid, saved in sorted(candidates.items()):
        source = saved.get("input") if isinstance(saved.get("input"), dict) else sources.get(qid)
        if source is not None:
            records[qid] = {"records": cause_rows_from_saved(data, source, saved)}
    return {**state, "error_records": records}


def theme_plan(state: dict[str, Any], *, pending_question_ids,
               manual: bool, configured: bool, data: Any, repositories: Any,
               session_id: int, regenerate_existing: bool) -> dict[str, Any]:
    """本次可能保存新错因时预留主题归类，含本地选项或答案匹配。"""
    if configured and manual and not state.get("read_error"):
        state = _with_missing_cause_members(state, data=data, repositories=repositories,
                                            session_id=session_id, regenerate_existing=regenerate_existing)
    types = _types(repositories, session_id)
    unmapped = pending(state, observations(state, primary_types=types), upgrade=manual)
    call_count = 0
    estimated = 0
    if configured and (pending_question_ids or manual):
        if unmapped:
            attach_terms(unmapped, _standard_terms(repositories))
        call_count = sum(1 for _ in batches(v for v in unmapped if v.qid not in pending_question_ids))
        if pending_question_ids:
            # 新分组还没有名称，按已知题型各预留一批，再按题量和旧分组数修正。
            from collections import Counter
            from backend.session_analysis import parent_question_id
            from backend.teaching_causes import BATCH_SIZE

            expected = Counter()
            for qid in pending_question_ids:
                size = len((((state.get("cause_analysis") or {}).get("questions") or {}).get(qid, {})
                            .get("result") or {}).get("groups") or [])
                expected[types.get(parent_question_id(qid), qid)] += size or 8
            call_count += sum((size + BATCH_SIZE - 1) // BATCH_SIZE for size in expected.values())
        estimated = call_count * (MAX_PROMPT + 2000)
    return {
        "pending_patterns": len(unmapped),
        "call_count": call_count,
        "estimated_tokens": estimated,
    }


def set_cause_theme(store: Any, session_id: int, reason: str,
                    theme: str) -> dict[str, Any]:
    """教师把一条错法改到指定主题；reason 必须是本场已整理错法。"""
    from backend.class_analysis import _save_lock

    with _save_lock:
        return _set_teacher_theme(store, session_id, reason, theme)


def _set_teacher_theme(store, session_id, reason, theme):
    from backend.class_analysis import CausePatternEditError

    reason = str(reason or "").strip()
    theme = str(theme or "").strip()
    if not theme or len(theme) > _MAX_THEME_LEN:
        raise CausePatternEditError(
            "cause_theme_invalid", "主题名需为 1–20 个字", status=422)
    state = store.load(session_id) or {}
    patterns = session_patterns(state)
    if reason not in patterns:
        raise CausePatternEditError(
            "cause_theme_reason_unknown",
            "该错法不在本场已整理的错因中", status=422)
    saved = _themes_state(state)
    saved["patterns"][reason] = {
        "theme": theme,
        "category": patterns[reason]["category"],
        "source": "teacher",
        "updated_at": _now_iso(),
    }
    store.save(session_id, cause_themes=saved)
    return {"reason": reason, "theme": theme, "category": patterns[reason]["category"]}


def carry_theme_on_rename(store: Any, session_id: int, *, old_reason: str,
                          new_reason: str, category: str | None = None, qid=None,
                          prior=None) -> None:
    """错法改名时主题映射随行：新名无映射而旧名有时复制，旧条目保留。"""
    state = store.load(session_id) or {}
    saved = _themes_state(state)
    old = saved["patterns"].get(old_reason)
    if (prior and prior.get("digest") and prior.get("category") == category
            and (old or {}).get("source") != "teacher"):
        for item in observations(state).values():
            if (item.qid, item.category, item.reason) == (qid, category, new_reason):
                saved["groups"][item.key] = {**prior, "digest": item.digest}
                for field in ("detail", "detail_kind", "suggested_term_id", "relation", "variants"):
                    saved["groups"][item.key].pop(field, None)
                store.save(session_id, cause_themes=saved)
                return
    if old is None or new_reason in saved["patterns"]:
        return
    saved["patterns"][new_reason] = {
        "theme": str(old.get("theme") or ""),
        "category": str(category or old.get("category") or ""),
        "source": str(old.get("source") or "ai"),
        "updated_at": _now_iso(),
    }
    store.save(session_id, cause_themes=saved)


def _theme_for(saved_patterns: dict[str, Any], reason: str,
               category: str, qid: str | None = None) -> tuple[str, str, str]:
    """同名错法可能来自不同大类，只沿用与本条大类一致的主题。"""
    entry = saved_patterns.get((qid, category, reason), saved_patterns.get(reason))
    if (isinstance(entry, dict) and str(entry.get("theme") or "").strip()
            and (not category or not entry.get("category") or entry["category"] == category)):
        return (str(entry["theme"]).strip(),
                str(entry.get("category") or category or "").strip() or category,
                str(entry.get("source") or "ai"))
    return reason, category, "unmapped"


def build_cause_overview(repositories: Any, session_id: int,
                         reports_dir: Path, class_name: str | None,
                         *, data_root: Path | None = None) -> dict[str, Any]:
    """错因分析页数据：本场主题分层 + 同册旧场反复；只读、不调用模型。"""
    from backend.class_analysis import (
        ClassAnalysisStateStore,
        session_error_records, student_error_map, _index_saved_error_records)
    from backend.cause_curation import ReserveMatches
    from backend.cause_quality import CauseQuality
    from backend.session_analysis import assemble_session_analysis, split_session_analysis_by_class

    store = ClassAnalysisStateStore(Path(reports_dir))
    state = store.load(session_id) or {}
    mapping = teaching_mapping(state)
    current = observations(state)
    allowed = _allowed_reasons(state)

    data = assemble_session_analysis(repositories, int(session_id), data_root=data_root, page_only=True,
                                     include_answer_evidence=any(
        not isinstance(((state.get("error_records") or {}).get(qid) or {}).get("records"), list)
        for qid in ((state.get("cause_analysis") or {}).get("questions") or {})
    ))
    groups = split_session_analysis_by_class(data)
    class_names = list(groups)
    scope_group = groups.get(class_name) if class_name else None
    scope_students = (
        list(data.students) if not class_name
        else list(scope_group.students if scope_group is not None else []))
    scope_ids = {int(s.student_id) for s in scope_students}
    prepared = _index_saved_error_records(state, data)
    quality = CauseQuality()
    reserves = ReserveMatches()
    previous_quality = None

    # 主题/表现/学生三套累计：主题键 (category, theme)。
    acc: dict[tuple[str, str], dict[str, Any]] = {}
    per_student: dict[tuple[int, tuple[str, str]], set[str]] = {}
    for student in scope_students:
        sid = int(student.student_id)
        mapped = student_error_map(
            state, student, None, data, _prepared=prepared)
        assessed = set()
        for qid, rows in mapped.items():
            for row in rows:
                if not isinstance(row, dict):
                    continue
                kind = str(row.get("kind") or "")
                if kind and kind not in _THEME_KINDS:
                    continue
                reason = str(row.get("pattern") or "").strip()
                if not reason or (allowed and reason not in allowed):
                    continue
                quality.add(qid, row)
                if kind in _THEME_KINDS:
                    assessed.add(qid)
                category = str(row.get("category") or "").strip()
                theme, tcat, source = _theme_for(mapping, reason, category, qid)
                example = row.get("manifestation") or row.get("description")
                detail = detail_for(mapping.get((qid, category, reason)) or {}, example) or reason
                key = (tcat, theme)
                bucket = acc.setdefault(key, {
                    "students": set(), "questions": {},
                    "manifestations": {},
                })
                bucket["students"].add(sid)
                bucket["questions"].setdefault(qid, set()).add(sid)
                man = bucket["manifestations"].setdefault(detail, {
                    "students": set(), "questions": {},
                    "originals": set(), "examples": {},
                    "source": source, "category": category})
                man["originals"].add(reason)
                if example:
                    man["examples"].setdefault(qid, {}).setdefault(str(example), set()).add(sid)
                man["students"].add(sid)
                man["questions"].setdefault(qid, set()).add(sid)
                per_student.setdefault((sid, key), set()).add(qid)
        for record in student.records:
            if record.question_id in assessed and record.lost:
                quality.add_summary(record)

    # 同册旧场：同主题出现记录（按各场自己的主题映射归并，未映射按原名）。
    earlier_rows = earlier_sessions(repositories, session_id)
    earlier_hits: dict[tuple[int, tuple[str, str]], dict[int, set[str]]] = {}
    for index, es in enumerate(earlier_rows):
        estate = store.load(int(es["id"])) or {}
        reserves.add_prior(estate)
        earlier_quality = CauseQuality()
        emap = teaching_mapping(estate)
        eallowed = _allowed_reasons(estate)
        try:
            records = session_error_records(
                repositories, int(es["id"]), reports_dir,
                data_root=data_root, student_ids=scope_ids, include_skills=False)
        except Exception:
            records = {}
        for sid, by_question in records.items():
            if sid not in scope_ids:
                continue
            for qid, rows in by_question.items():
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    kind = str(row.get("kind") or "")
                    if kind and kind not in _THEME_KINDS:
                        continue
                    reason = str(row.get("pattern") or "").strip()
                    if not reason or (eallowed and reason not in eallowed):
                        continue
                    earlier_quality.add(qid, row)
                    category = str(row.get("category") or "").strip()
                    theme, tcat, _ = _theme_for(emap, reason, category, qid)
                    hits = earlier_hits.setdefault((sid, (tcat, theme)), {})
                    hits.setdefault(index, set()).add(qid)
        # 旧场按时间升序，取本次所选学生有可比错因的最近一场。
        if earlier_quality.groups:
            previous_quality = {"session_id": int(es["id"]), **earlier_quality.counts()}

    # 旧场独有、本场未见的学生：同主题只在旧场出现。
    earlier_only: dict[tuple[str, str], set[int]] = {}
    for (sid, key), _hits in earlier_hits.items():
        if sid not in (acc.get(key) or {}).get("students", set()):
            earlier_only.setdefault(key, set()).add(sid)

    student_meta = {int(s.student_id): s for s in scope_students}
    categories_out: list[dict[str, Any]] = []
    highlights: dict[str, Any] = {}
    all_theme_rows: list[dict[str, Any]] = []
    for category in _CATEGORY_ORDER:
        rows = []
        for (tcat, theme), bucket in sorted(acc.items(),
                                            key=lambda kv: -len(kv[1]["students"])):
            if tcat != category:
                continue
            key = f"{tcat}|{theme}"
            students = []
            for sid in sorted(bucket["students"]):
                s = student_meta.get(sid)
                if s is None:
                    continue
                hits = earlier_hits.get((sid, (tcat, theme))) or {}
                students.append({
                    "student_id": sid,
                    "student_name": str(s.student_name),
                    "class_name": str(s.class_name or ""),
                    "question_ids": sorted(
                        per_student.get((sid, (tcat, theme)), set()),
                        key=_natural_key),
                    "earlier": [{
                        "session_id": int(earlier_rows[i]["id"]),
                        "session_name": str(earlier_rows[i]["session_name"] or ""),
                        "question_ids": sorted(qids, key=_natural_key),
                    } for i, qids in sorted(hits.items())],
                })
            within = sum(1 for st in students if len(st["question_ids"]) >= 2)
            cross = sum(1 for st in students if st["earlier"])
            row = {
                "key": key, "theme": theme, "category": tcat,
                "student_count": len(students),
                "repeat_count": sum(1 for st in students
                                    if len(st["question_ids"]) >= 2 or st["earlier"]),
                "within_count": within,
                "earlier_count": cross,
                "earlier_only_count": len(earlier_only.get((tcat, theme), set())),
                "questions": [
                    {"question_id": qid, "count": len(sids)}
                    for qid, sids in sorted(bucket["questions"].items(),
                                            key=lambda kv: _natural_key(kv[0]))],
                "manifestations": [
                    {"reason": reason,
                     "original_reasons": sorted(man["originals"]),
                     "student_count": len(man["students"]),
                     "questions": [
                         {"question_id": qid, "count": len(sids), "student_ids": sorted(sids),
                          "examples": [{"description": text, "student_ids": sorted(ids)}
                                       for text, ids in man["examples"].get(qid, {}).items()]}
                         for qid, sids in sorted(
                             man["questions"].items(),
                             key=lambda kv: _natural_key(kv[0]))],
                     "source": man["source"]}
                    for reason, man in sorted(
                        bucket["manifestations"].items(),
                        key=lambda kv: -len(kv[1]["students"]))],
                "students": students,
            }
            rows.append(row)
            all_theme_rows.append(row)
        if rows:
            categories_out.append({
                "category": category,
                "student_count": len({sid for (tc, _t), b in acc.items()
                                      if tc == category for sid in b["students"]}),
                "themes": rows,
            })

    # 三类重点：优先选不同主题。
    used_keys: set[str] = set()

    def _pick(rows_sorted: list[dict[str, Any]]) -> str | None:
        chosen = next((r for r in rows_sorted if r["key"] not in used_keys), None)
        chosen = chosen or (rows_sorted[0] if rows_sorted else None)
        if chosen is not None:
            used_keys.add(chosen["key"])
            return chosen["key"]
        return None

    highlights["most_common"] = _pick(sorted(
        all_theme_rows, key=lambda r: -r["student_count"]))
    highlights["most_repeated"] = _pick(sorted(
        all_theme_rows, key=lambda r: -r["repeat_count"]))
    cross_rows = [r for r in all_theme_rows if r["earlier_count"] > 0]
    highlights["cross_exam"] = _pick(sorted(
        cross_rows, key=lambda r: -r["earlier_count"])) if cross_rows else None

    repeat_students = []
    by_student: dict[int, dict[str, Any]] = {}
    for (sid, (tcat, theme)), qids in per_student.items():
        s = student_meta.get(sid)
        if s is None:
            continue
        hits = earlier_hits.get((sid, (tcat, theme))) or {}
        entry = by_student.setdefault(sid, {
            "student_id": sid,
            "student_name": str(s.student_name),
            "class_name": str(s.class_name or ""),
            "within_count": 0, "cross_count": 0, "themes": [],
        })
        if len(qids) >= 2:
            entry["within_count"] += 1
        if hits:
            entry["cross_count"] += 1
        entry["themes"].append({
            "key": f"{tcat}|{theme}", "theme": theme, "category": tcat,
            "question_ids": sorted(qids, key=_natural_key),
            "earlier": [{
                "session_id": int(earlier_rows[i]["id"]),
                "session_name": str(earlier_rows[i]["session_name"] or ""),
                "question_ids": sorted(qs, key=_natural_key),
            } for i, qs in sorted(hits.items())],
        })
    for entry in by_student.values():
        if entry["within_count"] or entry["cross_count"]:
            entry["themes"].sort(key=lambda t: (-len(t["question_ids"]), t["theme"]))
            repeat_students.append(entry)
    repeat_students.sort(key=lambda e: (-e["cross_count"], -e["within_count"],
                                        e["student_name"]))

    session_row = next(
        (r for r in _sessions_table(repositories)
         if int(r["id"]) == int(session_id)), {})
    return {
        "session": {
            "id": int(session_id),
            "name": str(session_row.get("session_name") or ""),
        },
        "class_name": class_name or None,
        "class_names": class_names,
        "quality": quality.overview(reserves.current_keys(session_id, state), previous_quality, sort_key=_natural_key),
        "earlier_sessions": [{
            "id": int(r["id"]),
            "name": str(r.get("session_name") or ""),
        } for r in earlier_rows],
        "themes_state": {
            "unmapped_patterns": len(pending(state, current)),
            "total_patterns": len(current),
        },
        "students_with_errors": len({
            sid for bucket in acc.values() for sid in bucket["students"]}),
        "categories": categories_out,
        "highlights": highlights,
        "repeat_students": repeat_students,
    }
