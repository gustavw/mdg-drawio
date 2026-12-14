"""BPMN 2.0 connection and containment rules, checked on a parsed document.

Each bpmn2 node and edge is resolved to its registry ``metamodel`` (element,
``is_a`` chain, ``classification``); the rules below are then stated in spec
terms -- FlowNode, InteractionNode, BoundaryEvent -- rather than per DSL
function, so a new registry shape is covered as soon as its metamodel is.

Sources: BPMN 2.0.2 (formal/13-12-09) section 7.5 (sequence flow and message
flow connection rules), 10.4 (event positions and triggers), 10.5 (gateways)
and 9.3 (pools and lanes).

Findings are advisory. The caller decides whether they are warnings or
errors; nodes and edges from other libraries are never judged.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

from mdg_drawio.contracts import (
    EDGE_VARIANT_KEY,
    PALETTE_MODE,
    Document,
    Edge,
    MultiPageDocument,
    Node,
)

from .._core.registry import shapes_by_function

LIBRARY = "bpmn2"

# Event triggers that can send or receive a message flow.
_MESSAGE_TRIGGERS = frozenset({"message", "multiple", "parallelMultiple"})
# Start-event triggers that exist only on an event sub-process's start event.
_EVENT_SUBPROCESS_ONLY_TRIGGERS = frozenset({"error", "escalation", "compensation"})
# Gateways a default sequence flow may leave (besides any activity).
_DEFAULT_FLOW_GATEWAYS = frozenset(
    {"ExclusiveGateway", "InclusiveGateway", "ComplexGateway"}
)
# Containers that open a new sequence-flow scope (a flow may not cross them).
_SCOPE_ELEMENTS = frozenset(
    {"SubProcess", "Transaction", "AdHocSubProcess", "CallActivity", "Participant"}
)


@dataclass(frozen=True)
class RuleFinding:
    """One rule a document breaks: where, what, and how to fix it."""

    line: int  # 0 when the subject was not parsed from a .mdg line
    subject: str  # the node or edge id the finding is about
    message: str

    def __str__(self) -> str:
        where = f"line {self.line}: " if self.line else ""
        return f"{where}{self.message}"


@dataclass(frozen=True)
class _Meta:
    """The metamodel facts a rule needs about one shape."""

    function: str
    element: str
    is_a: frozenset[str]
    cls: dict[str, str] = field(default_factory=dict)

    def isa(self, *names: str) -> bool:
        return any(name in self.is_a for name in names)

    @property
    def position(self) -> str:
        return self.cls.get("event_position", "")

    @property
    def trigger(self) -> str:
        return self.cls.get("trigger", "")


def _meta_for(element_type: str, variant: int) -> _Meta | None:
    """Metamodel of a ``bpmn2.<Function>`` type, or None for anything else."""
    library, _, function = element_type.partition(".")
    if library != LIBRARY:
        return None
    entries = shapes_by_function(LIBRARY).get(function, [])
    entry = next(
        (e for e in entries if int(e.get("variant", 1)) == variant),
        entries[0] if entries else None,
    )
    if entry is None or not isinstance(entry.get("metamodel"), dict):
        return None
    mm = entry["metamodel"]
    return _Meta(
        function=function,
        element=str(mm.get("element", "")),
        is_a=frozenset(str(x) for x in mm.get("is_a") or [mm.get("element", "")]),
        cls={str(k): str(v) for k, v in (mm.get("classification") or {}).items()
             if v is not None},
    )


def _edge_variant(edge: Edge) -> int:
    value = edge.extra.get(EDGE_VARIANT_KEY, 1)
    return value if isinstance(value, int) and not isinstance(value, bool) else 1


class _Model:
    """Node index, parent chains and metamodel lookups for one document."""

    def __init__(self, nodes: Iterable[Node]) -> None:
        self.nodes: dict[str, Node] = {}
        self.parent: dict[str, str] = {}
        for node in nodes:
            self.nodes.setdefault(node.id, node)
            if node.parent_id:
                self.parent[node.id] = node.parent_id
            for child in node.contains:
                self.parent.setdefault(child, node.id)
        self._meta: dict[str, _Meta | None] = {}

    def meta(self, node_id: str) -> _Meta | None:
        if node_id not in self._meta:
            node = self.nodes.get(node_id)
            self._meta[node_id] = (
                _meta_for(node.type, node.variant) if node is not None else None
            )
        return self._meta[node_id]

    def ancestors(self, node_id: str) -> Iterator[str]:
        """Proper ancestors of *node_id*, nearest first."""
        seen = {node_id}
        current = self.parent.get(node_id)
        while current is not None and current not in seen:
            yield current
            seen.add(current)
            current = self.parent.get(current)

    def _first_ancestor(self, node_id: str, *elements: str) -> str | None:
        for ancestor in self.ancestors(node_id):
            meta = self.meta(ancestor)
            if meta is not None and meta.element in elements:
                return ancestor
        return None

    def _host_or_self(self, node_id: str) -> str:
        """A boundary event's activity stands in for it in scope questions."""
        meta = self.meta(node_id)
        parent = self.parent.get(node_id)
        if meta is not None and meta.element == "BoundaryEvent" and parent:
            return parent
        return node_id

    def pool(self, node_id: str) -> str | None:
        """The pool (Participant) a node lies in -- or is."""
        meta = self.meta(node_id)
        if meta is not None and meta.element == "Participant":
            return node_id
        return self._first_ancestor(self._host_or_self(node_id), "Participant")

    def scope(self, node_id: str) -> str | None:
        """The process level a node runs in: its sub-process or pool."""
        return self._first_ancestor(self._host_or_self(node_id), *_SCOPE_ELEMENTS)

    def label(self, node_id: str) -> str:
        meta = self.meta(node_id)
        return f"{node_id!r} ({meta.function})" if meta else repr(node_id)


