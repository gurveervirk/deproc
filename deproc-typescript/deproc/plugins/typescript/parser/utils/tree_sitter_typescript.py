from functools import cache

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser, Query, QueryCursor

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


@cache
def _require_query(dialect: str) -> Query:
    return Query(
        get_language(dialect),
        '(call_expression function: (identifier) @function (#eq? @function "require"))'
        " @call",
    )


def require_calls(root: Node, dialect: str) -> list[Node]:
    calls = QueryCursor(_require_query(dialect)).captures(root).get("call", [])
    return sorted(calls, key=lambda call: call.start_byte)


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


_SIMPLE_ESCAPES = {
    "n": "\n",
    "t": "\t",
    "r": "\r",
    "b": "\b",
    "f": "\f",
    "v": "\v",
    "0": "\0",
}


def _decode_escape(text: str) -> str:
    body = text[1:]
    digits = None
    if body.startswith("u{") and body.endswith("}"):
        digits = body[2:-1]
    elif body[:1] in ("u", "x") and len(body) > 1:
        digits = body[1:]
    if digits is not None:
        try:
            return chr(int(digits, 16))
        except (ValueError, OverflowError):
            return text
    if body in ("\n", "\r\n", "\r", "\u2028", "\u2029"):
        return ""
    return _SIMPLE_ESCAPES.get(body, body)


def string_value(node: Node | None) -> str:
    if node is None:
        return ""
    if node.type != "string":
        return node_text(node)
    parts = []
    for child in node.named_children:
        if child.type == "string_fragment":
            parts.append(node_text(child))
        elif child.type == "escape_sequence":
            parts.append(_decode_escape(node_text(child)))
    return (
        "".join(parts)
        .encode("utf-16", "surrogatepass")
        .decode("utf-16", errors="replace")
    )


def name_value(node: Node | None) -> str:
    if node is not None and node.type == "string":
        return string_value(node)
    return node_text(node)
