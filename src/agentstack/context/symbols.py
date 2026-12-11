"""Language detection and symbol extraction dispatch (B1).

Python uses the standard-library AST and JS/JSX/TS/TSX use Tree-sitter. A syntax error falls
back to labelled lexical header scanning; other languages are lexical with no symbols. Nothing
claims a Tree-sitter parse it did not make, and repository code is never executed.
"""

import sys
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from agentstack.context.symbols_lexical import bounded, lexical_symbols, line_count
from agentstack.context.symbols_python import PythonSyntaxError, python_symbols
from agentstack.context.symbols_treesitter import (
    Grammar,
    TreeSitterSyntaxError,
    grammar_versions,
    treesitter_symbols,
)
from agentstack.contracts import MapSymbol

SYMBOLS_VERSION = "agentstack-symbols/1"
ParserLabel = Literal["python_ast", "tree_sitter", "lexical"]

_TREE_SITTER: dict[str, tuple[str, Grammar]] = {
    ".js": ("javascript", "javascript"),
    ".mjs": ("javascript", "javascript"),
    ".cjs": ("javascript", "javascript"),
    ".jsx": ("javascript", "javascript"),
    ".ts": ("typescript", "typescript"),
    ".mts": ("typescript", "typescript"),
    ".cts": ("typescript", "typescript"),
    ".tsx": ("typescript", "tsx"),
}
_OTHER = {
    ".py": "python",
    ".pyi": "python",
    ".md": "markdown",
    ".rst": "restructuredtext",
    ".txt": "text",
    ".json": "json",
    ".toml": "toml",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".rb": "ruby",
    ".sh": "shell",
    ".sql": "sql",
    ".html": "html",
    ".css": "css",
}


@dataclass(frozen=True)
class ParsedFile:
    """Symbols and line count for one file, with the parser that produced them."""

    language: str
    parser: ParserLabel
    line_count: int
    symbols: list[MapSymbol]
    warning: str | None


def parser_identity() -> str:
    """Identity of every parser whose output a map or cache record depends on."""
    python = ".".join(str(part) for part in sys.version_info[:3])
    return f"{SYMBOLS_VERSION};python-ast/{python};{grammar_versions()}"


def language_of(path: str) -> str:
    """Language name for `path` from its suffix; `text` when unknown."""
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in _TREE_SITTER:
        return _TREE_SITTER[suffix][0]
    return _OTHER.get(suffix, "text")


def parse_file(path: str, data: bytes) -> ParsedFile:
    """Extract symbols from `data`, labelling syntax-error and unsupported-language fallbacks."""
    suffix = PurePosixPath(path).suffix.lower()
    language = language_of(path)
    count = line_count(data)
    text = data.decode("utf-8", errors="replace")
    try:
        if language == "python":
            symbols, label = python_symbols(data), "python_ast"
        elif suffix in _TREE_SITTER:
            symbols, label = treesitter_symbols(data, _TREE_SITTER[suffix][1]), "tree_sitter"
        else:
            return ParsedFile(language, "lexical", count, [], None)
    except (PythonSyntaxError, TreeSitterSyntaxError, RecursionError):
        family = "python" if language == "python" else "javascript"
        kept, _ = bounded(lexical_symbols(text, family))
        return ParsedFile(language, "lexical", count, kept, "syntax error; lexical fallback")
    kept, dropped = bounded(s for s in symbols if s.lines.end <= count)
    warning = "symbol limit reached; list truncated" if dropped else None
    final_label: ParserLabel = "python_ast" if label == "python_ast" else "tree_sitter"
    return ParsedFile(language, final_label, count, kept, warning)
