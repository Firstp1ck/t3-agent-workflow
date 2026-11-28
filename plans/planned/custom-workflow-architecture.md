# Custom workflows: reconciled architecture proposal

Status: resumed at the user's request after the W3 pause. W1, W2 and W3 are implemented and accepted by the parent within their stage contracts. W4 setup/recovery is implemented and accepted within its stage contract; integrated implementation reviews and the final report remain pending, so the feature is incomplete. No service restart, deployment, push or merge occurred. Execution evidence and the resume boundary are recorded below.

## Outcome and scope

A user can ask their agent to configure this visualizer for their own process without editing application code. The agent creates a validated workflow pack, registers it locally, and supplies reporting instructions to the agents doing the work.

Firstpick's current workflow remains a complete, working example through the same engine as custom workflows. Preserve the main diagram and review branch, eleven role workflows, rich guidance and public references, reusable briefs, copy/checklist actions, child navigation, desktop bubbles, mobile sheets and existing progress markers. Visual and interaction equivalence is required; exact pixel coordinates are not. Do not retain a second Firstpick-specific renderer.

The product has two modes. Reference mode displays a workflow without activity and exports one offline HTML file. Live mode overlays observed state from a supported runtime. The initial live adapter remains T3 on Linux. Portable definitions and browser exports do not imply that every provider, harness or server OS supports live step tracking.

This release excludes a scheduler, workflow enforcement, graphical editor, hosted accounts, marketplace, HTTP event ingestion, MCP server, cross-turn execution history and a plugin framework.

## Shared architecture

| Component | Owns | Boundary |
| --- | --- | --- |
| Workflow pack | Graphs, guidance, prompts, references and presentation hints. | Data only; no code, permissions, filesystem reads or remote imports. |
| Local configuration | Enabled snapshots, active versions, source IDs and effective project/default bindings. | Private by default; never embedded in an export. |
| Configuration CLI | Validation, activation, immutable snapshots, generated reporting instructions and rollback. | The only configuration writer. |
| Catalog loader | Read-only validation of activated content and a fixed catalog for this server process. | Does not write a digest ledger or discover checkouts. |
| Runtime adapter | Normalized current-run observations and source provenance. | Does not select diagrams from titles or prompts. |
| Evidence resolver | Strict marker resolution, conflicts, diagnostics and run-impact attribution. | Does not infer completed nodes or execute edges. |
| Shared renderer | Graph drawing, reference selection, status display, details and copy actions. | No SQL or provider storage knowledge. |
| Page assembler | Build the live page and offline file from shared CSS, JS and structured content. | Standard-library Python; no JavaScript toolchain for a clone or packaged installation. |

Adapters supply observations; the catalog supplies definitions; the resolver relates them; the browser displays the result. Reference mode uses the catalog without observations. Keep these as cohesive modules in this repository, not independently deployed services.

## Pack contract and full example preservation

Use JSON for authoring. Publish a versioned JSON Schema for editor/agent help. The standard-library Python validator is authoritative for supported fields, graph semantics and activation. Check the authoring schema and Python structural validation against the same accepted/rejected fixtures using a pinned development-only schema validator. Schema checks do not replace graph-semantic validation. Do not implement a general JSON Schema interpreter or an independent JavaScript pack validator.

A pack contains `schemaVersion`, `id`, `version`, `title`, optional `suggestedBindings`, and `workflows`. Suggested bindings are inert until the CLI copies selected suggestions into local configuration. They never compete with effective local bindings at runtime.

A workflow contains:

| Field | Meaning |
| --- | --- |
| `id`, `title`, `description`, `entryNode` | Identity and reference-view introduction. |
| `starterBrief` | Copyable task/assignment brief. |
| `guides` | Shared guides keyed by stable guide ID. |
| `nodes`, `edges` | The actual graph, without any fixed number of role steps. |
| `phases` | Labeled groups using an allowlisted theme color token. |
| `panels` | Titled structured blocks for permission notes, evidence and other explanatory material. |
| `references` | Public source links and typed internal workflow references. |
| `checklistSections` | Ordered headings, optional introduction text and guide IDs for export without repeating shared guides for every decision node. |

A node has `id`, `kind`, `label`, optional `caption`, `guideId`, `phase`, `delegation` and layout hints. Kinds are `start`, `step`, `decision`, `branch` and `end`. Multiple nodes may share a guide. An edge names `from`, `to`, optional `label`, `compactLabel` and a route hint. Cycles and joins are graph structure, not scheduling instructions. A delegation hint shows child links; it does not launch children or grant fanout.

Guides contain a title, takeaway, checks, output, prompt, optional `displayLabel` and optional `details` blocks. Checklist sections preserve their introduction text, declaration order and guide display labels, including R1 through R7. Compare generated Markdown with the existing routing instructions and labels during extraction. Use a small structured text vocabulary: paragraphs, ordered/unordered lists, route lists, labeled choices, code blocks and reference lists. Inline runs support text, emphasis, inline code and reference IDs. This preserves the current main templates without accepting arbitrary HTML. Limit nesting to three levels. Put policy and source explanations in these blocks rather than hardcoding them into the renderer.

