"""Assemble an immutable lesson source deck for one exam + class scope.

Read models only; no model calls, no writes outside the caller's store.
"""
from __future__ import annotations

import base64
import html
import re
import sqlite3
from collections import Counter
from dataclasses import replace
from pathlib import Path

from backend.cause_themes import teaching_mapping
from backend.class_analysis import (
    ClassAnalysisStateStore, apply_answer_distribution, apply_cause_results,
    build_cause_inputs, known_cause_patterns,
)
from backend.config_generation.contract import iter_effective_rubric_item_refs
from backend.error_patterns import extract_canonical_option, normalize_option_answer, normalize_wrong_answer
from backend.reporting.analysis_report_exporter import (
    _report_inline_math, _report_linear_tex, _report_stem_html,
    build_class_page_data,
)
from backend.score_import.context import is_import_session_data_root
from backend.session_analysis import (
    _grading_detail_map, assemble_session_analysis, enrich_personal_questions,
    parent_question_id, split_session_analysis_by_class,
)
from backend.step_diagnosis import build_session_step_diagnosis
from integration.question_tag_projection_service import QuestionTagProjectionService
from question_bank.current_knowledge import (
    CurrentKnowledgeResolver, CurrentKnowledgeUnavailable,
)
from question_bank.question_types import is_type_key
from question_bank.solution_evidence.evidence_snapshot import load_snapshot
from backend.question_id_contract import question_id_coordinates

from . import solution
from .classroom_results import opening_results
from .errors import REAL_CAUSE_KINDS, attach_classroom_evidence, attach_error_cards, classroom_wrong_answers, item_tier
from .source import source_version
from .store import LessonError
from .variants import attach_variants

CHOICE_KINDS = {"choice", "single_choice", "multi_choice", "multiple_choice"}
FILL_KINDS = {"fill_blank", "fill_in_blank", "direct_answer", "judgement", "true_false"}
UNLINKED_BLOCK = "未关联题型"
TIER_RANK = {"不讲": 0, "略讲": 1, "精讲": 2}

esc = lambda v: html.escape(str(v or ""), quote=True)


def _display_math(anchor):
    tex = _report_linear_tex(str(anchor or ""))
    if tex:
        return f'<span class="qm qm--display" data-latex="{esc(tex)}">{esc(anchor)}</span>'
    return _report_inline_math(str(anchor or ""))


def _images(info, role):
    return [{"role": role, "src": "data:image/png;base64," + base64.b64encode(b).decode("ascii")}
            for r, b in info.reference_images if r == role]


def _item_label(qid):
    coords = question_id_coordinates(qid)
    if coords is None:
        return str(qid)
    parent, part = coords
    return f"{parent}（{part}）" if part is not None else str(parent)


def _natural_number(qid):
    coords = question_id_coordinates(qid)
    return coords[0] if coords else 10 ** 9


def _type_key_of(ref, resolver):
    if not ref or not resolver:
        return None
    for value in ref.tags.get("knowledge_point", ()):
        matches = resolver.resolve(value)
        key = matches[0].stable_key if len(matches) == 1 else value
        if is_type_key(key):
            return key
    return None


def _count_payload(entry):
    if entry is None:
        return None
    counts = entry.get("counts") or {}
    payload = {k: int(counts.get(k) or 0)
               for k in ("independent", "carried", "blank", "met", "uncertain")}
    return payload if any(payload.values()) else None


