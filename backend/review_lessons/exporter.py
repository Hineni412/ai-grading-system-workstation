"""A single offline classroom renderer, used unchanged for preview and download."""
from __future__ import annotations

import json
from html import escape
from pathlib import Path

from backend.reporting.analysis_report_exporter import _report_math_assets
from question_bank.services.calculation_layout import CALCULATION_CSS


def render_deck(deck):
    assets = Path(__file__).parent / "assets"
    css = (assets / "player.css").read_text(encoding="utf-8") + CALCULATION_CSS
    dom_js = (assets / "player_dom.js").read_text(encoding="utf-8")
    player_js = (assets / "player.js").read_text(encoding="utf-8")
    payload = json.dumps(deck, ensure_ascii=False)
    payload = payload.replace("<", "\\u003c")
    payload = payload.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(deck['title'])} · 课堂讲评</title>
{_report_math_assets()}<style>{css}</style></head><body>
<div id="app"></div>
<script type="application/json" id="lesson-data">{payload}</script>
<script>{dom_js}</script><script>{player_js}</script>
<script>(function(){{
  var deck=JSON.parse(document.getElementById("lesson-data").textContent);
  window.LessonPlayer.mount(document.getElementById("app"),deck,{{mode:"classroom",view:deck.view}});
}})();</script></body></html>'''