The Python validator rejects duplicate workflow IDs within a pack, duplicate node IDs within a workflow, and duplicate IDs within each guide/reference/phase namespace. Entry nodes, edge endpoints, node guides/phases, checklist guides, inline references, internal workflow references and suggested/effective bindings must refer to existing definitions in their declared scope. Every node must be reachable from the entry node; unreachable nodes are rejected with their IDs. Cycles and joins are allowed, including the worked review-to-prototype retry cycle. Reject dangling edges and duplicate nodes as independent fixtures. Cross-pack bindings and references are checked against the enabled catalog at activation; a standalone draft check reports unresolved external references explicitly rather than pretending to validate the catalog.

A minimal proposed pack is:

```json
{
  "schemaVersion": 1,
  "id": "my-process",
  "version": "1.0.0",
  "title": "My delivery process",
  "suggestedBindings": {"rootDefault": "delivery", "childDefault": null},
  "workflows": [{
    "id": "delivery",
    "title": "Deliver a change",
    "entryNode": "understand",
    "starterBrief": "State the outcome, scope and acceptance checks.",
    "guides": {
      "understand": {"title": "Understand", "takeaway": "Agree on the result.", "checks": ["Read project instructions."], "output": "Acceptance criteria.", "prompt": "Define the scope and acceptance criteria."},
      "implement": {"title": "Implement", "takeaway": "Keep the change focused.", "checks": ["Preserve existing work."], "output": "A reviewable change.", "prompt": "Implement the agreed scope."},
      "verify": {"title": "Verify", "takeaway": "Check the observable result.", "checks": ["Report actual checks and gaps."], "output": "A verified deliverable.", "prompt": "Verify and deliver the requested result."}
    },
    "nodes": [
      {"id": "understand", "kind": "step", "label": "Understand", "guideId": "understand"},
      {"id": "implement", "kind": "step", "label": "Implement", "guideId": "implement"},
      {"id": "verify", "kind": "step", "label": "Verify and deliver", "guideId": "verify"}
    ],
    "edges": [{"from": "understand", "to": "implement"}, {"from": "implement", "to": "verify"}],
    "checklistSections": [{"title": "Deliver the change", "guideIds": ["understand", "implement", "verify"]}]
  }]
}
```

The richer optional fields above are part of the contract even though this minimal example does not need them. Extract Firstpick with 12 views, 134 nodes, 15 shared main guides, 88 role guides, all starter briefs, the three main checklist sections, all guidance/reference content and delegation hints. The baseline includes 82 literal GitHub href anchors in each existing HTML file, plus 36 role-reference entries in its embedded JSON. Preserve the reference sets as well as counts; repeated links are not distinct sources.

## Responsive graphs

Keep the existing SVG/HTML approach. Automatic layout is the default. Optional hints use a logical `rank` and a relative `column` from 0 to 1; edge route hints are `direct`, `side-left`, `side-right` and `merge`. The renderer computes positions from the current graph viewport. Do not require users to calculate desktop pixel coordinates or provide executable layout functions.

The extracted Firstpick graph uses those same declarative hints. Phase labels, shortened edge labels and shared join routes come from data. On narrow screens, a wide custom graph can scroll inside its own diagram viewport. The page itself must not overflow; text remains readable and touch targets are at least 44 px. Desktop bubbles are clamped to the visible graph viewport. Mobile keeps focused sheets, scrollable content, swipe dismissal, Close and Escape.

Prefer a small built-in layout based on the existing renderer, but do not assume a new hand-written algorithm covers the supported graphs. Before selecting the implementation, test Firstpick and an independent process with long labels, a branch, three parallel steps, a join and a retry edge. A bundled pinned layout dependency is an option only if the simpler approach fails these checks. Either choice must remain offline and fit the assembled-page budget.

## Stable identity and activated snapshots

Keep provider, optional runtime role, workflow identity and parent/child lineage separate.

New markers normally use stable IDs:

```text
[workflow:my-process/delivery/implement] Implement input checks
```

Optional exact version pinning is available:

```text
[workflow:my-process@1.0.0/delivery/implement] Implement input checks
```

Pack/workflow/node IDs match `[a-z][a-z0-9-]{0,31}`. Versions are three decimal components, each one to five digits with no leading zero except `0`. Reject a marker longer than 128 ASCII characters. Legacy two-component markers retain their current grammar, including `Explore`, through an explicit Firstpick alias table. Map legacy `Explore` explicitly to the lowercase `explore` workflow while preserving its displayed label. Legacy markers never address a custom pack accidentally.

An unversioned marker tracks the configured active version of that pack. A pinned marker resolves only the named enabled version. This is an intentional trade-off: unversioned markers avoid rewriting agent instructions after compatible edits; pins provide exact-version attribution. Stable node IDs must keep their meaning. A changed meaning needs a new ID, not reuse of an old ID for a different step.

Activation is immutable, while drafts can change freely. The CLI copies the validated pack into a content-addressed snapshot, records `(packId, version, digest)` in configuration, and rejects different content under an already registered version. A compatible wording/link edit gets a patch version; the agent can perform that manifest change without rewriting unversioned marker instructions. Removed/renamed workflow or node IDs require a major version and an explicit migration warning. The compatibility check compares with the previously active snapshot. Semantic reuse of an ID cannot be proven automatically; the setup diff must make label/meaning changes reviewable.

Only one version per pack is the unversioned active target. Additional enabled versions support explicit pins. The version/digest registry is part of CLI-owned configuration and retains every activated identity even after disabling a version or rolling back. Rollback restores previous effective bindings and enabled snapshots while retaining that registry, so an old version name cannot be reused with different bytes. The server reads snapshots and verifies hashes; it never writes the ledger. A new draft does not change a running catalog. Old snapshots keep rollback reproducible; garbage collection is outside this release.

