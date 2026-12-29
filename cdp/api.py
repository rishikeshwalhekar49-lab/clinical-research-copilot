"""Tiny HTTP API (stdlib only). Aggregate counts only, no record endpoints.

POST /count            body: cohort spec JSON      -> {"ok": true, "count": 66}
GET  /research-question                            -> the reference research question
GET  /health
Header X-Client names the caller so the differencing guard tracks each one.
"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .query import QueryService

MAX_BODY = 10_000


def make_handler(svc: QueryService):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            client = self.headers.get("X-Client", self.client_address[0])
            if self.path == "/health":
                return self._send(200, {"ok": True})
            if self.path == "/research-question":
                return self._send(200, svc.research_question(client))
            self._send(404, {"ok": False, "reason": "only aggregate endpoints exist: POST /count"})

        def do_POST(self):
            if self.path != "/count":
                return self._send(404, {"ok": False, "reason": "unknown endpoint"})
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                return self._send(413, {"ok": False, "reason": "query too large"})
            try:
                spec = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                return self._send(400, {"ok": False, "reason": "body must be JSON"})
            res = svc.count(spec, self.headers.get("X-Client", self.client_address[0]))
            self._send(200 if res.get("ok") else 403, res)

        def log_message(self, *a):  # keep stdout clean
            pass

    return Handler


def serve(db_path, host="127.0.0.1", port=8080):
    svc = QueryService(db_path)
    print(f"Query API on http://{host}:{port}  (POST /count, GET /research-question)")
    ThreadingHTTPServer((host, port), make_handler(svc)).serve_forever()
