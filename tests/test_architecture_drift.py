"""Drift guards: patterns the architecture refactor removed must not return.

Each test names one kind of drift seen in this codebase and fails when it
reappears. Where some existing code is a deliberate exception, it is listed
in an allowlist with the reason; the allowlist is a ratchet -- an entry that
no longer matches anything fails the test, so it is removed as soon as the
code it excused is gone.

- Notation knowledge (``"erd.RowKey"``, ``"bpmn2"``) lives in notation/ and
  its registries; layout, generator and engine read it through injected
  registry data.
- draw.io style strings are tokenised only by ``contracts/style.py``.
- A ``Node.extra``/``Edge.extra`` key that two packages share is a named
  contracts constant, so the producer and consumer cannot drift apart.
- No two functions have the same body (copy-paste duplicates).
- Large modules may not grow; split them instead.
"""

from __future__ import annotations

import ast
import hashlib
import re
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

PACKAGE_DIR = Path(__file__).parent.parent / "mdg_drawio"

_LIBRARIES = ("archimate3", "bpmn2", "c4", "erd", "general", "uml", "uml25")
_LIBRARY_RE = "|".join(_LIBRARIES)
# A qualified notation type such as "erd.RowKey" or "bpmn2.Task".
_NOTATION_TYPE_RE = re.compile(rf"^({_LIBRARY_RE})\.[A-Za-z]")


def _modules() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        rel = path.relative_to(PACKAGE_DIR).as_posix()
        if rel.startswith("generated_data/"):
            continue
        yield rel, ast.parse(path.read_text(encoding="utf-8"))


def _package(rel: str) -> str:
    return rel.split("/", 1)[0] if "/" in rel else rel


def _string(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


# ---------------------------------------------------------------------------
# Notation knowledge stays in notation/
# ---------------------------------------------------------------------------

# Only notation/ names notations; everything else gets registry data.
_NOTATION_AWARE_PACKAGES = frozenset({"notation"})


def _notation_literals() -> set[str]:
    found: set[str] = set()
    for rel, tree in _modules():
        if _package(rel) in _NOTATION_AWARE_PACKAGES:
            continue
        for node in ast.walk(tree):
            value = _string(node)
            if value is not None and (
                _NOTATION_TYPE_RE.match(value) or value in _LIBRARIES
            ):
                found.add(f"{rel}: {value!r}")
    return found


def test_only_notation_names_notations() -> None:
    """Notation-specific behaviour is declared in the registry (``ranked``,
    ``text_sizing``, ``semantic_color``, ``supersedes``, row templates) and
    reaches every other package as
    data. A hard-coded ``"erd.RowKey"`` or ``"bpmn2"`` elsewhere
    means a notation rule leaked out of notation/: declare it in the
    registry schema instead."""
    found = _notation_literals()
    assert not found, (
        "notation knowledge outside notation/ -- move it into the registry:\n  "
        + "\n  ".join(sorted(found))
    )


_DATA_SUFFIXES = frozenset({".yaml", ".yml", ".json", ".toml"})


def test_notation_data_files_live_in_notation() -> None:
    """Per-notation data (registries, corrections, sizing) lives under
    notation/ -- a config file elsewhere that names shapes, as
    generator/style_overrides.yaml once did, is notation policy outside the
    registry. generated_data/ is the build output of notation's palettes."""
    misplaced = sorted(
        path.relative_to(PACKAGE_DIR).as_posix()
        for path in PACKAGE_DIR.rglob("*")
        if path.suffix in _DATA_SUFFIXES
        and path.relative_to(PACKAGE_DIR).parts[0]
        not in {"notation", "generated_data"}
    )
    assert not misplaced, (
        "data files outside notation/ -- declare it in the registry: "
        f"{misplaced}"
    )


# ---------------------------------------------------------------------------
# One style tokeniser
# ---------------------------------------------------------------------------

_STYLE_SPLIT_ALLOWED = frozenset(
    {
        "contracts/style.py",  # the tokeniser
        # Fingerprint identity: normalises a style for palette matching,
        # where token order and duplicates matter differently.
        "notation/_core/normalize.py",
    }
)


def _style_splits() -> set[str]:
    found: set[str] = set()
    for rel, tree in _modules():
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"split", "rsplit", "partition"}
                and node.args
                and _string(node.args[0]) == ";"
            ):
                found.add(rel)
    return found


def test_style_strings_are_tokenised_in_one_place() -> None:
    """Parse draw.io styles with ``parse_style``/``merge_style``/
    ``format_style`` from contracts, not a local ``split(";")``. Five private
    tokenisers once disagreed on bare flags and duplicate keys."""
    found = _style_splits()
    assert found <= _STYLE_SPLIT_ALLOWED, (
        "ad-hoc style tokenising -- use mdg_drawio.contracts.parse_style:\n  "
        + "\n  ".join(sorted(found - _STYLE_SPLIT_ALLOWED))
    )
    stale = _STYLE_SPLIT_ALLOWED - found
    assert not stale, f"remove stale allowlist entries: {sorted(stale)}"