## Strict resolution and honest evidence

Carry `planAvailability` across the adapter boundary as `absent`, `inspected` or `unreadable`. `absent` means no current-run plan row; an explicitly empty valid steps array is `inspected`. An oversized payload, malformed JSON, invalid steps shape, or an uninspectable step is `unreadable`. Never use an older plan or partially inspected steps as replacement evidence. Preserve the bounded source-read limit. An unreadable plan resolves to `none` with a bounded `plan-unreadable` diagnostic, clears all progress, and suppresses both configured defaults and held diagrams. Only absent or fully inspected plans can proceed to marker/default resolution.

Parse marker tokens before catalog lookup. Even an unknown or malformed marker is evidence of an attempted explicit selection, not permission to fall back silently.

1. If any `[workflow:` token is malformed, return `invalid-marker` with no progress or default diagram.
2. Mixing legacy and new marker formats in one run returns `ambiguous-marker`. Multiple distinct targets, including unavailable targets, do the same. A step with multiple markers is also ambiguous. Compare the syntactic pack/version/workflow tuple before lookup: mixing pinned and unpinned targets is ambiguous even if they currently resolve to the same version. No conflicting target is discarded before this check.
3. A single target missing from the enabled catalog returns `unresolved-marker` and a bounded requested reference. Do not display the root/child default instead.
4. A known target returns `explicit-marker`. Unknown node IDs produce diagnostics and are omitted; valid non-conflicting nodes can still show evidence. Duplicate conflicting states for a known node leave that node neutral.
5. Only an absent or successfully inspected plan with no marker attempts can use an explicit local binding or default reference guide, otherwise `none`. Defaults never supply colors.

The UI has explicit invalid/ambiguous/unresolved/none states. Keep agent facts, blocking reasons and child navigation usable while hiding the unresolved diagram. Diagnostics use bounded codes and identifiers, not copied prompt text.

Use one plan entry per node ID and update it in place, including retries. Each new run reports the full relevant plan again. Plans and colors never carry across runs. Edges, agent completion and elapsed time do not imply progress.

The resolver preserves `reportedProgress`. A current-run blocked/failed lifecycle adds a separate `runImpact` overlay scoped to that agent's reported ongoing nodes. The UI shows those cards red with wording such as "Run blocked; this step was reported active". It does not assert that every parallel task individually failed. Completed/pending/unknown nodes and other agents are unaffected. This reconciles the red status requirement with the absence of a runtime-to-plan-node causal link.

Current positions are plural: derive all ongoing/blocked/failed node IDs from the reported map in workflow declaration order. Show a locate action for each. Do not repeat these IDs or step labels in the wire payload. A completed turn does not complete the workflow; pending nodes remain neutral. Interrupted/cancelled or otherwise unrecognized lifecycles do not manufacture failed steps; distinguish their runtime badge from the last reported plan state.

On a new run without markers, clear colors immediately. For the same currently selected agent, the client may keep its last explicitly selected diagram as an uncolored reference with "Waiting for current-run markers". Keep an open guidance bubble usable. This is temporary view state, not cross-turn evidence. A new explicit marker target, different agent, catalog change or missing definition ends that hold. A fresh page with no prior selection uses configured defaults. Unresolved explicit markers always take precedence over a held diagram.

## T3 observations and project bindings

The adapter emits `sourceId`, opaque raw agent identity, `parentId`, `lineageKind`, opaque project ID, run ID, provider/model, current lifecycle/reason, `planAvailability` and structured plan observations. Preserve `lineageKind` separately from visible ancestry: an active orphan subagent can have `parentId: null` while remaining a subagent for default selection. Forks are independent roots even when forked from a child.

In the initial T3 adapter, `runtimeRole` is null and independent role binding is unsupported. The current role comes from workflow markers, not a verified runtime role source. Display the resolved workflow title; the Firstpick alias table preserves existing role labels. Agents map their assignment roles to marker instructions in their briefs. Do not infer runtime roles from titles or provider names or silently generate inert role bindings.

Effective bindings belong only to local configuration. A source can have root/child defaults, and project overrides are keyed by `(sourceId, projectId)`, using opaque IDs already read by T3. Never match a project title, process working directory or filesystem prefix. A project pack is active only after explicit CLI registration; no workspace crawling or `workspace_root` export is needed. Subagents inherit their observed project key, not the parent's current workflow.

Configuration precedence is CLI-selected configuration file over the normal user configuration path. Within that file, a per-project entry wins over source defaults, then the bundled compatibility defaults. A missing binding field inherits; explicit null disables that default. An explicit marker overrides all bindings, subject to the strict failure rules above. A project override can explicitly disable the bundled guide.

Keep the selected run's own lifecycle and pending requests separate from family activity propagation. Derive runImpact only from that run's failure or its own scoped blocking request, never from an active or failed child, or a parent family badge. Keep T3's read-only SQLite access, Landlock restriction, bounded lazy shared sampling, child-title privacy, sanitized errors and HTTP/Tailscale boundaries. `doctor` distinguishes runtime connectivity, observable structured plans, reported plan-status vocabulary and actual live marker verification. Provider capability values can be tested, observed or unknown; do not invent a universal status vocabulary. No transcripts, prompts or child results are needed.

## State, page assembly and transport bounds

