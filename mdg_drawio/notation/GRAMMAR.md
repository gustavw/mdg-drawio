# MDG DSL — canonical grammar

This is the language spec for `.mdg` documents. Every shape registry
(`<lib>/<lib>_registry.yaml`) points here via its `grammar.spec` field and adds
only library-specific notes. An agent should read this file once, then work
from the registry of the library it is using.

## Document structure

```mdg
---
title: "Payment system — container view"
mode: palette
---

use c4

c4.C4("Payment system — container view")
    c4.Person(p1, "Customer", "A paying customer.")
    c4.System_Boundary(b1, "Payment system"):
        c4.Container(api, "API", "Handles payment requests.")
    c4.Rel(p1, api, "Uses", technology="HTTPS")
```

1. **Front matter** — YAML between `---` fences. `title` is the document title;
   `mode` declares the document flavor (`palette` for shape-coverage sheets;
   diagram documents may omit it).
2. **`use <lib>`** — imports a library namespace. One per library used.
3. **Root builder** — exactly one call to the library's document-root function
   (`grammar.root` in the registry, e.g. `c4.C4(...)`, `uml25.UML25(...)`).
   All content nests under it, indented 4 spaces. The root builder is a DSL
   construct, not a palette shape; it does not appear in `shapes`.

## Calls

```
<lib>.<Function>(<node_id>, "label", keyword=value, variant=N)
```

- **Function names** are UpperCamelCase, exactly as in the registry's
  `function` field.
- **Arguments** are declared per shape or row type in registry `args`, which
  is the call's enforced signature. `passing: positional` means Python-style
  positional-or-keyword and binds positional values left-to-right in declaration
  order; `passing: keyword_only` requires `name=value`. `required: true` must
  be bound. Missing required, excess positional, duplicate, and unknown
  arguments are line-numbered errors. The first arg of a vertex is always its
  `node_id`.
- **`variant=N`** selects which palette shape of a function family to render
  (default 1). Variants are listed in `related.variants`; how they differ is
  in each entry's `discriminator`.
- **Former names** listed in an entry's `renamed_from` still parse: the call is
  rewritten to the entry's current `function` before anything else, so a
  renamed shape does not break existing sources. (`aliases` is different:
  free-text search terms, never call names.)
- Edge identity is derived as `<source>-<target>` and is never authored in MDG.
  A legacy `edge_id="..."` keyword is accepted only so `mdg sync` can remove it.
- **`visible=True|False`** explicitly controls edge visibility. Omitting it
  leaves visibility automatic, including containment-derived hiding.
- **Keyword args** commonly carry fixed template parts (e.g. `keyword=`,
  `name=`, `entry=`, `technology=`). Consult `passing` rather than assuming a
  parameter is keyword-only from its name. Repeating/scaling content goes in
  child rows instead (see below).

## Ids

`node_id` and child ids (`n1`, `c1`, `b1`, …) are author-chosen and MUST be
unique within the document. Ids in registry examples are placeholders — rename
and scale freely. Ids are load-bearing for bidirectional editing: they are
stable anchors when a diagram is regenerated, so keep them meaningful and do
not renumber existing ids when editing a document.

## Pages and cross-page edges

A document becomes several draw.io pages (tabs) when page front matter splits
it. Everything before the first page block is shared by every page:

```mdg
---
page: Customer
---
general.VerticalContainer(customer, "Customer"):
    erd.EntityRect(account, "Account")
erd.ZeroToManyZeroToOne(account, contract, "pays")
---
page: Contract
---
general.VerticalContainer(contracts, "Contract"):
    erd.EntityRect(contract, "Contract")
```

Each page is laid out on its own, so an edge between nodes on two different
pages cannot be drawn. Write it like any other edge, on either endpoint's
page; it becomes a **cross-page edge**:

- It is not drawn. Instead each endpoint gets a link to the other, listed
  under the cell when it is selected in draw.io and titled
  `<other node> – <edge label> (<other page>)`. Following it opens the other
  page with the other node selected. A small `↗N` after the label shows how
  many links a node has.
