"""Keyword signals shared by the L1 rules, tier bumps and the heuristic classifier (B1 helper)."""

import re

QUESTION_START = re.compile(
    r"^\s*(?:what|why|how|where|when|which|who|whose|is|are|does|do|did|can|could|should|"
    r"would|will|explain)\b",
    re.IGNORECASE,
)
READONLY = re.compile(r"\b(?:review|explain|audit)\w*", re.IGNORECASE)
TIER1_HINT = re.compile(
    r"\b(?:docstrings?|typos?|format(?:ting)?|commit messages?|lint(?:ing)?)\b", re.IGNORECASE
)
REPO_SWEEP = re.compile(
    r"\b(?:audit|trace|map)\b(?:\s+\w+){0,3}?\s+(?:the\s+)?(?:repo|repository|codebase)\b",
    re.IGNORECASE,
)
SENSITIVE_CODE = re.compile(
    r"\b(?:security|secur\w+|auth\w*|oauth|login|passwords?|crypto\w*|encrypt\w*|permissions?|"
    r"concurren\w+|thread\w*|mutex\w*|deadlocks?|race conditions?|migrations?|migrat\w+)\b",
    re.IGNORECASE,
)
DESIGN = re.compile(
    r"\b(?:design|architect\w*|redesign|rewrite|overhaul|migrat\w+)\b", re.IGNORECASE
)
EPIC = re.compile(
    r"\b(?:epic|whole (?:app|application|system)|across the (?:entire )?"
    r"(?:codebase|repo|repository))\b",
    re.IGNORECASE,
)


def is_question(text: str) -> bool:
    """True if `text` reads as a question: it ends with `?` or starts with a question word."""
    return text.rstrip().endswith("?") or bool(QUESTION_START.match(text))


def word_count(text: str) -> int:
    """Number of whitespace-separated words in `text`."""
    return len(text.split())
