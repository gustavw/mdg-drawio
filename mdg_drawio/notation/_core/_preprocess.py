"""Source preprocessing before the block parser runs.

Splits a file into pages, reads each page's frontmatter, and lifts text-block
variables out of the source.
"""

from __future__ import annotations

import re

import yaml

from mdg_drawio.contracts import (
    PAGE_PREFIX_LENGTH,
    QUOTE_OFFSET,
)

from ._syntax import DslError


def parse_frontmatter(source: str) -> tuple[dict[str, str], str]:
    """Strip YAML frontmatter delimited by ``---`` from *source*.

    Returns ``(metadata_dict, body)``. If no frontmatter is present,
    metadata is empty and body is the full source unchanged.
    """
    lines = source.split("\n")
    start = next(
        (i for i, line in enumerate(lines) if line.strip() == "---"), None
    )
    if start is None:
        return {}, source
    end = next(
        (i for i in range(start + 1, len(lines)) if lines[i].strip() == "---"),
        None,
    )
    if end is None:
        return {}, source
    try:
        loaded = yaml.safe_load("\n".join(lines[start + 1 : end])) or {}
    except yaml.YAMLError as exc:
        raise DslError("invalid YAML frontmatter", start + 1) from exc
    if not isinstance(loaded, dict):
        raise DslError("frontmatter must be a YAML mapping", start + 1)
    metadata: dict[str, str] = {}
    for key, value in loaded.items():
        if not isinstance(key, str) or isinstance(value, (dict, list)):
            raise DslError("frontmatter keys and values must be scalars", start + 1)
        if isinstance(value, bool):
            metadata[key] = str(value).lower()
        elif value is None:
            metadata[key] = ""
        else:
            metadata[key] = str(value)
    # Blank the frontmatter rather than deleting it. Downstream parser errors
    # can then keep referring to the original source line numbers.
    body_lines = list(lines)
    body_lines[start : end + 1] = [""] * (end - start + 1)
    return metadata, "\n".join(body_lines)


_TRUE_VALUES = frozenset({"true", "1", "yes"})


_FALSE_VALUES = frozenset({"false", "0", "no"})


def parse_bool_metadata(metadata: dict[str, str], key: str) -> bool:
    """Parse a boolean frontmatter value (e.g. ``grid: true``).

    Absent -> False. An unrecognized value is a loud error, not a silent
    falsy default.
    """
    raw = metadata.get(key, "")
    if not raw:
        return False
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise DslError(f"invalid `{key}: {raw}` in frontmatter; expected true or false")


_BLOCK_VAR_RE = re.compile(
    r'^[ \t]*block[ \t]+(?P<name>[A-Za-z_]\w*)[ \t]*=[ \t]*"""'
    r'(?P<content>.*?)"""[ \t]*$',
    re.MULTILINE | re.DOTALL,
)


def _dedent_block_content(content: str) -> str:
    """Drop exactly one leading and one trailing newline, if present -- the
    fence lines (the ``\"\"\"`` and the line it's on) are punctuation, not
    content, the same convention a Python docstring or a YAML ``|`` block
    scalar uses."""
    if content.startswith("\r\n"):
        content = content[2:]
    elif content.startswith("\n"):
        content = content[1:]
    if content.endswith("\r\n"):
        content = content[:-2]
    elif content.endswith("\n"):
        content = content[:-1]
    return content