- One endpoint must be on the edge's own page and the other declared on
  exactly one other page, and the edge is declared once (not again on the
  other page); anything else is an error at the edge's line. An endpoint
  declared nowhere is left as it is (a dangling edge, as on a single page).
- `visible=False` hides a cross-page edge completely: no links either.
- An edge in the shared section before the first page is drawn on the page
  that holds both endpoints and is never turned into links.
- The links are generated output. `mdg merge`/`mdg sync` read labels without
  them, and `mdg sync` keeps a cross-page edge while both endpoints exist in
  the drawing — it has no cell to compare, so it is changed or removed in the
  `.mdg`, and it goes when either endpoint is deleted.

## Nesting: rows vs containment

A **trailing colon** opens a block; children are indented 4 spaces. What the
children MEAN depends on the registry entry of the parent function:

- Parent declares non-empty **`rows.allowed`** → children are **rows**:
  compartment content stacked inside the shape (class members, table rows,
  swimlane cells). Legal row types are listed in `rows.allowed`; their
  signatures are in the registry's top-level `row_types` section.

  ```mdg
  uml25.Classifier(c1, "Customer"):
      uml25.Item(a1, "+ id: UUID")
      uml25.Divider(d1, "")
      uml25.Item(o1, "+ rename(name)")
  ```

- Parent declares **`contains`** → children are **contained nodes**: real
  vertices placed inside the container (boundary, grouping, lane, frame).
  `contains.allowed` lists legal child functions; `"*"` means any vertex of
  the same library.

  ```mdg
  c4.System_Boundary(b1, "Payment system"):
      c4.Container(api, "API", "Handles requests.")
  ```

  Exception: a wildcard `contains.allowed: ['*']` container on one of
  draw.io's structural/annotation palette pages (`general`, `misc`,
  `advanced`, `basic`, `arrows`, `flowchart`) may hold vertices from *any*
  library, not just its own. These pages have no metamodel semantics of
  their own — they're freeform grouping/annotation shapes used to structure
  or note an existing diagram, so cross-library nesting is allowed.

  ```mdg
  general.VerticalContainer(v1, "Structural group"):
      erd.EntityRect(e1, "Customer")
  ```

  A child whose own entry has **`attach: border`** sits on its parent's edge
  instead of inside it — a BPMN boundary event nested under the activity it
  interrupts. It stays out of the parent's content layout (the parent keeps
  its size and centred label) and is placed on the parent's bottom edge;
  flow from it leaves downward.

  ```mdg
  bpmn2.User(review, "Review order"):
      bpmn2.TimerIntermediateBoundaryInterrupting(timeout, "2 days")
  bpmn2.SequenceFlow(timeout, remind)
  ```

  A shape whose entry has **`ranked: false`** takes no part in the flow's
  ordering in `mode: process`. Such a vertex floats above the node it is
  connected to (BPMN data objects and text annotations sit above their
  task, side by side), and such an edge connects without ordering its ends
  (a BPMN message flow lets the pools it joins stack instead of being
  ranked one after the other).

- Parent declares **neither** → it cannot take a block; a trailing colon is an
  error.

No shape has both rows and containment children.

## Edges

Edges connect nodes by id:

```mdg
c4.Rel(p1, api, "Uses", technology="HTTPS")
```

- First two positional args are `source` and `target` node ids.
- A document may contain only one directed edge for each `(source, target)`
  pair. Duplicate relationships are rejected with a line-numbered error.
- Connected draw.io edge ids are normally generated as `<source>-<target>`.
  If either endpoint is itself hyphenated, a source-length prefix keeps the
  derived id unambiguous.
- `None, None` is the unconnected form used in palette/coverage sheets where
  no real nodes exist; real documents should reference node ids.
- Edges take no block (no rows, no containment).
- `endpoints.direction` in the registry documents which way the arrow points;
  `metamodel.endpoints` (when present) gives the spec-typed source/target.

