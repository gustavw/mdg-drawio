"""Sync an existing .mdg to a draw.io file: draw.io is the source of truth.

Extends merge with removal and rewriting: a vertex or edge no longer in the
drawing is deleted from the .mdg, a moved node is re-nested, and an edited
label, key or edge end is rewritten in place. Uses the same identity
convention and registry kind classification as merge, applied to the
existing text.
"""

from __future__ import annotations

from dataclasses import dataclass

from mdg_drawio.contracts import (
    ROW_KEY_EXTRA,
    MultiPageDocument,
    derived_edge_id,
)
from mdg_drawio.notation import (
    canonical_function,
    comment_start,
    strip_inline_comment,
)

from .containment import Containment
from .derive import Cell, DocumentResult, RawCell
from .mdg_text import (
    BLOCK_REF_RE,
    KWARG_RE,
    LABEL_KWARG_RE,
    NS_FUNCTION_RE,
    VARIANT_KWARG_RE,
    ExistingIndex,
    argument_token,
    block_range,
    escape_dsl_string,
    merge_ranges,
    replace_keyword,
    replace_structural_argument,
    split_top_level_args,
    strip_page_prefix,
)
from .merge import (
    Insertion,
    MergePlan,
    edge_label_for,
    edge_shape_from_provenance,
    edge_visibility_for,
    label_for,
    plan_merge,
    render_edge_declaration,
    render_merge,
    resolve_endpoint,
    shape_meta,
)
from .style_index import registry_entry


@dataclass(frozen=True)
class ExistingEdge:
    """One existing top-level edge declaration, as parsed from the ``.mdg``
    text (not from the ``.drawio`` -- these are the file's OWN edge lines,
    whatever wrote them)."""

    line_index: int
    shape_id: str
    source_token: str
    target_token: str
    variant: int


def _existing_edges(existing: ExistingIndex) -> list[ExistingEdge]:
    """Every existing DSL line that resolves, via the registry, to an edge
    shape -- with its raw source/target argument tokens.

    ``index_existing``'s ``node_line`` cannot answer this: it records a call
    line under its FIRST argument token regardless of kind, so an edge line
    is silently invisible there once its source's own vertex declaration has
    already claimed that key (see that function's docstring). Classifying by
    the registry's ``kind`` (mirrors :func:`_is_edge_shape`) is the only
    reliable signal available from text alone.
    """
    edges: list[ExistingEdge] = []
    for i, line in enumerate(existing.clean_lines):
        match = NS_FUNCTION_RE.match(line)
        if not match:
            continue
        args = split_top_level_args(match.group("args"))
        variant = 1
        for extra in args[2:]:
            kwarg = VARIANT_KWARG_RE.match(extra)
            if kwarg:
                variant = int(kwarg.group(1))
                break
        ns = match.group("ns")
        function = canonical_function(ns, match.group("function"))
        entry = registry_entry(f"{ns}.{function.lower()}.v{variant}")
        if entry is None or entry.get("kind") != "edge":
            continue
        source = argument_token(args, "source", 0)
        target = argument_token(args, "target", 1)
        if source is None or target is None:
            continue
        # Endpoint-free palette examples are not document relationships and
        # deliberately share the synthetic (None, None) pair.
        if source.strip() == "None" and target.strip() == "None":
            continue
        edges.append(
            ExistingEdge(
                i,
                str(entry["id"]),
                source,
                target,
                variant,
            )
        )
    return edges


