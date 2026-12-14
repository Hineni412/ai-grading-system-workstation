"""学情汇总与共性卡点：个人报告中的排名走势、本学期长期薄弱点与重点题型共性卡点。

掌握度按本场考试时间截取（见 session_analysis.enrich_personal_knowledge）。
1）成绩走势只画班级排名变化（倒置纵轴、第1名线、仅标名次与缺考，过滤未出分空场次）；
2）本学期长期薄弱点只列跨场多次失分项与近期见效项，省略表现稳定与都做对了的题型；
3）重点题型共性卡点按解答题逐点失分率与选填典型错法分别对照全班共性与孩子表现。
"""
from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from typing import Any

CELL_SYM = {"full": "✓", "part": "△", "zero": "✗"}
TRACK_LABEL = {
    "repeat": "同类题多次失分",
    "new": "这次新出现",
    "pending": "还没再考",
    "fixed": "最近一次做对",
}

def learning_portrait_html(views, session_id, *, online):
    """只内嵌学生自己的定位与班级汇总。题号和名称作为文本处理。"""
    from html import escape

    if not views:
        return ""
    payload = {}
    for key, view in views.items():
        payload[key] = {k: v for k, v in view.items() if k not in {"spectrum", "student_id", "timelines"}}
        payload[key]["timelines"] = [{
            "mechanism": line["mechanism"],
            "events": [{**{k: v for k, v in event.items() if k != "details"}, "count": len(event["details"])}
                       for event in line["events"]],
        } for line in view["timelines"]]
    encoded = escape(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), quote=True)
    toggle = (
        '<div class="lp-switch" role="group" aria-label="肖像范围">'
        '<button data-view="semester">本学期（截至本场）</button><button data-view="current">仅看本场</button></div>'
    ) if views["semester"]["session_count"] > 1 else ""
    return f"""<section class="card lp" data-views="{encoded}" data-current="{int(session_id)}" data-online="{int(online)}">
<div class="lp-head"><h2>数学学习肖像</h2>{toggle}<span class="lp-scope"></span></div>
<p class="lp-summary"></p>
<div class="lp-main"><div>
<svg viewBox="0 0 360 246" aria-label="数学学习达成率"></svg><div class="lp-scale"></div>
</div><div>
<div class="lp-legend"><span>达成率</span><span><i></i>个人</span><span><i></i>本班</span><span>差值</span></div>
<div class="lp-axes"></div></div></div>
<div class="lp-reference"></div>
<div class="lp-focus" aria-live="polite"></div><div class="lp-print"></div>
<details class="lp-states"><summary>未作答与原因未明的题目</summary><div></div></details></section>"""


PORTRAIT_CSS = """
.lp-head,.lp-switch,.lp-legend,.lp-reference,.lp-row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.lp-head,.lp-row{justify-content:space-between}.lp-head h2{margin:0}
.lp button{cursor:pointer;font:inherit;color:#414fb8;border:none;background:none;padding:5px 8px;border-radius:6px}
.lp button:hover,.lp button[aria-pressed=true]{background:#edf0ff;color:#3342b4}
.lp-switch{background:#f3f5f9;border-radius:8px;padding:3px;font-size:13px;gap:2px}
.lp-switch button[aria-pressed=true]{background:white;font-weight:650}
.lp-main{display:grid;grid-template-columns:minmax(0,1fr) minmax(319px,1.15fr);align-items:center;gap:12px}
.lp svg{display:block;width:100%;max-width:390px;margin:auto}
.lp svg text{fill:#44516b;font:13px sans-serif}.lp svg g[role]{cursor:pointer;outline:none}
.lp svg g[role]:focus-visible text{text-decoration:underline}
.lp svg g[role]:focus-visible circle:first-child{stroke:#3342b4;stroke-width:3}
.lp svg g[aria-pressed=true] text{fill:#4050c5;font-weight:bold}
.lp-legend{display:grid;text-align:right;gap:4px;padding:0 8px 4px}
.lp-scale{text-align:center;font-size:12px;color:#596881}
.lp svg .lp-tick{font-size:12px;paint-order:stroke;stroke:white;stroke-width:3px;pointer-events:none}
.lp-legend span:first-child{text-align:left}.lp-legend i{display:inline-block;width:20px;margin-right:4px;vertical-align:middle;border-top:2px solid #515ed2}
.lp-legend span:nth-child(3) i{border-top:2px dashed #8295b1}
.lp-legend,.lp-axes button{grid-template-columns:5.2em 1fr 1fr 4em}
.lp-axes{display:grid;gap:4px}.lp-axes button{display:grid;gap:4px;
text-align:right;align-items:center;font-size:13px;min-height:34px}.lp-axes button span:first-child{text-align:left}
.lp-legend,.lp-reference,.lp-axes span:not(:first-child),.lp small,.lp-states{color:#596881;font-size:12px}
.lp .lp-axes span.below{color:#ae3c25;font-weight:650}.lp .lp-axes span.above{color:#117550;font-weight:650}
.lp-focus h3{font-size:13px;margin:10px 0 4px}.lp-print div{break-inside:avoid}
.lp-reference,.lp-focus,.lp-print,.lp-states{border-top:1px solid #dfe5ef;margin-top:12px;padding-top:10px}
.lp-reference{column-gap:14px}.lp-row{margin-top:6px}.lp summary{cursor:pointer}
.lp-focus,.lp-print,.lp-scope{font-size:13px}.lp-scope,.lp-print{display:none}.lp-scope{color:#596881}
.lp:not(:has(.lp-switch)) .lp-scope{display:inline}
@media print{
 .lp{break-inside:avoid;print-color-adjust:exact}.lp .lp-switch,.lp .lp-focus,.lp .lp-states{display:none}
 .lp .lp-print,.lp .lp-scope{display:block}.lp .lp-main{grid-template-columns:46% 1fr}
 .lp .lp-axes button{font-size:11px;min-height:24px;padding:2px;background:none;color:#202e49}
}
/* ---- 成绩走势、长期薄弱点与共性卡点 ---- */
.v2-trend-wrap{margin-top:12px;padding-top:12px;border-top:1px solid var(--line)}
.v2-trend-head{display:flex;justify-content:space-between;align-items:baseline;margin-bottom:4px;gap:8px}
.v2-trend-title{font-size:13.5px;font-weight:700}
.v2-trend-box{width:100%;overflow:hidden}
.v2-trend-svg{display:block;max-width:100%}
.v2-wcard{border:1px solid var(--line);border-left:3px solid var(--bad);border-radius:10px;padding:10px 12px;background:#fff}
.v2-wcard.unsteady{border-left-color:var(--warn)}
.v2-whead{display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap}
.v2-wkind{font-size:11px;font-weight:600;border-radius:4px;padding:1px 6px;background:var(--bad-soft);color:var(--bad)}
.v2-wcard.unsteady .v2-wkind{background:var(--warn-soft);color:var(--warn)}
.v2-wname{font-size:14px;font-weight:700;flex:1 1 auto;min-width:140px}
.v2-wcnt{font-size:12px;font-weight:700;color:var(--bad);white-space:nowrap}
.v2-wcard.unsteady .v2-wcnt{color:var(--warn)}
.v2-wtrail{font-size:12.5px;color:var(--muted);margin-top:4px;line-height:1.5}
.v2-fixed-line{margin-top:10px;padding:8px 10px;border-radius:8px;background:var(--good-soft);
color:var(--good);font-size:13px;line-height:1.5}
.v2-ccard{border:1px solid var(--line);border-radius:10px;padding:11px 12px;background:#fcfdfe}
.v2-ctitle{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:7px}
.v2-ctitle b{font-size:14px}
.v2-crow{display:flex;align-items:baseline;gap:7px;font-size:13px;line-height:1.55;margin-top:4px}
.v2-cbadge{flex:none;font-size:11px;font-weight:600;border-radius:4px;padding:1px 6px}
.v2-cbadge.all{background:#e2e8f0;color:#334155}
.v2-cbadge.hit{background:var(--bad-soft);color:var(--bad)}
.v2-cbadge.basic{background:var(--warn-soft);color:var(--warn)}
.v2-cbadge.passed{background:var(--good-soft);color:var(--good)}
@media print{
.v2-wcard,.v2-ccard{break-inside:avoid}
.v2-wkind,.v2-cbadge,.v2-fixed-line{-webkit-print-color-adjust:exact;print-color-adjust:exact}
}
"""

