"""Small HTTP server for the worker: `/health` and `/metrics` on one port.

`prometheus_client.start_http_server` serves metrics only, while the farm contract
requires a `/health` endpoint. This server is intentionally dependency-free.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from prometheus_client import CONTENT_TYPE_LATEST, REGISTRY, generate_latest

from painminer import __version__
from painminer.metrics import SERVICE_UP

SERVICE = "painminer"


def health_payload() -> dict[str, Any]:
    return {"status": "ok", "service": SERVICE, "version": __version__}


class _Handler(BaseHTTPRequestHandler):
    server_version = f"PainMiner/{__version__}"

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self._send(200, json.dumps(health_payload(), ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")
        elif path == "/metrics":
            self._send(200, generate_latest(REGISTRY), CONTENT_TYPE_LATEST)
        else:
            self._send(404, b'{"error":"not found"}', "application/json; charset=utf-8")

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:  # silence per-request access logs
        return


def serve(port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    """Start the HTTP server in a daemon thread and return it (for tests/shutdown)."""
    server = ThreadingHTTPServer((host, port), _Handler)
    threading.Thread(target=server.serve_forever, name="painminer-http", daemon=True).start()
    SERVICE_UP.labels(SERVICE).set(1)
    return server
