"""Partial SSE lines must not hide deadline expiry or cancellation from the client."""

from collections.abc import Iterator

import httpx
import pytest

from agentstack.llm import local_client
from agentstack.llm.local_client import (
    CancelledError,
    CancelToken,
    DeadlineExceededError,
    LocalClient,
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
