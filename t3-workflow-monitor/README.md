# T3 workflow monitor

A local, read-only page that shows which T3 agents are running, which subagents they started, and where each one stands in a configured workflow. The full twelve-view Firstpick reference is bundled. It reads T3's own database and changes nothing.

![Current monitor with root tasks in the sidebar and active and previous subagents in the Lineage card. Invented example agents only.](../docs/media/lineage-overview.png)

See the [interface tour](../README.md#in-use) for worker progress, step guidance and blocked-review examples.

## Start and stop

For agent-assisted setup, ask **“Hey setup t3-agent-workflow”** and have the agent
follow [AGENTS.md](../AGENTS.md). One command preserves configuration, installs
project reporting references with backups, starts/reuses its own monitor and
verifies the URL:

```bash
bash ../setup.sh --project /path/to/your/project
```

The JSON result distinguishes a live `ready` page from `reference-ready` when
no observed live source is available. Structured-plan and marker observation are separate
checks. The result includes an ownership-checked stop command. Setup creates no
service or monitor autostart and changes no global policies or T3 source. With a
running Tailscale client, it configures a private HTTPS Serve route, verifies the
page and state API, and returns that URL plus `localUrl`. It preserves existing
services; `--no-tailscale` keeps setup local. See the
[setup guide](../docs/agent-setup.md) for the reporting files and advanced options.

For a foreground monitor without configuration or reporting installation, run:

```bash
./start.sh
```

Open <http://127.0.0.1:8876> in a browser or T3's Browser panel. Ctrl+C stops a foreground launch. The script installs no service or autostart, and the monitor writes no files. If another process owns the port, choose another port or arrange an authorized restart of the process you own.

The monitor can start before T3 Code. It retries unavailable data while the page is open. T3 activity requires a readable T3 database. Standalone events use the private local report store created by setup; closing T3 does not prevent those reports.

### Optional Hyprland autostart

Copy `t3-workflow-monitor.service.example` to `~/.config/systemd/user/t3-workflow-monitor.service`. Adjust `WorkingDirectory` and `ExecStart` for your clone, then run:

```bash
systemctl --user daemon-reload
systemctl --user start t3-workflow-monitor.service
```

For a Lua-based Hyprland configuration, add this command to the existing `hyprland.start` callback:

```lua
hl.exec_cmd("systemctl --user start t3-workflow-monitor.service")
```

For a traditional Hyprland configuration, use:

```ini
exec-once = systemctl --user start t3-workflow-monitor.service
```

Use one startup hook. Repeated starts reuse the same service process. The example unit restarts after failures, limited to five starts per minute, and does not open a browser. Stop, restart or inspect it with `systemctl --user stop`, `restart` or `status t3-workflow-monitor.service`. Read logs with `journalctl --user -u t3-workflow-monitor.service -f`.

For private Tailscale access, append `--tailscale-origin https://example-host.example-tail.ts.net:8876` to the unit's `ExecStart`, using your actual HTTPS origin, then reload and restart the service. No Tailscale identity is included in the example.

`start.sh` passes its arguments to `monitor.py`:

```
./start.sh --port 8877                       # another port
./start.sh --userdata /path/to/t3/userdata   # another T3 data directory
./start.sh --verbose                         # log method, route and status per request
```

It needs Python 3.10 or newer on Linux with Landlock ABI 3 or newer (kernel 6.2 or later with Landlock enabled) and nothing else. `start.sh` runs Python with `-B`, so no bytecode cache appears next to the source.

### Read-only boundary

Before it reads configured snapshots, opens the database, reads the theme or starts the HTTP server, the monitor asks the kernel through Landlock to deny every filesystem write for its own process: creating, writing, truncating, renaming, linking and removing files and directories. This needs no root and changes no system setting; the restriction ends with the process. If the kernel lacks Landlock ABI 3, or Landlock is disabled, the monitor prints why and exits with status 1 instead of running without the boundary.

SQLite is opened with `mode=ro` and `query_only`, so the monitor never creates a database or a `-wal`/`-shm` file. While T3 runs, the database's WAL files exist and the monitor reads them. When T3 has stopped and closed the database cleanly, those files are gone; SQLite then cannot open the WAL database read-only, and the page shows the T3 data as unavailable until T3 starts again. It never falls back to a writable or immutable open.

## Custom workflows and recovery

See the [agent setup guide](../docs/agent-setup.md) for fresh-clone commands and
complete authoring, bindings, version pinning, reporting and migration guidance.
The CLI commands are `setup`, `validate`, `configure`, `configure --rollback`,
`doctor`, `report` and `export`. Setup manages its own background monitor; foreground
serving remains `start.sh` or direct `monitor.py`.

```bash
python3 -B cli.py validate --pack examples/minimal/pack.json
python3 -B cli.py configure --pack examples/minimal/pack.json --use-suggestions lab-notes
python3 -B cli.py doctor --smoke
python3 -B cli.py export --select lab-notes@1.0.0 --workflow lab-notes/publish-note --output lab-note.html
python3 -B cli.py configure --rollback
```

The default pointer is `$XDG_CONFIG_HOME/t3-agent-workflow/config.json`, or
`~/.config/t3-agent-workflow/config.json`. CLI `--config PATH` comes before its
command; `./start.sh --config PATH` selects the same configuration at startup.
`--source ID` selects one registered source. Local source paths remain private.
A missing default keeps Firstpick working. Existing invalid configuration fails
closed. Activation and rollback require a restart of the server you own to take
effect; neither command restarts services. API v2 tabs need a reload after a
server upgrade.

Activated normalized snapshots, instructions and generations are immutable.
The permanent version/digest registry survives rollback and disable. Rollback
restores the previous effective configuration and never edits agent policies.
Read the [private format and recovery contract](schemas/configuration-v1.md)
before diagnosing a corrupt store. Configure validates both the offline page and
the full escaped live page, including its embedded offline document.

Doctor separates configuration, connection, Linux read-only protection,
structured-plan observation and marker observation. `doctor --smoke` uses a
disposable database and ephemeral server, never port 8876 or real userdata.
`doctor --source-check` deliberately samples the selected source through Landlock
and emits only aggregate statuses/counts. Unknown live capability stays unknown
after a passing fixture. Configuration writes are tested on Linux with POSIX
locking; validation and reference export remain portable stdlib operations.

## Scope

- The server binds to 127.0.0.1 only. It answers GET requests for `/`, `/index.html`, `/api/state`, `/api/theme` and `/health`, and refuses unconfigured hosts, cross-site origins and write methods. An explicit `--tailscale-origin` can allow one exact HTTPS `.ts.net` Host and Origin through Tailscale Serve; the backend still binds only to loopback. A remote T3 client that reaches the page through T3's port preview sends a different Host header and gets 403 on purpose.
- It reads thread, run, subagent, plan and pending-request rows from `~/.t3/userdata/statev2.sqlite` in read-only mode. It does not read messages, prompts, child results or answers, so no transcript text reaches the page.
- It samples lazily. The page asks for state every 2 seconds while it is visible, and the server reads the database at most once per 2 seconds for all open pages. With no page open, or the tab hidden, nothing is read.
- Each sample covers at most 80 root threads and 400 agents. Active work is placed first: every active root, every active descendant and the ancestors that lead to it, then recent settled threads. When anything is left out, the sidebar shows a notice that some families or activity are outside the display limits. A parent whose active child was cut still shows as working.
- Plan evidence is read from at most 256 KiB of the newest plan per run, and every step in it counts toward workflow progress. The page lists the first 25 steps, each cut to 240 characters. A larger plan gives no progress rather than an older plan's.
- Responses are bounded by one 16 MiB JSON limit that both the server and the page enforce; the largest valid state fits. The theme API retains its bounded legacy background field for compatibility, but the page ignores it and never creates wallpaper Blob URLs.
- The page matches the selected T3 theme by copying validated color values onto plain main and sidebar backgrounds. It does not display wallpaper or load theme CSS. Without a readable theme it uses a purple fallback.
- Delegated child threads are labelled with the title from T3's delegation record only. A child thread's own title can be its prompt, so without an explicit delegation title the page shows "Delegated task". Forks of delegated threads show "Forked task".

## Version compatibility

This reads T3's internal database schema, which has no stability promise. It was built against T3 server `0.1.12-nightly.20261121.5038` with `thread-projections` schema version 2. If a later T3 changes those tables, the page shows "Unsupported T3 database schema" instead of guessing. The page itself checks for `schemaVersion: 2` from `/api/state` and treats anything else as unavailable.

## Reading the page

On phones up to 760 px wide, the top **Agents** button opens the full-width agent list. Select an agent to return to its workflow, or use Close or Escape to dismiss the list. Desktop shows the sidebar and workflow together.

The sidebar keeps completed and other inactive, unsettled root sessions visible in its main list. **Working** (running or blocked), **Settled** (explicitly settled by T3), and **Snoozed** are independently collapsible sections pinned to the bottom. Working is expanded by default; Settled and Snoozed start collapsed. Completing a run never settles its session. Snoozed uses T3's observed wake time and takes precedence while that time is in the future, followed by explicit settlement, then working activity. Opening or closing a section never changes the selected agent; polling and lifecycle changes preserve section expansion and selection. Rows show the project, title, lifecycle status and child count. Each section scrolls its own list while the headings and display-limit notice stay accessible.

The selected task's **Lineage** card shows its active direct subagents with provider, state and age. Finished, failed, interrupted and unknown agents appear under the collapsed **Previous agents** disclosure. Select a child to open its workflow and its own lineage; parent links and breadcrumbs lead back up. Delegation guidance reveals matching children in this card. Roots and children sort by creation time, newest first, with unknown dates last and a stable identity tie-breaker. Activity does not change their order. Lists have bounded scrolling, and polling preserves selection, disclosure state and keyboard focus, including when an active child finishes. Children whose parent is absent remain accessible under **Unlinked agents**, with the missing relationship explained. The card sits beside the selected workflow's context on wide screens and stacks below it on smaller screens.

The selected agent's summary shows its project, provider, model and activity when available. Open **Agent facts & plan** for lifecycle, source, project/run IDs, evidence diagnostics and the bounded structured-plan preview. A completed turn does not establish that the workflow is finished. A parent stays Working while a child is active.

A workflow card turns green for recorded completion, yellow for recorded activity, muted grey for waiting, or red for recorded blocked/failed status. The current run can overlay its own waiting, failure, interruption or cancellation on reported active steps. Other cards keep their phase styling without inventing progress. Reported queued, active, waiting, blocked, failed and interrupted positions each have a **Locate** button. With no markers, the page describes the reference binding or missing evidence instead of inventing a start or finish.

All ten states are supported in reported plan steps and agent execution badges:

| State | Highlight |
| --- | --- |
| Pending | Neutral, open circle |
| Queued | Blue, clock |
| Running | Yellow, play symbol |
| Waiting | Muted grey, dotted circle |
| Blocked | Red, blocked symbol |
| Completed | Green, check mark |
| Failed | Red, cross |
| Interrupted | Orange, exclamation mark |
| Cancelled | Gray, stop symbol |
| Skipped | Gray, skip symbol and dashed border |

Unknown evidence stays neutral. Each agent row shows a colored state label and
symbol beside its project. The selected agent and open step guidance
also show state badges. Expand **State colors** for the full legend. The sidebar
badge shows Waiting when the parent's own run has completed but children remain
active. The family stays in Working until they finish; own-run facts and step
evidence retain their recorded values.

The progress legend lists these colors beside the selected agent. A yellow notice
explains missing or partial tracking: no recorded run, an absent/empty/unreadable
plan, missing/malformed/conflicting markers, an unavailable workflow/version,
unknown step IDs, unsupported or conflicting statuses, or steps without reports.
It also identifies stale/unavailable runtime data, catalog changes requiring a
reload, and reference browsing outside the selected agent's live workflow. The
notice clears when complete, usable step reports are available. Pending and
explicitly skipped steps count as reported. Missing reports cannot establish
whether a workflow is being followed or a branch is unused; the notice states
that uncertainty. The page shows a valid marker for the configured workflow.
Shared reporting instructions improve adoption, but remain advisory. This project
uses the [lightweight tracking model](../README.md#tracking-model): users keep
their normal agent interface, and the monitor observes reports without scheduling
steps. Deterministic execution tracking and workflow runners are outside its
scope. An agent running or finishing a turn does not identify which reference
step ran. Live observations come from T3 and the project-local standalone connectors.
When a hook also observes a session inside T3, a unique strong native-session
match keeps the T3 card and its settlement state instead of a duplicate local
session card. Unmatched standalone sessions remain separate observations.

Click a card for guidance and copy actions. Desktop guidance opens beside the card. On phones it opens in a focused sheet over the dimmed page. Swipe down from the handle or heading to dismiss; Close and Escape also work. Longer guidance scrolls inside the sheet. Agent facts stay in their disclosure; there is no separate agent or connection sheet.

With enabled bundled defaults, an unmarked child uses the Delegate reference and a root uses the Main agent reference. Explicit source/project bindings can replace or disable them. A child whose parent is archived or deleted retains child binding semantics even when shown as a root. Workflows are selected by markers or bindings, never inferred runtime roles.

The header status reads Live, Stale or Unavailable. After a successful sample, a fetch failure retains the records and shows Stale with the last-success timestamp. The status tooltip includes the error and timestamp. A server-stale sample shows its timestamp too. With no retained successful data, failure stays Unavailable. An unavailable backend response clears old facts and progress. Polling recovers automatically, pauses while hidden, and resumes immediately when the page becomes visible.

## Recording workflow progress

Agents report their position by putting one marker in a structured plan step (the plan tool the provider exposes, not chat text):

```
[workflow:<pack>/<workflow>/<node>] step text
[workflow:<pack>@<version>/<workflow>/<node>] optionally pinned step
```

The step's own status sets its highlight. `completed`/`finished` maps to Completed,
and `inProgress`, `in_progress`, `running`, `active` or `ongoing` maps to Running.
`pending`, `queued`, `waiting`, `blocked`, `failed`, `interrupted`, `cancelled`
(`canceled` is also accepted) and `skipped` retain their distinct states. Unsupported
provider values remain unknown; accepting a value does not make a provider emit
it. Pending runtime requests show Waiting. The current run's waiting, blocked,
failed, interrupted or cancelled state overlays only reported running, waiting or
blocked nodes; completed steps and the recorded plan remain unchanged.

Use one workflow target per run. Malformed markers, multiple targets, two markers in one step, or unavailable versions suppress default selection. An unknown node is diagnosed and stays neutral while other known nodes can still report evidence. A node recorded with two different statuses anywhere in the plan, including `pending` next to `completed`, stays neutral.

The monitor shows only the current run of each thread: the newest active run that is not queued, or otherwise the newest valid run. A queued follow-up cannot hide a turn that is still running; after that turn ends, the newer queued run owns the displayed evidence. Markers therefore have to be in the plan of the turn that is running now. Write the full plan again at the start of every turn, including the turn a delegated child or a wakeup starts, and update it as steps change.

Legacy Firstpick aliases remain supported through `[workflow:<role>/<node>]`. They are `main`, `worker`, `reviewer`, `researcher`, `scout`, `designer`, `tester`, `oracle`, `general-purpose`, `Explore`, `delegate`, `web-fetch`.

Main agent nodes: `start`, `step-1` to `step-8`, `authorization`, `ask`, `direct`, `child`, `passed`, `review-needed`, `review-brief`, `review-first`, `review-findings`, `review-fixes-needed`, `review-fix`, `review-recheck`, `review-clear`, `review-blocked`, `done`.

Subagent nodes (all other roles): `role-start`, `role-step-1` to `role-step-5`, `role-gate`, `role-gap`, `role-handoff`, `role-parent`.

In the examples below, the right column is the plan step's status field, not part of its text.

Main agent plan:

```
[workflow:main/step-1] Define the outcome and acceptance checks      completed
[workflow:main/step-2] Read project instructions and owning files    completed
[workflow:main/step-5] Plan the change                               completed
[workflow:main/child] Delegate the implementation to a worker        inProgress
[workflow:main/step-7] Verify the integrated result                  pending
```

Worker plan:

```
[workflow:worker/role-step-1] Confirm the assigned contract          completed
[workflow:worker/role-step-3] Implement the change                   inProgress
[workflow:worker/role-handoff] Return the diff and check results     pending
```

Reviewer plan:

```
[workflow:reviewer/role-step-2] Trace the change against its contract  completed
[workflow:reviewer/role-gate] Decide whether the evidence holds        blocked
```

These markers are a convention for your own agent instructions. The CLI generates a deterministic reporting file and prints its path. `setup --project` installs a scoped reference to it with the selected root/child defaults; `configure` only generates the file. Each run needs the full structured plan, one entry per node, updated in place on retries. Copy these reporting instructions and the assigned workflow into each child brief. Provider plan-tool names and capabilities can be unknown.

## Checks

```
python3 -B -m unittest discover -s tests -v   # backend, real SQLite fixtures and the Landlock CLI
python3 -B tests/verify_ui.py                 # assembled-live browser fixtures
python3 -B tests/verify_sidebar_ui.py         # creation ordering and independent sections
python3 -B tests/verify_lineage_ui.py         # active/history subagents and nested navigation
python3 -B tests/verify_standalone_ui.py      # 43 offline reference browser fixtures
python3 -B tests/verify_configured_ui.py      # CLI -> Landlock/SQLite/HTTP -> browser
python3 -B tests/verify_progress_ui.py        # status colors and missing-evidence guidance
python3 -B tests/verify_states_ui.py          # all ten states in diagrams and sidepanels
python3 -B tests/verify_tracking_ui.py        # yellow explanations and recovery
python3 -B tests/verify_setup_ui.py           # one-command setup -> real live page
```

Backend checks require the pinned development dependency in `requirements-schema-dev.txt` for JSON Schema parity; runtime serving and CLI commands do not. Install it in a development virtual environment with `python3 -m pip install -r requirements-schema-dev.txt`.

The test runner itself is never restricted; the Landlock tests start the monitor in child processes against a live WAL database and a closed one, and confirm that writes fail and no file changes. `verify_ui.py` needs the `chromium` binary and the Python `websockets` package. It exits 2 when either is missing. It never reads T3 data. If Chromium fails to start because the profile path is too long for its socket, run it with a short `TMPDIR`.

## Known edge cases

The adapter depends on T3's internal projection schema and indexes. Inconsistent cross-parent delegation records can hide a valid label, and a stale active run row can outrank a newer finished row. Runtime-role inference is unsupported. Unknown plan and marker capability is reported honestly; fixtures do not establish live provider support.

## Private Tailscale access

Agent-assisted `setup` detects a running client and handles the private HTTPS
proxy and exact origin automatically. `--tailscale-port PORT` selects an exact
HTTPS port; otherwise it chooses a free one. Its stop command removes only the
unchanged route it owns. `tailscale.status: ready` means the HTTPS page and state
API passed verification, independently of workflow tracking.

For a manually managed foreground monitor, start it with the one HTTPS origin
that Tailscale Serve will use:

```bash
./start.sh --tailscale-origin https://example-host.example-tail.ts.net:8876
```

Then configure the private HTTPS proxy, using sudo if this machine requires it:

```bash
sudo tailscale serve --bg --https=8876 --yes http://127.0.0.1:8876
```

Open https://example-host.example-tail.ts.net:8876/ from a device connected to the tailnet and permitted by its access policy. Serve provides HTTPS and tailnet access; the monitor itself stays on `127.0.0.1:8876`. Normal top-level page navigation from another site or app is accepted, so links open correctly. Other Host/Origin values, cross-site fetches and embedded navigation remain rejected; live API requests must come from the monitor page. There is no wildcard allowlist or public Funnel.

Inspect with `tailscale serve status`. To remove only this proxy, run `sudo tailscale serve --https=8876 off`. The background Serve setting persists, but the monitor must also be running with `--tailscale-origin`; automatic monitor startup is optional as described above.

## Standalone live sessions

Setup also installs preserving project-local lifecycle hooks for Claude Code,
Codex and Antigravity and a Pi extension. Start a trusted session normally after
setup; the connector supplies the execution-specific report command. Named steps
need explicit reports, regardless of lifecycle status. See the
[local report contract](schemas/local-reports-v1.md) and
[setup guide](../docs/agent-setup.md#normal-use-after-setup).
