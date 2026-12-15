"""A single offline classroom renderer, used unchanged for preview and download."""
from __future__ import annotations

import json
from html import escape
from pathlib import Path

from backend.step_annotations import ANNOTATION_CSS
from backend.reporting.analysis_report_exporter import _report_math_assets
from question_bank.services.calculation_layout import CALCULATION_CSS

from .content import visible_praise
from .presentation_assets import PresentationAssets
from .topics import included_items, ordered_cards


_OFFLINE_CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "font-src data:; img-src data:")


def render_deck(deck):
    assets = Path(__file__).parent / "assets"
    css = (assets / "player.css").read_text(encoding="utf-8") + CALCULATION_CSS + ANNOTATION_CSS
    dom_js = (assets / "player_dom.js").read_text(encoding="utf-8")
    player_js = (assets / "player.js").read_text(encoding="utf-8")
    payload = json.dumps(deck, ensure_ascii=False)
    payload = payload.replace("<", "\\u003c")
    payload = payload.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{_OFFLINE_CSP}">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(deck['title'])} · 课堂讲评</title>
{_report_math_assets()}<style>{css}</style></head><body>
<div id="app"></div>
<script type="application/json" id="lesson-data">{payload}</script>
<script>{dom_js}</script><script>{player_js}</script>
<script>(function(){{
  var deck=JSON.parse(document.getElementById("lesson-data").textContent);
  window.LessonPlayer.mount(document.getElementById("app"),deck,{{mode:"classroom",view:deck.view}});
}})();</script></body></html>'''


def render_handout(deck, draft):
    """The teacher copy is requested separately and contains no answer images."""
    cards = ordered_cards(deck)
    context = deck.get("classroom") or {}
    roster = context.get("roster") or {}
    assets = PresentationAssets(context)

    def names(ids):
        result = []
        for sid in ids:
            student = roster.get(str(sid)) or {}
            name = student.get("name")
            if name:
                group = student.get("class_name")
                result.append(escape(f"{name}（{group}）" if not draft["class_name"] and group else name))
        return "、".join(result)

    praise = []
    item_praise = {}
    for entry, question in visible_praise(context, cards):
        members = names(entry["student_ids"])
        if not members:
            continue
        line = f"<li><b>{escape(entry['label'])}</b>　{members}</li>"
        if question:
            item_praise.setdefault(entry["item_id"], []).append(line)
        else:
            praise.append(line)
    sections = []
    for card in cards:
        rate = card["rate"]
        score = f" · 得分率 {rate:.0%}" if rate is not None else ""
        rows = [f"<h2>第 {escape(card['label'])} 题 · {escape(card['tier'])}{score}</h2>"]
        for item in included_items(card):
            if len(card["items"]) > 1:
                rate = item.get("rate")
                score = f" · 得分率 {rate:.0%}" if rate is not None else ""
                rows.append(f"<h3>第 {escape(item['label'])} 问{score}</h3>")
            entries = list(item_praise.get(item["id"], ()))
            diagnosed = set()
            for part in item["parts"]:
                if not part["included"]:
                    continue
                for index, step in enumerate(part["steps"], 1):
                    members = step.get("first_loss_students") or ()
                    if (label := names(members)):
                        entries.append(f"<li>首次失分 · 第 {index} 步　{label}</li>")
                        diagnosed.update(members)
            for topic in item.get("topics", ()):
                if topic["kind"] == "cause" and (members := names(topic.get("student_ids", ()))):
                    entries.append(f"<li>卡点 · {escape(assets.text(topic['title'], student=True))}　{members}</li>")
            wrong = item.get("wrong_answers") or {}
            grouped = set()
            for group in [*wrong.get("frequent", ()), *wrong.get("other", ())]:
                members = group.get("student_ids", ())
                if (label := names(members)):
                    answer = assets.fragment(group["answer_html"], student=True)
                    entries.append(f"<li>错答 · {answer}　{label}</li>")
                    grouped.update(members)
            unclassified = [sid for sid in item.get("lost_students", ()) if sid not in grouped | diagnosed]
            if (label := names(unclassified)):
                entries.append(f"<li>其他未满分作答　{label}</li>")
            if entries:
                rows.append("<ul>" + "".join(entries) + "</ul>")
        sections.append("<section>" + "".join(rows) + "</section>")

    heading = escape(draft["title"])
    class_name = escape(draft["class_name"] or "全部班级")
    highlights = "<section><h2>可以点名表扬</h2><ul>" + "".join(praise) + "</ul></section>" if praise else ""
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{_OFFLINE_CSP}">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{heading} · 教师手持讲评单</title>
{_report_math_assets()}<style>
body{{font:16px/1.6 system-ui,sans-serif;color:#192630;max-width:780px;margin:32px auto;padding:0 24px}}
h1{{font-size:1.7rem;margin-bottom:0}}h2{{font-size:1.2rem}}h3{{font-size:1rem}}
section{{border-top:1px solid #c5d1d6;margin-top:1rem}}li{{margin:.25rem 0;overflow-wrap:anywhere}}
button{{font:inherit;padding:.4rem .8rem;cursor:pointer}}
@media print{{button{{display:none}}body{{font-size:11pt;margin:0;padding:0}}h2,h3{{break-after:avoid}}li{{break-inside:avoid}}}}
</style></head><body><button id="print" type="button">打印讲评单</button>
<h1>教师手持讲评单</h1><p>{heading} · {class_name}</p>
{highlights}{''.join(sections)}
<script>
document.getElementById('print').addEventListener('click',function(){{window.print();}});
document.querySelectorAll('.qm[data-latex]').forEach(function(node){{
  katex.render(node.dataset.latex,node,{{throwOnError:false}});
}});
</script></body></html>'''
