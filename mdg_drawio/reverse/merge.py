"""Merge newly-derived cells into an existing ``.mdg`` file, correctly nested
and indented, without disturbing anything already there.

This is a TEXT-level merge, not a model-level one: an existing ``.mdg`` file
is hand-authored (comments, exact formatting, manual arrangement), so we
insert new lines at the right place rather than re-serializing the whole
document from a freshly-built model (which would risk reformatting or
dropping content the forward generator doesn't round-trip).

The identity a "new" cell is judged against is the SAME one the forward
generator and its geometry overlay already rely on
(:mod:`mdg_drawio.generator.overlay`): a previously-generated node's draw.io
cell id equals its ``.mdg`` node_id. So a resolved cell is "already
represented" iff its raw draw.io ``cell_id`` matches a node_id already
declared in the existing file; anything else is genuinely new.

Safety: this module only ever computes a new text (:func:`render_merge`) or
validates one (:func:`validate`, which re-parses the result through the same
parser the real pipeline uses) -- it never writes a file itself. The CLI
(``mdg_drawio/reverse/merge_cli.py``) is responsible for the dry-run-by-default,
validate-before-write contract.

Edges are emitted too, as flat top-level statements (``lib.Function(source,
target[, label])``, per GRAMMAR.md -- edges take no block and aren't nested),
appended after any new top-level vertex subtree. An edge's endpoints must
themselves resolve to a known node -- either newly assigned in this run, or
already declared in the existing file -- otherwise it is skipped and reported,
same as an unresolved vertex.

Vertex identity is its semantic node id. Edge identity is derived from its
unique directed endpoint pair as ``<source>-<target>``; it is never persisted
as metadata in the ``.mdg``. Sync normalizes the corresponding draw.io cell id.

:mod:`mdg_drawio.reverse.sync` (the `mdg sync` verb) builds on this plan
with removal and in-place rewrites; :mod:`mdg_drawio.reverse.mdg_text` holds
the line-level reading and editing both use.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from mdg_drawio.markup import html_to_markdown
from mdg_drawio.notation import parse as parse_mdg
from mdg_drawio.notation import shapes_by_function

from .containment import Containment
from .derive import RESOLVED_ROW_PART, Cell, CellResult, DocumentResult, RawCell
from .mdg_text import (
    INDENT_STEP,
    ExistingIndex,
    add_colon,
    block_is_open,
    canonical_call_line,
    escape_dsl_string,
    needs_colon,
    strip_page_prefix,
)
from .style_index import registry_entry, row_type_spec


def _child_insertion(
    existing: ExistingIndex, container_node_id: str
) -> tuple[int, str]:
    """(line index to insert before, indent string for the new child)."""
    start = existing.node_line[container_node_id]
    container_indent = len(existing.node_indent[container_node_id])
    if not block_is_open(existing, container_node_id):
        # No real block open yet -- the new child goes immediately after the
        # declaration, one step deeper, regardless of any misleadingly
        # indented content below it (which isn't really nested under it).
        return start + 1, existing.node_indent[container_node_id] + INDENT_STEP
    first_child_indent: str | None = None
    end = start + 1
    for i in range(start + 1, len(existing.lines)):
        line = existing.lines[i]
        if not line.strip():
            end = i + 1
            continue
        indent_width = len(line) - len(line.lstrip(" \t"))
        if indent_width <= container_indent:
            break
        if first_child_indent is None:
            first_child_indent = line[:indent_width]
        end = i + 1
    child_indent = first_child_indent or (
        existing.node_indent[container_node_id] + INDENT_STEP
    )
    return end, child_indent


def label_for(cell: Cell) -> str | None:
    """The best label a hand-drawn cell offers, or ``None`` if there isn't a
    trustworthy one -- callers fall back to the ``label or node_id``
    convention the forward engine already applies (GRAMMAR.md/dsl_engine.py).

    Three sources, in priority order:

    1. A C4 object cell's own ``c4Name`` attribute -- takes priority over its
       plain ``value``, which for an untouched palette cell is only an
       unsubstituted ``%c4Name%`` template (see :class:`Cell`).
    2. An object-wrapped cell's generic draw.io ``label`` attribute -- how
       every OTHER notation's object cells carry their user-typed text (a
       bpmn2 Pool/Lane/task is ``<object label="...">``, no C4-style
       template substitution involved).
    3. The cell's own ``value`` -- a bare (non-object-wrapped) vertex or edge.

    Anything that still looks like a template placeholder is skipped rather
    than guessed at. Raw HTML (draw.io renders a label as HTML whenever its
    style sets ``html=1`` -- the common case, including a plain multi-line
    label typed in the UI, each line its own ``<div>``) is converted to
    markdown via :func:`~mdg_drawio.markup.html_to_markdown` rather than
    discarded -- losing an entire label just because it has formatting (or
    simply spans more than one line) would otherwise silently drop real
    content the user typed.
    """
    name = cell.object_attrs.get("c4Name", "").strip()
    if name and "%" not in name:
        return name
    label = cell.object_attrs.get("label", "").strip()
    if label and "%" not in label:
        return html_to_markdown(label) if "<" in label else label
    value = cell.value.strip()
    if value and "%" not in value:
        return html_to_markdown(value) if "<" in value else value
    return None


def edge_label_for(cell: Cell) -> str | None:
    """Extract connector text, including C4's edge-specific object field."""
    description = cell.object_attrs.get("c4Description", "").strip()
    if description and "%" not in description:
        return html_to_markdown(description) if "<" in description else description
    return label_for(cell)