Keep `/api/state`, advancing its payload to schema version 2 with the updated page. There is no extra v1 route/window: the only identified old consumer is an already-open bundled page, which safely rejects a new schema until reload. Preserve persisted marker aliases and existing launch/service paths. Document this reload requirement explicitly.

Assemble the live page in memory from shared sources and the validated fixed catalog. Embed the catalog and its revision in the page; state responses carry that revision. On mismatch after restart, stop applying progress and show "Workflow definitions changed; reload this page". A reload gets the matching catalog. Do not add a dynamic catalog refresh protocol, automatic reload loop or general static-file route.

The schema-v2 record includes the following fields, in addition to the existing bounded lifecycle/display fields:

```json
{
  "id": "t3-local:thread:thread-42",
  "parentId": null,
  "lineageKind": "subagent",
  "projectId": "project-7",
  "runId": "run-8",
  "runtimeRole": null,
  "workflow": {
    "resolution": "explicit-marker",
    "requestedRef": "my-process/delivery",
    "resolvedRef": "my-process@1.0.0/delivery"
  },
  "reportedProgress": {"understand": "finished", "implement": "ongoing"},
  "runImpact": null,
  "diagnostics": []
}
```

The catalog owns definition digests, avoiding a repeated hash per agent. `resolution` is one of `explicit-marker`, `reference-binding`, `none`, `invalid-marker`, `ambiguous-marker`, `unresolved-marker`. `runImpact` is null, `blocked` or `failed`, with the current-run meaning above. Diagnostics have stable codes and bounded arguments. Source IDs must match `[a-z][a-z0-9-]{0,31}` at registration and loading; colons are forbidden in them. `sourceId` is recovered from the first ID segment; project and run IDs are source-scoped. Raw IDs can contain colons: only the first two separators delimit source and identity kind. Identity fixtures reject source `lab:thread:b` while accepting source `lab` with raw thread ID `b:thread:c`.

Initial budgets, to be enforced and independently tested:

- Pack: at most 1 MiB UTF-8 JSON; 32 workflows; 256 nodes and 1,024 edges per workflow.
- Enabled catalog: at most 16 pack versions and 3 MiB normalized JSON. A valid enabled configuration must also assemble into the existing 6 MiB page limit after safe escaping. Individual valid packs do not guarantee that every combination fits; activation checks the aggregate.
- IDs: source ID matches the delimiter-free grammar above, at most 32 ASCII characters; opaque raw runtime ID is at most 200 Unicode code points. `source:subagent:raw` is at most 242 code points and 442 UTF-16 code units. Python and JavaScript enforce the same complete bounds.
- State: retain 400-agent and 80-root selection limits and the 16 MiB UTF-8 response ceiling. Each agent record has a 32 KiB serialized ceiling; the envelope is at most 512 KiB. Together they fit below a 14 MiB state target, leaving transport headroom.
- Preserve all valid node progress within that record budget. Do not duplicate current-node lists. Diagnostics are at most four entries per agent with short allowlisted codes and bounded identifier arguments. Task-plan previews remain at most 25 steps of at most 240 characters, shortened further when needed to meet the record byte budget. Mark preview truncation explicitly. Compute evidence from the complete bounded source plan before shortening its preview.

The maximum mandatory identity/progress/diagnostic fields must fit 32 KiB by construction, with an exhaustive serialized-size fixture. Only display previews are trimmed. If that constructor guarantee fails, it is a release blocker, not a reason to silently drop progress. Existing family truncation and source limits remain explicit. Invalid Unicode cannot crash serialization: reject malformed pack strings, reject invalid IDs, and sanitize runtime display text at normalization.

The parent's round-1 probe measured 10,723,907 bytes for the existing worst-case fixture, 18,903,107 bytes with the naive proposed map plus duplicated current-node list, and 15,312,307 bytes after removing that duplicate list alone. These are fixture measurements against current code plus constructed fields, not proof that schema v2 is implemented. The final v2 constructors need their own 400-agent boundary test.

## Agent-led setup and recoverable configuration

Default private configuration is `$XDG_CONFIG_HOME/t3-agent-workflow/config.json`, or `~/.config/t3-agent-workflow/config.json` when XDG is unset. A user can choose another explicit path. Shared drafts can live at `.agent-workflow/pack.json`; local source paths and registrations remain outside the shared pack. Projects are registered by source/project ID, not discovered from the server's checkout.

The proposed CLI is `python3 -B t3-workflow-monitor/cli.py` with these responsibilities:

| Command | Behavior |
| --- | --- |
| `validate` | Read-only draft/config validation, compatibility diff and export-size checks. |
| `configure` | Explicitly activate packs and write selected bindings/configuration; produce deterministic reporting instructions and an exact change summary. |
| `configure --rollback` | Atomically restore the previous effective configuration and its still-present snapshots, retaining the version/digest registry. Do not overwrite global/project policies. |
| `doctor` | Read-only capability diagnosis; fixture smoke checks use a separate ephemeral port and disposable data, never the live database or port 8876. |
| `export` | Write the selected self-contained reference HTML to an explicit output path. |

Serving remains `./t3-workflow-monitor/start.sh` or the existing direct `monitor.py` service entrypoint. Do not add a second `serve` command. These new CLI commands are a proposal, not commands available today.

