"""v3 prototype server — read-only, real data, localhost only.

Usage:  runtime\\python\\python.exe docs\\requests\\review-lesson-v3-prototype-20261109\\serve.py
Serves 127.0.0.1:4318. GET only; every other method -> 405. No writes, no
model calls, no cost. First index load builds all six sessions (~20-40 s once).
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

DATA = ROOT / "user_data"
GRADING = DATA / "databases" / "grading_system.db"
BANK = DATA / "databases" / "question_bank.db"
PORT = 4318
SESSIONS = (3, 4, 5, 7, 8, 11)
if len(sys.argv) > 1:
    PORT = int(sys.argv[1])

from backend.media.service import ReviewMediaService  # noqa: E402
from backend.repositories.grading_database import open_grading_repositories  # noqa: E402
from backend.review_lessons.exporter import render_deck as render_formal  # noqa: E402
from backend.reporting.analysis_report_exporter import _report_math_assets  # noqa: E402

import bank_content  # noqa: E402
import improve  # noqa: E402

STATE = {"db": None, "bc": None, "gc": None, "media": None,
         "cache": {}, "errors": {}}


def open_sources() -> None:
    gc = sqlite3.connect(GRADING.resolve().as_uri() + "?mode=ro", uri=True)
    gc.row_factory = sqlite3.Row
    gc.execute("PRAGMA query_only=ON")
    bc = sqlite3.connect(BANK.resolve().as_uri() + "?mode=ro", uri=True)
    bc.row_factory = sqlite3.Row
    bc.execute("PRAGMA query_only=ON")
    db = open_grading_repositories(GRADING, external_connection=gc)
    media = ReviewMediaService(db, data_root=DATA, exams_dir=DATA / "exams",
                               templates_dir=DATA / "templates",
                               enable_crop_cache=False)
    improve.configure(db, bc, gc, media)
    STATE.update(db=db, bc=bc, gc=gc, media=media)


def ensure_build(sid: int) -> dict:
    if sid in STATE["cache"]:
        return STATE["cache"][sid]
    t0 = time.time()
    res = improve.prepare(sid)
    st = res["stats"]
    print(f"[build] session={sid} title={st.get('title')} secs={st.get('build_secs')} "
          f"writes_delta={st.get('writes_delta')} "
          f"stages {st.get('stages_before')}->{st.get('stages_after')}", flush=True)
    STATE["cache"][sid] = res
    return res


def render_proto(deck: dict) -> str:
    css = (HERE / "player.css").read_text(encoding="utf-8")
    dom_js = (HERE / "player_dom.js").read_text(encoding="utf-8")
    player_js = (HERE / "player.js").read_text(encoding="utf-8")
    payload = json.dumps(deck, ensure_ascii=False)
    payload = payload.replace("<", "\\u003c")
    payload = payload.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    from html import escape
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(deck['title'])} · 讲评课件 v3 原型</title>
{_report_math_assets()}<style>{css}</style></head><body>
<div id="app"></div>
<script type="application/json" id="lesson-data">{payload}</script>
<script>{dom_js}</script><script>{player_js}</script>
<script>(function(){{
  var deck=JSON.parse(document.getElementById("lesson-data").textContent);
  window.__lesson = LessonPlayer.mount(document.getElementById("app"),deck,{{mode:"classroom",view:deck.view}});
}})();</script></body></html>'''


def index_html() -> str:
    rows = []
    total_writes = 0
    for sid in SESSIONS:
        try:
            res = ensure_build(sid)
        except Exception as exc:  # keep index alive; show the failure row
            STATE["errors"][sid] = f"{type(exc).__name__}: {exc}"
            rows.append(f'<tr><td>{sid}</td><td colspan="9" class="err">构建失败：'
                        f'{STATE["errors"][sid]}</td></tr>')
            continue
        st = res["stats"]
        total_writes += int(st.get("writes_delta") or 0)
        fb = st.get("fallback_cards") or []
        fb_txt = "；".join(f"{c['label']}：{'、'.join(c['reasons'])}" for c in fb) or "无"
        rows.append(
            f'<tr><td>{sid}</td><td>{st.get("title","")}</td><td>{st.get("students","")}</td>'
            f'<td>{st.get("arranged_before")} → {st.get("arranged_after")}</td>'
            f'<td>{st.get("stages_before")} → {st.get("stages_after")}</td>'
            f'<td>{st.get("steps_matched","—")} / {st.get("steps_total","—")}</td>'
            f'<td>{st.get("cards_dianping",0)}</td>'
            f'<td title="{st.get("path_rich",0)} 富文本 / {st.get("path_text",0)} 文本">'
            f'{st.get("path_rich",0)}/{st.get("path_text",0)}</td>'
            f'<td title="{fb_txt}">{len(fb)}</td>'
            f'<td>{st.get("writes_delta")}</td><td>{st.get("build_secs")}s</td>'
            f'<td><a href="/before?session={sid}">现状</a> · '
            f'<a href="/after?session={sid}">改进</a></td></tr>')
    body = "\n".join(rows)
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>考后讲评课件 v3 原型</title><style>
body{{font-family:"Microsoft YaHei",sans-serif;margin:32px;color:#222}}
table{{border-collapse:collapse;font-size:15px}}
td,th{{border:1px solid #ccc;padding:6px 12px;text-align:left}}
th{{background:#f2f2f2}} .err{{color:#a33}} h1{{font-size:22px}}
.note{{color:#666;font-size:13px;max-width:960px;line-height:1.6}}
</style></head><body>
<h1>考后讲评课件 v3 原型（只读 · 真实数据）</h1>
<p class="note">对比「现状」=正式课件、「改进」=本原型。列：安排讲评的卡数、总步数、
题库解析步骤匹配数、含点评的卡数、富文本/文本解析数（题库富文本块够用时用富文本，
否则改用 answer_text 逐行解析）、回退卡数（悬停看原因）、写入增量（应为 0）、构建耗时。
写入增量合计：{total_writes}。</p>
<table><tr><th>场次</th><th>考试</th><th>人数</th><th>讲评卡</th><th>总步数</th>
<th>步骤匹配</th><th>点评卡</th><th>富文本/文本 解析</th><th>回退卡</th><th>写入Δ</th><th>耗时</th><th>入口</th></tr>
{body}</table>
<p class="note">回退=题库解析不可用或小问切分失败的卡片，仍用正式判定点内容兜底。</p>
</body></html>'''


class Handler(BaseHTTPRequestHandler):
    server_version = "LessonProto/0.1"

    def log_message(self, *args):  # no request logging (may contain real data)
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, code: int, text: str) -> None:
        self._send(code, text.encode("utf-8"), "text/html; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        q = parse_qs(url.query)
        try:
            if url.path == "/":
                self._html(200, index_html())
            elif url.path == "/before":
                sid = int((q.get("session") or ["0"])[0])
                html_doc = render_formal(ensure_build(sid)["before"])
                # expose the controller so the audit script can jump between cards
                html_doc = html_doc.replace(
                    "LessonPlayer.mount(document.getElementById",
                    "window.__lesson=LessonPlayer.mount(document.getElementById", 1)
                self._html(200, html_doc)
            elif url.path == "/after":
                sid = int((q.get("session") or ["0"])[0])
                self._html(200, render_proto(ensure_build(sid)["after"]))
            elif url.path == "/crop":
                sid = int((q.get("session") or ["0"])[0])
                r = int((q.get("result") or ["0"])[0])
                d = int((q.get("detail") or ["0"])[0])
                blob = STATE["media"].render_detail_crop(sid, r, d, outline=False)
                self._send(200, blob, "image/jpeg")
            elif url.path == "/bank-image":
                bid = int((q.get("q") or ["0"])[0])
                n = int((q.get("n") or ["0"])[0])
                got = bank_content.image_bytes(bid, n)
                if got is None:
                    self._send(404, b"not found", "text/plain")
                else:
                    blob, mime = got
                    self._send(200, blob, mime)
            else:
                self._send(404, b"not found", "text/plain")
        except Exception as exc:
            self._html(500, f"<pre>error: {type(exc).__name__}: {exc}</pre>")

    def do_POST(self) -> None:  # noqa: N802
        self._send(405, b"method not allowed", "text/plain")

    do_PUT = do_DELETE = do_PATCH = do_POST


def main() -> None:
    open_sources()
    srv = HTTPServer(("127.0.0.1", PORT), Handler)
    print(f"prototype server: http://127.0.0.1:{PORT}/  (read-only, GET only)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
