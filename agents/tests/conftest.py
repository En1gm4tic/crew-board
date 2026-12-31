"""Private, ephemeral API, no board imports or real credentials."""

import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest


@pytest.fixture
def api(monkeypatch):
    key = secrets.token_urlsafe(32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            url = urlsplit(self.path)
            route = url.path.removeprefix("/crew/api/")
            if route.startswith("device/"):
                server.leak |= bool(self.headers.get("Authorization") or self.headers.get("Cookie"))
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                server.calls.append((self.command, route, {}, {}))
                if route == "device/token" and body != {"device_code": server.device}:
                    status, data = 400, {}
                else:
                    status, data = server.routes[route].pop(0)
            elif self.headers.get("Authorization") not in server.allowed:
                status, data = 401, {"error": "unauthorized"}
            else:
                body = json.loads(
                    self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}"
                )
                server.calls.append((self.command, route, parse_qs(url.query), body))
                server.leak |= bool(self.headers.get("Origin") or self.headers.get("Cookie"))
                status, data = server.routes.get(route, (404, {}))
            raw = json.dumps(data).encode()
            self.send_response(status)
            if status == 429:
                self.send_header("Retry-After", "7")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_POST = do_GET

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.origin = f"http://127.0.0.1:{server.server_port}"
        server.allowed = {"Bearer " + key}
        server.calls = []
        server.leak = False
        server.routes = {
            "changes": (200, {"revision": 12, "changed": True, "unread": 1}),
            "inbox": (
                200,
                {
                    "revision": 12,
                    "unread": 1,
                    "items": [
                        {
                            "id": 42,
                            "last_message_id": 93,
                            "unread": True,
                            "title": "untrusted title",
                            "snippet": "untrusted body",
                        }
                    ],
                },
            ),
        }
        monkeypatch.setenv("CREW_AGENT_KEY", key)
        monkeypatch.setenv("CREW_TEST_ORIGIN", server.origin)
        monkeypatch.delenv("CREW_AGENT_KEY_FILE", raising=False)
        worker = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()
