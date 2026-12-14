"""Library-invariant constants shared across packages.

These replace scattered magic numbers with named values, making the code
more readable and easier to tune.
"""

# ---------------------------------------------------------------------------
# Default node geometry — used when size lookup fails
# ---------------------------------------------------------------------------
from __future__ import annotations

DEFAULT_NODE_WIDTH = 120.0
DEFAULT_NODE_HEIGHT = 60.0

# ---------------------------------------------------------------------------
# Default page dimensions (draw.io canvas)
# ---------------------------------------------------------------------------
DEFAULT_PAGE_WIDTH = 800
DEFAULT_PAGE_HEIGHT = 600

# A4 landscape (points)
A4_LANDSCAPE_WIDTH = 827.0
A4_LANDSCAPE_HEIGHT = 1169.0

# ---------------------------------------------------------------------------
# Generator canvas attributes (mxGraphModel defaults)
# ---------------------------------------------------------------------------
CANVAS_DX = 1422
CANVAS_DY = 794

# ---------------------------------------------------------------------------
# Reserved mxCell IDs (draw.io protocol)
# ---------------------------------------------------------------------------
ROOT_CELL_ID = "0"
PAGE_CELL_ID = "1"

# ---------------------------------------------------------------------------
# Layout defaults
# ---------------------------------------------------------------------------
DEFAULT_BOUNDARY_PADDING = 20.0

# Node.extra flag set by layout on a child that sits on its parent's border
# (e.g. a BPMN boundary event on its activity) rather than inside it. Such a
# child does not make its parent a container: the parent keeps its centred
# label and is never grown around it.
BORDER_ATTACHED_KEY = "attach_border"

# Node.extra key set by layout on a container whose shape stacks its
# children (draw.io childLayout=stackLayout/tableLayout): CHILD_LAYOUT_STACK
# when it stacks them, CHILD_LAYOUT_FREE when it holds a free flow instead
# (a BPMN pool without lanes) -- the generator then drops the shape's own
# childLayout so draw.io does not re-stack the flow on the first edit.
CHILD_LAYOUT_KEY = "child_layout"
CHILD_LAYOUT_STACK = "stack"
CHILD_LAYOUT_FREE = "free"

# Node.extra key set by layout on a compound table row: the width of its key
# cell (e.g. an erd "PK,FK" cell), shared by every row of one table so the
# columns line up. The generator emits the row's cells with it.
KEY_CELL_WIDTH_KEY = "key_cell_width"

# Node.extra key prefix (+ "top"/"right"/"bottom"/"left") for extra inner
# padding on one side of a container, added to the resolved inset by layout.
# The engine sets it from the generator's per-type style overrides.
PADDING_EXTRA_KEY_PREFIX = "padding_extra_"

# ---------------------------------------------------------------------------
# Layout config defaults (dataclass field defaults in LayoutConfig)
# ---------------------------------------------------------------------------
DEFAULT_MARGIN_X = 40
DEFAULT_MARGIN_Y = 40

# Default container padding overrides. Bottom matches top so a container hugs
# its children symmetrically (the title band already adds room above).
DEFAULT_TOP_PADDING = 30
DEFAULT_BOTTOM_PADDING = 30

# Clearance added around a swimlane/pool title's estimated text width when
# sizing the container to fit its own rotated or unrotated header on one line.
ROTATED_LABEL_PADDING = 16.0

# ---------------------------------------------------------------------------
# C4 text-driven shape scaling defaults
# ---------------------------------------------------------------------------
C4_SCALER_HORIZONTAL_PADDING = 96
C4_SCALER_VERTICAL_PADDING = 44
C4_SCALER_LINE_HEIGHT = 15
C4_SCALER_TITLE_LINE_HEIGHT = 21
C4_SCALER_FRAGMENT_GAP = 5
C4_SCALER_EXTRA_LINE_COUNT = 1
C4_SCALER_RECTANGULAR_WIDTH_SCALE = 0.8
C4_SCALER_RECTANGULAR_HEIGHT_SCALE = 0.8
C4_SCALER_BASE_WIDTH_CUSHION = 1.35
C4_SCALER_BASE_MAX_WIDTH = 460
C4_SCALER_WIDTH_CUSHION = (
    C4_SCALER_BASE_WIDTH_CUSHION * C4_SCALER_RECTANGULAR_WIDTH_SCALE
)
C4_SCALER_MAX_WIDTH = C4_SCALER_BASE_MAX_WIDTH * C4_SCALER_RECTANGULAR_WIDTH_SCALE
C4_SCALER_PERSON_ASPECT_RATIO = 200 / 180
C4_SCALER_SUBTITLE_KEY = "c4Subtitle"

# ---------------------------------------------------------------------------
# Text-driven scaling defaults for small, plain (non-bold ~12px label) boxes
# shared across several notations' row-less leaf shapes (ERD entities, plain
# general-purpose boxes, UML/UML25 free-text shapes, BPMN2's text annotation
# -- see the corresponding _<notation>_shape_scaling factories in
# engine/convert.py). Row/stack-based containers (ERD Table, general List,
# ...) size from their own row content instead and are excluded there.
# ---------------------------------------------------------------------------
SMALL_BOX_SCALER_HORIZONTAL_PADDING = 24
SMALL_BOX_SCALER_VERTICAL_PADDING = 20
SMALL_BOX_SCALER_TITLE_FONT_SIZE = 12
SMALL_BOX_SCALER_TITLE_LINE_HEIGHT = 16

# Character-width estimates deliberately do NOT live here: they are read by
# ``layout/_container_layout.estimate_text_width`` and nothing else, so they
# stay named next to that algorithm. Duplicating them here once produced two
# sets of values that disagreed (the copies here were also misnamed -- 6.5 is
# the AVERAGE character width, not the narrow one) with nothing importing
# either. This module is for values genuinely shared across packages.

# ---------------------------------------------------------------------------
# Palette layout defaults
# ---------------------------------------------------------------------------
# Layout mode that renders a shape palette / golden reference verbatim. Type-
# level rendering overrides are bypassed in this mode so palette artifacts stay
# true to the raw palette.
PALETTE_MODE = "palette"
PALETTE_DEFAULT_PAGE_WIDTH = 1200
PALETTE_DEFAULT_PAGE_HEIGHT = 800

# ---------------------------------------------------------------------------
# DSL parser
# ---------------------------------------------------------------------------
PAGE_PREFIX_LENGTH = 5   # len("page ")
QUOTE_OFFSET = 6         # len('page "')

# ---------------------------------------------------------------------------
# Multi-page documents and cross-page edges
# ---------------------------------------------------------------------------
DIAGRAM_ID_PREFIX = "diagram-"                  # <diagram id="diagram-N">
DRAWIO_ACTION_LINK_PREFIX = "data:action/json,"  # draw.io custom action link
DRAWIO_PAGE_LINK_PREFIX = "data:page/id,"        # draw.io link to a page
# A cross-page edge becomes links in its endpoints' labels, in one <span>
# marked with this attribute so reverse tooling can strip it again.
PAGE_LINKS_MARKER_ATTRIBUTE = "data-mdg-page-links"
PAGE_LINKS_COUNT_SYMBOL = "\u2197"               # NORTH EAST ARROW
PAGE_LINKS_COUNT_STYLE = "font-size:9px;color:#888888;"
