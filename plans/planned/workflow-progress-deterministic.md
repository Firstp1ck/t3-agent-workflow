# Proposed: runtime-owned workflow progress

Status: proposed, not implemented. This extends the monitor's current read-only
contract and requires a coordinated T3 integration.

## Problem and evidence

The monitor maps explicit `[workflow:pack/workflow/node]` markers from structured
plans to nodes. Without markers, it knows the turn lifecycle but cannot identify
which named workflow step executed. Publishing this task's marked plan restored
live progress immediately. Policy instructions alone cannot guarantee reporting.

The inspected T3 source persists `plan.updated` events, but its
`OrchestrationV2PlanStep` contract has only a task step ID, text, status, and timing;
there is no typed reference to a workflow pack/node. This describes the inspected
checkout, not a verified new capability of the running installed server.

## Recommended contract

1. At workflow start, the orchestrator pins a workflow version and creates node
   state keyed by source, thread, workflow execution, node ID, and attempt ID.
   Workflow selection must be explicit, through configuration or user choice.
2. The runtime starts a bounded execution assigned to a node. It persists the
   start before dispatch and turns that node yellow. Individual tools within an
   unconstrained agent turn do not imply a workflow transition.
3. Completion comes from the assigned execution's stated completion gate. A
   successful provider turn alone proves only that the turn ended. Tests, builds
   and delegated jobs can use their actual outcomes; reasoning-only steps need
   an explicit completion operation and remain dependent on that declaration.
4. Persist terminal success as completed (green) and terminal failure as failed
   (red). Blocked status remains separately attributable. Pending, skipped,
   interrupted and unknown steps must not be presented as successful.
5. Retries create a new attempt for the same node. Reject late outcomes from
   superseded attempts; unrelated parallel nodes retain their own states. Replay
   persisted transitions after reconnect/restart without inventing completion.
6. The monitor reads these structured projections directly and maps the typed
   states to its existing colors. Keep legacy marker plans supported for sources
   without runtime-owned workflow records, with their reporting origin visible.

## Scope and verification before implementation

Inspect current T3 commands/events, provider adapters, storage/replay contracts,
runtime capabilities and callers. Pin the supported server version. Keep live
userdata untouched in development. This repository remains a read-only consumer;
it must not write a parallel workflow truth into T3's database.

Use independent worked expectations for sequential and parallel workflows,
failure, retry, stale outcomes, and restart recovery. Verify one real execution
from assignment through persisted state to the rendered green/yellow/red node.
Verify missing capability and missing assignments remain explicit and neutral.

An alternative within the existing monitor is to render the actual structured
task plan as its own diagram. It needs no mapping to reference nodes, but still
depends on the provider emitting plan updates and does not guarantee execution
of the fixed reference workflow.
