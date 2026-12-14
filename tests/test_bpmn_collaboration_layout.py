"""BPMN collaboration layout: stacked pools, message flows, floating artifacts."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from mdg_drawio.engine import convert
from mdg_drawio.notation import load_registry

_SOURCE = """\
---
mode: process
---
use bpmn2

bpmn2.HorizontalPool(shop, "Shop", variant=2):
    bpmn2.HorizontalLane(sales, "Sales"):
        bpmn2.NoneStart(start)
        bpmn2.User(review, "Review order")
        bpmn2.Send(confirm, "Confirm")
        bpmn2.End(done)
        bpmn2.Annotation(note, "Within 2 days")
        bpmn2.DataObject(order, "Order")
bpmn2.HorizontalPool(customer, "Customer", variant=2)

bpmn2.SequenceFlow(start, review)
bpmn2.SequenceFlow(review, confirm)
bpmn2.SequenceFlow(confirm, done)
bpmn2.Association(note, review)
bpmn2.DataAssociation(order, review)
bpmn2.MessageFlow(confirm, customer)
"""


@pytest.fixture(scope="module")
def cells(tmp_path_factory: pytest.TempPathFactory) -> dict[str, ET.Element]:
    tmp: Path = tmp_path_factory.mktemp("collab")
    source = tmp / "collab.mdg"
    source.write_text(_SOURCE, encoding="utf-8")
    output = tmp / "collab.drawio"
    assert convert(source, output, force=True, strict=True) == 0
    root = ET.parse(output).getroot()
    return {cell.get("id", ""): cell for cell in root.iter("mxCell")}


def _geo(cell: ET.Element) -> dict[str, float]:
    geo = cell.find("mxGeometry")
    assert geo is not None
    return {k: float(v) for k, v in geo.attrib.items() if k in "x y width height"}


def test_pools_joined_by_a_message_flow_stack_vertically(
    cells: dict[str, ET.Element],
) -> None:
    shop, customer = _geo(cells["shop"]), _geo(cells["customer"])
    assert shop["x"] == customer["x"]
    assert customer["y"] >= shop["y"] + shop["height"]


def test_message_flow_has_an_open_arrowhead_and_orthogonal_route(
    cells: dict[str, ET.Element],
) -> None:
    style = cells["confirm-customer"].get("style") or ""
    assert "endFill=0" in style
    assert "edgeStyle=orthogonalEdgeStyle" in style


def test_artifacts_on_one_task_float_side_by_side_clear_of_labels(
    cells: dict[str, ET.Element],
) -> None:
    note, order, review = (_geo(cells[i]) for i in ("note", "order", "review"))
    for artifact in (note, order):
        assert artifact["y"] + artifact["height"] <= review["y"]
    # The annotation's text is drawn to the right of its bracket: the data
    # object must start beyond that text, not just beyond the bracket.
    assert order["x"] > note["x"] + note["width"] + 40


_LANELESS = """\
---
mode: process
---
use bpmn2

bpmn2.HorizontalPool(kund, "Customer", variant=2):
    bpmn2.NoneStart(k_start, "Hungry")
    bpmn2.Send(order, "Order")
    bpmn2.End(k_end, "Fed")
bpmn2.HorizontalPool(rest, "Restaurant", variant=2):
    bpmn2.MessageStartInterrupting(r_start, "Order received")
    bpmn2.Manual(cook, "Cook")
    bpmn2.Manual(plate, "Plate")
    bpmn2.End(r_end)

