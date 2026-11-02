"""Read-only real-data preview of the lesson redo. Not a production API."""
from __future__ import annotations
import json
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
V2 = HERE.parent / "post-exam-review-prototype-20261031" / "v2"
PROJECT = HERE.parents[3]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(V2))
sys.path.insert(0, str(HERE))
from deck import build_deck, crop_bytes
from backend.reporting.analysis_report_exporter import _report_math_assets

PORT = 4316


def _page(name):
    html_text = (HERE / name).read_text(encoding="utf-8")
    return html_text.replace("<!--MATH_ASSETS-->", _report_math_assets()).encode("utf-8")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(HERE), **kwargs)

    def log_message(self, *args):
        pass  # Never log question text, student data or request payloads.

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_content(self, content, mime):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        number = lambda key, default=0: int(query.get(key, [str(default)])[0] or default)
        try:
            if parsed.path == "/api/lesson":
                payload = build_deck(number("session") or None, query.get("class", [""])[0])
                self.send_content(json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                  "application/json; charset=utf-8")
            elif parsed.path == "/api/crop":
                self.send_content(crop_bytes(number("session"), number("result"), number("detail")),
                                  "image/jpeg")
            elif parsed.path in ("/", "/index.html", "/editor.html"):
                self.send_content(_page("editor.html"), "text/html; charset=utf-8")
            elif parsed.path == "/classroom.html":
                self.send_content(_page("classroom.html"), "text/html; charset=utf-8")
            elif parsed.path.endswith((".py", ".ps1", ".pyc", ".am")):
                self.send_error(404)
            else:
                super().do_GET()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            content = json.dumps({"error": type(exc).__name__, "message": str(exc)},
                                 ensure_ascii=False).encode("utf-8")
            self.send_response(422)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    def do_POST(self):
        self.send_error(405, "This preview is read-only")

    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_POST


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else PORT
    print(f"讲评编排原型（只读真实数据）: http://127.0.0.1:{port}/", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
