# Set up t3-agent-workflow

The default user request is:

> Hey setup t3-agent-workflow

The agent follows [AGENTS.md](../AGENTS.md), keeps existing configuration or uses
the bundled workflow for a first setup, and runs:

```bash
bash /path/to/t3-agent-workflow/setup.sh --project /path/to/your/project
```

If this checkout is already served by `t3-workflow-monitor.service` on port 8876,
reuse that installation. For authorized source updates, restart the user service
and verify its configured HTTPS URL and state API. Do not start an additional
setup-owned monitor alongside it or replace its existing Serve route.

Run the script from the target project to use that directory without `--project`.
It needs Python 3.10+ and, for live monitoring, Linux Landlock ABI 3+. It installs
no dependencies, makes no model/API calls, builds no server, and opens no browser.
It detects `~/.local/bin/t3-build` when present and uses that resource launcher.
The Python command is also available directly:

```bash
python3 -B t3-workflow-monitor/cli.py setup --project /path/to/your/project
```

Setup checks for an installed, running Tailscale client. When available, it
configures a tailnet-only HTTPS Serve proxy to the loopback monitor and verifies
the HTTPS page and state API with normal certificate validation. `url` selects
the verified Tailscale address; `localUrl` retains the loopback address.
`tailscale.status` is independent of live workflow tracking. Missing clients,
login/permissions/HTTPS problems or failed HTTPS verification leave local setup
available with a diagnostic. Setup never installs or logs in to Tailscale,
enables Funnel, changes ACLs or resets Serve configuration.
On Linux, route changes use the standard local daemon socket and its conditional
Serve API (ETag/If-Match), preserving concurrent edits. Unsupported API versions
or nonstandard/inaccessible sockets leave a diagnostic and the local URL.
Serve writes can require administrator access even when status reads work. The
agent can request credentials through its native private input and elevate only
the conditional route update, then rerun setup as the user to verify the URL.
Do not run the whole setup as root or change Tailscale operator permissions.

The preferred HTTPS port follows `--port` (8876 by default); setup tries the next
free port when an existing Serve service owns it. `--tailscale-port PORT` selects
one exact HTTPS port and preserves any existing occupant. Repeat setup reuses its
owned route. `--no-tailscale` keeps setup local and removes its unchanged owned
route. `setup --stop` stops the owned monitor and removes only the exact proxy
it created. Externally changed routes are preserved and reported. Serve's
background configuration persists across reboots; the monitor does not autostart.

The JSON handoff contains `url`, `status`, `process`, `connection`, `workflow`,
`instructions`, `projectFilesChanged`, `projectBackups`, `structuredPlan`,
`markers`, `warnings` and `stopCommand`. The agent reads the returned reporting
file and gives the user the working URL and any material limitation. `ready`
means the page/state API and at least one live observation source were verified; `markers: unknown`
still means step tracking is unverified. `reference-ready` means the reference
page works and unavailable live data will be retried. Setup installs the project-local standalone connectors described below; it installs no providers.

Repeated identical setup reuses its own monitor. Setup-owned monitors with
changed configuration/source files can be restarted after checking Linux process
and boot identity. Other processes and services are left alone; occupied ports
get an OS-assigned alternative. Use the returned `stopCommand` to stop only the
owned monitor. Nothing starts automatically after reboot.

When `--project` is supplied, setup preserves all text outside its marked block
in local AGENTS.md and CLAUDE.md. Existing contents are backed up privately before
changes; the handoff provides the backup paths. Symlinks, invalid UTF-8 and
malformed blocks fail instead of replacing files. Existing native settings and unrelated hooks are preserved and backed up. Global policies are untouched.
`setup --no-start` configures and installs reporting without launching a monitor.
For a different private config, `--config PATH` goes **before** `setup`.

For a user-supplied custom process, the agent reads only the named sources,
authors a pack if needed, and invokes
`setup --project PROJECT --pack FILE --workflow pack/workflow`.
Use `--project-id ID` to scope that workflow binding to an exact T3 project;
otherwise `--workflow` changes the selected source's root default. Existing child
bindings and other settings are preserved. Use `--userdata PATH` or
`--database PATH` for an explicitly identified nonstandard T3 source. Setup uses
configured paths or the standard `~/.t3/userdata`; it never scans session history
or personal policies to guess a process. An unsupported live platform gets a
clear failure; the existing offline export below remains available.

## Normal use after setup