_CN_NUMERALS = {"零": 0, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
                "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _num(value: Any) -> float | None:
    try:
        v = float(value)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _parse_cn_num(raw: str) -> str:
    if raw.isdigit():
        return str(int(raw))
    if raw in _CN_NUMERALS:
        return str(_CN_NUMERALS[raw])
    if raw.startswith("十"):
        tail = _CN_NUMERALS.get(raw[1:], 0) if len(raw) > 1 else 0
        return str(10 + tail)
    if len(raw) >= 2 and raw[1] == "十" and raw[0] in _CN_NUMERALS:
        tens = _CN_NUMERALS[raw[0]] * 10
        ones = _CN_NUMERALS.get(raw[2:], 0) if len(raw) > 2 else 0
        return str(tens + ones)
    return raw


def short_week_label(name: Any) -> str:
    """第14周学情反馈 / 第十周测试 → 14周 / 10周；其它场次取前5字。"""
    text = str(name or "").strip()
    m = re.match(r"^第([0-9一二三四五六七八九十]+)周", text)
    if m:
        return f"{_parse_cn_num(m.group(1))}周"
    return text[:5] if len(text) > 5 else text


def read_student_key_steps(
    bank_path: Any,
    volume_id: str,
    student_id: int,
) -> dict[str, Any]:
    """只读读取后台已发布的个人卡点链路（student-key-steps:{id}）；缺失或未发布返回空字典。"""
    from pathlib import Path
    import pickle
    import sqlite3

    path = Path(bank_path) if bank_path else None
    vol = str(volume_id or "").strip()
    if path is None or not vol or not path.is_file():
        return {}
    try:
        from integration.semester_mastery_store import SemesterMasteryStore

        res = SemesterMasteryStore(path).read_response(
            vol, f"student-key-steps:{int(student_id)}", "", allow_stale=True,
        )
        if not res:
            return {}
        data = pickle.loads(res[0][0])
        return data if isinstance(data, dict) else {}
    except (OSError, sqlite3.Error, ValueError, TypeError, pickle.PickleError):
        return {}


def clean_student_history(history: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """过滤未出分的空场次（如尚未导入成绩的空壳考试），避免混入趋势和基数。"""
    out: list[dict[str, Any]] = []
    for entry in history or []:
        if not isinstance(entry, dict):
            continue
        full = _num(entry.get("full"))
        if full is None or full <= 0:
            continue
        if entry.get("score") is None and entry.get("avg") is None:
            continue
        out.append(entry)
    return out


def rank_trend_html(history: list[dict[str, Any]] | None) -> str:
    """只展示班级排名的走势块；有效排名不足2场时省略。"""
    clean = clean_student_history(history)
    ranked_count = sum(1 for e in clean if e.get("rank") is not None)
    if ranked_count < 2:
        return ""
    from backend.session_analysis import esc

    trend = [
        {
            "short": short_week_label(e.get("name")),
            "rank": e.get("rank"),
            "present": e.get("present"),
            "missed": e.get("score") is None,
        }
        for e in clean
    ]
    trend_json = esc(json.dumps(trend, ensure_ascii=False))
    return (
        '<div class="v2-trend-wrap">'
        f'<div class="v2-trend-head"><span class="v2-trend-title">本学期班级排名走势（{len(clean)}场）</span>'
        '<span class="v2-sub">越靠上名次越前</span></div>'
        f'<div class="v2-trend-box" data-trend="{trend_json}"></div></div>'
    )


def _state(tier: Any, obs: int, full: int) -> str:
    if tier == "stable":
        return "stable"
    if obs >= 1 and full == obs:
        return "allright"
    if tier == "weak" and obs:
        return "weak"
    if tier == "unsteady" and obs:
        return "unsteady"
    return "watch"


def _clean_label(name: Any) -> str:
    leaf = str(name or "").split("｜")[-1].split("|")[-1]
    return re.sub(r"^(?:技能|题型|知识点)[·・：:]\s*", "", leaf).strip()


def _lineage(catalog: dict[str, dict], key: str) -> tuple[str, str]:
    chapter = section = ""
    cursor, seen = catalog.get(key) or {}, set()
    while cursor and str(cursor.get("knowledge_key")) not in seen:
        seen.add(str(cursor.get("knowledge_key")))
        if cursor.get("node_kind") == "chapter":
            chapter = str(cursor["knowledge_point"]).split("｜")[-1].split("|")[-1]
        elif cursor.get("node_kind") == "section":
            section = str(cursor["knowledge_point"]).split("｜")[-1].split("|")[-1]
        cursor = catalog.get(str(cursor.get("parent_knowledge_key") or ""), {})
    return chapter, section


def build_portrait_view(data, student, history):
    """本学期截至本场的汇总；有成绩的考试少于两场时不显示。"""
    clean = clean_student_history(history)
    sessions = [e for e in clean if e.get("score") is not None]
    if len(sessions) < 2:
        return None
    mastery = getattr(student, "portrait_mastery", None) or {}
    catalog = {str(i.get("knowledge_key")): i
               for i in data.knowledge_structure.get("catalog", [])}
    name_by_sid = {int(e["session_id"]): str(e.get("name") or "") for e in sessions}
    targets: list[dict[str, Any]] = []
    for item in data.knowledge_structure.get("catalog", []):
        key = str(item.get("knowledge_key"))
        m = mastery.get(key)
        if m is None:
            continue
        chapter, section = _lineage(catalog, key)
        if not chapter:
            continue
        obs = int(m.get("observation_count") or 0)
        full = int(m.get("full_correct_count") or 0)
        targets.append({"key": key, "label": _clean_label(item.get("knowledge_point")),
                        "chapter": chapter, "section": section, "obs": obs, "full": full,
                        "trend": m.get("recent_trend"),
                        "state": _state(m.get("tier"), obs, full)})
    if not targets:
        return None
    counts: dict[str, int] = {}
    for t in targets:
        counts[t["state"]] = counts.get(t["state"], 0) + 1
    by_chapter: dict[str, dict] = {}
    for t in targets:
        by_chapter.setdefault(t["chapter"], {}).setdefault(t["section"], []).append(t)
    chapters = [{"chapter": chapter,
                 "sections": [{"section": s, "targets": ts}
                              for s, ts in sec_map.items()]}
                for chapter, sec_map in by_chapter.items()]

    scored_ids = [int(e["session_id"]) for e in sessions]
    scored_set = set(scored_ids)
    current_sid = int(data.session_id)
    track: dict[str, dict[str, Any]] = {}
    for t in targets:
        refs = (student.knowledge_mastery.get(t["key"]) or {}) \
            .get("source_question_refs") or []
        by_sess, seen = {}, set()
        for ref in refs:
            try:
                rsid = int(ref.get("session_id") or 0)
            except (TypeError, ValueError):
                continue
            qid = str(ref.get("question_id") or "")
            if rsid not in scored_set or (rsid, qid) in seen:
                continue
            seen.add((rsid, qid))
            by_sess.setdefault(rsid, []).append(ref)
        cells = []
        for esid in scored_ids:
            rs = by_sess.get(esid, [])
            qs = [{"q": str(r.get("question_id") or ""),
                   "score": r.get("score_awarded"),
                   "full": r.get("full_score")} for r in rs]
            if not rs:
                cells.append({"sid": esid, "state": "none", "qs": []})
                continue
            pairs = [(_num(r.get("score_awarded")), _num(r.get("full_score")))
                     for r in rs]
            if all(p[0] is not None and p[1] and p[1] > 0 and p[0] >= p[1]
                   for p in pairs):
                state = "full"
            elif all(p[0] is not None and p[0] == 0 for p in pairs):
                state = "zero"
            else:
                state = "part"
            cells.append({"sid": esid, "state": state, "qs": qs})
        if not any(c["state"] in ("part", "zero") for c in cells):
            continue
        last = max((i for i, c in enumerate(cells) if c["state"] != "none"),
                   default=None)
        n_loss = sum(1 for c in cells if c["state"] in ("part", "zero"))
        if cells[last]["state"] == "full":
            status = "fixed"
        elif n_loss >= 2:
            status = "repeat"
        elif cells[last]["sid"] == current_sid:
            status = "new"
        else:
            status = "pending"
        track[t["key"]] = {"status": status, "cells": cells}

    return {
        "n_sessions": len(sessions),
        "session_name": str(data.session_name),
        "target_label": {"type": "题型", "mixed": "训练目标"}.get(
            data.knowledge_structure.get("target_kind"), "知识点"),
        "counts": counts, "targets": targets, "chapters": chapters,
        "exams": [{"sid": sid, "short": short_week_label(name_by_sid[sid])}
                  for sid in scored_ids],
        "current_sid": current_sid,
        "track": track,
    }


def _trail_text(cells: list[dict[str, Any]], exams: list[dict[str, Any]],
                status: str) -> str:
    """「第二周 ✗ → 第三周 ✗ · 同类题多次失分」式的一行历次轨迹。"""
    marks: list[tuple[str, bool]] = []
    for i, c in enumerate(cells):
        name = exams[i]["short"] if i < len(exams) else ""
        if c["state"] == "none":
            marks.append((f"{name}没考", False))
        else:
            marks.append((f"{name} {CELL_SYM[c['state']]}", True))
    text = ""
    for i, (part, arrow) in enumerate(marks):
        if i:
            text += " → " if arrow and marks[i - 1][1] else " · "
        text += part
    if status != "pending" and status in TRACK_LABEL:
        text += f" · {TRACK_LABEL[status]}"
    return text


def question_pill_html(qid: str, rec_by_qid: dict[str, Any], ctx_ids: list[str]) -> str:
    """可点题号小片：按作答状态着色，点击打开题目详情抽屉并在 ctx_ids 间翻题。"""
    from backend.reporting.analysis_report_exporter import _question_display_label
    from backend.session_analysis import esc, fmt_num, student_cell_status

    rec = rec_by_qid.get(qid)
    status = student_cell_status(rec) if rec is not None else "blank"
    score_str = f" {fmt_num(rec.score)}/{fmt_num(rec.max_score)}" if rec is not None else ""
    label = _question_display_label(qid)
    return (
        f'<button type="button" class="v2-qpill {status}" data-open-q="{esc(qid)}" '
        f'data-open-ctx="{esc(",".join(ctx_ids))}" aria-label="查看{esc(label)}原卷与解答">'
        f'{esc(label)}{score_str}</button>'
    )


def long_term_weakness_card_html(
    view: dict | None,
    key_steps: dict | None = None,
    history: list[dict[str, Any]] | None = None,
    *,
    student=None,
    current_sid: int = 0,
) -> str:
    """第3屏：本学期长期薄弱点（跨场多次失分 + 近期见效；不展示表现稳定/都做对了）。"""
    clean = clean_student_history(history)
    scored = [e for e in clean if e.get("score") is not None]
    allowed_sids = {int(e["session_id"]) for e in scored}
    if len(allowed_sids) < 2:
        return ""
    if view is None and not (key_steps or {}).get("repeated"):
        return ""
    from backend.session_analysis import esc

    cur_sid = int(current_sid or (view.get("current_sid") if view else 0) or 0)
    rec_by_qid = (
        {r.question_id: r for r in student.records if r.max_score > 0}
        if student is not None else {}
    )
    items: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    for r in (key_steps or {}).get("repeated") or []:
        raw_items = [
            it for it in (r.get("items") or [])
            if int(it.get("session_id") or 0) in allowed_sids
        ]
        attempt_sids = {int(it["session_id"]) for it in raw_items}
        if len(attempt_sids) < 2:
            continue
        name = _clean_label(r.get("name"))
        key = str(r.get("key") or "")
        if not name or key in seen_keys:
            continue
        sessions: list[str] = []
        cur_qids: list[str] = []
        for it in raw_items:
            w = short_week_label(it.get("session_name") or "")
            if w and w not in sessions:
                sessions.append(w)
            if cur_sid and int(it.get("session_id") or 0) == cur_sid:
                qid = str(it.get("question_id") or "")
                if qid and qid in rec_by_qid and qid not in cur_qids:
                    cur_qids.append(qid)
        items.append({
            "priority": (0, -len(attempt_sids), -len(raw_items)),
            "kind": "步骤卡点",
            "tone": "weak",
            "name": name,
            "badge": f"{len(attempt_sids)} 场 · {len(raw_items)} 个小问失分",
            "trail": f"涉及 {'、'.join(sessions[:4])} · 解答步骤独立失分",
            "qids": cur_qids,
        })
        seen_keys.add(key)

    fixed_names: list[str] = []
    if view:
        track = view.get("track") or {}
        exams = [{"short": short_week_label(e.get("short") or "")} for e in (view.get("exams") or [])]
        for chap in view.get("chapters") or []:
            for sec in chap.get("sections") or []:
                for t in sec.get("targets") or []:
                    st = t["state"]
                    tr = track.get(t["key"])
                    tr_status = (tr or {}).get("status")
                    if tr_status == "fixed" and t["label"] not in fixed_names:
                        fixed_names.append(t["label"])
                    if tr_status != "repeat" or st not in ("weak", "unsteady") or t["key"] in seen_keys:
                        continue
                    cur_cell = next(
                        (c for c in (tr or {}).get("cells") or []
                         if c["sid"] == cur_sid and c["state"] in ("part", "zero")),
                        None,
                    )
                    cur_qids = [
                        str(q["q"]) for q in ((cur_cell or {}).get("qs") or [])
                        if str(q["q"]) in rec_by_qid
                    ]
                    loss_count = sum(c["state"] in ("part", "zero") for c in tr["cells"])
                    items.append({
                        "priority": (1 if st == "weak" else 2, -loss_count, -t["obs"]),
                        "kind": "薄弱题型" if st == "weak" else "还不稳题型",
                        "tone": "weak" if st == "weak" else "unsteady",
                        "name": t["label"],
                        "badge": f"{loss_count} 场失分",
                        "trail": _trail_text(tr["cells"], exams, tr_status),
                        "qids": cur_qids,
                    })
                    seen_keys.add(t["key"])

    items.sort(key=lambda x: x["priority"])
    if not items and not fixed_names:
        return ""
    top3, extra = items[:3], items[3:]

    def wcard_html(it: dict[str, Any]) -> str:
        cls = " unsteady" if it["tone"] == "unsteady" else ""
        pills = (
            f'<div class="v2-qpills">{"".join(question_pill_html(q, rec_by_qid, it["qids"]) for q in it["qids"])}</div>'
            if it["qids"] and rec_by_qid else ""
        )
        return (
            f'<div class="v2-wcard{cls}"><div class="v2-whead">'
            f'<span class="v2-wkind">{esc(it["kind"])}</span>'
            f'<span class="v2-wname">{esc(it["name"])}</span>'
            f'<span class="v2-wcnt">{esc(it["badge"])}</span></div>'
            f'<div class="v2-wtrail">{esc(it["trail"])}</div>{pills}</div>'
        )

    top_html = (
        "".join(wcard_html(it) for it in top3)
        or '<div class="v2-mini-note">本学期暂未发现跨场反复薄弱项。</div>'
    )
    extra_html = ""
    if extra:
        extra_html = (
            f'<details class="v2-fold"><summary>展开其余 {len(extra)} 项待巩固内容</summary>'
            f'<div class="v2-fold-body">{"".join(wcard_html(it) for it in extra)}</div></details>'
        )
    fixed_html = (
        f'<div class="v2-fixed-line">↑ 近期巩固见效：{"、".join(esc(n) for n in fixed_names[:3])}'
        '（此前失分，最近一次已全对）</div>'
        if fixed_names else ""
    )
    return (
        '<div class="card">'
        '<div class="v2-card-head"><h2>本学期长期薄弱点</h2>'
        '<span class="v2-sub">仅列跨场多次失分 · 单次失分不混入</span></div>'
        f'<div class="v2-list">{top_html}</div>{fixed_html}{extra_html}</div>'
    )


def _question_type_group(tags: list[dict[str, Any]]) -> tuple[str, str] | None:
    for preferred_kind in ("type", "skill", "knowledge", ""):
        for tag in tags:
            kind = str(tag.get("target_kind") or "")
            if kind != preferred_kind:
                continue
            path = str(tag.get("path") or tag.get("label") or "")
            key = str(tag.get("stable_key") or path)
            label = _clean_label(tag.get("label") or path)
            if key and label:
                return key, label
    return None


def _common_step(class_step_diagnosis, qids: list[str]):
    """同一关键步骤只计算当前题组，分母为有明确达成或独立失分的学生。"""
    skills = defaultdict(lambda: {"met": set(), "independent": set()})
    labels = {}
    for sid, questions in class_step_diagnosis.students.items():
        for qid in qids:
            for step in questions.get(qid, {}).get("steps", []):
                state = step["state"]
                if state not in ("met", "independent"):
                    continue
                for target in step["key_steps"]:
                    key = target["key"]
                    labels[key] = target["name"]
                    skills[key][state].add(sid)
    candidates = []
    for key, states in skills.items():
        failed = states["independent"]
        met = states["met"]
        observed = len(met | failed)
        if len(failed) >= 2 and observed >= 3:
            candidates.append((len(failed) / observed, len(failed), key, observed, failed, met))
    if not candidates:
        return None
    ratio, count, key, observed, failed, met = max(candidates, key=lambda row: row[:3])
    return f"解答步骤「{labels[key]}」本班 {count}/{observed} 人独立失分", ratio, failed, met


def _student_type_comparison(
    qids: list[str], rec_by_qid: dict[str, Any], *, same_bottleneck: bool, passed_bottleneck: bool,
) -> tuple[str, str, str]:
    from backend.reporting.analysis_report_exporter import _personal_work_status
    from backend.session_analysis import fmt_num

    recs = [rec_by_qid[q] for q in qids if q in rec_by_qid]
    if not recs:
        return "basic", "证据不足", "本场该题型暂无可核对得分。"
    score_sum = sum(r.score for r in recs)
    max_sum = sum(r.max_score for r in recs)
    points = f"该题型得 {fmt_num(score_sum)}/{fmt_num(max_sum)} 分。"
    if len(recs) == len(qids) and all(_personal_work_status(r) == "blank" for r in recs):
        return "basic", "尚未作答", points
    if same_bottleneck and passed_bottleneck:
        return "basic", "部分跨过", points
    if same_bottleneck:
        return "hit", "同样卡点", points
    if passed_bottleneck or (len(recs) == len(qids) and all(not r.lost for r in recs)):
        return "passed", "已跨过共性卡点", points
    return "basic", "本次表现", points


def common_bottlenecks_card_html(
    data,
    student,
    class_step_diagnosis=None,
    error_state: dict[str, Any] | None = None,
    error_map: dict[str, list[dict[str, Any]]] | None = None,
) -> str:
    """第4屏：本卷重点题型的全班共性卡点 vs 孩子表现（解答看逐点失分率，选填看共性错法/失分人数）。"""
    from backend.session_analysis import esc
    from backend.reporting.analysis_report_exporter import _objective_question, _report_inline_math, _wrong_way_text

    backfill = getattr(data, "knowledge_backfill", None) or {}
    if not backfill or len(data.students) < 3:
        return ""
    class_student_ids = {int(s.student_id) for s in data.students}
    class_n = len(class_student_ids)
    info_by_qid = {q.question_id: q for q in data.questions if q.max_score > 0}
    rec_by_qid = {r.question_id: r for r in student.records if r.max_score > 0}

    grouped: dict[tuple[str, str], list[str]] = {}
    for qid in info_by_qid:
        if target := _question_type_group(backfill.get(qid) or []):
            grouped.setdefault(target, []).append(qid)
    if not grouped:
        return ""

    error_records = (error_state or {}).get("error_records") or {}
    lost_students_by_question = defaultdict(set)
    for peer in data.students:
        for record in peer.records:
            if record.lost:
                lost_students_by_question[record.question_id].add(peer.student_id)
    candidates: list[dict[str, Any]] = []

    for (_key, tname), qids in grouped.items():
        objective = [qid for qid in qids if _objective_question(info_by_qid[qid])]
        subjective = [qid for qid in qids if qid not in objective]
        step = _common_step(class_step_diagnosis, subjective) if class_step_diagnosis and subjective else None
        same_students, passed_students = set(), set()
        if step:
            class_common, ratio, same_students, passed_students = step
        elif objective:
            pattern_students = defaultdict(set)
            for qid in objective:
                for row in (error_records.get(qid) or {}).get("records") or []:
                    sid = int(row.get("student_id") or 0)
                    if sid in lost_students_by_question[qid] and row.get("kind") != "response_state" and row.get("pattern"):
                        pattern_students[_wrong_way_text(row)].add(sid)
            pattern, same_students = max(pattern_students.items(), key=lambda pair: len(pair[1]), default=("", set()))
            if pattern and len(same_students) >= 2:
                ratio = len(same_students) / class_n
                class_common = f"选填常见错法「{pattern}」（本班 {len(same_students)}/{class_n} 人）"
            else:
                lost = set().union(*(lost_students_by_question[qid] for qid in objective))
                if len(lost) < max(3, math.ceil(class_n * 0.25)):
                    continue
                same_students = set()
                ratio = len(lost) / class_n
                class_common = f"本班 {len(lost)}/{class_n} 人在此题型的选填题失分"
        else:
            continue

        st_status, st_label, st_text = _student_type_comparison(
            qids, rec_by_qid,
            same_bottleneck=student.student_id in same_students,
            passed_bottleneck=student.student_id in passed_students,
        )
        student_lost = any(r.lost for q in qids if (r := rec_by_qid.get(q)) is not None)
        if error_map and student_lost:
            own_errs = [
                _wrong_way_text(row) for q in qids for row in (error_map.get(q) or [])
                if row.get("kind") != "response_state" and _wrong_way_text(row)
            ]
            if own_errs:
                st_text += f"主要卡在「{own_errs[0]}」。"
        candidates.append({
            "type_name": tname,
            "qids": qids,
            "class_common": class_common,
            "student_status": st_status,
            "student_label": st_label,
            "student_text": st_text,
            "priority": ratio * (1.25 if student_lost else 0.9),
        })

    if not candidates:
        return ""
    candidates.sort(key=lambda c: (-c["priority"], c["type_name"]))
    cards = []
    for cb in candidates[:3]:
        qids = cb["qids"]
        pills = "".join(question_pill_html(q, rec_by_qid, qids) for q in qids if q in rec_by_qid)
        cards.append(
            f'<div class="v2-ccard"><div class="v2-ctitle"><b>{esc(cb["type_name"])}</b></div>'
            f'<div class="v2-crow"><span class="v2-cbadge all">全班共性</span><div>{_report_inline_math(cb["class_common"])}</div></div>'
            f'<div class="v2-crow"><span class="v2-cbadge {esc(cb["student_status"])}">{esc(cb["student_label"])}</span>'
            f'<div>{_report_inline_math(cb["student_text"])}</div></div>'
            + (f'<div class="v2-qpills">{pills}</div>' if pills else "")
            + '</div>'
        )
    return (
        '<div class="card">'
        '<div class="v2-card-head"><h2>重点题型共性卡点</h2>'
        '<span class="v2-sub">全班高频卡点与孩子表现</span></div>'
        f'<div class="v2-list">{"".join(cards)}</div></div>'
    )


PORTRAIT_JS = """
(function(){
  const root = document.querySelector('.lp[data-views]');
  if (!root) return;
  const views = JSON.parse(root.dataset.views);
  const get = sel => root.querySelector(sel);
  const add = (parent, tag, text) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    parent.append(el);
    return el;
  };
  const score = (d, peer=false) => (peer ? d.class_sufficient : d.sufficient)
    ? (peer ? d.class_score : d.score) + '%' : '暂未充分考查';
  const svg = get('svg');
  const draw = (parent, tag, attrs) => {
    const e = document.createElementNS(svg.namespaceURI, tag);
    for (const [k,v] of Object.entries(attrs)) e.setAttribute(k,v);
    parent.append(e);
    return e;
  };
  const pos = (i, r) => [180 + r*Math.sin(i*Math.PI/3),123 - r*Math.cos(i*Math.PI/3)];
  let view;
  function radar(ds) {
    svg.replaceChildren();
    const start=view.scale_start, radius=n=>90*(n-start)/(100-start);
    get('.lp-scale').textContent='刻度 '+start+'%–100%';
    const grid = '#dbe3ef', ink = '#515ed2', peer = '#8295b1';
    const line = ([x1,y1],[x2,y2],stroke,width=1,dash='none') =>
      draw(svg,'line',{x1,y1,x2,y2,stroke,'stroke-width':width,'stroke-dasharray':dash});
    for (const r of [90,67.5,45,22.5]) {
      draw(svg,'polygon',{points:ds.map((_,i)=>pos(i,r).join(',')).join(' '),fill:'none',stroke:grid});
    }
    ds.forEach((_,i)=>line(pos(i,0),pos(i,90),grid));
    for (const isPeer of [false,true]) {
      const points = ds.map((d,i)=>(isPeer?d.class_sufficient:d.sufficient)
        ? pos(i,radius(isPeer?d.class_score:d.score)) : null);
      points.forEach((p,i)=>{
        const next = points[(i+1)%6];
        if (p && next) line(p,next,isPeer?peer:ink,isPeer?1.6:2.5,isPeer?'5 4':'none');
        if (p && isPeer) draw(svg,'circle',{cx:p[0],cy:p[1],r:2.5,fill:peer});
      });
    }
    [start,(100+start)/2,100].forEach((n,i)=>{
      draw(svg,'text',{class:'lp-tick',x:173,y:127-i*45,'text-anchor':'end'}).textContent=n+'%';
    });
    ds.forEach((d,i)=>{
      const g = draw(svg,'g',{role:'button',tabindex:0,'data-axis':i,'aria-label':d.dimension+' '+score(d)});
      const [cx,cy] = pos(i,d.sufficient ? radius(d.score) : 90);
      const [x,y] = pos(i,i%3 ? 110 : 108);
      draw(g,'circle',{cx,cy,r:4,fill:d.sufficient?ink:'white',stroke:d.sufficient?ink:peer,
                        'stroke-dasharray':d.sufficient?'none':'2 2'});
      draw(g,'circle',{cx,cy,r:13,fill:'transparent'});
      draw(g,'text',{x,y:y+4,'text-anchor':i%3===0?'middle':i<3?'start':'end'}).textContent=d.dimension;
      g.addEventListener('keydown',e=>{
        if (e.key==='Enter'||e.key===' ') {e.preventDefault(); focus(i);}
      });
    });
  }
  function question(parent,e,title) {
    const item=add(parent,'div');
    const current=e.session_id===Number(root.dataset.current);
    const label=(current?'本场':e.session_name)+' · '+e.question_id;
    if (root.dataset.online==='1') {
      const link=add(item,'button',label+' · 原卷');
      link.className='mechanism-evidence';
      Object.assign(link.dataset,{sid:e.session_id,questionId:e.question_id,label:title});
    } else if (!current) add(item,'span',label+' ');
    if (current) add(item,'button',root.dataset.online==='1'?'报告详情':label+' · 详情').dataset.openQ=e.question_id;
    return item;
  }
  function events(parent,lines,states=false) {
    for (const line of lines) {
      const row=add(parent,'div');
      row.className='lp-row';
      add(row,'strong',line.mechanism+' · '+line.events.reduce((n,e)=>n+e.count,0)+' 次');
      for (const e of line.events) {
        const item=question(parent,e,line.mechanism);
        add(item,'small',(e.previous&&!states?'以前也错过 · ':'')+'本班同题同'+(states?'状态 ':'机制 ')+e.class_count+' 人（含本人）');
      }
    }
  }
  const matches = d => view.timelines.filter(t=>d.mechanisms.includes(t.mechanism));
  const related = d => view.related_losses.filter(r=>r.dimensions.includes(d.dimension));
  function focus(i) {
    root.querySelectorAll('[data-axis]').forEach(b=>b.setAttribute('aria-pressed',Number(b.dataset.axis)===i));
    const d=view.dimensions[i], panel=get('.lp-focus');
    panel.replaceChildren();
    add(panel,'strong',d.dimension+' · 个人 '+score(d)+' / 本班 '+score(d,true));
    add(panel,'small',' · 考查 '+d.opportunity_count+' 个评分项');
    add(panel,'h3','解答过程失误机制');
    add(panel,'div','失误 '+d.error_count+' 次，占明确失分 '+d.error_share+'%');
    events(panel,matches(d));
    if (i!==5) {
      add(panel,'h3','选填与未作答失分题');
      const losses=related(d);
      if (!losses.length) add(panel,'small','该维度没有相关失分题。');
      for (const r of losses) {
        const label=r.kind==='blank'?'未作答':'选填失分（不推测过程）';
        add(question(panel,r,label),'small',label+' · '+r.score+'/'+r.max_score+' 分');
      }
    }
  }
  function render(key) {
    view=views[key];
    root.querySelectorAll('[data-view]').forEach(b=>b.setAttribute('aria-pressed',b.dataset.view===key));
    get('.lp-scope').textContent=key==='current'?'仅看本场':'本学期（截至本场）';
    get('.lp-summary').textContent=view.summary;
    radar(view.dimensions);
    const axes=get('.lp-axes'), print=get('.lp-print');
    axes.replaceChildren();
    print.replaceChildren();
    view.dimensions.forEach((d,i)=>{
      const btn=add(axes,'button');
      btn.dataset.axis=i;
      for (const text of [d.dimension,score(d),score(d,true)]) add(btn,'span',text);
      const gap=d.delta;
      add(btn,'span',gap==null?'—':(gap>0?'+':'')+gap+'%').className=gap>0?'above':gap<0?'below':'';
      const losses=related(d), blanks=losses.filter(r=>r.kind==='blank').length;
      const details=matches(d).map(t=>t.mechanism+' '+t.events.reduce((n,e)=>n+e.count,0)+' 次');
      if(losses.length>blanks) details.push('选填失分（不推测过程）'+(losses.length-blanks)+' 题');
      if(blanks) details.push('未作答 '+blanks+' 题');
      if(details.length) add(print,'div',d.dimension+' · '+details.join('、'));
    });
    const ref=get('.lp-reference'), obj=view.objective_summary, states=view.honest_states;
    ref.replaceChildren();
    add(ref,'strong','完整作答参照');
    if(obj) add(ref,'span','选填得分率 '+obj.score_rate+'% / 本班 '+obj.class_score_rate+'%');
    add(ref,'span','未作答 '+states.blank_count+' 处');
    add(ref,'span','原因未明 '+states.unknown_count+' 处');
    const old=states.unlabeled_sessions;
    if(old.length) add(ref,'span','未补标 '+old.length+' 场，已作答解答题未计入 '+old.map(s=>s.session_name).join('、'));
    const other=view.timelines.filter(t=>!view.dimensions.some(d=>d.mechanisms.includes(t.mechanism)));
    const detail=get('.lp-states');
    detail.open=false;
    detail.hidden=!other.length;
    get('.lp-states div').replaceChildren();
    events(get('.lp-states div'),other,true);
    focus(view.focus_index);
  }
  root.addEventListener('click',e=>{
    const mode=e.target.closest('[data-view]'), axis=e.target.closest('[data-axis]');
    if (mode) render(mode.dataset.view);
    if (axis) focus(Number(axis.dataset.axis));
  });
  render(get('.lp-switch')?'semester':'current');
})();
(function(){
  function escT(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
  document.querySelectorAll('.v2-trend-box[data-trend]').forEach(function(box){
    var trend=[];try{trend=JSON.parse(box.dataset.trend||'[]');}catch(_){}
    if(!trend.length) return;
    function draw(){
      var w=Math.max(280, box.clientWidth||320);
      var H=132, padL=24, padR=24, padT=24, padB=28;
      var iw=w-padL-padR, ih=H-padT-padB, nx=trend.length;
      var maxP=10;
      trend.forEach(function(e){
        var p=Number(e.present||0), r=Number(e.rank||0);
        if(p>maxP)maxP=p; if(r>maxP)maxP=r;
      });
      var X=function(i){return nx===1?padL+iw/2:padL+iw*i/(nx-1);};
      var Y=function(rk){return padT+ih*((rk-1)/Math.max(1,maxP-1));};
      var svg='<svg class="v2-trend-svg" width="'+w+'" height="'+H+'" viewBox="0 0 '+w+' '+H+'" role="img" aria-label="本学期班级排名走势">';
      var topY=Y(1).toFixed(1), midY=(padT+ih*0.5).toFixed(1);
      svg+='<line x1="'+padL+'" y1="'+topY+'" x2="'+(w-padR)+'" y2="'+topY+'" stroke="#e2e8f0" stroke-width="1" stroke-dasharray="3 3"/>';
      svg+='<line x1="'+padL+'" y1="'+midY+'" x2="'+(w-padR)+'" y2="'+midY+'" stroke="#eef2f6" stroke-width="1"/>';
      svg+='<text x="'+(w-padR)+'" y="'+(padT-6)+'" text-anchor="end" font-size="10" fill="#94a3b8">第1名线</text>';
      var seg=[];
      var flush=function(){if(seg.length>1)svg+='<polyline points="'+seg.join(' ')+'" fill="none" stroke="#2b6cb0" stroke-width="2.2"/>';seg=[];};
      trend.forEach(function(e,i){if(e.rank==null)flush();else seg.push(X(i).toFixed(1)+','+Y(e.rank).toFixed(1));});
      flush();
      var step=nx>9?Math.ceil(nx/7):1;
      trend.forEach(function(e,i){
        var x=X(i).toFixed(1), isLast=(i===nx-1);
        var anchor=i===0?'start':(isLast?'end':'middle');
        if(e.rank!=null){
          var y=Y(e.rank);
          if(isLast) svg+='<circle cx="'+x+'" cy="'+y.toFixed(1)+'" r="6" fill="#2b6cb0" fill-opacity="0.16"/>';
          svg+='<circle cx="'+x+'" cy="'+y.toFixed(1)+'" r="'+(isLast?'3.8':'3.2')+'" fill="#2b6cb0"/>';
          var ty=(y>padT+ih-14)?(y-9):(y>padT+12?y-8:y+15);
          svg+='<text x="'+x+'" y="'+ty.toFixed(1)+'" text-anchor="'+anchor+'" font-size="11" font-weight="'+(isLast?'800':'700')+'" fill="#2b6cb0">'+escT(e.rank+'名')+'</text>';
        }
        var ly=padT+ih+16;
        if(i===0||isLast||i%step===0){
          svg+='<text x="'+x+'" y="'+ly+'" text-anchor="'+anchor+'" font-size="11" font-weight="'+(isLast?'700':'400')+'" fill="'+(isLast?'#1f2d3d':'#475569')+'">'+escT(e.short)+'</text>';
        }
        if(e.missed) svg+='<text x="'+x+'" y="'+(ly-14)+'" text-anchor="'+anchor+'" font-size="10" fill="#94a3b8">缺考</text>';
      });
      box.innerHTML=svg+'</svg>';
    }
    var timer=null;
    window.addEventListener('resize',function(){clearTimeout(timer);timer=setTimeout(draw,200);});
    draw();
  });
})();
"""
