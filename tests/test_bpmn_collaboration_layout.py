"""BPMN collaboration layout: stacked pools, message flows, floating artifacts."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from mdg_drawio.engine import convert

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