def edge_visibility_for(cell: Cell) -> bool | None:
    """Recover authored visibility, separating it from generated hiding."""
    marker = cell.mdg_visibility
    expected = cell.mdg_expected_visible
    if marker in ("auto", "visible", "hidden") and expected is not None:
        if cell.actual_visible != expected:
            return cell.actual_visible
        if marker == "visible":
            return True
        if marker == "hidden":
            return False
        return None
    # Markerless legacy XML has no provenance. A visible edge used the default;
    # a hidden edge is conservatively treated as an authored choice.
    return None if cell.actual_visible else False


def edge_shape_from_provenance(
    cell: Cell, resolved: CellResult | None
) -> str | None:
    """Use generator provenance only to disambiguate visually equal shapes."""
    if not cell.mdg_type or cell.mdg_variant is None:
        return None
    try:
        library, function = cell.mdg_type.split(".", 1)
        entries = shapes_by_function(library).get(function, [])
    except (KeyError, FileNotFoundError, ValueError):
        return None
    shape_id = next(
        (
            str(entry["id"])
            for entry in entries
            if int(entry.get("variant", 1)) == cell.mdg_variant
            and entry.get("kind") == "edge"
        ),
        None,
    )
    if shape_id is None:
        return None
    # If the visible style uniquely identifies another shape, it was edited in
    # draw.io and must win. Provenance only resolves fingerprint collisions.
    if resolved is not None and resolved.resolved_by == "unique":
        return None
    candidate_ids = (
        {candidate.shape_id for candidate in resolved.candidates} if resolved else set()
    )
    return shape_id if not candidate_ids or shape_id in candidate_ids else None


def shape_meta(shape_id: str) -> tuple[str, str, int] | None:
    """(library, function name, variant) from the registry, or ``None`` if
    the shape id doesn't resolve (defensive; should not happen for a shape
    that came from the loaded StyleIndex)."""
    library = shape_id.split(".")[0]
    row_spec = row_type_spec(shape_id)
    if row_spec is not None:
        # Row types take no variant (see derive._resolve_rows).
        return library, str(row_spec["name"]), 1
    entry = registry_entry(shape_id)
    if entry is None:
        return None
    return library, str(entry["function"]), int(entry.get("variant", 1))