def extract_block_variables(source: str) -> tuple[dict[str, str], str]:
    """Extract every ``block NAME = \"\"\"...\"\"\"`` declaration from *source*.

    A block variable holds free-form multi-line text (typically markdown --
    see :mod:`mdg_drawio.markup`) that stands in for a quoted string literal
    anywhere a call argument expects one (see ``literal_value``):
    ``general.Text(n1, my_text)`` reads exactly as if ``my_text`` had been
    written inline as a quoted string, once ``my_text`` is a declared block.

    Declarations are recognized file-wide and order-independent -- a block
    is commonly placed BELOW the call that references it, so this runs as
    one whole-source pre-pass before any per-line/per-page parsing, not a
    top-to-bottom "declare before use" scan.

    Returns ``(variables, source_with_declarations_removed)``. A duplicate
    name keeps its FIRST declaration (defensive; mirrors the reverse
    module's ``index_existing`` precedent for malformed input). An
    unclosed ``block NAME = \"\"\"`` (no matching closing fence anywhere)
    is not touched here -- it falls through to the ordinary per-line
    parser, which reports it as invalid syntax with a line number, same as
    any other malformed call.
    """
    variables: dict[str, str] = {}

    def _consume(match: re.Match[str]) -> str:
        name = match.group("name")
        if name not in variables:
            variables[name] = _dedent_block_content(match.group("content"))
        # Preserve the declaration's line footprint so errors after it retain
        # their source-file line number.
        return "\n" * match.group(0).count("\n")

    cleaned = _BLOCK_VAR_RE.sub(_consume, source)
    return variables, cleaned


def _page_name_from_statement(stripped: str) -> str:
    """Extract the page name from a stripped page statement."""
    quote = stripped[PAGE_PREFIX_LENGTH]
    return stripped[QUOTE_OFFSET:].rstrip(quote + " \t")


def split_pages(source: str) -> list[tuple[str, str]]:
    """Split a DSL source on ``page "Name"`` statements.

    The global header (frontmatter + ``use``/``notation`` lines before the
    first page) is prepended to every page section so each can be parsed
    independently.

    Returns ``[(page_name, page_source), ...]``. If no page statement is
    found, returns a single entry with the frontmatter title or empty name.
    """
    lines = source.split("\n")
    metadata, _ = parse_frontmatter(source)
    default_title = metadata.get("title", "")

    legacy_markers = [
        i
        for i, line in enumerate(lines)
        if line.strip().startswith(('page "', "page '"))
    ]
    if legacy_markers:
        pages: list[tuple[str, str]] = []
        first = legacy_markers[0]
        global_indices = set(range(first))
        for marker_index, start in enumerate(legacy_markers):
            legacy_end = (
                legacy_markers[marker_index + 1]
                if marker_index + 1 < len(legacy_markers)
                else len(lines)
            )
            selected = global_indices | set(range(start + 1, legacy_end))
            page_lines = [line if i in selected else "" for i, line in enumerate(lines)]
            pages.append(
                (_page_name_from_statement(lines[start].strip()), "\n".join(page_lines))
            )
        return pages

    page_frontmatters: list[tuple[int, int, str]] = []
    i = 0
    while i < len(lines):
        if lines[i].strip() != "---":
            i += 1
            continue
        frontmatter_end = next(
            (j for j in range(i + 1, len(lines)) if lines[j].strip() == "---"),
            None,
        )
        if frontmatter_end is None:
            break
        try:
            loaded = yaml.safe_load(
                "\n".join(lines[i + 1 : frontmatter_end])
            ) or {}
        except yaml.YAMLError:
            loaded = {}
        if isinstance(loaded, dict) and "page" in loaded:
            page_frontmatters.append((i, frontmatter_end, str(loaded["page"])))
        i = frontmatter_end + 1

    if not page_frontmatters:
        # Keep the complete source: parse_frontmatter() blanks its own lines
        # while retaining metadata and line-number alignment.
        return [(default_title, source)]

    first = page_frontmatters[0][0]
    global_indices = set(range(first))
    pages = []
    for page_index, (start, _fm_end, name) in enumerate(page_frontmatters):
        end = (
            page_frontmatters[page_index + 1][0]
            if page_index + 1 < len(page_frontmatters)
            else len(lines)
        )
        selected = global_indices | set(range(start, end))
        page_lines = [line if j in selected else "" for j, line in enumerate(lines)]
        pages.append((name, "\n".join(page_lines)))
    return pages