def _finding(subject: Node | Edge, message: str) -> RuleFinding:
    return RuleFinding(line=subject.line, subject=subject.id, message=message)


def _unknown_shape(subject: Node | Edge) -> RuleFinding | None:
    """A ``bpmn2.<Function>`` call naming no shape in the library.

    The parser keeps such a call as a plain box (or line) rather than
    failing, so a misspelt or invented name -- ``MessageStart`` for
    ``MessageStartInterrupting`` -- would otherwise go unnoticed.
    """
    library, _, function = subject.type.partition(".")
    if library != LIBRARY or function in shapes_by_function(LIBRARY):
        return None
    return _finding(subject, (
        f"{LIBRARY}.{function} is not a shape in the {LIBRARY} library; it is "
        "drawn as a plain shape"
    ))


# ---------------------------------------------------------------------------
# Edge rules
# ---------------------------------------------------------------------------


def _non_flow_node_hint(meta: _Meta) -> str:
    """How to connect a non-flow-node instead of with a sequence flow."""
    if meta.isa("ItemAwareElement"):
        return "; connect data with a DataAssociation"
    if meta.isa("Artifact"):
        return "; connect an annotation with an Association"
    hint = {
        "Participant": "between pools use a MessageFlow",
        "Lane": "connect the flow nodes inside the lane instead",
    }.get(meta.element)
    return f"; {hint}" if hint else ""


def _flow_endpoint_rules(
    model: _Model, edge: Edge, src: _Meta, tgt: _Meta
) -> Iterator[RuleFinding]:
    """Events that a sequence flow may not enter or leave."""
    source, target = model.label(edge.source_id), model.label(edge.target_id)
    flow = f"sequence flow {edge.id!r}"
    if tgt.element == "StartEvent":
        yield _finding(edge, f"{flow} enters start event {target}; a start "
                             "event has no incoming sequence flow")
    if tgt.element == "BoundaryEvent":
        yield _finding(edge, f"{flow} enters boundary event {target}; a "
                             "boundary event is triggered, never entered")
    if src.element == "EndEvent":
        yield _finding(edge, f"{flow} leaves end event {source}; an end event "
                             "has no outgoing sequence flow")
    if src.trigger == "link" and src.position == "intermediate_throw":
        yield _finding(edge, f"{flow} leaves link throw event {source}; flow "
                             "continues at the matching link catch event instead")
    if tgt.trigger == "link" and tgt.position == "intermediate_catch":
        yield _finding(edge, f"{flow} enters link catch event {target}; it is "
                             "reached from a link throw event instead")


def _flow_scope_rules(model: _Model, edge: Edge) -> Iterator[RuleFinding]:
    """A sequence flow stays within one pool and one process level."""
    flow = f"sequence flow {edge.id!r}"
    if model.pool(edge.source_id) != model.pool(edge.target_id):
        yield _finding(edge, f"{flow} crosses a pool boundary; between pools "
                             "use a MessageFlow")
    elif model.scope(edge.source_id) != model.scope(edge.target_id):
        yield _finding(edge, f"{flow} crosses a sub-process boundary; connect "
                             "to the sub-process itself, or start/end inside it")