def _render_declaration(
    cell: Cell,
    shape_id: str,
    node_id: str,
    indent: str,
    opens_block: bool,
    row_fields: dict[str, str] | None = None,
) -> str | None:
    """One vertex declaration. A compound row's text and key tag come from
    *row_fields* (its leaf sub-cells, see derive._resolve_rows), never from
    the row cell itself, whose own ``value`` is always empty."""
    meta = shape_meta(shape_id)
    if meta is None:
        return None
    library, function, variant = meta
    args = [node_id]
    label = row_fields.get("text") or None if row_fields else label_for(cell)
    if label is not None:
        args.append(f'"{escape_dsl_string(label)}"')
    if row_fields and row_fields.get("key"):
        args.append(f'key="{escape_dsl_string(row_fields["key"])}"')
    variant_suffix = f", variant={variant}" if variant != 1 else ""
    colon = ":" if opens_block else ""
    return f"{indent}{library}.{function}({', '.join(args)}{variant_suffix}){colon}"


def render_edge_declaration(
    cell: Cell,
    shape_id: str,
    source_node_id: str,
    target_node_id: str,
) -> str | None:
    """An edge declaration, flat and top-level (edges take no block, no
    indent, per GRAMMAR.md). Only ``source``, ``target``, and ``label`` are
    ever emitted -- an edge shape declaring further optional args (e.g.
    C4 Rel's ``technology``) is valid DSL without them, same as
    :func:`_render_declaration` never emits every possible vertex kwarg."""
    meta = shape_meta(shape_id)
    if meta is None:
        return None
    library, function, variant = meta
    args = [source_node_id, target_node_id]
    label = edge_label_for(cell)
    if label is not None:
        args.append(f'"{escape_dsl_string(label)}"')
    variant_suffix = f", variant={variant}" if variant != 1 else ""
    visible = edge_visibility_for(cell)
    visible_suffix = f", visible={visible}" if visible is not None else ""
    return (
        f"{library}.{function}({', '.join(args)}"
        f"{variant_suffix}{visible_suffix})"
    )


@dataclass
class NewNode:
    """One new cell, plus its own new (not-yet-existing) children, recursively.

    Not frozen: this is a builder, assembled incrementally by
    :func:`_build_forest` (which appends each node's children as it discovers
    them), the same way :class:`~mdg_drawio.reverse.derive.CellResult` or
    ``mdg_drawio``'s own ``Node`` are mutated post-construction rather than
    replaced wholesale.
    """

    cell_id: str
    node_id: str
    shape_id: str
    children: list[NewNode] = field(default_factory=list)
    row_fields: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Insertion:
    """``top_level`` is explicit rather than inferred from
    ``anchor_line == len(existing.lines)``: an existing container's last
    child can legitimately land there too when it happens to be the file's
    final line, which is a splice (no blank-line separator), not an append.

    ``anchor_depth`` is the anchor container's own nesting depth (``-1`` for
    a top-level insertion) -- see :func:`render_merge` for why it matters
    when two anchors tie on ``anchor_line``.
    """

    anchor_line: int  # insert before this existing line index
    text: str  # the fully rendered, indented block (no trailing newline)
    colon_fix_line: int | None = None  # existing line needing ':' appended
    top_level: bool = False  # append at EOF with a blank-line separator
    anchor_depth: int = 0


@dataclass(frozen=True)
class MergePlan:
    """``new_node_count`` is every new element actually added, not the number
    of insertion operations: a brand-new container with new children inside
    it is ONE insertion (its whole subtree renders as one text block) but
    several new nodes -- reporting insertion count would understate what
    changed.

    ``renamed_ids`` (draw.io cell_id -> the fresh semantic node_id just
    minted for it) covers every newly-added VERTEX. ``mdg sync --write`` also
    derives edge renames from their endpoint pairs and applies all renames to
    the ``.drawio`` file itself (:func:`~mdg_drawio.reverse.derive.
    rewrite_cell_ids`) so a later plain regenerate's geometry overlay can
    still find the cell by id."""

    insertions: list[Insertion]
    skipped: list[str]
    new_edge_count: int
    new_node_count: int
    renamed_ids: dict[str, str]


