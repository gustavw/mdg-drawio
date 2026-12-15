"""Tests for per-type rendering overrides via the injected StyleProvider.

Each type may carry a ``style`` block (draw.io tokens merged onto the palette
base style) and a ``padding`` block (extra inner insets consumed by the layout).
The mechanism is notation-agnostic; it is seeded with the UML Package top-left
header rule and its matching header clearance.
"""

from __future__ import annotations

import re

import mdg_drawio.generator.generator as gen
import mdg_drawio.layout._container_layout as clayout
from mdg_drawio.contracts import (
    PALETTE_MODE,
    Diagram,
    Document,
    Edge,
    Node,
    merge_style,
)
from mdg_drawio.engine.convert import _annotate_type_padding
from mdg_drawio.generator import (
    PaletteStyleProvider,
    create_style_provider,
    generate,
)
from mdg_drawio.notation import load_registry


def _provider(overrides: dict) -> PaletteStyleProvider:
    """A StyleProvider with no palette data — isolates override behaviour."""
    return create_style_provider(registries={}, styles={}, overrides=overrides)


def _tokens(style: str) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for part in style.split(";"):
        if not part:
            continue
        key, _, value = part.partition("=")
        out[key] = value if "=" in part else None
    return out


def test_uml_package_correction_pins_its_label_top_left() -> None:
    """The uml registry's correction aligns the Package header top-left."""
    provider = create_style_provider(
        registries={"uml": load_registry("uml")}, styles={}
    )

    assert provider.style_corrections("uml.Package") == {
        "align": "left",
        "verticalAlign": "top",
    }
    base = "shape=folder;fontStyle=1;tabPosition=left;html=1;whiteSpace=wrap;"
    corrections = provider.style_corrections("uml.Package")
    result = _tokens(merge_style(base, corrections))
    assert result["align"] == "left"
    assert result["verticalAlign"] == "top"


def test_uml_package_correction_gives_top_clearance() -> None:
    """The correction adds top padding so inner shapes clear the header."""
    provider = create_style_provider(
        registries={"uml": load_registry("uml")}, styles={}
    )

    assert provider.type_padding("uml.Package").get("top") == 24
    assert provider.type_padding("uml.Class") == {}  # untargeted type


def test_override_replaces_an_existing_token() -> None:
    """An override for an attribute already in the base replaces it cleanly."""
    provider = _provider({"uml.Class": {"style": {"align": "left"}}})
    corrections = provider.style_corrections("uml.Class")
    result = merge_style(
        "swimlane;align=center;verticalAlign=top;", corrections
    )

    assert "align=left" in result
    assert "align=center" not in result
    assert result.count("align=") == 1


def test_null_value_deletes_a_token() -> None:
    """A ``null`` override value removes the attribute from the base style."""
    provider = _provider({"x.Widget": {"style": {"collapsible": None}}})
    corrections = provider.style_corrections("x.Widget")
    result = merge_style("swimlane;collapsible=1;html=1;", corrections)

    assert "collapsible" not in result
    assert "swimlane" in result and "html=1" in result


def test_untargeted_type_is_unchanged() -> None:
    provider = _provider({"uml.Package": {"style": {"align": "left"}}})
    base = "swimlane;align=center;verticalAlign=top;"

    assert merge_style(base, provider.style_corrections("uml.Class")) == base


def test_mechanism_is_notation_agnostic() -> None:
    """Any ``<library>.<Shape>`` type can be overridden, not just UML."""
    provider = _provider(
        {"c4.Container": {"style": {"align": "left"}, "padding": {"top": 12}}}
    )
    result = merge_style(
        "rounded=1;align=center;", provider.style_corrections("c4.Container")
    )

    assert "align=left" in result and "align=center" not in result
    assert provider.type_padding("c4.Container") == {"top": 12}


def test_palette_mode_bypasses_style_overrides() -> None:
    """Palette/golden output renders verbatim — overrides must be skipped."""
    provider = _provider({"uml.Package": {"style": {"align": "left"}}})
    doc = Document(
        diagram=Diagram(mode=PALETTE_MODE),
        nodes=[Node(id="p", type="uml.Package", label="P")],
    )

    assert "align=left" not in generate(doc, provider)


