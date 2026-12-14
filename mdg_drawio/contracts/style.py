"""draw.io style strings -- the one parser and writer every package shares.

A style is ``key=value`` tokens and bare flag tokens (``rounded``, the
``swimlane`` shape shorthand) joined by ``;``. Zero project imports.

Two mapping conventions meet here, and the functions say which they use:

* a *token mapping* (:func:`parse_style`, :func:`format_style`): ``None`` is a
  bare flag token;
* *updates* (:func:`merge_style`): ``None`` deletes the key.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping

StyleValue = str | int | float | None


def parse_style(style: str) -> dict[str, str | None]:
    """Every token of *style* in order: ``key -> value``, a bare flag token
    ``-> None``. Whitespace around tokens is ignored; a repeated key keeps its
    last value, as draw.io does."""
    tokens: dict[str, str | None] = {}
    for part in style.split(";"):
        part = part.strip()
        if not part:
            continue
        key, sep, value = part.partition("=")
        tokens[key.strip()] = value.strip() if sep else None
    return tokens


def style_value(style: str, key: str) -> str | None:
    """The value *style* gives *key*, or ``None`` if absent or a bare flag."""
    return parse_style(style).get(key)


def format_style(tokens: Mapping[str, StyleValue]) -> str:
    """A token mapping as a style string: ``None`` writes a bare flag token.
    Every token ends in ``;``; an empty mapping is ``""``."""
    return "".join(
        f"{key};" if value is None else f"{key}={value};"
        for key, value in tokens.items()
    )


def remove_style_keys(style: str, keys: Collection[str]) -> str:
    """*style* without the tokens named *keys*; every other token is kept
    exactly as written."""
    return ";".join(
        part for part in style.split(";") if part.split("=", 1)[0].strip() not in keys
    )


def merge_style(style: str, updates: Mapping[str, StyleValue]) -> str:
    """*style* with *updates* applied: each key is set to its value, or
    removed when the value is ``None``. Updated keys are removed first and
    re-added at the end, rather than relying on draw.io's last-wins parsing
    of a repeated key."""
    if not updates:
        return style
    kept = remove_style_keys(style, set(updates)).rstrip(";")
    added = [f"{key}={value}" for key, value in updates.items() if value is not None]
    parts = [part for part in (kept, *added) if part]
    return ";".join(parts) + ";" if parts else ""