def _flow_marker_rules(
    model: _Model, edge: Edge, kind: str, src: _Meta
) -> Iterator[RuleFinding]:
    """Conditional and default markers only fit certain sources."""
    source = model.label(edge.source_id)
    if kind == "ConditionalSequenceFlow" and not src.isa("Activity"):
        yield _finding(edge, (
            f"conditional sequence flow {edge.id!r} leaves {source}; the "
            "mini-diamond marker is only for flows leaving an activity -- "
            "after a gateway use a labelled SequenceFlow"
        ))
    if kind == "DefaultSequenceFlow" and not (
        src.isa("Activity") or src.element in _DEFAULT_FLOW_GATEWAYS
    ):
        yield _finding(edge, (
            f"default sequence flow {edge.id!r} leaves {source}; a default "
            "flow leaves an activity or an exclusive, inclusive or complex "
            "gateway"
        ))


def _sequence_flow(model: _Model, edge: Edge, kind: str) -> Iterator[RuleFinding]:
    src, tgt = model.meta(edge.source_id), model.meta(edge.target_id)
    if src is None or tgt is None:
        return
    for end, meta in ((edge.source_id, src), (edge.target_id, tgt)):
        if not meta.isa("FlowNode"):
            yield _finding(edge, (
                f"sequence flow {edge.id!r} must connect flow nodes (events, "
                f"activities, gateways), but {model.label(end)} is a "
                f"{meta.element}{_non_flow_node_hint(meta)}"
            ))
            return
    yield from _flow_endpoint_rules(model, edge, src, tgt)
    yield from _flow_scope_rules(model, edge)
    yield from _flow_marker_rules(model, edge, kind, src)


def _message_end_problem(meta: _Meta, as_source: bool) -> str | None:
    """Why *meta* cannot be this end of a message flow, or None."""
    if meta.cls.get("group") == "choreography":
        return None
    if meta.element == "Participant" or meta.isa("Activity"):
        return None
    if meta.isa("Event"):
        if meta.trigger not in _MESSAGE_TRIGGERS:
            return "only a message (or multiple) event sends or receives messages"
        throwing = meta.position in ("intermediate_throw", "end")
        if as_source and not throwing:
            return "a message flow leaves a throwing (intermediate or end) event"
        if not as_source and throwing:
            return ("a message flow enters a catching (start, intermediate or "
                    "boundary) event")
        return None
    if meta.isa("Gateway"):
        return "a gateway cannot send or receive messages"
    return f"a {meta.element} cannot send or receive messages"


def _message_flow(model: _Model, edge: Edge) -> Iterator[RuleFinding]:
    src, tgt = model.meta(edge.source_id), model.meta(edge.target_id)
    if src is None or tgt is None:
        return
    ok = True
    for end, meta, as_source in ((edge.source_id, src, True),
                                 (edge.target_id, tgt, False)):
        problem = _message_end_problem(meta, as_source)
        if problem:
            ok = False
            yield _finding(edge, (
                f"message flow {edge.id!r} {'leaves' if as_source else 'enters'} "
                f"{model.label(end)}: {problem}"
            ))
    if not ok or "choreography" in (src.cls.get("group"), tgt.cls.get("group")):
        return
    pool = model.pool(edge.source_id)
    if pool == model.pool(edge.target_id):
        where = f"pool {pool!r}" if pool else "the same (implicit) pool"
        yield _finding(edge, (
            f"message flow {edge.id!r} stays inside {where}; message flows "
            "connect two different pools -- within a pool use a SequenceFlow"
        ))


def _data_association(model: _Model, edge: Edge) -> Iterator[RuleFinding]:
    src, tgt = model.meta(edge.source_id), model.meta(edge.target_id)
    if src is None or tgt is None:
        return
    data = [m for m in (src, tgt) if m.isa("ItemAwareElement")]
    if not data:
        yield _finding(edge, (
            f"data association {edge.id!r} connects {model.label(edge.source_id)} "
            f"and {model.label(edge.target_id)}; one end must be a data object, "
            "data store or data input/output"
        ))
        return
    if len(data) == 2:
        yield _finding(edge, (
            f"data association {edge.id!r} connects two data elements; connect "
            "data to the activity or event that reads or writes it"
        ))
        return
    other = tgt if data[0] is src else src
    if not other.isa("Activity", "Event"):
        yield _finding(edge, (
            f"data association {edge.id!r} links data to a {other.element}; "
            "data is read or written by an activity or event"
        ))


def _association(model: _Model, edge: Edge) -> Iterator[RuleFinding]:
    src, tgt = model.meta(edge.source_id), model.meta(edge.target_id)
    if src is None or tgt is None:
        return
    if src.isa("Artifact") or tgt.isa("Artifact"):
        return
    # Compensation: a compensation boundary event associates its handler.
    if src.element == "BoundaryEvent" and src.trigger == "compensation":
        return
    if src.isa("ItemAwareElement") or tgt.isa("ItemAwareElement"):
        yield _finding(edge, (
            f"association {edge.id!r} links data; use a DataAssociation "
            "(dotted line with an arrowhead) to show data flow"
        ))
        return
    yield _finding(edge, (
        f"association {edge.id!r} links two flow elements; an association "
        "attaches a text annotation (or a compensation handler) -- for flow "
        "use a SequenceFlow or MessageFlow"
    ))


