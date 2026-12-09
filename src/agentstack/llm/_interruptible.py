"""Keep synchronous HTTP reads interruptible while retaining their FIFO permit until cleanup."""

import contextlib
import queue
import socket
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass
class _Result[T]:
    value: T


@dataclass
class _Failure:
    error: BaseException


class CallControl[T]:
    """Share cancellation, the active request limit and its socket with a waiting caller."""

    def __init__(self, check: Callable[["CallControl[T]"], float]) -> None:
        self.events: queue.Queue[_Result[T] | _Failure | str] = queue.Queue()
        self.stopped = threading.Event()
        self._check = check
        self._limit: float | None = None
        self._socket: socket.socket | None = None
        self._lock = threading.Lock()

    @property
    def limit(self) -> float | None:
        """The active request's absolute timeout, or None during retry backoff."""
        with self._lock:
            return self._limit

    def begin(self, limit: float) -> None:
        """Publish the limit before starting a new HTTP request."""
        with self._lock:
            self._limit = limit
            self._socket = None

    def end(self) -> None:
        """Clear the socket only after the response has been closed by its reader."""
        with self._lock:
            self._limit = None
            self._socket = None

    def check(self) -> float:
        """Raise on cancellation/timeout, otherwise return the next caller wait interval."""
        return self._check(self)

    def emit(self, text: str) -> None:
        """Deliver text to the caller thread instead of invoking user code in the reader."""
        self.events.put(text)

    def pause(self, seconds: float) -> None:
        """Allow cancellation to interrupt ordinary retry backoff."""
        self.stopped.wait(seconds)
        self.check()

    def trace(self, event: str, info: dict[str, Any]) -> None:
        """Capture the socket through HTTPX's documented connection trace extension."""
        if event not in ("connection.connect_tcp.complete", "connection.start_tls.complete"):
            return
        stream = info.get("return_value")
        if stream is None:
            return
        connection = stream.get_extra_info("socket")
        if isinstance(connection, socket.socket):
            with self._lock:
                self._socket = connection
            if self.stopped.is_set():
                self.abort()

    def abort(self) -> None:
        """Wake real network reads; custom transports retain their permit until they exit."""
        self.stopped.set()
        with self._lock:
            connection = self._socket
        if connection is not None:
            with contextlib.suppress(OSError):
                connection.shutdown(socket.SHUT_RDWR)


def run_interruptible[T](
    operation: Callable[[CallControl[T]], T],
    check: Callable[[CallControl[T]], float],
    on_exit: Callable[[], None],
    on_delta: Callable[[str], None] | None,
) -> T:
    """Run I/O in a reader thread; bound the caller and release its permit after I/O exits."""
    control = CallControl(check)

    def read() -> None:
        event: _Result[T] | _Failure
        try:
            event = _Result(operation(control))
        except BaseException as exc:
            event = _Failure(exc)
        finally:
            on_exit()
        control.events.put(event)

    worker = threading.Thread(target=read, name="agentstack-local-read", daemon=True)
    try:
        worker.start()
    except BaseException:
        on_exit()
        raise
    try:
        while True:
            wait = control.check()
            try:
                event = control.events.get(timeout=wait)
            except queue.Empty:
                continue
            control.check()
            if isinstance(event, _Failure):
                raise event.error
            if isinstance(event, str):
                if on_delta is not None:
                    on_delta(event)
            else:
                return event.value
    except BaseException:
        control.abort()
        raise
