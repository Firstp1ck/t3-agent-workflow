# Local observations v1

Standalone monitoring uses supported native integrations and an explicit report
CLI. It does not launch an agent, run a workflow, read transcripts, intercept
tools, or modify T3/provider source. The writer processes are separate from the
Landlock-restricted HTTP reader. No writable HTTP route is added.

## Provider contracts

| Provider | Project integration | Events consumed | Identity |
| --- | --- | --- | --- |
| Claude Code | `.claude/settings.local.json` | UserPromptSubmit → ongoing; Stop → finished response; StopFailure → failed; SessionEnd → interrupted if still active | `session_id`, native `prompt_id` when present; local execution token per prompt |
| Codex | `.codex/hooks.json` | UserPromptSubmit → ongoing; Stop → finished response; Interrupt/SessionEnd → interrupted if still active | `session_id`, native `turn_id`, local execution token |
| Antigravity | `.agents/hooks.json`, named `t3-agent-workflow` entry | PreInvocation starts/reuses execution; Stop maps model_stop/error/other to finished/failed/interrupted; fullyIdle=false stays waiting | `conversationId`; local execution token until terminal Stop |
| Pi | `.pi/extensions/t3-agent-workflow.js` | before_agent_start → ongoing; agent_settled → finished/aborted/last-response error; session_shutdown closes | `ctx.sessionManager.getSessionId()`; local execution token |

Primary contracts: [Claude hooks](https://code.claude.com/docs/en/hooks),
[Codex hook discovery](https://github.com/openai/codex/blob/main/codex-rs/hooks/src/engine/discovery.rs)
and [input/output schemas](https://github.com/openai/codex/blob/main/codex-rs/hooks/src/schema.rs),
[Antigravity hooks](https://antigravity.google/docs/hooks),
[Pi extensions](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/extensions.md).
Local tooling inspected: Codex 0.172.0, Claude Code 2.1.332, Pi 1.6.0. Pi's
`agent_settled` support is required; `agent_end` can precede retries and is not used.
Older agents without these contracts are unsupported. Project trust and enabled
hooks/extensions are required. Setup does not change global settings or bypass
trust. No external model calls are required for setup or the verification suite.

Lifecycle events are observations, not authoritative workflow execution. Stop
hooks can precede another hook requesting continuation; failure/interrupt delivery
differs by provider. Codex exposes no consumed final-error event here. Native
subagent payloads with `agent_id` are excluded rather than merged into a root;
standalone child lineage is unsupported. T3 retains its existing family adapter.
Disabled hooks, an old provider, a sandbox denying the private-store write, a
crash, or a session started before setup can produce missing observations.

## Reporting and persistence

Setup creates `live.sqlite` alongside the private configuration pointer. Writers
use one-second SQLite lock timeouts, `BEGIN IMMEDIATE`, and atomic commits. New
stores use DELETE journaling so the HTTP reader need not create WAL/SHM files.
Unknown store versions are rejected, never reset. To recover a damaged store,
stop the owned monitor, preserve the store for diagnosis and rerun setup after
repair or an explicitly authorized replacement. Setup does not delete history.

The native start event injects a shell-quoted command for:

```text
cli.py --config CONFIG report --provider PROVIDER --session SESSION --run TOKEN
  --project PROJECT --workflow PACK/WORKFLOW --steps '{"NODE":"ongoing"}'
```

Each report is a delta over that execution's node states. One workflow target per
execution, exact configured nodes and canonical states are required. The store
accepts no arbitrary plan text. New executions clear prior node evidence; stale
execution tokens, cross-project session reuse, closed-run reports, unknown
nodes and invalid states are rejected without committing. Canonical states are
pending, queued, ongoing, waiting, blocked, finished, failed, interrupted,
cancelled, skipped and unknown. No lifecycle event completes workflow nodes.
Claude/Codex Stop observes response completion: another hook may continue that
same execution. An explicit report with its still-current token can therefore
resume it. SessionEnd, Interrupt or failure closes it; a new prompt replaces its
token. Late Stop events cannot reopen a closed execution.

Input is capped at 1 MiB, stored records at 64 KiB, 256 nodes per execution,
400 newest provider/session records per private config. The store is local to one
OS user and is not a multi-user authentication boundary. The native provider and
session form the identity; random execution tokens prevent accidental late
reports, not malicious writes by that same OS user. Prompts, transcript paths,
messages, error details and tool outputs are discarded before persistence.

After 15 minutes without an event/report, a nonterminal lifecycle becomes unknown.
Previously reported node states remain explicit historical evidence and a yellow
notice explains the stale observation. Silent long-running work can also expire;
there is no heartbeat process or per-tool hook overhead. Terminal observations
do not expire. A missed terminal event never becomes an invented completion.

## Live API additions

`CombinedSampler` merges local observations with the existing T3 sampler. The
v2 envelope optionally adds `sources` with independent source health; `kind`
distinguishes `t3` from `local-report` even when a configured ID matches. At most
400 agents are returned, local records first; source truncation remains visible.
Project hooks can also fire inside T3. When its optional provider-thread table
records a unique strong native session identity with a matching provider and
driver, the T3 card replaces the duplicate local card at the same display
priority. T3 owns that card's title, lineage, runtime state and settlement.
The private observation record is preserved. Native identity metadata is not
added to the public API. Missing, weak, ambiguous or mismatched identities leave
the local observation separate, as does stale or unavailable T3 data. Matching
does not use titles, timestamps, prompts or transcripts.
The global connection can be connected through local observations while T3 is
unavailable. Each agent optionally carries `observation`:

```json
{"kind":"local-report","stale":false,"event":"report"}
```

Kinds are `local-report` and `t3`; events are start/stop/waiting/error/close/report
or T3's snapshot. Identity uses `local-PROVIDER:thread:SESSION`; if the configured
T3 source uses that ID, the local source gets the `report-` prefix. The configured
reference is shown before reports arrive; explicit reports use the existing
marker resolver. Its six resolution values and step color contract are unchanged.
`planAvailability=inspected` means the explicit report collection was inspected,
not that a provider-native plan tool was observed. Setup distinguishes native
T3 `structuredPlan`/`markers` from `explicitStepReports` and connector observations.