def _rewrite_matched_edge(
    existing_edge: ExistingEdge,
    current: CurrentEdge,
    cell: Cell,
    raw_line: str,
    clean_line: str,
) -> str | None:
    """Update one identity-matched edge while preserving compatible kwargs."""
    match = NS_FUNCTION_RE.match(clean_line)
    if match is None:
        return None
    current_meta = shape_meta(current.shape_id) if current.shape_id else None
    existing_meta = shape_meta(existing_edge.shape_id)
    comment_at = comment_start(raw_line)
    comment = f" {raw_line[comment_at:]}" if comment_at is not None else ""

    if current_meta is not None and (
        existing_meta is None or current_meta[:2] != existing_meta[:2]
    ):
        rendered = render_edge_declaration(
            cell,
            current.shape_id or existing_edge.shape_id,
            current.source_node_id,
            current.target_node_id,
        )
        return f"{rendered}{comment}" if rendered is not None else None

    args = split_top_level_args(match.group("args"))
    replace_structural_argument(args, "source", 0, current.source_node_id)
    replace_structural_argument(args, "target", 1, current.target_node_id)
    if current.label is not None:
        rendered_label = (
            f'"{escape_dsl_string(current.label)}"' if current.label else None
        )
        label_token = argument_token(args, "label", 2)
        if label_token is not None:
            if any(
                KWARG_RE.match(argument)
                and argument.split("=", 1)[0].strip() == "label"
                for argument in args
            ):
                replace_keyword(args, "label", rendered_label)
            else:
                positional_indexes = [
                    index
                    for index, argument in enumerate(args)
                    if not KWARG_RE.match(argument)
                ]
                if len(positional_indexes) >= 3:
                    label_index = positional_indexes[2]
                    if rendered_label is None:
                        args.pop(label_index)
                    else:
                        args[label_index] = rendered_label
        elif rendered_label is not None:
            replace_keyword(args, "label", rendered_label)

    variant = current_meta[2] if current_meta is not None else existing_edge.variant
    replace_keyword(args, "variant", str(variant) if variant != 1 else None)
    replace_keyword(
        args,
        "visible",
        str(current.visible) if current.visible is not None else None,
    )
    replace_keyword(args, "edge_id", None)
    ns, function = match.group("ns"), match.group("function")
    return f"{ns}.{function}({', '.join(args)}){comment}"


def _rewrite_node_label_line(
    raw_line: str,
    clean_line: str,
    new_label: str | None,
    keywords: dict[str, str | None] | None = None,
) -> str | None:
    """Replace one surviving node declaration's label and preserve its shape.

    The node id, function, description/other arguments, block colon, indentation,
    and trailing comment remain intact. Both the normal positional label and the
    registry-supported ``label=`` spelling are handled. *new_label* ``None``
    leaves the label alone; *keywords* (name -> already-rendered value, or
    ``None`` to drop it) are set via :func:`replace_keyword`. ``None`` is
    defensive: callers leave an unparseable line untouched rather than
    risking corruption -- including a label given as a ``block`` reference
    (a bare identifier, e.g. ``general.Text(legend, legend_text)``), which
    an inline string would silently detach from its block.
    """
    match = NS_FUNCTION_RE.match(clean_line)
    if match is None:
        return None
    args = split_top_level_args(match.group("args"))
    if not args:
        return None

    if new_label is not None:
        rendered_label = f'"{escape_dsl_string(new_label)}"'
        label_kwarg = next(
            (i for i, argument in enumerate(args) if LABEL_KWARG_RE.match(argument)),
            None,
        )
        if label_kwarg is not None:
            if BLOCK_REF_RE.match(args[label_kwarg].split("=", 1)[1].strip()):
                return None
            args[label_kwarg] = f"label={rendered_label}"
        elif len(args) >= 2 and KWARG_RE.match(args[1]) is None:
            if BLOCK_REF_RE.match(args[1]):
                return None
            args[1] = rendered_label
        else:
            args.insert(1, rendered_label)
    for name, rendered_value in (keywords or {}).items():
        replace_keyword(args, name, rendered_value)

    indent_width = len(raw_line) - len(raw_line.lstrip(" \t"))
    indent = raw_line[:indent_width]
    colon = ":" if clean_line.rstrip().endswith(":") else ""
    comment_at = comment_start(raw_line)
    comment = f" {raw_line[comment_at:]}" if comment_at is not None else ""
    ns, function = match.group("ns"), match.group("function")
    return f"{indent}{ns}.{function}({', '.join(args)}){colon}{comment}"


