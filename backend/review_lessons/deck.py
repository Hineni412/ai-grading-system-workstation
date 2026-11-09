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

from backend.class_analysis import (
    ClassAnalysisStateStore, apply_answer_distribution, apply_cause_results,
    build_cause_inputs, known_cause_patterns,
)
from backend.config_generation.contract import iter_effective_rubric_item_refs
from backend.error_patterns import normalize_option_answer
from backend.reporting.analysis_report_exporter import (
    _report_inline_math, _report_linear_tex, _report_stem_html,
    build_class_page_data,
)
from backend.score_import.context import is_import_session_data_root
from backend.session_analysis import (
    assemble_session_analysis, enrich_personal_questions,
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
from .errors import attach_error_cards, item_tier
from .store import LessonError

CHOICE_KINDS = {"choice", "single_choice", "multi_choice", "multiple_choice"}
FILL_KINDS = {"fill_blank", "direct_answer", "judgement", "true_false"}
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


def build_source_deck(db, *, session_id, class_name, reports_dir, data_root,
                      bank_path, bank_connection=None):
    """Returns (meta, deck, contents). meta carries source_version for the draft."""
    data_root = Path(data_root)
    full = assemble_session_analysis(db, session_id, data_root=data_root,
                                     page_only=True, include_answer_evidence=True)
    class_names = sorted({s.class_name for s in full.students})
    if class_name and class_name not in class_names:
        raise LessonError("所选班级不在本场有效成绩范围内。")
    data = split_session_analysis_by_class(full)[class_name] if class_name else full
    if not data.students:
        raise LessonError("当前范围没有有效成绩，暂不能起草讲评。")
    label_of = {s.student_id: f"作答样本 {i + 1:02d}"
                for i, s in enumerate(full.students)}

    resolver, refs, diagnosis = None, {}, None
    if Path(bank_path).is_file():
        try:
            resolver = CurrentKnowledgeResolver.from_active_database(bank_path)
        except CurrentKnowledgeUnavailable:
            resolver = None
        projection = QuestionTagProjectionService(
            bank_path, external_connection=bank_connection, data_root=data_root
        ).project_session(grading_session_id=session_id, rubric=data.rubric)
        refs = {x.item_ref: x for x in projection.items}
        ep_map = {x.item_ref: (x.assessment or {}).get("evidence_part_id")
                  for x in projection.items}
        diagnosis = build_session_step_diagnosis(
            db, session_id, student_ids=[s.student_id for s in data.students],
            include_patterns=False, question_bank_path=bank_path)
    else:
        projection = None
        ep_map = {}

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

    state_store = ClassAnalysisStateStore(Path(reports_dir))
    saved = state_store.load(session_id)
    inputs = build_cause_inputs(
        data, known_patterns=known_cause_patterns(state_store, bank_path, session_id))
    page = build_class_page_data(data)
    apply_cause_results(page, data, inputs, saved, session_id=session_id,
                        question_bank_path=bank_path,
                        option_only=is_import_session_data_root(data_root, session_id))
    apply_answer_distribution(page, data, saved)
    pages = {q["question_id"]: q for q in page["questions"]}
    option_state = ((saved or {}).get("option_analysis") or {})

    data_copy = replace(data, questions=[replace(q, reference_images=[])
                                         for q in data.questions])
    enrich_personal_questions(db, data_copy, data_root,
                              include_images=True, include_markup=True)
    infos = {q.question_id: q for q in data_copy.questions}

    with db._connect() as conn:
        details = {(int(r["result_id"]), str(r["question_id"])): int(r["detail_id"])
                   for r in conn.execute(
            "SELECT d.result_id,d.question_id,MAX(d.id) AS detail_id FROM session_details d "
            "JOIN session_results r ON r.id=d.result_id WHERE r.session_id=? "
            "GROUP BY d.result_id,d.question_id", (session_id,))}

    bank_ids = sorted({x.bank_question_id for x in projection.items if x.bank_question_id}) \
        if projection else []
    bc = bank_connection
    own = None
    if bc is None and bank_ids:
        own = sqlite3.connect(Path(bank_path).resolve().as_uri() + "?mode=ro", uri=True)
        own.row_factory = sqlite3.Row
        own.execute("PRAGMA query_only=ON")
        bc = own
    bank_rows, patterns = {}, {}
    try:
        if bc is not None and bank_ids:
            marks = ",".join("?" for _ in bank_ids)
            bank_rows = {int(r["id"]): dict(r) for r in bc.execute(
                f"SELECT id, reason, difficulty, question_text, answer_text "
                f"FROM questions WHERE id IN ({marks})", bank_ids)}
            for r in bc.execute(
                    "SELECT id, question_id, category, pattern, explanation, trigger_kind, "
                    "trigger_value, status, occurrences_json FROM question_error_patterns "
                    f"WHERE question_id IN ({marks}) AND status IN ('candidate','confirmed') "
                    "ORDER BY question_id, CASE status WHEN 'confirmed' THEN 0 ELSE 1 END, id",
                    bank_ids):
                patterns.setdefault(int(r["question_id"]), []).append(dict(r))
    finally:
        if own is not None:
            own.close()

    rubric_items = {qid: item for qid, _p, _q, item
                    in iter_effective_rubric_item_refs(data.rubric)}
    cards, order, contents, card_bank = {}, [], {}, {}
    bank_cache: dict = {}
    asset_pool: dict = {}
    for info in data.questions:
        qid, parent = info.question_id, parent_question_id(info.question_id)
        ref = refs.get(qid)
        qpage = pages.get(qid) or {}
        type_key = _type_key_of(ref, resolver)
        node = resolver.node(type_key) if (type_key and resolver) else None
        q_entries = diagnosis.questions.get(qid) or [] if diagnosis else []
        diag_by_step = {str(e.get("step_id")): e for e in q_entries}
        item_records = [r for s in data.students for r in s.records
                        if r.question_id == qid]
        possible = sum(r.max_score for r in item_records)
        lost_points = sum(r.lost_points for r in item_records)
        records = {}
        for s in data.students:
            rec = next((r for r in s.records if r.question_id == qid), None)
            if rec is None:
                continue
            detail = details.get((s.result_id, qid))
            records[s.student_id] = {
                "key": f"{s.result_id}:{detail}" if detail else None,
                "score": rec.score, "max": rec.max_score, "lost": rec.lost,
                "teacher": rec.teacher_confirmed, "answer": rec.student_answer,
                "crop": (f"/api/sessions/{session_id}/results/{s.result_id}"
                         f"/details/{detail}/crop?outline=0" if detail else None)}
        steps = _steps_for_item(info, ref, rubric_items.get(qid) or {})
        for step in steps:
            entry = diag_by_step.get(step["id"])
            step["counts"] = _count_payload(entry)
            step["keys"] = (entry or {}).get("key_steps") or []
            step["errors"] = []
        sub = question_id_coordinates(qid)
        part_numbers = []
        for step in steps:
            if step["part_no"] not in part_numbers:
                part_numbers.append(step["part_no"])
        parts = []
        for no in part_numbers:
            psteps = [s for s in steps if s["part_no"] == no]
            if sub and sub[1] is not None:
                label = _item_label(qid)
            elif len(part_numbers) > 1:
                label = f"（{part_numbers.index(no) + 1}）"
            else:
                label = ""
            parts.append({"key": f"part-{no}", "label": label,
                          "included": True, "steps": psteps})
        item = {
            "id": qid, "label": _item_label(qid), "kind": info.question_type,
            "max": info.max_score,
            "rate": (1 - lost_points / possible) if possible else None,
            "attempts": len(item_records), "lost": sum(r.lost for r in item_records),
            "bank_id": ref.bank_question_id if ref else None,
            "stem_html": _report_stem_html(infos[qid], info.question_text or info.stem_summary),
            "type_key": type_key or "",
            "type_display": node.display_name if node else "",
            "notice": "" if ref else "未关联题库：没有分步参考表达",
            "answer_html": _report_inline_math(info.canonical_answer or ""),
            "parts": parts, "errors_unplaced": [],
            "distribution": None, "blank_line": {"blank": 0, "review": 0},
            "crop_pool": [],
        }
        dist = qpage.get("answer_distribution")
        if dist and dist.get("groups"):
            oa = (option_state.get(parent) or option_state.get(qid) or {}).get("analysis") or {}
            groups = []
            for g in dist["groups"]:
                note = None
                if info.question_type in CHOICE_KINDS and not g.get("blank"):
                    letter = normalize_option_answer(str(g.get("answer") or ""))
                    raw = oa.get(letter) if letter else None
                    if raw is None:
                        raw = next((r for r in patterns.get(item["bank_id"] or -1, ())
                                    if r.get("trigger_kind") == "option"
                                    and str(r.get("trigger_value")) == letter), None)
                    if isinstance(raw, dict):
                        note = {"category": str(raw.get("category") or ""),
                                "pattern": str(raw.get("pattern") or ""),
                                "explanation": str(raw.get("explanation") or "")}
                groups.append({"answer": str(g.get("answer") or ""),
                               "answer_html": _report_inline_math(str(g.get("answer") or "（空白）")),
                               "count": len(g.get("student_ids") or ()),
                               "blank": bool(g.get("blank")), "note": note})
            item["distribution"] = {
                "correct": int(dist.get("correct") or 0), "total": int(dist.get("total") or 0),
                "answer_html": _report_inline_math(info.canonical_answer or ""), "groups": groups}
        attach_error_cards(item, {
            "qpage": qpage, "records": records, "label_of": lambda s: label_of.get(s, "作答样本"),
            "diag_entries": q_entries, "diag_students": diagnosis.students if diagnosis else {},
            "bank_patterns": patterns.get(item["bank_id"] or -1, ()),
            "evidence_points": (ref.evidence_points if ref else {}),
            "is_choice": info.question_type in CHOICE_KINDS,
            "has_distribution": bool(item["distribution"]),
            "option_analysis": (option_state.get(parent) or option_state.get(qid) or {}).get("analysis") or {}})
        # 题库解析内容：分析→思路(客观题 hint)、解答→分组讲解、点评→方法要点。
        tier_i = item_tier(item["rate"])
        item["_tier"] = tier_i
        bid = item.get("bank_id")
        row = bank_rows.get(int(bid)) if bid else None
        entry = solution.bank_entry(int(bid), row, bank_path, data_root,
                                    cache=bank_cache) if row else None
        res = solution.apply_item(
            item, is_obj=item["kind"] in CHOICE_KINDS | FILL_KINDS,
            entry=entry, labels=_labels_for(parent), ep=ep_map.get(qid),
            item_count=parent_counts.get(parent, 1), tier=tier_i)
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

    _finish(cards, order, bank_rows, data, diagnosis, option_state)
    deck = {"view": "chapter", "views": None, "cards": cards,
            "card_order": order, "data_level": None}
    deck["views"], deck["data_level"] = _views_and_level(cards, order, data, diagnosis, option_state)
    from .source import source_version
    meta = {"session_id": session_id, "class_name": class_name,
            "class_names": class_names, "title": data.session_name,
            "student_count": len(data.students),
            "source_version": source_version(db, reports_dir, data_root, bank_path, session_id)}
    return meta, deck, contents


def _finish(cards, order, bank_rows, data, diagnosis, option_state):
    """Card-level statistics, tiers, stems, answers and summaries."""
    for parent in order:
        card = cards[parent]
        items = card["items"]
        ids = {i["id"] for i in items}
        possible = sum(r.max_score for s in data.students for r in s.records
                       if r.question_id in ids)
        lost_points = sum(r.lost_points for s in data.students for r in s.records
                          if r.question_id in ids)
        card["rate"] = (1 - lost_points / possible) if possible else None
        card["of"] = len({s.student_id for s in data.students
                          if any(r.question_id in ids for r in s.records)})
        card["not_full"] = len({s.student_id for s in data.students
                                if any(r.question_id in ids and r.lost for r in s.records)})
        # 分档按小问得分率：≥60% 不讲、55–60% 略讲、<55% 精讲；无得分率按略讲。
        for i in items:
            i["_tier"] = item_tier(i["rate"])
        card["tier"] = max((i["_tier"] for i in items), key=lambda t: TIER_RANK[t]) \
            if items else "略讲"
        card["tier_estimated"] = all(i["rate"] is None for i in items)
        card["arranged"] = card["tier"] != "不讲"
        # 默认展开：不讲小问不展开；精讲卡只展开得分率最低的两问；略讲卡展开全部非不讲问。
        if card["tier"] == "精讲":
            cand = [i for i in items if i["_tier"] != "不讲"]
            cand.sort(key=lambda i: (i["rate"] is None,
                                     i["rate"] if i["rate"] is not None else 0.0))
            keep = {i["id"] for i in cand[:2]}
        elif card["tier"] == "略讲":
            keep = {i["id"] for i in items if i["_tier"] != "不讲"}
        else:
            keep = set()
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
        card["key_steps"] = sorted({t["key"] for i in items for part in i["parts"]
                                    for s in part["steps"] for t in s["keys"]})
        card["key_names"] = {t["key"]: t["name"] for i in items for part in i["parts"]
                             for s in part["steps"] for t in s["keys"]}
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


def _views_and_level(cards, order, data, diagnosis, option_state):
    """Chapter/paper block views and the data_level notices."""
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
        blocks.setdefault(key, {"id": key, "volume": volume, "title": title,
                                "cards": [], "possible": 0.0, "lost_points": 0.0})
        blocks[key]["cards"].append(parent)
        ids = {i["id"] for i in card["items"]}
        blocks[key]["possible"] += sum(r.max_score for s in data.students for r in s.records
                                       if r.question_id in ids)
        blocks[key]["lost_points"] += sum(r.lost_points for s in data.students for r in s.records
                                          if r.question_id in ids)
    dup = {t for t in {b["title"] for b in blocks.values()}
           if sum(b["title"] == t for b in blocks.values()) > 1}
    chapter = []
    for key, b in blocks.items():
        b["title"] = (b["volume"] + "·" + b["title"]) if b["title"] in dup and b["volume"] else b["title"]
        b["rate"] = (1 - b["lost_points"] / b["possible"]) if b["possible"] else None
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
    if not level["options"]:
        notices.append("上传客观题填涂表后可显示选项分布")
    if not level["step_records"] or not level["transcripts"] or not level["causes"]:
        notices.append("完成作答诊断（会调用模型）后可显示逐步失分和真实错解")
    if not level["scans"]:
        notices.append("本考试没有可显示的原卷作答截图")
    level["notices"] = notices
    return {"chapter": chapter, "paper": paper}, level