def test_non_palette_mode_applies_style_overrides() -> None:
    provider = _provider({"uml.Package": {"style": {"align": "left"}}})
    doc = Document(
        diagram=Diagram(mode="layered"),
        nodes=[Node(id="p", type="uml.Package", label="P")],
    )

    assert "align=left" in generate(doc, provider)


def test_container_label_position_keeps_a_style_that_aligns_itself() -> None:
    for style in (
        "align=left;verticalAlign=top;",
        "rounded=1;align=center;",
        "rounded=1;verticalAlign=bottom;",
    ):
        assert gen._apply_container_label_position(style) == style


def test_apply_container_label_position_appends_top_left_tokens() -> None:
    result = gen._apply_container_label_position("rounded=1;whiteSpace=wrap;")
    tokens = _tokens(result)
    assert tokens["align"] == "left"
    assert tokens["verticalAlign"] == "top"
    assert tokens["spacingLeft"] == "4"
    assert tokens["spacingTop"] == "4"


def test_apply_container_label_position_skips_shapes_with_own_alignment() -> None:
    """A shape whose palette style already sets align/verticalAlign (e.g.
    c4.System_Boundary's baked-in ``align=left;verticalAlign=bottom;``) is
    left untouched -- the generic rule must never double-style it."""
    style = "rounded=1;align=left;verticalAlign=bottom;"
    assert gen._apply_container_label_position(style) == style


def test_generate_pins_container_label_top_left_generically() -> None:
    """Any notation's node gets a top-left label once it has real children
    in this document -- not because of its type, but because of containment."""
    provider = _provider({})
    doc = Document(
        diagram=Diagram(mode="layered"),
        nodes=[
            Node(id="parent", type="archimate3.grouping", label="Parent"),
            Node(id="child", type="archimate3.businessfunction", label="Child",
                 parent_id="parent"),
        ],
    )
    xml = generate(doc, provider)
    parent_style = re.search(r'id="parent"[^>]*style="([^"]*)"', xml)
    child_style = re.search(r'id="child"[^>]*style="([^"]*)"', xml)
    assert parent_style is not None and child_style is not None
    assert "align=left;verticalAlign=top" in parent_style.group(1)
    assert "align=left;verticalAlign=top" not in child_style.group(1)


def test_convert_injects_type_padding_into_node_extra() -> None:
    """``_annotate_type_padding`` copies the provider's padding into node.extra."""
    provider = _provider({"uml.Package": {"padding": {"top": 24}}})
    package = Node(id="p", type="uml.Package", label="P")
    other = Node(id="c", type="uml.Class", label="C")

    _annotate_type_padding([package, other], provider)

    assert package.extra["padding_extra_top"] == 24.0
    assert "padding_extra_top" not in other.extra


def test_layout_adds_extra_padding_on_top_of_the_default() -> None:
    """``_padding_values`` adds ``padding_extra_*`` to the resolved inset."""
    package = Node(id="p", type="uml.Package", label="P")
    package.extra["padding_extra_top"] = 24.0
    default = {"top": 30.0, "right": 20.0, "bottom": 20.0, "left": 20.0}

    top, right, bottom, left = clayout._padding_values(package, default)

    assert top == 54.0
    assert (right, bottom, left) == (20.0, 20.0, 20.0)


def test_registry_corrections_reach_the_style_provider() -> None:
    """Rendering corrections are declared on registry shapes and become the
    provider's per-type style and padding."""
    provider = create_style_provider(
        {lib: load_registry(lib) for lib in ("uml", "bpmn2")}, {}
    )
    assert provider.style_corrections("uml.Package") == {
        "align": "left", "verticalAlign": "top",
    }
    assert provider.type_padding("uml.Package") == {"top": 24}
    assert provider.style_corrections("bpmn2.MessageFlow")["endFill"] == 0
    assert provider.type_padding("bpmn2.MessageFlow") == {}


def test_coerce_variant_falls_back_on_non_numeric() -> None:
    """Untyped notation data: a bad ``variant`` degrades to 1, never crashes."""
    assert gen._coerce_variant(Edge(id="e", type="c4.Rel", extra={"variant": "x"})) == 1
    assert gen._coerce_variant(Edge(id="e", type="c4.Rel", extra={"variant": 3})) == 3
    assert gen._coerce_variant(Edge(id="e", type="c4.Rel")) == 1