@dataclass(frozen=True)
class SyncPlan:
    """``mdg sync``'s plan: everything :class:`MergePlan` already computes
    (additions), plus the existing line ranges to delete -- vertices/edges
    no longer present in the current ``.drawio``. draw.io is the source of
    truth: anything genuinely gone there is removed here, never left behind.

    ``node_label_rewrites`` applies labels edited in draw.io to SURVIVING node
    declarations without re-deriving/reordering them. ``edge_token_rewrites``
    covers all semantic updates to an endpoint-matched edge, including removal
    of a legacy ``edge_id`` keyword, label, type/variant, and visibility.
    """

    merge_plan: MergePlan
    removed_ranges: list[tuple[int, int]]
    removed_vertex_count: int
    removed_edge_count: int
    node_label_rewrites: dict[int, str]
    edge_token_rewrites: dict[int, str]
    drawio_id_renames: dict[str, str]


@dataclass(frozen=True)
class CurrentEdge:
    """One draw.io edge with both stable identity and derived semantics."""

    cell_id: str
    shape_id: str | None
    raw_source_id: str
    raw_target_id: str
    source_node_id: str
    target_node_id: str
    label: str | None
    visible: bool | None


def _current_edges(
    cells: list[Cell],
    result: DocumentResult,
    raw_cells: dict[str, RawCell],
    node_ids: dict[str, str],
    existing_ids: set[str],
) -> list[CurrentEdge]:
    results_by_id = {cell.cell_id: cell for cell in result.cells}
    cells_by_id = {cell.cell_id: cell for cell in cells}
    current: list[CurrentEdge] = []
    for cell in cells:
        raw = raw_cells.get(cell.cell_id)
        if raw is None or not raw.is_edge or not raw.source_id or not raw.target_id:
            continue
        source = resolve_endpoint(raw.source_id, node_ids, existing_ids)
        target = resolve_endpoint(raw.target_id, node_ids, existing_ids)
        if source is None or target is None:
            continue
        resolved = results_by_id.get(cell.cell_id)
        derived_shape_id = (
            resolved.chosen.shape_id
            if resolved is not None and resolved.chosen is not None
            else None
        )
        source_cell = cells_by_id[cell.cell_id]
        shape_id = (
            edge_shape_from_provenance(source_cell, resolved) or derived_shape_id
        )
        current.append(
            CurrentEdge(
                cell.cell_id,
                shape_id,
                raw.source_id,
                raw.target_id,
                source,
                target,
                edge_label_for(source_cell),
                edge_visibility_for(source_cell),
            )
        )
    return current


def _match_edges(
    existing_edges: list[ExistingEdge], current_edges: list[CurrentEdge]
) -> dict[int, CurrentEdge]:
    """Match the one allowed edge for each directed endpoint pair."""
    existing_by_pair: dict[tuple[str, str], ExistingEdge] = {}
    for existing_edge in existing_edges:
        pair = (existing_edge.source_token, existing_edge.target_token)
        if pair in existing_by_pair:
            raise ValueError(
                f"duplicate relationship {pair[0]} -> {pair[1]} in .mdg; "
                "only one directed relationship may exist between the same nodes"
            )
        existing_by_pair[pair] = existing_edge

    current_by_pair: dict[tuple[str, str], CurrentEdge] = {}
    for current_edge in current_edges:
        pair = (current_edge.source_node_id, current_edge.target_node_id)
        if pair in current_by_pair:
            raise ValueError(
                f"duplicate relationship {pair[0]} -> {pair[1]} in draw.io; "
                "only one directed relationship may exist between the same nodes"
            )
        current_by_pair[pair] = current_edge

    matches: dict[int, CurrentEdge] = {}
    consumed_cell_ids: set[str] = set()
    for pair, existing in existing_by_pair.items():
        current = current_by_pair.get(pair)
        if current is None:
            current = next(
                (
                    candidate
                    for candidate in current_edges
                    if (
                        candidate.raw_source_id,
                        candidate.raw_target_id,
                    )
                    == pair
                ),
                None,
            )
        if current is not None and current.cell_id not in consumed_cell_ids:
            matches[existing.line_index] = current
            consumed_cell_ids.add(current.cell_id)
    return matches


