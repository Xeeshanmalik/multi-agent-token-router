"""Coordinator local counting/usage adapters and hard bounded process capture."""

import json
import os
import sys
import time
from pathlib import Path

import httpx
import pytest

from agentstack.context.services import ByteTokenCounter, LocalText
from agentstack.llm.local_client import DeadlineExceededError, LocalClient
from agentstack.workspace.bounded import capture
from agentstack.workspace.errors import WorkspaceError


def test_byte_budget_counter_is_explicit_and_multilingual() -> None:
    count = ByteTokenCounter().count("界")
    assert count.value == 3
    assert count.method == "byte_upper_bound"


@pytest.mark.parametrize(
    "usage", [None, {"prompt_tokens": 9}, {"prompt_tokens": 9, "completion_tokens": 2}]
)
def test_local_text_preserves_partial_unknown_usage_and_request_bounds(
    usage: dict[str, int] | None,
) -> None:
    bodies: list[dict[str, object]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        chunk = {"choices": [{"delta": {"content": "summary"}}], "usage": usage}
        return httpx.Response(200, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

    client = LocalClient(
        "http://fake/v1", "fake-model", lambda effort: {}, transport=httpx.MockTransport(respond)
    )
    try:
        result = LocalText(client).summarize("source", max_tokens=40, deadline=time.monotonic() + 2)
        assert bodies[0]["max_tokens"] == 40
        assert result.text == "summary"
        if usage is not None and "completion_tokens" in usage:
            assert result.usage.input_tokens == 9
            assert result.usage.output_tokens == 2
            assert result.usage.method == "reported"
        else:
            assert result.usage.method == "unknown"
            assert result.usage.input_tokens is None
    finally:
        client.close()


def test_local_text_expired_deadline_never_requests() -> None:
    def forbidden(request: httpx.Request) -> httpx.Response:
        pytest.fail("expired context request dispatched")

    client = LocalClient(
        "http://fake/v1", "fake-model", lambda effort: {}, transport=httpx.MockTransport(forbidden)
    )
    try:
        with pytest.raises(DeadlineExceededError):
            LocalText(client).summarize("source", max_tokens=40, deadline=time.monotonic() - 1)
    finally:
        client.close()


def test_retry_without_usage_never_claims_complete_reported_counts() -> None:
    requests = 0

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        if requests == 1:
            return httpx.Response(500, text="retry")
        payload = {
            "choices": [{"delta": {"content": "summary"}}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 2},
        }
        return httpx.Response(200, text=f"data: {json.dumps(payload)}\n\ndata: [DONE]\n\n")

    client = LocalClient(
        "http://fake/v1",
        "fake-model",
        lambda effort: {},
        transport=httpx.MockTransport(respond),
        sleep=lambda _: None,
    )
    try:
        result = LocalText(client).summarize("source", max_tokens=40, deadline=time.monotonic() + 2)
        assert requests == 2
        assert result.usage.method == "unknown"
    finally:
        client.close()


def test_shared_capture_rejects_excess_output(tmp_path: Path) -> None:
    with pytest.raises(WorkspaceError, match="capture limit"):
        capture([sys.executable, "-c", "print('x'*1000000)"], tmp_path, dict(os.environ), 2, 128)


def test_shared_capture_times_out_silent_process(tmp_path: Path) -> None:
    started = time.monotonic()
    with pytest.raises(WorkspaceError, match="deadline"):
        capture(
            [sys.executable, "-c", "import time; time.sleep(10)"],
            tmp_path,
            dict(os.environ),
            0.05,
            128,
        )
    assert time.monotonic() - started < 1


def test_shared_capture_returns_both_streams(tmp_path: Path) -> None:
    result = capture(
        [sys.executable, "-c", "import sys; print('out'); print('err', file=sys.stderr)"],
        tmp_path,
        dict(os.environ),
        2,
        128,
    )
    assert result.stdout == b"out\n"
    assert result.stderr == b"err\n"
