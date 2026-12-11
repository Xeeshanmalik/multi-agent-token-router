"""Literal search terms taken from the task text and classifier hints."""

import re
from collections.abc import Sequence

MAX_TERMS = 24
_MAX_TEXT = 16_000
_MAX_TERM = 80
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_PATHLIKE = re.compile(r"[A-Za-z0-9_.\-/]*[A-Za-z0-9_\-]\.[A-Za-z0-9]{1,8}\b")
_PARTS = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
_STOPWORDS = frozenset(
    """add all also and any are because been but can code could does file files fix for from
    get has have how into its make not now our please should some that the their them then
    there these this those use using was what when where which while why will with would
    you""".split()  # noqa: SIM905 - a word list reads better than a long literal
)


def subwords(name: str) -> list[str]:
    """Lowercase parts of a snake_case or CamelCase identifier."""
    return [p.lower() for chunk in name.split("_") for p in _PARTS.findall(chunk)]


def mentioned_paths(texts: Sequence[str]) -> list[str]:
    """Path-looking tokens (something with a file extension), lowercased, in order."""
    found = (m.group(0).lower() for t in texts for m in _PATHLIKE.finditer(t[:_MAX_TEXT]))
    return list(dict.fromkeys(p.removeprefix("./") for p in found))


def extract_terms(task_text: str, hints: Sequence[str] = ()) -> list[str]:
    """Distinct lowercase terms, hints first, whole identifiers before their parts."""
    terms: dict[str, None] = {}
    words = [w for text in (*hints, task_text) for w in _WORD.findall(text[:_MAX_TEXT])]
    parts = [p for w in words for p in subwords(w)]
    for candidate in (*words, *parts):
        term = candidate.lower()
        if 3 <= len(term) <= _MAX_TERM and term not in _STOPWORDS:
            terms.setdefault(term)
        if len(terms) == MAX_TERMS:
            break
    return list(terms)
