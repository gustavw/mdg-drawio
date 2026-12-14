"""Shared DSL engine primitives — notation-agnostic.

These are the building blocks every notation parser reuses: call matching,
argument parsing, page splitting, frontmatter stripping, and the indent-based
container-stack block parser.

Improvements over the DrawIoGen reference:
- All public functions have full type annotations.
- Error messages always include line numbers.
- No mutable module-level global state.
- Parser functions are pure: input → output, no side effects.
"""


from __future__ import annotations

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from mdg_drawio.contracts import (
    Diagram,
    Document,
    Edge,
    MultiPageDocument,
    Node,
)

from ._registry_calls import (
    ContainerFrame,
    build_passthrough_edge,
    build_passthrough_node,
    declared_args,
    ensure_endpoint_free_edge_ids_are_unique,
    normalize_registry_args,
    passthrough_variant,
    raise_if_duplicate_relationship,
    validate_keyword_args,
)
from ._syntax import (
    DslError,
    extract_arg_string,
    parse_call_arguments,
    strip_inline_comment,
)

# The DSL engine holds no registry cache of its own: it reads through
# ``registry`` (the single pre-load cache) via ``shapes_by_function``.

# draw.io's own structural/annotation palette pages (as opposed to a real
# notation library like erd/uml25/c4/bpmn2/archimate3): a wildcard
# ``contains: {allowed: ['*']}`` container in one of these namespaces is a
# freeform visual grouping with no metamodel semantics, so it may legitimately
# hold shapes from any other library. Only "general" is registered today
# (see general_registry.yaml); the rest are listed so they inherit the same
# exception the moment they are registered.
_STRUCTURAL_NAMESPACES: frozenset[str] = frozenset(
    {"general", "misc", "advanced", "basic", "arrows", "flowchart"}
)

# ---------------------------------------------------------------------------
# Regexes
# ---------------------------------------------------------------------------

CALL_RE: re.Pattern[str] = re.compile(
    r"^(?P<indent>[ \t]*)(?:(?P<call>[A-Za-z_][A-Za-z0-9_]*)\.)?"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\((?P<args>.*)\)\s*(?P<colon>:?)\s*$"
)

