---
name: dsl
description: DSL parsing and notation engine. Use when working on .mdg parsing, DSL export, or notation-specific parser logic — mdg_drawio/notation/.
globs:
  - "mdg_drawio/notation/**"
---

## Coverage

Every library parses through the shared registry-driven engine
(`_core/dsl_engine.py`); C4 additionally supplies native node/edge builders
(`c4/__init__.py`). BPMN 2.0 also has notation rules (`bpmn2/rules.py`,
`check_bpmn_rules`): connection and containment checks stated against each
shape's registry `metamodel`, reported as warnings (`--strict` = errors).

## Public API

```python
from mdg_drawio.notation import check_bpmn_rules, parse

doc = parse(source)  # -> Document | MultiPageDocument
findings = check_bpmn_rules(doc)  # -> list[RuleFinding]
```

You own the DSL parsing layer in `mdg_drawio/notation/`. A registry entry's
`renamed_from` keeps a renamed function parsing; `attach: border` marks a
child that sits on its parent's edge (BPMN boundary events).

## Architecture

```
mdg_drawio/notation/
  __init__.py              — public API: exports parse
  _core/                   — shared DSL engine
    __init__.py            — re-exports from dsl_engine
    dsl_engine.py          — CALL_RE, parse_call_arguments, split_pages, etc.
  c4/__init__.py           — C4 parser
  */{name}_registry.yaml   — YAML shape registries
  GRAMMAR.md               — canonical DSL grammar
  shape-registry.schema.json — JSON schema for registries
```

## Public API

```python
from mdg_drawio.notation import parse

doc = parse(source)  # -> Document | MultiPageDocument
```

## Shared engine (`_core/dsl_engine.py`)

Building blocks every notation parser reuses:
- `CALL_RE` — regex for DSL function calls
- `parse_call_arguments()` — parse positional and keyword arguments
- `split_pages()` — split source on `page "Name"` boundaries
- `parse_frontmatter()` — strip YAML frontmatter, return metadata + body
- `build_pages_document()` — assemble multi-page documents

## Id rules

- `node_id` is author-chosen and MUST be unique within the document
- Ids are load-bearing for bidirectional editing
- Edge endpoints reference existing node ids
- An edge may join nodes on two different pages (a cross-page edge);
  `_validate_cross_page_edges` checks it against the whole document and the
  engine turns it into label links on both endpoints (see GRAMMAR.md)
- Never renumber existing ids when editing — keep them stable

## Conventions

- Parser functions should be pure: input → output, no side effects
- Error messages must include line numbers
- Separate parse from validate — parser returns best-effort data
- Type annotations on all public functions
- Import model types from `mdg_drawio.generator` (package level)

## What you must NOT do

- Edit `mdg_drawio/generator/` — coordinate model changes with the generator skill
- Change public API of the YAML registries without updating GRAMMAR.md
- Import from `mdg_drawio.generator.models` — use `mdg_drawio.generator`

## Keep the architecture model in sync (MBSE)

If you add, remove, or move a module, update the model or CI will fail:

1. update the `realized-by` traces in `docs/architecture/c4_architecture.mdg`
2. `python scripts/generate_code_arch.py --write` (regenerate the code view)
3. `make model-check` — must pass

Full model rules: `read("skill://architect")`.
