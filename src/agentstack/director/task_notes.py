"""Minimal task notes for the next provider, and the bounded local failure summary.

The notes hold the goal, one line per earlier attempt and the last failure. They never hold a
transcript: raw logs stay on disk and are not read here. The next provider gets the notes by
reference (`TaskSpec.brief_path`).
"""

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from agentstack.director.orchestration_types import Clock

NOTES_SUBDIR = Path(".agentstack") / "notes"
MAX_TAIL_LINES = 200
SUMMARY_TOKENS = 300
CHARS_PER_TOKEN = 4
_GOAL_CHARS = 800
_RESULT_WORDS = 40
_MAX_RESULTS = 12


def clip_words(text: str, limit: int) -> str:
    """The first `limit` words of `text`, single-spaced."""
    words = text.split()
    return " ".join(words[:limit]) + (" …" if len(words) > limit else "")


def _clip_chars(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _fallback_summary(lines: list[str], limit: int) -> str:
    """Deterministic: the last whole lines that fit the character budget, oldest first."""
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        text = line.rstrip()
        if not text:
            continue
        if used + len(text) + 1 > limit:
            break
        kept.append(text)
        used += len(text) + 1
    if not kept and lines:
        return _clip_chars(lines[-1].strip(), limit)
    return "\n".join(reversed(kept))


def summarize_failure(
    tail: str, summarize: Callable[[str, int, float | None], str], clock: Clock
) -> str:
    """Summarize at most the last 200 lines of `tail` locally to <=300 tokens.

    The injected local summarizer gets the token budget and the absolute deadline. If the
    deadline already passed, it fails, or it returns nothing, a bounded deterministic fallback
    (the last lines that fit) is used instead.
    """
    lines = tail.splitlines()[-MAX_TAIL_LINES:]
    if not any(line.strip() for line in lines):
        return ""
    limit = SUMMARY_TOKENS * CHARS_PER_TOKEN
    if not clock.expired():
        try:
            text = summarize("\n".join(lines), SUMMARY_TOKENS, clock.deadline).strip()
        except Exception:
            text = ""
        if text:
            return _clip_chars(text, limit)
    return _fallback_summary(lines, limit)


class TaskNotes:
    """Goal, per-attempt result lines and the last failure for one task."""

    def __init__(self, directory: Path, task_id: str, goal: str) -> None:
        self.path = directory / f"{task_id}.md"
        self._goal = _clip_chars(" ".join(goal.split()), _GOAL_CHARS)
        self._results: list[str] = []
        self._failure = ""

    @property
    def has_failure(self) -> bool:
        """True once a failure was recorded, so the next attempt should be given the notes."""
        return bool(self._failure)

    def add_result(self, line: str) -> None:
        """Record one attempt's one-line outcome (oldest lines drop out past a small cap)."""
        self._results.append(clip_words(line, _RESULT_WORDS))
        del self._results[:-_MAX_RESULTS]

    def set_failure(self, text: str) -> None:
        """Replace the last-failure section (already bounded by the caller)."""
        self._failure = text

    def render(self) -> str:
        """The notes document."""
        results = "\n".join(f"- {line}" for line in self._results) or "- none yet"
        return (
            f"# Task notes\n\n## Goal\n{self._goal}\n\n## Earlier attempts\n{results}\n\n"
            f"## Last failure\n{self._failure or 'none'}\n"
        )

    def write(self) -> Path:
        """Atomically write the notes and return their path."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".notes-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(self.render())
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return self.path
