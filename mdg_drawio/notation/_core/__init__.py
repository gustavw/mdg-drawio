"""Shared notation infrastructure — DSL engine, registries, styles, and build tools."""

from __future__ import annotations

from ._preprocess import (
    extract_block_variables,
    parse_bool_metadata,
    parse_frontmatter,
    split_pages,
)
from ._syntax import (
    DslError,
    comment_start,
    is_none_literal,
    literal_or_name,
    literal_string,
    literal_value,
    parse_call_arguments,
    parse_keyword_int,
    strip_inline_comment,
)
from .dsl_engine import (
    CALL_RE,
    build_pages_document,
    canonical_function,
    parse_block_source,
)
from .normalize import style_fingerprint
from .palette import anchor_cell, flatten_entries
from .registry import (
    DEFAULT_LIBRARY,
    LIBRARIES,
    NOTATION_DIR,
    function_aliases,
    load_registry,
    read_registry,
    set_registries,
    shapes_by_function,
    shapes_by_id,
)
from .styles import DATA_DIR

__all__ = [
    "CALL_RE",
    "DATA_DIR",
    "DEFAULT_LIBRARY",
    "LIBRARIES",
    "NOTATION_DIR",
    "DslError",
    "anchor_cell",
    "build_pages_document",
    "canonical_function",
    "comment_start",
    "extract_block_variables",
    "flatten_entries",
    "function_aliases",
    "is_none_literal",
    "literal_or_name",
    "literal_string",
    "literal_value",
    "load_registry",
    "parse_block_source",
    "parse_bool_metadata",
    "parse_call_arguments",
    "parse_frontmatter",
    "parse_keyword_int",
    "read_registry",
    "set_registries",
    "shapes_by_function",
    "shapes_by_id",
    "split_pages",
    "strip_inline_comment",
    "style_fingerprint",
]
