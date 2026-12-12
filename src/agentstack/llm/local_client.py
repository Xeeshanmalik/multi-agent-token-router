"""OpenAI-compatible client for the local model server (§5.3).

Synchronous API over an interruptible HTTP reader; cancellation also wakes blocked socket reads.
Calls share a FIFO concurrency gate (`local.max_concurrency`), carry a timeout, retry transient
failures, ask for JSON-schema output when given a schema, and capture token usage. The
`reasoning_effort` field is set on every call through a per-backend mapper.
"""

import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any, Literal, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from agentstack.config import ReasoningEffort
from agentstack.llm._interruptible import CallControl, run_interruptible
from agentstack.llm._stream_guard import GuardedStream, parse_sse

T = TypeVar("T", bound=BaseModel)
ReasoningMapper = Callable[[str], dict[str, Any]]
Message = dict[str, str]
RETRY_STATUSES = {429, 500, 502, 503, 504}


class LocalClientError(RuntimeError):
    """A local model call failed (after retries), timed out or returned unusable output."""


class CancelledError(LocalClientError):
    """The call was cancelled through its `CancelToken`."""


class DeadlineExceededError(LocalClientError):
    """The caller's absolute `deadline` passed (queueing, retries, backoff or streaming)."""


class CancelToken:
    """Set from another thread to abort a queued or running call."""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        """Request cancellation."""
        self._event.set()

    def is_set(self) -> bool:
        """Return True once cancellation was requested."""
        return self._event.is_set()


class FifoGate:
    """A counting semaphore that admits waiters strictly in arrival order."""

    def __init__(self, permits: int) -> None:
        if permits < 1:
            raise ValueError("permits must be >= 1")
        self._free = permits
        self._queue: deque[object] = deque()
        self._cond = threading.Condition()

    def acquire(self, timeout_s: float, cancel: CancelToken | None = None) -> None:
        """Wait for a permit; raises `CancelledError` or `LocalClientError` (timeout)."""
        if cancel is not None and cancel.is_set():
            raise CancelledError("cancelled before queueing")
        ticket = object()
        deadline = time.monotonic() + timeout_s
        with self._cond:
            self._queue.append(ticket)
            while not (self._free > 0 and self._queue[0] is ticket):
                failure: LocalClientError | None = None
                if cancel is not None and cancel.is_set():
                    failure = CancelledError("cancelled while queued")
                elif (remaining := deadline - time.monotonic()) <= 0:
                    failure = LocalClientError("timed out waiting for a free local model slot")
                if failure is not None:
                    self._queue.remove(ticket)
                    self._cond.notify_all()
                    raise failure
                self._cond.wait(min(remaining, 0.05))
            self._queue.popleft()
            self._free -= 1
            self._cond.notify_all()

    def release(self) -> None:
        """Return a permit."""
        with self._cond:
            self._free += 1
            self._cond.notify_all()


class Usage(BaseModel):
    """Token counts reported by the server."""

    prompt_tokens: int = 0
    completion_tokens: int = 0


class ChatResult(BaseModel):
    """One completed call."""

    text: str
    usage: Usage | None
    duration_s: float
    finish_reason: str | None = None
    reasoning_chars: int = 0
    usage_complete: bool = True


def resolve_concurrency(setting: Literal["auto"] | int, total_ram_gb: float) -> int:
    """Return the slot count: `auto` is 1 on machines with <=32 GB and 2 above."""
    if setting == "auto":
        return 1 if total_ram_gb <= 32 else 2
    return setting