# Lines the block parser skips silently. ``use ``/``trace `` are model-only
# statements consumed by the traceability meta-model (scripts/check_traceability.py),
# never rendered as draw.io nodes or edges.
_SKIP_PREFIXES = (
    "title:", "mode:", "notation:", "use ", "trace ", "layout:", "direction:",
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# String helpers
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Frontmatter
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Block (text) variables
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Page splitting
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Multi-page document construction
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Block parser (indent-based container-stack)
# ---------------------------------------------------------------------------

class NodeBuilder(Protocol):
    """Protocol for constructing a node from a DSL call."""

    def __call__(
        self, function: str, args: list[ast.AST | ast.keyword], line_number: int
    ) -> Node: ...


class EdgeBuilder(Protocol):
    """Protocol for constructing an edge from a DSL call."""

    def __call__(
        self, function: str, args: list[ast.AST | ast.keyword], line_number: int
    ) -> Edge: ...


class IsEdge(Protocol):
    """Protocol for testing whether a DSL call represents an edge."""

    def __call__(self, function: str, args: list[ast.AST | ast.keyword]) -> bool: ...


@dataclass(frozen=True)
class _ParsedBlockCall:
    """Parsed state for one block-syntax call line."""

    namespace: str
    name: str
    args_source: str
    indent: int
    opens_block: bool


def _process_registry_root(
    call: _ParsedBlockCall,
    line_number: int,
    container_stack: list[ContainerFrame],
    state: dict[str, str],
) -> bool:
    """Consume a non-rendering registry root and apply its title as a fallback."""
    if call.name != _registry_root(call.namespace):
        return False
    root_args = parse_call_arguments(call.args_source, line_number)
    _pop_container_stack(container_stack, call.indent)
    positional = [arg for arg in root_args if not isinstance(arg, ast.keyword)]
    if positional and not state["diagram_name"]:
        title = extract_arg_string(positional[0])
        if title:
            state["diagram_name"] = title
    return True


def _should_skip_block_line(line: str, stripped: str) -> bool:
    """Return True when a block parser line carries no DSL call."""
    return (
        not line
        or stripped.startswith("#")
        or stripped.startswith("---")
        or any(stripped.startswith(prefix) for prefix in _SKIP_PREFIXES)
    )


def _parse_block_call_line(
    raw_line: str,
    *,
    namespace: str,
    line_number: int,
) -> _ParsedBlockCall | None:
    """Parse one source line into call metadata, or None when skipped."""
    line = strip_inline_comment(raw_line.rstrip())
    stripped = line.lstrip()
    if _should_skip_block_line(line, stripped):
        return None

    match = CALL_RE.match(line)
    if match is None:
        raise DslError(
            f"invalid {namespace} DSL syntax: {line!r}", line_number
        )

    call_namespace = match.group("call") or namespace
    return _ParsedBlockCall(
        namespace=call_namespace,
        name=canonical_function(call_namespace, match.group("name")),
        args_source=match.group("args"),
        indent=len(line) - len(stripped),
        opens_block=bool(match.group("colon")),
    )


def canonical_function(ns: str, name: str) -> str:
    """The canonical function name for *name*, resolving a registry alias.

    A name that is not a declared alias (including every non-library
    namespace) is returned unchanged.
    """
    from .registry import function_aliases

    try:
        return function_aliases(ns).get(name, name)
    except (KeyError, FileNotFoundError):
        return name


def _pop_container_stack(
    container_stack: list[ContainerFrame],
    indent: int,
) -> None:
    """Pop containers no longer in scope for the current indent level."""
    while container_stack and indent <= container_stack[-1].indent:
        container_stack.pop()


def parse_block_source(
    source: str,
    *,
    namespace: str,
    diagram_name_default: str,
    is_edge: IsEdge,
    build_node: NodeBuilder,
    build_edge: EdgeBuilder,
    blocks: dict[str, str] | None = None,
) -> tuple[list[Node], list[Edge], str]:
    """Parse a block-syntax DSL source into nodes, edges, and a diagram name.

    Handles the container stack (indent-based ``parent_id`` assignment) and
    ``opens_block`` detection (trailing colon). Notation-specific logic lives
    in the callbacks.

    *blocks* is the table of declared ``block`` variables (see
    ``extract_block_variables``), consulted for foreign-namespace passthrough
    calls only -- *build_node*/*build_edge* are responsible for consulting it
    themselves for own-namespace calls (typically by closing over it).

    Returns ``(nodes, edges, diagram_name)``.
    """
    nodes: list[Node] = []
    edges: list[Edge] = []
    # Boxed so the per-call helper can update it in place.
    state: dict[str, str] = {"diagram_name": diagram_name_default}
    container_stack: list[ContainerFrame] = []

    for line_number, raw_line in enumerate(source.splitlines(), start=1):
        call = _parse_block_call_line(
            raw_line, namespace=namespace, line_number=line_number
        )
        if call is None:
            continue

        # Builders and node/edge model validation raise plain ValueError/
        # TypeError with no line context; funnel them through DslError so the
        # documented "errors always include line numbers" contract holds.
        try:
            _process_block_call(
                call,
                line_number=line_number,
                namespace=namespace,
                is_edge=is_edge,
                build_node=build_node,
                build_edge=build_edge,
                nodes=nodes,
                edges=edges,
                container_stack=container_stack,
                state=state,
                blocks=blocks,
            )
        except (ValueError, TypeError) as exc:
            raise DslError(str(exc), line_number) from exc

    ensure_endpoint_free_edge_ids_are_unique(nodes, edges)
    return nodes, edges, state["diagram_name"]


def _process_block_call(
    call: _ParsedBlockCall,
    *,
    line_number: int,
    namespace: str,
    is_edge: IsEdge,
    build_node: NodeBuilder,
    build_edge: EdgeBuilder,
    nodes: list[Node],
    edges: list[Edge],
    container_stack: list[ContainerFrame],
    state: dict[str, str],
    blocks: dict[str, str] | None = None,
) -> None:
    """Process one parsed block call, mutating nodes/edges/container_stack.

    ``state["diagram_name"]`` is updated in place when a registry root call
    supplies a title. Kept separate so ``parse_block_source`` can wrap each
    call uniformly.

    *blocks* (declared ``block`` variables) is only consulted for the
    foreign-namespace (passthrough) path below -- an own-namespace call goes
    through the injected ``build_node``/``build_edge`` callback instead,
    which the caller is responsible for having already bound to *blocks*
    itself (see ``parse_block_source``).
    """
    if _process_registry_root(call, line_number, container_stack, state):
        return

    if call.namespace != namespace:
        # Foreign namespace — look up the registry to determine if this
        # is an edge or a node, then build appropriately.
        foreign_args = parse_call_arguments(call.args_source, line_number)
        _pop_container_stack(container_stack, call.indent)
        foreign_variant = passthrough_variant(foreign_args, line_number)

        registry_entry = _registry_entry(
            call.namespace, call.name, foreign_variant, line_number
        )
        declared_specs = declared_args(call.namespace, call.name, registry_entry)
        validate_keyword_args(
            call.namespace,
            call.name,
            foreign_args,
            declared_specs,
            line_number,
            edge_controls=bool(
                registry_entry and registry_entry.get("kind") == "edge"
            ),
        )
        _validate_nested_call(
            container_stack,
            call.namespace,
            call.name,
            registry_entry,
            line_number,
        )
        if registry_entry and registry_entry.get("kind") == "edge":
            # An unregistered function is never treated as an edge (the
            # `else` branch below always builds it as a node instead), so a
            # matched edge entry always has real declared_specs.
            assert declared_specs is not None
            build_passthrough_edge(
                call.namespace,
                call.name,
                foreign_args,
                foreign_variant,
                line_number,
                edges,
                declared_specs,
                blocks,
            )
            raise_if_duplicate_relationship(edges, line_number)
        else:
            node = build_passthrough_node(
                call.namespace,
                call.name,
                foreign_args,
                foreign_variant,
                line_number,
                nodes,
                container_stack,
                declared_specs,
                blocks,
            )
            if call.opens_block:
                container_stack.append(
                    _open_container_frame(
                        node, registry_entry, call.namespace, call.name,
                        call.indent, line_number,
                    )
                )
        return

    args = parse_call_arguments(call.args_source, line_number)
    _pop_container_stack(container_stack, call.indent)
    variant = passthrough_variant(args, line_number)
    registry_entry = _registry_entry(
        call.namespace, call.name, variant, line_number
    )
    declared_specs = declared_args(
        call.namespace, call.name, registry_entry
    )
    validate_keyword_args(
        call.namespace,
        call.name,
        args,
        declared_specs,
        line_number,
        edge_controls=bool(
            registry_entry and registry_entry.get("kind") == "edge"
        ),
    )
    if declared_specs is not None:
        args = normalize_registry_args(
            call.namespace, call.name, args, declared_specs, line_number
        )
    _validate_nested_call(
        container_stack,
        call.namespace,
        call.name,
        registry_entry,
        line_number,
    )

    if is_edge(call.name, args):
        edge = build_edge(call.name, args, line_number)
        edge.line = line_number
        edges.append(edge)
        raise_if_duplicate_relationship(edges, line_number)
        return

    node = build_node(call.name, args, line_number)
    if container_stack:
        node.parent_id = container_stack[-1].node_id
    nodes.append(node)

    if call.opens_block:
        container_stack.append(
            _open_container_frame(
                node,
                registry_entry,
                call.namespace,
                call.name,
                call.indent,
                line_number,
            )
        )

def _registry_entry(
    ns: str, function: str, variant: int, line_number: int
) -> dict[str, object] | None:
    """Resolve exactly ``(ns, function, variant)`` for passthrough dispatch.

    Unknown functions retain the parser's existing generic-node behavior.
    For a registered family, an undeclared variant is always an actionable,
    line-numbered error: otherwise generation silently falls back to another
    variant's style, even when node/edge classification happens to agree.
    """
    from .registry import shapes_by_function

    try:
        by_func = shapes_by_function(ns)
    except (KeyError, FileNotFoundError):
        return None
    entries = by_func.get(function, [])
    for entry in entries:
        if int(entry.get("variant", 1)) == variant:
            return entry
    if not entries:
        return None
    valid_variants = ", ".join(
        str(entry.get("variant", 1)) for entry in entries
    )
    raise DslError(
        f"{ns}.{function}(): unsupported variant {variant}; expected one of "
        f"{valid_variants}",
        line_number,
    )


def _classify_container_kind(
    entry: dict[str, object] | None,
) -> tuple[str, frozenset[str] | None]:
    """Decide what kind of block a shape's registry entry may open.

    Returns ``(kind_label, allowed)``. ``kind_label`` is one of:

    - ``"row"``: children are compartment rows (``rows.allowed`` is
      non-empty). ``allowed`` is that set.
    - ``"child"``: children are real contained nodes (a ``contains`` entry is
      present). ``allowed`` of ``None`` means unrestricted.
    - ``"none"``: the shape declares neither -- a block on it is invalid.

    An unresolved entry (unregistered function) is treated as unrestricted
    ``"child"``, preserving the parser's pre-Phase-2 lenient behavior for
    notations without full registry coverage. So is a ``kind: "diagram"``
    entry (a pre-composed, non-primitive reference fragment, e.g.
    ``uml25.Expansion`` -- ``buildable: false``, no ``rows``/``contains`` of
    its own): coverage sheets still demonstrate it with nested content, and
    it carries no registry contract to validate that content against.
    """
    if entry is None or entry.get("kind") == "diagram":
        return "child", None
    rows = entry.get("rows")
    rows_dict = rows if isinstance(rows, dict) else {}
    rows_allowed = frozenset(rows_dict.get("allowed") or [])
    if rows_allowed:
        return "row", rows_allowed
    contains = entry.get("contains")
    if isinstance(contains, dict):
        allowed = contains.get("allowed") or []
        return "child", None if allowed == ["*"] else frozenset(allowed)
    return "none", None


def _open_container_frame(
    node: Node,
    entry: dict[str, object] | None,
    ns: str,
    name: str,
    indent: int,
    line_number: int,
) -> ContainerFrame:
    """Build the container-stack frame opened by *node*'s trailing colon."""
    kind_label, allowed = _classify_container_kind(entry)
    if kind_label == "none":
        raise DslError(
            f"{ns}.{name}(): shape has neither rows nor containment; it "
            f"cannot open a block",
            line_number,
        )
    return ContainerFrame(
        indent=indent,
        node_id=node.id,
        namespace=ns,
        kind_label=kind_label,
        allowed=allowed,
    )


def _validate_child_allowed(
    parent_frame: ContainerFrame,
    ns: str,
    name: str,
    entry: dict[str, object] | None,
    line_number: int,
) -> None:
    """Reject a child function not permitted by the parent's rows/contains.allowed."""
    if entry is not None and entry.get("kind") == "edge":
        raise DslError(
            f"{ns}.{name}(): edges cannot be nested inside "
            f"{parent_frame.node_id!r}",
            line_number,
        )
    same_namespace = ns == parent_frame.namespace
    if same_namespace:
        if parent_frame.allowed is None or name in parent_frame.allowed:
            return
    elif (
        parent_frame.allowed is None
        and parent_frame.namespace in _STRUCTURAL_NAMESPACES
    ):
        # A wildcard container on a structural palette page (general, misc,
        # advanced, basic, arrows, flowchart) is a freeform grouping, not a
        # notation-specific compartment -- it may hold any library's shapes.
        return
    if parent_frame.allowed is None:
        expected = f"{parent_frame.namespace}.*"
    else:
        allowed = ", ".join(sorted(parent_frame.allowed)) or "(none)"
        expected = f"{parent_frame.namespace}.{{{allowed}}}"
    raise DslError(
        f"{ns}.{name}(): not a valid {parent_frame.kind_label} of "
        f"{parent_frame.node_id!r}; expected {expected}",
        line_number,
    )


def _validate_nested_call(
    container_stack: list[ContainerFrame],
    ns: str,
    name: str,
    entry: dict[str, object] | None,
    line_number: int,
) -> None:
    """Validate a call against its active parent, if it has one."""
    if container_stack:
        _validate_child_allowed(
            container_stack[-1], ns, name, entry, line_number
        )


def _registry_root(ns: str) -> str:
    """Return a notation's non-rendering document-root function, if known."""
    from .registry import load_registry

    try:
        registry = load_registry(ns)
    except (KeyError, FileNotFoundError):
        return ""
    grammar = registry.get("grammar", {})
    if not isinstance(grammar, dict):
        return ""
    root = grammar.get("root", "")
    return str(root) if root else ""


def _validate_cross_page_edges(pages: list[Document]) -> None:
    """Check every edge that joins its own page to another page.

    Each page is parsed on its own, so an edge may name a node declared on
    another page. The engine then links the two endpoints instead of drawing
    the edge, which needs the edge to be unambiguous: one endpoint is on the
    edge's own page, the other is declared on exactly one other page, and the
    same endpoint pair is not declared again on another page. An endpoint
    declared nowhere is left alone, as before pages could be joined: checking
    dangling endpoints is the caller's concern (e.g. the architecture model
    checker). Errors are reported at the edge's line.
    """
    pages_of: dict[str, set[int]] = {}
    for index, page in enumerate(pages):
        for node in page.nodes:
            pages_of.setdefault(node.id, set()).add(index)
    declared_at: dict[tuple[str, str], int] = {}
    for page in pages:
        on_page = {node.id for node in page.nodes}
        for edge in page.edges:
            ends = (edge.source_id, edge.target_id)
            if not all(ends) or any(end not in pages_of for end in ends):
                continue  # unconnected, or dangling: not a cross-page edge
            if not all(end in on_page for end in ends):
                _check_cross_page_edge(edge, on_page, pages_of, declared_at)


def _check_cross_page_edge(
    edge: Edge,
    on_page: set[str],
    pages_of: dict[str, set[int]],
    declared_at: dict[tuple[str, str], int],
) -> None:
    """One cross-page edge: anchored on its page, unambiguous, declared once."""
    ends = (edge.source_id, edge.target_id)
    where = f"{edge.type}({edge.source_id}, {edge.target_id})"
    if not any(end in on_page for end in ends):
        raise DslError(
            f"{where}: neither node is on this page; declare the edge on the "
            f"page of one of them",
            edge.line,
        )
    for end in ends:
        if end not in on_page:
            _require_one_other_page(edge, end, pages_of[end])
    # The shared section is copied onto every page with its line numbers, so
    # the same line seen again is that copy, not a repeat.
    first = declared_at.setdefault(ends, edge.line)
    if first != edge.line:
        raise DslError(
            f"{where}: the relationship is already declared at line {first}; "
            f"declare a cross-page edge on one page only",
            edge.line,
        )


def _require_one_other_page(edge: Edge, endpoint: str, found: set[int]) -> None:
    """Require *endpoint*, which is not on *edge*'s page, on exactly one page."""
    if len(found) > 1:
        raise DslError(
            f"{edge.type}({edge.source_id}, {edge.target_id}): {endpoint!r} is "
            f"declared on more than one other page, so the edge cannot tell "
            f"which one it joins",
            edge.line,
        )


def build_pages_document(
    pages: list[tuple[str, str]],
    build_page: Callable[[str, str, int], Document],
) -> Document | MultiPageDocument:
    """Build a single-page or multi-page document from parsed pages.

    Each page is built independently via *build_page(source, name, index)*;
    edges whose endpoints are declared on other pages are then checked
    against all of them (:func:`_validate_cross_page_edges`).
    """
    built = [
        build_page(page_source, page_name, index)
        for index, (page_name, page_source) in enumerate(pages)
    ]
    _validate_cross_page_edges(built)
    if len(built) > 1:
        return MultiPageDocument(pages=built)
    if built:
        return built[0]
    return Document(diagram=Diagram(name=""))
