"""Assemble the read-only lesson deck for one exam + class scope.

Reuses the proven read-only helpers from the v2 post-exam-review prototype.
Everything is read into memory; no model calls, no writes, no caching.
"""
from __future__ import annotations

import base64
import html
import re
import time
from dataclasses import replace

from live_data import sources, analysis, metadata, exams, DATA, BANK
from deck_errors import attach_error_cards

from backend.class_analysis import (
    ClassAnalysisStateStore, apply_answer_distribution, apply_cause_results,
    build_cause_inputs, known_cause_patterns,
)
from backend.config_generation.contract import iter_effective_rubric_item_refs
from backend.error_patterns import normalize_option_answer
from backend.media.service import ReviewMediaService
from backend.reporting.analysis_report_exporter import (
    _report_inline_math, _report_linear_tex, _report_stem_html,
    build_class_page_data,
)
from backend.score_import.context import is_import_session_data_root
from backend.session_analysis import enrich_personal_questions, parent_question_id
from backend.step_diagnosis import build_session_step_diagnosis
from integration.question_tag_projection_service import QuestionTagProjectionService
from question_bank.current_knowledge import CurrentKnowledgeResolver
from question_bank.question_types import is_type_key
from backend.question_id_contract import question_id_coordinates

CHOICE_KINDS = {"choice", "single_choice", "multi_choice", "multiple_choice"}
FILL_KINDS = {"fill_blank", "direct_answer", "judgement", "true_false"}
DEFAULT_SESSION = 5
UNLINKED_BLOCK = "未关联题型"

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
    if not ref:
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


def _steps_for_item(info, ref, rubric_item, diag_entries):
    """Deck steps per settled rules; each step keeps evidence_point_ids for matching.

    prompt_html is a neutral, editable question so no answer leaks before the
    teacher reveals it; task_html carries the joinable point targets shown only
    inside the result stage."""
    steps = []
    if info.question_type in CHOICE_KINDS | FILL_KINDS:
        ref_step = (ref.steps or [{}])[0] if ref else {}
        eps = [str(p) for p in ref_step.get("evidence_point_ids") or ()]
        first = ref.evidence_points.get(eps[0]) if ref and eps else None
        hint = str((first or {}).get("justification") or "")
        targets = "；".join(str(ref.evidence_points[p].get("target") or "")
                          for p in eps if ref and p in ref.evidence_points)
        steps.append({"id": str(ref_step.get("step_id") or "step-1"),
                      "evidence_point_ids": eps, "part_no": 1,
                      "prompt_html": "先说出答案，再说理由。",
                      "task_html": _report_inline_math(targets) if targets else "",
                      "hint_html": _report_inline_math(hint) if hint else "",
                      "results_html": [_display_math(info.canonical_answer)] if info.canonical_answer else []})
        return steps
    if ref and ref.steps:
        for st in ref.steps:
            eps = [str(p) for p in st.get("evidence_point_ids") or ()]
            m = re.match(r"part-(\d+)-", eps[0]) if eps else None
            targets = "；".join(str(ref.evidence_points[p].get("target") or "")
                              for p in eps if p in ref.evidence_points)
            justs = "；".join(str(ref.evidence_points[p].get("justification") or "")
                             for p in eps if p in ref.evidence_points)
            steps.append({"id": str(st.get("step_id") or ""),
                          "evidence_point_ids": eps,
                          "part_no": int(m.group(1)) if m else 1,
                          "prompt_html": "",
                          "task_html": _report_inline_math(targets) if targets else "",
                          "hint_html": _report_inline_math(justs) if justs else "",
                          "results_html": [_display_math(ref.evidence_points[p].get("answer_anchor"))
                                           for p in eps if p in ref.evidence_points
                                           and str(ref.evidence_points[p].get("answer_anchor") or "").strip()]})
    else:
        for st in (rubric_item.get("steps") or []):
            steps.append({"id": str(st.get("step_id") or ""),
                          "evidence_point_ids": [], "part_no": 1,
                          "prompt_html": "",
                          "task_html": _report_inline_math(
                              st.get("core_goal") or st.get("description") or st.get("evidence") or ""),
                          "hint_html": "", "results_html": []})
    seen_parts = set()
    for s in steps:
        s["prompt_html"] = ("这一问从哪里入手？" if s["part_no"] not in seen_parts
                            else "下一步做什么？")
        seen_parts.add(s["part_no"])
    return steps