class LocalClient:
    """Chat-completions client for one model on the local server."""

    def __init__(
        self,
        endpoint: str,
        model: str,
        reasoning: ReasoningMapper,
        *,
        max_concurrency: int = 1,
        gate: FifoGate | None = None,
        timeout_s: float = 300.0,
        retries: int = 2,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model = model
        self._reasoning = reasoning
        self._timeout_s = timeout_s
        self._retries = retries
        self._sleep = sleep
        self._gate = gate if gate is not None else FifoGate(max_concurrency)
        self._http = httpx.Client(
            base_url=endpoint,
            transport=transport,
            timeout=httpx.Timeout(timeout_s, connect=5.0),
        )

    def close(self) -> None:
        """Close the underlying connection pool."""
        self._http.close()

    def request_body(
        self,
        messages: list[Message],
        effort: ReasoningEffort,
        schema: dict[str, Any] | None = None,
        schema_name: str = "result",
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        """Build the chat-completions body, including the `reasoning_effort` mapping."""
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": True,
            "stream_options": {"include_usage": True},
            "temperature": 0,
            **self._reasoning(effort),
        }
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if schema is not None:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema, "strict": True},
            }
        return body

    def chat(
        self,
        messages: list[Message],
        *,
        effort: ReasoningEffort,
        schema: dict[str, Any] | None = None,
        max_tokens: int | None = None,
        on_delta: Callable[[str], None] | None = None,
        cancel: CancelToken | None = None,
        deadline: float | None = None,
    ) -> ChatResult:
        """Run one completion, waiting FIFO for a slot; retries transient failures.

        `deadline` is an absolute `time.monotonic()` timestamp bounding the whole call: the
        queue wait, every attempt, the backoff between attempts and the stream itself. Past
        it the call raises `DeadlineExceededError`. A call that is already cancelled or past
        its deadline never sends a request. Without a deadline only `timeout_s` applies.
        """
        body = self.request_body(messages, effort, schema, max_tokens=max_tokens)
        _guard(cancel, deadline)
        wait = self._timeout_s if deadline is None else min(self._timeout_s, deadline - _now())
        try:
            self._gate.acquire(wait, cancel)
        except CancelledError:
            raise
        except LocalClientError as exc:
            if deadline is not None and _now() >= deadline:
                raise DeadlineExceededError(str(exc)) from exc
            raise
        return run_interruptible(
            lambda control: self._with_retries(body, control.emit, cancel, deadline, control),
            lambda control: _wait_budget(control, cancel, deadline),
            self._gate.release,
            on_delta,
        )

    def chat_json(
        self,
        messages: list[Message],
        model_cls: type[T],
        *,
        effort: ReasoningEffort,
        cancel: CancelToken | None = None,
        deadline: float | None = None,
    ) -> T:
        """Run a call constrained to `model_cls`'s JSON schema; retry once on invalid output.

        `deadline` (absolute `time.monotonic()`) covers both attempts, as in `chat`.
        """
        schema = model_cls.model_json_schema()
        last: Exception | None = None
        for _ in range(2):
            result = self.chat(
                messages, effort=effort, schema=schema, cancel=cancel, deadline=deadline
            )
            try:
                return model_cls.model_validate_json(result.text)
            except ValidationError as exc:
                last = exc
        raise LocalClientError(f"model output did not match the schema: {last}")

    # -- internals ------------------------------------------------------------------------

    def _with_retries(
        self,
        body: dict[str, Any],
        on_delta: Callable[[str], None] | None,
        cancel: CancelToken | None,
        deadline: float | None,
        control: CallControl[ChatResult],
    ) -> ChatResult:
        for attempt in range(self._retries + 1):
            control.check()
            _guard(cancel, deadline)
            started = _now()
            try:
                result = self._stream_once(body, on_delta, cancel, started, deadline, control)
                return result.model_copy(update={"usage_complete": attempt == 0})
            except _RetryableError as exc:
                if attempt == self._retries:
                    raise LocalClientError(f"local model unavailable: {exc}") from exc
                delay = 0.5 * 2**attempt
                if deadline is not None and delay >= deadline - _now():
                    raise DeadlineExceededError(
                        f"local model call timed out: deadline reached while retrying ({exc})"
                    ) from exc
                if self._sleep is time.sleep:
                    control.pause(delay)
                else:
                    self._sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover

    def _stream_once(
        self,
        body: dict[str, Any],
        on_delta: Callable[[str], None] | None,
        cancel: CancelToken | None,
        started: float,
        deadline: float | None,
        control: CallControl[ChatResult],
    ) -> ChatResult:
        limit = started + self._timeout_s
        if deadline is not None and deadline < limit:
            limit = deadline
        bound_by_deadline = deadline is not None and limit >= deadline
        timed_out = DeadlineExceededError if bound_by_deadline else LocalClientError
        control.begin(limit)

        def check_receive() -> None:
            control.check()

        parts: list[str] = []
        usage: Usage | None = None
        finish: str | None = None
        reasoning = 0
        try:
            remaining = max(limit - _now(), 0.001)  # a silent server cannot outlast the limit
            timeout = httpx.Timeout(remaining, connect=min(5.0, remaining))
            with self._http.stream(
                "POST",
                "/chat/completions",
                json=body,
                timeout=timeout,
                headers={"Connection": "close"},
                extensions={"trace": control.trace},
            ) as resp:
                check_receive()
                resp.stream = GuardedStream(resp.stream, check_receive)
                if resp.status_code in RETRY_STATUSES:
                    raise _RetryableError(f"HTTP {resp.status_code}")
                if resp.status_code >= 400:
                    detail = resp.read().decode(errors="replace")[:300]
                    raise LocalClientError(f"HTTP {resp.status_code}: {detail}")
                for line in resp.iter_lines():
                    check_receive()
                    chunk = parse_sse(line)
                    if chunk is None:
                        continue
                    if (u := chunk.get("usage")) is not None:
                        usage = Usage.model_validate(u)
                    for choice in chunk.get("choices", []):
                        delta = choice.get("delta") or {}
                        reasoning += len(
                            delta.get("reasoning") or delta.get("reasoning_content") or ""
                        )
                        if text := delta.get("content"):
                            parts.append(text)
                            if on_delta is not None:
                                on_delta(text)
                        finish = choice.get("finish_reason") or finish
        except httpx.TimeoutException as exc:
            raise timed_out(f"local model call timed out: {exc}") from exc
        except httpx.TransportError as exc:
            if parts:
                raise LocalClientError(f"connection lost mid-response: {exc}") from exc
            raise _RetryableError(str(exc)) from exc
        finally:
            control.end()
        return ChatResult(
            text="".join(parts),
            usage=usage,
            duration_s=_now() - started,
            finish_reason=finish,
            reasoning_chars=reasoning,
        )


