# T3 workflow monitor

A local, read-only page that shows which T3 agents are running, which subagents they started, and where each one stands in a configured workflow. The full twelve-view Firstpick reference is bundled. It reads T3's own database and changes nothing.

## Start and stop

From this directory, run:

```bash
./start.sh
```

Open <http://127.0.0.1:8876> in a browser or T3's Browser panel. Ctrl+C stops a foreground launch. The script installs no service or autostart, and the monitor writes no files. If another process owns the port, choose another port or arrange an authorized restart of the process you own.

The monitor can start before T3 Code. It retries unavailable data while the page is open. Live activity requires a readable T3 database; closing T3 can make that data unavailable.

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
The CLI commands are `validate`, `configure`, `configure --rollback`, `doctor`
and `export`; serving remains `start.sh` or direct `monitor.py`.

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
- Each sample covers at most 80 root threads and 400 agents. Active work is placed first: every active root, every active descendant and the ancestors that lead to it, then recent settled threads. When anything is left out, the sidebar shows "Partial list" and the connection details say so. A parent whose active child was cut still shows as working.
- Plan evidence is read from at most 256 KiB of the newest plan per run, and every step in it counts toward workflow progress. The page lists the first 25 steps, each cut to 240 characters. A larger plan gives no progress rather than an older plan's.
- Responses are bounded by one 16 MiB JSON limit that both the server and the page enforce; the largest valid state fits. A theme background image is forwarded up to 6 MiB, decoded in the page and displayed through a short Blob URL. This avoids Chromium's CSS value limit. Replacing a background releases its previous Blob URL. The content policy permits Blob URLs for images only; scripts and network connections remain restricted.
- The page matches the selected T3 theme by copying validated color values and the theme's raster background image (PNG, JPEG, WebP, GIF, or AVIF identified by its file-type brands). It never loads theme CSS. Without a readable theme it uses a purple fallback.
- Delegated child threads are labelled with the title from T3's delegation record only. A child thread's own title can be its prompt, so without an explicit delegation title the page shows "Delegated task". Forks of delegated threads show "Forked task".

## Version compatibility

This reads T3's internal database schema, which has no stability promise. It was built against T3 server `0.1.12-nightly.20261121.5038` with `thread-projections` schema version 2. If a later T3 changes those tables, the page shows "Unsupported T3 database schema" instead of guessing. The page itself checks for `schemaVersion: 2` from `/api/state` and treats anything else as unavailable.

## Reading the page

On phones, select an agent from the full-screen list to open its workflow. The bottom navigation switches between Agents and Workflow. Step, agent and connection details open as focused sheets over a dimmed page. Swipe down from the handle or heading to dismiss; Close and Escape also work. Scroll within the sheet to read longer guidance. Desktop keeps the sidebar and anchored detail bubbles.

The sidebar groups root threads into **Working** (running or blocked) and **Settled** (finished, failed, idle, cancelled or unknown). Each root is one line: project, title, provider. Expand a root to see its subagents as indented role and provider rows. You select a parent before its children: a child appears in the sidebar, the selected-title details and the delegation step only once its parent is selected, and deeper descendants work the same way. Breadcrumbs in the details lead back up.

The colored dot next to an agent is T3's lifecycle status for its current turn. **"Turn finished" means the turn ended, not that the workflow contract is done.** A parent stays "Working" while a child is still active.

The workflow cards are separate. A card turns green (recorded complete), yellow (recorded active) or red (recorded blocked or failed) only when the agent's current plan contains a marker for that step. Every other card stays neutral. When no marker exists, the position is "Unknown workflow position" and the page does not invent a start or finish. Click the selected title for runtime status, activity, blocking reason, provider, model, task plan and evidence. Click a card for the step's guidance, copy actions and its recorded state.

With the enabled bundled defaults, an unmarked child uses the Delegate reference and a root uses the Main agent reference. Explicit source/project bindings can replace or disable them. A child whose parent is archived or deleted retains child binding semantics even when shown as a root. Workflows are selected by markers or bindings, never inferred runtime roles.

