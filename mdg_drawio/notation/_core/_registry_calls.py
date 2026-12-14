"""Turning one registry-declared call into a Node or an Edge.

Binds the call's arguments against the shape's declared args, validates the
keywords, and builds the node or edge with its variant, id and extras.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import cast

from mdg_drawio.contracts import (
    EDGE_VARIANT_KEY,
    Edge,
    Node,
    derived_edge_id,
)

from ._syntax import (
    DslError,
    extract_arg_id,
    extract_arg_string,
    is_none_literal,
    literal_value,
    parse_keyword_int,
)


@dataclass(frozen=True)
class ContainerFrame:
    """One open block on the container stack.

    Both a ``rows.allowed`` shape (UML class members, ERD table rows) and a
    ``contains`` shape (BPMN pools, C4 boundaries) nest their children as
    real ``Node``s with ``parent_id`` set to this frame's ``node_id`` -- the
    palette style backing a rows-shape is a genuine draw.io swimlane
    (``childLayout=stackLayout``/``tableLayout``), not a static compartment,
    so real contained nodes are the correct representation for both, and the
    container layout engine already positions them that way (see
    ``tests/test_pipeline.py::test_stacklayout_container_children_stack_tightly``).
    The only difference between the two is which function names are legal
    directly beneath this frame -- that's what ``allowed`` validates.

    ``allowed`` of ``None`` means unrestricted: either a genuine
    ``contains: {allowed: ['*']}`` entry, or an unregistered function kept
    lenient for backward compatibility. ``kind_label`` ("row"/"child") is
    only used to phrase a rejection's error message.
    """

    indent: int
    node_id: str
    namespace: str
    kind_label: str  # "row" | "child"
    allowed: frozenset[str] | None = None


def declared_args(
    ns: str, function: str, entry: dict[str, object] | None
) -> list[dict[str, object]] | None:
    """Declared arg specs for ``(ns, function)``: from the resolved shape
    entry if one was found, else from a matching row type in the library's
    registry (row types have no shape entry of their own). ``None`` when
    neither exists -- an unregistered function, kept lenient (Phase 1
    precedent: unknown functions retain generic-node behavior). A
    ``kind: "diagram"`` entry (a pre-composed reference fragment, e.g.
    ``uml25.Expansion`` -- ``buildable: false``, no ``args`` of its own) gets
    the same lenient treatment as Phase 2's containment validation: it
    carries no real argument contract to bind against.
    """
    if entry is not None and entry.get("kind") != "diagram":
        entry_args = entry.get("args")
        if isinstance(entry_args, list):
            return [a for a in entry_args if isinstance(a, dict)]
        return []
    from .registry import load_registry

    try:
        registry = load_registry(ns)
    except (KeyError, FileNotFoundError):
        return None
    for row_type in registry.get("row_types", []):
        if not isinstance(row_type, dict) or row_type.get("name") != function:
            continue
        row_args = row_type.get("args")
        if isinstance(row_args, list):
            return [a for a in row_args if isinstance(a, dict)]
        return []
    return None


def validate_keyword_args(
    ns: str,
    function: str,
    args: list[ast.AST | ast.keyword],
    declared_specs: list[dict[str, object]] | None,
    line_number: int,
    *,
    edge_controls: bool = False,
) -> None:
    """Reject undeclared keywords for registered shapes and row types."""
    if declared_specs is None:
        return
    declared = {"variant"} | {str(spec["name"]) for spec in declared_specs}
    if edge_controls:
        declared.update(("edge_id", "visible"))
    keywords = [kw for kw in args if isinstance(kw, ast.keyword)]
    unknown = sorted(kw.arg or "**kwargs" for kw in keywords if kw.arg not in declared)
    if unknown:
        raise DslError(
            f"{ns}.{function}(): unknown keyword argument(s): "
            f"{', '.join(unknown)}",
            line_number,
        )
    seen: set[str] = set()
    duplicates: list[str] = []
    for kw in keywords:
        if kw.arg is None:
            continue
        if kw.arg in seen:
            duplicates.append(kw.arg)
        seen.add(kw.arg)
    if duplicates:
        raise DslError(
            f"{ns}.{function}(): keyword argument supplied twice: "
            f"{', '.join(sorted(set(duplicates)))}",
            line_number,
        )


def _bind_registry_args(
    ns: str,
    function: str,
    args: list[ast.AST | ast.keyword],
    declared_specs: list[dict[str, object]],
    line_number: int,
) -> dict[str, ast.AST]:
    """Bind call arguments to declared registry arg names, Python-signature
    style: the registry entry is the signature, the call is bound against it.

    Positional call values fill ``passing: positional`` declared args
    left-to-right; keyword call values bind by name to any declared arg.
    Rejects excess positional arguments, an arg supplied both positionally
    and by keyword, and a missing required argument. ``variant=`` is handled
    separately (``Node.variant``) and is never a declared arg.
    """
    pos_args = [a for a in args if not isinstance(a, ast.keyword)]
    kw_args = [
        a
        for a in args
        if isinstance(a, ast.keyword)
        and a.arg not in (None, "edge_id", "variant", "visible")
    ]

    positional_specs = [s for s in declared_specs if s.get("passing") == "positional"]
    if len(pos_args) > len(positional_specs):
        raise DslError(
            f"{ns}.{function}(): too many positional arguments (expected at "
            f"most {len(positional_specs)})",
            line_number,
        )

    bound: dict[str, ast.AST] = {}
    positionally_bound: set[str] = set()
    for spec, value in zip(positional_specs, pos_args, strict=False):
        name = str(spec["name"])
        bound[name] = value
        positionally_bound.add(name)

    for kw in kw_args:
        keyword_name = kw.arg
        assert keyword_name is not None
        if keyword_name in bound:
            source = (
                "positionally"
                if keyword_name in positionally_bound
                else "by keyword"
            )
            raise DslError(
                f"{ns}.{function}(): {keyword_name}= supplied twice "
                f"(already given {source})",
                line_number,
            )
        bound[keyword_name] = kw.value

    for spec in declared_specs:
        name = str(spec["name"])
        if spec.get("required") and name not in bound:
            raise DslError(
                f"{ns}.{function}(): missing required argument {name!r}",
                line_number,
            )
    return bound


def normalize_registry_args(
    ns: str,
    function: str,
    args: list[ast.AST | ast.keyword],
    declared_specs: list[dict[str, object]],
    line_number: int,
) -> list[ast.AST | ast.keyword]:
    """Normalize a registry-bound call for a notation-native builder.

    Native builders predate registry signatures and consume structural values
    positionally. Bind first, then emit those values in declared order; an
    omitted optional slot before a later supplied value becomes an empty-string
    placeholder. Keyword-only values and the special ``variant=`` control stay
    as keywords. This gives native and passthrough calls the same public calling
    convention without coupling notation-specific builders to registry data.
    """
    bound = _bind_registry_args(ns, function, args, declared_specs, line_number)
    positional_specs = [
        spec for spec in declared_specs if spec.get("passing") == "positional"
    ]
    last_bound = max(
        (
            index
            for index, spec in enumerate(positional_specs)
            if str(spec["name"]) in bound
        ),
        default=-1,
    )
    normalized: list[ast.AST | ast.keyword] = [
        bound.get(str(spec["name"]), ast.Constant(value=""))
        for spec in positional_specs[: last_bound + 1]
    ]
    normalized.extend(
        ast.keyword(
            arg=str(spec["name"]),
            value=cast(ast.expr, bound[str(spec["name"])]),
        )
        for spec in declared_specs
        if spec.get("passing") == "keyword_only"
        and str(spec["name"]) in bound
    )
    normalized.extend(
        kw
        for kw in args
        if isinstance(kw, ast.keyword)
        and kw.arg in ("edge_id", "variant", "visible")
    )
    return normalized


def passthrough_variant(
    args: list[ast.AST | ast.keyword], line_number: int
) -> int:
    """Read and validate the common ``variant=N`` passthrough keyword."""
    values: dict[str, str | int | float] = {}
    seen = False
    for arg in args:
        if not isinstance(arg, ast.keyword) or arg.arg != "variant":
            continue
        if seen:
            raise DslError(
                "keyword argument supplied twice: variant", line_number
            )
        seen = True
        value = literal_value(arg.value, "variant")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise DslError(
                f"variant= must be an integer, got {value!r}", line_number
            )
        values["variant"] = value
    return parse_keyword_int(values, "variant", 1, line_number)


def _passthrough_keyword_extra(
    args: list[ast.AST | ast.keyword],
    blocks: dict[str, str] | None = None,
) -> dict[str, object]:
    """Preserve declared row/shape keywords (``key=``, ``dashed=``, ...) onto
    the node for later consumption (e.g. compound row rendering).

    Keyword names are already validated by ``validate_keyword_args`` before
    a node is built, so every keyword seen here is known-legal; ``variant``
    is handled separately (``Node.variant``), not duplicated here.
    """
    extra: dict[str, object] = {}
    for arg in args:
        if not isinstance(arg, ast.keyword) or arg.arg is None:
            continue
        arg_name = arg.arg
        if arg_name == "variant":
            continue
        extra[arg_name] = literal_value(arg.value, arg_name, blocks)
    return extra


def build_passthrough_node(
    ns: str,
    name: str,
    args: list[ast.AST | ast.keyword],
    variant: int,
    line_number: int,
    nodes: list[Node],
    container_stack: list[ContainerFrame],
    declared_specs: list[dict[str, object]] | None,
    blocks: dict[str, str] | None = None,
) -> Node:
    """Build a passthrough Node.

    When *declared_specs* is available, arguments are bound against it (see
    ``_bind_registry_args``) using the registry entry as the call's
    signature: ``node_id`` and ``label``/``text`` (whichever the entry
    declares) are structural, every other declared value lands in
    ``Node.extra``. An unregistered function (``declared_specs`` is
    ``None``) keeps the lenient legacy behavior -- no arg-count or
    keyword-binding validation, just the first two positional arguments.

    *blocks* (declared ``block NAME = \"\"\"...\"\"\"`` variables, see
    ``extract_block_variables``) resolves a bare identifier used where a
    string value is expected -- ``label``/``text`` and every other
    non-id declared value -- to that block's text. ``node_id`` extraction
    (:func:`extract_arg_id`) never sees *blocks*.
    """
    if declared_specs is not None:
        bound = _bind_registry_args(ns, name, args, declared_specs, line_number)
        node_id_value = bound.get("node_id")
        node_id = (
            extract_arg_id(node_id_value) if node_id_value is not None else ""
        )
        if not node_id:
            raise DslError(
                f"{ns}.{name}(): first argument must be a node id (string or "
                f"identifier)",
                line_number,
            )
        label_value = bound.get("label", bound.get("text"))
        label = (
            extract_arg_string(label_value, blocks)
            if label_value is not None
            else ""
        )
        extra = {
            str(spec["name"]): literal_value(
                bound[str(spec["name"])], str(spec["name"]), blocks
            )
            for spec in declared_specs
            if str(spec["name"]) not in ("node_id", "label", "text")
            and str(spec["name"]) in bound
        }
    else:
        pos_args = [a for a in args if not isinstance(a, ast.keyword)]
        if not pos_args:
            raise DslError(
                f"{ns}.{name}(): requires at least a node id argument",
                line_number,
            )
        node_id = extract_arg_id(pos_args[0])
        if not node_id:
            raise DslError(
                f"{ns}.{name}(): first argument must be a node id (string or "
                f"identifier)",
                line_number,
            )
        label = (
            extract_arg_string(pos_args[1], blocks) if len(pos_args) >= 2 else ""
        )
        extra = _passthrough_keyword_extra(args, blocks)

    node = Node(
        id=node_id,
        type=f"{ns}.{name}",
        label=label,
        variant=variant,
        element_name=name,
        line=line_number,
        extra=extra,
    )
    if container_stack:
        node.parent_id = container_stack[-1].node_id
    nodes.append(node)
    return node


def build_passthrough_edge(
    ns: str,
    name: str,
    args: list[ast.AST | ast.keyword],
    variant: int,
    line_number: int,
    edges: list[Edge],
    declared_specs: list[dict[str, object]],
    blocks: dict[str, str] | None = None,
) -> None:
    """Build a passthrough Edge for a foreign-namespace edge call.

    Always registry-driven: this is only called once a matched registry
    entry classified the function as an edge (see ``_process_block_call``),
    so *declared_specs* is always a real signature -- unlike
    ``build_passthrough_node``, there is no unregistered-function fallback
    here, since an unregistered function is never treated as an edge.

    *blocks* resolves a declared ``block`` variable used as ``label`` or any
    other non-id value arg -- see ``build_passthrough_node``.
    """
    bound = _bind_registry_args(ns, name, args, declared_specs, line_number)
    source_value = bound.get("source")
    target_value = bound.get("target")
    label_value = bound.get("label")
    source_id = extract_arg_id(source_value) if source_value is not None else ""
    target_id = extract_arg_id(target_value) if target_value is not None else ""
    label = (
        extract_arg_string(label_value, blocks) if label_value is not None else ""
    )
    source_is_none = source_value is not None and is_none_literal(source_value)
    target_is_none = target_value is not None and is_none_literal(target_value)
    unconnected = source_is_none and target_is_none
    if not unconnected and (not source_id or not target_id):
        raise DslError(
            f"{ns}.{name}(): edge requires source and target ids",
            line_number,
        )
    extra: dict[str, object] = {EDGE_VARIANT_KEY: variant}
    for spec in declared_specs:
        spec_name = str(spec["name"])
        if spec_name in ("source", "target", "label") or spec_name not in bound:
            continue
        extra[spec_name] = literal_value(bound[spec_name], spec_name, blocks)
    _edge_id(args, line_number)
    visible = _edge_visibility(args, line_number)
    edge = Edge(
        id=(
            f"palette-edge-{len(edges) + 1}"
            if unconnected
            else derived_edge_id(source_id, target_id)
        ),
        type=f"{ns}.{name}",
        source_id=source_id,
        target_id=target_id,
        label=label,
        visible=visible,
        extra=extra,
        line=line_number,
    )
    edges.append(edge)


def _edge_id(
    args: list[ast.AST | ast.keyword], line_number: int
) -> str | None:
    """Validate the deprecated ``edge_id=`` keyword during migration."""
    for arg in args:
        if not isinstance(arg, ast.keyword) or arg.arg != "edge_id":
            continue
        value = literal_value(arg.value, "edge_id")
        if not isinstance(value, str) or not value:
            raise DslError("edge_id= must be a non-empty string", line_number)
        return value
    return None


def raise_if_duplicate_relationship(edges: list[Edge], line_number: int) -> None:
    """Enforce one directed relationship for each endpoint pair."""
    edge = edges[-1]
    if not edge.source_id or not edge.target_id:
        return
    if any(
        candidate.source_id == edge.source_id
        and candidate.target_id == edge.target_id
        for candidate in edges[:-1]
    ):
        raise DslError(
            f"duplicate relationship {edge.source_id} -> {edge.target_id}; "
            "only one directed relationship may exist between the same nodes",
            line_number,
        )


def _edge_visibility(
    args: list[ast.AST | ast.keyword], line_number: int
) -> bool | None:
    """Parse the common edge-only ``visible=`` control keyword."""
    for arg in args:
        if not isinstance(arg, ast.keyword) or arg.arg != "visible":
            continue
        value = literal_value(arg.value, "visible")
        if not isinstance(value, bool):
            raise DslError("visible= must be True or False", line_number)
        return value
    return None


def ensure_endpoint_free_edge_ids_are_unique(
    nodes: list[Node], edges: list[Edge]
) -> None:
    """Avoid collisions between generated palette-edge IDs and authored IDs."""
    endpoint_free = [
        edge for edge in edges if not edge.source_id and not edge.target_id
    ]
    used_ids = {node.id for node in nodes}
    used_ids.update(
        edge.id
        for edge in edges
        if (edge.source_id or edge.target_id) and edge.id
    )

    for edge in endpoint_free:
        base_id = edge.id or "palette-edge"
        candidate = base_id
        suffix = 2
        while candidate in used_ids:
            candidate = f"{base_id}-{suffix}"
            suffix += 1
        edge.id = candidate
        used_ids.add(candidate)
