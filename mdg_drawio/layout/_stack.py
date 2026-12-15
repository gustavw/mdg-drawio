"""Stacked children, matching draw.io's childLayout=stackLayout.

Rows (UML members, erd table rows, a pool's lanes) fill their parent's width
and stack below its title band with no gaps; compound rows share one key-cell
width so their columns line up.
"""

from __future__ import annotations

from itertools import pairwise

from ._text_metrics import estimate_text_width
from ._types import (
    COMPOUND_ROW_KEY,
    KEY_CELL_WIDTH_KEY,
    CompoundRow,
    Node,
)

# Row text padding (item spacingLeft 4 + spacingRight 4) and a cushion so text
# rendered at draw.io's default font never wraps against our 11px width estimate.
_STACK_TEXT_PADDING = 8.0


_STACK_WIDTH_CUSHION = 1.15


# A compound row's key cell (e.g. an erd "PK,FK" tag): every row of a table
# shares one key-cell width so the columns line up; the generator reads it
# back from ``extra[KEY_CELL_WIDTH_KEY]`` when it emits the cells.
_KEY_CELL_MIN_WIDTH = 30.0


_KEY_CELL_PADDING = 10.0


def _compound_row(node: Node) -> CompoundRow | None:
    row = node.extra.get(COMPOUND_ROW_KEY)
    return row if isinstance(row, CompoundRow) else None


def _merge_bottom_rules(rows: list[Node]) -> None:
    """Draw one line under a run of ruled rows, not one under each.

    draw.io's ER "Table 2" (PK,FK1 / PK,FK2 / Row 3 / Row 4) marks the end of
    the keys with a single separator: only the last key row has ``bottom=1``.
    The key-row template carries ``bottom=1`` because "Table 1" has a single
    key row, so a ruled row followed by another row of the same type drops
    its line here; the generator applies the override like any other.
    """
    for row, following in pairwise(rows):
        meta = _compound_row(row)
        if meta and meta.bottom_rule and following.type == row.type:
            row.style_overrides["bottom"] = 0


def key_cell_width(key: str) -> float:
    """Width of a compound row's key cell that fits *key* (e.g. "PK,FK")."""
    if not key:
        return _KEY_CELL_MIN_WIDTH
    text = estimate_text_width(key, bold=True) * _STACK_WIDTH_CUSHION
    return max(_KEY_CELL_MIN_WIDTH, text + _KEY_CELL_PADDING)


def stack_children(parent: Node, children: list[Node]) -> None:
    """Lay children out as a tight vertical stack, matching draw.io's
    ``childLayout=stackLayout`` (e.g. UML class member rows, or a BPMN Pool
    stacking Lanes).

    Children fill the parent width and stack directly below the title band
    (``start_size``) with no gaps; the parent is widened to fit the longest row
    (and the title) so nothing wraps, and sized to the exact stacked height.
    This makes our geometry identical to what draw.io computes on load, so its
    stack re-layout is a no-op instead of shrinking/reflowing the shape.

    A row's own text sets the floor for a plain leaf row (a UML member), but a
    child that is ITSELF a container (a Lane full of tasks) already had its
    width grown to fit its own content by the recursive descent that ran
    before this parent's turn (:func:`_layout_container_tree` lays out
    children before their parent) -- ``child.width`` already reflects that,
    and is almost always far wider than the child's own short label. Sizing
    purely from label text here would silently shrink it back down, clipping
    everything the child actually contains.
    """
    start = float(parent.extra.get("start_size", 0))
    # A ``horizontal=0`` stack (a BPMN pool with its name down the left side)
    # has its title band on the left: rows start after it horizontally, not
    # below it.
    band_left = parent.extra.get("start_side") == "left"
    offset_x = start if band_left else 0.0

    needed_width = parent.width - offset_x
    if parent.label and not band_left:
        title = estimate_text_width(parent.label, bold=True) + _STACK_TEXT_PADDING
        needed_width = max(needed_width, title)
    compound = {c.id: meta for c in children if (meta := _compound_row(c))}
    key_width = max(
        (key_cell_width(meta.key_text) for meta in compound.values()),
        default=0.0,
    )
    for child in children:
        meta = compound.get(child.id)
        bold = meta.text_bold if meta else False
        row = estimate_text_width(child.label, bold=bold) * _STACK_WIDTH_CUSHION
        if meta:
            row += key_width
            child.extra[KEY_CELL_WIDTH_KEY] = key_width
        needed_width = max(needed_width, row + _STACK_TEXT_PADDING, child.width)
    parent.width = needed_width + offset_x
    _merge_bottom_rules(children)

    y = 0.0 if band_left else start
    for child in children:
        child.x = offset_x
        child.y = y
        child.width = needed_width
        y += child.height
    parent.height = y
