"""Shared symbol helpers and the labelled lexical fallback (B1).

Line numbers are one-based and `\\n`-delimited, matching Tree-sitter rows and `rg -n`. The
lexical fallback never claims a parse: it records only declaration header lines (start == end)
found by bounded regular expressions, and is labelled `lexical` by the caller.
"""

import re
from collections.abc import Iterable

from agentstack.contracts import LineRange, MapSymbol
from agentstack.director.routing_secrets import redact

MAX_SYMBOLS = 1000
MAX_NAME_CHARS = 200
LEXICAL_LINE_CHARS = 400

_PY_DECL = re.compile(r"^\s*(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)")
_JS_DECL = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
    r"(function\*?|class|interface|enum|type|namespace)\s+([A-Za-z_$][\w$]*)"
)
_KINDS = {
    "def": "function",
    "function": "function",
    "function*": "function",
    "class": "class",
    "interface": "interface",
    "enum": "enum",
    "type": "type",
    "namespace": "namespace",
}


def line_count(data: bytes) -> int:
    """Number of `\\n`-delimited lines; a trailing partial line counts as one."""
    if not data:
        return 0
    return data.count(b"\n") + (0 if data.endswith(b"\n") else 1)


def symbol(name: str, kind: str, start: int, end: int) -> MapSymbol:
    """Build a bounded symbol with an inclusive one-based range."""
    return MapSymbol(
        name=redact(name)[:MAX_NAME_CHARS], kind=kind, lines=LineRange(start=start, end=end)
    )


def bounded(symbols: Iterable[MapSymbol]) -> tuple[list[MapSymbol], bool]:
    """Keep at most `MAX_SYMBOLS` symbols; report whether any were dropped."""
    kept: list[MapSymbol] = []
    for item in symbols:
        if len(kept) == MAX_SYMBOLS:
            return kept, True
        kept.append(item)
    return kept, False


def lexical_symbols(text: str, family: str) -> list[MapSymbol]:
    """Scan declaration headers line by line for `python` or `javascript` families."""
    pattern = _PY_DECL if family == "python" else _JS_DECL
    found: list[MapSymbol] = []
    for number, line in enumerate(text.split("\n"), start=1):
        match = pattern.match(line[:LEXICAL_LINE_CHARS])
        if match is not None:
            found.append(symbol(match.group(2), _KINDS[match.group(1)], number, number))
    return found