`configure` takes an exclusive configuration-directory lock. It validates before writing, writes new content-addressed pack/instruction files through temporary files and atomic rename, saves a previous-generation configuration, then atomically replaces the active configuration pointer last. Hash-check existing content-addressed files instead of overwriting them. An interruption leaves the previous or new complete generation usable; extra unreferenced snapshots are harmless. Reject a corrupt previous-generation snapshot rather than pretending rollback succeeded. The read-only server verifies the selected generation and cannot repair it by writing.

The setup agent should:

1. Read the repository setup guide, selected project instructions and user-provided process sources. Do not scan private session history or the entire home directory.
2. Draft stable workflow/node IDs, map assignment roles to explicit workflow markers in child briefs, and record actual policy rather than inventing a process. Keep the Firstpick example available.
3. Validate and show the reference preview. Review meaningful graph/identity changes and private references. Register the selected source/project bindings only within the setup authorization.
4. Generate short reporting instructions: one marker per step, one entry per node updated in place, full plan each run, allowed statuses for the current provider, and reporting instructions included in each child assignment. Add only scoped references to existing project policy files; do not replace them.
5. Test preview behavior with fixtures separately from live tracking. If a monitor already runs on 8876, reuse it for diagnosis. Explain when configuration requires a checked restart; never kill or replace another process as a port-collision workaround. Autostart, system service installation and remote access remain opt-in.
6. Return the URL, changed files, rollback command, preview result, runtime connection result and whether real structured-plan markers were verified. A passing fixture is not live verification.

Rollback restores this tool's configuration, not arbitrary agent-instruction edits. The setup agent must separately preserve and report any project-file changes. Instructions remain advisory: the visualizer cannot force a harness to load a file or an agent to follow it.

A future copyable request is:

> Set up this visualizer for this project using my applicable instructions. Keep the Firstpick example working. Create and validate my workflow pack, register its local bindings, and supply the reporting instructions my agents and subagents need. Preserve my policies. Verify preview and runtime capabilities separately. Do not enable autostart or remote access unless I ask.

## Safe sharing and platform limits

Export embeds only the selected pack, shared renderer and portable theme. No sessions, source paths, runtime configuration or local T3 wallpaper are included. Keep one offline HTML file with no fetch/import/CDN requirement. Python safely escapes embedded JSON, including HTML-significant characters and Unicode separators. Add an offline CSP meta tag that prohibits network connections, frames and external code; live HTTP headers remain the authority for the served page.

Validate links in Python and again at the browser rendering boundary. External references use HTTPS; internal references are typed workflow links resolved against the enabled/exported catalog. Reject `javascript:`, `file:`, custom schemes and raw HTML. Copy prompts as text only. Warn before sharing references that appear local/private, including loopback/private IPs and `.ts.net` names; heuristic warnings are not a guarantee that every hostname is public. Show pack origin metadata without leaking its filesystem path to remote clients. Do not automatically fetch links or expose local files through HTTP.

The live process applies Landlock before catalog reads, database opens and HTTP serving. Assembly reads local sources and produces bytes in memory; configuration/export writes happen in the separate CLI. Keep exact-origin Tailscale controls. Live Windows/macOS server support waits for tested equivalent protections. Their browsers can use authorized remote Linux monitors, and reference exports stay portable.

## Repository and migration

Keep the existing entrypoints and test locations. Suggested additions are all under `t3-workflow-monitor/`:

```text
monitor.py                     existing server/service entrypoint
start.sh                       existing launcher
catalog.py, evidence.py        definitions and evidence ownership
cli.py, assemble.py            setup/export and shared page assembly
adapters/t3.py                 extracted T3 observation logic
schemas/workflow-pack.schema.json
examples/firstpick/pack.json    full working example
examples/minimal/pack.json      genuinely different small example
web/                           shared renderer, controllers and styles
tests/packs/                   valid/invalid and worked graph fixtures
```

Keep the root `agent-workflow.html` as the generated Firstpick reference download. Preserve the service example's direct monitor.py path and all documented startup flags. Update the ignore allowlist, publication scope and test discovery when adding files. Regeneration checks compare the generated artifact with the tracked artifact; they do not require preserving today's old HTML bytes after an intentional migration.

| Stage | Change | Acceptance evidence |
| --- | --- | --- |
| 1 | Specify the rich pack vocabulary and extract Firstpick. | All views, guides, sources, briefs, review branches, checklist grouping and child links survive. No Firstpick-only drawing functions remain in the target renderer. |
| 2 | Feed the shared renderer from arbitrary pack graphs and assemble both modes. | Firstpick desktop/mobile visual and interaction equivalence; independent branch/parallel/join/retry fixture; export works under `file://`. |
| 3 | Add strict resolution, plural evidence, orphan lineage and schema-v2 state. | Missing/mixed markers never fall through, role support is honest, parent/child isolation holds, run resets clear colors without unnecessary view changes, and v2 maximum payload/ID bounds pass. |
| 4 | Deliver validate/configure/rollback/instructions/doctor/export behavior. | A fresh agent configures a different workflow without application edits; repeated setup and interrupted activation preserve recoverability; port-collision smoke tests leave live services alone. |
| 5 | Publish setup and capability documentation. | Existing startup/services and marker aliases work; tracked exports reproduce; private config is excluded; original runtime/security checks and new cross-contract checks pass. |

One worked acceptance case is: triage, parallel research/prototype/docs, a join, review with a return edge to prototype, then delivery, with research delegated to a child. Check different source/project bindings, a child whose parent is archived, multiple active steps, blocked/failed run overlays, a missing pinned version, a malformed/mixed plan and a new turn with no plan yet. Independently specify expected results before implementing resolver/renderer tests.

