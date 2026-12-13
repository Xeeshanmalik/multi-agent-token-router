"""Human form approval belongs to one negotiated call, never to tool arguments."""

import json
import time
from typing import Any

import pytest
from test_m5_mcp_support import Capture, FakeService, Feed, call, initialization, run_messages

from agentstack.surfaces import mcp_io
from agentstack.surfaces.mcp import serve_stdio


def interactive(
    answer: object,
    *,
    capabilities: dict[str, object] | None = None,
    version: str = "2025-11-25",
    cancel: bool = False,
) -> tuple[FakeService, list[dict[str, Any]]]:
    feed = Feed()
    for frame in [*initialization(capabilities or {"elicitation": {"form": {}}}, version), call()]:
        feed.send(frame)

    def respond(message: dict[str, Any]) -> None:
        if message.get("method") == "elicitation/create":
            if cancel:
                feed.send(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/cancelled",
                        "params": {"requestId": 2},
                    }
                )
            else:
                feed.send({"jsonrpc": "2.0", "id": message["id"], "result": answer})
        elif message.get("id") == 2:
            feed.end()

    output = Capture(respond)
    service = FakeService(ask=True)
    try:
        serve_stdio(service, input=feed, output=output)
    finally:
        feed.end()
    return service, [json.loads(line) for line in output.getvalue().splitlines()]


def test_negotiated_form_requests_default_false_and_accepts_literal_true() -> None:
    service, replies = interactive({"action": "accept", "content": {"approved": True}})
    assert service.granted == [True]
    form = next(reply for reply in replies if reply.get("method") == "elicitation/create")
    assert form["params"]["requestedSchema"]["properties"]["approved"]["default"] is False
    assert "Run configured verification" in form["params"]["message"]
    assert replies[-1]["result"]["isError"] is False


@pytest.mark.parametrize(
    "answer",
    [
        {"action": "decline"},
        {"action": "cancel"},
        {"action": "accept", "content": {"approved": False}},
        {"action": "accept", "content": {"approved": 1}},
        {"action": "accept", "content": {"approved": "true"}},
        {"action": "accept", "content": {"approved": True, "verify": "arbitrary"}},
        {"action": "accept", "content": []},
        [],
        None,
    ],
)
def test_nonliteral_or_malformed_approval_fails_closed(answer: object) -> None:
    service, replies = interactive(answer)
    assert service.granted == [False]
    assert replies[-1]["result"]["structuredContent"]["needs_approval"] is True


def test_client_cancel_notification_declines_current_request() -> None:
    service, replies = interactive(None, cancel=True)
    assert not any(service.granted)
    assert replies[-1]["result"]["isError"] is True


@pytest.mark.parametrize("capabilities", [{}, {"elicitation": {"url": {}}}])
def test_unsupported_form_capability_cannot_approve(capabilities: dict[str, object]) -> None:
    service = FakeService(ask=True)
    replies = run_messages(service, [*initialization(capabilities), call()])
    assert not any(service.granted)
    assert not any(reply.get("method") == "elicitation/create" for reply in replies)


def test_old_protocol_cannot_enable_new_form_feature() -> None:
    service = FakeService(ask=True)
    replies = run_messages(service, [*initialization({"elicitation": {}}, "2024-11-05"), call()])
    assert service.granted == [False]
    assert "structuredContent" not in replies[-1]["result"]


def test_empty_elicitation_capability_is_backward_compatible_form_support() -> None:
    service, _ = interactive(
        {"action": "accept", "content": {"approved": True}}, capabilities={"elicitation": {}}
    )
    assert service.granted == [True]


@pytest.mark.parametrize("wrong", ["wrong-id", None, True])
def test_mismatched_response_id_never_approves(wrong: object) -> None:
    feed = Feed()
    for frame in [*initialization({"elicitation": {}}), call()]:
        feed.send(frame)

    def respond(message: dict[str, Any]) -> None:
        if message.get("method") == "elicitation/create":
            feed.send(
                {
                    "jsonrpc": "2.0",
                    "id": wrong,
                    "result": {"action": "accept", "content": {"approved": True}},
                }
            )
            feed.end()

    service = FakeService(ask=True)
    try:
        serve_stdio(service, input=feed, output=Capture(respond))
    finally:
        feed.end()
    assert not any(service.granted)


def test_eof_while_prompting_declines() -> None:
    feed = Feed()
    for frame in [*initialization({"elicitation": {}}), call()]:
        feed.send(frame)
    output = Capture(
        lambda message: feed.end() if message.get("method") == "elicitation/create" else None
    )
    service = FakeService(ask=True)
    try:
        serve_stdio(service, input=feed, output=output)
    finally:
        feed.end()
    assert not any(service.granted)
    assert not any(json.loads(line).get("id") == 2 for line in output.getvalue().splitlines())


def test_unanswered_form_has_absolute_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_io, "APPROVAL_TIMEOUT_S", 0.02)
    feed = Feed()
    for frame in [*initialization({"elicitation": {}}), call()]:
        feed.send(frame)
    output = Capture(lambda message: feed.end() if message.get("id") == 2 else None)
    service = FakeService(ask=True)
    started = time.monotonic()
    try:
        serve_stdio(service, input=feed, output=output)
    finally:
        feed.end()
    assert service.granted == [False]
    assert time.monotonic() - started < 1


def test_unsolicited_approval_response_cannot_apply_to_future_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agentstack.surfaces.mcp.secrets.token_hex", lambda size: "fixed")
    service = FakeService(ask=True)
    unsolicited = {
        "jsonrpc": "2.0",
        "id": "agentstack-approval-fixed",
        "result": {"action": "accept", "content": {"approved": True}},
    }
    run_messages(service, [*initialization({"elicitation": {}}), unsolicited, call()])
    assert service.granted == [False]


def test_second_call_requires_a_new_confirmation() -> None:
    feed = Feed()
    for frame in [*initialization({"elicitation": {}}), call()]:
        feed.send(frame)
    forms: list[str] = []

    def respond(message: dict[str, Any]) -> None:
        if message.get("method") == "elicitation/create":
            forms.append(message["id"])
            feed.send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {"action": "accept", "content": {"approved": len(forms) == 1}},
                }
            )
        elif message.get("id") == 2:
            feed.send(call(request_id=3))
        elif message.get("id") == 3:
            feed.end()

    service = FakeService(ask=True)
    try:
        serve_stdio(service, input=feed, output=Capture(respond))
    finally:
        feed.end()
    assert service.granted == [True, False]
    assert len(set(forms)) == 2