def _existing_parent_by_id(existing: ExistingIndex) -> dict[str, str | None] | None:
    """``{node_id: parent_node_id}`` for every vertex the existing ``.mdg``
    text currently declares, parsed the same way the real forward pipeline
    would see it -- ``None`` if the text doesn't parse (defensive: sync must
    never itself be the reason an otherwise-workable file becomes
    unparseable to reason about; a caller that can't determine parentage
    simply skips reparent detection for this run rather than crashing)."""
    nodes = existing.parsed_nodes
    if nodes is None:
        return None
    return {node.id: node.parent_id for node in nodes}


def _surviving_node_label_rewrites(
    existing: ExistingIndex,
    cells: list[Cell],
    surviving_ids: set[str],
    result: DocumentResult | None = None,
) -> dict[int, str]:
    """Line rewrites for surviving nodes whose draw.io label was edited --
    and, for a compound row (whose text and key tag live in its sub-cells,
    see derive._resolve_rows), whose key tag was edited."""
    nodes = existing.parsed_nodes
    if nodes is None:
        return {}

    old_by_id = {node.id: node for node in nodes}
    # A multi-page drawio's cell ids are page-prefixed; .mdg ids never are.
    cells_by_id = {
        strip_page_prefix(cell.cell_id): cell for cell in cells if not cell.is_edge
    }
    row_fields_by_id = {
        strip_page_prefix(c.cell_id): c.row_fields
        for c in (result.cells if result else [])
        if c.row_fields
    }
    rewrites: dict[int, str] = {}
    for node_id in surviving_ids:
        cell = cells_by_id.get(node_id)
        old = old_by_id.get(node_id)
        if cell is None or old is None:
            continue
        row_fields = row_fields_by_id.get(node_id)
        new_label = row_fields.get("text") or None if row_fields else label_for(cell)
        if new_label == old.label:
            new_label = None
        keywords: dict[str, str | None] = {}
        if row_fields is not None:
            new_key = row_fields.get("key") or None
            old_key = old.extra.get(ROW_KEY_EXTRA)
            if new_key != (str(old_key) if old_key else None):
                keywords["key"] = (
                    f'"{escape_dsl_string(new_key)}"' if new_key else None
                )
        if new_label is None and not keywords:
            continue
        line_index = existing.node_line[node_id]
        rewritten = _rewrite_node_label_line(
            existing.lines[line_index],
            existing.clean_lines[line_index],
            new_label,
            keywords,
        )
        if rewritten is not None:
            rewrites[line_index] = rewritten
    return rewrites


def _reparented_survivor_ids(
    existing: ExistingIndex,
    current_cell_ids: set[str],
    containments: dict[str, Containment],
) -> set[str]:
    """Existing node ids whose container in the CURRENT ``.drawio`` (per
    *containments*) no longer matches what the existing ``.mdg`` text
    currently declares -- e.g. a cell the user dragged into a different or
    newly-created container without otherwise changing it. Its own cell_id
    still matches, so ``plan_sync``'s "don't disturb what's already there"
    contract would otherwise leave its declaration exactly where it is,
    silently stale relative to where it now actually sits.
    """
    existing_parent_by_id = _existing_parent_by_id(existing)
    if existing_parent_by_id is None:
        return set()
    # A multi-page drawio's cell ids are page-prefixed; .mdg ids never are.
    containment_by_id = {
        strip_page_prefix(cell_id): containment
        for cell_id, containment in containments.items()
    }
    reparented = set()
    for node_id, old_parent in existing_parent_by_id.items():
        if node_id not in current_cell_ids:
            continue  # genuinely gone -- the other removal path covers it
        containment = containment_by_id.get(node_id)
        new_parent = containment.container_node_id if containment else None
        if new_parent != old_parent:
            reparented.add(node_id)
    return reparented