Implementation is complex feature work because it changes rendering, state contracts, persisted configuration and migration behavior. Apply the feature workflow before implementation. A layout implementation and development-only schema-validator package/version remain implementation spike decisions; no user-facing process, identity, failure, activation or packaging contract depends on leaving them undefined.

The review provenance, each finding's disposition and exact parent checks are recorded in `handoffs/custom-workflow-review-reconciliation.md`. The original proposal snapshot and both independent round-1 reports are preserved there. Opus's review was recovered before a quota failure. Neon's round-two attempt produced no report because its quota was exhausted. Astra's final report is `handoffs/custom-workflow-astra-final-review.md`. Its HOLD is retained as the historical reviewer result; the parent reproduced and corrected AF-01 through AF-04 and cleared the start gate without another architecture review.

## Implementation execution and acceptance

Integration owner: the parent Codex agent. Feature class: complex, because rendering, the runtime API, persisted configuration and migration change together. The user authorized implementation after one final Astra architecture pass. Architecture review is now finished; implementation acceptance still requires actual evidence.

Use a dedicated feature branch and T3-prepared isolated worker checkouts when available. T3's No project binding prevents local delegation into a different registered project's worktree. Workers therefore run sequentially in the existing feature-branch checkout. W3 must leave the legacy index.html byte-identical because the old running process reads it on requests; new server code assembles its schema-2 page in memory instead. No running process is restarted. Retain that file only for this identified old-process consumer until a separately authorized rollout can retire it. New production rendering has one generic engine. One writer owns the checkout at a time. No worker edits this plan or spawns children. Each worker loads code-quality, records actual commands/results and omissions, and returns a unique handoff. The user explicitly selected Sol implementation workers after Claude became unavailable; use the discovered Codex Sol model at high reasoning and do not retry Claude.

| Workstream | Depends on | Ownership and deliverables | Acceptance | Handoff |
| --- | --- | --- | --- | --- |
| W1 Pack foundation | Corrected architecture gate | `catalog.py`, authoring schema, full Firstpick and minimal packs, extraction/validation fixtures and their tests; narrow ignore-allowlist additions. Existing HTML/server stay unchanged. | Validate both examples; reject invalid identities/references/graphs/unsafe content; preserve all Firstpick guidance, checklist introductions/labels and public-reference sets against the independent existing HTML baseline. Check schema/validator parity with a pinned development-only validator. | `handoffs/custom-workflow-w1.md` |
| W2 Shared reference renderer | Integrated W1 | `web/`, `assemble.py`, offline export entrypoint and renderer tests. Generate root reference HTML from Firstpick through the generic path. | Render Firstpick and an independent branch/parallel/join/retry graph; verify desktop/mobile screenshots and interactions, copy/checklist parity, focused mobile sheets, file-URL export, CSP, safe links/escaping and page-size bounds. | `handoffs/custom-workflow-w2.md` |
| W3 Live evidence and API | Integrated W1/W2 | `evidence.py`, `adapters/t3.py`, monitor/controller integration and boundary tests. | Schema 2, strict resolution and unreadable-plan behavior; parallel/current-run attribution; legacy aliases; orphan/fork/source identity; parent-first navigation; 400-agent byte/Unicode ceilings; existing privacy, Landlock and HTTP/Tailscale protections. No live-userdata tests. | `handoffs/custom-workflow-w3.md` |
| W4 Agent setup and recovery | Integrated W1/W2/W3 | `cli.py`, local immutable activation/configuration, instruction generation, setup/capability docs and end-to-end tests. Reuse W2 export logic. | Configure a genuinely different workflow without app edits; repeat/interrupted setup and rollback preserve registry and effective configuration; source/project overrides; doctor uses ephemeral fixtures and respects occupied ports; no global-policy overwrite. | `handoffs/custom-workflow-w4.md` |

Workers run sequentially. The parent inspects and integrates each result, updates this execution record, and commits the accepted stage before preparing the next worker checkout. W1 is independently verifiable without changing the old page. W2 reference export is independently verifiable while the deployed live page remains old. W3 atomically switches the live state schema and its bundled consumer; do not publish a mixed pair. W4 completes setup/recovery. This sequence supplies at least two meaningful implementation-worker outcomes.

Run tests, lint, packaging and dependency installation through `~/.local/bin/t3-build`. Prefer existing tests and real temporary SQLite fixtures. Record a baseline before changing production boundaries, then run affected tests per stage and the integrated backend/browser suites before final review. Specify expected results from the independent worked case before implementing resolver assertions. Do not weaken legacy security or privacy checks to accommodate the migration. Current production data and services are forbidden test targets.

After integration, obtain two fresh-context implementation reviews against this contract, subject to the user's two-round limit and verified finding dispositions. These assess implemented behavior; they do not reopen the architecture gate. Use available authorized reviewer models and record quota/provider limitations. The parent verifies all findings, fixes accepted small issues directly where appropriate, and revalidates them. Completion requires integrated validation, both review outputs, dispositions, and a self-contained report at [reports/custom-workflows.html](../../reports/custom-workflows.html). The report links back here. Do not mark the feature complete while these artifacts or evidence are missing.

