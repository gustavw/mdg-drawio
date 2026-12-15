"""Label width estimates from per-character Helvetica metrics.

Layout sizes boxes, title bands and row cells from text before draw.io ever
renders it; these estimates are what every such decision measures with.
"""

from __future__ import annotations

# Per-character width table for estimate_text_width, from Helvetica metrics at
# _DEFAULT_FONT_SIZE. Kept together here (the only consumer) rather than in
# contracts: they are a property of this estimator, not a cross-package
# contract, and a second copy elsewhere is free to drift out of step with it.
_NARROW = frozenset("iIl1!|.,;:tf ")


_WIDE = frozenset("mwMWOQD@%")


_NARROW_CHAR_WIDTH = 4.0


_AVG_CHAR_WIDTH = 6.5


_WIDE_CHAR_WIDTH = 9.5


_BOLD_WIDTH_MULTIPLIER = 1.1


_DEFAULT_FONT_SIZE = 11


def estimate_text_width(
    text: str, font_size: int = _DEFAULT_FONT_SIZE, bold: bool = False
) -> float:
    """Estimate pixel width of *text* without a font engine.

    Uses per-character width tables derived from Helvetica metrics at 11 px.
    Bold adds ~10 %.  Adequate for minimum-width calculations; not pixel-perfect.
    """
    width = 0.0
    for ch in text:
        if ch in _NARROW:
            width += _NARROW_CHAR_WIDTH
        elif ch in _WIDE:
            width += _WIDE_CHAR_WIDTH
        else:
            width += _AVG_CHAR_WIDTH
    if bold:
        width *= _BOLD_WIDTH_MULTIPLIER
    return width * font_size / _DEFAULT_FONT_SIZE