def _steps_for_item(info, ref, rubric_item):
    """Deck steps; prompt stays neutral so no answer leaks before the result
    stage. hint stays empty here — bank 分析 fills it for objective items."""
    is_obj = info.question_type in CHOICE_KINDS | FILL_KINDS
    steps = []
    if is_obj:
        ref_step = (ref.steps or [{}])[0] if ref else {}
        eps = [str(p) for p in ref_step.get("evidence_point_ids") or ()]
        targets = "；".join(str(ref.evidence_points[p].get("target") or "")
                          for p in eps if ref and p in ref.evidence_points)
        steps.append({"id": str(ref_step.get("step_id") or "step-1"),
                      "evidence_point_ids": eps, "part_no": 1,
                      "prompt_html": "", "title": "",
                      "task_html": _report_inline_math(targets) if targets else "",
                      "hint_html": "",
                      "results_html": [_display_math(info.canonical_answer)] if info.canonical_answer else []})
        steps[0]["prompt_html"] = "先说出答案，再说理由。"
        return steps
    if ref and ref.steps:
        for st in ref.steps:
            eps = [str(p) for p in st.get("evidence_point_ids") or ()]
            m = re.match(r"part-(\d+)-", eps[0]) if eps else None
            targets = "；".join(str(ref.evidence_points[p].get("target") or "")
                              for p in eps if p in ref.evidence_points)
            steps.append({"id": str(st.get("step_id") or ""),
                          "evidence_point_ids": eps,
                          "part_no": int(m.group(1)) if m else 1,
                          "prompt_html": "", "title": "",
                          "task_html": _report_inline_math(targets) if targets else "",
                          "hint_html": "",
                          "results_html": [_display_math(ref.evidence_points[p].get("answer_anchor"))
                                           for p in eps if p in ref.evidence_points
                                           and str(ref.evidence_points[p].get("answer_anchor") or "").strip()]})
    else:
        for st in (rubric_item.get("steps") or []):
            steps.append({"id": str(st.get("step_id") or ""),
                          "evidence_point_ids": [], "part_no": 1,
                          "prompt_html": "", "title": "",
                          "task_html": _report_inline_math(
                              st.get("core_goal") or st.get("description") or st.get("evidence") or ""),
                          "hint_html": "", "results_html": []})
    seen_parts = set()
    for s in steps:
        if s["part_no"] not in seen_parts:
            s["prompt_html"] = "这一问从哪里入手？"
            seen_parts.add(s["part_no"])
    return steps


def _parts_for_item(qid, steps):
    sub = question_id_coordinates(qid)
    part_numbers = list(dict.fromkeys(step["part_no"] for step in steps)) or [1]
    parts = []
    for index, number in enumerate(part_numbers, start=1):
        if sub and sub[1] is not None:
            label = _item_label(qid)
        elif len(part_numbers) > 1:
            label = f"（{index}）"
        else:
            label = ""
        parts.append({"key": f"part-{number}", "label": label, "included": True,
                      "steps": [step for step in steps if step["part_no"] == number]})
    return parts


def _result_pages(data, reports_dir, data_root, bank_path, session_id):
    state_store = ClassAnalysisStateStore(Path(reports_dir))
    saved = state_store.load(session_id)
    inputs = build_cause_inputs(
        data, known_patterns=known_cause_patterns(state_store, bank_path, session_id))
    page = build_class_page_data(data)
    apply_cause_results(page, data, inputs, saved, session_id=session_id,
                        question_bank_path=bank_path,
                        option_only=is_import_session_data_root(data_root, session_id))
    apply_answer_distribution(page, data, saved)
    return {q["question_id"]: q for q in page["questions"]}, saved or {}


def _records_by_question(db, session_id, students):
    with db._connect() as conn:
        details = {(int(r["result_id"]), str(r["question_id"])): int(r["detail_id"])
                   for r in conn.execute(
            "SELECT d.result_id,d.question_id,MAX(d.id) AS detail_id FROM session_details d "
            "JOIN session_results r ON r.id=d.result_id WHERE r.session_id=? "
            "GROUP BY d.result_id,d.question_id", (session_id,))}
        metadata = {r["id"]: _grading_detail_map(r["raw_json"]) for r in conn.execute(
            "SELECT id, raw_json FROM session_results WHERE session_id=?", (session_id,))}
    by_question = {}
    for student in students:
        for record in student.records:
            qid = record.question_id
            detail = details.get((student.result_id, qid))
            by_question.setdefault(qid, {})[student.student_id] = {
                "key": f"{student.result_id}:{detail}" if detail else None,
                "score": record.score, "max": record.max_score, "lost": record.lost,
                "lost_points": record.lost_points, "teacher": record.teacher_confirmed,
                "answer": str(record.student_answer or "").strip(),
                "answer_state": record.answer_state,
                "alternative": metadata.get(student.result_id, {}).get(qid, {}).get("alternative_solution_detected") is True,
                "crop": (f"/api/sessions/{session_id}/results/{student.result_id}"
                         f"/details/{detail}/crop?outline=0" if detail else None)}
    return by_question


