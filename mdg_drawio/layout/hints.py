"""Style-derived layout hints, and the final fit of a laid-out page.

Before layout, :func:`annotate_style_hints` reads each node's resolved
draw.io style and records what layout needs to know in ``node.extra``:
stacking containers and their title band, swimlane titles that need room,
labels drawn outside their shape. After layout,
:func:`finish_page_layout` re-fits containers to their (possibly
overlay-moved) children, aligns stacked bands, anchors unranked flows
between stacked containers, and sizes the page.

Everything here keys on generic draw.io style tokens, never on a notation:
the style is the notation's say, and layout reads only that.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from mdg_drawio.contracts import (
    CHILD_LAYOUT_FREE,
    CHILD_LAYOUT_KEY,
    CHILD_LAYOUT_STACK,
    ROTATED_LABEL_PADDING,
    ROW_KEY_EXTRA,
    Anchor,
    parse_style,
)

from ._container_layout import (
    absolute_node_boxes,
    regrow_containers_to_fit_children,
)
from ._text_metrics import estimate_text_width
from ._types import COMPOUND_ROW_KEY, CompoundRow, Edge, Node
from .config import Config, resolve_page_size
from .layered import padding_dict

StyleOf = Callable[[str, int], str]
# A row type's palette template (style, size, sub-cells), or None.
RowTemplateOf = Callable[[str], dict[str, Any] | None]


def annotate_style_hints(
    nodes: list[Node], style_of: StyleOf, row_template_of: RowTemplateOf
) -> None:
    """Record every style-derived layout hint for one page's nodes."""
    _annotate_stack_containers(nodes, style_of)
    _annotate_rotated_label_sizing(nodes, style_of)
    _annotate_outside_labels(nodes, style_of)
    _annotate_compound_rows(nodes, row_template_of)


def _annotate_compound_rows(
    nodes: list[Node], row_template_of: RowTemplateOf
) -> None:
    """Mark rows whose palette template is a key cell plus a text cell (an
    erd row), with what sizing needs from the template."""
    for node in nodes:
        template = row_template_of(node.type) or {}
        cells = template.get("cells") or []
        if len(cells) < 2:
            continue
        text_style = parse_style(str(cells[1].get("style", "")))
        font_style = int(text_style.get("fontStyle") or 0)
        node.extra[COMPOUND_ROW_KEY] = CompoundRow(
            key_text=str(node.extra.get(ROW_KEY_EXTRA, "")),
            text_bold=bool(font_style & 1),
            bottom_rule=parse_style(str(template.get("style", ""))).get("bottom")
            == "1",
        )


def finish_page_layout(
    nodes: list[Node], edges: list[Edge], config: Config
) -> tuple[int, int]:
    """Fit a laid-out page and return its ``(width, height)``.

    Runs after the geometry overlay is re-applied, so a container whose
    children were moved by hand is re-fitted to where they now are.
    """
    regrow_containers_to_fit_children(nodes, padding_dict(config))
    _align_stacked_bands(nodes)
    _anchor_cross_container_flows(nodes, edges, config.rank_exclude_edge_types)
    width, height = _content_size(nodes, edges)
    return resolve_page_size(
        content_width=width,
        content_height=height,
        margin_x=config.margin_x,
        margin_y=config.margin_y,
        aspect_ratio=config.aspect_ratio,
    )


_STACKING_CHILD_LAYOUTS = frozenset({"stackLayout", "tableLayout"})


def _is_swimlane(tokens: dict[str, str | None]) -> bool:
    """Whether a parsed style draws draw.io's swimlane shape (the bare
    ``swimlane`` shorthand or ``shape=swimlane``)."""
    return "swimlane" in tokens or tokens.get("shape") == "swimlane"


def _annotate_stack_containers(
    nodes: list[Node], style_of: StyleOf
) -> None:
    """Flag nodes whose palette shape stacks its children tightly.

    draw.io has two child-layout primitives that both mean "children are
    fixed-size rows/bands stacked with no gap, starting right after the
    title band": ``childLayout=stackLayout`` (BPMN pools, UML classifier
    members) and ``childLayout=tableLayout`` (ERD tables and their RowKey/Row
    entries, the BPMN cross-functional flowchart, the C4 legend, the UML
    activity partition). Without this, such a container's rows fall through
    to the generic ranked-graph layout, which inserts a full
    ``column_gap``/``row_gap`` between "siblings" that have no edges between
    them -- rows that should be flush end up floating apart with dead space,
    and their own border-line decorations (drawn flush against the row's own
    edges) visibly stop short of the next row instead of meeting it.

    Records ``extra['child_layout']='stack'`` and the title-band ``start_size``
    so the container layout stacks their children tightly (matching draw.io)
    instead of laying them out as free graph nodes. ``childLayout``/``startSize``
    are generic draw.io style primitives, so this stays notation-agnostic.
    """
    children_of: dict[str, list[Node]] = {}
    for node in nodes:
        if node.parent_id is not None:
            children_of.setdefault(node.parent_id, []).append(node)
    for node in nodes:
        tokens = parse_style(style_of(node.type, node.variant))
        if tokens.get("childLayout") not in _STACKING_CHILD_LAYOUTS:
            continue
        band_left = (
            tokens.get("horizontal") == "0" and tokens.get("horizontalStack") != "1"
        )
        if band_left:
            # Title band down the left side (a BPMN pool's usual layout).
            node.extra.setdefault("start_side", "left")
        free = band_left and _holds_free_children(
            children_of.get(node.id, []), style_of
        )
        node.extra.setdefault(
            CHILD_LAYOUT_KEY, CHILD_LAYOUT_FREE if free else CHILD_LAYOUT_STACK
        )
        if "start_size" not in node.extra:
            node.extra["start_size"] = float(tokens.get("startSize") or 0)


