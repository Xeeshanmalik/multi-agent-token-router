"""Deterministic scoring of mapped files and their line ranges."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from agentstack.context.select_terms import subwords
from agentstack.contracts import LineRange, MapFile, MapSymbol

MAX_RANGES_PER_FILE = 5
MAX_RANGE_LINES = 200
_CONTEXT_LINES = 3
_HEAD_LINES = 40
_REASON_CHARS = 200


@dataclass(frozen=True)
class Candidate:
    """One ranked range of one file."""

    file: MapFile
    lines: LineRange
    reason: str


def _symbol_score(symbol: MapSymbol, terms: Sequence[str]) -> tuple[int, list[str]]:
    name = symbol.name.lower()
    parts = set(subwords(symbol.name))
    exact = [t for t in terms if t == name]
    partial = [t for t in terms if t != name and t in parts]
    return 30 * len(exact) + 12 * len(partial), exact + partial


def _path_score(path: str, terms: Sequence[str], mentioned: Sequence[str]) -> tuple[int, list[str]]:
    lower = path.lower()
    pure = PurePosixPath(lower)
    named = any(lower == m or lower.endswith(f"/{m}") for m in mentioned)
    score = 100 if named else 0
    stem = {pure.stem, *subwords(PurePosixPath(path).stem)}
    folders = {p for part in pure.parts[:-1] for p in (part, *subwords(part))}
    matched = [t for t in terms if t in stem or t in folders]
    score += sum(20 if t in stem else 8 for t in matched)
    return score, (["path named in task"] if named else []) + matched


def _clamp(start: int, end: int, last: int) -> tuple[int, int]:
    start = max(1, min(start, last))
    return start, max(start, min(end, last, start + MAX_RANGE_LINES - 1))


def _merge(spans: Sequence[tuple[int, int, int, str]]) -> list[tuple[int, int, int, str]]:
    """Join overlapping or touching (start, end, weight, label) spans, within the size cap."""
    merged: list[tuple[int, int, int, str]] = []
    for start, end, weight, label in sorted(spans):
        if merged:
            first, last, total, labels = merged[-1]
            if start <= last + 1 and max(last, end) - first < MAX_RANGE_LINES:
                joined = (
                    labels
                    if label in labels.split(", ") or not label
                    else (f"{labels}, {label}" if labels else label)
                )
                merged[-1] = (first, max(last, end), total + weight, joined)
                continue
            if end <= last:
                continue
            start = max(start, last + 1)
        merged.append((start, end, weight, label))
    return merged


def _ranges(
    file: MapFile, terms: Sequence[str], hits: Mapping[int, set[str]]
) -> list[tuple[int, int, int, str]]:
    last = file.line_count or 0
    spans: list[tuple[int, int, int, str]] = []
    covered: set[int] = set()
    for symbol in file.symbols:
        score, _ = _symbol_score(symbol, terms)
        if score:
            start, end = _clamp(symbol.lines.start, symbol.lines.end, last)
            inside = {n for n in hits if start <= n <= end}
            covered |= inside
            spans.append((start, end, score + len(inside), f"symbol {symbol.name}"))
    for line in sorted(set(hits) - covered):
        if line <= last:
            start, end = _clamp(line - _CONTEXT_LINES, line + _CONTEXT_LINES, last)
            spans.append((start, end, len(hits[line]), ""))
    merged = _merge(spans)
    merged.sort(key=lambda s: (-s[2], s[0]))
    return sorted(merged[:MAX_RANGES_PER_FILE])


def rank(
    files: Sequence[MapFile],
    terms: Sequence[str],
    mentioned: Sequence[str],
    hits: Mapping[str, Mapping[int, set[str]]],
) -> list[Candidate]:
    """Best file first (ties by path), then its ranges in line order. Unmatched files drop out.

    A file scores on its path, symbol names, one-line purpose and content matches.
    """
    scored: list[tuple[int, str, list[Candidate]]] = []
    for file in files:
        if not file.line_count:
            continue
        found = hits.get(file.path, {})
        path_score, why_path = _path_score(file.path, terms, mentioned)
        symbols = sum(_symbol_score(s, terms)[0] for s in file.symbols)
        purpose = set(subwords(file.purpose.replace(" ", "_")))
        in_purpose = [t for t in terms if t in purpose]
        content = sorted({t for line_terms in found.values() for t in line_terms})
        score = path_score + symbols + 4 * len(in_purpose) + 5 * len(content) + min(len(found), 10)
        if not score:
            continue
        words = list(dict.fromkeys([*why_path, *content, *in_purpose]))
        summary = f"matches {', '.join(words[:6])}" if words else "symbol match"
        spans = _ranges(file, terms, found) or [(*_clamp(1, _HEAD_LINES, file.line_count), 0, "")]
        candidates = [
            Candidate(
                file,
                LineRange(start=start, end=end),
                (f"{label}; {summary}" if label else summary)[:_REASON_CHARS],
            )
            for start, end, _, label in spans
        ]
        scored.append((score, file.path, candidates))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [candidate for _, _, candidates in scored for candidate in candidates]
