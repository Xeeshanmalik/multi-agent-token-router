"""Local-only, bounded compression of non-authoritative brief content.

The local service is asked only when content is oversized. If it is absent, late, failing or
returns nothing, a deterministic truncation is used instead. Usage is reported truthfully:
no call means `no_calls`; a failed call means `unknown`, never zero.
"""

import time

from agentstack.contracts import ContextBudgetError, LocalTextService, TokenCounter, TokenUsage

FAILURE_CHARS = 1200
FAILURE_TOKENS = 300
FINDINGS_CHARS = 2000
FINDINGS_TOKENS = 200
KEEP_VERBATIM = 5
_INPUT_CHARS = 16000
_NO_CALLS = TokenUsage(input_tokens=0, output_tokens=0, method="no_calls")


def _sum(first: int | None, second: int | None) -> int | None:
    return None if first is None or second is None else first + second


def combine_usage(usages: list[TokenUsage]) -> TokenUsage:
    """Add the usage of several calls; any unknown makes the total unknown."""
    calls = [u for u in usages if u.method != "no_calls"]
    if not calls:
        return _NO_CALLS
    if any(u.method == "unknown" for u in calls):
        return TokenUsage()
    total = calls[0]
    for usage in calls[1:]:
        methods = {total.method, usage.method}
        weakest = next(m for m in ("estimate", "tokenizer", "reported") if m in methods)
        tokens_in = _sum(total.input_tokens, usage.input_tokens)
        tokens_out = _sum(total.output_tokens, usage.output_tokens)
        if tokens_in is None and tokens_out is None:
            return TokenUsage()
        total = TokenUsage(
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            method=weakest,
            identity=total.identity if total.identity == usage.identity else None,
        )
    return total


class Compressor:
    """Compresses content for one brief revision and records the usage it caused."""

    def __init__(
        self, local: LocalTextService | None, counter: TokenCounter, deadline: float | None
    ) -> None:
        self._local = local
        self._counter = counter
        self._deadline = deadline
        self._usages: list[TokenUsage] = []

    @property
    def usage(self) -> TokenUsage:
        """Usage of every local call made so far."""
        return combine_usage(self._usages)

    def _summarize(self, text: str, max_tokens: int, max_chars: int) -> str | None:
        """Return a local summary within both bounds, or None to use the fallback."""
        if self._local is None:
            return None
        if self._deadline is not None and time.monotonic() >= self._deadline:
            return None
        try:
            result = self._local.summarize(
                text[-_INPUT_CHARS:], max_tokens=max_tokens, deadline=self._deadline
            )
        except Exception:  # any local failure falls back; usage of that call is unknown
            self._usages.append(TokenUsage())
            return None
        self._usages.append(result.usage)
        summary = result.text.strip()
        if not summary or len(summary) > max_chars:
            return None
        if self._counter.count(summary).value > max_tokens:
            return None
        return summary

    def failure(self, text: str) -> str:
        """Bound a failure report: unchanged if small, else summarized or its tail."""
        if len(text) <= FAILURE_CHARS and self._counter.count(text).value <= FAILURE_TOKENS:
            return text
        summary = self._summarize(text, FAILURE_TOKENS, FAILURE_CHARS)
        if summary is not None:
            return summary
        tail = text[-FAILURE_CHARS:]
        if self._counter.count("").value > FAILURE_TOKENS:
            raise ContextBudgetError("the failure counter cannot represent an empty report")
        low, high = 0, len(tail)
        while low < high:
            keep = (low + high + 1) // 2
            if self._counter.count(tail[-keep:]).value <= FAILURE_TOKENS:
                low = keep
            else:
                high = keep - 1
        return tail[-low:] if low else ""

    def findings(self, items: list[str]) -> list[str]:
        """Bound oldest-first findings: keep the newest verbatim and condense the rest."""
        if sum(len(i) for i in items) <= FINDINGS_CHARS:
            return items
        older, newest = items[:-KEEP_VERBATIM], items[-KEEP_VERBATIM:]
        if older:
            summary = self._summarize("\n".join(older), FINDINGS_TOKENS, FINDINGS_CHARS // 2)
            if summary is not None:
                return [f"Earlier findings (summarized): {' '.join(summary.split())}", *newest]
        kept: list[str] = []
        used = 0
        for item in reversed(items):
            if kept and used + len(item) > FINDINGS_CHARS:
                break
            kept.append(item[:FINDINGS_CHARS])
            used += len(item)
        return kept[::-1]
