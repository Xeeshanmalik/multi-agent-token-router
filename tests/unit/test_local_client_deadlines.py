"""The absolute `deadline` on LocalClient.chat / chat_json (queue, retries, stream, cancel)."""

import threading
import time
from typing import Any

import pytest
from fake_openai_server import FakeOpenAIServer
from pydantic import BaseModel

from agentstack.llm.local_client import (
    CancelledError,
    CancelToken,
    DeadlineExceededError,
    FifoGate,
    LocalClient,
    LocalClientError,
)

MSG = [{"role": "user", "content": "hi"}]


class Answer(BaseModel):
    answer: str


def _top(effort: str) -> dict[str, Any]:
    return {"reasoning_effort": effort}


def _client(server: FakeOpenAIServer, **kw: Any) -> LocalClient:
    return LocalClient(server.endpoint, server.model, _top, **kw)


def test_deadline_error_is_a_local_client_error() -> None:
    assert issubclass(DeadlineExceededError, LocalClientError)


def test_deadline_in_the_future_changes_nothing() -> None:
    with FakeOpenAIServer(reply="fine") as server:
        result = _client(server).chat(MSG, effort="low", deadline=time.monotonic() + 30)
    assert result.text.strip() == "fine"


def test_past_deadline_sends_no_request() -> None:
    with FakeOpenAIServer() as server:
        with pytest.raises(DeadlineExceededError, match="before sending"):
            _client(server).chat(MSG, effort="low", deadline=time.monotonic() - 1)
        assert server.requests == []


def test_already_cancelled_call_sends_no_request() -> None:
    token = CancelToken()
    token.cancel()
    with FakeOpenAIServer() as server:
        with pytest.raises(CancelledError, match="before"):
            _client(server).chat(MSG, effort="low", cancel=token)
        assert server.requests == []


def test_gate_refuses_a_cancelled_waiter_before_queueing() -> None:
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        FifoGate(1).acquire(5, token)


def test_deadline_bounds_a_streaming_response() -> None:
    with FakeOpenAIServer(reply=" ".join(["w"] * 60)) as server:
        server.chunk_delay_s = 0.1
        started = time.monotonic()
        with pytest.raises(DeadlineExceededError, match="timed out"):
            _client(server, timeout_s=60).chat(MSG, effort="low", deadline=started + 0.5)
    assert time.monotonic() - started < 2.0


def test_deadline_bounds_a_silent_server() -> None:
    with FakeOpenAIServer() as server:
        server.first_byte_delay_s = 5.0
        started = time.monotonic()
        with pytest.raises(DeadlineExceededError):
            _client(server, timeout_s=60).chat(MSG, effort="low", deadline=started + 0.4)
    assert time.monotonic() - started < 2.5


def test_deadline_bounds_the_queue_wait() -> None:
    with FakeOpenAIServer(reply=" ".join(["w"] * 20)) as server:
        server.chunk_delay_s = 0.1
        client = _client(server, max_concurrency=1)
        holder = threading.Thread(target=client.chat, args=(MSG,), kwargs={"effort": "low"})
        holder.start()
        time.sleep(0.2)  # the slot is now taken for ~2 s
        started = time.monotonic()
        with pytest.raises(DeadlineExceededError, match="slot"):
            client.chat(MSG, effort="low", deadline=started + 0.3)
        assert time.monotonic() - started < 1.5
        holder.join()
    assert len(server.requests) == 1


def test_backoff_never_sleeps_past_the_deadline() -> None:
    slept: list[float] = []
    with FakeOpenAIServer() as server:
        server.fail_statuses = [503, 503, 503]
        client = _client(server, retries=2, sleep=slept.append)
        with pytest.raises(DeadlineExceededError, match="while retrying"):
            client.chat(MSG, effort="low", deadline=time.monotonic() + 0.2)
    assert slept == []
    assert len(server.requests) == 1


def test_retries_still_happen_when_the_deadline_allows_them() -> None:
    slept: list[float] = []
    with FakeOpenAIServer() as server:
        server.fail_statuses = [503]
        client = _client(server, sleep=slept.append)
        result = client.chat(MSG, effort="low", deadline=time.monotonic() + 30)
    assert result.text.strip() == "ok"
    assert slept == [0.5]


def test_chat_json_shares_one_deadline_across_both_attempts() -> None:
    with FakeOpenAIServer(json_reply='{"wrong": 1 2 3 4}') as server:
        server.chunk_delay_s = 0.1
        started = time.monotonic()
        with pytest.raises(DeadlineExceededError):
            _client(server).chat_json(MSG, Answer, effort="off", deadline=started + 0.6)
    assert time.monotonic() - started < 2.0
    assert len(server.requests) <= 2


def test_chat_json_with_a_deadline_still_returns_valid_output() -> None:
    with FakeOpenAIServer(json_reply='{"answer": "42"}') as server:
        out = _client(server).chat_json(MSG, Answer, effort="off", deadline=time.monotonic() + 30)
    assert out == Answer(answer="42")


def test_cancelling_a_silent_socket_releases_its_fifo_permit() -> None:
    token = CancelToken()
    errors: list[type[BaseException]] = []
    with FakeOpenAIServer() as server:
        server.first_byte_delay_s = 5
        client = _client(server, timeout_s=2, retries=0)

        def call() -> None:
            try:
                client.chat(MSG, effort="off", cancel=token)
            except BaseException as exc:
                errors.append(type(exc))

        caller = threading.Thread(target=call, daemon=True)
        caller.start()
        try:
            for _ in range(100):
                if server.requests:
                    break
                time.sleep(0.01)
            assert server.requests
            token.cancel()
            caller.join(0.5)
            assert not caller.is_alive()
            assert errors == [CancelledError]
            client._gate.acquire(0.5)
            client._gate.release()
        finally:
            token.cancel()
            caller.join(3)
            client.close()
