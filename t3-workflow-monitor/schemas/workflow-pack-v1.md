# Workflow pack v1 interface

`workflow-pack.schema.json` describes the supported JSON structure. `catalog.py`
is authoritative for UTF-8 document limits, unique JSON keys, graph semantics and
catalog references. Neither one imports remote schemas or executes pack content.
The schema's `$id` names this version; it is not a network dependency.

## Reading and validation

- `parse_pack(raw: str | bytes) -> ValidationResult` validates a UTF-8 JSON
  document, including its original byte length. `load_pack(path)` reads at most
  1 MiB plus one byte and calls it. File I/O errors remain ordinary `OSError`s.
- `validate_structure(pack)` checks known fields, types, Unicode, sizes and the
  rich vocabulary. It deliberately does not establish graph/reference validity.
- `validate_pack(pack) -> ValidationResult` also checks scoped identities,
  reachability, endpoints, guides, phases, checklists and references. The result
  contains a detached `pack`, sorted `unresolved` external workflow references,
  and sorted `warnings`. An unresolved draft is not catalog-valid.
- `ValidationError` is a `ValueError` with `code` and bounded `path`. The message
  is bounded and does not repeat arbitrary input. It reports the first error.
- `canonical_bytes(pack)` gives UTF-8 JSON with sorted object keys, no spaces,
  literal Unicode and no non-finite numbers. Call it after validation. It does
  not perform HTML escaping and is not an HTML embedding function.
- `Catalog(packs, active_versions={packId: version})` validates 0–16 enabled
  pack versions, their aggregate normalized JSON size and all cross-pack
  targets. It owns detached definitions and exposes copies through `packs`,
  `digests` and `active_versions`. Digest keys are `packId@version`; values are
  SHA-256 hex of the canonical pack bytes.
- `Catalog.require_workflow('pack[@version]/workflow')` returns a detached
  workflow or raises `ValidationError`. An unpinned target requires an explicit
  active version. No version is selected from a title, role or declaration order.
- `Catalog.validate_bindings({rootDefault?, childDefault?})` checks effective
  bindings with full catalog references. `None` disables a binding; absent fields
  remain absent. This module does not merge precedence or activate suggestions.
- `validate_source_id(value)` accepts only `[a-z][a-z0-9-]{0,31}`. Opaque runtime
  IDs, legacy marker aliases, progress and source/project configuration belong to
  the evidence and configuration modules.

## Ordered content and references

Pack fields are `schemaVersion: 1`, `id`, `version`, `title`, `workflows` and
optional `suggestedBindings`. Versions have three decimal components, each zero
or 1–5 digits without a leading zero. All definition IDs use the source-ID grammar.

Workflow required fields are `id`, `title`, `entryNode`, `starterBrief`, `guides`,
`nodes` and `edges`. Optional arrays are `phases`, `panels`, `references` and
`checklistSections`; `description` is optional. A missing array means empty.
Array declaration order is significant. Guide object key order is not a checklist
order: checklist sections explicitly declare their ordered `guideIds`.

Guides are keyed by guide ID and contain `title`, `takeaway`, `checks: string[]`,
`output`, `prompt` and optional `displayLabel` and `details: Block[]`. Shared guide
IDs avoid duplicating guidance across decision nodes. Checklist labels use
`displayLabel` when present; a generic renderer may otherwise use their section
position. `checklistSections` contain `id`, `title`, ordered `guideIds` and optional
`introduction`. Keep introductions and labels when copying/exporting Markdown.

References are workflow-scoped and have `id`, `label`, optional `description`, and
one of these shapes:

```json
{"id":"source","kind":"external","label":"Public source","url":"https://example.org/path"}
{"id":"child","kind":"workflow","label":"Research","workflowId":"research"}
{"id":"other","kind":"workflow","label":"Other process","packId":"library","version":"1.2.0","workflowId":"review"}
```

An omitted `packId` means the containing pack. An omitted version for that pack
means the containing snapshot, rather than its currently active sibling version.
For another pack, an omitted version means that pack's active version. Explicit
versions must be enabled. An unavailable external target is disclosed in a draft
and rejected by catalog construction. Same-snapshot missing workflows fail draft
validation immediately.

