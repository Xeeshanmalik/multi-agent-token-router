"""Check cancellation and time limits before HTTP decoding can buffer partial SSE lines."""

import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx


def parse_sse(line: str) -> dict[str, Any] | None:
    """Decode one SSE data object, ignoring terminal markers and non-data lines."""
    if not line.startswith("data:"):
        return None
    payload = line.removeprefix("data:").strip()
    if not payload or payload == "[DONE]":
        return None
    try:
        data = json.loads(payload)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


class GuardedStream(httpx.SyncByteStream):
    """Delegate raw reads and closing, checking each chunk even when it contains no newline."""

    def __init__(
        self, stream: httpx.SyncByteStream | httpx.AsyncByteStream, check: Callable[[], None]
    ) -> None:
        if not isinstance(stream, httpx.SyncByteStream):
            raise TypeError("a synchronous response stream is required")
        self._stream = stream
        self._check = check

    def __iter__(self) -> Iterator[bytes]:
        self._check()
        for chunk in self._stream:
            self._check()
            yield chunk
        self._check()

    def close(self) -> None:
        """Release the underlying HTTP response even when a guard interrupted it."""
        self._stream.close()
