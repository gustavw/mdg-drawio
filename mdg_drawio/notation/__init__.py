"""Notation DSL parsers and shape infrastructure — public API.

This is the sole contract for the ``mdg_drawio.notation`` package. External
consumers import from here, never from submodules.
"""

from __future__ import annotations

from ._core.dsl_engine import (
    CALL_RE,
    DslError,
    canonical_function,
    comment_start,
    split_pages,
    strip_inline_comment,
)
from ._core.registry import (
    DEFAULT_LIBRARY,
    LIBRARIES,
    NOTATION_DIR,
    load_registry,
    read_registry,
    set_registries,
    shapes_by_function,
    shapes_by_id,
)
from ._core.styles import DATA_DIR
from .bpmn2.rules import RuleFinding, check_bpmn_rules
from .c4 import parse

__all__ = [
    "CALL_RE",
    "DATA_DIR",
    "DEFAULT_LIBRARY",
    "LIBRARIES",
    "NOTATION_DIR",
    "DslError",
    "RuleFinding",
    "canonical_function",
    "check_bpmn_rules",
    "comment_start",
    "load_registry",
    "parse",
    "read_registry",
    "set_registries",
    "shapes_by_function",
    "shapes_by_id",
    "split_pages",
    "strip_inline_comment",
]
