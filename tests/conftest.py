from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest


class BridgeState:
    def __init__(self) -> None:
        self.pending = 2
        self.claimed = []
        self.closed = []
        self.uploads = []
        self.liberar = []
        self.fail_pending = False
        self.token = "test-worker-token"


def _handler(state: BridgeState):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):  # noqa: A003
            return

        def _auth_ok(self) -> bool:
            return self.headers.get("Authorization") == f"Bearer {state.token}"

        def _read(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            return self.rfile.read(n) if n else b""

        def _send(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):  # noqa: N802
            if not self._auth_ok():
                self._send(401, {"ok": False})
                return
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/")
            body = self._read()
            if path.endswith("/pending-count"):
                if state.fail_pending:
                    self._send(500, {"ok": False})
                    return
                self._send(200, {"ok": True, "pending": state.pending})
                return
            if path.endswith("/liberar"):
                state.liberar.append(json.loads(body.decode("utf-8") or "{}"))
                self._send(200, {"ok": True, "result": {"liberadas": 0}})
                return
            if path.endswith("/claim"):
                req = json.loads(body.decode("utf-8") or "{}")
                rows = list(state.claimed)[: int(req.get("n") or 1)]
                self._send(200, {"ok": True, "rows": rows})
                return
            if path.endswith("/cerrar"):
                state.closed.append(json.loads(body.decode("utf-8") or "{}"))
                self._send(200, {"ok": True, "result": {"cerrada": True}})
                return
            if path.endswith("/upload"):
                qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                state.uploads.append({"qs": qs, "content_type": self.headers.get("Content-Type"), "nbytes": len(body)})
                tenant, rid, filename = qs.get("tenant"), qs.get("request_id"), qs.get("filename")
                object_path = f"{tenant}/{rid}/{filename}"
                self._send(200, {"ok": True, "bucket": "viralix-privado", "object_path": object_path,
                                 "full_path": f"viralix-privado/{object_path}"})
                return
            self._send(404, {"ok": False})

    return H


@pytest.fixture
def bridge_server():
    state = BridgeState()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address
    base = f"http://{host}:{port}/viralix-worker-bridge"
    try:
        yield base, state
    finally:
        httpd.shutdown()
        httpd.server_close()
