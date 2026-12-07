"""Loopback bridge between Avite and an explicitly authorized Edge tab."""

from __future__ import annotations

import json
import queue
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Mapping


PROVIDER_URLS = {
    "calendar": "https://calendar.google.com/",
    "toggl": "https://track.toggl.com/",
    "notion": "https://www.notion.so/",
}
_EXTENSION_ORIGIN = re.compile(r"chrome-extension://[a-p]{32}\Z")
_MAX_BODY_BYTES = 64 * 1024


class BrowserBridgeError(RuntimeError):
    pass


class BrowserSessionBridge:
    def __init__(self, token: str, *, port: int = 8765) -> None:
        if not token:
            raise ValueError("A browser bridge token is required.")
        self._token = token
        self._port = port
        self._jobs: queue.Queue[dict[str, Any]] = queue.Queue()
        self._pending: dict[str, tuple[threading.Event, dict[str, Any] | None]] = {}
        self._lock = threading.Lock()
        self._last_seen: float | None = None
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._server is not None:
            return
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "AviteBrowserBridge"

            def do_OPTIONS(self) -> None:
                origin = self.headers.get("Origin", "")
                if not _EXTENSION_ORIGIN.fullmatch(origin):
                    self.send_error(403)
                    return
                if self.headers.get("Host") not in {
                    f"127.0.0.1:{bridge.port}",
                    f"localhost:{bridge.port}",
                }:
                    self.send_error(403)
                    return
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Vary", "Origin")
                self.end_headers()

            def do_GET(self) -> None:
                if not self._authorized():
                    return
                if self.path != "/v1/next":
                    self.send_error(404)
                    return
                while True:
                    try:
                        job = bridge._jobs.get_nowait()
                    except queue.Empty:
                        self.send_response(204)
                        self.end_headers()
                        return
                    with bridge._lock:
                        if job["id"] in bridge._pending:
                            break
                self._json(200, job)

            def do_POST(self) -> None:
                if not self._authorized():
                    return
                if self.path != "/v1/complete":
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if length <= 0 or length > _MAX_BODY_BYTES:
                        raise ValueError("Invalid request size.")
                    value = json.loads(self.rfile.read(length))
                    job_id = value["id"]
                    result = value["result"]
                    if not isinstance(job_id, str) or not isinstance(result, dict):
                        raise ValueError("Invalid completion.")
                except (KeyError, TypeError, ValueError, json.JSONDecodeError):
                    self.send_error(400, "Invalid completion payload.")
                    return
                with bridge._lock:
                    pending = bridge._pending.get(job_id)
                    if pending is None:
                        self.send_error(404, "Unknown or expired request.")
                        return
                    event, _ = pending
                    bridge._pending[job_id] = (event, result)
                    event.set()
                self._json(200, {"accepted": True})

            def _authorized(self) -> bool:
                origin = self.headers.get("Origin", "")
                if not _EXTENSION_ORIGIN.fullmatch(origin):
                    self.send_error(403)
                    return False
                if self.headers.get("Host") not in {
                    f"127.0.0.1:{bridge.port}",
                    f"localhost:{bridge.port}",
                }:
                    self.send_error(403)
                    return False
                expected = f"Bearer {bridge._token}"
                supplied = self.headers.get("Authorization", "")
                if not secrets.compare_digest(supplied, expected):
                    self.send_error(401)
                    return False
                with bridge._lock:
                    bridge._last_seen = time.monotonic()
                return True

            def _json(self, status: int, value: Mapping[str, Any]) -> None:
                raw = json.dumps(value, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin", ""))
                self.send_header("Vary", "Origin")
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *_: Any) -> None:
                return

        try:
            self._server = ThreadingHTTPServer(("127.0.0.1", self._port), Handler)
        except OSError as exc:
            raise BrowserBridgeError(f"Could not start the local browser bridge: {exc}") from exc
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        return self._server.server_address[1] if self._server else self._port

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def status(self) -> dict[str, Any]:
        with self._lock:
            last_seen = self._last_seen
            waiting = len(self._pending)
        connected = last_seen is not None and (
            time.monotonic() - last_seen < 45
        )
        return {
            "connected": connected,
            "endpoint": self.endpoint,
            "pending_requests": waiting,
        }

    def open_provider(self, provider: str, *, timeout: float = 35) -> dict[str, Any]:
        url = PROVIDER_URLS.get(provider)
        if url is None:
            raise BrowserBridgeError("Unsupported browser provider.")
        return self._request("open_provider", {"provider": provider, "url": url}, timeout)

    def read_active_tab(self, *, timeout: float = 35) -> dict[str, Any]:
        return self._request("read_active_tab", {}, timeout)

    def _request(self, action: str, payload: Mapping[str, Any], timeout: float) -> dict[str, Any]:
        if self._server is None:
            raise BrowserBridgeError("The browser bridge is not running.")
        if not self.status()["connected"]:
            raise BrowserBridgeError(
                "The Edge extension is not connected. Run `productivity browser setup` "
                "and open the extension once."
            )
        job_id = secrets.token_urlsafe(18)
        event = threading.Event()
        with self._lock:
            self._pending[job_id] = (event, None)
        self._jobs.put({"id": job_id, "action": action, "payload": dict(payload)})
        if not event.wait(timeout):
            with self._lock:
                self._pending.pop(job_id, None)
            raise BrowserBridgeError("Edge did not respond before the browser request timed out.")
        with self._lock:
            _, result = self._pending.pop(job_id)
        if result is None:
            raise BrowserBridgeError("Edge returned an empty browser response.")
        if result.get("error"):
            raise BrowserBridgeError(str(result["error"]))
        return result

    def close(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
