"""Inline assets, score series and question evidence for online and offline reading."""
from __future__ import annotations

import json
import logging
import statistics
from dataclasses import replace
from functools import lru_cache
from html import escape
from pathlib import Path
from urllib.parse import quote

from backend.files.session_originals import originals_state
from backend.reporting.personal_learning import summarize
from backend.reporting.personal_portrait import short_week_label
from backend.reporting.score_statistics import score_bin, score_histogram
from backend.session_analysis import parent_question_id
from backend.students.cause_review import ReviewError, saved_review


def recurring_card(context):
    """线上、保存后重开及离线导出均从同一批有效证据还原，不读取未来场次。"""
    review = context.get("review")
    if not review or not context.get("root"):
        return "", set()
    try:
        result = saved_review(context["root"], review)
    except ReviewError:
        result = review.result()
    rows = []
    keys = set()
    books = ("", "七上", "七下", "八上", "八下", "九上", "九下")

    def render(name, badge, observations, sources=()):
        lines = []
        for item in observations:
            label = "书写提醒" if item["writing"] else "AI 归纳"
            refs = "、".join(escape(f'{ref["exam"]} {ref["q"]} {ref["step"]}'.strip())
                             for ref in item["refs"])
            lines.append(f'<div class="v2-wtrail">{label} · {escape(item["pattern"])}</div>'
                         f'<div class="v2-mini-note">{refs}</div>')
        if not lines:
            refs = "、".join(escape(f'{ref["exam"]} {ref["q"]}') for ref in sources)
            lines.append(f'<div class="v2-wtrail">{refs}</div>')
        return (f'<div class="v2-wcard"><div class="v2-whead"><span class="v2-wname">{escape(name)}</span>'
                f'<span class="v2-wcnt">{escape(badge)}</span></div>{"".join(lines)}</div>')

    for card in result["cards"]:
        keys.add(card["key"])
        book = books[card["volume"]] if 0 < card["volume"] < len(books) else ""
        rows.append(render(f'{book} {card["name"]}'.strip(),
                           f'{card["exams"]} 场 · {card["errors"]} 问独立失分',
                           card["patterns"], card["sources"]))
    for item in result["extra"]:
        rows.append(render(item["action"], "AI 补充", [item]))
    if not rows:
        return "", keys
    return ('<section class="card recurring"><div class="v2-card-head"><h2>跨场卡点</h2>'
            '<span class="v2-sub">截至本次考试 · 至少两场有独立证据</span></div>'
            f'<div class="v2-list">{"".join(rows)}</div></section>'), keys


@lru_cache(maxsize=1)
def screen_assets():
    directory = Path(__file__).resolve().parents[1] / "report_assets"

    def read(*names):
        return "\n".join((directory / f"parent_{name}").read_text(encoding="utf-8") for name in names)

    css = read("report.css", "learning.css", "comparison.css")
    js = read("report.js", "topics.js", "comparison.js", "progress.js", "learning.js")
    return css, js.replace("</script", "<\\/script")


def score_card(data, student):
    """Render the visible scores from the class totals alone, before reading any answers."""
    from backend.reporting.analysis_report_exporter import fmt_num

    score = student.student_score
    avg = data.stats.get("avg")
    average = f"{avg:.1f}" if avg is not None else "—"
    difference = "暂无对比"
    if avg is not None:
        gap = round(score - avg, 1)
        difference = "与班均持平" if not gap else f'{"高" if gap > 0 else "低"}于班均 {fmt_num(abs(gap))} 分'
    review = '<div class="review-banner">有题目等待老师复核，分数可能微调</div>' if student.needs_review else ""
    note = '<div class="note">本场参考人数较少，班级对比仅供参考。</div>' if data.small_sample else ""
    histogram = ""
    scores = [pupil.student_score for pupil in data.students]
    if scores and data.full_score > 0:
        bins = score_histogram(s / data.full_score for s in scores)
        own = score_bin(score / data.full_score)
        peak = max(bins)
        buttons, labels = [], []
        for i, count in enumerate(bins):
            left = fmt_num(round(i * data.full_score / 10, 3))
            right = fmt_num(round((i + 1) * data.full_score / 10, 3))
            end = "–" if i == 9 else " 至不足 "
            labels.append(f"{left}{end}{right} 分 · {count} 人")
            height = max(4, 49 * count / peak) if count else 2
            buttons.append(
                f'<button class="{"mine" if i == own else ""}" aria-pressed="{str(i == own).lower()}" '
                f'aria-label="{labels[-1]}{"，本人所在" if i == own else ""}">'
                f'<b>{count or ""}</b><i style="height:{height:.2f}px"></i><span>{left}</span></button>'
            )
        histogram = f"""<div class="histogram">
<div class="lineHead"><h2>班级分数分布</h2><span class="ref">中位数 {fmt_num(statistics.median(scores))} · 最高 {fmt_num(max(scores))}</span></div>
<div class="bars">{''.join(buttons)}</div>
<div class="footline"><span class="own">{escape(student.student_name)}所在分数段</span>
<span class="band" aria-live="polite">{labels[own]}</span></div></div>
<script>
document.querySelector('.summaryCard .bars').addEventListener('click', function(event){{
  const button=event.target.closest('button');
  if(!button)return;
  for(const b of this.children)b.setAttribute('aria-pressed',b===button);
  this.parentElement.querySelector('.band').textContent=button.getAttribute('aria-label').split('，')[0];
}});
</script>"""
    return f"""<div class="summaryCard">
<div class="identity"><h1>{escape(student.student_name)}</h1><span>{escape(data.subject)}</span><i></i><span>{escape(data.session_name)}</span></div>
{review}{note}<div class="numbers">
<div><span>本次成绩</span><div><b>{fmt_num(score)}</b><small> / {fmt_num(data.full_score)}</small></div><div class="score-change"></div></div>
<div><span>班级名次</span><div><b>{student.rank or '—'}</b><small> / {data.present}</small></div><div class="rank-change"></div></div>
<div><span>班级均分</span><div><b>{average}</b></div><div>{difference}</div></div>
</div>{histogram}</div>"""


