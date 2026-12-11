"""Typed fakes and builders shared by the B2 M4 tests (no tests inside)."""

import hashlib
from collections.abc import Sequence

from agentstack.contracts import (
    ContextPack,
    ContextReference,
    LineRange,
    LocalTextResult,
    TaskSpec,
    TokenEstimate,
    TokenUsage,
)

DIGEST = hashlib.sha256(b"x").hexdigest()
REPORTED = TokenUsage(input_tokens=100, output_tokens=20, method="reported", identity="fake-llm")


class FakeCounter:
    """Four UTF-8 bytes per token, labeled as an estimate."""

    def count(self, text: str) -> TokenEstimate:
        value = (len(text.encode("utf-8")) + 3) // 4
        return TokenEstimate(value=value, method="estimate", identity="fake-counter-v1")


class FakeLocal:
    """Scripted local text service that records every call."""

    identity = "fake-llm"

    def __init__(
        self,
        text: str = "short summary",
        *,
        usage: TokenUsage = REPORTED,
        error: Exception | None = None,
    ) -> None:
        self.text = text
        self.usage = usage
        self.error = error
        self.calls: list[tuple[str, int, float | None]] = []

    def summarize(self, text: str, *, max_tokens: int, deadline: float | None) -> LocalTextResult:
        self.calls.append((text, max_tokens, deadline))
        if self.error is not None:
            raise self.error
        return LocalTextResult(text=self.text, usage=self.usage)


def make_ref(path: str = "src/app.py", start: int = 3, end: int = 9) -> ContextReference:
    return ContextReference(
        path=path,
        lines=LineRange(start=start, end=end),
        content_sha256=DIGEST,
        reason="defines the handler",
    )


def make_pack(task_id: str = "t1", refs: Sequence[ContextReference] | None = None) -> ContextPack:
    return ContextPack(
        task_id=task_id,
        snapshot_id=DIGEST,
        references=[make_ref()] if refs is None else list(refs),
        tokens=FakeCounter().count("refs"),
        complete=True,
    )


def make_task(task_id: str = "t1", text: str = "Fix the login handler") -> TaskSpec:
    return TaskSpec(id=task_id, text=text)