# ---------------------------------------------------------------------------
# Shared extra keys are named
# ---------------------------------------------------------------------------


def _is_extra(node: ast.AST) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == "extra"


def _literal_extra_keys() -> dict[str, set[str]]:
    """Literal ``x.extra[...]``/``x.extra.get(...)`` keys -> packages using them."""
    packages: dict[str, set[str]] = defaultdict(set)
    for rel, tree in _modules():
        for node in ast.walk(tree):
            key = None
            if isinstance(node, ast.Subscript) and _is_extra(node.value):
                key = _string(node.slice)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"get", "setdefault", "pop"}
                and _is_extra(node.func.value)
                and node.args
            ):
                key = _string(node.args[0])
            if key is not None:
                packages[key].add(_package(rel))
    return packages


def test_extra_keys_shared_across_packages_are_contracts_constants() -> None:
    """``Node.extra`` is an untyped side channel. A key one package writes and
    another reads must be a named constant in contracts (``CHILD_LAYOUT_KEY``,
    ``ROW_KEY_EXTRA``, ...), so a rename on one side cannot silently break
    the other."""
    shared = {
        key: sorted(packages)
        for key, packages in _literal_extra_keys().items()
        if len(packages) > 1
    }
    assert not shared, (
        "literal extra keys used by several packages -- add a contracts "
        f"constant for each: {shared}"
    )


# ---------------------------------------------------------------------------
# No copy-paste duplicates
# ---------------------------------------------------------------------------

_MIN_DUPLICATE_STATEMENTS = 5

# Functions allowed to share a body shape, with the reason.
_DUPLICATE_ALLOWED = frozenset(
    {
        # Deliberate mirrors (forced exit vs forced entry): same elbow
        # geometry, opposite ends, documented as a pair.
        frozenset(
            {
                "layout/layered.py:_minimal_bend_route",
                "layout/layered.py:_minimal_bend_entry_route",
            }
        ),
    }
)


class _Anonymise(ast.NodeTransformer):
    """Erase identifiers so renamed copies hash alike."""

    def visit_Name(self, node: ast.Name) -> ast.AST:
        return ast.Name(id="_", ctx=node.ctx)

    def visit_arg(self, node: ast.arg) -> ast.AST:
        return ast.arg(arg="_", annotation=node.annotation)


def _body_fingerprint(func: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    body = list(func.body)
    if body and isinstance(body[0], ast.Expr) and _string(body[0].value) is not None:
        body = body[1:]  # docstring
    module = ast.Module(body=body, type_ignores=[])
    statements = sum(isinstance(node, ast.stmt) for node in ast.walk(module))
    if statements < _MIN_DUPLICATE_STATEMENTS:
        return None
    copy = ast.parse(ast.unparse(module))
    dumped = ast.dump(_Anonymise().visit(copy))
    return hashlib.sha1(dumped.encode()).hexdigest()


def _duplicate_groups() -> set[frozenset[str]]:
    by_body: dict[str, set[str]] = defaultdict(set)
    for rel, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                fingerprint = _body_fingerprint(node)
                if fingerprint is not None:
                    by_body[fingerprint].add(f"{rel}:{node.name}")
    return {frozenset(names) for names in by_body.values() if len(names) > 1}


def test_no_duplicate_function_bodies() -> None:
    """Two functions with the same body (identifiers aside) are one helper
    written twice; put it where both callers can import it."""
    groups = _duplicate_groups()
    new = groups - _DUPLICATE_ALLOWED
    assert not new, "duplicate function bodies -- share one helper:\n  " + (
        "\n  ".join(" == ".join(sorted(group)) for group in new)
    )
    stale = _DUPLICATE_ALLOWED - groups
    assert not stale, f"remove stale allowlist entries: {stale}"


# ---------------------------------------------------------------------------
# Module size ratchet
# ---------------------------------------------------------------------------

_MAX_MODULE_LINES = 800

# Modules already over the limit, at their current size. They may shrink,
# not grow; lower the number when one shrinks, drop it when it fits.
_OVERSIZED_MODULES = {
    "generator/generator.py": 1055,
    "layout/_container_layout.py": 1343,
    "layout/layered.py": 802,
    "notation/_core/dsl_engine.py": 1522,
    "reverse/merge.py": 1600,
}


def test_modules_do_not_grow_past_their_budget() -> None:
    """A module over ``_MAX_MODULE_LINES`` collects unrelated concerns; give a
    new concern its own module (and its own Component in the model)."""
    over: list[str] = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        rel = path.relative_to(PACKAGE_DIR).as_posix()
        if rel.startswith("generated_data/"):
            continue
        lines = len(path.read_text(encoding="utf-8").splitlines())
        budget = _OVERSIZED_MODULES.get(rel, _MAX_MODULE_LINES)
        if lines > budget:
            over.append(f"{rel}: {lines} lines > {budget}")
        elif rel in _OVERSIZED_MODULES and lines < budget:
            over.append(f"{rel}: shrank to {lines}; lower its budget to {lines}")
    assert not over, "module size budget:\n  " + "\n  ".join(over)