External URLs use the schema's bounded HTTPS grammar: an ASCII DNS/IPv4 host,
optional port 1–65535, and optional path/query/fragment. Credentials, whitespace,
backslashes, controls and other schemes are forbidden. IPv6 literals and Unicode
hostnames are not in v1's URL vocabulary; use an ASCII DNS name. URLs are never
fetched during validation. Warning codes `private-reference:workflow/ref` identify
obvious private/loopback IPs, single-label/localhost/local hosts and `.ts.net`
names. This is a sharing heuristic, not a guarantee that every hostname is public.

Suggested root/child bindings are `null`, a same-snapshot workflow ID, or
`pack[@version]/workflow`. They are inert data until `cli.py configure --use-suggestions PACK` selects and
copies them into effective local configuration. Catalog validation still checks their targets.

## Rich blocks

Inline runs have `type: text | emphasis | code` and `text`, or
`type: reference`, `refId` and `text`. The reference's URL/target comes from the
reference table; the run's text is its contextual label. Runs contain no children.

Blocks have one of these shapes:

```json
{"type":"paragraph","runs":[{"type":"text","text":"A note."}],"tone":"source"}
{"type":"list","ordered":true,"items":[{"blocks":[]}]}
{"type":"routes","items":[{"label":"Research","blocks":[]}]}
{"type":"choices","items":[{"label":"Proceed","blocks":[]}]}
{"type":"code","text":"Literal code or a copyable example."}
{"type":"references","title":"Sources","refIds":["source"]}
```

Paragraph tone defaults to `normal`. Lists default to unordered. A reference-list
block displays each reference label and optional description in declaration order.
Top-level blocks are level 1; item blocks increment the level, up to level 3.
Empty item blocks are allowed. Do not interpret text or code as HTML or execute it.

Panels contain `id`, `title`, `blocks` and optional `placement`. Placement is
`workflow` by default, `guidance` inside every selected guide's detail content, or
`both`. This lets the same generic renderer preserve per-guide role boundary,
evidence, source and runtime notes without Firstpick-specific code.

## Graph presentation

Nodes have `id`, `kind: start | step | decision | branch | end`, `label` and
optional `caption`, `guideId`, `phase`, `layout` and `delegation`.
`layout` contains optional logical `rank: 0..1024` and relative `column: 0..1`.
Ranks are integral JSON numbers, so `1` and `1.0` both satisfy the authoring schema.
An absent hint means automatic layout. No field contains a pixel coordinate or
executable layout expression.

Edges have `from`, `to`, optional `label`, `compactLabel`, and
`route: direct | side-left | side-right | merge`. `direct` is the default hint.
Phases contain `id`, `label` and a color token from `context`, `execute`, `verify`,
`review`, `neutral`. A renderer computes actual colors and coordinates.

Delegation contains `referenceIds` pointing only to typed workflow references and
optional `instructions`. It offers navigation/guidance and never launches a child.
All nodes must be reachable from `entryNode`. Joins, branches, self-edges and retry
cycles are allowed. Graph topology never implies execution or progress.

## Bounds and remaining integration

The pack limit is 1 MiB UTF-8 JSON, 32 workflows, 256 nodes and 1,024 edges per
workflow. Most text is at most 16,384 Unicode scalar values; titles for panels,
phases, references and nodes are at most 512. IDs are at most 32 ASCII characters,
versions 17, binding references 83 and URLs 2,048. The schema lists every smaller
array/string bound. Unpaired surrogates and C0/C1 controls other than tab, CR and
LF are rejected. Boolean values do not satisfy numeric fields.

Catalog size is at most 3 MiB for the canonical JSON array of enabled packs.
The assembler/activation path must additionally enforce the 6 MiB assembled-page
limit after safe escaping. This module does not implement snapshots, activation,
configuration writes, compatibility diffs, HTML assembly, live evidence or UI.

The dev-only schema parity test requires `jsonschema==4.26.0` from
`requirements-schema-dev.txt`. The preservation test uses Node only to decode the
trusted old HTML data literals and run its existing checklist formatter; the
catalog and extraction helper require only Python's standard library. W2 retains the original
HTMLs with pinned SHA-256 provenance under `tests/packs/oracles/`. Preservation
tests read those fixed sources after reference regeneration. See
`reference-renderer-v1.md` for the shared renderer and assembly interfaces.