def build_source_deck(db, *, session_id, class_name, reports_dir, data_root,
                      bank_path, bank_connection=None, saved_deck=None, saved_plan=None, version=None):
    """Build teaching materials once, then refresh only their result fields."""
    if version is None:
        version = source_version(db, session_id, reports_dir, bank_path)
    data_root = Path(data_root)
    full = assemble_session_analysis(db, session_id, data_root=data_root,
                                     page_only=True, include_answer_evidence=True)
    class_names = sorted({s.class_name for s in full.students})
    if class_name and class_name not in class_names and saved_deck is None:
        raise LessonError("所选班级不在本场有效成绩范围内。")
    data = full
    if class_name:
        data = split_session_analysis_by_class(full).get(class_name) or replace(full, students=[])
    if not data.students and saved_deck is None:
        raise LessonError("当前范围没有有效成绩，暂不能起草讲评。")
    labels = {s.student_id: f"作答样本 {i + 1:02d}" for i, s in enumerate(full.students)}

    diagnosis = None
    if data.students and Path(bank_path).is_file():
        diagnosis = build_session_step_diagnosis(
            db, session_id, student_ids=[s.student_id for s in data.students],
            include_patterns=False, question_bank_path=bank_path)
    pages, state = _result_pages(data, reports_dir, data_root, bank_path, session_id)
    records_by_question = _records_by_question(db, session_id, data.students)
    results = dict(pages=pages, records_by_question=records_by_question, labels=labels,
                   diagnosis=diagnosis, option_state=state.get("option_analysis") or {},
                   themes=teaching_mapping(state),
                   answers={q.question_id: q.canonical_answer for q in data.questions})
    opening = opening_results(db, data, full, data_root, records_by_question)
    meta = {"session_id": session_id, "class_name": class_name, "class_names": class_names,
            "title": data.session_name, "student_count": len(data.students), "source_version": version}

    resolver, refs, ep_map = None, {}, {}
    if Path(bank_path).is_file():
        try:
            resolver = CurrentKnowledgeResolver.from_active_database(bank_path)
        except CurrentKnowledgeUnavailable:
            resolver = None
    if saved_deck is not None:
        saved_deck["classroom"] = opening
        bank_ids = {item["bank_id"] for card in saved_deck["cards"].values()
                    for item in card["items"] if item.get("bank_id")}
        _, patterns = _bank_materials(bank_path, bank_ids, bank_connection)
        _sync_deck_results(saved_deck, saved_plan, data, results, patterns)
        attach_variants(saved_deck["cards"], bank_path, data_root, resolver)
        previews = {}
        if not saved_deck.get("has_bank_previews"):
            previews = _stem_previews(saved_deck["cards"], bank_path, data_root)
            saved_deck["has_bank_previews"] = True
        return meta, saved_deck, previews

    if Path(bank_path).is_file():
        projection = QuestionTagProjectionService(
            bank_path, external_connection=bank_connection, data_root=data_root
        ).project_session(grading_session_id=session_id, rubric=data.rubric)
        refs = {x.item_ref: x for x in projection.items}
        ep_map = {x.item_ref: (x.assessment or {}).get("evidence_part_id")
                  for x in projection.items}

    # Evidence-part labels from the uploaded snapshot drive bank solution
    # slicing for multi-item cards; missing snapshot -> whole sections only.
    try:
        snap_qs = (load_snapshot(data_root / "config" / "uploaded",
                                 session_id) or {}).get("questions") or {}
    except Exception:
        snap_qs = {}

    def _labels_for(parent):
        parts = (((snap_qs.get(parent) or {}).get("evidence") or {})
                 .get("parts") or [])
        return {str(p.get("part_id")): str(p.get("label") or "")
                for p in parts if p.get("part_id") is not None}

    parent_counts = Counter(parent_question_id(q.question_id)
                            for q in data.questions)

    data_copy = replace(data, questions=[replace(q, reference_images=[])
                                         for q in data.questions])
    enrich_personal_questions(db, data_copy, data_root,
                              include_images=True, include_markup=True)
    infos = {q.question_id: q for q in data_copy.questions}

    bank_ids = {x.bank_question_id for x in refs.values() if x.bank_question_id}
    bank_rows, patterns = _bank_materials(bank_path, bank_ids, bank_connection)

    rubric_items = {qid: item for qid, _p, _q, item
                    in iter_effective_rubric_item_refs(data.rubric)}
    cards, order, contents, card_bank = {}, [], {}, {}
    bank_cache: dict = {}
    asset_pool: dict = {}
    for info in data.questions:
        qid, parent = info.question_id, parent_question_id(info.question_id)
        stem = infos[qid]
        ref = refs.get(qid)
        type_key = _type_key_of(ref, resolver)
        node = resolver.node(type_key) if (type_key and resolver) else None
        q_entries = diagnosis.questions.get(qid) or [] if diagnosis else []
        diag_by_step = {str(e.get("step_id")): e for e in q_entries}
        steps = _steps_for_item(info, ref, rubric_items.get(qid) or {})
        for step in steps:
            entry = diag_by_step.get(step["id"])
            step["counts"] = _count_payload(entry)
            step["keys"] = (entry or {}).get("key_steps") or []
            step["errors"] = []
        item = {
            "id": qid, "label": _item_label(qid), "kind": info.question_type,
            "max": info.max_score,
            "bank_id": ref.bank_question_id if ref else None,
            "stem_html": _report_stem_html(stem, stem.question_text or stem.stem_summary),
            "type_key": type_key or "",
            "type_display": node.display_name if node else "",
            "notice": "" if ref else "未关联题库：没有分步参考表达",
            "answer_html": _report_inline_math(info.canonical_answer or ""),
            "parts": _parts_for_item(qid, steps), "errors_unplaced": [],
            "distribution": None, "blank_line": {"blank": 0, "review": 0},
            "crop_pool": [],
        }
        _set_item_results(item, results, bank_patterns=patterns.get(item["bank_id"] or -1, ()),
                          evidence_points=ref.evidence_points if ref else {})
        # 题库解析内容：分析→思路(客观题 hint)、解答→分组讲解、点评→方法要点。
        bid = item.get("bank_id")
        row = bank_rows.get(int(bid)) if bid else None
        entry = solution.bank_entry(int(bid), row, bank_path, data_root,
                                    cache=bank_cache) if row else None
        res = solution.apply_item(
            item, is_obj=item["kind"] in CHOICE_KINDS | FILL_KINDS,
            entry=entry, labels=_labels_for(parent), ep=ep_map.get(qid),
            item_count=parent_counts.get(parent, 1), tier="精讲")
        cb = card_bank.setdefault(parent, {"dp": [], "seen": set(),
                                           "full": None, "has": False})
        if res.get("entry") and (res["entry"].get("解答")
                                 or res["entry"].get("分析")):
            cb["has"] = True
        if res["status"] == "sliced_failed" and res.get("entry") \
                and cb["full"] is None and res["entry"].get("解答"):
            cb["full"] = res["entry"]
        if entry and entry.get("点评") and int(bid) not in cb["seen"]:
            cb["seen"].add(int(bid))
            cb["dp"].append(solution.section_html(entry, entry["点评"]))
        card = cards.get(parent)
        if card is None:
            number = _natural_number(parent)
            card = cards[parent] = {
                "id": parent, "label": str(number) if number < 10 ** 9 else parent,
                "number": number, "items": [], "arranged": True,
                "figures_q": [], "figures_a": []}
            order.append(parent)
        card["items"].append(item)
        contents.setdefault(parent, {"figures_q": [], "figures_a": []})
        q_fig, a_fig = _images(infos[qid], "question"), _images(infos[qid], "answer")
        for f in q_fig:
            if f["src"] not in {x["src"] for x in contents[parent]["figures_q"]}:
                contents[parent]["figures_q"].append(f)
        contents[parent]["figures_a"].extend(a_fig)

    # 卡片级收尾：方法要点=题库点评、切分失败兜底完整解答、题库图片资产、答案图去重。
    for parent in order:
        card = cards[parent]
        cb = card_bank.get(parent) or {}
        card["summary_html"] = "".join(cb.get("dp") or [])
        card["has_solution"] = bool(cb.get("has"))
        full = cb.get("full")
        card["solution_html"] = solution.section_html(full, full["解答"]) \
            if full and full.get("解答") else ""
        # 解析图片在 section_html 渲染时才注册进 entry["assets"]，
        # 每张卡扫描前把本次构建的全部题库条目资产并入。
        for e in bank_cache.values():
            asset_pool.update(e.get("assets") or {})
        keys = set()
        for i in card["items"]:
            for p in i["parts"]:
                for s in p["steps"]:
                    for h in ([s.get("prompt_html"), s.get("hint_html"),
                               s.get("task_html")]
                              + list(s.get("results_html") or [])):
                        keys.update(solution.ASSET_KEY.findall(h or ""))
        for h in (card.get("solution_html"), card.get("summary_html")):
            keys.update(solution.ASSET_KEY.findall(h or ""))
        assets = {}
        for k in sorted(keys):
            uri = asset_pool.get(k) or ""
            if uri:
                assets[k] = uri
        seen_src, figs = set(), []
        for f in contents[parent]["figures_a"]:
            if f["src"] not in seen_src:
                seen_src.add(f["src"])
                figs.append(f)
        contents[parent]["figures_a"] = figs
        contents[parent]["assets"] = assets

    totals = _set_card_results(cards, records_by_question)
    _finish(cards, order)
    attach_variants(cards, bank_path, data_root, resolver)
    for cid, preview in _stem_previews(cards, bank_path, data_root, bank_cache=bank_cache).items():
        contents[cid]["stem_html"] = preview["stem_html"]
        contents[cid]["assets"].update(preview["assets"])
    deck = {"view": "chapter", "views": None, "cards": cards,
            "card_order": order, "data_level": None, "has_bank_previews": True, "classroom": opening}
    deck["views"] = _views(cards, order, totals)
    deck["data_level"] = _data_level(cards, data, diagnosis, results["option_state"])
    return meta, deck, contents