def _build_forest(
    new_cells: list[CellResult],
    containments: dict[str, Containment],
    existing_ids: set[str],
    id_of_node_id: dict[str, str],
) -> dict[str | None, list[NewNode]]:
    """Group new cells by their nearest EXISTING ancestor (or ``None`` for
    top-level), nesting any new cells whose container is ALSO new underneath
    it. Returns ``{anchor: [roots...]}``. Precondition: every cell in
    ``new_cells`` is resolved (its ``chosen`` is not ``None``) -- callers
    (:func:`_build_insertions`) already filter unresolved cells out before
    reaching here.
    """
    new_by_cell_id = {c.cell_id: c for c in new_cells}
    node_of: dict[str, NewNode] = {}
    for c in new_cells:
        assert c.chosen is not None  # precondition, see docstring
        node_of[c.cell_id] = NewNode(
            c.cell_id, c.cell_id, c.chosen.shape_id, row_fields=c.row_fields
        )
    roots_by_anchor: dict[str | None, list[NewNode]] = {}

    for cell in new_cells:
        containment = containments.get(cell.cell_id)
        container_node_id = containment.container_node_id if containment else None
        container_cell_id = (
            id_of_node_id.get(container_node_id, container_node_id)
            if container_node_id is not None
            else None
        )
        if container_cell_id is not None and container_cell_id in new_by_cell_id:
            node_of[container_cell_id].children.append(node_of[cell.cell_id])
        else:
            # container_cell_id is the container's raw/page-prefixed cell id
            # (recovered via the id_of_node_id round-trip above), which is
            # what new_by_cell_id's keys use -- but existing.node_line (and
            # therefore existing_ids and the anchor this returns) is always
            # bare, page-unaware, since .mdg text has no notion of pages.
            # On a single-page document container_cell_id is already bare
            # (a no-op strip), so this only changes behaviour for multi-page:
            # without it, an existing multi-page container never matches
            # existing_ids, so every new cell misses its real anchor and
            # falls to top-level (anchor=None) -- appended at the physical
            # end of the file instead of nested where it belongs.
            bare_container_id = (
                strip_page_prefix(container_cell_id)
                if container_cell_id is not None
                else None
            )
            anchor = bare_container_id if bare_container_id in existing_ids else None
            roots_by_anchor.setdefault(anchor, []).append(node_of[cell.cell_id])

    return roots_by_anchor


def _render_subtree(
    node: NewNode, cells_by_id: dict[str, Cell], node_ids: dict[str, str], indent: str
) -> list[str]:
    line = _render_declaration(
        cells_by_id[node.cell_id],
        node.shape_id,
        node_ids[node.cell_id],
        indent,
        opens_block=bool(node.children),
        row_fields=node.row_fields,
    )
    if line is None:
        return []
    out = [line]
    for child in node.children:
        out.extend(_render_subtree(child, cells_by_id, node_ids, indent + INDENT_STEP))
    return out


@dataclass(frozen=True)
class NewEdge:
    """One new edge cell, resolved to a shape and both endpoints' node ids."""

    cell_id: str
    shape_id: str
    source_node_id: str
    target_node_id: str


def _is_edge_shape(shape_id: str) -> bool:
    entry = registry_entry(shape_id)
    return entry is not None and entry.get("kind") == "edge"


def resolve_endpoint(
    raw_id: str | None, node_ids: dict[str, str], existing_ids: set[str]
) -> str | None:
    """The semantic node_id for an edge endpoint's raw draw.io cell id, or
    ``None`` if it names a cell this run neither resolved nor found already
    declared -- a dangling/unresolvable endpoint, so the edge can't be
    emitted (its declaration would reference an id that doesn't exist).

    ``existing_ids`` is checked FIRST: :func:`~mdg_drawio.reverse.naming.
    assign_semantic_ids` mints a semantic id for every resolved cell
    regardless of whether it's already represented (see its own docstring),
    so an already-represented endpoint would otherwise resolve to a
    newly-minted id instead of the established one its cell_id already is
    (the identity convention this whole module relies on, see the module
    docstring).
    """
    if raw_id is None:
        return None
    if raw_id in existing_ids:
        return raw_id
    if raw_id in node_ids:
        return node_ids[raw_id]
    return None


