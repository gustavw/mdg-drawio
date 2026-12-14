"""BPMN 2.0 connection/containment rules (mdg_drawio.notation.check_bpmn_rules)."""

from __future__ import annotations

from pathlib import Path

import pytest

from mdg_drawio.engine import convert
from mdg_drawio.notation import check_bpmn_rules, parse

_VALID = """\
use bpmn2

bpmn2.HorizontalPool(shop, "Shop", variant=2):
    bpmn2.HorizontalLane(sales, "Sales"):
        bpmn2.MessageStartInterrupting(start, "Order received")
        bpmn2.User(check, "Check order")
        bpmn2.Exclusive(ok, "OK?", variant=2)
        bpmn2.Send(confirm, "Confirm")
        bpmn2.End(done, "Done")
        bpmn2.DataObject(order, "Order")
        bpmn2.Annotation(note, "Checked by hand")
bpmn2.HorizontalPool(customer, "Customer", variant=2)

bpmn2.SequenceFlow(start, check)
bpmn2.SequenceFlow(check, ok)
bpmn2.SequenceFlow(ok, confirm, "yes")
bpmn2.DefaultSequenceFlow(ok, done)
bpmn2.SequenceFlow(confirm, done)
bpmn2.MessageFlow(customer, start)
bpmn2.MessageFlow(confirm, customer)
bpmn2.DataAssociation(order, check)
bpmn2.Association(note, check)
"""


def _messages(source: str) -> list[str]:
    return [f.message for f in check_bpmn_rules(parse(source))]


def test_valid_collaboration_has_no_findings() -> None:
    assert _messages(_VALID) == []


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("bpmn2.NoneStart(a)\nbpmn2.User(b, \"B\")\nbpmn2.SequenceFlow(b, a)",
         "a start event has no incoming sequence flow"),
        ("bpmn2.End(a)\nbpmn2.User(b, \"B\")\nbpmn2.SequenceFlow(a, b)",
         "an end event has no outgoing sequence flow"),
        ("bpmn2.User(a, \"A\")\nbpmn2.DataObject(d, \"D\")\nbpmn2.SequenceFlow(a, d)",
         "connect data with a DataAssociation"),
        ("bpmn2.User(a, \"A\")\nbpmn2.User(b, \"B\")\nbpmn2.MessageFlow(a, b)",
         "message flows connect two different pools"),
        ("bpmn2.User(a, \"A\")\nbpmn2.DataObject(d, \"D\")\nbpmn2.Association(d, a)",
         "use a DataAssociation"),
        ("bpmn2.User(a, \"A\")\nbpmn2.User(b, \"B\")\nbpmn2.DataAssociation(a, b)",
         "one end must be a data object"),
        ("bpmn2.Exclusive(g, \"\")\nbpmn2.User(b, \"B\")\n"
         "bpmn2.ConditionalSequenceFlow(g, b)",
         "only for flows leaving an activity"),
        ("bpmn2.EventBased(g, \"\")\nbpmn2.User(b, \"B\")\nbpmn2.SequenceFlow(g, b)",
         "starts with a catching intermediate event or a receive task"),
        ("bpmn2.TimerIntermediateBoundaryInterrupting(t, \"\")",
         "is not attached to an activity"),
        ("bpmn2.ErrorStartInterrupting(e, \"\")",
         "can only start an event sub-process"),
        ("bpmn2.GatewayMessage(g, \"\")", "is not a BPMN 2.0 element"),
    ],
)
def test_rule_breaks_are_found(body: str, expected: str) -> None:
    messages = _messages(f"use bpmn2\n{body}\n")
    assert any(expected in m for m in messages), messages


def test_sequence_flow_between_pools_is_found() -> None:
    messages = _messages(
        "use bpmn2\n"
        "bpmn2.HorizontalPool(p1, \"A\"):\n    bpmn2.User(a, \"A\")\n"
        "bpmn2.HorizontalPool(p2, \"B\"):\n    bpmn2.User(b, \"B\")\n"
        "bpmn2.SequenceFlow(a, b)\n"
    )
    assert any("crosses a pool boundary" in m for m in messages), messages


def test_sequence_flow_into_a_sub_process_is_found() -> None:
    messages = _messages(
        "use bpmn2\n"
        "bpmn2.User(a, \"A\")\n"
        "bpmn2.AdHocExpanded(sub, \"Sub\"):\n    bpmn2.User(b, \"B\")\n"
        "bpmn2.SequenceFlow(a, b)\n"
    )
    assert any("crosses a sub-process boundary" in m for m in messages), messages


def test_pool_inside_lane_is_found() -> None:
    messages = _messages(
        "use bpmn2\n"
        "bpmn2.HorizontalPool(p1, \"A\"):\n"
        "    bpmn2.HorizontalLane(l1, \"L\"):\n"
        "        bpmn2.HorizontalPool(p2, \"B\")\n"
    )
    assert any("pools sit side by side" in m for m in messages), messages


def test_findings_carry_source_lines() -> None:
    findings = check_bpmn_rules(
        parse(
            "use bpmn2\nbpmn2.End(a)\nbpmn2.User(b, \"B\")\n"
            "bpmn2.SequenceFlow(a, b)\n"
        )
    )
    assert [f.line for f in findings] == [4]


def test_other_libraries_are_not_judged() -> None:
    assert _messages(
        "use bpmn2\ngeneral.Rectangle(a, \"A\")\nbpmn2.NoneStart(s)\n"
        "bpmn2.SequenceFlow(a, s)\n"
    ) == []


def test_palette_pages_are_not_judged() -> None:
    assert _messages(
        "---\nmode: palette\n---\nuse bpmn2\n"
        "bpmn2.TimerIntermediateBoundaryInterrupting(t, \"\")\n"
    ) == []


def test_convert_warns_by_default_and_fails_with_strict(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "bad.mdg"
    source.write_text(
        "use bpmn2\nbpmn2.End(a)\nbpmn2.User(b, \"B\")\nbpmn2.SequenceFlow(a, b)\n",
        encoding="utf-8",
    )
    output = tmp_path / "bad.drawio"
    assert convert(source, output, force=True) == 0
    assert "mdg: warning: line 4:" in capsys.readouterr().err
    output.unlink()
    assert convert(source, output, force=True, strict=True) == 1
    assert not output.exists()


def test_unknown_shape_name_is_a_finding() -> None:
    # A misspelt call parses as a plain box; the rules must say so.
    source = _VALID.replace(
        'bpmn2.MessageStartInterrupting(start', 'bpmn2.MessageStart(start'
    )
    assert any(
        "bpmn2.MessageStart is not a shape" in m for m in _messages(source)
    )


def test_former_shape_name_is_not_an_unknown_shape() -> None:
    source = _VALID.replace(
        "bpmn2.DataAssociation(order", "bpmn2.DirectionalDirectedDataAssociation(order"
    )
    assert _messages(source) == []