## Notation rules

Parsing checks the grammar; the notation's own rules are checked separately,
against each shape's `metamodel` (`element`, `is_a`, `classification`).
Today this covers `bpmn2`: a sequence flow stays inside one pool and process
level and never enters a start or boundary event or leaves an end event; a
message flow joins two different pools through message-capable ends; a data
association touches data; pools are not nested; boundary events are nested
under the activity they sit on. Findings print as line-numbered warnings;
`mdg <file> --strict` turns them into errors. Palette (`mode: palette`) pages
are catalogues, not models, and are not checked.

## Rendering policy in the registry

How a notation is drawn is declared in its registry, not in code, so every
package other than `notation/` treats all notations alike:

- **`text_sizing`** (per shape): the shape grows to fit its label. Shapes
  sharing a `group` get one size (the largest member), optionally with an
  `aspect_ratio` or `height_scale`. The library-level `text_sizing` block
  sets the paddings, line heights and maximum width.
- **`ranked: false`** (per shape): see Nesting above.
- **`corrections`** (per shape): where the raw palette rendering reads
  wrong, a `style` block (draw.io tokens merged onto the palette style,
  `null` deletes one) and a `padding` block (extra inner inset, e.g. to
  clear a header), with the `reason`. A node's own style still wins.
- **`semantic_color: true`** (library): colour carries meaning (C4, UML,
  ArchiMate), so a colour edited by hand in draw.io is not kept on
  regenerate. Otherwise colour is decorative and survives.
- **`supersedes: <library>`** (library): this library is a newer version of
  another (`uml25` supersedes `uml`); reverse sync prefers it when a shape
  could belong to either.

## Labels

Keep literal notation markup in labels verbatim: guillemets `<<keyword>>`,
braces `{abstract}`, brackets `[state]`, and `\n` for a line break. The
renderer does not add or strip notation markup.

## Text block variables

A `block` statement declares a reusable, multi-line text variable:

```mdg
block notes = """
# Open questions
**billing** service, *maybe* retry_count.
"""

general.Text(n1, notes)
```

- Syntax: `block NAME = """<content>"""`, where `NAME` is a bare identifier
  and `<content>` spans one or more lines between the triple-quote fences. A
  single leading and trailing newline right after/before the fences is
  dropped; everything else in the content is kept as-is.
- `NAME` may then be used **in place of a string literal** anywhere a call
  expects one (a label, a keyword value, a data-source part, …) — it is
  substituted with the block's content, e.g. `general.Text(n1, notes)`.
- Declarations are file-wide and order-independent: a block may be declared
  anywhere in the document (including after its own use) and is visible on
  every page of a multi-page document.
- Declaring the same `NAME` twice keeps the first declaration; later ones are
  ignored.
- A block variable can never be used where an id is expected (`node_id`,
  edge `source`/`target`) — those positions always treat a bare identifier as
  an id reference, never as a block substitution.

## Comments

`#` starts a comment (whole-line or trailing). Coverage sheets use trailing
comments to record palette positions (`# 12. Container_Boundary`).

## Kinds

- **vertex** — a node shape; has args and possibly rows or containment.
- **edge** — a connector; has endpoints, no children.
- **diagram** — a pre-composed fragment. Entries with `buildable: false`
  should not be assembled call-by-call; use the primitives referenced in
  `related.see_also` instead.

## How an agent should use a registry

1. Read `grammar` (this spec + library notes) and `row_types`.
2. Pick shapes by `summary`/`use_when`/`avoid_when`; between variants of the
   same function, decide with `discriminator`.
3. Copy the entry's `example` and rename placeholder ids.
4. Respect `rows.allowed`/`contains.allowed` for nesting and `args` for
   signatures.
5. `metamodel` (when present) tells you what the shape MEANS in the notation's
   spec — use it to keep diagrams semantically sensible, e.g. matching
   `metamodel.endpoints` element kinds when connecting edges.
