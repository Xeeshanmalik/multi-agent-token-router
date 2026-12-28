"""Cooperative per-request cancellation shared by stdio and native execution boundaries."""

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar


class CancelToken:
    """A thread-safe signal; requesting cancellation never asynchronously kills another thread."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        """Request cooperative interruption and resource cleanup."""
        self._event.set()

    def is_set(self) -> bool:
        """Return whether cancellation has been requested."""
        return self._event.is_set()


class RequestCancelledError(KeyboardInterrupt):
    """Interrupt the active runtime through its existing cancellation/finally cleanup paths."""


_current: ContextVar[CancelToken | None] = ContextVar(
    "agentstack_request_cancellation", default=None
)


def current_cancellation() -> CancelToken | None:
    """Read the processing thread's active request signal."""
    return _current.get()


def check_cancelled() -> None:
    """Interrupt before further work if the active request was cancelled."""
    signal = _current.get()
    if signal is not None and signal.is_set():
        raise RequestCancelledError("request cancelled")


@contextmanager
def cancellation_scope(token: CancelToken) -> Iterator[None]:
    """Bind cancellation to this call/thread only, restoring the previous request on exit."""
    previous = _current.set(token)
    try:
        check_cancelled()
        yield
    finally:
        _current.reset(previous)


class _CombinedToken(CancelToken):
    def __init__(self, first: CancelToken, second: CancelToken) -> None:
        super().__init__()
        self._tokens = (first, second)

    def is_set(self) -> bool:
        """Either the explicit local cancel token or the enclosing request can stop a call."""
        return super().is_set() or any(token.is_set() for token in self._tokens)


def combine_cancellation(explicit: CancelToken | None) -> CancelToken | None:
    """Preserve an explicit token while also honoring an enclosing request's lifetime."""
    active = current_cancellation()
    if active is None or active is explicit:
        return explicit
    return active if explicit is None else _CombinedToken(explicit, active)
