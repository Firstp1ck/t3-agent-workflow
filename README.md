# T3 agent workflow

A workflow reference for agents and subagents, plus a read-only live monitor for T3 Code. The standalone guide works offline. The monitor shows agent families, runtime status and workflow progress recorded through plan markers.

## In use

Follow a parent agent and its subagents from the compact sidebar. Selecting a worker opens its role workflow, with recorded progress highlighted on the diagram.

![Worker workflow with its parent and sibling reviewer in the sidebar. Completed steps are green and the current step is yellow.](docs/media/worker-workflow.png)

Click a step to open its guidance beside the diagram. Copy the step or its prompt to reuse it in another task.

![Step details open beside the main workflow, showing recorded status, practical guidance and copy controls.](docs/media/step-guidance.png)

Blocked or failed steps appear in red. Steps without recorded workflow markers stay neutral, even when the agent is running.

![Reviewer workflow with a completed green step, a blocked red step and neutral steps without recorded evidence.](docs/media/blocked-review.png)

These screenshots and the video use invented agents in the real interface. No private sessions are shown.

[Watch or download the 52-second setup walkthrough](docs/media/t3-workflow-start.mp4). Server startup begins at **0:10**, and the workflow tour starts at **0:22**. The video is silent and captioned; its terminal and browser chrome are recreated.

## Standalone workflow guide

Download [agent-workflow.html](agent-workflow.html) and open it in a browser. It is one self-contained file with twelve workflow views, clickable guidance, source references and copy/download actions. Use "Choose workflow" to switch roles. Desktop details open beside a step; mobile details use a focused sheet dismissed by swiping down. No agent activity panel or sample sessions are included in the standalone guide.

The public guide uses a purple palette and CSS background. Live monitoring can display the theme and wallpaper from your local T3 installation. No wallpaper or private theme files are bundled. GitHub reference links need internet access when opened.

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
Neither setup nor rollback edits agent policies, autostart or remote access.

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

## Publication scope

The application, workflow guide, service example, tests and selected sample screenshots and video are tracked. Raw environment inventories, session and subagent audits, other captures, archives, handoffs, completed plans and runtime files stay local. The guide's role workflows and links to their public source repositories are included intentionally.