def _holds_free_children(
    children: list[Node], style_of: StyleOf
) -> bool:
    """Whether a left-banded stacking container holds anything but bands.

    A pool stacks its lanes, but a pool WITHOUT lanes holds the process
    itself -- tasks, events, gateways -- which must be laid out as a flow
    beside the title band, not stacked into full-width rows. The generator
    then drops the shape's ``childLayout`` so draw.io does not re-stack them
    on the first edit.
    """
    return any(
        not _is_swimlane(parse_style(style_of(c.type, c.variant))) for c in children
    )


def _align_stacked_bands(nodes: list[Node]) -> None:
    """Give top-level left-banded containers stacked in one column one width.

    BPMN draws the pools of a collaboration as equally wide bands; process
    layout stacks them but sizes each to its own content.
    """
    columns: dict[float, list[Node]] = {}
    for node in nodes:
        if node.parent_id is None and node.extra.get("start_side") == "left":
            columns.setdefault(node.x, []).append(node)
    for column in columns.values():
        if len(column) < 2:
            continue
        width = max(node.width for node in column)
        for node in column:
            node.width = width


def _anchor_cross_container_flows(
    nodes: list[Node], edges: list[Edge], edge_types: frozenset[str]
) -> None:
    """Run unranked flows between stacked containers straight up or down.

    Such a flow (a BPMN message flow between pools) is left to draw.io's
    router, which otherwise picks whichever sides it likes -- often a side
    edge, running along the sequence flow. Leaving the bottom of the upper
    shape and entering the top of the lower one keeps it vertical. An anchor
    the source already set wins.
    """
    if not edge_types:
        return
    boxes = absolute_node_boxes(nodes)
    for edge in edges:
        if edge.type not in edge_types or edge.source_anchor or edge.target_anchor:
            continue
        source, target = boxes.get(edge.source_id), boxes.get(edge.target_id)
        if source is None or target is None:
            continue
        if target[1] >= source[1] + source[3]:
            edge.source_anchor, edge.target_anchor = Anchor(0.5, 1), Anchor(0.5, 0)
        elif source[1] >= target[1] + target[3]:
            edge.source_anchor, edge.target_anchor = Anchor(0.5, 0), Anchor(0.5, 1)


def _annotate_rotated_label_sizing(
    nodes: list[Node], style_of: StyleOf
) -> None:
    """Ensure a swimlane/pool container is long enough to fit its OWN title
    on one line.

    draw.io's ``swimlane`` shape draws its title in a narrow ``startSize``
    band; when the container is too short along the title's reading axis,
    ``whiteSpace=wrap`` breaks it into sub-lines that don't fit the band's
    thickness and render as overlapping text. Setting a ``min_width``/
    ``min_height`` hint (consumed by ``_grow_parent_to_fit_children``) keeps
    the container at least as long as its own label needs, independent of
    how much room its children require. ``horizontal=0`` rotates the title
    onto the left edge (reading along the container's height); otherwise it
    reads normally along the width. Notation-agnostic: any library's
    swimlane-shaped container benefits identically.
    """
    for node in nodes:
        if not node.label:
            continue
        tokens = parse_style(style_of(node.type, node.variant))
        if not _is_swimlane(tokens):
            continue
        required = estimate_text_width(node.label) + ROTATED_LABEL_PADDING
        axis = "min_height" if tokens.get("horizontal") == "0" else "min_width"
        node.extra.setdefault(axis, required)


def _annotate_outside_labels(
    nodes: list[Node], style_of: StyleOf
) -> None:
    """Record how much width a label drawn outside its shape takes up.

    A ``labelPosition=right`` shape (e.g. a BPMN text annotation's bracket,
    its text to the right) reaches past its geometry by the text's width
    (``extra['outside_label_width']``); a ``verticalLabelPosition=bottom``
    shape (a data object, an event) is as wide as the wider of itself and
    its caption (``extra['label_width']``). Layout uses both to keep a
    neighbour off the text. Notation-agnostic: keyed on the style tokens.
    """
    for node in nodes:
        if not node.label:
            continue
        tokens = parse_style(style_of(node.type, node.variant))
        text = estimate_text_width(node.label) + ROTATED_LABEL_PADDING
        if tokens.get("labelPosition") == "right":
            node.extra.setdefault("outside_label_width", text)
        elif tokens.get("verticalLabelPosition") == "bottom":
            node.extra.setdefault("label_width", text)


def _content_size(
    nodes: list[Node],
    edges: list[Edge],
) -> tuple[float, float]:
    """Return final absolute content width/height after layout mutations."""
    xs: list[float] = []
    ys: list[float] = []
    rights: list[float] = []
    bottoms: list[float] = []

    for x, y, width, height in absolute_node_boxes(nodes).values():
        xs.append(x)
        ys.append(y)
        rights.append(x + width)
        bottoms.append(y + height)

    for edge in edges:
        for waypoint in edge.waypoints:
            xs.append(waypoint.x)
            ys.append(waypoint.y)
            rights.append(waypoint.x)
            bottoms.append(waypoint.y)

    if not xs:
        return 0.0, 0.0

    return max(rights) - min(xs), max(bottoms) - min(ys)