def _cross_page_pairs(existing: ExistingIndex) -> set[tuple[str, str]]:
    """The ``(source, target)`` of every edge the ``.mdg`` declares across
    pages -- the edges the forward generator links instead of drawing.

    Read from the ``.mdg`` itself, never from the drawing: an edge whose
    endpoints only ended up on different pages in draw.io (a node cut and
    pasted onto another page deletes its edges) is a same-page edge the user
    removed, not a cross-page one. Empty when the text does not parse or has
    one page.
    """
    document = existing.document
    if not isinstance(document, MultiPageDocument):
        return set()
    declared = {node.id for page in document.pages for node in page.nodes}
    drawn: set[tuple[str, str]] = set()
    across: set[tuple[str, str]] = set()
    for page in document.pages:
        on_page = {node.id for node in page.nodes}
        for edge in page.edges:
            ends = (edge.source_id, edge.target_id)
            if not all(end in declared for end in ends):
                continue
            (drawn if all(end in on_page for end in ends) else across).add(ends)
    # A shared-section edge is copied onto every page and drawn where both
    # endpoints are; that copy decides.
    return across - drawn


def _is_kept_cross_page(
    edge: ExistingEdge, cross_page: set[tuple[str, str]], current_ids: set[str]
) -> bool:
    """True for an existing cross-page edge whose endpoints both still exist.

    The forward generator does not draw it, so draw.io having no edge cell
    for it is expected, not a deletion. It goes, like any edge, once either
    endpoint is gone; otherwise it is changed or removed in the ``.mdg``.
    """
    return (
        (edge.source_token, edge.target_token) in cross_page
        and edge.source_token in current_ids
        and edge.target_token in current_ids
    )


def plan_sync(
    existing: ExistingIndex,
    cells: list[Cell],
    result: DocumentResult,
    node_ids: dict[str, str],
    containments: dict[str, Containment],
    raw_cells: dict[str, RawCell],
) -> SyncPlan:
    """Compute :func:`plan_merge`'s usual additions PLUS removal of any
    existing vertex or edge no longer present in the current ``.drawio``.

    Existing declarations retain their formatting, comments, and compatible
    extra arguments. Semantic edits made in draw.io are applied in place:
    node labels and an edge's endpoints, label, type/variant, visibility, and
    derived draw.io id. A vertex whose OWN cell_id is gone takes its whole
    nested subtree with it (:func:`block_range`). Edges match by their unique
    directed endpoint pair. Any unmatched existing edge is removed and any
    unmatched current edge is added.

    A survivor whose CONTAINER changed (:func:`_reparented_survivor_ids`) --
    still present, own id unchanged, just moved to sit under a different
    parent in the current ``.drawio`` -- has its own declaration (and any
    subtree nested under it) removed and re-derived too, same as a genuinely
    new cell, so it lands back under its current container instead of
    silently keeping a stale parent. Its OWN existing edges are deliberately
    NOT swept up in that removal (only a truly-gone vertex forces its edges
    out): they reference it by id, unaffected by where its declaration now
    lives in the file.
    """
    current_cell_ids = {strip_page_prefix(c.cell_id) for c in cells}
    truly_removed_roots = existing.node_ids() - current_cell_ids
    reparented_roots = _reparented_survivor_ids(
        existing, current_cell_ids, containments
    )
    removed_roots = truly_removed_roots | reparented_roots
    vertex_ranges = [block_range(existing, node_id) for node_id in removed_roots]

    existing_edges = _existing_edges(existing)
    current_edges = _current_edges(
        cells, result, raw_cells, node_ids, existing.node_ids()
    )
    edge_matches = _match_edges(existing_edges, current_edges)
    cross_page = _cross_page_pairs(existing)
    removed_edge_lines = [
        edge.line_index
        for edge in existing_edges
        if edge.line_index not in edge_matches
        and not _is_kept_cross_page(edge, cross_page, current_cell_ids)
    ]
    edge_ranges = [(i, i + 1) for i in removed_edge_lines]

    removed_ranges = merge_ranges(vertex_ranges + edge_ranges)

    # A node_id whose declaration falls inside a removed range must not
    # block the add-phase from re-deriving a cell that individually still
    # exists in the .drawio (e.g. a shape whose old parent container was
    # deleted, now re-parented or top-level): its old declaration is gone,
    # so it must look "new" again, not "already represented".
    removed_line_set = {i for start, end in removed_ranges for i in range(start, end)}
    surviving_ids = {
        node_id
        for node_id, line in existing.node_line.items()
        if line not in removed_line_set
    }
    reduced_existing = ExistingIndex(
        existing.lines,
        existing.clean_lines,
        {k: v for k, v in existing.node_line.items() if k in surviving_ids},
        {k: v for k, v in existing.node_indent.items() if k in surviving_ids},
    )

    removed_edge_line_set = set(removed_edge_lines)
    matched_cell_ids = {edge.cell_id for edge in edge_matches.values()}
    reduced_cells = [
        cell for cell in result.cells if cell.cell_id not in matched_cell_ids
    ]
    reduced_result = DocumentResult(
        reduced_cells, result.library_scores, result.anchor_votes
    )

    merge_plan = plan_merge(
        reduced_existing, cells, reduced_result, node_ids, containments, raw_cells
    )
    drawio_id_renames = dict(merge_plan.renamed_ids)
    for current_edge in current_edges:
        derived_id = derived_edge_id(
            current_edge.source_node_id, current_edge.target_node_id
        )
        bare_cell_id = strip_page_prefix(current_edge.cell_id)
        if bare_cell_id != derived_id:
            drawio_id_renames[current_edge.cell_id] = derived_id

    node_label_rewrites = _surviving_node_label_rewrites(
        existing, cells, surviving_ids, result
    )

    edge_token_rewrites: dict[int, str] = {}
    cells_by_id = {cell.cell_id: cell for cell in cells}
    for existing_edge in existing_edges:
        if existing_edge.line_index in removed_edge_line_set:
            continue
        current = edge_matches.get(existing_edge.line_index)
        if current is None:
            continue
        cell = cells_by_id.get(current.cell_id)
        if cell is None:
            continue
        rewritten = _rewrite_matched_edge(
            existing_edge,
            current,
            cell,
            existing.lines[existing_edge.line_index],
            existing.clean_lines[existing_edge.line_index],
        )
        if (
            rewritten is not None
            and rewritten != existing.lines[existing_edge.line_index]
        ):
            edge_token_rewrites[existing_edge.line_index] = rewritten

    return SyncPlan(
        merge_plan,
        removed_ranges,
        len(removed_roots),
        len(removed_edge_lines),
        node_label_rewrites,
        edge_token_rewrites,
        drawio_id_renames,
    )


