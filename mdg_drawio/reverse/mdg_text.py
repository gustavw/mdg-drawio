"""Reading and editing an existing .mdg text, line by line.

Merge and sync change a hand-authored file in place, so they work on its
lines rather than a re-serialised model: this indexes which line declares
which node, finds a node's block, and splits and rewrites call arguments
without disturbing anything else on the line.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from itertools import pairwise

from mdg_drawio.contracts import (
    Document,
    MultiPageDocument,
    Node,
)
from mdg_drawio.notation import (
    CALL_RE,
    canonical_function,
    comment_start,
    shapes_by_function,
    strip_inline_comment,
)
from mdg_drawio.notation import parse as parse_mdg

INDENT_STEP = "    "


_PAGE_PREFIX_RE = re.compile(r"^\d+:")


def strip_page_prefix(cell_id: str) -> str:
    """Strip the ``"N:"`` page-index prefix :func:`~mdg_drawio.reverse.
    derive._page_prefix` adds to every cell id on a MULTI-page ``.drawio``
    (``load_cells``/``parent_map``/``assign_semantic_ids`` all carry it, so
    it shows up on ``Cell.cell_id``, edge endpoint ids, and semantic-id
    ``cell_id``s alike). ``.mdg`` text has no notion of pages at all -- a
    declared node_id is always bare -- so anything derived from a
    page-prefixed drawio id must be stripped back to bare form before it is
    compared against, or used to look up, an :class:`ExistingIndex`'s
    ids. Skipping this (as every one of the comparisons below once did)
    means a page-prefixed id can never equal a bare existing id, so a
    multi-page sync sees every already-declared node as gone and every
    current cell as brand new -- the whole document gets removed and
    re-added under fresh ids, landing whatever page a top-level insertion
    defaults to. A no-op for single-page documents, whose ids are never
    prefixed to begin with.
    """
    return _PAGE_PREFIX_RE.sub("", cell_id, count=1)


def canonical_call_line(line: str) -> str:
    """*line* stripped, with a call's former function name resolved."""
    match = CALL_RE.match(line)
    if not match or not match.group("call"):
        return line.strip()
    ns, func = match.group("call"), match.group("name")
    canonical = canonical_function(ns, func)
    stripped = line.strip()
    if canonical == func:
        return stripped
    return stripped.replace(f"{ns}.{func}(", f"{ns}.{canonical}(", 1)


def _is_edge_call(ns: str | None, func: str) -> bool:
    """Whether ``ns.func`` names a registered EDGE-kind shape.

    ``False`` (lenient) if *ns* is absent or unresolvable -- matches this
    codebase's existing precedent that an unregistered/ambiguous function
    keeps generic (vertex-like) behaviour rather than erroring. Used by
    :func:`index_existing` so an edge's own line is never mistaken for a
    vertex declaration naming its first argument: an edge's args are
    references to OTHER nodes' ids, not a declaration of the edge itself.
    Without this, a vertex whose real declaration line is lost
    (e.g. to an earlier bug) but whose edges survive looks "already
    represented" forever, by the edge line's own source token -- sync can
    then never re-derive and restore the missing vertex.
    """
    if not ns:
        return False
    try:
        entries = shapes_by_function(ns).get(canonical_function(ns, func))
    except (KeyError, FileNotFoundError):
        return False
    if not entries:
        return False
    return entries[0].get("kind") == "edge"


def add_colon(line: str) -> str:
    """Insert a ``:`` right after the real content, before any trailing ``#``
    comment -- appending it after the comment would put it somewhere the real
    parser's own comment-stripping throws away, so the colon would never take
    effect."""
    idx = comment_start(line)
    if idx is None:
        return line.rstrip() + ":"
    code, comment = line[:idx].rstrip(), line[idx:]
    return f"{code}: {comment}"


def _first_arg_token(args: str) -> str | None:
    """The first top-level comma-separated argument, quotes stripped.

    Respects quoting so a comma inside a quoted label doesn't split early.
    """
    segments = split_top_level_args(args)
    if not segments:
        return None
    return segments[0].strip("\"'").strip() or None


@dataclass(frozen=True)
class ExistingIndex:
    """The existing ``.mdg`` text, indexed by declared node_id.

    ``clean_lines`` mirrors ``lines`` with any trailing ``#`` comment
    stripped from each -- used wherever a line's real (non-comment) content
    matters, e.g. checking for a trailing ``:``.
    """

    lines: list[str]
    clean_lines: list[str]
    node_line: dict[str, int]
    node_indent: dict[str, str]

    def node_ids(self) -> set[str]:
        return set(self.node_line)

    @cached_property
    def document(self) -> Document | MultiPageDocument | None:
        """The text parsed as the forward pipeline would see it, once --
        ``None`` if it doesn't parse. Deliberately broad, mirroring
        :func:`validate`: a parse failure only disables what needs the
        parse (reparenting, label rewrites, cross-page edges), never sync
        itself."""
        try:
            return parse_mdg("\n".join(self.lines))
        except Exception:
            return None

    @cached_property
    def parsed_nodes(self) -> list[Node] | None:
        """Every node of :attr:`document`, across all its pages."""
        document = self.document
        if document is None:
            return None
        if isinstance(document, MultiPageDocument):
            return [node for page in document.pages for node in page.nodes]
        return list(document.nodes)


