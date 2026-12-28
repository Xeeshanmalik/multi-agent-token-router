"""One bounded writer isolates caller cleanup from backpressure on caller-owned stdout."""

import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TextIO

OUTPUT_TIMEOUT_S = 5.0
_WAIT_S = 0.01


@dataclass
class _Frame:
    text: str
    before_write: Callable[[], None]
    done: threading.Event = field(default_factory=threading.Event)
    error: BaseException | None = None


class OutputWriter:
    """Serialize bounded frames without making processing wait indefinitely for an OS write."""

    def __init__(self, output: TextIO) -> None:
        self._output = output
        self._pending: queue.Queue[_Frame] = queue.Queue(maxsize=1)
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="agentstack-mcp-output")
        self._thread.start()

    def send(self, text: str, check: Callable[[], None]) -> None:
        """Wait cooperatively for one frame, with a fixed total output wait budget."""
        check()
        if self._closed.is_set():
            raise BrokenPipeError("output connection closed")
        frame = _Frame(text, check)
        try:
            self._pending.put_nowait(frame)
        except queue.Full as exc:
            raise BrokenPipeError("output queue budget reached") from exc
        deadline = time.monotonic() + OUTPUT_TIMEOUT_S
        while not frame.done.wait(min(_WAIT_S, max(0.0, deadline - time.monotonic()))):
            check()
            if self._closed.is_set():
                raise BrokenPipeError("output connection closed")
            if time.monotonic() >= deadline:
                raise BrokenPipeError("output deadline reached")
        if frame.error is not None:
            raise frame.error

    def _run(self) -> None:
        while not self._closed.is_set():
            try:
                frame = self._pending.get(timeout=_WAIT_S)
            except queue.Empty:
                continue
            try:
                if self._closed.is_set():
                    raise BrokenPipeError("output connection closed")
                # This is the emission boundary. It never holds connection state
                # while invoking caller-owned I/O, which may block forever.
                frame.before_write()
                written = self._output.write(frame.text)
                if written != len(frame.text):
                    raise BrokenPipeError("incomplete output frame")
                # An already-started write cannot be interrupted safely. Once it
                # returns after abandonment, perform no further caller-owned I/O.
                if not self._closed.is_set():
                    self._output.flush()
            except BaseException as exc:
                frame.error = exc
            finally:
                frame.done.set()

    def close(self) -> None:
        """Abandon pending output without closing caller streams or waiting for blocked I/O."""
        self._closed.set()
