"""Deterministic eight-section brief layout within token and byte budgets.

Goal, acceptance criteria and constraints are authoritative: they are rendered verbatim and
never trimmed. The other sections are trimmed only as far as needed, in the order of
`_TRIM_ORDER`, and every omission is marked in the text. Continuation lines are indented so
content can never pose as a section heading. No model is called here.
"""

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace

from agentstack.contracts import (
    BriefDocument,
    ContextBudgetError,
    ContextLimits,
    ContextReference,
    RenderedBrief,
    TokenCounter,
    TokenEstimate,
)


@dataclass(frozen=True)
class _Kept:
    """How much of each trimmable section is rendered."""

    questions: int
    findings: int
    decisions: int
    relevant: int
    failure_chars: int


_TRIM_ORDER = ("questions", "findings", "decisions", "relevant", "failure_chars")


def _indent(text: str) -> str:
    return "\n".join(f"  {line}" for line in text.split("\n"))


def _bullet(text: str) -> str:
    return "- " + _indent(text)[2:]


def _reference(ref: ContextReference) -> str:
    path = ref.path.replace("\n", "\\n").replace("\r", "\\r")
    reason = " ".join(ref.reason.split())
    return f"- {path}:{ref.lines.start}-{ref.lines.end} — {reason}"


def _listed(lines: list[str], omitted: int) -> str:
    if omitted:
        lines = [*lines, f"- ({omitted} omitted to fit the brief budget)"]
    return "\n".join(lines) if lines else "- (none)"


def _newest(items: list[str], keep: int) -> str:
    """Render the newest `keep` items of an oldest-first list."""
    shown = items[len(items) - keep :]
    return _listed([_bullet(item) for item in shown], len(items) - keep)


def _failure(text: str, keep: int) -> str:
    """Render the last `keep` characters: the end of a failure is the useful part."""
    if not text:
        return "(none)"
    if keep >= len(text):
        return _indent(text)
    if keep == 0:
        return "(omitted to fit the brief budget)"
    return "(earlier output omitted)\n" + _indent(text[-keep:])


def _compose(doc: BriefDocument, kept: _Kept) -> str:
    relevant = [_reference(r) for r in doc.relevant[: kept.relevant]]
    sections = [
        ("Goal", _indent(doc.goal)),
        ("Acceptance criteria", _listed([_bullet(a) for a in doc.acceptance], 0)),
        ("Relevant files", _listed(relevant, len(doc.relevant) - kept.relevant)),
        ("Constraints", _listed([_bullet(c) for c in doc.constraints], 0)),
        ("Findings", _newest(doc.findings, kept.findings)),
        ("Decisions", _newest(doc.decisions, kept.decisions)),
        ("Last failure", _failure(doc.last_failure, kept.failure_chars)),
        ("Open questions", _newest(doc.open_questions, kept.questions)),
    ]
    header = f"# Brief {doc.task_id} r{doc.revision}\n"
    if doc.privacy_locked:
        header += "\nPrivacy: local agents only.\n"
    return header + "".join(f"\n## {title}\n{body}\n" for title, body in sections)


def _largest_fit(upper: int, fits: Callable[[int], bool]) -> int | None:
    """Return the largest n in [0, upper] with fits(n), assuming fits is monotonic."""
    if not fits(0):
        return None
    low, high = 0, upper
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    return low


def render_brief(doc: BriefDocument, counter: TokenCounter, limits: ContextLimits) -> RenderedBrief:
    """Render `doc` within `limits`; raise ContextBudgetError if requirements cannot fit."""

    def measure(kept: _Kept) -> tuple[str, TokenEstimate, bool]:
        text = _compose(doc, kept)
        size = len(text.encode("utf-8"))
        tokens = counter.count(text)
        return text, tokens, size <= limits.brief_bytes and tokens.value <= limits.brief_tokens

    kept = _Kept(
        questions=len(doc.open_questions),
        findings=len(doc.findings),
        decisions=len(doc.decisions),
        relevant=len(doc.relevant),
        failure_chars=len(doc.last_failure),
    )
    text, tokens, ok = measure(kept)
    for name in _TRIM_ORDER:
        if ok:
            break

        def fits_with(n: int, field: str = name, base: _Kept = kept) -> bool:
            return measure(replace(base, **{field: n}))[2]

        best = _largest_fit(getattr(kept, name), fits_with)
        kept = replace(kept, **{name: best or 0})
        text, tokens, ok = measure(kept)
    if not ok:
        raise ContextBudgetError(
            "goal, acceptance criteria and constraints do not fit the brief budget "
            f"({limits.brief_tokens} tokens, {limits.brief_bytes} bytes)"
        )
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return RenderedBrief(text=text, content_sha256=digest, tokens=tokens)
