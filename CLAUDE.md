# t3-agent-workflow

Read [AGENTS.md](AGENTS.md) for the one-request setup procedure and project rules.

<!-- t3-agent-workflow:begin -->
## Workflow progress reporting

For tasks using a configured workflow, read the reporting instructions at "/home/firstpick/.config/t3-agent-workflow/config.json.d/instructions/d6f485714e8898b0d1170ccb6d8729c3e357234123558b2ce6eeca1e1e1fdca4".
Use the normal agent interface. Inside T3 use its supported structured-plan tool; standalone sessions use the exact reporting command injected by their native connector (see .t3-agent-workflow/reporting.md). Report only observed progress; keep missing evidence explicit.
Default root workflow: firstpick@1.0.0/main.
Default child reference: firstpick@1.0.0/delegate. An explicit task or child-brief assignment takes precedence over these defaults.
Include the assigned workflow and reporting reference in child briefs.
<!-- t3-agent-workflow:end -->
