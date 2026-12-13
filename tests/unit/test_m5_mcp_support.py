"""Typed fake service and duplex streams for protocol tests, never a production facade."""

import io
import json
import queue
from collections.abc import Callable, Sequence
from typing import Any

from agentstack.contracts import (
    ApprovalRequest,
    SurfaceApproval,
    SurfaceEvent,
    SurfaceProgress,
    SurfaceRequest,
    SurfaceResponse,
)
from agentstack.surfaces.mcp import serve_stdio


class FakeService:
    """Record boundary calls and optionally request runtime-style human confirmation."""

    def __init__(self, *, ask: bool = False, response: SurfaceResponse | None = None) -> None:
        self.ask = ask
        self.response = response or SurfaceResponse(ok=True, message="done")
        self.calls: list[SurfaceRequest] = []
        self.granted: list[bool] = []
        self.failure: BaseException | None = None

    def call(
        self, request: SurfaceRequest, *, approve: SurfaceApproval, progress: SurfaceProgress
    ) -> SurfaceResponse:
        self.calls.append(request)
        progress(SurfaceEvent(phase="routing", message="Checking route"))
        if self.failure is not None:
            raise self.failure
        if self.ask:
            answer = approve(
                ApprovalRequest(action="Run configured verification", cost="local command")
            )
            self.granted.append(answer)
            return SurfaceResponse(ok=answer, needs_approval=not answer)
        return self.response


def initialization(
    capabilities: dict[str, object] | None = None, version: str = "2025-11-25"
) -> list[dict[str, object]]:
    """A real initialize/initialized handshake."""
    return [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": version,
                "capabilities": capabilities or {},
                "clientInfo": {"name": "fake-client", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
    ]


def call(
    name: str = "delegate", arguments: dict[str, object] | None = None, request_id: object = 2
) -> dict[str, object]:
    """A tool call envelope with no authority beyond its declared arguments."""
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {
            "name": name,
            "arguments": arguments if arguments is not None else {"task": "work"},
        },
    }


def run_messages(service: FakeService, messages: Sequence[object]) -> list[dict[str, Any]]:
    """Keep the fake client connected until all requests receive their protocol replies."""
    source = Feed()
    expected = sum(isinstance(m, dict) and "id" in m and "method" in m for m in messages)
    received = 0
    for message in messages:
        source.send(message)

    def respond(message: dict[str, Any]) -> None:
        nonlocal received
        if message.get("method") == "elicitation/create":
            source.send({"jsonrpc": "2.0", "id": message["id"], "result": {"action": "decline"}})
        elif "id" in message and ("result" in message or "error" in message):
            received += 1
            if received >= expected:
                source.end()

    if not expected:
        source.end()
    output = Capture(respond)
    errors = io.StringIO()
    try:
        serve_stdio(service, input=source, output=output, errors=errors)
    finally:
        source.end()
    assert errors.getvalue() == ""
    return [json.loads(line) for line in output.getvalue().splitlines()]


class Feed(io.TextIOBase):
    """A client-fed blocking stream used to answer only after a form was actually requested."""

    def __init__(self) -> None:
        self.messages: queue.Queue[str] = queue.Queue()

    def send(self, message: object) -> None:
        self.messages.put(json.dumps(message) + "\n")

    def end(self) -> None:
        self.messages.put("")

    def readline(self, size: int = -1) -> str:
        return self.messages.get()


class Capture(io.StringIO):
    """Observe sent protocol frames and act as an interactive fake client."""

    def __init__(self, respond: Callable[[dict[str, Any]], None]) -> None:
        super().__init__()
        self.respond = respond

    def write(self, text: str) -> int:
        result = super().write(text)
        self.respond(json.loads(text))
        return result
