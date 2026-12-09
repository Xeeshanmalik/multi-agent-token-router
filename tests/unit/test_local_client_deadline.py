"""`deadline` and pre-send cancellation on LocalClient (httpx.MockTransport, no server)."""

import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from agentstack.llm.local_client import CancelledError, CancelToken, LocalClient, LocalClientError

MSG = [{"role": "user", "content": "hi"}]
OK = (
    'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":null}]}\n\n'
    'data: {"choices":[{"delta":{},"finish_reason":"stop"}],'
    '"usage":{"prompt_tokens":1,"completion_tokens":1}}\n\ndata: [DONE]\n\n'
)


class Answer(BaseModel):
    answer: str


class Server:
    """A MockTransport handler that counts requests and serves a scripted response."""

    def __init__(self, respond: Any = None) -> None:
        self.calls = 0
        self._respond = respond or (lambda: httpx.Response(200, content=OK.encode()))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls += 1
        return self._respond()


def make(server: Server, sleep: Any = lambda _s: None, **kw: Any) -> LocalClient:
    return LocalClient(
        "http://127.0.0.1:8000/v1",
        "m",
        lambda effort: {"reasoning_effort": effort},
        transport=httpx.MockTransport(server),
        sleep=sleep,
        **kw,
    )


def test_call_without_deadline_is_unchanged() -> None:
    assert make(Server()).chat(MSG, effort="low").text == "hi"


def test_generous_deadline_succeeds() -> None:
    result = make(Server()).chat(MSG, effort="low", deadline=time.monotonic() + 30)
    assert result.text == "hi"


def test_expired_deadline_never_sends() -> None:
    server = Server()
    with pytest.raises(LocalClientError, match="timed out"):
        make(server).chat(MSG, effort="low", deadline=time.monotonic() - 1)
    assert server.calls == 0


def test_chat_json_honors_the_deadline() -> None:
    server = Server()
    with pytest.raises(LocalClientError, match="timed out"):
        make(server).chat_json(MSG, Answer, effort="off", deadline=time.monotonic() - 1)
    assert server.calls == 0


def test_cancelled_call_never_sends_even_with_a_free_slot() -> None:
    server = Server()
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError, match="before sending"):
        make(server).chat(MSG, effort="low", cancel=token)
    assert server.calls == 0


def test_cancel_is_honored_by_chat_json_before_sending() -> None:
    server = Server()
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        make(server).chat_json(MSG, Answer, effort="off", cancel=token)
    assert server.calls == 0


def test_cancelled_call_does_not_take_a_slot() -> None:
    client = make(Server())
    token = CancelToken()
    token.cancel()
    with pytest.raises(CancelledError):
        client.chat(MSG, effort="low", cancel=token)
    assert client.chat(MSG, effort="low").text == "hi"  # the slot was not leaked


def test_deadline_applies_while_queued() -> None:
    server = Server()
    client = make(server)
    client._gate.acquire(1.0)  # occupy the only slot
    started = time.monotonic()
    with pytest.raises(LocalClientError, match="timed out"):
        client.chat(MSG, effort="low", deadline=time.monotonic() + 0.2)
    assert time.monotonic() - started < 2.0
    assert server.calls == 0


def test_deadline_shorter_than_backoff_stops_retrying() -> None:
    server = Server(lambda: httpx.Response(503))
    slept: list[float] = []
    client = make(server, sleep=slept.append, retries=3)
    with pytest.raises(LocalClientError, match="timed out"):
        client.chat(MSG, effort="low", deadline=time.monotonic() + 0.2)
    assert slept == []  # it did not wait out a backoff it could not afford
    assert server.calls == 1


def test_no_retry_starts_after_the_deadline() -> None:
    server = Server(lambda: httpx.Response(503))
    client = make(server, sleep=lambda _s: time.sleep(0.7), retries=3)
    with pytest.raises(LocalClientError, match="timed out"):
        client.chat(MSG, effort="low", deadline=time.monotonic() + 0.6)
    assert server.calls == 1


def test_retries_still_work_inside_the_deadline() -> None:
    answers = iter([httpx.Response(503), httpx.Response(200, content=OK.encode())])
    server = Server(lambda: next(answers))
    result = make(server, retries=2).chat(MSG, effort="low", deadline=time.monotonic() + 30)
    assert result.text == "hi"
    assert server.calls == 2


def test_deadline_cuts_a_stream_that_is_still_running() -> None:
    def slow() -> Iterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"a"},"finish_reason":null}]}\n\n'
        time.sleep(0.4)
        yield b'data: {"choices":[{"delta":{"content":"b"},"finish_reason":null}]}\n\n'
        yield b"data: [DONE]\n\n"

    server = Server(lambda: httpx.Response(200, content=slow()))
    with pytest.raises(LocalClientError, match="timed out"):
        make(server).chat(MSG, effort="low", deadline=time.monotonic() + 0.15)


def test_cancel_during_the_stream_still_stops_it() -> None:
    token = CancelToken()

    def chunks() -> Iterator[bytes]:
        yield b'data: {"choices":[{"delta":{"content":"a"},"finish_reason":null}]}\n\n'
        token.cancel()
        yield b'data: {"choices":[{"delta":{"content":"b"},"finish_reason":null}]}\n\n'

    server = Server(lambda: httpx.Response(200, content=chunks()))
    with pytest.raises(CancelledError):
        make(server).chat(MSG, effort="low", cancel=token)


def test_request_body_is_not_changed_by_a_deadline() -> None:
    bodies: list[dict[str, Any]] = []

    def respond() -> httpx.Response:
        return httpx.Response(200, content=OK.encode())

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return respond()

    client = LocalClient(
        "http://127.0.0.1:8000/v1", "m", lambda e: {"reasoning_effort": e},
        transport=httpx.MockTransport(handler),
    )  # fmt: skip
    client.chat(MSG, effort="low", deadline=time.monotonic() + 30)
    assert "deadline" not in bodies[0]


def test_threads_cancelled_while_queued_raise_cancelled() -> None:
    client = make(Server())
    client._gate.acquire(1.0)
    token = CancelToken()
    errors: list[Exception] = []

    def worker() -> None:
        try:
            client.chat(MSG, effort="low", cancel=token, deadline=time.monotonic() + 5)
        except LocalClientError as exc:
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    time.sleep(0.1)
    token.cancel()
    thread.join(2.0)
    assert [type(e) for e in errors] == [CancelledError]
