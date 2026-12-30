"""
Web dashboard for the connection monitor: serves dashboard.html and a small
JSON API. Uses only the standard library and runs inside the monitor process.
"""

import base64
import hmac
import ipaddress
import json
import logging
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.html")
MAX_BODY = 64 * 1024
MAX_RANGE = 366 * 24 * 60 * 60

log = logging.getLogger("conn_monitor.dashboard")


class ApiError(Exception):
    def __init__(self, status: int, message: str = "", **body):
        super().__init__(message)
        self.status = status
        self.body = body or {"error": message}


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, address reuse would let two programs share the port.
    allow_reuse_address = sys.platform != "win32"

    def __init__(self, address, app, password):
        self.app = app
        self.password = password
        self.local_only = is_loopback(address[0])
        super().__init__(address, Handler)

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            log.exception("Dashboard request failed")


class Handler(BaseHTTPRequestHandler):
    server_version = "ConnectionMonitor"
    sys_version = ""
    timeout = 30

    def log_message(self, *args):
        pass  # the page polls every few seconds; don't fill the log

    def do_GET(self):
        self._handle({
            "/": self._page,
            "/api/status": self.server.app.status,
            "/api/history": self._history,
            "/api/settings": self.server.app.settings.describe,
            "/api/notifications": self.server.app.notifications,
            "/api/update": self.server.app.update_status,
        })

    def do_POST(self):
        self._handle({
            "/api/settings": self._save_settings,
            "/api/notifications": self._save_notifications,
            "/api/notifications/test": self._test_notification,
            "/api/speedtest": self._speedtest,
            "/api/update/check": lambda: self._request(self.server.app.request_update_check),
            "/api/update/install": lambda: self._request(self.server.app.request_update_install),
            "/api/restart": lambda: self._request(self.server.app.request_restart),
        })

    # --- Request checks ---------------------------------------------------

    def _handle(self, routes):
        try:
            self._check_access()
            route = routes.get(urlsplit(self.path).path)
            if route is None:
                raise ApiError(404, "Not found")
            if self.command == "POST":
                self._body = self._read_body()
            result = route()
            if result is not None:
                status, body = result if isinstance(result, tuple) else (200, result)
                self._send(status, json.dumps(body).encode(), "application/json")
        except ApiError as e:
            self.close_connection = True
            extra = {"WWW-Authenticate": 'Basic realm="Connection monitor"'} if e.status == 401 else {}
            self._send(e.status, json.dumps(e.body).encode(), "application/json", extra)
        except ConnectionError:
            raise
        except Exception:
            log.exception("Dashboard error on %s", urlsplit(self.path).path)
            self.close_connection = True
            self._send(500, b'{"error": "Something went wrong. See the monitor log."}', "application/json")

    def _check_access(self):
        # Without this, a website could point its own domain name at
        # 127.0.0.1 and read the dashboard through the visitor's browser.
        if self.server.local_only:
            try:
                host = urlsplit("//" + self.headers.get("Host", "")).hostname or ""
            except ValueError:
                host = ""
            if not is_loopback(host):
                raise ApiError(403, "Open the dashboard at http://localhost or http://127.0.0.1")
        if self.server.password:
            kind, _, encoded = self.headers.get("Authorization", "").partition(" ")
            try:
                supplied = base64.b64decode(encoded).partition(b":")[2] if kind.lower() == "basic" else b""
            except ValueError:
                supplied = b""
            if not hmac.compare_digest(supplied, self.server.password.encode()):
                raise ApiError(401, "Password required")

    def _read_body(self) -> dict:
        # Browsers won't let another website send this header without asking
        # first, and this server never agrees, so other sites can't post here.
        if self.headers.get("X-Requested-With") != "connection-monitor":
            raise ApiError(403, "Missing X-Requested-With header")
        if self.headers.get_content_type() != "application/json":
            raise ApiError(415, "Expected JSON")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise ApiError(411, "Content-Length required") from None
        if not 0 <= length <= MAX_BODY:
            raise ApiError(413, "Request too large")
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            raise ApiError(400, "Invalid JSON") from None
        if not isinstance(body, dict):
            raise ApiError(400, "Expected a JSON object")
        return body

    def _send(self, status, body, content_type, extra=None):
        self.send_response(status)
        headers = {
            "Content-Type": f"{content_type}; charset=utf-8",
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy":
                "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            **(extra or {}),
        }
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    # --- Routes -----------------------------------------------------------

    def _page(self):
        with open(PAGE, "rb") as f:
            self._send(200, f.read(), "text/html")

    def _history(self):
        text = parse_qs(urlsplit(self.path).query).get("range", ["21600"])[0]
        if not text.isascii() or not text.isdigit() or not 60 <= int(text) <= MAX_RANGE:
            raise ApiError(400, "Invalid range")
        return self.server.app.history(int(text))

    def _save_settings(self):
        values = self._body.get("values")
        if not isinstance(values, dict):
            raise ApiError(400, "Expected values")
        errors = self.server.app.settings.update(values)
        if errors:
            raise ApiError(400, errors=errors)
        # Names only: some values, such as lookup addresses, may be private.
        log.info("Settings changed from the dashboard: %s", ", ".join(values) or "none")
        return {"restart_pending": self.server.app.settings.restart_pending()}

    def _save_notifications(self):
        remove, add = self._body.get("remove", []), self._body.get("add", [])
        for items in (remove, add):
            if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
                raise ApiError(400, "Expected lists of text")
        try:
            return self.server.app.update_notifications(remove, add)
        except ValueError as e:
            raise ApiError(400, str(e)) from None

    def _test_notification(self):
        return {"ok": self.server.app.test_notification()}

    def _speedtest(self):
        return self._request(self.server.app.request_speedtest)

    @staticmethod
    def _request(action):
        """Run an action that returns None, or the reason it can't be done."""
        problem = action()
        if problem:
            raise ApiError(409, problem)
        return 202, {}


def start(app, host: str, port: int, password: str) -> Server | None:
    """Start the dashboard in the background. Returns None if it can't run."""
    if not is_loopback(host) and not password:
        log.warning("WEB_HOST is %s but WEB_PASSWORD is not set, so the dashboard "
                    "is only available on this computer.", host)
        host = "127.0.0.1"
    try:
        server = Server((host, port), app, password)
    except OSError as e:
        log.error("Could not start the dashboard on %s port %s: %s", host, port, e)
        return None
    threading.Thread(target=server.serve_forever, name="dashboard", daemon=True).start()
    log.info("Dashboard: http://%s:%s", "localhost" if is_loopback(host) else host, port)
    return server
