# T3 agent workflow

A workflow reference for agents and subagents, plus a read-only live monitor for T3 Code and standalone agents. The standalone guide works offline. The monitor shows agent families, runtime status and workflow progress recorded through plan markers.

## Ask your agent to set it up

> Hey setup t3-agent-workflow

Point your agent at this repository. Its [setup instructions](AGENTS.md) tell it
to run one deterministic command, install project-scoped reporting references and native lifecycle connectors, start or reuse a local monitor, and return a verified URL. Existing
configuration and instruction content are preserved; existing instruction files
are backed up in the private config store. No dependency installation, server
build, API key, T3 source edit or monitor autostart is required. Setup detects a
running Tailscale client and configures and verifies private HTTPS access,
preserving existing Serve services. Use `--no-tailscale` for local-only setup.

The command is `bash /path/to/t3-agent-workflow/setup.sh --project /path/to/your/project`.
It prefers port 8876, selects another if occupied, and checks the served page and
state API. Live activity, structured plans and workflow markers are reported
separately. If live T3 data is unavailable, the agent returns a reference-ready
page with that limitation instead of claiming working step tracking. See the
[setup guide](docs/agent-setup.md) for custom workflows and advanced options.

## Tracking model

This project uses lightweight observation only. After setup, users continue
working in their normal agent interface. Select a workflow through the existing
source/project bindings and give agents its generated reporting instructions.
There is no workflow runner, replacement launcher, managed step execution or
requirement to modify T3 Code or an agent's source.

The monitor keeps the agent's observed runtime state separate from reported
workflow-step progress. Explicit reports identify steps; a turn starting or
finishing does not identify a diagram step. Missing or partial tracking gets a
yellow notice with the observable reason, including uncertainty when the reason
cannot be established. Instructions improve reporting but cannot guarantee it.

Live monitoring combines T3's read-only adapter with project-local Claude Code,
Codex and Antigravity hooks and a Pi extension. Normal agent launches stay the
same. Start a new trusted project session after setup (Pi also supports `/reload`).
Hooks observe lifecycle events; the agent uses an injected, session-specific
reporting command for named workflow steps. No transcripts, prompts or tool
outputs are collected by standalone connectors. Connector installation, observed
sessions and observed step reports are reported separately. See the
[standalone monitoring contract](t3-workflow-monitor/schemas/local-reports-v1.md)
for support, freshness and failure limits.

## In use

Choose a root task from the sidebar. Its **Lineage** card shows active subagents, with finished and failed runs under **Previous agents**. Selecting a worker opens its role workflow; parent links lead back up, and recorded progress is highlighted on the diagram.

![Root task with active subagents and expanded Previous agents in the Lineage card. The sidebar groups root tasks under Working, Settled and Snoozed.](docs/media/lineage-overview.png)

![Worker workflow with a parent link and its root task selected in the sidebar. Completed steps are green and the current step is yellow.](docs/media/worker-workflow.png)

Click a step to open its guidance in a floating bubble beside the card. Copy the step or its prompt to reuse it in another task.

