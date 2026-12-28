"""Backpressure never prevents input lifetime signals or processing-thread runtime cleanup."""

import io
import json
import threading
from typing import Any

import pytest
from test_m5_mcp_support import Capture, Feed, call, initialization

from agentstack.cancellation import CancelToken, current_cancellation
from agentstack.contracts import (
    SurfaceApproval,
    SurfaceEvent,
    SurfaceProgress,
    SurfaceRequest,
    SurfaceResponse,
)
from agentstack.surfaces import mcp_output
from agentstack.surfaces.mcp import serve_stdio


class BlockedOutput(Capture):
    """Block exactly one progress write/flush until the test releases caller-owned I/O."""

    def __init__(self, block: str) -> None:
        super().__init__(lambda message: None)
        self.block = block
        self.blocked = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.progress_written = False
        self.flushes = 0

    def write(self, text: str) -> int:
        message: dict[str, Any] = json.loads(text)
        progress = message.get("method") == "notifications/progress"
        if progress and self.block == "write":
            self._wait()
        result = super().write(text)
        self.progress_written = progress
        if progress and self.block == "write":
            self.finished.set()
        return result

    def flush(self) -> None:
        self.flushes += 1
        if self.progress_written and self.block == "flush":
            self._wait()
            self.finished.set()
        super().flush()

    def _wait(self) -> None:
        self.blocked.set()
        assert self.release.wait(3), "test failed to release the blocked output"


class ProgressService:
    """Make continued service work observable after the blocked progress boundary."""

    def __init__(self) -> None:
        self.calls = 0
        self.cleaned = threading.Event()
        self.continued = False
        self.token: CancelToken | None = None

    def call(
        self, request: SurfaceRequest, *, approve: SurfaceApproval, progress: SurfaceProgress
    ) -> SurfaceResponse:
        self.calls += 1
        self.token = current_cancellation()
        try:
            progress(SurfaceEvent(phase="running", message="progress"))
            self.continued = True
            return SurfaceResponse(ok=True)
        finally:
            self.cleaned.set()


def _start(
    block: str,
) -> tuple[Feed, BlockedOutput, ProgressService, threading.Thread, io.StringIO]:
    source, output, service = Feed(), BlockedOutput(block), ProgressService()
    errors = io.StringIO()
    request = call()
    request["params"]["_meta"] = {"progressToken": "progress"}  # type: ignore[index]
    for frame in [*initialization(), request]:
        source.send(frame)
    server = threading.Thread(
        target=serve_stdio,
        args=(service,),
        kwargs={"input": source, "output": output, "errors": errors},
        daemon=True,
    )
    server.start()
    assert output.blocked.wait(1)
    return source, output, service, server, errors


def _finish(source: Feed, output: BlockedOutput, server: threading.Thread) -> None:
    source.end()
    output.release.set()
    server.join(timeout=1)
    assert output.finished.wait(1)


@pytest.mark.parametrize("block", ["write", "flush"])
@pytest.mark.parametrize("signal", ["cancel", "eof"])
def test_blocked_progress_allows_signal_and_runtime_cleanup(block: str, signal: str) -> None:
    source, output, service, server, errors = _start(block)
    try:
        # Queued service work must not run after the stalled connection is abandoned.
        source.send(call(request_id=3))
        if signal == "cancel":
            source.send(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": 2},
                }
            )
        else:
            source.end()
        assert service.cleaned.wait(1)
        server.join(timeout=1)
        assert not server.is_alive()
        assert service.token is not None
        assert service.token.is_set()
        assert not service.continued
        assert service.calls == 1
        assert errors.getvalue() == ""
        flushes = output.flushes
        assert not output.closed
        assert not source.closed
    finally:
        _finish(source, output, server)
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert all(reply.get("id") not in {2, 3} for reply in replies)
    assert output.flushes == flushes  # Abandoned writes cannot start another flush.


@pytest.mark.parametrize("block", ["write", "flush"])
def test_output_deadline_abandons_stalled_connection_and_cancels_service(
    monkeypatch: pytest.MonkeyPatch, block: str
) -> None:
    monkeypatch.setattr(mcp_output, "OUTPUT_TIMEOUT_S", 0.1)
    source, output, service, server, errors = _start(block)
    try:
        assert service.cleaned.wait(1)
        server.join(timeout=1)
        assert not server.is_alive()
        assert service.token is not None
        assert service.token.is_set()
        assert not service.continued
        assert errors.getvalue() == ""
    finally:
        _finish(source, output, server)
    replies = [json.loads(line) for line in output.getvalue().splitlines()]
    assert all(reply.get("id") != 2 for reply in replies)