def index_existing(text: str) -> ExistingIndex:
    """Scan an existing ``.mdg`` for every declared node_id, keeping the
    FIRST declaration if an id oddly repeats (defensive, mirrors load_cells'
    keep-first precedent for malformed input). An edge call's own line is
    skipped entirely (see :func:`_is_edge_call`) -- its first argument is a
    reference to another node, not a declaration of its own."""
    lines = text.splitlines()
    clean_lines = [strip_inline_comment(line) for line in lines]
    node_line: dict[str, int] = {}
    node_indent: dict[str, str] = {}
    for i, line in enumerate(clean_lines):
        match = CALL_RE.match(line)
        if not match:
            continue
        if _is_edge_call(match.group("call"), match.group("name")):
            continue
        node_id = _first_arg_token(match.group("args"))
        if node_id and node_id not in node_line:
            node_line[node_id] = i
            node_indent[node_id] = match.group("indent")
    return ExistingIndex(lines, clean_lines, node_line, node_indent)


def block_is_open(existing: ExistingIndex, container_node_id: str) -> bool:
    """Whether the container's own line ends in ``:`` (comments aside) --
    the ONLY thing that makes anything below it a real child in the actual
    grammar. Indentation alone means nothing without it: a typo that dropped
    the colon, or a stray indented comment, must not be mistaken for real
    children (mirrors dsl_engine.py's ``opens_block``/container-stack logic).
    """
    line = existing.clean_lines[existing.node_line[container_node_id]]
    return line.rstrip().endswith(":")


def needs_colon(existing: ExistingIndex, container_node_id: str) -> bool:
    """Whether the container's own line needs a ``:`` appended before a new
    child can be spliced under it -- purely a property of that one line; see
    :func:`block_is_open`."""
    return not block_is_open(existing, container_node_id)


def escape_dsl_string(text: str) -> str:
    """Escape ``text`` for embedding in a ``.mdg`` double-quoted string
    literal (parsed via Python's ``ast``, per dsl_engine.py) -- NOT XML
    escaping. XML-escaping only handles ``&``/``<``/``>`` and leaves a
    literal ``"`` or ``\\`` untouched, which silently changes the DSL
    argument list's meaning instead of raising: a label like ``Bad", "Extra``
    would render as ``"Bad", "Extra"`` -- syntactically valid, but silently
    truncating the label and fabricating an extra positional argument.
    """
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return escaped.replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


NS_FUNCTION_RE = re.compile(
    r"^[ \t]*(?P<ns>[A-Za-z_]\w*)\.(?P<function>[A-Za-z_]\w*)"
    r"\((?P<args>.*)\)\s*:?\s*$"
)


VARIANT_KWARG_RE = re.compile(r"^variant\s*=\s*(\d+)$")


LABEL_KWARG_RE = re.compile(r"^label\s*=")


KWARG_RE = re.compile(r"^[A-Za-z_]\w*\s*=")


# A bare-identifier argument: a ``block`` reference, never an inline string.
BLOCK_REF_RE = re.compile(r"^[A-Za-z_]\w*$")


def _top_level_commas(args: str) -> Iterator[int]:
    """Index of every comma outside quotes and brackets; a backslash inside
    quotes escapes the next character, as in the parser."""
    depth = 0
    quote: str | None = None
    escaped = False
    for i, ch in enumerate(args):
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            yield i


def split_top_level_args(args: str) -> list[str]:
    """Every top-level comma-separated argument in a call's raw argument
    string, respecting quoting and nesting."""
    if not args.strip():
        return []
    bounds = [-1, *_top_level_commas(args), len(args)]
    return [args[a + 1 : b].strip() for a, b in pairwise(bounds)]


def argument_token(args: list[str], name: str, position: int) -> str | None:
    for argument in args:
        if not KWARG_RE.match(argument):
            continue
        key, value = argument.split("=", 1)
        if key.strip() == name:
            return value.strip()
    positional = [argument for argument in args if not KWARG_RE.match(argument)]
    return positional[position] if position < len(positional) else None


def replace_keyword(
    args: list[str], name: str, rendered_value: str | None
) -> None:
    for index, argument in enumerate(args):
        if not KWARG_RE.match(argument):
            continue
        key, _value = argument.split("=", 1)
        if key.strip() != name:
            continue
        if rendered_value is None:
            args.pop(index)
        else:
            args[index] = f"{name}={rendered_value}"
        return
    if rendered_value is not None:
        args.append(f"{name}={rendered_value}")


def replace_structural_argument(
    args: list[str], name: str, position: int, rendered_value: str
) -> None:
    for index, argument in enumerate(args):
        if not KWARG_RE.match(argument):
            continue
        key, _value = argument.split("=", 1)
        if key.strip() == name:
            args[index] = f"{name}={rendered_value}"
            return
    positional_indexes = [
        index for index, argument in enumerate(args) if not KWARG_RE.match(argument)
    ]
    if position < len(positional_indexes):
        args[positional_indexes[position]] = rendered_value
    else:
        args.append(f"{name}={rendered_value}")


def block_range(existing: ExistingIndex, node_id: str) -> tuple[int, int]:
    """``[start, end)`` line range spanning ``node_id``'s own declaration and
    everything nested under it -- the whole subtree that must disappear
    together if ``node_id`` itself is gone. Mirrors the block-boundary scan
    :func:`_child_insertion` already does to find where a container's
    existing children end.
    """
    start = existing.node_line[node_id]
    if not block_is_open(existing, node_id):
        return start, start + 1
    container_indent = len(existing.node_indent[node_id])
    end = start + 1
    for i in range(start + 1, len(existing.lines)):
        line = existing.lines[i]
        if not line.strip():
            end = i + 1
            continue
        indent_width = len(line) - len(line.lstrip(" \t"))
        if indent_width <= container_indent:
            break
        end = i + 1
    return start, end


def merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Sorted, non-overlapping union of ``[start, end)`` ranges -- a removed
    node nested inside another removed node's own range collapses into one
    (its block is already covered by the outer one)."""
    if not ranges:
        return []
    ordered = sorted(ranges)
    merged = [ordered[0]]
    for start, end in ordered[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return merged
