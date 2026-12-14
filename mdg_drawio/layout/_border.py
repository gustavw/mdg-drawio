"""Children attached to their parent's border (e.g. BPMN boundary events).

They sit out the layout run and are then placed on the host's border.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from itertools import pairwise

from ._container_layout import absolute_node_boxes
from ._types import (
    BORDER_ATTACHED_KEY,
    Edge,
    Node,
)

# Edge.extra flag on a stand-in edge used only while the layout runs.
_BORDER_PROXY_KEY = "_border_proxy"


@dataclass
class BorderDetachment:
    """Border-attached nodes taken out of a layout run, and their edges."""

    attached: list[Node]
    edges: list[Edge]


def detach_border_children(
    nodes: list[Node], edges: list[Edge], attached_ids: frozenset[str]
) -> tuple[list[Node], list[Edge], BorderDetachment]:
    """Take border-attached children out of the layout input.

    Such a child (named in *attached_ids* and nested under a node on this
    page) is not part of its parent's content: laying it out as a child
    would place it inside the parent and grow the parent around it. Instead
    each edge touching it is replaced, for the layout run only, by a
    stand-in on its parent -- so whatever the child leads to is still ranked
    after the parent -- and :func:`reattach_border_children` restores both.
    """
    node_by_id = {node.id: node for node in nodes}
    host_of = {
        node.id: node.parent_id
        for node in nodes
        if node.id in attached_ids
        and node.parent_id in node_by_id
        and node.parent_id not in attached_ids
    }
    if not host_of:
        return nodes, edges, BorderDetachment([], [])
    attached = [node for node in nodes if node.id in host_of]
    for node in attached:
        node.extra[BORDER_ATTACHED_KEY] = True
    kept_nodes = [node for node in nodes if node.id not in host_of]
    for node in kept_nodes:
        if any(child in host_of for child in node.contains):
            node.contains = [c for c in node.contains if c not in host_of]

    kept_edges: list[Edge] = []
    touched: list[Edge] = []
    for edge in edges:
        if edge.source_id in host_of or edge.target_id in host_of:
            touched.append(edge)
        else:
            kept_edges.append(edge)
    pairs = {(edge.source_id, edge.target_id) for edge in kept_edges}
    proxies: list[Edge] = []
    for edge in touched:
        source = host_of.get(edge.source_id, edge.source_id)
        target = host_of.get(edge.target_id, edge.target_id)
        if source == target or (source, target) in pairs:
            continue
        pairs.add((source, target))
        proxies.append(
            replace(
                edge,
                source_id=source,
                target_id=target,
                waypoints=[],
                extra={**edge.extra, _BORDER_PROXY_KEY: True},
            )
        )
    return kept_nodes, kept_edges + proxies, BorderDetachment(attached, touched)


_BORDER_CHILD_GAP = 10.0


def _border_slots(host: Node, children: list[Node]) -> list[float]:
    """Parent-relative x of each border child along *host*'s bottom edge.

    Children are spread evenly when they fit; otherwise they are packed
    side by side (``_BORDER_CHILD_GAP`` apart), centred on the parent, so
    they never overlap even on a narrow parent.
    """
    count = len(children)
    centres = [host.width * (i + 1) / (count + 1) for i in range(count)]
    xs = [c - child.width / 2 for c, child in zip(centres, children, strict=True)]
    overlaps = any(
        left + child.width + _BORDER_CHILD_GAP > right
        for (left, child), (right, _) in pairwise(zip(xs, children, strict=True))
    )
    if not overlaps:
        return xs
    total = sum(child.width for child in children) + _BORDER_CHILD_GAP * (count - 1)
    x = (host.width - total) / 2
    packed: list[float] = []
    for child in children:
        packed.append(x)
        x += child.width + _BORDER_CHILD_GAP
    return packed


def reattach_border_children(
    nodes: list[Node], edges: list[Edge], detachment: BorderDetachment
) -> tuple[list[Node], list[Edge]]:
    """Put detached border children back, spread along the parent's bottom.

    Each child becomes parent-relative again, centred on the parent's
    bottom edge (half outside, as draw.io draws a boundary event); several
    children of one parent are spaced evenly. Stand-in edges are dropped
    and the authored edges return unrouted, so draw.io connects them to the
    child itself.
    """
    if not detachment.attached:
        return nodes, edges
    node_by_id = {node.id: node for node in nodes}
    by_host: dict[str, list[Node]] = defaultdict(list)
    for child in detachment.attached:
        if child.parent_id is not None:
            by_host[child.parent_id].append(child)
    boxes = absolute_node_boxes(nodes)
    for host_id, children in by_host.items():
        host = node_by_id.get(host_id)
        if host is None:
            continue
        host_x, host_y, _, _ = boxes[host_id]
        for child, x in zip(children, _border_slots(host, children), strict=True):
            child.x = x
            child.y = host.height - child.height / 2
            child.abs_x = host_x + child.x
            child.abs_y = host_y + child.y
    kept = [edge for edge in edges if not edge.extra.get(_BORDER_PROXY_KEY)]
    return nodes + detachment.attached, kept + detachment.edges