def _classify_new_cells(
    result: DocumentResult,
    existing_ids: set[str],
    raw_cells: dict[str, RawCell],
    node_ids: dict[str, str],
) -> tuple[list[CellResult], list[NewEdge], list[str]]:
    """Split ``result.cells`` into (genuinely new vertex cells, genuinely new
    resolved edges, human-readable skip reasons for anything unresolved)."""
    new_cells: list[CellResult] = []
    new_edges: list[NewEdge] = []
    skipped: list[str] = []
    for cell in result.cells:
        if (
            strip_page_prefix(cell.cell_id) in existing_ids
            or cell.resolved_by == RESOLVED_ROW_PART
        ):
            continue
        raw = raw_cells.get(cell.cell_id)
        if raw is not None and raw.is_edge:
            if cell.chosen is None:
                skipped.append(
                    f"{cell.cell_id}: could not derive an edge shape "
                    f"({cell.resolved_by})"
                )
                continue
            if not _is_edge_shape(cell.chosen.shape_id):
                skipped.append(
                    f"{cell.cell_id}: resolved edge to non-edge shape "
                    f"{cell.chosen.shape_id!r}"
                )
                continue
            source_node_id = resolve_endpoint(raw.source_id, node_ids, existing_ids)
            target_node_id = resolve_endpoint(raw.target_id, node_ids, existing_ids)
            if source_node_id is None or target_node_id is None:
                skipped.append(
                    f"{cell.cell_id}: endpoint not resolved to a known node "
                    f"(source={raw.source_id!r}, target={raw.target_id!r})"
                )
                continue
            new_edges.append(
                NewEdge(
                    cell.cell_id, cell.chosen.shape_id, source_node_id, target_node_id
                )
            )
            continue
        if cell.chosen is None:
            skipped.append(
                f"{cell.cell_id}: could not derive a shape ({cell.resolved_by})"
            )
            continue
        new_cells.append(cell)
    return new_cells, new_edges, skipped


def _build_insertions(
    existing: ExistingIndex,
    new_cells: list[CellResult],
    cells_by_id: dict[str, Cell],
    node_ids: dict[str, str],
    containments: dict[str, Containment],
    existing_ids: set[str],
    id_of_node_id: dict[str, str],
) -> list[Insertion]:
    """One :class:`Insertion` per anchor (existing container or top-level)
    that actually has new content to add."""
    roots_by_anchor = _build_forest(
        new_cells, containments, existing_ids, id_of_node_id
    )

    insertions: list[Insertion] = []
    for anchor, roots in roots_by_anchor.items():
        if anchor is None:
            text = "\n".join(
                line
                for root in roots
                for line in _render_subtree(root, cells_by_id, node_ids, "")
            )
            if text:
                insertions.append(
                    Insertion(
                        len(existing.lines), text, top_level=True, anchor_depth=-1
                    )
                )
            continue
        line_index, indent = _child_insertion(existing, anchor)
        text = "\n".join(
            line
            for root in roots
            for line in _render_subtree(root, cells_by_id, node_ids, indent)
        )
        if not text:
            continue
        colon_fix = (
            existing.node_line[anchor] if needs_colon(existing, anchor) else None
        )
        anchor_containment = containments.get(anchor)
        anchor_depth = anchor_containment.depth if anchor_containment else 0
        insertions.append(
            Insertion(line_index, text, colon_fix, anchor_depth=anchor_depth)
        )
    return insertions


