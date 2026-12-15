"""Shape-registry loading.

Registries are pre-loaded at startup by ``engine/preload.py`` via
``set_registries`` (defined below). When no pre-loaded data is present
(tests, scripts calling ``parse`` standalone), ``load_registry`` falls back to
reading the YAML from disk.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml

from mdg_drawio.contracts import index_shapes_by_function

NOTATION_DIR = Path(__file__).parent.parent

LIBRARIES = ("archimate3", "bpmn2", "c4", "erd", "general", "uml", "uml25")
# The notation of a page with no ``use <library>`` line.
DEFAULT_LIBRARY = "c4"

# Pre-loaded cache — populated by engine/preload.py at startup.
_registries: dict[str, dict[str, Any]] | None = None


def set_registries(registries: dict[str, dict[str, Any]]) -> None:
    """Store raw registry documents for load_registry().

    Called by ``engine/preload.py`` during startup pre-load.
    """
    global _registries
    _clear_caches()
    _registries = dict(registries)


def reset_registries() -> None:
    """Forget pre-loaded registries: read from disk again (for tests)."""
    global _registries
    _clear_caches()
    _registries = None


def _clear_caches() -> None:
    """Every cache derived from the registries, cleared together."""
    load_registry.cache_clear()
    shapes_by_function.cache_clear()
    function_aliases.cache_clear()


def registry_path(library: str) -> Path:
    if library not in LIBRARIES:
        raise KeyError(f"unknown library {library!r}; expected one of {LIBRARIES}")
    return NOTATION_DIR / library / f"{library}_registry.yaml"


# libyaml's loader reads the registries about seven times faster than the
# pure-Python one and builds the same documents; fall back where PyYAML was
# built without it.
_YamlLoader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_registry(library: str) -> dict[str, Any]:
    """Read and parse a library's registry file (no cache)."""
    path = registry_path(library)
    if not path.exists():
        raise FileNotFoundError(f"registry not found for {library!r}: {path}")
    with open(path, encoding="utf-8") as f:
        doc = yaml.load(f, Loader=_YamlLoader)
    if not isinstance(doc, dict):
        raise ValueError(
            f"registry for {library!r} is not a mapping (got "
            f"{type(doc).__name__}): {path}"
        )
    return doc


@cache
def load_registry(library: str) -> dict[str, Any]:
    """The parsed registry document for a library.

    Uses pre-loaded data when available; falls back to reading the YAML
    file from disk.
    """
    if _registries is not None:
        if library not in _registries:
            raise KeyError(
                f"unknown library {library!r}; expected one of {LIBRARIES}"
            )
        return _registries[library]
    return read_registry(library)


def shapes_by_id(library: str) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in load_registry(library)["shapes"]}


@cache
def shapes_by_function(library: str) -> dict[str, list[dict[str, Any]]]:
    """Function name -> shape entries sorted by variant (cached with the
    registry; callers must not mutate the result).

    Grouping goes through ``contracts.index_shapes_by_function``, the declared
    single source for the ``{function: [entries]}`` transformation; only the
    variant ordering (which callers here rely on to pick the canonical entry)
    is added on top.
    """
    out = index_shapes_by_function(load_registry(library)["shapes"])
    for entries in out.values():
        entries.sort(key=lambda s: int(s["variant"]))
    return out


@cache
def function_aliases(library: str) -> dict[str, str]:
    """Former name -> canonical function name, from each ``renamed_from`` list.

    A renamed function lists its former names there so existing ``.mdg``
    sources keep parsing (``aliases`` is different: free-text search terms).
    The engine rewrites a former name to the canonical one before any lookup,
    so styles and ids always use the canonical spelling.
    """
    out: dict[str, str] = {}
    for shape in load_registry(library)["shapes"]:
        for alias in shape.get("renamed_from") or []:
            out[str(alias)] = str(shape["function"])
    return out
