"""Ranking siblings inside a container.

Orders a container's children along the flow (cycle breaking, topological
ranks), shares one rank scale across sibling containers so lanes line up,
and straightens rank chains and bypassed branches.
"""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Iterator
from dataclasses import dataclass

from ._types import (
    ContainerLayoutOptions,
    Edge,
    Node,
)


def break_cycles(
    node_ids: list[str], pairs: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """Return endpoint pairs with DFS back edges reversed.

    The returned list is a temporary ranking graph. Authored edges are never
    mutated, and pair order/duplicates are retained so callers can map the
    result back to richer edge objects when needed.
    """
    node_id_set = set(node_ids)
    adjacency: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for index, (source, target) in enumerate(pairs):
        if source in node_id_set and target in node_id_set and source != target:
            adjacency[source].append((index, target))

    white, gray, black = 0, 1, 2
    color = {node_id: white for node_id in node_ids}
    reversed_indexes: set[int] = set()
    for root in node_ids:
        if color[root] != white:
            continue
        color[root] = gray
        stack: list[tuple[str, Iterator[tuple[int, str]]]] = [
            (root, iter(adjacency.get(root, [])))
        ]
        while stack:
            node_id, outgoing = stack[-1]
            descended = False
            for edge_index, target in outgoing:
                if color[target] == gray:
                    reversed_indexes.add(edge_index)
                elif color[target] == white:
                    color[target] = gray
                    stack.append((target, iter(adjacency.get(target, []))))
                    descended = True
                    break
            if not descended:
                color[node_id] = black
                stack.pop()

    return [
        (target, source) if index in reversed_indexes else (source, target)
        for index, (source, target) in enumerate(pairs)
    ]


@dataclass(frozen=True)
class SharedRankPlan:
    """A rank->primary-axis-offset scale shared across sibling containers.

    ``ranks`` maps a node id to its rank computed over the COMBINED children
    of every container-sibling (e.g. every Lane's tasks under one Pool), not
    just its own container's children. ``offsets`` maps each distinct rank
    value to a primary-axis offset (x for LR, y for TB) sized from the
    widest/tallest node at that rank ACROSS ALL siblings -- so two lanes
    place same-rank content in the same column even though each one only
    positions its own subset of it.
    """

    ranks: dict[str, int]
    offsets: dict[int, float]


def _sibling_adjacency(
    ranked: list[list[Node]],
    edges: list[Edge],
    parent_by_id: dict[str, str],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Outgoing/incoming adjacency among this rank set's siblings, collapsing
    any edge endpoint outside the set to its nearest sibling ancestor (see
    :func:`_sibling_owner`)."""
    sibling_ids = {n.id for rank in ranked for n in rank}
    out_adj: dict[str, list[str]] = defaultdict(list)
    in_adj: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        source = _sibling_owner(edge.source_id, sibling_ids, parent_by_id)
        target = _sibling_owner(edge.target_id, sibling_ids, parent_by_id)
        if source is None or target is None or source == target:
            continue
        out_adj[source].append(target)
        in_adj[target].append(source)
    return out_adj, in_adj


def _singleton_chain_links(
    ranked: list[list[Node]],
    edges: list[Edge],
    parent_by_id: dict[str, str],
) -> tuple[dict[str, str], dict[str, str], set[str]]:
    """1:1 adjacency among single-occupant ranks: ``next_of``/``prev_of`` map
    a node to its sole chain neighbor, ``singleton_ids`` is every node that is
    alone in its own rank (a precondition for being part of a chain)."""
    out_adj, in_adj = _sibling_adjacency(ranked, edges, parent_by_id)

    singleton_ids = {rank[0].id for rank in ranked if len(rank) == 1}
    next_of: dict[str, str] = {}
    prev_of: dict[str, str] = {}
    for node_id in singleton_ids:
        outs = out_adj.get(node_id, [])
        if len(outs) == 1 and outs[0] in singleton_ids:
            target = outs[0]
            if len(in_adj.get(target, [])) == 1:
                next_of[node_id] = target
                prev_of[target] = node_id
    return next_of, prev_of, singleton_ids


def bypassed_branch_ids(
    ranked: list[list[Node]],
    edges: list[Edge],
    parent_by_id: dict[str, str],
) -> set[str]:
    """Node ids on the LONGER of two parallel paths between the same
    predecessor and successor -- e.g. a gateway's "no" branch that visits one
    extra step before rejoining where its "yes" branch goes directly.

    Detected structurally: a node N with exactly one predecessor P and one
    successor S, where P ALSO has a direct edge straight to S -- a strictly
    shorter alternate route that bypasses N entirely. These are secondary
    detours, not the main sequence, so :func:`drop_bypassed_branches` pushes
    them off the primary flow line.
    """
    out_adj, in_adj = _sibling_adjacency(ranked, edges, parent_by_id)
    direct_edges = {(s, t) for s, targets in out_adj.items() for t in targets}

    branch_ids: set[str] = set()
    for rank in ranked:
        for node in rank:
            preds = in_adj.get(node.id, [])
            succs = out_adj.get(node.id, [])
            if len(preds) != 1 or len(succs) != 1:
                continue
            if (preds[0], succs[0]) in direct_edges:
                branch_ids.add(node.id)
    return branch_ids


def drop_bypassed_branches(
    ranked: list[list[Node]],
    branch_ids: set[str],
    *,
    gap: float,
    horizontal: bool,
) -> None:
    """Push each bypassed branch beyond its rank's occupied cross-axis extent.

    A rank can already contain several siblings. Moving a detour by exactly one
    child slot would put it on top of the next sibling, so each detour is placed
    after every currently occupied slot instead.
    """
    for rank in ranked:
        for node in rank:
            if node.id not in branch_ids:
                continue
            if horizontal:
                occupied_bottom = max(
                    (
                        sibling.y + sibling.height
                        for sibling in rank
                        if sibling is not node
                    ),
                    default=node.y,
                )
                node.y = max(node.y + node.height + gap, occupied_bottom + gap)
            else:
                occupied_right = max(
                    (
                        sibling.x + sibling.width
                        for sibling in rank
                        if sibling is not node
                    ),
                    default=node.x,
                )
                node.x = max(node.x + node.width + gap, occupied_right + gap)


def align_singleton_rank_chains(
    ranked: list[list[Node]],
    edges: list[Edge],
    parent_by_id: dict[str, str],
    *,
    top: float,
    left: float,
    horizontal: bool,
) -> None:
    """Straighten a simple 1:1 chain onto a shared centerline.

    ``_position_children_lr``/``_position_children_tb`` pack each rank from a
    shared top/left edge, so single-occupant ranks of DIFFERENT sizes in the
    same chain -- e.g. an 80px task next to a 50px gateway, or a 50px start
    event ahead of both -- end up centered on different lines even though the
    edges between them should read as one straight line.

    Every node in a maximal chain is centered on ``top/left + (the chain's
    own tallest/widest member) / 2`` -- computed from the WHOLE chain, not
    pairwise from each node's immediate predecessor, so a short node at the
    very front (e.g. a start event) doesn't clamp a taller node behind it
    into a merely "as close as allowed" position instead of true center. This
    also guarantees no member ever moves above/left of ``top``/``left``: the
    tallest member sits exactly there, and no other member is taller than it.
    Only single-occupant ranks are touched: repositioning a rank with
    siblings risks overlapping one of them, which needs real reflow, not a
    nudge (out of scope here).
    """
    next_of, prev_of, singleton_ids = _singleton_chain_links(
        ranked, edges, parent_by_id
    )
    node_by_id = {n.id: n for rank in ranked for n in rank}

    visited: set[str] = set()
    for start_id in singleton_ids:
        if start_id in visited or start_id in prev_of:
            continue  # not a chain head (or already handled via another head)
        chain = [start_id]
        visited.add(start_id)
        current = start_id
        while current in next_of and next_of[current] not in visited:
            current = next_of[current]
            chain.append(current)
            visited.add(current)
        if len(chain) < 2:
            continue
        extent = max(
            (node_by_id[nid].height if horizontal else node_by_id[nid].width)
            for nid in chain
        )
        center = (top if horizontal else left) + extent / 2
        for nid in chain:
            node = node_by_id[nid]
            if horizontal:
                node.y = center - node.height / 2
            else:
                node.x = center - node.width / 2


def align_rank_spine(
    ranked: list[list[Node]], *, top: float, horizontal: bool
) -> None:
    """Centre the leading node of every rank on one line (left-to-right flow).

    :func:`align_singleton_rank_chains` straightens only strict 1:1 chains;
    a rank that holds a branch as well (after a gateway split, or a task
    with a boundary event's flow) stays packed from the top edge, so its
    leading node sits off the line through the ranks around it whenever a
    taller node -- an expanded sub-process -- sets that line, and so does a
    lone node after it that no 1:1 chain reaches. Each rank moves as a
    whole, so the branches below its leading node keep their spacing and
    cannot overlap it.
    """
    if not horizontal:
        return
    leads = [rank[0] for rank in ranked if rank]
    if len(leads) < 2:
        return
    center = top + max(lead.height for lead in leads) / 2
    for rank in ranked:
        if not rank:
            continue
        delta = center - (rank[0].y + rank[0].height / 2)
        for node in rank:
            node.y += delta


def _topological_ranks(
    sibling_ids: set[str],
    edges: list[Edge],
    parent_by_id: dict[str, str],
    order: dict[str, int],
) -> dict[str, int]:
    """Longest-path rank for each id in *sibling_ids*.

    An edge endpoint outside the set collapses to its nearest ancestor that
    IS in the set (:func:`_sibling_owner`), so a deeply-nested descendant's
    edge still counts at its owning sibling's level. Cycles are broken only
    in this temporary endpoint graph; the authored edges remain unchanged.
    """
    pairs: list[tuple[str, str]] = []
    for edge in edges:
        source = _sibling_owner(edge.source_id, sibling_ids, parent_by_id)
        target = _sibling_owner(edge.target_id, sibling_ids, parent_by_id)
        if source is None or target is None or source == target:
            continue
        pair = (source, target)
        if pair not in pairs:
            pairs.append(pair)

    ordered_ids = sorted(sibling_ids, key=order.__getitem__)
    acyclic_pairs = break_cycles(ordered_ids, pairs)
    outgoing: dict[str, list[str]] = defaultdict(list)
    indegree: dict[str, int] = defaultdict(int)
    for source, target in acyclic_pairs:
        if target not in outgoing[source]:
            outgoing[source].append(target)
            indegree[target] += 1

    # deque: a BFS frontier, where list.pop(0) is O(n) per step.
    queue = deque(
        sorted(
            (nid for nid in sibling_ids if indegree[nid] == 0),
            key=order.__getitem__,
        )
    )
    ranks: dict[str, int] = {nid: 0 for nid in sibling_ids}
    visited: set[str] = set()

    while queue:
        nid = queue.popleft()
        visited.add(nid)
        for target in sorted(outgoing[nid], key=order.__getitem__):
            ranks[target] = max(ranks[target], ranks[nid] + 1)
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)

    if len(visited) != len(sibling_ids):
        raise RuntimeError("cycle removal left a cyclic sibling ranking graph")
    return ranks


def rank_sibling_nodes(
    nodes: list[Node],
    edges: list[Edge],
    parent_by_id: dict[str, str],
) -> list[list[Node]]:
    """Group sibling nodes by relationship-derived topological rank."""
    if not nodes:
        return []

    node_by_id = {n.id: n for n in nodes}
    order = {n.id: idx for idx, n in enumerate(nodes)}
    sibling_ids = set(node_by_id)

    ranks = _topological_ranks(sibling_ids, edges, parent_by_id, order)

    rank_numbers = sorted(set(ranks.values()))
    return [
        [
            node_by_id[nid]
            for nid in sorted(
                (nid for nid, rank in ranks.items() if rank == rn),
                key=order.__getitem__,
            )
        ]
        for rn in rank_numbers
    ]


def plan_shared_ranks(
    nodes: list[Node],
    edges: list[Edge],
    parent_by_id: dict[str, str],
    options: ContainerLayoutOptions,
) -> SharedRankPlan | None:
    """A cross-container rank/offset scale for *nodes* -- the COMBINED
    children of every container-sibling under one parent (e.g. every Lane's
    tasks under a Pool). ``None`` only if there is nothing to rank."""
    if not nodes:
        return None
    order = {n.id: idx for idx, n in enumerate(nodes)}
    sibling_ids = set(order)
    ranks = _topological_ranks(sibling_ids, edges, parent_by_id, order)

    horizontal = options.direction != "TB"
    by_rank: dict[int, list[Node]] = defaultdict(list)
    for node in nodes:
        by_rank[ranks[node.id]].append(node)

    offsets: dict[int, float] = {}
    cursor = 0.0
    for rank in sorted(by_rank):
        offsets[rank] = cursor
        widest = max(
            (node.width if horizontal else node.height) for node in by_rank[rank]
        )
        cursor += widest + options.rank_gap
    return SharedRankPlan(ranks=ranks, offsets=offsets)


def position_children_by_shared_plan(
    children: list[Node],
    plan: SharedRankPlan,
    *,
    top: float,
    left: float,
    child_gap: float,
    horizontal: bool,
) -> list[list[Node]]:
    """Position *children* (one container-sibling's share of a combined,
    cross-container ranking) using the plan's SHARED primary-axis offsets, so
    same-rank content lines up across siblings. The cross axis still stacks
    locally: only what THIS container actually has at a given rank affects
    its own cross-axis packing.

    Returns the rank groups (ascending), in the same shape
    :func:`rank_sibling_nodes` returns, so downstream callers (the
    singleton-chain aligner, the degenerate/grid check) don't need to know
    which ranking strategy produced them.
    """
    by_rank: dict[int, list[Node]] = defaultdict(list)
    for child in children:
        by_rank[plan.ranks.get(child.id, 0)].append(child)

    ranked: list[list[Node]] = []
    for rank in sorted(by_rank):
        group = by_rank[rank]
        primary = (left if horizontal else top) + plan.offsets.get(rank, 0.0)
        cursor = top if horizontal else left
        for child in group:
            if horizontal:
                child.x = primary
                child.y = cursor
                cursor += child.height + child_gap
            else:
                child.y = primary
                child.x = cursor
                cursor += child.width + child_gap
        ranked.append(group)
    return ranked


def _sibling_owner(
    node_id: str,
    sibling_ids: set[str],
    parent_by_id: dict[str, str],
) -> str | None:
    """Walk up the parent chain to find the nearest sibling ancestor."""
    current = node_id
    seen: set[str] = set()
    while current and current not in seen:
        if current in sibling_ids:
            return current
        seen.add(current)
        current = parent_by_id.get(current, "")
    return None