The [tracking model](../README.md#tracking-model) is lightweight observation only.
Configure a workflow binding and share the generated reporting instructions once
through the agent's supported instruction mechanism. Continue starting tasks in
the usual agent interface. There is no workflow runner or special task-launch
command, and setup does not change T3 Code or provider source.

Inside T3, the instructions ask the agent to report its structured plan on each
run. Standalone sessions receive a reporting command containing the exact
provider, session and current execution token. The agent reports workflow node
transitions through that command; users do not type markers for every task.
The monitor validates node IDs and states against the activated workflow catalog.
A new execution gets a new token and clears previous step reports. Late reports
from an older execution are rejected.

Setup installs these local files, preserving unrelated settings:

| Agent | Integration | Activation |
| --- | --- | --- |
| Claude Code | `.claude/settings.local.json` lifecycle hooks | New session; allow project hooks through native trust controls |
| Codex | `.codex/hooks.json` lifecycle hooks | New trusted project session, hooks enabled |
| Antigravity | `.agents/hooks.json` named lifecycle hooks | New session with workspace hooks enabled |
| Pi | `.pi/extensions/t3-agent-workflow.js` | New trusted project session or `/reload` |

`.t3-agent-workflow/reporting.md` holds the local assignment and catalog reference.
`standaloneConnectors.status: installed` proves files were installed, not that a
provider loaded them. `standaloneConnectors.observed` confirms a session event;
`explicitStepReports: observed` confirms named reports. `structuredPlan` and
`markers` describe T3 plan observations only. An already-running session may not
load newly installed hooks. Provider trust, hook enablement and older unsupported
versions can prevent events; setup does not bypass those settings.

The HTTP monitor remains read-only. Hook/report processes write only its private
`live.sqlite` store, bounded to the newest 400 sessions. It polls at two-second
intervals. After 15 minutes without a report or lifecycle event, a nonterminal
session becomes unknown with a yellow explanation; long silent reasoning can
also trigger this notice. This does not claim the session failed. A native stop
observes response completion, not workflow completion. Missing final/error hooks
can leave a session unknown; explicit failed step reports remain supported.
See the [provider contracts](../t3-workflow-monitor/schemas/local-reports-v1.md).

If the connector cannot observe usable step reports, keep the agent's runtime
status and the workflow's yellow tracking notice visible. Do not add an execution
engine, infer steps from tool names, or claim deterministic step tracking as a
setup workaround.

## Start from a fresh clone

Python 3.10 or newer is required. Validation, authoring and offline export use only the Python standard library. Live monitoring requires Linux with Landlock ABI 3 or newer. Configuration writes use POSIX `flock` and directory `fsync`; Linux is the tested writer platform. Browser exports work on other platforms. No server build, package install or JavaScript toolchain is needed.

```bash
git clone https://github.com/Firstp1ck/t3-agent-workflow.git
cd t3-agent-workflow
mkdir -p .agent-workflow
cp t3-workflow-monitor/examples/minimal/pack.json .agent-workflow/pack.json
python3 -B t3-workflow-monitor/cli.py validate --pack .agent-workflow/pack.json
python3 -B t3-workflow-monitor/cli.py export \
  --pack .agent-workflow/pack.json --workflow lab-notes/publish-note \
  --output lab-note-reference.html
```

Open `lab-note-reference.html` directly in your browser to review the graph, guides, copy actions and references. This is an offline preview; it does not verify live tracking. The example has draft, check and publish steps, including a retry edge. Replace it with your actual process using the [pack contract](../t3-workflow-monitor/schemas/workflow-pack-v1.md) and its JSON Schema. Drafts are mutable. Activate a new version after each change to an already activated definition.

Keep shared pack definitions free of private paths or customer information. References use HTTPS or typed workflow targets. Validation never fetches a link. It warns about obvious private links using workflow/reference IDs, without repeating their URLs. Those warnings are a heuristic; review the sources before sharing. Packs contain data, never executable HTML or code imports.

## Activate and register bindings

The following command keeps Firstpick enabled, activates the lab-note pack and explicitly selects its suggested root/child bindings for source `t3-local`:

```bash
python3 -B t3-workflow-monitor/cli.py configure \
  --pack .agent-workflow/pack.json --use-suggestions lab-notes
python3 -B t3-workflow-monitor/cli.py doctor --smoke
./t3-workflow-monitor/start.sh
```

Open <http://127.0.0.1:8876/>. The doctor smoke check creates disposable data and a separate ephemeral server. It never uses port 8876. Its success verifies the fixture path, not your real provider's structured-plan reporting.

Configuration defaults to `$XDG_CONFIG_HOME/t3-agent-workflow/config.json`, or `~/.config/t3-agent-workflow/config.json` when XDG is unset. Every CLI command accepts `--config /absolute/path/config.json` **before** its command name. The server accepts the same flag. An explicit path wins over the user default. `configure` can create that path. Draft validation with `--pack`, `--pin` or `--settings` may also target a missing path without creating it. Loading an existing configuration for serving, diagnosis, export or validation without a proposed draft rejects an explicitly selected missing file. A missing user default allows the bundled Firstpick example. An existing invalid or incompatible configuration always fails clearly.

A running server uses one fixed generation. After activation or rollback, arrange a restart of the process you own, or rerun setup to restart only its identified monitor. For a foreground launch, stop it with Ctrl+C and run the same command again. An agent must report that a restart is needed and obtain any required authorization before touching an existing service. Never kill or replace another process because its port is occupied. `--port 8877` selects another port. Existing `start.sh`, direct `monitor.py` service commands, `--database`, `--userdata`, `--verbose` and `--tailscale-origin` remain available. No CLI command installs a monitor service. Only setup configures its scoped private Tailscale Serve proxy; configure, doctor and export do not change Tailscale. Only `setup --project` manages a scoped project reporting block; `configure`, `doctor` and `export` do not edit policies.

For project-specific defaults, author a private settings input outside your shared repository. Pass its path with `configure --settings /private/path/settings.json`. This replaces the complete source/project registration section, preserving enabled packs and their registry. Example:

```json
{
  "selectedSource": "t3-local",
  "sources": {
    "t3-local": {
      "bindings": {"rootDefault": "firstpick/main", "childDefault": "firstpick/delegate"}
    }
  },
  "projects": [
    {
      "sourceId": "t3-local",
      "projectId": "opaque-id-from-t3",
      "bindings": {"rootDefault": "lab-notes/publish-note", "childDefault": null}
    }
  ]
}
```

Project fields override source fields, then enabled Firstpick defaults. Missing fields inherit; `null` disables a default. A project is exactly the pair of source ID and opaque T3 project ID. Names, working directories and filesystem prefixes never match projects. Source IDs match `[a-z][a-z0-9-]{0,31}` and cannot contain colons. Project IDs may contain colons. No project crawling occurs. Multiple registrations do not aggregate servers; each monitor reads one explicitly selected source.

Each source can also contain private absolute `database` and `userdata` paths. The server uses `selectedSource` unless `--source SOURCE` selects another registered source. Explicit `--database` and `--userdata` override configured paths. An explicit userdata argument without a database selects `statev2.sqlite` inside that userdata directory. Local paths and registration data never enter the page, API or reference export. `--use-suggestions PACK` copies the active pack's hints into the selected source and overrides its corresponding binding fields. Without that flag, suggestions are inert.

## Give agents reporting instructions

`configure` prints the immutable generated instruction file's path and an exact local change summary. Read that file and give each agent a scoped reference to it. Preserve existing policies. If a project file must change, show the proposed addition and preserve the original separately; this tool never edits it. Include the relevant reporting instructions and assigned workflow in each child brief.

Every run must report its full relevant structured plan again, including runs started by delegation or wakeups. Put one marker in each plan step. Keep one entry per node ID and update it in place through retries:

```text
[workflow:lab-notes/publish-note/draft] Record the observation
[workflow:lab-notes/publish-note/check] Check reproducibility
[workflow:lab-notes/publish-note/publish] Archive the checked note
```

Select one workflow target per run. Assignment roles do not select workflows. A missing plan, a malformed plan, and an unmarked valid plan have different evidence meanings. Invalid, mixed or unavailable explicit markers suppress defaults. Unknown node IDs stay neutral with a diagnostic. The current run's own blocked/failed status overlays its reported ongoing steps; it does not declare every parallel task individually failed.

Use the actual structured-plan tool and status vocabulary supported by the provider. Tool names and support may be unknown. The T3 adapter currently recognizes `completed`, `running`, `in_progress`, `inProgress`, `active`, `pending`, `blocked` and `failed`; unrecognized values are unknown. This list is an observation mapping, not a promise that every provider emits these values. Chat text is not plan evidence. Generated instructions cannot enforce harness behavior or make a provider expose a plan tool.

## Versions, exact pins and migration

Stable markers follow a pack's active version. Optional exact pins use `[workflow:lab-notes@1.0.0/publish-note/draft]`. Only enabled exact versions resolve. Use `configure --pin old-pack.json` to enable an older snapshot without changing the active version; `configure --active lab-notes@1.0.0` explicitly selects an enabled version. `configure --disable lab-notes@1.0.0` removes that version from the enabled catalog and removes its active selection if needed. Bindings or typed references that would become invalid block the operation.

Activated snapshots are immutable and addressed by SHA-256 of normalized JSON. Whitespace and object key order do not change that digest. Any changed definition under an already registered pack ID and version is rejected, including after disabling, rollback or restart. Increment the patch version for compatible wording/link changes. Removing or renaming workflow/node IDs requires a higher major version and produces migration warnings. Changed workflow content and node definitions produce review warnings. Explicitly selecting an already registered older snapshot can also produce removal/migration warnings; it does not rewrite that immutable version. Review the old and new definitions: software cannot prove that a stable ID kept its meaning. A changed meaning requires a new ID.

For migration from the bundled monitor, no configuration is required to keep the full Firstpick example working. Legacy markers such as `[workflow:worker/role-step-3]` still use explicit Firstpick aliases, including case-sensitive `Explore`. Prefer new pack/workflow/node markers for custom definitions. API state is now schema 2; reload old tabs after replacing the server. The retained legacy `index.html` is for an existing old process only. New servers and exports use the generic renderer.

## Rollback and recovery

```bash
python3 -B t3-workflow-monitor/cli.py configure --rollback
# With an explicit pointer:
python3 -B t3-workflow-monitor/cli.py --config /private/path/config.json configure --rollback
```

Rollback restores the previous effective configuration, including enabled versions, active selections, source paths and bindings. The first activation has a persisted bundled baseline to restore. The permanent version registry and snapshots remain. Rollback creates another complete generation; it does not edit arbitrary agent instructions or project policies. Restart requirements are the same as activation.

Only the CLI writes configuration. It takes an exclusive directory lock, validates all packs, references, registrations, aggregate catalog bytes, safely escaped reference bytes and the complete live page including its embedded offline copy. It writes immutable snapshots, instructions and generations before publishing the small active pointer last. A process interruption leaves the old or new complete generation usable. Extra unreferenced files are harmless; there is no garbage collector. A second writer fails with a lock diagnostic and can be retried after the first exits.

Corrupt registry entries, snapshots, instructions or the immediate previous generation block loading and rollback. The server never repairs them and never silently switches to another workflow. Preserve the full private configuration directory in backups. Diagnose a corruption error and recover a coherent backup deliberately; deleting a registry to reuse an old version defeats the identity contract. See the [persisted format](../t3-workflow-monitor/schemas/configuration-v1.md).

## Diagnose capabilities and export safely

```bash
python3 -B t3-workflow-monitor/cli.py doctor
python3 -B t3-workflow-monitor/cli.py doctor --smoke
# Deliberately read the selected real source, returning aggregate results only:
python3 -B t3-workflow-monitor/cli.py doctor --source-check
# Or deliberately diagnose an explicit source path:
python3 -B t3-workflow-monitor/cli.py doctor --source-check \
  --userdata /absolute/path/to/t3/userdata
python3 -B t3-workflow-monitor/cli.py export \
  --select lab-notes@1.0.0 --workflow lab-notes/publish-note --output lab-note.html
```

Doctor reports configuration, connection, read-only platform, structured-plan observation and marker observation separately. Without `--source-check`, it never opens the selected real database. A passing fixture does not change unknown live capabilities into verified ones. Even an observed marker proves only that the sampled current plans contain resolvable markers, not future provider compliance. Missing plans remain unknown rather than unsupported. Runtime-role inference is unsupported. Recognized plan status values are reported only as observations from bounded sampled previews, with a boolean for unrecognized values. Unrecognized status text is never echoed. This does not establish the provider's complete vocabulary. Real-source diagnosis uses the same Landlock and read-only SQLite boundary as the monitor and prints counts/status only, never titles, prompts, results or paths. A connection/platform/configuration failure exits nonzero.

`doctor --smoke-port PORT` is available for deliberate collision testing with `--smoke`. Its default is 0, and 8876 is always rejected. A collision fails the fixture without contacting, stopping or replacing the occupied service. Every temporary process is stopped by its own handle.

Configured export requires explicit `--select pack@version` entries. It includes only those packs and typed workflow-reference targets they require. Inert setup suggestions are omitted from the portable copies, so their catalog digests describe the exported definitions rather than the activation snapshots. Older enabled versions can be selected with pinned `--workflow` references. Draft `--pack` exports bypass private config and require the full public typed-reference set as explicit draft inputs. No sessions, registrations, local theme wallpaper or source paths are exported. Colors use the portable theme. The output is one offline CSP-restricted HTML file; links open only when the reader chooses them.

A setup handoff should give the URL, changed files, instruction path, rollback command, preview result, connection result, observed plan/marker capabilities and pending restart. Call out unknown capabilities and platform limitations. Do not describe fixture tests as live-userdata verification.
