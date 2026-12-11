"""One-line file purposes from the injected local text service, with a labelled fallback (B1).

Each call is local-only (the coordinator's shared client and FIFO gate), carries the absolute
deadline and `max_tokens=purpose_tokens`, and its result is collapsed to one line, redacted and
trimmed until the injected counter accepts it. After the first failure, or once the deadline has
passed, the remaining purposes use the deterministic fallback; usage is never invented.
"""

import hashlib
import time
from collections.abc import Sequence
from dataclasses import dataclass, field

from agentstack.contracts import LocalTextService, MapSymbol, TokenCounter, TokenUsage
from agentstack.director.routing_secrets import redact

PURPOSE_VERSION = "purpose/1"
FALLBACK_IDENTITY = "fallback/deterministic"
MAX_PURPOSE_CHARS = 300
INPUT_SOURCE_CHARS = 4000
INPUT_SYMBOLS = 30
MAX_IDENTITY_CHARS = 300


@dataclass(frozen=True)
class Purpose:
    """A purpose line and the summarizer identity that produced it."""

    text: str
    identity: str


@dataclass
class PurposeWriter:
    """Generates purposes for one build, tracking failures and call usage."""

    local: LocalTextService | None
    counter: TokenCounter
    max_tokens: int
    deadline: float | None
    identity: str
    fallback_identity: str
    usages: list[TokenUsage] = field(default_factory=list)
    fallbacks: int = 0
    failure: str | None = None

    def purpose(
        self, path: str, language: str, symbols: Sequence[MapSymbol], source: str
    ) -> Purpose:
        """Summarize one file locally, or fall back deterministically."""
        if self.local is None:
            self.failure = self.failure or "no local text service"
        elif (
            self.failure is None and self.deadline is not None and time.monotonic() >= self.deadline
        ):
            self.failure = "deadline reached"
        if self.local is None or self.failure is not None:
            return self._fallback(language, symbols)
        prompt = _prompt(path, language, symbols, source)
        try:
            result = self.local.summarize(
                prompt, max_tokens=self.max_tokens, deadline=self.deadline
            )
        except Exception:  # any local failure degrades to the fallback, never escalates
            self.usages.append(TokenUsage())  # a failed call's consumption is unknown
            self.failure = "local text service failed"
            return self._fallback(language, symbols)
        self.usages.append(result.usage)
        line = self._fit(result.text)
        if not line:
            return self._fallback(language, symbols)
        return Purpose(line, self.identity)

    def _fallback(self, language: str, symbols: Sequence[MapSymbol]) -> Purpose:
        self.fallbacks += 1
        return Purpose(self._fit(fallback_text(language, symbols)), self.fallback_identity)

    def _fit(self, text: str) -> str:
        words = redact(" ".join(text.split()))[:MAX_PURPOSE_CHARS].split()
        while words and self.counter.count(" ".join(words)).value > self.max_tokens:
            words.pop()
        return " ".join(words)


def fallback_text(language: str, symbols: Sequence[MapSymbol]) -> str:
    """Deterministic purpose built from the language and top-level symbol names only."""
    top = [s.name for s in symbols if "." not in s.name]
    if not top:
        return f"{language} file"
    return f"{language} file defining {', '.join(top[:8])}"


def _prompt(path: str, language: str, symbols: Sequence[MapSymbol], source: str) -> str:
    names = ", ".join(s.name for s in symbols[:INPUT_SYMBOLS]) or "none"
    return (
        "Describe this file's purpose in one short line.\n"
        f"Path: {path}\nLanguage: {language}\nSymbols: {names}\n---\n"
        f"{source[:INPUT_SOURCE_CHARS]}"
    )


def combined_usage(usages: Sequence[TokenUsage]) -> TokenUsage:
    """Sum usages only when every call reports counts the same way; otherwise unknown."""
    if not usages:
        return TokenUsage(input_tokens=0, output_tokens=0, method="no_calls")
    methods = {(u.method, u.identity) for u in usages}
    inputs = [u.input_tokens for u in usages]
    outputs = [u.output_tokens for u in usages]
    if len(methods) != 1 or any(v is None for v in [*inputs, *outputs]):
        return TokenUsage()
    method, identity = methods.pop()
    if method in ("unknown", "no_calls"):
        return TokenUsage()
    return TokenUsage(
        input_tokens=sum(v for v in inputs if v is not None),
        output_tokens=sum(v for v in outputs if v is not None),
        method=method,
        identity=identity,
    )


def summarizer_identity(service: str, max_tokens: int, counter_id: str) -> str:
    """Identity of a purpose generator: service, prompt version, token cap and counter.

    Identities longer than the record limit are replaced by their SHA-256.
    """
    identity = f"{service};{PURPOSE_VERSION};max_tokens={max_tokens};counter={counter_id}"
    if len(identity) <= MAX_IDENTITY_CHARS:
        return identity
    return "sha256:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
