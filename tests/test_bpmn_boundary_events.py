"""BPMN boundary events nest under their activity and render on its border."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from mdg_drawio.contracts import Document, Edge, Node
from mdg_drawio.engine import convert
from mdg_drawio.layout import detach_border_children, reattach_border_children
from mdg_drawio.notation import DslError, check_bpmn_rules, parse

_SOURCE = """\
---
mode: process
---
use bpmn2

bpmn2.HorizontalPool(pool, "Shop", variant=2):
    bpmn2.HorizontalLane(lane, "Sales"):
        bpmn2.NoneStart(start)
        bpmn2.User(review, "Review order"):
            bpmn2.TimerIntermediateBoundaryInterrupting(timeout, "2 days")
            bpmn2.ErrorIntermediateBoundaryInterrupting(failed, "Rejected")
        bpmn2.User(remind, "Remind customer")
        bpmn2.End(done)
        bpmn2.End(cancelled, "Cancelled")

bpmn2.SequenceFlow(start, review)
bpmn2.SequenceFlow(review, done)
bpmn2.SequenceFlow(timeout, remind)
bpmn2.SequenceFlow(remind, done)
bpmn2.SequenceFlow(failed, cancelled)
"""


@pytest.fixture(scope="module")
def cells(tmp_path_factory: pytest.TempPathFactory) -> dict[str, ET.Element]:
    tmp: Path = tmp_path_factory.mktemp("boundary")
    source = tmp / "boundary.mdg"
    source.write_text(_SOURCE, encoding="utf-8")
    output = tmp / "boundary.drawio"
    assert convert(source, output, force=True, strict=True) == 0
    root = ET.parse(output).getroot()
    return {cell.get("id", ""): cell for cell in root.iter("mxCell")}


def _geometry(cell: ET.Element) -> dict[str, float]:
    geo = cell.find("mxGeometry")
    assert geo is not None
    return {k: float(v) for k, v in geo.attrib.items() if k in "x y width height"}


def test_boundary_event_parses_as_child_of_its_activity() -> None:
    doc = parse(_SOURCE)
    assert isinstance(doc, Document)
    by_id = {node.id: node for node in doc.nodes}
    assert by_id["timeout"].parent_id == "review"
    assert check_bpmn_rules(doc) == []


def test_only_boundary_events_nest_under_a_task() -> None:
    with pytest.raises(DslError, match="not a valid"):
        parse('use bpmn2\nbpmn2.User(t, "T"):\n    bpmn2.User(u, "U")\n')


def test_boundary_events_sit_on_the_bottom_edge_without_overlap(
    cells: dict[str, ET.Element],
) -> None:
    host = _geometry(cells["review"])
    events = [_geometry(cells[i]) for i in ("timeout", "failed")]
    for event_id in ("timeout", "failed"):
        assert cells[event_id].get("parent") == "review"
    for event in events:
        assert event["y"] == host["height"] - event["height"] / 2
        assert 0 <= event["x"] and event["x"] + event["width"] <= host["width"]
    assert events[0]["x"] + events[0]["width"] <= events[1]["x"]
    # The host stays a plain task: same size as its unattached sibling,
    # label still centred (no container top-left label override).
    assert host["width"] == _geometry(cells["remind"])["width"]
    assert "verticalAlign=top" not in (cells["review"].get("style") or "")


def test_flow_from_a_boundary_event_leaves_downward(
    cells: dict[str, ET.Element],
) -> None:
    style = cells["timeout-remind"].get("style") or ""
    assert "exitX=0.5" in style and "exitY=1" in style


def test_side_banded_pool_offsets_its_lanes_horizontally(
    cells: dict[str, ET.Element],
) -> None:
    lane = _geometry(cells["lane"])
    assert (lane["x"], lane["y"]) == (20.0, 0.0)
    assert lane["width"] == _geometry(cells["pool"])["width"] - 20.0


def test_detached_edges_are_replaced_by_stand_ins_on_the_host() -> None:
    task = Node(id="t", type="bpmn2.User", width=120, height=80)
    event = Node(id="e", type="bpmn2.TimerIntermediateBoundaryInterrupting",
                 parent_id="t", width=50, height=50)
    after = Node(id="a", type="bpmn2.User", width=120, height=80)
    flow = Edge(id="e-a", type="bpmn2.SequenceFlow", source_id="e", target_id="a")
    nodes, edges, detached = detach_border_children(
        [task, event, after], [flow], frozenset({"e"})
    )
    assert [n.id for n in nodes] == ["t", "a"]
    assert [(e.source_id, e.target_id) for e in edges] == [("t", "a")]
    nodes, edges = reattach_border_children(nodes, edges, detached)
    assert [n.id for n in nodes] == ["t", "a", "e"]
    assert edges == [flow]
    assert (event.x, event.y) == (35.0, 55.0)
