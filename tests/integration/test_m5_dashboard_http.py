"""Real loopback HTTP dashboard checks, with no models or external network."""

import http.client
import json
import socket
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import HTTPServer
from typing import cast

import pytest

from agentstack.contracts import StatsReport
from agentstack.reporting.dashboard import Dashboard


@dataclass
class FakeStats:
    """Typed injected metadata provider; tracks whether rejected HTTP input reached stats."""

    calls: list[str] = field(default_factory=list)
    note: str = "safe"
    fail: bool = False

    def report(self, since: str = "7d") -> StatsReport:
        """Return bounded fake aggregates without task or provider-session data."""
        self.calls.append(since)
        if self.fail:
            raise ValueError("PRIVATE-ERROR-CONTENT")
        return StatsReport(
            since=since,
            task_count=0,
            solved_count=0,
            attempt_count=0,
            known_spend_usd=0,
            has_unknown_cost=False,
            unavailable=[self.note],
        )


@pytest.fixture
def running() -> Iterator[tuple[HTTPServer, FakeStats]]:
    stats = FakeStats()
    server = Dashboard(stats, port=0, default_since="24h").build_server()
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield server, stats
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        assert not thread.is_alive()


def request(
    server: HTTPServer,
    path: str = "/",
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes, dict[str, str]]:
    """Issue a bounded connection to the actual loopback endpoint."""
    host, port = cast(tuple[str, int], server.server_address)
    conn = http.client.HTTPConnection(host, port, timeout=3)
    try:
        conn.request(method, path, headers=headers or {})
        result = conn.getresponse()
        return result.status, result.read(), dict(result.getheaders())
    finally:
        conn.close()


def test_loopback_only_and_json_metadata(running: tuple[HTTPServer, FakeStats]) -> None:
    server, stats = running
    assert server.server_address[0] == "127.0.0.1"
    status, body, headers = request(server, "/api/stats")
    assert status == 200
    doc = json.loads(body)
    assert doc["since"] == "24h"
    assert stats.calls == ["24h"]
    assert not {"task_text", "summary", "paths", "session_id", "transcript"}.intersection(doc)
    assert headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in headers
    assert headers["Content-Type"].startswith("application/json")


def test_explicit_window_overrides_default(running: tuple[HTTPServer, FakeStats]) -> None:
    server, stats = running
    assert request(server, "/api/stats?since=7d")[0] == 200
    assert stats.calls == ["7d"]


def test_html_escapes_labels_without_external_assets(running: tuple[HTTPServer, FakeStats]) -> None:
    server, stats = running
    stats.note = "</pre><script>alert('label')</script>"
    status, body, headers = request(server)
    assert status == 200
    assert b"<script>" not in body
    assert b"&lt;script&gt;" in body
    assert b"src=" not in body
    assert "default-src 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Frame-Options"] == "DENY"


@pytest.mark.parametrize(
    "host", ["evil.test", "127.0.0.1.evil.test:8765", "127.0.0.1", "[::1]:8765"]
)
def test_rebinding_hosts_rejected_before_read(
    running: tuple[HTTPServer, FakeStats], host: str
) -> None:
    server, stats = running
    assert request(server, headers={"Host": host})[0] == 403
    assert stats.calls == []


@pytest.mark.parametrize("origin", ["null", "https://evil.test", "http://localhost:8765"])
def test_foreign_origins_rejected_before_read(
    running: tuple[HTTPServer, FakeStats], origin: str
) -> None:
    server, stats = running
    assert request(server, headers={"Origin": origin})[0] == 403
    assert stats.calls == []


def test_exact_same_origin_is_allowed(running: tuple[HTTPServer, FakeStats]) -> None:
    server, _ = running
    port = cast(tuple[str, int], server.server_address)[1]
    assert request(server, headers={"Origin": f"http://127.0.0.1:{port}"})[0] == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "HEAD"])
def test_no_mutation_methods(running: tuple[HTTPServer, FakeStats], method: str) -> None:
    server, stats = running
    assert request(server, "/api/stats", method=method)[0] == 405
    assert stats.calls == []


@pytest.mark.parametrize(
    "path",
    [
        "/missing",
        "/api/stats?since=0d",
        "/api/stats?since=7d&since=24h",
        "/api/stats?task=PRIVATE",
        "/api/stats?since=7d&x=1&y=2",
    ],
)
def test_bad_routes_queries_never_reach_stats(
    running: tuple[HTTPServer, FakeStats], path: str
) -> None:
    server, stats = running
    assert request(server, path)[0] in (400, 404)
    assert stats.calls == []


def test_oversize_path_and_headers_are_bounded(running: tuple[HTTPServer, FakeStats]) -> None:
    server, stats = running
    assert request(server, "/" + "x" * 4096)[0] == 414
    assert request(server, headers={"X-Large": "x" * 8192})[0] == 431
    assert stats.calls == []


def test_duplicate_hosts_are_rejected(running: tuple[HTTPServer, FakeStats]) -> None:
    server, stats = running
    host, port = cast(tuple[str, int], server.server_address)
    with socket.create_connection((host, port), timeout=3) as conn:
        conn.sendall((f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nHost: evil.test\r\n\r\n").encode())
        assert b"403" in conn.recv(4096).split(b"\r\n", 1)[0]
    assert stats.calls == []


def test_get_body_not_accepted(running: tuple[HTTPServer, FakeStats]) -> None:
    server, stats = running
    assert request(server, headers={"Content-Length": "1"})[0] == 400
    assert stats.calls == []


def test_stats_error_does_not_expose_raw_input(running: tuple[HTTPServer, FakeStats]) -> None:
    server, stats = running
    stats.fail = True
    status, body, _ = request(server)
    assert status == 500
    assert b"PRIVATE-ERROR-CONTENT" not in body
    assert body == b"Stats unavailable.\n"


def test_oversize_response_fails_without_partial_stats(
    running: tuple[HTTPServer, FakeStats],
) -> None:
    server, stats = running
    stats.note = "x" * (2 << 20)
    status, body, _ = request(server, "/api/stats")
    assert status == 413
    assert body == b"Response exceeds limit.\n"


def test_interrupt_closes_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    dashboard = Dashboard(FakeStats(), port=0)
    server = dashboard.build_server()
    port = cast(tuple[str, int], server.server_address)[1]

    def interrupt(poll_interval: float = 0.5) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(server, "serve_forever", interrupt)
    monkeypatch.setattr(dashboard, "build_server", lambda: server)
    dashboard.serve()
    assert server.fileno() == -1
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))


@pytest.mark.parametrize("port", [-1, 65536, True])
def test_invalid_port_has_no_socket_side_effect(port: int) -> None:
    with pytest.raises(ValueError, match="port"):
        Dashboard(FakeStats(), port=port)


def test_invalid_default_window_rejected_without_binding() -> None:
    with pytest.raises(ValueError, match="window"):
        Dashboard(FakeStats(), default_since="bad")


def test_duplicate_content_lengths_rejected(running: tuple[HTTPServer, FakeStats]) -> None:
    server, stats = running
    host, port = cast(tuple[str, int], server.server_address)
    with socket.create_connection((host, port), timeout=3) as conn:
        conn.sendall(
            (
                f"GET / HTTP/1.1\r\nHost: {host}:{port}\r\nContent-Length: 0\r\n"
                "Content-Length: 0\r\n\r\n"
            ).encode()
        )
        assert b"400" in conn.recv(4096).split(b"\r\n", 1)[0]
    assert stats.calls == []