bpmn2.SequenceFlow(k_start, order)
bpmn2.SequenceFlow(order, k_end)
bpmn2.SequenceFlow(r_start, cook)
bpmn2.SequenceFlow(cook, plate)
bpmn2.SequenceFlow(plate, r_end)
bpmn2.MessageFlow(order, r_start)
"""


@pytest.fixture(scope="module")
def laneless(tmp_path_factory: pytest.TempPathFactory) -> dict[str, ET.Element]:
    tmp: Path = tmp_path_factory.mktemp("laneless")
    source = tmp / "laneless.mdg"
    source.write_text(_LANELESS, encoding="utf-8")
    output = tmp / "laneless.drawio"
    assert convert(source, output, force=True, strict=True) == 0
    root = ET.parse(output).getroot()
    return {cell.get("id", ""): cell for cell in root.iter("mxCell")}


def test_pool_without_lanes_lays_its_flow_out_beside_the_title_band(
    laneless: dict[str, ET.Element],
) -> None:
    start, cook, plate = (_geo(laneless[i]) for i in ("r_start", "cook", "plate"))
    # One row, left to right, clear of the 20px band -- not stacked rows.
    assert start["x"] >= 20
    assert start["x"] < cook["x"] < plate["x"]
    assert cook["y"] == plate["y"]
    # ...and draw.io must not re-stack it on the first edit.
    assert "childLayout" not in (laneless["rest"].get("style") or "")


def test_laneless_pools_fit_their_flow_and_share_one_width(
    laneless: dict[str, ET.Element],
) -> None:
    kund, rest = _geo(laneless["kund"]), _geo(laneless["rest"])
    assert kund["width"] == rest["width"]
    assert kund["height"] < 200  # fitted, not the 360px palette size


def test_message_flow_runs_vertically_between_stacked_pools(
    laneless: dict[str, ET.Element],
) -> None:
    style = laneless["order-r_start"].get("style") or ""
    assert "exitX=0.5;exitY=1" in style
    assert "entryX=0.5;entryY=0" in style


_TALL_THEN_BRANCH = """\
---
mode: process
---
use bpmn2

bpmn2.HorizontalPool(rest, "Restaurant", variant=2):
    bpmn2.MessageStartInterrupting(r_start, "Order received")
    bpmn2.TransactionExpanded(cook, "Cook"):
        bpmn2.NoneStart(c_start)
        bpmn2.Manual(chop, "Chop")
        bpmn2.End(c_end)
        bpmn2.TimerIntermediateBoundaryInterrupting(late, "30 min")
    bpmn2.Send(deliver, "Deliver")
    bpmn2.End(r_end)
    bpmn2.End(r_abort, "Aborted")

bpmn2.SequenceFlow(r_start, cook)
bpmn2.SequenceFlow(c_start, chop)
bpmn2.SequenceFlow(chop, c_end)
bpmn2.SequenceFlow(cook, deliver)
bpmn2.SequenceFlow(deliver, r_end)
bpmn2.SequenceFlow(late, r_abort)
"""


def test_main_flow_stays_centred_after_a_tall_node_that_branches(
    tmp_path: Path,
) -> None:
    """A sub-process (taller than a task) whose boundary event branches off:
    the nodes after it must stay on the main flow's centre line, not drop to
    the top edge because their rank also holds the branch."""
    source = tmp_path / "tall.mdg"
    source.write_text(_TALL_THEN_BRANCH, encoding="utf-8")
    output = tmp_path / "tall.drawio"
    assert convert(source, output, force=True, strict=True) == 0
    cells = {c.get("id", ""): c for c in ET.parse(output).getroot().iter("mxCell")}

    def centre(node_id: str) -> float:
        geo = _geo(cells[node_id])
        return geo["y"] + geo["height"] / 2

    line = centre("cook")
    for node_id in ("r_start", "deliver", "r_end"):
        assert centre(node_id) == line, node_id
    assert centre("r_abort") > line  # the branch sits below the line


def test_unranked_shapes_are_bpmn_artifacts_and_message_flows() -> None:
    """``ranked: false`` drives process-layout rank exclusion; the engine no
    longer hardcodes the list, so pin what the bpmn2 registry declares."""
    unranked = {
        shape["function"]
        for shape in load_registry("bpmn2")["shapes"]
        if shape.get("ranked") is False
    }
    assert {"DataObject", "DataStore", "Annotation", "MessageFlow"} <= unranked
    assert "SequenceFlow" not in unranked and "User" not in unranked