def _json_element(name, data):
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).replace("<", r"\u003c")
    return f'<script type="application/json" id="{name}">{encoded}</script>'


def score_series(data, student, history):
    rows = [dict(s=int(h["session_id"]), title=h["name"], n=h["score"], full=h["full"],
                 avg=h.get("avg"), rank=h.get("rank"), size=h.get("present"),
                 pending=bool(h.get("pending")), imported=bool(h.get("imported")))
            for h in history if h.get("score") is not None and h["session_id"] != data.session_id]
    rows.append(dict(s=data.session_id, title=data.session_name, n=student.student_score,
                     full=data.full_score, avg=data.stats.get("avg"), rank=student.rank, size=data.present,
                     pending=student.needs_review, imported=data.session_kind == "zhixue_import"))
    for j, h in enumerate(rows, 1):
        h["label"] = short_week_label(h["title"]) or f"第{j}场"
    # Two tests can be held in the same week.
    labels = [h["label"] for h in rows]
    for j, h in enumerate(rows, 1):
        if labels.count(h["label"]) > 1:
            h["label"] = f"第{j}场"
    return (_json_element("parent-scores", dict(s=data.session_id, hist=rows))
            + "<script>(function(){'use strict';\n" + screen_assets()[1] + "\n})();</script>")


def _needed(payload, sid):
    """Only bundle past questions that can actually be opened from this report."""
    refs = {e["ref"] for g in payload["gains"] for e in g["before"]}
    for row in payload["records"].values():
        if row["s"] == sid:
            for links in row["sameStep"].values():
                refs.update(links)
    for ref, row in payload["records"].items():
        if row["s"] != sid and (row["types"] or row["skills"] or row["causes"]):
            refs.add(ref)
    return refs


def _history_cards(payload, work, db, root, student, sid, online):
    from backend.reporting import analysis_report_exporter as exporter
    from backend.personal_reports import crop_personal_report_shot
    import base64

    refs = _needed(payload, sid)
    remaining = exporter._SHOT_BUDGET_BYTES
    parts = []
    for exam, source in reversed(work.items()):
        if exam == sid or source.student.student_id != student.student_id:
            continue
        if source.data.session_id != exam or source.data.session_kind == "zhixue_import":
            continue
        records = [r for r in source.student.records if f"{exam}:{r.question_id}" in refs]
        if not records:
            continue
        try:
            released = originals_state(root, exam) in {"clearing", "cleared"}
            selected = {parent_question_id(r.question_id) for r in records}
            shots = {}
            if not released:
                regions = exporter.load_session_regions(db, exam, data_root=root)
                for spec in exporter.lost_question_shot_specs(
                        db, source.data, source.student, regions=regions, data_root=root, include_full=True):
                    if spec["parent_question_id"] not in selected:
                        continue
                    if online:
                        url = (f"/api/sessions/{exam}/personal-reports/{student.student_id}/shots/"
                               + quote(spec["key"], safe=""))
                        shots[spec["key"]] = dict(spec, src=url)
                    elif remaining > 0:
                        image = crop_personal_report_shot(spec["image_path"], spec["region"])
                        if image and len(image) <= remaining:
                            remaining -= len(image)
                            uri = "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")
                            shots[spec["key"]] = dict(spec, data_uri=uri)
            # A scoped read may only contain this student. Do not label their
            # own score (or an all-classes aggregate) as the class average.
            info = {q.question_id: replace(q, attempts=0, score_sum=0) for q in source.data.questions}
            groups = {f"past-{exam}-{key}": value for key, value in exporter._display_shot_groups(shots, info).items()}
            for group in groups.values():
                for shot in group["items"]:
                    shot["step_notes"] = exporter._shot_step_notes(
                        shot, group["parents"], source.student, source.items)
            parts.append(exporter._shot_sources_html(groups))
            for r in records:
                q = r.question_id
                ref = f"{exam}:{q}"
                key = f"past-{exam}-{q}"
                label = short_week_label(source.data.session_name) + " · " + exporter._question_display_label(q)
                detail = exporter._question_detail_template(
                    r, info.get(q), [], None, groups, step_diagnosis=source.items.get(q), originals_released=released)
                parts.append(f'<template data-q="{escape(key)}" data-title="{escape(label)}">{detail}</template>')
                payload["records"][ref]["open"] = key
        except Exception as error:
            logging.getLogger(__name__).warning("personal past paper unavailable (%s)", type(error).__name__)
    return "".join(parts)


def interactive_report(data, student, history, context, portrait, diagnoses, online):
    try:
        work = context.get("work", {})
        payload = summarize(data, student, history, work, portrait, diagnoses)
    except Exception as error:
        logging.getLogger(__name__).warning("personal step projection unavailable (%s)", type(error).__name__)
        work = {}
        payload = summarize(data, student, history, work, None, {})
    archive = ""
    if work:
        archive = _history_cards(payload, work, context["db"], context["root"], student, data.session_id, online)
    for row in payload["records"].values():
        if row["s"] == data.session_id:
            row["open"] = row["q"]
    return archive + _json_element("parent-data", payload)