# ---------------------------------------------------------------------------
# Node rules
# ---------------------------------------------------------------------------


def _node_rules(model: _Model, node: Node) -> Iterator[RuleFinding]:
    meta = model.meta(node.id)
    if meta is None:
        return
    parent = model.parent.get(node.id)
    parent_meta = model.meta(parent) if parent else None
    if meta.cls.get("spec_valid") == "false":
        yield _finding(node, (
            f"{model.label(node.id)} is not a BPMN 2.0 element (a draw.io "
            "palette shape only)"
        ))
    if meta.element == "Participant" and meta.cls.get("group") == "swimlane":
        if parent_meta is not None and parent_meta.cls.get("group") != "artifact":
            yield _finding(node, (
                f"pool {model.label(node.id)} is nested inside "
                f"{model.label(parent or '')}; pools sit side by side at the "
                "top level of a collaboration"
            ))
    if meta.element == "Lane" and parent_meta is not None and parent_meta.element \
            not in ("Participant", "Lane", "LaneSet"):
        yield _finding(node, (
            f"lane {model.label(node.id)} is inside {model.label(parent or '')}; "
            "a lane belongs in a pool (or another lane)"
        ))
    if meta.element == "StartEvent" and meta.cls.get("interrupting") and (
        meta.cls.get("interrupting") == "false"
        or meta.trigger in _EVENT_SUBPROCESS_ONLY_TRIGGERS
    ):
        scope = model.scope(node.id)
        scope_meta = model.meta(scope) if scope else None
        if scope_meta is None or scope_meta.cls.get("triggered_by_event") != "true":
            yield _finding(node, (
                f"{model.label(node.id)} can only start an event sub-process; "
                "nest it in an EventSubProcessExpanded, or use a plain start event"
            ))
    if meta.element == "BoundaryEvent" and (
        parent_meta is None or not parent_meta.isa("Activity")
    ):
        yield _finding(node, (
            f"boundary event {model.label(node.id)} is not attached to an "
            "activity; nest it under the task or sub-process it interrupts"
        ))


def _event_gateway_rules(
    model: _Model, edges: list[Edge]
) -> Iterator[RuleFinding]:
    """An event-based gateway's outgoing flows must each await an event."""
    for edge in edges:
        if edge.type.partition(".")[2] != "SequenceFlow":
            continue
        src, tgt = model.meta(edge.source_id), model.meta(edge.target_id)
        if src is None or tgt is None or src.element != "EventBasedGateway":
            continue
        if src.cls.get("instantiate") == "true":
            continue
        if not (tgt.position == "intermediate_catch" or tgt.element == "ReceiveTask"):
            yield _finding(edge, (
                f"event-based gateway {model.label(edge.source_id)} flows to "
                f"{model.label(edge.target_id)}; each path after an event-based "
                "gateway starts with a catching intermediate event or a receive "
                "task"
            ))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def check_bpmn_rules(doc: Document | MultiPageDocument) -> list[RuleFinding]:
    """Every BPMN 2.0 rule *doc* breaks, in source-line order.

    A multi-page document is checked as one model, so an edge between pages
    is judged against both of its endpoints. A palette page is a shape
    catalogue, not a model, and is skipped.
    """
    pages = [
        page
        for page in (doc.pages if isinstance(doc, MultiPageDocument) else [doc])
        if page.diagram.mode != PALETTE_MODE
    ]
    nodes = [node for page in pages for node in page.nodes]
    edges = [edge for page in pages for edge in page.edges]
    model = _Model(nodes)
    subjects: list[Node | Edge] = [*nodes, *edges]
    findings: list[RuleFinding] = [
        finding
        for subject in subjects
        if (finding := _unknown_shape(subject)) is not None
    ]
    for node in model.nodes.values():
        findings.extend(_node_rules(model, node))
    for edge in edges:
        library, _, kind = edge.type.partition(".")
        if library != LIBRARY:
            continue
        meta = _meta_for(edge.type, _edge_variant(edge))
        if meta is None:
            continue
        if meta.element == "SequenceFlow":
            findings.extend(_sequence_flow(model, edge, kind))
        elif meta.element == "MessageFlow":
            findings.extend(_message_flow(model, edge))
        elif meta.element == "DataAssociation":
            findings.extend(_data_association(model, edge))
        elif meta.element == "Association":
            findings.extend(_association(model, edge))
    findings.extend(_event_gateway_rules(model, edges))
    unique = dict.fromkeys(findings)
    return sorted(unique, key=lambda f: (f.line, f.subject, f.message))
