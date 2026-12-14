"""The shared draw.io style-string helpers (mdg_drawio.contracts.style)."""

from __future__ import annotations

from mdg_drawio.contracts import (
    format_style,
    merge_style,
    parse_style,
    remove_style_keys,
    style_value,
)


def test_parse_style_keeps_bare_flags_and_strips_whitespace() -> None:
    assert parse_style(" swimlane ; horizontal = 0 ;;startSize=20") == {
        "swimlane": None,
        "horizontal": "0",
        "startSize": "20",
    }


def test_style_value_is_exact_not_a_substring_match() -> None:
    style = "verticalLabelPosition=bottom;swimlaneFillColor=#fff;"
    assert style_value(style, "labelPosition") is None
    assert "swimlane" not in parse_style(style)


def test_format_style_writes_bare_flags_for_none() -> None:
    assert format_style({"rounded": None, "html": 1}) == "rounded;html=1;"
    assert format_style({}) == ""


def test_merge_style_replaces_appends_and_deletes() -> None:
    # Updated keys move to the end; None deletes.
    result = merge_style("a=1;b=2;c=3;", {"b": 9, "c": None, "d": "x"})
    assert result == "a=1;b=9;d=x;"


def test_remove_style_keys_leaves_other_tokens_verbatim() -> None:
    assert remove_style_keys("a=1;edgeStyle=x;b ;", {"edgeStyle"}) == "a=1;b ;"