The connection dot in the header reads Live, Stale or Unavailable. When the server or database stops answering after a good sample, the page keeps the last records, marks them stale with the time of that sample, and recovers on its own. With no good sample yet, it stays Unavailable. A hidden tab stops polling and resumes with one request when it is shown again.

On phones up to 760 px wide, the Agents screen shows a full-width list with Working and Settled groups. Tap an agent to open its workflow, or use the arrow to expand subagents without leaving the list. The bottom Agents/Workflow navigation and the back button preserve your selection. Desktop keeps the sidebar and workflow together.

## Recording workflow progress

Agents report their position by putting one marker in a structured plan step (the plan tool the provider exposes, not chat text):

```
[workflow:<pack>/<workflow>/<node>] step text
[workflow:<pack>@<version>/<workflow>/<node>] optionally pinned step
```

The step's own status sets the color: `completed` is green, `inProgress`, `in_progress`, `running` or `active` is yellow, `blocked` or `failed` is red, and `pending` stays neutral. Use one workflow target per run. Malformed markers, multiple targets, two markers in one step, or unavailable versions suppress default selection. An unknown node is diagnosed and stays neutral while other known nodes can still report evidence. A node recorded with two different statuses anywhere in the plan, including `pending` next to `completed`, stays neutral.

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

These markers are a convention for your own agent instructions. The CLI generates a deterministic reporting file and prints its path; it never installs that file into your policies. Each run needs the full structured plan, one entry per node, updated in place on retries. Copy these reporting instructions and the assigned workflow into each child brief. Provider plan-tool names and capabilities can be unknown.

## Checks

```
python3 -B -m unittest discover -s tests -v   # backend, real SQLite fixtures and the Landlock CLI
python3 -B tests/verify_ui.py                 # 35 assembled-live browser fixtures
python3 -B tests/verify_standalone_ui.py      # 43 offline reference browser fixtures
python3 -B tests/verify_configured_ui.py      # CLI -> Landlock/SQLite/HTTP -> browser
```

Backend checks require the pinned development dependency in `requirements-schema-dev.txt` for JSON Schema parity; runtime serving and CLI commands do not. Install it in a development virtual environment with `python3 -m pip install -r requirements-schema-dev.txt`.

The test runner itself is never restricted; the Landlock tests start the monitor in child processes against a live WAL database and a closed one, and confirm that writes fail and no file changes. `verify_ui.py` needs the `chromium` binary and the Python `websockets` package. It exits 2 when either is missing. It never reads T3 data. If Chromium fails to start because the profile path is too long for its socket, run it with a short `TMPDIR`.

## Known edge cases

The adapter depends on T3's internal projection schema and indexes. Inconsistent cross-parent delegation records can hide a valid label, and a stale active run row can outrank a newer finished row. Runtime-role inference is unsupported. Unknown plan and marker capability is reported honestly; fixtures do not establish live provider support.

## Private Tailscale access

Start the monitor with the one HTTPS origin that Tailscale Serve will use:

```bash
./start.sh --tailscale-origin https://example-host.example-tail.ts.net:8876
```

Then configure the private HTTPS proxy, using sudo if this machine requires it:

```bash
sudo tailscale serve --bg --https=8876 --yes http://127.0.0.1:8876
```

Open https://example-host.example-tail.ts.net:8876/ from a device connected to the tailnet and permitted by its access policy. Serve provides HTTPS and tailnet access; the monitor itself stays on `127.0.0.1:8876`. Normal top-level page navigation from another site or app is accepted, so links open correctly. Other Host/Origin values, cross-site fetches and embedded navigation remain rejected; live API requests must come from the monitor page. There is no wildcard allowlist or public Funnel.

Inspect with `tailscale serve status`. To remove only this proxy, run `sudo tailscale serve --https=8876 off`. The background Serve setting persists, but the monitor must also be running with `--tailscale-origin`; automatic monitor startup is optional as described above.