def _bank_materials(bank_path, bank_ids, connection):
    if not bank_ids or (connection is None and not Path(bank_path).is_file()):
        return {}, {}
    own = connection is None
    if own:
        connection = sqlite3.connect(Path(bank_path).resolve().as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
    ids = sorted(bank_ids)
    marks = ",".join("?" for _ in ids)
    try:
        rows = {int(row["id"]): dict(row) for row in connection.execute(
            f"SELECT id, reason, difficulty, question_text, answer_text FROM questions WHERE id IN ({marks})", ids)}
        patterns = {}
        for row in connection.execute(
                "SELECT id, question_id, category, pattern, explanation, trigger_kind, "
                "trigger_value, status, occurrences_json FROM question_error_patterns "
                f"WHERE question_id IN ({marks}) AND status IN ('candidate','confirmed') "
                "ORDER BY question_id, CASE status WHEN 'confirmed' THEN 0 ELSE 1 END, id", ids):
            patterns.setdefault(int(row["question_id"]), []).append(dict(row))
        return rows, patterns
    finally:
        if own:
            connection.close()


def _stem_previews(cards, bank_path, data_root, *, bank_cache=None):
    return {cid: solution.stem_preview(bid, bank_path, data_root, bank_entry=(bank_cache or {}).get(bid))
            for cid, card in cards.items() if (bid := card.get("bank_id"))}


def _totals(records):
    return sum(r["max"] for r in records), sum(r["lost_points"] for r in records)


def _rate(possible, lost_points):
    return 1 - lost_points / possible if possible else None


def _cause_notes(page):
    notes = []
    for cause in page.get("causes", ()):
        if cause.get("kind") not in REAL_CAUSE_KINDS:
            continue
        members = {sid for evidence in cause.get("evidence") or () for sid in evidence.get("student_ids") or ()}
        if members:
            details = [(str(entry.get("description") or ""), set(entry.get("student_ids") or ()))
                       for entry in cause.get("manifestations") or ()]
            notes.append((members, cause, details))
    return notes


def _answer_pattern_key(value, *, choice):
    if choice:
        return normalize_option_answer(value)
    return normalize_wrong_answer(str(value or "").replace("－", "-").replace("−", "-"))


def _group_note(group, notes, options, bank_patterns, old_notes, *, choice):
    if group["blank"]:
        return None
    students = set(group["student_ids"])
    matches = [(len(students & members), cause, details) for members, cause, details in notes
               if not students.isdisjoint(members)]
    if matches:
        _, cause, details = max(matches, key=lambda match: (bool(match[1].get("reason")), match[0]))
        example = max((entry for entry in details if entry[0]),
                      key=lambda entry: len(students & entry[1]), default=("", set()))[0]
        if cause.get("reason"):
            return dict(category=cause.get("category"), pattern=cause["reason"],
                        explanation=example or cause.get("explanation"))
    answer = _answer_pattern_key(group["answer"], choice=choice)
    values = {answer, *(_answer_pattern_key(v["answer"], choice=choice) for v in group.get("variants", ()))}
    values.discard("")
    bank_kind = "option" if choice else "wrong_answer"
    bank = next((row for row in bank_patterns if row.get("trigger_kind") == bank_kind
                 and _answer_pattern_key(row.get("trigger_value"), choice=choice) in values), None)
    saved = options.get(answer) if choice else None
    original = old_notes.get(group["answer"])
    category = matches[0][1].get("category") if matches else None
    available = [note for note in (saved, bank, original, {"category": category}) if isinstance(note, dict)]
    best = next((note for note in available if note.get("pattern") or note.get("reason")), None)
    best = best or next((note for note in available if note.get("category")), None)
    if best:
        return dict(category=best.get("category"), pattern=best.get("pattern") or best.get("reason"),
                    explanation=best.get("explanation"))
    return None


def _objective_distribution(item, page, records, options, bank_patterns, canonical, *, choice):
    dist = page.get("answer_distribution") or {}
    correct = dist.get("correct") if dist else sum(not record["lost"] for record in records.values()) if records else None
    notes = _cause_notes(page)
    old_notes = {row["answer"]: row.get("note") for row in (item.get("distribution") or {}).get("groups", ())}
    groups = []
    for group in dist.get("groups", ()):
        answer = str(group.get("answer") or "")
        groups.append(dict(answer=answer, answer_html=_report_inline_math(answer or "（空白）"),
                           count=len(group.get("student_ids") or ()), blank=bool(group.get("blank")),
                           matches_answer=bool(group.get("matches_answer")),
                           note=_group_note(group, notes, options, bank_patterns, old_notes, choice=choice)))
    option = (normalize_option_answer(canonical) or extract_canonical_option(canonical)) if choice else ""
    return dict(correct=correct, total=dist.get("total") or len(records), groups=groups,
                answer_html=_report_inline_math(option) if option else item["answer_html"])


def _set_item_results(item, results, *, bank_patterns=(), evidence_points=None, preferred_keys=None):
    qid = item["id"]
    records = results["records_by_question"].get(qid, {})
    item["rate"] = _rate(*_totals(records.values()))
    item["attempts"] = len(records)
    item["lost"] = sum(r["lost"] for r in records.values())
    item["_tier"] = item_tier(item["rate"])
    qpage = results["pages"].get(qid, {})
    diagnosis = results["diagnosis"]
    state = results["option_state"]
    options = (state.get(parent_question_id(qid)) or state.get(qid) or {}).get("analysis") or {}
    is_choice = item["kind"] in CHOICE_KINDS
    is_objective = is_choice or item["kind"] in FILL_KINDS
    canonical = results["answers"].get(qid, "") or ""
    item["wrong_answers"] = classroom_wrong_answers(
        qpage, records, results["labels"].__getitem__, choice=is_choice,
        objective=is_objective, canonical=canonical,
    )
    item["distribution"] = (_objective_distribution(item, qpage, records, options, bank_patterns, canonical,
                                                    choice=is_choice) if is_objective else None)
    attach_error_cards(item, {
        "qpage": qpage, "records": records, "label_of": lambda sid: results["labels"][sid],
        "diag_students": diagnosis.students if diagnosis else {},
        "bank_patterns": bank_patterns, "evidence_points": evidence_points or {},
        "is_choice": is_choice, "has_distribution": bool((item["distribution"] or {}).get("groups")),
        "option_analysis": options,
        "preferred_keys": preferred_keys or ()})
    attach_classroom_evidence(item, page=qpage, records=records,
                              diagnosis=diagnosis.students if diagnosis else {},
                              themes=results["themes"], label_of=results["labels"].__getitem__,
                              preferred_keys=preferred_keys or ())


def _sync_deck_results(deck, plan, data, results, patterns):
    diagnosis = results["diagnosis"]
    for cid, card in deck["cards"].items():
        card_plan = plan["cards"][cid]
        for item in card["items"]:
            qid = item["id"]
            saved = card_plan["items"][qid]
            preferred = {e["sample"] for e in saved["errors"].values() if e["sample"]}
            preferred.update(e["key"] for e in saved["added"])
            samples = saved.get("samples") or {}
            preferred.update(samples.get("wrong", ()))
            if samples.get("comparison"):
                preferred.add(samples["comparison"])
            entries = diagnosis.questions.get(qid, []) if diagnosis else []
            by_step = {str(e.get("step_id")): e for e in entries}
            steps = [s for p in item["parts"] for s in p["steps"]]
            predictions = [[e for e in s["errors"] if e["predicted"]] for s in steps]
            unplaced = [e for e in item["errors_unplaced"] if e["predicted"]]
            for step in steps:
                step["counts"] = _count_payload(by_step.get(step["id"]))
                step["keys"] = (by_step.get(step["id"]) or {}).get("key_steps") or step["keys"]
                step["errors"] = []
            _set_item_results(item, results, bank_patterns=patterns.get(item.get("bank_id"), ()), preferred_keys=preferred)
            for step, kept in zip(steps, predictions):
                step["errors"].extend(kept)
            present = {error["id"] for error in item["errors_unplaced"]}
            item["errors_unplaced"].extend(e for e in unplaced if e["id"] not in present)
            for error in [*unplaced, *(e for kept in predictions for e in kept)]:
                error["denominator"] = item["lost"]
        _set_card_keys(card)
        missing_parts = [item for item in card["items"] if not item["parts"]]
        if missing_parts:
            keep = _default_item_ids(card["items"], card_plan["tier"])
            if len(card["items"]) == 1 and card_plan["arranged"] and card_plan["tier"] != "不讲":
                keep.add(missing_parts[0]["id"])
            for item in missing_parts:
                item["parts"] = _parts_for_item(item["id"], [])
                item["parts"][0]["included"] = item["id"] in keep
    totals = _set_card_results(deck["cards"], results["records_by_question"])
    for block in deck["views"]["chapter"]:
        _set_chapter_rate(block, totals)
    deck["data_level"] = _data_level(deck["cards"], data, diagnosis, results["option_state"])


def _set_card_results(cards, records_by_question):
    totals = {}
    for cid, card in cards.items():
        rows = [(sid, r) for item in card["items"]
                for sid, r in records_by_question.get(item["id"], {}).items()]
        possible, lost_points = _totals([r for _, r in rows])
        totals[cid] = (possible, lost_points)
        card["rate"] = _rate(possible, lost_points)
        card["of"] = len({sid for sid, _ in rows})
        card["not_full"] = len({sid for sid, r in rows if r["lost"]})
        card["tier_estimated"] = all(i["rate"] is None for i in card["items"])
    return totals


def _default_item_ids(items, tier):
    if tier == "不讲":
        return set()
    candidates = [item for item in items if item["_tier"] != "不讲"]
    if tier == "精讲":
        candidates.sort(key=lambda item: (item["rate"] is None,
                                          item["rate"] if item["rate"] is not None else 0.0))
        candidates = candidates[:2]
    return {item["id"] for item in candidates}


def _finish(cards, order):
    """Set defaults for the plan and assemble the reference content."""
    for parent in order:
        card = cards[parent]
        items = card["items"]
        # 分档按小问得分率：≥60% 不讲、55–60% 略讲、<55% 精讲；无得分率按略讲。
        card["tier"] = max((i["_tier"] for i in items), key=lambda t: TIER_RANK[t]) \
            if items else "略讲"
        card["arranged"] = card["tier"] != "不讲"
        # 默认展开：不讲小问不展开；精讲卡只展开得分率最低的两问；略讲卡展开全部非不讲问。
        keep = _default_item_ids(items, card["tier"])
        for i in items:
            inc = i["id"] in keep
            for p in i["parts"]:
                p["included"] = inc
        stems = []
        for i in items:
            if i["stem_html"] not in stems:
                stems.append(i["stem_html"])
        card["stems"] = stems
        multi = len(items) > 1
        card["answer_html"] = "".join(
            f'<div class="ans-line"><b>{i["label"]}</b> {i["answer_html"]}</div>'
            if multi else f'<div class="ans-line">{i["answer_html"]}</div>'
            for i in items)
        bank_id = next((i.get("bank_id") for i in items if i.get("bank_id")), None)
        card["bank_id"] = bank_id
        typed = [i for i in items if i["type_key"]]
        main = max(typed, key=lambda i: i["max"]) if typed else None
        card["type_key"] = (main or {}).get("type_key") or ""
        card["type_display"] = (main or {}).get("type_display") or ""
        _set_card_keys(card)
        card["kind"] = ("choice" if items[0]["kind"] in CHOICE_KINDS else
                        "fill" if items[0]["kind"] in FILL_KINDS else "solution")
    # 编辑提示：共用关键步骤 / 同属题型，每卡至多 3 条（需在全部卡片定档后计算）。
    for parent in order:
        card, links = cards[parent], []
        for other_id in order:
            if other_id == parent or len(links) >= 3:
                continue
            other = cards[other_id]
            shared = next((k for k in card["key_steps"] if k in other["key_steps"]), None)
            if shared:
                links.append(f"与第{other['label']}题共用关键步骤："
                             f"{card['key_names'].get(shared) or other['key_names'].get(shared) or shared}")
                continue
            if card["type_key"] and card["type_key"] == other["type_key"]:
                links.append(f"与第{other['label']}题同属题型：{str(card['type_display']).split('｜')[-1]}")
        card["links"] = links[:3]


def _set_card_keys(card):
    names = {target["key"]: target["name"] for item in card["items"] for part in item["parts"]
             for step in part["steps"] for target in step["keys"]}
    card["key_steps"] = sorted(names)
    card["key_names"] = names


def _set_chapter_rate(block, totals):
    block["possible"] = sum(totals[cid][0] for cid in block["cards"])
    block["lost_points"] = sum(totals[cid][1] for cid in block["cards"])
    block["rate"] = _rate(block["possible"], block["lost_points"])


def _views(cards, order, totals):
    blocks = {}
    for parent in order:
        card = cards[parent]
        segs = card["type_display"].split("｜")
        if len(segs) >= 3:
            volume, chapter_name = segs[0], segs[1]
            key = volume + "｜" + chapter_name
            title = re.sub(r"\s+", "", re.sub(r"^第.+?章", "", chapter_name))
        else:
            volume, key, title = "", UNLINKED_BLOCK, UNLINKED_BLOCK
        blocks.setdefault(key, {"id": key, "volume": volume, "title": title, "cards": []})
        blocks[key]["cards"].append(parent)
    dup = {t for t in {b["title"] for b in blocks.values()}
           if sum(b["title"] == t for b in blocks.values()) > 1}
    chapter = []
    for b in blocks.values():
        b["title"] = (b["volume"] + "·" + b["title"]) if b["title"] in dup and b["volume"] else b["title"]
        _set_chapter_rate(b, totals)
        b["min_no"] = min(cards[c]["number"] for c in b["cards"])
        b["kind"] = "block"
        b["cards"].sort(key=lambda c: cards[c]["number"])
        chapter.append(b)
    chapter.sort(key=lambda b: (b["id"] == UNLINKED_BLOCK, b["min_no"]))
    order_paper = {"choice": [], "fill": [], "solution": []}
    titles = {"choice": "选择题", "fill": "填空题", "solution": "解答题"}
    for parent in order:
        order_paper[cards[parent]["kind"]].append(parent)
    paper = [{"id": f"paper-{k}", "kind": "block", "volume": "", "title": titles[k],
              "rate": None, "cards": sorted(v, key=lambda c: cards[c]["number"])}
             for k, v in order_paper.items() if v]
    return {"chapter": chapter, "paper": paper}


def _data_level(cards, data, diagnosis, option_state):
    real = sum(1 for c in cards.values() for i in c["items"]
               for p in i["parts"] for s in p["steps"] for e in s["errors"] if not e["predicted"]) + \
        sum(1 for c in cards.values() for i in c["items"]
            for e in i["errors_unplaced"] if not e["predicted"])
    diag_questions = diagnosis.questions.values() if diagnosis else ()
    diag_students = diagnosis.students.values() if diagnosis else ()
    level = {
        "step_records": any(any((e.get("counts") or {}).values())
                            for es in diag_questions for e in es)
                        or any(c.get("availability") == "available"
                               for per in diag_students for c in per.values()),
        "transcripts": any(str(r.student_answer or "").strip()
                           for s in data.students for r in s.records),
        "causes": bool(real),
        "options": any(i["distribution"] for c in cards.values() for i in c["items"])
                   or bool(option_state),
        "scans": any(i["crop_pool"] for c in cards.values() for i in c["items"]),
    }
    notices = []
    if not level["transcripts"]:
        notices.append("本考试暂无可用于讲评的作答记录")
    level["notices"] = notices
    return level
