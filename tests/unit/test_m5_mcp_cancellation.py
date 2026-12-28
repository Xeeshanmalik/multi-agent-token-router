"""Active MCP lifetime signals interrupt cooperative work without asynchronous thread killing."""

import json
import threading
import time
from typing import Any

import pytest
from test_m5_mcp_support import Capture, Feed, call, initialization

from agentstack.cancellation import (
    CancelToken,
    RequestCancelledError,
    check_cancelled,
    current_cancellation,
)
from agentstack.contracts import SurfaceApproval, SurfaceProgress, SurfaceRequest, SurfaceResponse
from agentstack.surfaces.mcp import serve_stdio
from agentstack.surfaces.mcp_io import Connection


class CooperativeService:
    """Wait at an explicit cooperative boundary, committing only while still authorized."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.cleaned = threading.Event()
        self.committed = False

    def call(
        self, request: SurfaceRequest, *, approve: SurfaceApproval, progress: SurfaceProgress
    ) -> SurfaceResponse:
        assert current_cancellation() is not None
        self.started.set()
        try:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                check_cancelled()
                if self.release.wait(0.002):
                    check_cancelled()
                    self.committed = True
                    return SurfaceResponse(ok=True)
            raise AssertionError("test cancellation was not received")
        finally:
            self.cleaned.set()


def _active(
    signal: str, wrong_id: object = 99, *, service: CooperativeService | None = None
) -> tuple[CooperativeService, list[dict[str, Any]]]:
    source = Feed()
    for frame in [*initialization(), call(request_id=1)]:
        source.send(frame)
    service = service or CooperativeService()
    failures: list[BaseException] = []

    def client() -> None:
        try:
            assert service.started.wait(1)
            if signal == "eof":
                source.end()
            elif signal == "overflow":
                for n in range(40):
                    source.send({"jsonrpc": "2.0", "id": n + 10, "method": "ping"})
            else:
                source.send(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/cancelled",
                        "params": {"requestId": wrong_id if signal == "wrong" else 1},
                    }
                )
                if signal == "wrong":
                    service.release.set()
        except BaseException as exc:
            failures.append(exc)
            source.end()

    thread = threading.Thread(target=client)
    thread.start()

    def respond(message: dict[str, Any]) -> None:
        if message.get("id") == 1 and "isError" in message.get("result", {}):
            source.end()

    output = Capture(respond)
    try:
        serve_stdio(service, input=source, output=output)
    finally:
        source.end()
        thread.join(timeout=2)
    assert failures == []
    assert not thread.is_alive()
    return service, [json.loads(line) for line in output.getvalue().splitlines()]


def test_matching_active_cancel_stops_before_commit_and_returns_error() -> None:
    service, replies = _active("cancel")
    assert service.cleaned.is_set()
    assert service.committed is False
    assert replies[-1]["result"]["isError"] is True
    assert "cancelled" in replies[-1]["result"]["content"][0]["text"]


def test_active_eof_stops_work_without_sending_a_success_response() -> None:
    service, replies = _active("eof")
    assert service.cleaned.is_set()
    assert service.committed is False
    assert len(replies) == 1  # initialize only; the disconnected call has no response


@pytest.mark.parametrize("wrong_id", [99, True, "1"])
def test_wrong_request_id_does_not_cancel_active_work(wrong_id: object) -> None:
    service, replies = _active("wrong", wrong_id)
    assert service.cleaned.is_set()
    assert service.committed is True
    assert replies[-1]["result"]["isError"] is False


def test_queue_overflow_cancels_active_work_and_closes_connection() -> None:
    service, replies = _active("overflow")
    assert service.cleaned.is_set()
    assert service.committed is False
    assert len(replies) == 1


def test_service_success_after_cancel_is_not_reported_as_success() -> None:
    class ReturningService(CooperativeService):
        def call(
            self, request: SurfaceRequest, *, approve: SurfaceApproval, progress: SurfaceProgress
        ) -> SurfaceResponse:
            token = current_cancellation()
            assert token is not None
            self.started.set()
            try:
                deadline = time.monotonic() + 2
                while not token.is_set() and time.monotonic() < deadline:
                    time.sleep(0.002)
                assert token.is_set()
                return SurfaceResponse(ok=True, message="not a successful client result")
            finally:
                self.cleaned.set()

    service, replies = _active("cancel", service=ReturningService())
    assert service.cleaned.is_set()
    assert replies[-1]["result"]["isError"] is True
    assert "not a successful client result" not in json.dumps(replies)


def test_cancel_queued_after_request_is_bound_before_work_starts() -> None:
    source = Feed()
    output = Capture(lambda message: None)
    connection = Connection(source, output)
    try:
        source.send(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}}
        )
        notice = connection.receive(1)
        token = CancelToken()
        connection.activate(2, token, notice.arrived - 0.01)
        assert token.is_set()
    finally:
        connection.close()
        source.end()


def test_old_cancel_cannot_cancel_a_reused_later_request_id() -> None:
    source = Feed()
    connection = Connection(source, Capture(lambda message: None))
    try:
        source.send(
            {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 2}}
        )
        notice = connection.receive(1)
        token = CancelToken()
        connection.activate(2, token, notice.arrived + 0.01)
        assert token.is_set() is False
    finally:
        connection.close()
        source.end()


def test_known_eof_cancels_before_a_queued_call_can_start() -> None:
    source = Feed()
    connection = Connection(source, Capture(lambda message: None))
    try:
        source.end()
        ended = connection.receive(1)
        assert ended.eof is True
        token = CancelToken()
        connection.activate(2, token, ended.arrived - 0.01)
        assert token.is_set()
    finally:
        connection.close()


@pytest.mark.parametrize("wrong_id", [True, "1", 99])
def test_reader_strict_id_match_does_not_conflate_bool_or_string_with_int(wrong_id: object) -> None:
    source = Feed()
    connection = Connection(source, Capture(lambda message: None))
    token = CancelToken()
    try:
        connection.activate(1, token, time.monotonic())
        source.send(
            {
                "jsonrpc": "2.0",
                "method": "notifications/cancelled",
                "params": {"requestId": wrong_id},
            }
        )
        connection.receive(1)
        assert token.is_set() is False
    finally:
        connection.deactivate(token)
        connection.close()
        source.end()


def test_cancelled_connection_cannot_write_a_late_success_reply() -> None:
    source = Feed()
    output = Capture(lambda message: None)
    connection = Connection(source, output)
    token = CancelToken()
    try:
        connection.activate(1, token, time.monotonic())
        token.cancel()
        with pytest.raises(RequestCancelledError):
            connection.send({"jsonrpc": "2.0", "id": 1, "result": {"isError": False}})
        assert output.getvalue() == ""
    finally:
        connection.deactivate(token)
        connection.close()
        source.end()
