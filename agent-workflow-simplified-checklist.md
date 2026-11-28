# Simplified agent workflow checklist

Policy snapshot: 28 November 2026. Use one agent for routine changes, plan substantial work, and follow current runtime and project instructions.

## 1. Define the outcome

Turn the request into a result you can check.

- [ ] Read the request and earlier decisions.
- [ ] State the result, scope, and evidence of success.
- [ ] Ask only for required missing information; continue independent work.

Leave with: A concrete deliverable and clear success criteria.

## 2. Read the active context

Ground the task in the current project, not assumptions.

- [ ] Read the instructions that apply to this project and runtime.
- [ ] Inspect relevant files, callers, current tools, and repository state.
- [ ] Verify remembered technical claims against current evidence.

Leave with: A short set of verified facts and applicable rules.

## 3. Choose the task route

Use the smallest workflow that fits the task.

- [ ] Use normal project rules for routine features and fixes.
- [ ] Load a skill when its scope matches the task.
- [ ] Plan substantial work; add independent review for consequential authorization, data, migration, or recovery changes.

Leave with: The relevant skills and a proportionate approach.

## 4. Select available tools

Choose tools that are available in this session.

- [ ] Check the live tool catalog and each selected tool schema.
- [ ] Prefer the relevant connected service when it supports the task.
- [ ] Verify access before depending on a service; distinguish configuration from health.

Leave with: A usable tool path and explicit access gaps.

## 5. Plan and authorize

Make the work concrete and keep it within the agreed scope.

- [ ] Use a short plan for nontrivial work.
- [ ] Preserve existing changes and make the smallest coherent change.
- [ ] Use authorization already given; ask only for a remaining consequential action that lacks it.

Leave with: A reviewable plan or change with authorization gaps resolved.

## 6. Own the execution

Give every change one clear owner.

- [ ] Use one agent for routine changes; delegate only when permitted and useful for independent workstreams.
- [ ] Give delegated work a bounded scope, write boundary, deliverable, and checks.
- [ ] Isolate concurrent writers and verify actual child output before integration.

Leave with: Inspectable work with a clear owner and validation evidence.

## 7. Verify the behavior

Prove the requested behavior at its real boundary.

- [ ] Check observable behavior against an expected result.
- [ ] Run the relevant project checks and inspect changed GUI states when applicable.
- [ ] Confirm failures before fixing them; recheck accepted fixes and report unverified scope.

Leave with: Passing relevant checks, or an explicit gap with evidence.

# Conditional review branch

After step 7, use R1 to select the required route. Skip to step 8 when formal review is not required. R7 is the blocker exit; do not treat it as a passed gate.

## R1. Decide whether review is required

Add the review gate the task actually requires.

- [ ] Read explicit review requirements and identify consequential authorization, data, migration, or recovery changes.
- [ ] Distinguish ordinary implementation review from an explicitly invoked workflow.
- [ ] Skip formal review only when it is not required; report missing mandatory capability.

Leave with: An explicit review route, required slots, and round limit.

## R2. Prepare the review contract

Give an independent reviewer a specific question and evidence.

- [ ] Provide the candidate, contract, expected behavior, actual checks, and review boundaries.
- [ ] Use fresh context and a reviewer who reports findings without editing the target.
- [ ] Respect requested models and counts; use only an authorized provider fallback after a qualifying failure.

Leave with: A bounded brief with reviewer selection and verified capability.

## R3. Run the first independent review

Find demonstrated defects in the agreed contract.

- [ ] Trace the user outcome against an independent expected result.
- [ ] Report reachable defects with file, line, reproduction, or violated requirement.
- [ ] Separate pre-existing weaknesses and unverified hypotheses from confirmed findings.

Leave with: Prioritized findings with concrete evidence.

## R4. Assess every finding

A reviewer suggestion needs a recorded, evidence-based decision.

- [ ] Trace each finding in the current candidate before requesting a fix.
- [ ] Accept, reject, defer, or request evidence, with a reason for each decision.
- [ ] Keep deferred blockers and missing mandatory evidence visible; proceed only when the gate is clear.

Leave with: A finding ledger with accepted fixes and unresolved gates.

## R5. Fix accepted findings

Correct confirmed issues with one implementation owner.

- [ ] Give the owner the accepted findings, expected behavior, and write boundary.
- [ ] Make the smallest coherent correction while preserving existing work.
- [ ] Run affected behavior checks and record results before independent recheck.

Leave with: A changed candidate and passing affected checks.

## R6. Recheck within the round limit

Verify the fixes without starting an open-ended review loop.

- [ ] Use fresh context with original findings, dispositions, fixes, and check results.
- [ ] For ordinary round 2, limit findings to unresolved round-1 issues, fix regressions, or demonstrated data-loss, security, or default-access defects.
- [ ] Respect the active round limit; a clear review gate still does not authorize shipping.

Leave with: An evidenced review decision or a precise remaining blocker.

## R7. Report a blocked review gate

Make the remaining decision clear without claiming completion.

- [ ] State the unresolved requirement, evidence, candidate, and completed review rounds.
- [ ] Stop at the active review limit and preserve the work.
- [ ] Record an explicit waiver or approved alternative before bypassing a mandatory gate.

Leave with: A blocker report with evidence and the needed next action.

# Complete the outcome

## 8. Deliver the outcome

Hand back something the next person can use.

- [ ] Save and link the requested artifact or result.
- [ ] Summarize what changed, what was checked, and what remains uncertain.
- [ ] Complete and monitor authorized external actions; archive verified plans and save knowledge only when appropriate.

Leave with: The requested artifact or change, checks, and remaining gaps.
