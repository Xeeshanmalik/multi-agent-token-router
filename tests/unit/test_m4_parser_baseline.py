"""Verify locked native grammar APIs before agents implement M4 map extraction."""

import pytest
import tree_sitter_javascript as javascript
import tree_sitter_typescript as typescript
from tree_sitter import Language, Parser


@pytest.mark.parametrize(
    ("language", "source", "first_node"),
    [
        ("javascript", b"export function greet(name) { return name; }", "export_statement"),
        ("typescript", b"export interface Item { id: string }", "export_statement"),
        ("tsx", b"const View = () => <div />;", "lexical_declaration"),
    ],
)
def test_locked_grammar_parser_api(language: str, source: bytes, first_node: str) -> None:
    languages = {
        "javascript": Language(javascript.language()),
        "typescript": Language(typescript.language_typescript()),
        "tsx": Language(typescript.language_tsx()),
    }
    root = Parser(languages[language]).parse(source).root_node
    assert not root.has_error
    assert root.named_children[0].type == first_node
    assert root.start_point.row == 0
    assert root.end_point.column == len(source)