def render_sync(existing: ExistingIndex, plan: SyncPlan) -> str:
    """The full synced text: existing lines minus every removed range, plus
    :func:`plan_merge`'s usual insertions for genuinely new content.

    Applies removal first -- computing a remap from old to new line indices
    -- then reuses :func:`render_merge`'s own splice/colon-fix/tie-break
    logic unchanged against the filtered lines and remapped insertions.
    """
    removed = {i for start, end in plan.removed_ranges for i in range(start, end)}
    remap: dict[int, int] = {}
    kept = 0
    for i in range(len(existing.lines) + 1):
        remap[i] = kept
        if i < len(existing.lines) and i not in removed:
            kept += 1

    line_rewrites = {**plan.edge_token_rewrites, **plan.node_label_rewrites}
    filtered_lines = [
        line_rewrites.get(i, line)
        for i, line in enumerate(existing.lines)
        if i not in removed
    ]
    filtered_clean_lines = [
        strip_inline_comment(line_rewrites[i])
        if i in line_rewrites
        else line
        for i, line in enumerate(existing.clean_lines)
        if i not in removed
    ]
    remapped_insertions = [
        Insertion(
            anchor_line=remap[insertion.anchor_line],
            text=insertion.text,
            colon_fix_line=(
                None
                if insertion.colon_fix_line is None
                else remap[insertion.colon_fix_line]
            ),
            top_level=insertion.top_level,
            anchor_depth=insertion.anchor_depth,
        )
        for insertion in plan.merge_plan.insertions
    ]
    filtered_existing = ExistingIndex(filtered_lines, filtered_clean_lines, {}, {})
    remapped_plan = MergePlan(
        remapped_insertions,
        plan.merge_plan.skipped,
        plan.merge_plan.new_edge_count,
        plan.merge_plan.new_node_count,
        plan.merge_plan.renamed_ids,
    )
    return render_merge(filtered_existing, remapped_plan)
