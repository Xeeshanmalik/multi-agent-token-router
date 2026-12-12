"""JavaScript/JSX/TypeScript/TSX symbols from the installed Tree-sitter grammars (B1).

Verified on 2026-12-11 against tree-sitter 0.27.0, tree-sitter-javascript 0.25.0 and
tree-sitter-typescript 0.23.2: `Language(module.language())`, `Parser(language).parse(bytes)`,
named nodes with a `name` field (`property` for class fields) and `has_error` on broken input.
"""

from functools import cache
from typing import Literal

import tree_sitter
import tree_sitter_javascript
import tree_sitter_typescript

from agentstack.context.symbols_lexical import symbol
from agentstack.contracts import MapSymbol

Grammar = Literal["javascript", "typescript", "tsx"]

_DECLARATIONS = {
    "class_declaration": "class",
    "abstract_class_declaration": "class",
    "class": "class",
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "method_definition": "method",
    "abstract_method_signature": "method",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
    "internal_module": "namespace",
    "module": "namespace",
}
_FUNCTION_VALUES = {"arrow_function", "function_expression", "function", "generator_function"}
_CLASS_VALUES = {"class"}


class TreeSitterSyntaxError(ValueError):
    """The tree contains error or missing nodes, so it is not a successful parse."""


@cache
def _parser(grammar: Grammar) -> tree_sitter.Parser:
    if grammar == "javascript":
        capsule = tree_sitter_javascript.language()
    elif grammar == "typescript":
        capsule = tree_sitter_typescript.language_typescript()
    else:
        capsule = tree_sitter_typescript.language_tsx()
    return tree_sitter.Parser(tree_sitter.Language(capsule))


def _lines(node: tree_sitter.Node) -> tuple[int, int]:
    start_row = node.start_point.row
    end_row, end_column = node.end_point.row, node.end_point.column
    if end_column == 0 and end_row > start_row:
        end_row -= 1  # the end point is exclusive: column 0 belongs to the previous line
    return start_row + 1, end_row + 1


def _text(node: tree_sitter.Node | None) -> str | None:
    if node is None or node.text is None:
        return None
    if node.type == "computed_property_name":
        return "[computed]"  # an arbitrary expression may contain entire function bodies
    return node.text.decode("utf-8", errors="replace")


def _named(node: tree_sitter.Node) -> tuple[str, str] | None:
    """Return (name, kind) if `node` declares a symbol."""
    kind = _DECLARATIONS.get(node.type)
    if kind is not None:
        name = _text(node.child_by_field_name("name"))
        return (name, kind) if name else None
    if node.type in ("variable_declarator", "field_definition", "public_field_definition"):
        key = "name" if node.type == "variable_declarator" else "property"
        value = node.child_by_field_name("value")
        name = _text(node.child_by_field_name(key))
        if value is None or not name:
            return None
        if value.type in _FUNCTION_VALUES:
            return name, "function" if node.type == "variable_declarator" else "method"
        if value.type in _CLASS_VALUES:
            return name, "class"
    return None


def treesitter_symbols(data: bytes, grammar: Grammar) -> list[MapSymbol]:
    """Return declarations with qualified names; raise TreeSitterSyntaxError on error trees."""
    tree = _parser(grammar).parse(data)
    if tree.root_node.has_error:
        raise TreeSitterSyntaxError("syntax error")
    found: list[MapSymbol] = []
    stack: list[tuple[tree_sitter.Node, str]] = [(tree.root_node, "")]
    while stack:
        node, prefix = stack.pop()
        named = _named(node)
        child_prefix = prefix
        if named is not None:
            qualified = f"{prefix}{named[0]}"
            start, end = _lines(node)
            found.append(symbol(qualified, named[1], start, end))
            child_prefix = f"{qualified}."
        stack.extend((child, child_prefix) for child in reversed(node.named_children))
    return found


def grammar_versions() -> str:
    """Identity fragment naming the installed Tree-sitter runtime and grammar versions."""
    from importlib.metadata import version

    packages = ("tree-sitter", "tree-sitter-javascript", "tree-sitter-typescript")
    return ";".join(f"{name}/{version(name)}" for name in packages)
