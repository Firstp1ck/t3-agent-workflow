# Live state v2 integration interface

Standalone native lifecycle/report observations extend this interface through
optional source-health and per-agent provenance fields; see
[local-reports-v1.md](local-reports-v1.md). The T3 observation adapter and strict
marker resolution contract below remain unchanged.

W3 advances the existing `/api/state` atomically with its in-memory assembled
consumer. There is no v1 route or compatibility response. The retained
`index.html` is read only by an already-running old process; new servers never
read it. Startup flags, `/`, `/index.html`, `/api/theme`, `/health`, loopback
binding, exact Host/Origin/Tailscale policy and service entrypoints are unchanged.

## Fixed process inputs

`monitor.StateSampler(database, userdata, *, catalog=None, source_id="t3-local",
source_bindings=None, project_bindings=None, ...)` owns a shared lazy sampler.
It does not write or discover configuration. A null catalog loads the bundled
Firstpick snapshot only; production `main()` loads a validated activated generation after Landlock and
passes its fixed catalog and bindings to both sampler and assembler. An absent
default config uses the bundled example. Existing invalid config fails closed.
See [configuration-v1.md](configuration-v1.md) for selection and recovery.

- `source_bindings` is `{sourceId: {rootDefault?, childDefault?}}`.
- `project_bindings` is `{(sourceId, opaqueProjectId): {rootDefault?, childDefault?}}`.
- Missing fields inherit. Explicit null disables. Project fields override source
  fields, then enabled bundled Firstpick root/child compatibility defaults.
- All non-null values are validated full catalog references. Invalid sources,
  invalid opaque project IDs or missing binding targets fail construction.
- `sampler.catalog`, `.source_id`, `.catalog_revision` and `.resolver` expose the
  fixed inputs for assembly and diagnosis. Replace the process for a new catalog.
- `MonitorServer(port, sampler, theme, page=None, *, ...)` serves fixed bytes.
  With no page it assembles from `sampler.catalog`; a supplied page must come
  from that same catalog. It extracts the actual meta policy and adds HTTP's
  `frame-ancestors 'none'`. No index path argument remains.

The portable `assemble_page(..., mode="live")` now includes live CSS, shell,
controller and a pristine reference-mode document for offline sharing. Both final
script composition and escaping precede CSP hashing. Its existing 6 MiB gate
covers this complete live document, including the offline reference. The configuration CLI validates live assembly as well as reference export before
activating a catalog.
Reference exports still make no network calls and contain no runtime state,
configuration, source paths or wallpaper.

## Observation and resolution ownership

`adapters.t3.read_snapshot(connection) -> Snapshot` returns bounded normalized
observations. Its internal `_steps` is a complete inspected current-run plan,
never browser data. `PlanObservation.availability` is `absent`, `inspected` or
`unreadable`. Empty valid arrays are inspected. Any malformed, oversized or
uninspectable newest payload is unreadable, including duplicate JSON keys and
non-finite JSON values. Earlier plans never replace that row.

`monitor.read_snapshot(connection, resolver, source_id="t3-local") -> Snapshot`
converts those observations to wire records and removes `_steps`.
`EvidenceResolver(catalog, *, source_bindings=None, project_bindings=None)` does
no I/O. Its `resolve(source_id, project_id, lineage_kind, availability, steps)`
returns `workflow`, `reportedProgress` and `diagnostics`. It recognizes all
`[workflow:` attempts before lookup; malformed attempts win over ambiguity.
It checks syntactic target conflicts before lookup, and only an unmarked absent
or inspected plan can use bindings. The legacy alias table is explicit, including
case-sensitive `Explore -> explore`. Legacy unknown roles do not become aliases
when a similarly named definition exists.

The resolver maps observed plan statuses `completed` to `finished`, `running`,
`in_progress`, `inProgress` and `active` to `ongoing`, and preserves `pending`,
`queued`, `waiting`, `blocked`, `failed`, `interrupted`, `cancelled` and `skipped`.
`canceled` is an alias of `cancelled`; existing normalized `finished` and `ongoing`
values are accepted too. Other status strings resolve to `unknown` and remain
neutral. These mappings are supported observations, not a universal capability
claim for every provider. The CLI doctor distinguishes fixture support from
actual structured-plan/marker observation.

## Wire shape and bounds

The envelope adds `schemaVersion: 2`, `catalogRevision` and `source.id` to the
existing connection/source facts. Each agent has these fields:

```text
id, parentId, lineageKind, projectId, runId, runtimeRole,
title, project, provider, providerLabel, model,
status, runtimeStatus, executionState, activity, reason, createdAt, updatedAt,
snoozedUntil, settledOverride,
planAvailability, runImpact, workflow, reportedProgress, diagnostics,
taskPlan, previewTruncated
```

`createdAt` is the immutable thread creation timestamp or native delegate start
timestamp, or null when unavailable. Older v2 responses may omit it; the browser
sorts those records last with a stable identity tie-breaker. Roots and each
parent's children sort newest first, independently of activity and wire order.

`snoozedUntil` is the observed T3 wake timestamp or null. Older v2 responses and
standalone reports may omit it. The adapter reads T3's thread payload fields or
dedicated snooze columns when present; absent fields read as null. Pending
current-run requests and completions after the snooze expose the
thread for attention. The browser derives expiry from the wake time on each
poll, including unchanged snapshots. Snooze is a visibility setting and never
overwrites execution state or step evidence.

`settledOverride` is the observed T3 thread organization value (`settled`,
`active` or null), read from its optional column or payload. Older responses and
standalone sessions can omit it. Only `settled` places a family in Settled; run
completion never implies settlement. A future snooze takes precedence, then
settlement, then working family activity. Other unsettled sessions stay visible
in the main list above the shelves, with their own execution badge.

