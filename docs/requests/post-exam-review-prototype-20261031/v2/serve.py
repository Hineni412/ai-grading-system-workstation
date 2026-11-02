"""Temporary local preview, not a production API or data writer."""
from __future__ import annotations
import json
import mimetypes
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PROJECT = HERE.parents[3]
sys.path.insert(0, str(PROJECT))
sys.path.insert(0, str(HERE))
from live_data import boot, item, crop, candidates


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, *args):
        pass  # Never log question text, student data or request payloads.

    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()

    def send_content(self, content, mime):
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        number = lambda key, default=0: int(query.get(key, [str(default)])[0])
        try:
            if parsed.path == '/v2/live':
                payload = boot(number('session') or None, query.get('class', [''])[0])
                self.send_content(json.dumps(payload, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')
            elif parsed.path == '/v2/item':
                payload = item(number('session'), query.get('q', [''])[0], query.get('class', [''])[0])
                self.send_content(json.dumps(payload, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')
            elif parsed.path == '/v2/crop':
                self.send_content(crop(number('session'), number('result'), number('detail')), 'image/jpeg')
            elif parsed.path == '/v2/candidates':
                payload = candidates(number('session'), query.get('q', [''])[0])
                self.send_content(json.dumps(payload, ensure_ascii=False).encode('utf-8'), 'application/json; charset=utf-8')
            elif parsed.path == '/v2/katex.js':
                path = PROJECT / 'frontend/node_modules/katex/dist/katex.min.js'
                self.send_content(path.read_bytes(), 'text/javascript; charset=utf-8')
            elif parsed.path.endswith(('.py', '.am')):
                self.send_error(404)
            else:
                super().do_GET()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        except Exception as exc:
            # The page gets a useful local error, while normal console output stays free of data.
            content = json.dumps({'error': type(exc).__name__, 'message': str(exc)}, ensure_ascii=False).encode('utf-8')
            self.send_response(422)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    def do_POST(self):
        self.send_error(405, 'This preview is read-only')

    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_POST


if __name__ == '__main__':
    print('Read-only teaching preview: http://127.0.0.1:4314/v2/', flush=True)
    ThreadingHTTPServer(('127.0.0.1', 4314), Handler).serve_forever()