def _now() -> float:
    return time.monotonic()


def _guard(cancel: CancelToken | None, deadline: float | None) -> None:
    """Raise before any request is sent if the call is cancelled or past its deadline."""
    if cancel is not None and cancel.is_set():
        raise CancelledError("cancelled before sending")
    if deadline is not None and _now() >= deadline:
        raise DeadlineExceededError("local model call timed out: deadline reached before sending")


def _wait_budget(
    control: CallControl[ChatResult], cancel: CancelToken | None, deadline: float | None
) -> float:
    if control.stopped.is_set() or (cancel is not None and cancel.is_set()):
        raise CancelledError("cancelled while running")
    remaining = deadline - _now() if deadline is not None else float("inf")
    if remaining <= 0:
        raise DeadlineExceededError("local model call timed out: deadline reached")
    limit = control.limit
    request_remaining = limit - _now() if limit is not None else float("inf")
    if request_remaining <= 0:
        raise LocalClientError("local model call timed out")
    return min(0.01, remaining, request_remaining)


class _RetryableError(Exception):
    """Internal: a failure worth retrying before any output was received."""


def probe_reasoning(
    endpoint: str,
    model: str,
    candidates: dict[str, ReasoningMapper],
    *,
    transport: httpx.BaseTransport | None = None,
    prompt: str = "What is 17 times 23? Answer in one line.",
) -> str | None:
    """Return the name of the first mapper whose `off` stops the model's thinking.

    A mapper passes if `high` streams reasoning and `off` streams at most half as much (measured
    in `reasoning` / `reasoning_content` characters). Used by `doctor --bench` against a live
    server; returns None if no mapping has an effect.
    """
    messages = [{"role": "user", "content": prompt}]
    for name, mapper in candidates.items():
        client = LocalClient(endpoint, model, mapper, transport=transport, retries=0)
        try:
            off = client.chat(messages, effort="off", max_tokens=400)
            high = client.chat(messages, effort="high", max_tokens=400)
        except LocalClientError:
            continue
        finally:
            client.close()
        if high.reasoning_chars > 0 and off.reasoning_chars <= high.reasoning_chars // 2:
            return name
    return None
