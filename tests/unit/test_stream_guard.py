"""Partial SSE lines must not hide deadline expiry or cancellation from the client."""

import threading
from collections.abc import Iterator

import httpx
import pytest

from agentstack.llm import local_client
from agentstack.llm.local_client import (
    CancelledError,
    CancelToken,
    DeadlineExceededError,
    LocalClient,
    LocalClientError,
)


class Trickle(httpx.SyncByteStream):
    """Emit raw bytes without a newline, advancing a deterministic clock for every chunk."""

    def __init__(self, clock: list[float], token: CancelToken | None = None) -> None:
        self.clock = clock
        self.token = token
        self.chunks = 0
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        for _ in range(100):
            self.clock[0] += 1
            self.chunks += 1
            if self.token is not None:
                self.token.cancel()
            yield b"x"
        yield b"\n"

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("status", [200, 401])
def test_deadline_interrupts_raw_chunks_before_line_or_error_body_is_complete(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    clock = [0.0]
    stream = Trickle(clock)
    monkeypatch.setattr(local_client, "_now", lambda: clock[0])
    client = LocalClient(
        "http://127.0.0.1:8000/v1",
        "fake",
        lambda _e: {},
        retries=0,
        transport=httpx.MockTransport(lambda _r: httpx.Response(status, stream=stream)),
    )
    try:
        with pytest.raises(DeadlineExceededError):
            client.chat([{"role": "user", "content": "x"}], effort="off", deadline=3.5)
        assert stream.chunks == 4
        assert stream.closed
    finally:
        client.close()


def test_cancellation_interrupts_a_partial_line_before_newline() -> None:
    token = CancelToken()
    stream = Trickle([0.0], token)
    client = LocalClient(
        "http://127.0.0.1:8000/v1",
        "fake",
        lambda _e: {},
        retries=0,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, stream=stream)),
    )
    try:
        with pytest.raises(CancelledError):
            client.chat([{"role": "user", "content": "x"}], effort="off", cancel=token)
        assert stream.chunks == 1
        assert stream.closed
    finally:
        client.close()


@pytest.mark.parametrize("abort", ["deadline", "cancel"])
def test_caller_can_abort_a_blocked_raw_read_without_releasing_its_permit_early(
    monkeypatch: pytest.MonkeyPatch, abort: str
) -> None:
    clock = [0.0]
    token = CancelToken()
    entered, unblock, closed = threading.Event(), threading.Event(), threading.Event()

    class Stalled(httpx.SyncByteStream):
        def __iter__(self) -> Iterator[bytes]:
            entered.set()
            unblock.wait(2)
            yield b"data: [DONE]\n\n"

        def close(self) -> None:
            closed.set()

    stream = Stalled()
    monkeypatch.setattr(local_client, "_now", lambda: clock[0])
    client = LocalClient(
        "http://127.0.0.1:8000/v1",
        "fake",
        lambda _e: {},
        retries=0,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, stream=stream)),
    )
    errors: list[type[BaseException]] = []

    def call() -> None:
        try:
            client.chat([{"role": "user", "content": "x"}], effort="off", deadline=10, cancel=token)
        except BaseException as exc:
            errors.append(type(exc))

    caller = threading.Thread(target=call)
    caller.start()
    try:
        assert entered.wait(1)
        if abort == "deadline":
            clock[0] = 11
        else:
            token.cancel()
        caller.join(0.5)
        assert not caller.is_alive(), "caller waited for a blocked raw read"
        assert errors == [DeadlineExceededError if abort == "deadline" else CancelledError]
        assert not closed.is_set()
        with pytest.raises(LocalClientError, match="slot"):
            client._gate.acquire(0.02)
    finally:
        unblock.set()
        caller.join(3)
        assert closed.wait(1)
        client.close()


def test_stream_callbacks_stay_on_the_callers_thread() -> None:
    threads: list[int] = []
    reply = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
    client = LocalClient(
        "http://127.0.0.1:8000/v1",
        "fake",
        lambda _e: {},
        retries=0,
        transport=httpx.MockTransport(lambda _r: httpx.Response(200, content=reply)),
    )
    try:
        client.chat(
            [{"role": "user", "content": "x"}],
            effort="off",
            on_delta=lambda _text: threads.append(threading.get_ident()),
        )
        assert threads == [threading.get_ident()]
    finally:
        client.close()
