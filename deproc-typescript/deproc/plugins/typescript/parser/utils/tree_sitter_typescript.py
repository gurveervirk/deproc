from functools import cache

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from ..models import SourceRange

_GRAMMARS = {
    "ts": tree_sitter_typescript.language_typescript,
    "tsx": tree_sitter_typescript.language_tsx,
    "js": tree_sitter_javascript.language,
    "jsx": tree_sitter_javascript.language,
}


@cache
def get_language(dialect: str) -> Language:
    return Language(_GRAMMARS[dialect]())


def get_parser(dialect: str) -> Parser:
    return Parser(get_language(dialect))


def node_text(node: Node | None) -> str:
    if node is None or node.text is None:
        return ""
    return node.text.decode("utf-8")


def create_source_range(node: Node, source_id: str | None = None) -> SourceRange:
    return SourceRange(
        lineno=node.start_point.row + 1,
        end_lineno=node.end_point.row + 1,
        col_offset=node.start_point.column,
        end_col_offset=node.end_point.column,
        source_id=source_id,
    )


def has_token(node: Node, token: str) -> bool:
    return any(not child.is_named and child.type == token for child in node.children)


def string_value(node: Node | None) -> str:
    if node is None:
        return ""
    fragments = [
        node_text(c) for c in node.named_children if c.type == "string_fragment"
    ]
    if fragments:
        return "".join(fragments)
    text = node_text(node)
    return text[1:-1] if len(text) >= 2 and text[0] in "'\"`" else text
