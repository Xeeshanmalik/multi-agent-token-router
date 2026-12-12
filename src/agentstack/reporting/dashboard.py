"""Metadata-only local dashboard with a fixed loopback bind and no mutation routes."""

import html
import http.client
import io
import socket
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import cast
from urllib.parse import parse_qs, urlsplit

from agentstack.contracts import StatsReport, StatsService
from agentstack.reporting.stats import render_stats, window

_MAX_HEADER_BYTES = 8192
_MAX_RESPONSE_BYTES = 1 << 20


class _HeaderReader:
    """Limit cumulative header bytes before stdlib HTTP parsing allocates them."""

    def __init__(self, original: io.BufferedIOBase) -> None:
        self.original = original
        self.total = 0

    def readline(self, limit: int = -1) -> bytes:
        remaining = _MAX_HEADER_BYTES - self.total
        chunk = self.original.readline(min(limit if limit >= 0 else remaining + 1, remaining + 1))
        self.total += len(chunk)
        if self.total > _MAX_HEADER_BYTES:
            raise http.client.LineTooLong("header")
        return chunk


class _LoopbackServer(HTTPServer):
    """Finite client timeouts keep a stalled local connection from holding the server forever."""

    allow_reuse_address = True

    def get_request(self) -> tuple[socket.socket, tuple[str, int]]:
        """Accept only on the already-bound loopback socket and bound each request's idle time."""
        connection, address = super().get_request()
        connection.settimeout(2.0)
        return connection, address


class Dashboard:
    """An explicitly started, strictly read-only HTTP view over injected metadata stats."""

    def __init__(self, stats: StatsService, *, port: int = 8765, default_since: str = "7d") -> None:
        if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
            raise ValueError("dashboard port must be 0..65535")
        self._stats = stats
        self._port = port
        window(default_since)
        self._default_since = default_since

    def build_server(self) -> HTTPServer:
        """Bind a testable server on 127.0.0.1 only; caller owns shutdown/server_close."""
        stats = self._stats
        default_since = self._default_since

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"
            server_version = "agentstack"
            sys_version = ""

            def log_message(self, format: str, *args: object) -> None:
                """Do not log request input or potentially private URL labels."""

            def _reply(self, code: int, payload: bytes, content_type: str) -> None:
                self.close_connection = True
                if len(payload) > _MAX_RESPONSE_BYTES:
                    code, payload, content_type = 413, b"Response exceeds limit.\n", "text/plain"
                self.send_response(code)
                self.send_header("Content-Type", content_type + "; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.send_header("Connection", "close")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
                )
                self.end_headers()
                self.wfile.write(payload)

            def send_error(
                self, code: int, message: str | None = None, explain: str | None = None
            ) -> None:
                """Return generic bounded errors without reflecting HTTP input."""
                self._reply(code, b"Request rejected.\n", "text/plain")

            def handle_one_request(self) -> None:
                """Bound request-line/header input and reject every non-GET method."""
                self.close_connection = True
                try:
                    self.raw_requestline = self.rfile.readline(4097)
                    if not self.raw_requestline:
                        return
                    if len(self.raw_requestline) > 4096:
                        self.requestline = ""
                        self.request_version = "HTTP/1.0"
                        self.command = ""
                        self.send_error(414)
                        return
                    original = self.rfile
                    try:
                        self.rfile = cast(io.BufferedIOBase, _HeaderReader(original))
                        valid = self.parse_request()
                    finally:
                        self.rfile = original
                    if not valid:
                        return
                    if self.command != "GET":
                        self.send_error(405)
                        return
                    self.do_GET()
                    self.wfile.flush()
                except (OSError, TimeoutError):
                    self.close_connection = True

            def do_GET(self) -> None:
                """Expose only the HTML and metadata JSON snapshots for a validated local origin."""
                port = cast(tuple[str, int], self.server.server_address)[1]
                hosts = self.headers.get_all("Host", [])
                origins = self.headers.get_all("Origin", [])
                allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
                if (
                    len(hosts) != 1
                    or hosts[0] not in allowed
                    or len(origins) > 1
                    or (origins and origins[0] != f"http://{hosts[0]}")
                ):
                    self.send_error(403)
                    return
                if (
                    self.headers.get("Transfer-Encoding") is not None
                    or (self.headers.get("Content-Length") not in (None, "0"))
                    or len(self.headers.get_all("Content-Length", [])) > 1
                ):
                    self.send_error(400)
                    return
                try:
                    parsed = urlsplit(self.path)
                    if (
                        parsed.scheme
                        or parsed.netloc
                        or parsed.fragment
                        or parsed.path not in ("/", "/api/stats")
                    ):
                        self.send_error(404)
                        return
                    query = parse_qs(
                        parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2
                    )
                    if set(query) - {"since"} or len(query.get("since", [])) > 1:
                        raise ValueError("unsupported query")
                    since = query.get("since", [default_since])[0]
                    if len(since) > 16:
                        raise ValueError("window too long")
                    window(since)
                except ValueError:
                    self.send_error(400)
                    return
                try:
                    raw = stats.report(since)
                    report = StatsReport.model_validate_json(raw.model_dump_json())
                    if parsed.path == "/api/stats":
                        payload = report.model_dump_json().encode("utf-8")
                        self._reply(200, payload, "application/json")
                    else:
                        text = html.escape(render_stats(report), quote=True)
                        document = (
                            "<!doctype html><html><head><meta charset='utf-8'>"
                            "<title>agentstack stats</title></head><body>"
                            "<h1>agentstack stats</h1><p>Read-only local metadata. "
                            "Reload for a fresh snapshot.</p><pre>" + text + "</pre></body></html>"
                        )
                        self._reply(200, document.encode("utf-8"), "text/html")
                except (ValueError, RuntimeError, OSError):
                    self._reply(500, b"Stats unavailable.\n", "text/plain")

        return _LoopbackServer(("127.0.0.1", self._port), Handler)

    def serve(self) -> None:
        """Serve until interrupted and always close the listening socket."""
        server = self.build_server()
        try:
            server.serve_forever(poll_interval=0.1)
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