Rollback before deployment is code-only: retain the old running service and original assets until integration is accepted. Later configuration rollback restores the prior effective generation while preserving the permanent version/digest registry. Do not delete snapshots or replace user-authored policy files. API schema changes require old tabs to reload. Publication, merging, service restart and new autostart/remote configuration are outside this implementation authorization.

Progress on 28 November 2026: AF-01 through AF-04 accepted and corrected in the contracts. W1's first attempt failed before model execution because T3 tried to provision a worktree from the No project root at `/home/firstpick/.t3/scratch`, which has no VCS driver. Terminal task status, clean Git status and the sole worktree confirm no implementation writes. The repository is not registered as a separate T3 project. The parent approved one W1 retry in the existing clean `feat/custom-workflow-packs` checkout with sole-writer ownership and the same forbidden deployed files. That Opus attempt also failed before implementation, with Claude's weekly limit resetting 29 November at 19:00 Europe/Zurich. The user then explicitly authorized Sol workers. The native worker-role launch was unavailable without starting a child; the authorized Sol run used T3 background delegation.

W1 is integrated at `6281fe918111c152418e4a34ffd630535ec7c8d3`. Parent inspected the commit, validator, schema interface, tests and preservation evidence; independently reran 18 catalog checks and seven extraction checks, all passing. Original HTMLs, monitor.py and start.sh are byte-identical to the W1 base. The worker recorded 134/134 backend tests passing on its final tree. The development-only validator is pinned to installed `jsonschema==4.26.0`; production remains stdlib-only. The full pack contains 12 views/134 nodes, all guide/template/checklist/reference content, and a different minimal pack. See `handoffs/custom-workflow-w1.md` for exact interfaces and evidence. This accepts W1, not the full feature or runtime behavior.

W2 is integrated at `a0faa85faeae327a1d8bcf471b682f771b116212`. Parent inspected the assembly API, layout/renderer, original hash provenance and desktop/main/custom-graph/mobile-sheet screenshots. Eight assembly checks and 43 reference browser checks passed in parent verification. Original guide/template/brief/checklist/reference oracles are retained as fixed public test fixtures, so the tests do not compare regenerated output with itself. The documented `verify_standalone_ui.py` command is retargeted to the shared reference suite, preserving that caller while removing obsolete static-template assertions. The worker recorded 142 Python tests and 80 unchanged-live browser checks passing. The generated reference is 274,179 bytes and reproducible; the small built-in layout passed the Firstpick and independent branch/parallel/join/retry spike without a new runtime dependency. Live index.html, monitor.py, start.sh and services remain unchanged.

W3 provisioning: parent registered the existing repository as a T3 project, `mcp:5d53f09e-bfba-4450-af1b-d9d88e15a8ae`, with no scripts or automatic actions. T3 then rejected the attempted local project override before creating a child: "A local task runs in this thread's project." Registering the repository did not move this conversation. That attempt created no worktree or implementation. Parent inspected the old server: its Python code remains loaded and each page request reads index.html; it has no source reload mechanism. The corrected W3 contract uses one sequential writer, leaves that index file unchanged, and makes a newly started server use in-memory generic assembly. The old index is intentionally retained only for the known running v1 consumer, not used by the new server or export path. No new v1 API route/window is introduced. Removing that temporary asset belongs to authorized rollout after the old process stops.

W3 is integrated at `fa2c75b05ea3e9611b8a37a8bb7d4d8074814458`. Parent inspected the resolver, adapter/server boundaries, schema-v2 interface, worked-case tests and desktop/mobile screenshots. Parent reran the complete backend suite: 155 tests passed in 41.410 seconds. Parent also reran all 35 assembled-live browser checks, including strict marker failures, unreadable-plan default suppression, parallel own-run impact, parent/child selection, catalog mismatch, stale/unavailable recovery, hidden polling, theme Blob cleanup and maximum Unicode identities. The worker separately recorded 43/43 reference-browser checks. The maximum SQLite-to-HTTP response measured 12,878,588 UTF-8 bytes; all 400 agents and 256 node observations per maximum record were retained. Largest observed record was 32,354 bytes; conservative mandatory fields measured 17,971 bytes. The browser rendered all 400 expanded rows and the selected 256-node workflow in the maximum fixture. These are fixture results, not live-userdata verification or independent implementation review.

The parent verified legacy index.html, start.sh, the service example and generated reference HTML are unchanged from the W3 base. No running service was restarted, no actual T3 userdata/config was accessed, and no deployment or publication occurred. W3's new server would assemble schema 2 on a future authorized launch; the current old process was left alone. Screenshots were inspected and displayed for desktop parallel progress, mobile agent ancestry and blocked mobile guidance. The reusable W4 input interfaces are documented in `t3-workflow-monitor/schemas/live-state-v2.md`; see `handoffs/custom-workflow-w3.md` only for detailed evidence.

## Pause and resume boundary

The user instructed: "when the step is finished, update plans accordingly and stop work". W3 finished, its bounded parent verification completed, and work stopped at commit `83bcf0b`. No W4 worker or new reviewer was launched during that pause. The user subsequently instructed "continue where you left off", resuming the remaining implementation and acceptance work with the previously selected Sol workers.

