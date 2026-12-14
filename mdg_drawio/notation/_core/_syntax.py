"""DSL syntax primitives: the parse error, comments and call-argument literals.

Every later parsing stage reports through DslError and reads call arguments
through these helpers, so a literal means the same thing everywhere.
"""

from __future__ import annotations

import ast
import math


class DslError(Exception):
    """A DSL syntax or semantic error with a line number."""

    def __init__(self, message: str, line_number: int | None = None) -> None:
        loc = f"line {line_number}: " if line_number is not None else ""
        super().__init__(f"{loc}{message}")
        self.line_number = line_number


def comment_start(line: str) -> int | None:
    """Index of the ``#`` that starts a trailing comment, respecting quoted
    strings (a backslash escapes the next character in either quote style),
    or ``None`` if the line has no comment."""
    in_quote: str | None = None
    i = 0
    while i < len(line):
        ch = line[i]
        if in_quote:
            if ch == "\\":
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
        else:
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == "#":
                return i
        i += 1
    return None


def strip_inline_comment(line: str) -> str:
    """Strip a trailing ``#`` comment, respecting quoted strings."""
    idx = comment_start(line)
    return line[:idx].rstrip() if idx is not None else line


def parse_call_arguments(
    source: str, line_number: int = 0
) -> list[ast.AST | ast.keyword]:
    """Parse a comma-separated argument list using Python's AST.

    Returns a list of ``ast.AST`` positional args and ``ast.keyword`` kwargs.
    """
    if not source.strip():
        return []
    try:
        expr = ast.parse(f"f({source})", mode="eval").body
    except SyntaxError as exc:
        raise DslError(f"invalid argument list: {source!r}", line_number) from exc
    if not isinstance(expr, ast.Call):
        raise DslError(f"invalid argument list: {source!r}", line_number)
    return [*expr.args, *expr.keywords]


def literal_value(
    node: ast.AST, field_name: str = "", blocks: dict[str, str] | None = None
) -> object:
    """Extract a Python literal or identifier from an AST node.

    A bare identifier that names a declared ``block`` variable (see
    ``extract_block_variables``) resolves to that block's text instead of
    its own spelling. This is the ONLY place that substitution happens --
    id-typed extraction (``literal_or_name``/``_identifier_like_value``)
    never takes *blocks*, so a block variable can never satisfy a
    node_id/source/target argument by accident.
    """
    if isinstance(node, ast.Name):
        if blocks and node.id in blocks:
            return blocks[node.id]
        return node.id
    if isinstance(node, ast.Constant):
        return node.value
    raise ValueError(f"{field_name} must be a literal or identifier")


def literal_string(
    node: ast.AST, field_name: str = "", blocks: dict[str, str] | None = None
) -> str:
    """Extract a string literal from an AST node."""
    value = literal_value(node, field_name, blocks)
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string, got {type(value).__name__}")
    return value


def literal_or_name(node: ast.AST, field_name: str = "") -> str:
    """Extract a string or identifier from an AST node.

    Handles hyphenated ids like ``some-id-1`` which parse as subtraction
    expressions in Python.
    """
    value = _identifier_like_value(node)
    if value is None:
        raise ValueError(f"{field_name} must be a string or identifier")
    return value


def _identifier_like_value(node: ast.AST) -> str | None:
    """Recover a hyphenated identifier from a chain of subtraction AST nodes."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str):
            return node.value
        if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            number = node.value
            if isinstance(number, float) and number.is_integer():
                number = int(number)
            return str(number)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub):
        left = _identifier_like_value(node.left)
        right = _identifier_like_value(node.right)
        if left is not None and right is not None:
            return f"{left}-{right}"
    return None


def parse_keyword_int(
    kwargs: dict[str, str | int | float],
    key: str,
    default: int = 1,
    line_number: int = 0,
) -> int:
    """Extract an integer kwarg value."""
    raw = kwargs.get(key)
    if raw is None:
        return default
    # bool is a subclass of int; reject it so ``variant=True`` is not silently 1.
    if isinstance(raw, bool):
        raise DslError(f"{key}= must be an integer, got {raw!r}", line_number)
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float) and math.isfinite(raw) and raw.is_integer():
        return int(raw)
    raise DslError(f"{key}= must be an integer, got {raw!r}", line_number)


def extract_arg_string(node: ast.AST, blocks: dict[str, str] | None = None) -> str:
    """Best-effort extraction of a string or identifier from an AST node.

    A bare identifier naming a declared ``block`` variable resolves to that
    block's text -- see ``literal_value`` for the same substitution rule.
    """
    if isinstance(node, ast.Name):
        if blocks and node.id in blocks:
            return blocks[node.id]
        return node.id
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return ""


def extract_arg_id(node: ast.AST) -> str:
    """Extract an *identity* argument (node_id, edge source/target).

    Wider than :func:`extract_arg_string`: an unquoted hyphenated id like
    ``some-id-1`` parses as a chain of subtraction nodes, which
    :func:`_identifier_like_value` recovers. The C4 parser accepted those all
    along (via :func:`literal_or_name`), so without this the same document
    was legal in one notation and a confusing "first argument must be a node
    id" error in every other — and draw.io's own cell ids (what the reverse
    derivation seeds node ids from) routinely contain hyphens.
    """
    return _identifier_like_value(node) or ""


def is_none_literal(node: ast.AST) -> bool:
    """True for the literal ``None`` — the grammar's unconnected-endpoint form."""
    return isinstance(node, ast.Constant) and node.value is None
