"""Container layout utilities — parent/child layout and boundary geometry.

Works with ``Node`` and ``Edge`` types from the layout package contract.
Pure geometry helpers; does not depend on any notation.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import ceil

from ._ranking import (
    SharedRankPlan,
    align_rank_spine,
    align_singleton_rank_chains,
    bypassed_branch_ids,
    drop_bypassed_branches,
    plan_shared_ranks,
    position_children_by_shared_plan,
    rank_sibling_nodes,
)
from ._stack import stack_children
from ._types import (
    BORDER_ATTACHED_KEY,
    CHILD_LAYOUT_FREE,
    CHILD_LAYOUT_KEY,
    CHILD_LAYOUT_STACK,
    PADDING_EXTRA_KEY_PREFIX,
    ContainerLayoutOptions,
    Edge,
    Node,
    SizeResolver,
    resolve_node_size,
)

_RELATIVE_CHILDREN_KEY = "_layout_children_relative"

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class ContainerState:
    """Hierarchy facts computed while laying out container interiors."""

    parent_by_id: dict[str, str]
    top_level_nodes: list[Node]
    top_level_by_id: dict[str, str]


def _node_size(node: Node, size_of: SizeResolver) -> tuple[float, float]:
    default_w, default_h = resolve_node_size(size_of, node)
    w = node.width if node.width else float(default_w)
    h = node.height if node.height else float(default_h)
    return w, h


def _contains_ids(node: Node) -> list[str]:
    """Ids this node declares it contains (``Node.contains``, the inverse of
    a child's ``parent_id``) -- the field the generator's container
    detection reads too."""
    return [str(value) for value in node.contains if value]


def _would_create_parent_cycle(
    child_id: str,
    parent_id: str,
    parent_by_id: dict[str, str],
) -> bool:
    current = parent_id
    seen: set[str] = set()
    while current:
        if current == child_id:
            return True
        if current in seen:
            return True
        seen.add(current)
        current = parent_by_id.get(current, "")
    return False


def build_parent_map(nodes: list[Node]) -> dict[str, str]:
    node_by_id = {node.id: node for node in nodes}
    parent_by_id: dict[str, str] = {}

    for node in nodes:
        parent_id = node.parent_id
        if (
            parent_id is not None
            and parent_id in node_by_id
            and parent_id != node.id
            and not _would_create_parent_cycle(node.id, parent_id, parent_by_id)
        ):
            parent_by_id[node.id] = parent_id

    for parent in nodes:
        for child_id in _contains_ids(parent):
            child = node_by_id.get(child_id)
            if child is None or child.id == parent.id:
                continue
            existing_parent = parent_by_id.get(child.id)
            if existing_parent is None:
                if _would_create_parent_cycle(child.id, parent.id, parent_by_id):
                    continue
                parent_by_id[child.id] = parent.id
                child.parent_id = parent.id
            elif existing_parent != parent.id:
                continue

    return parent_by_id


def _children_by_parent(
    nodes: list[Node],
    parent_by_id: dict[str, str],
) -> dict[str, list[Node]]:
    by_parent: dict[str, list[Node]] = defaultdict(list)
    for node in nodes:
        parent_id = parent_by_id.get(node.id)
        if parent_id is not None:
            by_parent[parent_id].append(node)
    return by_parent


def _top_level_id(node_id: str, parent_by_id: dict[str, str]) -> str:
    current = node_id
    seen: set[str] = set()
    while current in parent_by_id and current not in seen:
        seen.add(current)
        current = parent_by_id[current]
    return current


def _coerce_padding(value: object, node: Node, key: str) -> float:
    """Coerce a padding override to float, naming the node/key on failure."""
    if isinstance(value, (int, float, str)):
        try:
            return float(value)
        except ValueError:
            pass
    raise ValueError(
        f"node {node.id!r}: padding {key!r} must be numeric, got {value!r}"
    )


def _padding_values(
    node: Node,
    default_padding: dict[str, float],
) -> tuple[float, float, float, float]:
    padding = dict(default_padding)
    # Additive per-side clearance on top of the resolved inset (e.g. to keep
    # inner shapes clear of a top header). See the registry shapes' ``corrections``.
    for key in ("top", "right", "bottom", "left"):
        extra_key = f"{PADDING_EXTRA_KEY_PREFIX}{key}"
        add = node.extra.get(extra_key)
        if add is not None:
            base = _coerce_padding(padding.get(key, 0), node, key)
            padding[key] = base + _coerce_padding(add, node, extra_key)

    return (
        _coerce_padding(padding.get("top", 0), node, "top"),
        _coerce_padding(padding.get("right", 0), node, "right"),
        _coerce_padding(padding.get("bottom", 0), node, "bottom"),
        _coerce_padding(padding.get("left", 0), node, "left"),
    )


def _position_children_lr(
    ranked: list[list[Node]],
    *,
    top: float,
    left: float,
    rank_gap: float,
    child_gap: float,
) -> None:
    x = left
    for rank in ranked:
        y = top
        for child in rank:
            child.x = x
            child.y = y
            y += child.height + child_gap
        x += max((child.width for child in rank), default=0.0) + rank_gap


def _position_children_tb(
    ranked: list[list[Node]],
    *,
    top: float,
    left: float,
    rank_gap: float,
    child_gap: float,
) -> None:
    y = top
    for rank in ranked:
        x = left
        for child in rank:
            child.x = x
            child.y = y
            x += child.width + child_gap
        y += max((child.height for child in rank), default=0.0) + rank_gap


# Containers with at least this many children are packed into a grid rather than
# one rank-per-column row — a long dependency chain of components would otherwise
# spread across the whole canvas (see the generated Code view).
_GRID_MIN_CHILDREN = 5
# Target grid shape: slightly wider than tall (reads well for component clusters).
_GRID_ASPECT = 1.6


def _position_children_grid(
    children: list[Node],
    *,
    top: float,
    left: float,
    col_gap: float,
    row_gap: float,
    cols: int,
) -> None:
    """Pack *children* into a left-to-right, top-to-bottom grid of *cols* columns.

    Columns are sized to their own widest member (and rows to their tallest),
    so a single wide child does not inflate every column. Input order (rank
    order) is preserved as reading order, so dependency flow is still roughly
    visible.
    """
    if not children:
        return
    rows = ceil(len(children) / cols)

    col_width = [0.0] * cols
    row_height = [0.0] * rows
    for index, child in enumerate(children):
        row, col = divmod(index, cols)
        col_width[col] = max(col_width[col], child.width)
        row_height[row] = max(row_height[row], child.height)

    col_x = [left] * cols
    for col in range(1, cols):
        col_x[col] = col_x[col - 1] + col_width[col - 1] + col_gap
    row_y = [top] * rows
    for row in range(1, rows):
        row_y[row] = row_y[row - 1] + row_height[row - 1] + row_gap

    for index, child in enumerate(children):
        row, col = divmod(index, cols)
        child.x = col_x[col]
        child.y = row_y[row]


def _position_ranked_children(
    ranked: list[list[Node]],
    options: ContainerLayoutOptions,
    *,
    top: float,
    left: float,
    child_gap: float,
) -> None:
    if options.direction == "TB":
        _position_children_tb(
            ranked,
            top=top,
            left=left,
            rank_gap=options.rank_gap,
            child_gap=child_gap,
        )
        return

    _position_children_lr(
        ranked,
        top=top,
        left=left,
        rank_gap=options.rank_gap,
        child_gap=child_gap,
    )


def _grow_parent_to_fit_children(
    parent: Node,
    children: list[Node],
    *,
    right_pad: float,
    bottom_pad: float,
) -> None:
    max_right = max((child.x + child.width for child in children), default=0.0)
    max_bottom = max((child.y + child.height for child in children), default=0.0)
    # A stacking shape laid out freely (a pool without lanes) has a palette
    # size meant for its bands, not its flow: fit the flow instead.
    fit = parent.extra.get(CHILD_LAYOUT_KEY) == CHILD_LAYOUT_FREE
    width = max(0.0 if fit else parent.width, max_right + right_pad)
    height = max(0.0 if fit else parent.height, max_bottom + bottom_pad)

    # A container whose OWN title needs a minimum span (e.g. a swimlane with a
    # rotated header, sized in convert.py's ``_annotate_rotated_label_sizing``
    # from the label's rendered length) must not shrink back below it just
    # because its children happen to need less room -- otherwise draw.io wraps
    # the title into overlapping sub-lines within the header band's thin
    # ``startSize``. Generic ``extra`` keys keep this notation-agnostic.
    min_width = parent.extra.get("min_width")
    if min_width is not None:
        width = max(width, float(min_width))
    min_height = parent.extra.get("min_height")
    if min_height is not None:
        height = max(height, float(min_height))

    parent.width = width
    parent.height = height


def regrow_containers_to_fit_children(
    nodes: list[Node], default_padding: dict[str, float]
) -> None:
    """Re-fit every container's width/height to its children's CURRENT
    geometry, deepest containers first.

    ``engine/convert.py`` re-applies the geometry overlay a second time
    after layout, restoring each node's own prior manual position/size --
    but a container was already grown (via :func:`_grow_parent_to_fit_
    children`) to fit the positions layout computed *before* that overlay
    pass, and nothing re-grows it afterward. If the overlay-restored
    children end up somewhere else, the container's stored size goes stale:
    too small (children overflow/clip past its border) or too large (dead
    space), which reads as "the container lost its manual layout" even
    though the children themselves are exactly where they were left.

    Only touches containers :func:`_layout_container_children` actually
    positioned (flagged via ``_RELATIVE_CHILDREN_KEY``) -- anything else
    was never grown to fit children in the first place, so there is nothing
    to redo. A ``child_layout: stack`` container (:func:`stack_children`)
    is refit with NO padding, matching its own tight-fit invariant (the
    parent's size is the exact stacked extent, unpadded, so draw.io's own
    stack re-layout on load is a no-op) -- applying the generic padding
    here would widen/heighten it every regenerate even when nothing moved.
    """
    if not nodes:
        return
    parent_by_id = build_parent_map(nodes)
    if not parent_by_id:
        return
    node_by_id = {node.id: node for node in nodes}
    by_parent = _children_by_parent(nodes, parent_by_id)

    def regrow(parent_id: str) -> None:
        children = [
            child
            for child in by_parent.get(parent_id, [])
            if not child.extra.get(BORDER_ATTACHED_KEY)
        ]
        for child in children:
            if child.id in by_parent:
                regrow(child.id)
        if children:
            _regrow_one_container(
                node_by_id[parent_id], children, default_padding
            )

    for node in nodes:
        if node.id not in parent_by_id and node.id in by_parent:
            regrow(node.id)


def _regrow_one_container(
    parent: Node, children: list[Node], default_padding: dict[str, float]
) -> None:
    if not parent.extra.get(_RELATIVE_CHILDREN_KEY):
        return
    if parent.extra.get(CHILD_LAYOUT_KEY) == CHILD_LAYOUT_STACK:
        right_pad, bottom_pad = 0.0, 0.0
    else:
        _, right_pad, bottom_pad, _ = _padding_values(parent, default_padding)
    _grow_parent_to_fit_children(
        parent, children, right_pad=right_pad, bottom_pad=bottom_pad
    )


def _layout_container_children(
    parent: Node,
    children: list[Node],
    edges: list[Edge],
    parent_by_id: dict[str, str],
    size_of: SizeResolver,
    options: ContainerLayoutOptions,
    shared_rank_plan: SharedRankPlan | None = None,
) -> None:
    parent.extra[_RELATIVE_CHILDREN_KEY] = True
    for child in children:
        child.width, child.height = _node_size(child, size_of)

    top_pad, right_pad, bottom_pad, left_pad = _padding_values(
        parent,
        options.default_padding,
    )
    child_gap = options.column_gap
    if parent.extra.get("start_side") == "left":
        # Title band down the left edge: children start beside it.
        left_pad += float(parent.extra.get("start_size", 0))
        top = top_pad
    else:
        top = float(parent.extra.get("start_size", 0)) + top_pad

    if options.grid:
        # Document-level override (frontmatter `grid: true`, layered mode
        # only): every container's siblings are forced into a square-ish
        # grid, regardless of any per-shape ordering convention (stack
        # containers, shared-rank-plan siblings) below.
        cols = max(1, ceil(len(children) ** 0.5))
        _position_children_grid(
            children,
            top=top,
            left=left_pad,
            col_gap=child_gap,
            # A plain visual grid has no "rank" axis to justify a larger
            # gap on one dimension -- unlike the degenerate-chain auto-grid
            # below (a real dependency chain, where rank_gap matches the
            # primary-axis spacing used everywhere else), both axes here
            # use the same gap so rows and columns read as one uniform grid.
            row_gap=child_gap,
            cols=cols,
        )
        _grow_parent_to_fit_children(
            parent, children, right_pad=right_pad, bottom_pad=bottom_pad
        )
        return

    if parent.extra.get(CHILD_LAYOUT_KEY) == CHILD_LAYOUT_STACK:
        stack_children(parent, children)
        return

    horizontal = options.direction != "TB"

    if shared_rank_plan is not None:
        # This container is one of ≥2 container-siblings (e.g. a Lane among
        # a Pool's Lanes) whose combined children were already ranked
        # together one level up, so a flow crossing between siblings still
        # lines up on the primary axis -- see shared_rank_plan.
        ranked = position_children_by_shared_plan(
            children,
            shared_rank_plan,
            top=top,
            left=left_pad,
            child_gap=child_gap,
            horizontal=horizontal,
        )
        align_singleton_rank_chains(
            ranked, edges, parent_by_id, top=top, left=left_pad, horizontal=horizontal
        )
        align_rank_spine(ranked, top=top, horizontal=horizontal)
        branch_ids = bypassed_branch_ids(ranked, edges, parent_by_id)
        drop_bypassed_branches(
            ranked, branch_ids, gap=child_gap, horizontal=horizontal
        )
    else:
        ranked = rank_sibling_nodes(children, edges, parent_by_id)
        # A "degenerate" ranking has no rank wider than one node — a dependency
        # chain (or a cycle that defeats ranking), so the primary axis alone
        # would produce a long thin strip (N columns in LR, N rows in TB).
        # Grid-pack those to use both axes. A ranking *with* parallelism (some
        # rank has ≥2 nodes) keeps the primary flow: siblings spread on the
        # secondary axis, ranks advance on the primary — i.e. primary TB ⇒
        # secondary LR, and vice versa.
        degenerate = max((len(rank) for rank in ranked), default=0) <= 1
        if degenerate and len(children) >= _GRID_MIN_CHILDREN:
            ordered = [child for rank in ranked for child in rank]
            auto_cols = max(1, ceil((len(ordered) * _GRID_ASPECT) ** 0.5))
            _position_children_grid(
                ordered,
                top=top,
                left=left_pad,
                col_gap=child_gap,
                row_gap=options.rank_gap,
                cols=auto_cols,
            )
        else:
            _position_ranked_children(
                ranked,
                options,
                top=top,
                left=left_pad,
                child_gap=child_gap,
            )
            align_singleton_rank_chains(
                ranked,
                edges,
                parent_by_id,
                top=top,
                left=left_pad,
                horizontal=horizontal,
            )
            align_rank_spine(ranked, top=top, horizontal=horizontal)
            branch_ids = bypassed_branch_ids(ranked, edges, parent_by_id)
            drop_bypassed_branches(
                ranked, branch_ids, gap=child_gap, horizontal=horizontal
            )
    _grow_parent_to_fit_children(
        parent,
        children,
        right_pad=right_pad,
        bottom_pad=bottom_pad,
    )


def _layout_container_tree(
    parent_id: str,
    by_parent: dict[str, list[Node]],
    node_by_id: dict[str, Node],
    edges: list[Edge],
    parent_by_id: dict[str, str],
    size_of: SizeResolver,
    options: ContainerLayoutOptions,
    shared_rank_plan: SharedRankPlan | None = None,
) -> None:
    children = by_parent.get(parent_id, [])

    # If ≥2 of this parent's own children are THEMSELVES containers (e.g. two
    # Lanes under a Pool), their grandchildren need ONE shared rank/offset
    # scale -- otherwise each child container ranks and positions its content
    # in total isolation, and a flow crossing from one to the other lands on
    # an arbitrary, independently-chosen column (see shared_rank_plan).
    container_children = [c for c in children if c.id in by_parent]
    grandchildren_plan = None
    if len(container_children) >= 2:
        combined_grandchildren = [
            grandchild
            for container_child in container_children
            for grandchild in by_parent.get(container_child.id, [])
        ]
        grandchildren_plan = plan_shared_ranks(
            combined_grandchildren, edges, parent_by_id, options
        )

    for child in children:
        if child.id in by_parent:
            _layout_container_tree(
                child.id,
                by_parent,
                node_by_id,
                edges,
                parent_by_id,
                size_of,
                options,
                shared_rank_plan=grandchildren_plan,
            )

    if children:
        _layout_container_children(
            node_by_id[parent_id],
            children,
            edges,
            parent_by_id,
            size_of,
            options,
            shared_rank_plan=shared_rank_plan,
        )


def apply_container_layout(
    nodes: list[Node],
    edges: list[Edge],
    size_of: SizeResolver,
    *,
    direction: str,
    rank_gap: float,
    column_gap: float,
    default_padding: dict[str, float],
    grid: bool = False,
) -> ContainerState:
    """Lay out generic parent/child containers and return hierarchy state.

    Any node with children from ``parent_id`` or ``Node.contains`` behaves
    as a container. Children are positioned relative to their parent so draw.io
    containment works naturally, while the parent expands to enclose its direct
    children plus padding. Non-container nodes are left unchanged.
    """
    if not nodes:
        return ContainerState({}, [], {})

    parent_by_id = build_parent_map(nodes)
    if not parent_by_id:
        return ContainerState(
            {},
            list(nodes),
            {node.id: node.id for node in nodes},
        )

    node_by_id = {node.id: node for node in nodes}
    by_parent = _children_by_parent(nodes, parent_by_id)
    options = ContainerLayoutOptions(
        direction=direction,
        rank_gap=rank_gap,
        column_gap=column_gap,
        default_padding=default_padding,
        grid=grid,
    )

    top_level_nodes = [
        node for node in nodes if node.id not in parent_by_id
    ]
    for node in top_level_nodes:
        if node.id in by_parent:
            _layout_container_tree(
                node.id,
                by_parent,
                node_by_id,
                edges,
                parent_by_id,
                size_of,
                options,
            )

    top_level_by_id = {
        node.id: _top_level_id(node.id, parent_by_id) for node in nodes
    }
    return ContainerState(parent_by_id, top_level_nodes, top_level_by_id)


def absolute_node_boxes(
    nodes: list[Node],
) -> dict[str, Box]:
    """Return absolute page-frame boxes for nodes with parent-relative children."""
    node_by_id = {node.id: node for node in nodes}
    parent_by_id = build_parent_map(nodes)
    boxes: dict[str, Box] = {}

    def _box(node_id: str) -> Box:
        if node_id in boxes:
            return boxes[node_id]
        node = node_by_id[node_id]
        x = node.x
        y = node.y
        parent_id = parent_by_id.get(node_id)
        if parent_id in node_by_id:
            px, py, _pw, _ph = _box(parent_id)
            x += px
            y += py
        boxes[node_id] = (x, y, node.width, node.height)
        return boxes[node_id]

    for node in nodes:
        _box(node.id)
    return boxes


# ---------------------------------------------------------------------------
# Border-attached children (e.g. BPMN boundary events)
# ---------------------------------------------------------------------------
