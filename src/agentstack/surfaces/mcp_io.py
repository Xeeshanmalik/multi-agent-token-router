"""Bounded newline JSON-RPC input/output with absolute waits, including partial-line input."""

import json
import queue
import threading
import time
from dataclasses import dataclass
from typing import TextIO

MAX_MESSAGE_BYTES = 1 << 20
MAX_OUTPUT_BYTES = 1 << 20
MAX_MESSAGES = 10000
APPROVAL_TIMEOUT_S = 60.0


@dataclass(frozen=True)
class Incoming:
    """One decoded frame or a bounded read error; arrival time scopes approval responses."""

    value: object = None
    arrived: float = 0.0
    error: str | None = None
    eof: bool = False


class InputTimeoutError(TimeoutError):
    """The caller's absolute input wait ended without a complete frame."""


def _object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _constant(value: str) -> None:
    raise ValueError("nonfinite JSON number")


def _strings(value: object) -> None:
    """Reject unpaired UTF-16 escapes before they can become a task or protocol identifier."""
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, list):
        for item in value:
            _strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            _strings(key)
            _strings(item)


class Connection:
    """One stdio session; daemon reader cannot block the caller's approval deadline."""

    def __init__(self, source: TextIO, output: TextIO) -> None:
        self._source, self._output = source, output
        self._queue: queue.Queue[Incoming] = queue.Queue(maxsize=16)
        self._stopped = threading.Event()
        self._reader = threading.Thread(target=self._read, daemon=True, name="agentstack-mcp-input")
        self._reader.start()

    def _put(self, item: Incoming) -> bool:
        while not self._stopped.is_set():
            try:
                self._queue.put(item, timeout=0.05)
                return True
            except queue.Full:
                continue
        return False

    def _read(self) -> None:
        try:
            for _ in range(MAX_MESSAGES):
                line = self._source.readline(MAX_MESSAGE_BYTES + 1)
                if not line:
                    self._put(Incoming(eof=True, arrived=time.monotonic()))
                    return
                if len(line.encode("utf-8")) > MAX_MESSAGE_BYTES:
                    self._put(
                        Incoming(error="Message exceeds input budget", arrived=time.monotonic())
                    )
                    return
                if not line.endswith("\n"):
                    self._put(
                        Incoming(
                            error="Incomplete newline-delimited frame", arrived=time.monotonic()
                        )
                    )
                    return
                try:
                    value: object = json.loads(
                        line, object_pairs_hook=_object, parse_constant=_constant
                    )
                    _strings(value)
                except (ValueError, RecursionError):
                    item = Incoming(error="Invalid JSON", arrived=time.monotonic())
                else:
                    item = Incoming(value=value, arrived=time.monotonic())
                if not self._put(item):
                    return
            self._put(Incoming(error="Session message budget reached", arrived=time.monotonic()))
        except (OSError, UnicodeError, ValueError):
            self._put(Incoming(error="Cannot read UTF-8 input", arrived=time.monotonic()))
        finally:
            self._put(Incoming(eof=True, arrived=time.monotonic()))

    def receive(self, timeout: float | None = None) -> Incoming:
        """Wait for a complete frame; the reader may still be blocked on an unfinished line."""
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise InputTimeoutError("input deadline reached") from exc

    def send(self, message: dict[str, object]) -> None:
        """Write one bounded strict UTF-8 JSON object and no non-protocol output."""
        encoded = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise ValueError("response exceeds output budget")
        self._output.write(encoded + "\n")
        self._output.flush()

    def close(self) -> None:
        """Stop queued reading without closing caller-owned stdio streams."""
        self._stopped.set()
