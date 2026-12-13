"""Bounded newline JSON-RPC input/output with absolute waits, including partial-line input."""

import json
import queue
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import TextIO

from agentstack.cancellation import CancelToken, RequestCancelledError
from agentstack.surfaces.mcp_output import OutputWriter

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
        self._source = source
        self._writer = OutputWriter(output)
        self._queue: queue.Queue[Incoming] = queue.Queue(maxsize=16)
        self._stopped = threading.Event()
        self._state_lock = threading.Lock()
        self._active: tuple[object, CancelToken] | None = None
        self._ended = False
        self._cancellations: deque[tuple[object, float]] = deque(maxlen=32)
        self._reader = threading.Thread(target=self._read, daemon=True, name="agentstack-mcp-input")
        self._reader.start()

    def _put(self, item: Incoming) -> bool:
        if self._stopped.is_set():
            return False
        try:
            self._queue.put_nowait(item)
            return True
        except queue.Full:
            # Never block the reader behind queued calls while an active call keeps
            # running: overflow closes this connection and cancels its current work.
            self._end_input()
            return False

    def _end_input(self) -> None:
        with self._state_lock:
            self._ended = True
            if self._active is not None:
                self._active[1].cancel()

    def _notice(self, value: object, arrived: float) -> None:
        if not isinstance(value, dict) or value.get("jsonrpc") != "2.0" or "id" in value:
            return
        if value.get("method") != "notifications/cancelled":
            return
        params = value.get("params")
        if not isinstance(params, dict):
            return
        request_id = params.get("requestId")
        if type(request_id) not in (str, int):
            return
        with self._state_lock:
            self._cancellations.append((request_id, arrived))
            if self._active is not None:
                active_id, token = self._active
                if type(active_id) is type(request_id) and active_id == request_id:
                    token.cancel()

    @property
    def disconnected(self) -> bool:
        """Whether EOF, invalid transport input or queue overflow closed client input."""
        with self._state_lock:
            return self._ended

    def activate(self, request_id: object, token: CancelToken, arrived: float) -> None:
        """Bind one call to reader cancellation, including notices queued after that call."""
        with self._state_lock:
            self._active = request_id, token
            if self._ended or any(
                when >= arrived and type(previous) is type(request_id) and previous == request_id
                for previous, when in self._cancellations
            ):
                token.cancel()

    def deactivate(self, token: CancelToken) -> None:
        """Remove exactly this completed call's cancellation binding."""
        with self._state_lock:
            if self._active is not None and self._active[1] is token:
                self._active = None

    def _read(self) -> None:
        try:
            for _ in range(MAX_MESSAGES):
                line = self._source.readline(MAX_MESSAGE_BYTES + 1)
                if not line:
                    self._end_input()
                    self._put(Incoming(eof=True, arrived=time.monotonic()))
                    return
                if len(line.encode("utf-8")) > MAX_MESSAGE_BYTES:
                    self._end_input()
                    self._put(
                        Incoming(error="Message exceeds input budget", arrived=time.monotonic())
                    )
                    return
                if not line.endswith("\n"):
                    self._end_input()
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
                    arrived = time.monotonic()
                    self._notice(value, arrived)
                    item = Incoming(value=value, arrived=arrived)
                if not self._put(item):
                    return
            self._put(Incoming(error="Session message budget reached", arrived=time.monotonic()))
        except (OSError, UnicodeError, ValueError):
            self._put(Incoming(error="Cannot read UTF-8 input", arrived=time.monotonic()))
        finally:
            self._end_input()
            self._put(Incoming(eof=True, arrived=time.monotonic()))

    def receive(self, timeout: float | None = None) -> Incoming:
        """Wait for a complete frame; the reader may still be blocked on an unfinished line."""
        if self.disconnected and self._queue.empty():
            return Incoming(eof=True, arrived=time.monotonic())
        try:
            return self._queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise InputTimeoutError("input deadline reached") from exc

    def send(self, message: dict[str, object]) -> None:
        """Write one bounded strict UTF-8 JSON object and no non-protocol output."""
        encoded = json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise ValueError("response exceeds output budget")
        with self._state_lock:
            active = self._active
        result = message.get("result")
        cancelled_reply = isinstance(result, dict) and result.get("isError") is True

        def check() -> None:
            # The writer rechecks immediately before committing to an emission.
            # No caller-owned write or flush runs while holding this state lock.
            with self._state_lock:
                if self._stopped.is_set():
                    raise BrokenPipeError("output connection closed")
                if active is not None:
                    if self._ended:
                        raise EOFError("client input closed")
                    if active[1].is_set() and not cancelled_reply:
                        raise RequestCancelledError("request cancelled")

        try:
            self._writer.send(encoded + "\n", check)
        except BaseException:
            # Returning to the service's caller is essential: its runtime cleanup
            # cannot run on the daemon writer. Never retry a stalled connection.
            self._end_input()
            self.close()
            raise

    def close(self) -> None:
        """Stop queued reading without closing caller-owned stdio streams."""
        self._stopped.set()
        self._writer.close()