`runtimeRole` is always null. `lineageKind` is `root`, `fork` or `subagent`,
independent of a visible parent. Raw project/run IDs are opaque and source-scoped.
Agent identity is `source:thread:raw` or `source:subagent:raw`. Split only the first
two colons. Source IDs use the catalog's delimiter-free grammar; raw IDs have
1–200 Unicode scalar values and may contain colons. Reject controls, line
separators and unpaired surrogates. The longest full ID is 242 code points and
442 UTF-16 units. Runtime display text is sanitized before UTF-8 serialization.

`workflow` has `resolution`, `requestedRef`, `resolvedRef`, with the six resolution
values in the architecture plan. Resolved references are pinned. No role,
current-step text, single current node or duplicated current-node array is sent.
The browser derives every queued/ongoing/waiting/blocked/failed/interrupted position in workflow
node declaration order and offers one locate action per node.

`executionState` is the normalized state of that agent's own selected execution:
`pending`, `queued`, `ongoing`, `waiting`, `blocked`, `finished`, `failed`,
`interrupted`, `cancelled`, `skipped`, or `unknown`. `status` retains the existing
family/activity classification (`ongoing`, `blocked`, `finished`, `failed`, or
`unknown`). Propagating child activity can change `status` but never
`executionState`. A current-run pending runtime request makes the execution
Waiting; unrelated or settled-run requests do not. The bundled client accepts a
missing `executionState` from an older v2 sample and falls back to `status`.
For a completed execution whose family `status` remains active, the sidebar and
selected-agent badge show Waiting until the active descendants settle. This
uses propagated family activity, including children outside the display budget.
The own-run lifecycle in the facts, reported step states and `runImpact` retain
their observed values; waiting for children does not recolor completed steps.

`reportedProgress` retains up to all 256 node observations, including neutral
pending/unknown. Conflicting duplicate states omit only that node. `runImpact`
is null, `waiting`, `blocked`, `failed`, `interrupted` or `cancelled`, derived only
from that selected run's own state or current-run scoped runtime request. Merged
delegation status and family activity propagation never set it. The renderer
overlays only reported ongoing/waiting/blocked nodes with the impact's color and
badge, without changing the reported map or completed nodes. Shared states,
symbols and dark/light palettes are defined in `states.py` and embedded in the
assembled renderer options. Sidebar rows and guidance use those same definitions.

Diagnostics contain at most four objects. `code` is one of `plan-unreadable`,
`invalid-marker`, `ambiguous-marker`, `missing-target`, `unknown-node`,
`unknown-status`, `conflicting-status`. Optional `node` is a valid bounded node
identifier; optional `ref` is a bounded syntactic requested reference. No prompt,
exception, transcript, result or filesystem path is copied into a diagnostic.

The live client derives a yellow tracking notice from these diagnostics,
`planAvailability`, run identity, workflow resolution, catalog/connection state,
and missing reports for diagram nodes of kind `step`. No additional inferred
workflow state is persisted. A missing report cannot prove that the agent did
not follow the workflow or that a branch was unused. Valid pending/skipped
reports are tracked even though their styling is neutral.

Records are at most 32 KiB of compact UTF-8 JSON. Only `taskPlan` previews yield
to this budget: at most 25 steps, each at most 240 characters, then fewer steps
when needed. `previewTruncated` explicitly identifies clipping by step count or
record byte budget. All evidence is resolved first from the full bounded source
plan. Mandatory fields must fit alone or sampling fails explicitly. The envelope
is bounded by construction below 512 KiB; 400 records plus that envelope remain
below 14 MiB and the unchanged 16 MiB HTTP ceiling. Maximum-size SQLite-to-HTTP
and browser fixtures exercise these bounds.

## Client lifetime

Agent selection, root-group and Previous agents expansion, open facts and shared guidance survive
unrelated polls. Completed and other inactive unsettled sessions remain visible
in the main inbox above the shelves. Working, Settled and Snoozed are independent disclosures pinned
to the bottom of the sidebar. Working is expanded by default; Settled and Snoozed
start collapsed. Expanded lists scroll
inside their own groups, leaving the headings accessible. Their expansion
and the selected agent persist when a family changes activity; polling never
switches groups or selects a different agent solely because its status changed.
The sidebar contains roots only. The selected agent's Lineage card lists active
direct children and a collapsed Previous agents disclosure for inactive children.
Selecting a child opens its own lineage; removal falls back to the nearest
surviving ancestor. Children with an unavailable parent remain accessible in a
separate Unlinked agents disclosure, without inventing a parent relationship.
Parent links, breadcrumbs and pack-driven delegation child links use opaque
identities and resolved references. Polling preserves list scroll and keyboard
focus, opening history when a focused active child moves there.

Every new run clears colors. Only the same selected agent's absent/inspected
unmarked new run may hold its previous explicit diagram uncolored, with a
waiting banner. Switching agent, explicit failure, unreadability, missing target
or catalog mismatch ends the hold. A catalog mismatch disables diagram evidence
and asks for reload. Unknown workflow states keep facts and child links usable.

Polling has one finite request at a time per endpoint, bounded response reads,
backoff, hidden-page pause and immediate visible-page resume. Stale connection
failures preserve the last good facts; an unavailable database has no snapshot.
Theme colors and appearance are applied, while the legacy raster background
field is ignored. The main view and sidebar have plain backgrounds; wallpaper
Blob URLs are never created. The HTTP page never serializes its live DOM into an export.