def _build_edge_insertion(
    existing: ExistingIndex, new_edges: list[NewEdge], cells_by_id: dict[str, Cell]
) -> tuple[Insertion | None, int]:
    """One top-level :class:`Insertion` rendering every new edge (``None`` if
    there's nothing to add), plus how many were actually emitted.

    An edge whose exact rendered line already appears verbatim in the
    existing file is skipped -- see the module docstring for what this dedup
    does and does not catch.
    """
    lines: list[str] = []
    # Compare against existing lines with former function names resolved, so
    # an edge still written under a shape's old name counts as present.
    present = {canonical_call_line(line) for line in existing.clean_lines}
    for edge in new_edges:
        line = render_edge_declaration(
            cells_by_id[edge.cell_id],
            edge.shape_id,
            edge.source_node_id,
            edge.target_node_id,
        )
        if line is None or canonical_call_line(line) in present:
            continue
        lines.append(line)
    if not lines:
        return None, 0
    insertion = Insertion(
        len(existing.lines), "\n".join(lines), top_level=True, anchor_depth=-1
    )
    return insertion, len(lines)


def plan_merge(
    existing: ExistingIndex,
    cells: list[Cell],
    result: DocumentResult,
    node_ids: dict[str, str],
    containments: dict[str, Containment],
    raw_cells: dict[str, RawCell],
) -> MergePlan:
    """Compute what to insert, and where, to add every new cell to
    ``existing`` -- does not touch the text itself (see :func:`render_merge`).
    """
    existing_ids = existing.node_ids()
    cells_by_id = {c.cell_id: c for c in cells}
    id_of_node_id = {v: k for k, v in node_ids.items()}

    new_cells, new_edges, skipped = _classify_new_cells(
        result, existing_ids, raw_cells, node_ids
    )
    insertions = _build_insertions(
        existing,
        new_cells,
        cells_by_id,
        node_ids,
        containments,
        existing_ids,
        id_of_node_id,
    )
    edge_insertion, new_edge_count = _build_edge_insertion(
        existing, new_edges, cells_by_id
    )
    if edge_insertion is not None:
        insertions.append(edge_insertion)
    renamed_ids = {c.cell_id: node_ids[c.cell_id] for c in new_cells}
    return MergePlan(
        insertions, skipped, new_edge_count, len(new_cells), renamed_ids
    )


def render_merge(existing: ExistingIndex, plan: MergePlan) -> str:
    """The full merged text -- applies every insertion, highest line index
    first, so earlier (lower-index) insertion points stay valid.

    Two DIFFERENT anchors can legitimately compute the same insertion line
    (e.g. an existing container's last child happens to be another existing,
    currently-childless container -- both "append at the end" to the same
    spot). Splicing ties in an arbitrary order can scramble nesting: whichever
    is spliced LAST at a given index ends up appearing FIRST in the output
    (each `lines[i:i] = [...]` pushes the previous insertion at that index
    down), so among same-line ties, the SHALLOWER anchor must be spliced
    first -- letting the deeper one's block land immediately after its own
    declaration, before the shallower anchor's own appended content.
    """
    lines = list(existing.lines)
    for insertion in plan.insertions:
        if insertion.colon_fix_line is not None:
            lines[insertion.colon_fix_line] = add_colon(
                lines[insertion.colon_fix_line]
            )
    ordered = sorted(
        plan.insertions, key=lambda i: (-i.anchor_line, i.anchor_depth)
    )
    for insertion in ordered:
        if insertion.top_level:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(insertion.text)
        else:
            lines[insertion.anchor_line : insertion.anchor_line] = [insertion.text]
    return "\n".join(lines) + "\n"


def validate(text: str) -> str | None:
    """``None`` if ``text`` parses cleanly; the error message otherwise."""
    try:
        parse_mdg(text)
    # Deliberately broad: the point is to REPORT any parse failure so the
    # caller can leave the file untouched, never to crash the merge.
    except Exception as exc:
        return str(exc)
    return None
