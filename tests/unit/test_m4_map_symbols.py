"""Symbol extraction: Python AST, Tree-sitter JS/JSX/TS/TSX, fallbacks and line numbering."""

from importlib.metadata import version

from agentstack.context.symbols import parse_file, parser_identity

PY = b"""import os


class Store:
    \"\"\"Keeps things.\"\"\"

    @staticmethod
    @cache
    def load(path):
        def inner():
            return 1
        return inner()

    async def save(self):
        pass


if os.name:
    def helper():
        pass
"""

JS = b"""class Widget {
  render() {
    return 1
  }
  static make = () => new Widget()
}

function outer() {
  const inner = () => 2
  return inner()
}

export default class Panel {}
"""

TS = b"""interface Shape { area(): number }
type Id = string
enum Color { Red }
namespace Geometry {
  export function scale() {}
}
abstract class Base {
  abstract size(): number
}
"""


def _table(path: str, data: bytes) -> list[tuple[str, str, int, int]]:
    return [(s.name, s.kind, s.lines.start, s.lines.end) for s in parse_file(path, data).symbols]


def test_python_uses_ast_label() -> None:
    assert parse_file("store.py", PY).parser == "python_ast"


def test_python_class_and_method_names_are_qualified() -> None:
    names = {(name, kind) for name, kind, _, _ in _table("store.py", PY)}
    assert {("Store", "class"), ("Store.load", "method"), ("Store.save", "method")} <= names


def test_python_nested_function_is_qualified() -> None:
    assert ("Store.load.inner", "function") in {(n, k) for n, k, _, _ in _table("s.py", PY)}


def test_python_range_includes_decorators_and_is_inclusive() -> None:
    ranges = {name: (start, end) for name, _, start, end in _table("store.py", PY)}
    assert ranges["Store.load"] == (7, 12)


def test_python_definitions_inside_if_blocks_are_found() -> None:
    assert "helper" in {name for name, *_ in _table("store.py", PY)}


def test_python_line_numbers_survive_non_ascii_text() -> None:
    data = "s = 'héllo wörld \u2028 ünïcode'\n\ndef after():\n    pass\n".encode()
    assert _table("u.py", data) == [("after", "function", 3, 4)]


def test_python_syntax_error_is_labelled_lexical() -> None:
    parsed = parse_file("bad.py", b"def ok():\n    pass\ndef broken(:\n")
    assert (parsed.parser, parsed.warning) == ("lexical", "syntax error; lexical fallback")


def test_python_lexical_fallback_records_header_lines_only() -> None:
    parsed = parse_file("bad.py", b"def ok():\n    pass\ndef broken(:\n")
    assert [(s.name, s.lines.start, s.lines.end) for s in parsed.symbols] == [
        ("ok", 1, 1),
        ("broken", 3, 3),
    ]


def test_python_lone_carriage_return_is_not_parsed_by_ast() -> None:
    assert parse_file("cr.py", b"x = 1\rdef f():\r    pass\r").parser == "lexical"


def test_javascript_uses_tree_sitter_label() -> None:
    assert parse_file("widget.js", JS).parser == "tree_sitter"


def test_javascript_class_methods_and_nested_functions() -> None:
    names = {(name, kind) for name, kind, _, _ in _table("widget.js", JS)}
    expected = {
        ("Widget", "class"),
        ("Widget.render", "method"),
        ("Widget.make", "method"),
        ("outer", "function"),
        ("outer.inner", "function"),
        ("Panel", "class"),
    }
    assert expected <= names


def test_javascript_ranges_are_inclusive_and_one_based() -> None:
    ranges = {name: (start, end) for name, _, start, end in _table("widget.js", JS)}
    assert (ranges["Widget"], ranges["Widget.render"]) == ((1, 6), (2, 4))


def test_jsx_is_parsed_by_tree_sitter() -> None:
    data = b"export function App() {\n  return <div>hi</div>\n}\n"
    assert _table("app.jsx", data) == [("App", "function", 1, 3)]


def test_typescript_declaration_kinds() -> None:
    kinds = {name: kind for name, kind, _, _ in _table("geo.ts", TS)}
    assert (kinds["Shape"], kinds["Id"], kinds["Color"], kinds["Geometry"]) == (
        "interface",
        "type",
        "enum",
        "namespace",
    )


def test_typescript_namespace_members_and_abstract_methods_are_qualified() -> None:
    names = {name for name, *_ in _table("geo.ts", TS)}
    assert {"Geometry.scale", "Base.size"} <= names


def test_tsx_is_parsed_by_tree_sitter() -> None:
    data = b"export const View = (p: {n: number}) => <span>{p.n}</span>\n"
    assert _table("view.tsx", data) == [("View", "function", 1, 1)]


def test_tree_sitter_lines_survive_non_ascii_text() -> None:
    data = "const s = 'ünïcödé 😀'\n\nfunction after() {\n}\n".encode()
    assert _table("u.js", data) == [("after", "function", 3, 4)]


def test_computed_method_names_do_not_copy_expression_bodies() -> None:
    data = b'class View { [(() => { return "BODY_SENTINEL_42"; })()]() {} }\n'
    parsed = parse_file("view.js", data)
    assert parsed.parser == "tree_sitter"
    assert [s.name for s in parsed.symbols] == ["View", "View.[computed]"]


def test_tree_sitter_syntax_error_is_labelled_lexical() -> None:
    parsed = parse_file("bad.ts", b"function ok() {}\nclass Broken {\n")
    assert (parsed.parser, parsed.warning) == ("lexical", "syntax error; lexical fallback")


def test_unsupported_language_is_lexical_without_symbols() -> None:
    parsed = parse_file("main.go", b"package main\n\nfunc main() {}\n")
    assert (parsed.language, parsed.parser, parsed.symbols) == ("go", "lexical", [])


def test_line_count_counts_a_final_partial_line() -> None:
    assert parse_file("a.txt", b"one\ntwo").line_count == 2


def test_parser_identity_names_installed_grammar_versions() -> None:
    assert f"tree-sitter-typescript/{version('tree-sitter-typescript')}" in parser_identity()


def test_tree_sitter_exclusive_column_zero_end_stays_on_previous_line() -> None:
    from types import SimpleNamespace

    from agentstack.context.symbols_treesitter import _lines

    node = SimpleNamespace(
        start_point=SimpleNamespace(row=2, column=0), end_point=SimpleNamespace(row=5, column=0)
    )
    assert _lines(node) == (3, 5)  # type: ignore[arg-type]