![Main workflow with a completed step's guidance bubble, showing recorded status, practical guidance and copy controls.](docs/media/step-guidance.png)

Blocked or failed steps appear in red. Steps without recorded workflow markers stay neutral, even when the agent is running.

![Reviewer workflow with a completed green step, a blocked red step and neutral pending steps. The agent's runtime status remains Running.](docs/media/blocked-review.png)

These screenshots use invented agents in the current interface. No private sessions are shown.

[Watch or download the 52-second setup walkthrough](docs/media/t3-workflow-start.mp4). Server startup begins at **0:10**, and the workflow tour starts at **0:22**. The video uses invented agents and shows the earlier sidebar layout. It is silent and captioned; its terminal and browser chrome are recreated.

## Standalone workflow guide

Download [agent-workflow.html](agent-workflow.html) and open it in a browser. It is one self-contained file with twelve workflow views, clickable guidance, source references and copy/download actions. Use "Choose workflow" to switch roles. Desktop details open beside a step; mobile details use a focused sheet dismissed by swiping down. No agent activity panel or sample sessions are included in the standalone guide.

The public guide uses a purple palette and CSS background. Live monitoring follows your local T3 theme colors with plain backgrounds; it does not display the theme wallpaper. No wallpaper or private theme files are bundled. GitHub reference links need internet access when opened.

### Original and simplified examples

Both policy snapshots are kept for comparison:

- [Original guide, version 1.0.0](agent-workflow.html), with its unchanged [source pack](t3-workflow-monitor/examples/firstpick/pack.json) and [checklist](agent-workflow-checklist.md).
- [Simplified guide, version 1.1.0](agent-workflow-simplified.html), with its [source pack](t3-workflow-monitor/examples/firstpick-simplified/pack.json) and [checklist](agent-workflow-simplified-checklist.md).
- [Comparison diagram](agent-workflow-comparison.html): changed nodes show before/after notes directly on the workflow. On desktop, selecting a node or opening **Guide & copy** shows a floating chat bubble over the full-width diagram. Node bubbles compare the original and simplified wording. On mobile, node details and the guide open as popups dismissed by swiping down. All twelve role diagrams and both standalone guides remain available.

The simplified example reflects the policy changes of 28 November 2026: one agent for routine coding, specialist skills only for matching tasks, planning for substantial work, and independent review for consequential authorization, data, migration, or recovery changes. Automatic Neon review routing is removed. Both versions retain the same diagrams, role library, safety rules, review criteria and explicitly invoked workflows. These are offline reference exports; opening them does not activate a pack or change a running monitor.

Regenerate the new HTML exports from the repository root:

```bash
python3 -B - <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, "t3-workflow-monitor")
from assemble import export_reference
from catalog import Catalog, load_pack
new = load_pack(Path("t3-workflow-monitor/examples/firstpick-simplified/pack.json")).pack
active = {"firstpick": "1.1.0"}
export_reference(Catalog([new], active), "firstpick@1.1.0/main", Path("agent-workflow-simplified.html"))
PY
python3 -B t3-workflow-monitor/tools/export_comparison.py
```

Use **Download checklist** in the simplified guide to regenerate its Markdown checklist. Use your build-resource launcher for these commands when required by your environment.

## Live monitor

Requires Python 3.10 or newer on Linux with Landlock ABI 3 or newer. The server uses only the Python standard library.

```bash
./t3-workflow-monitor/start.sh
```

Open http://127.0.0.1:8876/ in a browser or T3's Browser panel. Stop a foreground launch with Ctrl+C. See the [monitor documentation](t3-workflow-monitor/README.md) for progress markers, limits, checks, optional Hyprland autostart and private Tailscale access.

The monitor can start before T3 Code. It runs independently and retries unavailable data while the page is open. T3 must provide a readable database for live activity; closing T3 can make the data unavailable. The monitor never opens the database for writing.

The current adapter targets T3's V2 projection schema from `0.1.12-nightly.20261121.5038`. This is an internal schema, so later T3 versions may need an adapter update. See the documented limitations before relying on it.

## Your own workflows

Create a JSON workflow pack and configure it without editing the application.
The [agent setup guide](docs/agent-setup.md) includes a copyable agent request,
fresh-clone commands, project bindings, reporting instructions, rollback and
capability diagnosis. Firstpick remains a complete bundled example through the
same renderer. Portable definitions and offline exports need only Python; live
monitoring requires the supported T3 adapter and Linux read-only boundary.

```bash
python3 -B t3-workflow-monitor/cli.py validate --pack t3-workflow-monitor/examples/minimal/pack.json
python3 -B t3-workflow-monitor/cli.py configure --pack t3-workflow-monitor/examples/minimal/pack.json
python3 -B t3-workflow-monitor/cli.py doctor --smoke
```

The configuration is private, with immutable activated versions and recoverable
generations. A running server needs a checked restart to load a new generation.
The fixture smoke check does not verify real provider plan/marker capabilities.
The fast setup command manages only a marked reporting block in the explicitly
selected project's AGENTS.md and CLAUDE.md. Configuration/rollback commands do
not edit policies. Neither path enables monitor autostart. Setup can configure
private Tailscale access; configuration and rollback commands do not.

## Checks

The runtime uses only the Python standard library. Backend checks also require
the pinned schema-parity dependency in
[t3-workflow-monitor/requirements-schema-dev.txt](t3-workflow-monitor/requirements-schema-dev.txt).
Install it in your development virtual environment, then run from the repository root:

```bash
python3 -m pip install -r t3-workflow-monitor/requirements-schema-dev.txt
python3 -B -m unittest discover -s t3-workflow-monitor/tests -v
```

Browser checks also require Chromium and the Python `websockets` package:

```bash
python3 -B t3-workflow-monitor/tests/verify_ui.py
python3 -B t3-workflow-monitor/tests/verify_standalone_ui.py
python3 -B t3-workflow-monitor/tests/verify_configured_ui.py
```

The tests use temporary SQLite databases and scripted API responses. They do not read real T3 sessions. Use your build-resource launcher when your environment requires one.

Refresh the documentation screenshots with the current renderer and invented agents:

```bash
python3 -B t3-workflow-monitor/tools/capture_screenshots.py
```

This uses the same Chromium and Python `websockets` requirements as the browser checks. Add `--serve` to preview the isolated example without writing images, or `--output DIRECTORY` to capture outside `docs/media`.

## Publication scope

The application, workflow guide, service example, tests and selected sample screenshots and video are tracked. Raw environment inventories, session and subagent audits, other captures, archives, handoffs, completed plans and runtime files stay local. The guide's role workflows and links to their public source repositories are included intentionally.
