"""Tiny loopback HTTP stub used by offline API tests.

Nothing here talks to the internet: tests bind 127.0.0.1 on an ephemeral port
and configure scripted JSON responses.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable


class _Handler(BaseHTTPRequestHandler):
    server_version = "JntTestStub/1.0"

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def _handle(self, method: str) -> None:
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        text = raw.decode("utf-8", errors="replace")
        try:
            body = json.loads(text) if text else None
        except ValueError:
            body = text
        headers = {key.lower(): value for key, value in self.headers.items()}
        record = {
            "method": method,
            "path": self.path,
            "headers": headers,
            "body": body,
            "text": text,
        }
        response = self.server.stub._next_response(record)
        status = int(response.get("status", 200))
        payload = response.get("json")
        if "body" in response and response["body"] is not None:
            raw_body = response["body"]
            if isinstance(raw_body, str):
                raw_body = raw_body.encode("utf-8")
        elif payload is not None:
            raw_body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        else:
            raw_body = b""
        self.send_response(status)
        headers_out = {"Content-Type": "application/json"}
        headers_out.update(response.get("headers") or {})
        for key, value in headers_out.items():
            self.send_header(key, str(value))
        self.send_header("Content-Length", str(len(raw_body)))
        self.end_headers()
        try:
            self.wfile.write(raw_body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args: Any) -> None:  # keep test output quiet
        return


class ApiStubServer:
    """Scripted local HTTP server.

    Queue responses with :meth:`queue`; each request pops one.  For dynamic
    behavior (e.g. looking at the model in the path) assign ``responder``.
    """

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self._responses: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.responder: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._server.stub = self  # type: ignore[attr-defined]
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def queue(
        self,
        status: int = 200,
        json_body: Any = None,
        *,
        headers: dict[str, str] | None = None,
        body: str | bytes | None = None,
    ) -> None:
        with self._lock:
            self._responses.append(
                {
                    "status": status,
                    "json": json_body,
                    "headers": headers or {},
                    "body": body,
                }
            )

    def _next_response(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.requests.append(record)
            if self.responder is not None:
                return self.responder(record)
            if self._responses:
                return self._responses.pop(0)
        return {
            "status": 500,
            "json": {"error": {"message": "no scripted response queued"}},
        }

    def close(self) -> None:
        try:
            self._server.shutdown()
        except Exception:
            pass
        try:
            self._server.server_close()
        except Exception:
            pass
