# Setting up t3-agent-workflow

When the user asks “Hey setup t3-agent-workflow”, deliver a verified URL using
the deterministic setup command. Do the setup; do not give the user a checklist
of commands to run themselves. Normal agent sessions remain the user interface.

If this checkout already runs as `t3-workflow-monitor.service` on the documented
port 8876, reuse and verify that service instead of starting a second monitor.
For authorized updates, use `systemctl --user restart t3-workflow-monitor.service`
and verify its configured HTTPS URL and state API. Keep its existing Serve route.

1. Use this checkout if available. Otherwise clone
   `https://github.com/Firstp1ck/t3-agent-workflow.git` into a suitable local tools
   directory without overwriting existing work. Do not run remote scripts with
   `curl | sh` or install global dependencies. Python 3.10+ is sufficient.
2. Identify the user's target project from the current task/workspace. Do not
   scan personal policies or session histories. For an existing setup, keep the
   configured workflow. For a first setup, use the bundled workflow unless the
   user supplied a different pack/process; author and validate a custom pack only
   when that process is actually requested.
3. Run `bash /absolute/path/to/t3-agent-workflow/setup.sh --project /absolute/path/to/project`.
   Use the existing build-resource launcher when required by the environment.
   The script detects the standard launcher itself. For an explicit private
   config, use `python3 -B t3-workflow-monitor/cli.py --config PATH setup --project PROJECT`.
   Pass `--pack FILE --workflow pack/workflow` for an explicitly chosen custom
   workflow. Pass `--userdata PATH` only when the intended T3 data lives outside
   the configured/standard location. The command prints one JSON handoff.
4. Read the returned `instructions` file and use it for this session. Setup
   installs a small managed reference in the project's AGENTS.md and CLAUDE.md,
   plus project-local native lifecycle connectors, with backups of existing files.
   Standalone sessions use the exact report command injected by their connector;
   read `.t3-agent-workflow/reporting.md` for the assignment. Include the workflow and reporting reference
   in any child brief. Do not change global agent policies.
5. Check `status`, `connection`, `structuredPlan` and `markers` separately.
   `ready` means the page/state API and live connection work; it does not prove
   that workflow steps are reported. `reference-ready` means the page works but
   live data is unavailable. A provider used inside T3 is observed through T3;
   standalone Claude Code/Codex/Antigravity/Pi sessions use project-local hooks or
   an extension. Check `standaloneConnectors.status`, `.observed` and
   `explicitStepReports` separately. Installed does not mean loaded; start a new
   trusted session (Pi also supports `/reload`). Never bypass native trust settings.
6. Give the user the returned URL, live/tracking status and any material gap.
   Setup detects an already running Tailscale client and configures a private
   HTTPS Serve route on a free port. Check `tailscale.status` independently;
   return its verified URL when ready, otherwise the local URL and diagnostic.
   Use `--no-tailscale` when local-only setup is requested. Never enable Funnel,
   install/login to Tailscale, or replace an existing service.
   If Serve changes need administrator access, use the harness's private secret
   input for credentials and elevate only the conditional route update. Keep
   setup and private configuration under the user's account; do not change the
   Tailscale operator or run the whole setup as root. Rerun setup as the user to
   verify HTTPS. If credentials are unavailable, report that specific gap.
   Do not claim full tracking from a fixture, an agent running, or an open port.
   Give the stop command when useful. Do not open a foreground browser.

Setup may start or restart only its own identified monitor. An occupied port is
never permission to kill a process; setup chooses another port. Monitor autostart,
public remote access, provider installation, T3 source changes and workflow execution
engines are outside this request. If live monitoring is unsupported on the host,
use the existing offline export command and explain that limitation.

For development, read [docs/agent-setup.md](docs/agent-setup.md) and the relevant
monitor contracts. Use isolated fixture data for tests; never write live T3 data.

<!-- t3-agent-workflow:begin -->
## Workflow progress reporting

For tasks using a configured workflow, read the reporting instructions at "/home/firstpick/.config/t3-agent-workflow/config.json.d/instructions/d6f485714e8898b0d1170ccb6d8729c3e357234123558b2ce6eeca1e1e1fdca4".
Use the normal agent interface. Inside T3 use its supported structured-plan tool; standalone sessions use the exact reporting command injected by their native connector (see .t3-agent-workflow/reporting.md). Report only observed progress; keep missing evidence explicit.
Default root workflow: firstpick@1.0.0/main.
Default child reference: firstpick@1.0.0/delegate. An explicit task or child-brief assignment takes precedence over these defaults.
Include the assigned workflow and reporting reference in child briefs.
<!-- t3-agent-workflow:end -->
