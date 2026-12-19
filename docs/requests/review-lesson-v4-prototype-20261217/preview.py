"""Loopback-only GET preview. Only generated files with known names are served."""

import argparse
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OUT = Path(__file__).resolve().parents[3] / ".audit/TEST-review-lesson-v4-20261217"
FILE = re.compile(r"S(\d+)-(all|c\d+)-(classroom|share)\.html")


def listing():
    decks = {}
    for path in OUT.glob("*.html"):
        match = FILE.fullmatch(path.name)
        if match and path.resolve().parent == OUT:
            sid, group, version = match.groups()
            decks.setdefault((int(sid), group), {})[version] = path.name
    links = []
    for (sid, group), versions in sorted(decks.items(), reverse=True):
        label = "全部班级" if group == "all" else f"单班 · 序号 {int(group[1:])}"
        buttons = " ".join(
            f'<a href="/{versions[k]}">{text}</a>'
            for k, text in (("share", "脱敏分享版"), ("classroom", "教室含名单版"))
            if k in versions
        )
        links.append(f"<section><b>S{sid}　{label}</b>{buttons}</section>")
    return (
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>讲评课件</title>
        <style>body{margin:8vh auto;max-width:850px;background:#f8faf5;font:22px Microsoft YaHei,sans-serif;
        color:#103938}section{padding:26px 0;border-top:1px solid #aacbc1;display:flex;align-items:center}
        b{margin-right:auto}a{background:#006956;color:white;text-decoration:none;border-radius:8px;
        padding:10px 18px;margin-left:16px}a+a{background:#19383f}</style>
        <h1>考后课堂讲评</h1><p>投影前先选版本。教室版内含名单，仅供课堂使用。</p>"""
        + ("".join(links) or "<p>请先生成课件。</p>")
        + "</html>"
    ).encode("utf-8")


class Preview(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.headers.get("Host") not in {
            f"{host}:{self.server.server_port}" for host in ("127.0.0.1", "localhost")
        }:
            self.send_error(403)
            return
        if self.path == "/":
            body = listing()
        elif self.path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        elif self.path.startswith("/") and FILE.fullmatch(self.path[1:]):
            path = OUT / self.path[1:]
            if not path.is_file() or path.resolve().parent != OUT:
                self.send_error(404)
                return
            body = path.read_bytes()
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4320)
    port = parser.parse_args().port
    if port == 8035 or not 1024 <= port <= 65535:
        parser.error("请选择独立的非正式服务端口")
    with ThreadingHTTPServer(("127.0.0.1", port), Preview) as server:
        print(f"http://127.0.0.1:{port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