def build_deck(session_id=None, class_name=""):
    t0 = time.perf_counter()
    with sources() as (gc, bc, repos):
        choices = exams(gc)
        valid = {int(e["id"]) for e in choices}
        sid = int(session_id) if session_id and int(session_id) in valid else \
            (DEFAULT_SESSION if DEFAULT_SESSION in valid else (choices[0]["id"] if choices else None))
        if sid is None:
            return {"exams": [], "views": {"chapter": [], "paper": []}, "cards": {}, "writes": 0}
        data, classes = analysis(repos, sid, class_name)
        full, _ = analysis(repos, sid, "")
        label_of = {s.student_id: f"作答样本 {i + 1:02d}" for i, s in enumerate(full.students)}

        resolver = CurrentKnowledgeResolver.from_active_database(BANK)
        projection = QuestionTagProjectionService(
            BANK, external_connection=bc, data_root=DATA
        ).project_session(grading_session_id=sid, rubric=data.rubric)
        refs = {x.item_ref: x for x in projection.items}
        diagnosis = build_session_step_diagnosis(
            repos, sid, student_ids=[s.student_id for s in data.students],
            include_patterns=False, question_bank_path=BANK)

        store = ClassAnalysisStateStore(DATA / "reports")
        state = store.load(sid)
        inputs = build_cause_inputs(data, known_patterns=known_cause_patterns(store, BANK, sid))
        page = build_class_page_data(data)
        apply_cause_results(page, data, inputs, state, session_id=sid,
                            question_bank_path=BANK,
                            option_only=is_import_session_data_root(DATA, sid))
        apply_answer_distribution(page, data, state)
        pages = {q["question_id"]: q for q in page["questions"]}
        option_state = ((state or {}).get("option_analysis") or {})

        data_copy = replace(data, questions=[replace(q, reference_images=[]) for q in data.questions])
        enrich_personal_questions(repos, data_copy, DATA, include_images=True, include_markup=True)
        infos = {q.question_id: q for q in data_copy.questions}

        details = {(int(r["result_id"]), str(r["question_id"])): int(r["detail_id"])
                   for r in gc.execute(
                "SELECT d.result_id,d.question_id,MAX(d.id) AS detail_id FROM session_details d "
                "JOIN session_results r ON r.id=d.result_id WHERE r.session_id=? "
                "GROUP BY d.result_id,d.question_id", (sid,))}
        bank_ids = sorted({x.bank_question_id for x in projection.items if x.bank_question_id})
        marks = ",".join("?" for _ in bank_ids) or "NULL"
        bank_rows = {int(r["id"]): dict(r) for r in bc.execute(
            f"SELECT id, reason, difficulty FROM questions WHERE id IN ({marks})", bank_ids)}
        patterns = {}
        for r in bc.execute(
                "SELECT id, question_id, category, pattern, explanation, trigger_kind, "
                "trigger_value, status, occurrences_json FROM question_error_patterns "
                f"WHERE question_id IN ({marks}) AND status IN ('candidate','confirmed') "
                "ORDER BY question_id, CASE status WHEN 'confirmed' THEN 0 ELSE 1 END, id",
                bank_ids):
            patterns.setdefault(int(r["question_id"]), []).append(dict(r))

        rubric_items = {qid: item for qid, _p, _q, item in iter_effective_rubric_item_refs(data.rubric)}
        meta = {m["id"]: m for m in metadata(data, projection, resolver, diagnosis)}

        cards, order = {}, []
        for info in data.questions:
            qid, parent = info.question_id, parent_question_id(info.question_id)
            m = meta.get(qid) or {}
            ref = refs.get(qid)
            qpage = pages.get(qid) or {}
            type_key = _type_key_of(ref, resolver)
            node = resolver.node(type_key) if type_key else None
            diag_entries = diagnosis.questions.get(qid) or []
            diag_by_step = {str(e.get("step_id")): e for e in diag_entries}
            records = {}
            for s in data.students:
                rec = next((r for r in s.records if r.question_id == qid), None)
                if rec is None:
                    continue
                detail = details.get((s.result_id, qid))
                records[s.student_id] = {
                    "score": rec.score, "max": rec.max_score, "lost": rec.lost,
                    "teacher": rec.teacher_confirmed, "answer": rec.student_answer,
                    "crop": (f"/api/crop?session={sid}&result={s.result_id}&detail={detail}"
                             if detail else None)}
            steps = _steps_for_item(info, ref, rubric_items.get(qid) or {}, diag_entries)
            for step in steps:
                entry = diag_by_step.get(step["id"])
                step["counts"] = _count_payload(entry)
                step["keys"] = (entry or {}).get("key_steps") or []
                names = "、".join(str(t.get("name") or "") for t in step["keys"] if t.get("name"))
                if names:
                    step["hint_html"] = "关键步骤：" + esc(names) + ("<br>" if step["hint_html"] else "") + step["hint_html"]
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
            q_fig, a_fig = _images(infos[qid], "question"), _images(infos[qid], "answer")
            item = {
                "id": qid, "label": _item_label(qid), "kind": info.question_type,
                "max": info.max_score, "rate": (1 - m["loss"]) if m.get("loss") is not None else None,
                "attempts": m.get("attempts") or 0, "lost": m.get("lost") or 0,
                "bank_id": m.get("bank_id"),
                "stem_html": _report_stem_html(infos[qid], info.question_text or info.stem_summary),
                "figures_q": q_fig, "figures_a": a_fig,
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
                            raw = next((r for r in patterns.get(m.get("bank_id") or -1, ())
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
                "diag_entries": diag_entries, "diag_students": diagnosis.students,
                "bank_patterns": patterns.get(m.get("bank_id") or -1, ()),
                "evidence_points": (ref.evidence_points if ref else {}),
                "is_choice": info.question_type in CHOICE_KINDS,
                "has_distribution": bool(item["distribution"]),
                "option_analysis": (option_state.get(parent) or option_state.get(qid) or {}).get("analysis") or {}})
            card = cards.get(parent)
            if card is None:
                card = cards[parent] = {
                    "id": parent, "label": str(_natural_number(parent)) if _natural_number(parent) < 10 ** 9 else parent,
                    "number": _natural_number(parent), "items": [], "arranged": True}
                order.append(parent)
            card["items"].append(item)
        head = {
            "session_id": sid, "title": data.session_name, "class_name": class_name or "",
            "students": len(data.students), "exams": choices, "classes": classes,
            "built_ms": round((time.perf_counter() - t0) * 1000), "model_calls": 0,
            "writes": gc.total_changes + bc.total_changes,
            "diagnosis": diagnosis, "data": data, "option_state": option_state}
    return _finish(cards, order, bank_rows, head)


def _finish(cards, order, bank_rows, head):
    """Card/block statistics, tiers, links, both orders, data_level."""
    data, diagnosis = head["data"], head["diagnosis"]
    for parent in order:
        card = cards[parent]
        items = card["items"]
        possible = sum(r.max_score for s in data.students for r in s.records
                       if r.question_id in {i["id"] for i in items})
        lost_points = sum(r.lost_points for s in data.students for r in s.records
                          if r.question_id in {i["id"] for i in items})
        card["rate"] = (1 - lost_points / possible) if possible else None
        ids = {i["id"] for i in items}
        card["of"] = len({s.student_id for s in data.students if any(r.question_id in ids for r in s.records)})
        card["not_full"] = len({s.student_id for s in data.students
                                if any(r.question_id in ids and r.lost for r in s.records)})
        rate = card["rate"]
        card["tier"] = ("不讲" if rate >= 0.70 else "略讲" if rate >= 0.50 else "精讲") \
            if rate is not None else "略讲"
        card["tier_estimated"] = rate is None
        card["arranged"] = card["tier"] != "不讲"
        stems, qfig, afig = [], [], []
        for i in items:
            if i["stem_html"] not in stems:
                stems.append(i["stem_html"])
            for f in i["figures_q"]:
                if f["src"] not in {x["src"] for x in qfig}:
                    qfig.append(f)
            afig.extend(i["figures_a"])
        card["stems"], card["figures_q"], card["figures_a"] = stems, qfig, afig
        multi = len(items) > 1
        card["answer_html"] = "".join(
            (f'<div class="ans-line"><b>{i["label"]}</b> {i["answer_html"]}</div>'
             if multi else f'<div class="ans-line">{i["answer_html"]}</div>')
            + "".join(f'<img class="ans-fig" src="{f["src"]}" alt="">' for f in i["figures_a"])
            for i in items)
        bank_id = next((i.get("bank_id") for i in items if i.get("bank_id")), None)
        card["summary_html"] = _report_inline_math(str(bank_rows[bank_id].get("reason") or "")) \
            if bank_id in bank_rows and bank_rows[bank_id].get("reason") else ""
        card["bank_id"] = bank_id
        typed = [i for i in items if i["type_key"]]
        main = max(typed, key=lambda i: i["max"]) if typed else None
        card["type_key"] = (main or {}).get("type_key") or ""
        card["type_display"] = (main or {}).get("type_display") or ""
        card["key_steps"] = sorted({t["key"] for i in items for part in i["parts"]
                                    for s in part["steps"] for t in s["keys"]})
        card["key_names"] = {t["key"]: t["name"] for i in items for part in i["parts"]
                             for s in part["steps"] for t in s["keys"]}
        card["kind"] = ("choice" if items[0]["kind"] in {"choice", "single_choice", "multi_choice",
                        "multiple_choice"} else "fill" if items[0]["kind"] in
                        {"fill_blank", "direct_answer", "judgement", "true_false"} else "solution")

    blocks = {}
    for parent in order:
        card = cards[parent]
        disp = card["type_display"]
        segs = disp.split("｜")
        if len(segs) >= 3:
            volume, chapter = segs[0], segs[1]
            key = volume + "｜" + chapter
            title = re.sub(r"\s+", "", re.sub(r"^第.+?章", "", chapter))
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

    # 编辑提示：共用关键步骤 / 同属题型，每卡至多 3 条。
    for parent in order:
        card, links = cards[parent], []
        for other_id in order:
            if other_id == parent or len(links) >= 3:
                continue
            other = cards[other_id]
            shared = next((k for k in card["key_steps"] if k in other["key_steps"]), None)
            if shared:
                links.append(f"与第{other['label']}题共用关键步骤：{card['key_names'].get(shared) or other['key_names'].get(shared) or shared}")
                continue
            if card["type_key"] and card["type_key"] == other["type_key"]:
                last = str(card["type_display"]).split("｜")[-1]
                links.append(f"与第{other['label']}题同属题型：{last}")
        card["links"] = links[:3]

    real = sum(1 for c in cards.values() for i in c["items"]
               for p in i["parts"] for s in p["steps"] for e in s["errors"] if not e["predicted"]) + \
        sum(1 for c in cards.values() for i in c["items"] for e in i["errors_unplaced"] if not e["predicted"])
    level = {
        "step_records": any(any((e.get("counts") or {}).values())
                            for es in diagnosis.questions.values() for e in es)
                       or any(c.get("availability") == "available"
                              for per in diagnosis.students.values() for c in per.values()),
        "transcripts": any(str(r.student_answer or "").strip()
                           for s in data.students for r in s.records),
        "causes": bool(real),
        "options": any(i["distribution"] for c in cards.values() for i in c["items"])
                   or bool(head.get("option_state")),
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
    head.update({"views": {"chapter": chapter, "paper": paper},
                 "cards": cards, "card_order": order, "data_level": level})
    return {k: v for k, v in head.items()
            if k not in {"data", "diagnosis", "option_state"}}


def crop_bytes(session_id, result_id, detail_id):
    with sources() as (_gc, _bc, repos):
        return ReviewMediaService(repos, data_root=DATA, exams_dir=DATA / "exams",
                                  templates_dir=DATA / "templates",
                                  enable_crop_cache=False).render_detail_crop(
                                      int(session_id), int(result_id), int(detail_id), outline=False)
