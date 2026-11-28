# Shared reference renderer and assembly interface

The pack schema and Python `Catalog` remain authoritative. Browser code renders
validated definitions and rechecks link safety. It does not independently validate
a pack, read a runtime, resolve markers, infer execution or write configuration.

## Python

`assemble.py` exports these standard-library interfaces:

- `catalog_document(catalog: Catalog) -> dict` returns `packs`, `activeVersions`,
  `digests` and `revision`. Revision is SHA-256 of canonical JSON for the preceding
  three fields. Only portable catalog definitions enter it.
- `html_json(value) -> str` emits canonical JSON with `<`, `>`, `&`, U+2028 and
  U+2029 escaped. This is the embedding function; plain `canonical_bytes` is not.
- `portable_theme(theme: dict | None = None) -> dict` keeps an allowlisted set of
  six-digit hex colors and light/dark appearance, with `background: null`.
- `assemble_page(catalog: Catalog, workflow_ref: str | None, *, mode: str =
  "reference", theme: dict | None = None) -> bytes` validates the requested
  reference and returns UTF-8 HTML. A null reference deliberately starts empty.
  It rejects an invalid mode or an escaped page larger than `MAX_PAGE_BYTES`,
  which is 6 MiB. Catalog construction already enforces its 3 MiB bound.
- `export_reference(catalog: Catalog, workflow_ref: str, output: str | Path, *,
  theme: dict | None = None) -> int` assembles before writing the explicit output
  path and returns its byte count. No configuration files are read or changed.

Pass exactly the catalog intended for sharing. All its enabled versions are
embedded, including targets needed by typed cross-pack references. This function
does not discover or silently export other installed packs. The configuration CLI owns selection of the export set, private-link warnings
and configuration provenance.

`export_reference.py --pack PATH --workflow ID --output PATH` is the narrow,
read-only-pack generator. `cli.py export` calls `assemble.export_reference` directly with explicit portable
pack selection; it reuses this implementation.

Reference CSP uses the actual inline script's SHA-256, permits inline styles for
computed geometry, and prohibits connections, external code, frames, objects,
base changes and forms. There is no fetch, import, external font or JS build step.
The live page adds `#live-monitor` and same-origin connections, plus W3's live
controller before hashing the complete script. The HTTP server reads that final
policy and adds `frame-ancestors 'none'`. The page embeds a pristine reference-mode
HTML source for downloads; live activity and theme wallpaper never enter it.
See [live-state-v2.md](live-state-v2.md) for fixed process inputs, evidence,
transport bounds and W4 integration. Both modes enforce the 6 MiB final-page gate.

## Browser

The assembled bootstrap creates one `window.agentWorkflow` controller using
`WorkflowRenderer.create(root, catalogDocument, options)`. `root` uses the shared
`web/shell.html` element IDs; `catalogDocument` is `catalog_document` above.
Options are `initialWorkflow`, `followHash` and optional `referenceHTML`.
`referenceHTML` is a pristine offline document captured before DOM rendering,
used by the download action. Live assembly provides a reference-mode document for a live page. It must never substitute the live page's current DOM.

The controller has these methods and properties:

- `select(fullReferenceOrNull, emptyReason = "No workflow selected") -> boolean`.
  Full references are `pack[@version]/workflow`. Unknown/null selection clears
  graph and progress and displays inert empty-state text. A changed target closes
  guidance. Selecting the existing target preserves guidance and current evidence;
  call `setEvidence` on every live update, including resets.
- `setEvidence(reportedProgress = {}, runImpact = null)` replaces the overlay.
  Node statuses are `pending`, `ongoing`, `finished`, `blocked`, `failed`. Unknown
  statuses/IDs remain neutral. Impact is null, `blocked` or `failed` and changes
  only reported ongoing nodes, with an explicit run-impact description. An empty
  map clears all colors. Edges and completed turns imply nothing.
- `locate(nodeId) -> boolean` scrolls the diagram and focuses the requested card.
- `openNode(nodeId, keyboard = false) -> boolean` toggles its details. Keyboard
  activation focuses Close. The shared mobile controller supplies the modal,
  focus restoration, independent scrolling and swipe/Close/Escape dismissal.
- `close(restoreFocus = false)` and `reposition()` manage the guidance bubble.
- `markdown() -> string` and `stepMarkdown(guideId) -> string` preserve declared
  checklist order, introductions and display labels. Missing checklist sections
  fall back to the workflow's guide order.
- `resolve(fullReference) -> entry | null` returns a definition entry containing
  `key`, `pack`, `workflow`. Treat definitions and input catalog as read-only.
- `selection` is the pinned current reference or null; `catalogRevision` is the
  embedded revision. `destroy()` removes renderer listeners/resize observation.
  The assembled mobile controller belongs to the page lifetime; replace the whole
  page for a new catalog rather than mounting another controller over it.

The shared `workflowMobileSheet` controller also hosts Guide & copy, State colors
and Agent facts & plan on screens up to 760px wide. These panels use anchored
popovers on desktop and the same focused, scrollable modal sheet as node details
on mobile. Swipe down at least 80px from the handle or heading to dismiss; Close,
Escape and tapping the backdrop also dismiss. Closing restores the panel to its
original disclosure and returns focus to its trigger. Completed swipe dismissal
does not fire when the gesture is cancelled or shorter than the threshold.

Events on `root` are `workflow:changed` with `{id, reference}`, `workflow:detail`
with `{nodeId}`, `workflow:closed`, and `workflow:layout`. User reference navigation
also updates `#workflow/<full-reference>`. Original short workflow-ID hashes resolve
within the initially selected snapshot. W3 can use `followHash: false` at initial
mount, then select definitions explicitly from the resolver.

`WorkflowRenderer.safeExternalURL(value) -> string | null` is the independent DOM
HTTPS allowlist. Typed internal targets resolve through the fixed catalog. Invalid
links become inert text. All pack prose, code and labels use `textContent`.

## Layout

`WorkflowLayout.layoutGraph(workflow, viewportWidth, measure) -> graph` returns
`width`, `height`, a `geometry` map of node IDs to `{x,y,w,h}`, and `phaseLabels`.
`measure(node)` supplies readable card sizes. Automatic ranks use longest paths
in the graph after feedback edges are cut for ranking only. Explicit backward
side routes identify retries before cycle detection. Every original edge is drawn.
Logical rank/relative column hints override defaults; conflicting/too-close column
hints fall back to separated lanes. Card text determines height. The diagram can
widen inside its own scrolling viewport; page text always reflows.

`WorkflowLayout.routeEdge(edge, graph, lane) -> {d,x,y,anchor?}` supplies an SVG path
and label anchor. Same-rank edges stop at card boundaries. Side/retry paths use
outer lanes, parallel branches use separate cards and merge paths converge before
the target. This is a bounded small layout, not a crossing-minimization solver.
Dense arbitrary graphs can share outer route lanes; logical hints and compact
labels remain available. No Firstpick ID, role count or node count controls drawing.
