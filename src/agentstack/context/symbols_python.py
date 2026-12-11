"""Python symbols from the standard-library AST; source is parsed, never executed (B1)."""

import ast
import warnings

from agentstack.context.symbols_lexical import symbol
from agentstack.contracts import MapSymbol

_Defs = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


class PythonSyntaxError(ValueError):
    """The file is not valid Python, or its line endings would misalign AST positions."""


def has_lone_carriage_return(data: bytes) -> bool:
    """True if a CR is not part of CRLF; the AST would count it as a line break."""
    return data.replace(b"\r\n", b"").count(b"\r") > 0


def python_symbols(data: bytes) -> list[MapSymbol]:
    """Return classes, functions and methods with qualified names and decorator-inclusive ranges.

    Raises PythonSyntaxError on invalid source or lone-CR line endings.
    """
    if has_lone_carriage_return(data):
        raise PythonSyntaxError("lone carriage returns would misalign AST line numbers")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(data, type_comments=False)
    except (SyntaxError, ValueError, MemoryError, RecursionError) as exc:
        raise PythonSyntaxError(type(exc).__name__) from exc
    found: list[MapSymbol] = []
    _visit(tree.body, "", in_class=False, found=found)
    return found


def _visit(body: list[ast.stmt], prefix: str, *, in_class: bool, found: list[MapSymbol]) -> None:
    for node in body:
        if isinstance(node, _Defs):
            name = f"{prefix}{node.name}"
            if isinstance(node, ast.ClassDef):
                kind = "class"
            else:
                kind = "method" if in_class else "function"
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            end = node.end_lineno or node.lineno
            found.append(symbol(name, kind, start, end))
            _visit(node.body, f"{name}.", in_class=isinstance(node, ast.ClassDef), found=found)
        else:
            for child in _nested_bodies(node):
                _visit(child, prefix, in_class=in_class, found=found)


def _nested_bodies(node: ast.stmt) -> list[list[ast.stmt]]:
    """Statement blocks of compound statements (if/try/with/for/while/match) at the same scope."""
    bodies: list[list[ast.stmt]] = []
    for field in ("body", "orelse", "finalbody"):
        value = getattr(node, field, None)
        if isinstance(value, list) and all(isinstance(v, ast.stmt) for v in value):
            bodies.append(value)
    for handler in getattr(node, "handlers", []):
        if isinstance(handler, ast.ExceptHandler):
            bodies.append(handler.body)
    for case in getattr(node, "cases", []):
        if isinstance(case, ast.match_case):
            bodies.append(case.body)
    return bodies
