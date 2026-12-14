"""The generator's style port and its palette-backed implementation.

``StyleProvider`` is what generation asks for styles, label templates and
per-type corrections; ``create_style_provider`` builds the palette-backed one
from preloaded registries and style sidecars (the composition root calls it),
so generation never touches the filesystem.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from mdg_drawio.contracts import StyleValue, index_shapes_by_function

DEFAULT_VERTEX_STYLE = "whiteSpace=wrap;html=1;"
DEFAULT_EDGE_STYLE = "rounded=0;orthogonalLoop=1;jettySize=auto;html=1;"

# Per-type rendering corrections, keyed by node type: a ``style`` block
# (draw.io tokens) and a ``padding`` block (extra inner insets consumed by the
# layout). Declared as ``corrections`` on registry shapes.
_TypeOverrides = dict[str, dict[str, dict[str, StyleValue]]]


def _registry_corrections(registries: dict[str, dict]) -> _TypeOverrides:
    """Every registry shape's ``corrections``, keyed by ``<library>.<function>``."""
    return {
        f"{library}.{shape['function']}": {
            section: dict(shape["corrections"][section])
            for section in ("style", "padding")
            if section in shape["corrections"]
        }
        for library, registry in registries.items()
        for shape in registry.get("shapes", [])
        if shape.get("corrections")
    }


def _split_type(node_type: str) -> tuple[str, str]:
    """Split a namespaced type like ``c4.person`` into ``(library, function)``."""
    parts = node_type.split(".", 1)
    if len(parts) == 2:
        return parts[0], parts[1]
    return "", parts[0]


class StyleProvider(Protocol):
    """Port: resolves draw.io styles, label templates, and per-type overrides.

    Injected into ``generate`` (the composition root builds it), mirroring how
    ``SizeResolver`` is injected into layout — the generator holds no global
    state and never touches the filesystem itself.
    """

    def resolve_style(self, node_type: str, variant: int = 1) -> str: ...
    def resolve_edge_style(self, edge_type: str, variant: int = 1) -> str: ...
    def label_template(self, node_type: str, variant: int = 1) -> tuple[str, bool]: ...
    def style_corrections(self, node_type: str) -> dict[str, StyleValue]: ...
    def type_padding(self, node_type: str) -> dict[str, StyleValue]: ...
    def row_type_entry(self, type_str: str) -> dict | None: ...
    def edge_label_templates(self, edge_type: str, variant: int = 1) -> list[dict]: ...


@dataclass(frozen=True)
class PaletteStyleProvider:
    """Palette-backed ``StyleProvider`` built from preloaded registry/style data."""

    registries: dict[str, dict]  # {library: {function: [shape_entry, ...]}}
    styles: dict[str, dict]      # {library: {shape_id: entry}}
    overrides: _TypeOverrides    # {node_type: {"style"/"padding": {...}}}

    def resolve_style(self, node_type: str, variant: int = 1) -> str:
        return self._registry_style(node_type, variant) or DEFAULT_VERTEX_STYLE

    def resolve_edge_style(self, edge_type: str, variant: int = 1) -> str:
        return self._registry_style(edge_type, variant) or DEFAULT_EDGE_STYLE

    def _registry_style(self, type_str: str, variant: int = 1) -> str | None:
        """Style string from the palette, gated by a known registry function.

        A function family's variants can have genuinely different geometry
        (e.g. bpmn2 Pool v1 vs v2 orientation) -- resolving without the
        requested variant would silently render every variant as v1.

        Row types (e.g. uml25's Item/Header/Divider) have no independent
        registry function of their own -- they only exist nested inside a
        composite shape -- so they fall back to the row-type sidecar instead.
        """
        library, function = _split_type(type_str)
        if not library:
            return None
        if self.registries.get(library, {}).get(function):
            entry = self._palette_entry(library, function, variant)
            return (str(entry.get("style", "")) if entry else "") or None
        row_entry = self.row_type_entry(type_str)
        return (str(row_entry.get("style", "")) if row_entry else "") or None

    def row_type_entry(self, type_str: str) -> dict | None:
        """Palette-derived style/geometry for a row type (e.g. uml25.Item).

        Distinct from ``_palette_entry``: row types have no shape id and no
        variant, only a single canonical entry per (library, function).
        """
        library, function = _split_type(type_str)
        if not library:
            return None
        row_types = self.styles.get(library, {}).get("_row_types")
        if not isinstance(row_types, dict):
            return None
        entry = row_types.get(function)
        return entry if isinstance(entry, dict) else None

    def _palette_entry(
        self, library: str, function: str, variant: int = 1
    ) -> dict | None:
        """Palette sidecar entry for a shape, preferring the exact variant."""
        styles_for_lib = self.styles.get(library, {})
        exact = styles_for_lib.get(f"{library}.{function.lower()}.v{variant}")
        if exact is not None:
            return exact
        for shape_id, entry in styles_for_lib.items():
            if shape_id.startswith(f"{library}.{function.lower()}."):
                return entry
        return None

    def label_template(self, node_type: str, variant: int = 1) -> tuple[str, bool]:
        """Inherit a shape's label from its palette entry.

        Returns ``(template, uses_placeholders)``. Placeholder-based anchor cells
        (draw.io ``placeholders=1``) carry the exact ``%attr%`` template, emitted
        verbatim so rendering matches the shape library 1:1. Generic — no
        library-specific knowledge here.
        """
        library, function = _split_type(node_type)
        if not library:
            return "", False
        entry = self._palette_entry(library, function, variant)
        if not entry:
            return "", False
        cells = entry.get("cells") or []
        if not cells:
            return "", False
        attrs = cells[0].get("object_attrs") or {}
        if attrs.get("placeholders") != "1":
            return "", False
        return str(cells[0].get("value", "")), True

    def edge_label_templates(self, edge_type: str, variant: int = 1) -> list[dict]:
        """Endpoint label-cell templates (source/target cardinality) from the palette.

        The palette's first captured cell is the edge line itself; any cells
        after it are label markers anchored near one endpoint via geometry
        ``x`` (negative = source side, positive = target side). Only their
        position/style is reused here -- the label text comes from the
        authored call's ``source_label``/``target_label``.
        """
        library, function = _split_type(edge_type)
        if not library:
            return []
        entry = self._palette_entry(library, function, variant)
        cells = (entry or {}).get("cells") or []
        return [cell for cell in cells[1:] if isinstance(cell, dict)]

    def style_corrections(self, node_type: str) -> dict[str, StyleValue]:
        return self.overrides.get(node_type, {}).get("style", {})

    def type_padding(self, node_type: str) -> dict[str, StyleValue]:
        return self.overrides.get(node_type, {}).get("padding", {})


def create_style_provider(
    registries: dict[str, dict],
    styles: dict[str, dict],
    overrides: _TypeOverrides | None = None,
) -> PaletteStyleProvider:
    """Build a ``StyleProvider`` from preloaded data (composition-root factory).

    *registries* is the raw ``{library: parsed_yaml_doc}`` (indexed by function
    here). *overrides* defaults to the registries' ``corrections``.
    """
    return PaletteStyleProvider(
        registries={
            lib: index_shapes_by_function(reg.get("shapes", []))
            for lib, reg in registries.items()
        },
        styles=dict(styles),
        overrides=(
            dict(overrides)
            if overrides is not None
            else _registry_corrections(registries)
        ),
    )