| Stage | Current state |
| --- | --- |
| W1 Pack foundation | Implemented and parent-accepted, `6281fe9`. |
| W2 Shared reference renderer/export | Implemented and parent-accepted, `a0faa85`, with the documented test runner retargeted afterward. |
| W3 Live evidence/API | Implemented and parent-accepted, `fa2c75b`; source-only, not deployed. |
| W4 Agent setup/recovery | Accepted at `e0d3869`; parent reran 28 configuration/recovery tests and nine configured-browser checks. |
| Integrated reviews, final report and feature acceptance | Starting; full feature remains incomplete. |

The resumed implementation stage is W4: immutable activation/configuration and registry, rollback, generated reporting instructions, validate/configure/doctor/export CLI, setup/capability documentation and recovery tests. Reuse the fixed Catalog/StateSampler binding interfaces and assemble/export functions; do not introduce another renderer or infer runtime roles. W4 must validate the full live-page size as well as reference export, and keep configuration reads after Landlock while CLI writes remain separate. Then run integrated acceptance checks, the required implementation reviews and the final report. Existing README promises about setup and schema remain migration work for W4. Service restart, retirement of the old running-process asset, installation, push and merge still require their own authorization.

## W4 acceptance and integrated review boundary

W4 is integrated at `e0d3869e28c09b1fee513e04e08dca9a0d31fa4e`. Parent inspected configuration loading/publication, the CLI, monitor startup ordering, immutable registry and rollback contracts, recovery tests, source selection and setup documentation. Parent reran all 28 configuration tests (24.561 s) and nine configured-browser checks successfully. The latter activate an independently specified custom graph through the CLI, start a disposable Landlock monitor, verify real SQLite-to-browser parallel colors and mobile guidance, and open its exported HTML directly. Parent inspected and displayed desktop and mobile screenshots; fresh captures are under `.runtime/custom-workflow-parent-w4/`. The worker's complete integrated run passed 183 backend, 43 reference-browser, 35 live-browser and nine configured-browser checks.

All W4 changes remain within its ownership boundary. The legacy live index, generated reference, launch script, service example and media are unchanged. No real userdata, private default configuration, existing process, autostart or remote access settings were used or changed. Registry validation at the 4096-entry historical limit and physical power-loss recovery are unverified; process interruption and concurrent writers are tested. Non-Linux authoring is reasoned from portable imports, not executed on those operating systems.

Implementation review round 1 will use fresh-context Astra for immutable configuration/recovery and setup boundaries, and Sol for the generic renderer, catalog/evidence contracts and integration. They review the implemented contract, not a reopened architecture proposal. Both run through Codex; Claude remains unavailable from the recorded quota failures. Reviewers are read-only except their separate ignored handoff reports. Parent retains sole ownership of fixes, plans and acceptance.

## Implementation review round 1 progress

The parent integrated check at `747bedf` passed all 183 backend tests (74.179 s), 43 reference-browser checks and 35 live-browser checks. Documentation links resolve. The retained legacy index, start script, service example and published media match the pre-feature base. A README prerequisite gap was corrected: schema-parity tests need the pinned development dependency; serving and authoring remain stdlib-only.

Astra A-R1 found one concurrency defect: the CLI released the writer lock and then reloaded the active pointer for its instructions path, potentially mixing two successful publications. Accepted. Parent reproduced failures for first configure, no-op configure and rollback after a legal interleaved writer. Publication now returns a coherent generation/instructions pair itself. The three cases pass after the fix; all 29 configuration tests pass (39.918 s). Astra's documentation ambiguity about explicit-missing draft validation is also accepted and clarified without changing behavior. The detailed disposition ledger is `handoffs/custom-workflow-implementation-dispositions.md`. Astra A-R2 independently verified both accepted items at `6ec733e`, passed all 29 configuration tests (60.721 s), and found no fix regression. A1 and A2 are closed. Sol's round-one integration review and final integrated acceptance remain pending.

## Renderer review corrections

Sol S-R1 found two normal-path CSS defects; both accepted. S1: selection specificity concealed progress and own-run impact colors while guidance was open. S2: a universal neutral fallback defeated declared phase tokens. Parent added computed-style checks before fixing: seven reference checks and five live checks failed, while unphased fallback remained a passing control. Status/impact selectors now match selection specificity and win by source order; only `.phase-neutral` supplies the fallback. No data or runtime contract changed. The canonical assembler regenerated the standalone reference (274,171 bytes), preserving example content and the legacy live index.

Parent reran 51 reference-browser checks, 40 live-browser checks and eight assembly tests successfully. Checked screenshots include Firstpick phase styling, red selected desktop guidance and mobile blocked guidance. The backend run after A1 and before these style changes passed 184 tests (68.016 s). Sol's final R2 must verify only S1/S2 corrections, generated-reference consistency and their regressions. Astra A1/A2 remain closed by its independent R2.

Unrelated working-tree additions to README, ignore rules and simplified-reference assets appeared during acceptance. Parent preserved them and stages only owned feature/fix/plan paths; they are outside this implementation review scope.

## Final implementation checks

At application candidate `dd23f22`, the parent reran the complete backend suite after both CLI and CSS corrections: **184/184 passed in 70.858 s**. All **51 reference-browser**, **40 live-browser**, **9 configured-browser** and **8 focused assembly** checks passed against these application contents. Browser fixtures exercised actual rendered colors, configured SQLite-to-HTTP-to-browser tracking and direct-file exports. All 11 local report links resolve; the report has no executable scripts, and its desktop/mobile layout was checked headlessly without overflow. Astra R2 is clear. Sol R2 remains pending, so final acceptance and plan archival remain open. The live service and private configuration were untouched.
