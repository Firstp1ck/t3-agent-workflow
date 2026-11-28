"""Regressions for the accepted round-1 review findings, BUG-001 to BUG-025.

Each test names the finding it pins. Fixtures are real SQLite databases in the
statev2 shape from test_monitor.py. Landlock is exercised only in child
processes; the test runner itself is never restricted.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import monitor as m  # noqa: E402
from test_monitor import current_node, workflow_id, SECRET, Fixture, FixtureCase, by_id, snapshot  # noqa: E402

MONITOR_DIR = Path(__file__).resolve().parent.parent
PROMPT = "PROMPT-SENTINEL-41c9 summarize the private plan"


def roots_of(snap: m.Snapshot) -> list[str]:
    return [a["id"] for a in snap.agents if a["parentId"] is None]


class CurrentRunTests(FixtureCase):
    """BUG-001 and N1: current-run selection."""

    def test_queued_turn_after_completed_turn_does_not_borrow_its_plan(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "completed")
        self.fx.plan("p1", "root", "r1", [("[workflow:main/done] Done", "completed")])
        self.fx.run("r2", "root", 2, "queued")
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["runtimeStatus"], "queued")
        self.assertEqual(agent["status"], "ongoing")
        self.assertEqual(agent["reportedProgress"], {})
        self.assertEqual(agent["taskPlan"], [])

    def test_running_turn_wins_over_a_deep_queue(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.plan("p1", "root", "r1", [("[workflow:main/step-3] Work", "running")])
        for ordinal in range(2, 8):
            self.fx.run(f"q{ordinal}", "root", ordinal, "queued")
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["runtimeStatus"], "running")
        self.assertEqual(agent["reportedProgress"], {"step-3": "ongoing"})
        self.assertIn("follow-up queued", agent["activity"])

    def test_older_orphan_queued_run_does_not_reopen_a_newer_finished_turn(self) -> None:
        self.fx.thread("root")
        self.fx.run("r-old", "root", 1, "queued")
        self.fx.run("r-new", "root", 2, "completed")
        self.fx.plan("p", "root", "r-new", [("[workflow:main/done] Done", "completed")])
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["status"], "finished")
        self.assertEqual(agent["runtimeStatus"], "completed")
        self.assertNotIn("queued", agent["activity"])
        self.assertEqual(agent["reportedProgress"], {"done": "finished"})

    def test_older_orphan_queued_run_does_not_mark_the_family_active(self) -> None:
        self.fx.thread("old")
        self.fx.run("r-old-q", "old", 1, "queued")
        self.fx.run("r-old-done", "old", 2, "completed")
        conn = m.open_readonly(self.fx.path)
        try:
            self.assertNotIn("old", m.active_thread_ids(conn, {"old": None}))
        finally:
            conn.close()

    def test_request_of_an_older_run_does_not_block_the_current_one(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "waiting")
        self.fx.request("q-old", "root", "r1", "approval")
        self.fx.run("r2", "root", 2, "running")
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["runtimeStatus"], "running")
        self.assertEqual(agent["status"], "ongoing")
        self.assertIsNone(agent["reason"])


class FamilyBudgetTests(FixtureCase):
    """BUG-002, BUG-016, BUG-017 and N4: active work survives the 80-root and 400-agent limits."""

    def test_active_child_of_a_capped_family_is_kept_and_parent_stays_working(self) -> None:
        self.fx.thread("root")
        self.fx.run("r", "root", 1, "completed")
        for i in range(m.MAX_AGENTS + 1):
            self.fx.thread(f"c{i:03d}", parent="root")
            self.fx.run(f"rc{i:03d}", f"c{i:03d}", 1, "running" if i == 0 else "completed")
        snap = snapshot(self.fx)
        agents = by_id(snap)
        self.assertEqual(len(snap.agents), m.MAX_AGENTS)
        self.assertTrue(snap.truncated)
        self.assertEqual(agents["t3-local:thread:c000"]["status"], "ongoing")
        self.assertEqual(agents["t3-local:thread:root"]["status"], "ongoing")

    def test_active_native_child_is_kept_at_the_cap(self) -> None:
        self.fx.thread("root")
        self.fx.run("r", "root", 1, "completed")
        for i in range(m.MAX_AGENTS):
            self.fx.thread(f"c{i:03d}", parent="root")
            self.fx.run(f"rc{i:03d}", f"c{i:03d}", 1, "completed")
        self.fx.subagent("native-live", "root", child=None, status="running", origin="provider_native")
        snap = snapshot(self.fx)
        agents = by_id(snap)
        self.assertEqual(len(snap.agents), m.MAX_AGENTS)
        self.assertTrue(snap.truncated)
        self.assertEqual(agents["t3-local:subagent:native-live"]["status"], "ongoing")
        self.assertEqual(agents["t3-local:thread:root"]["status"], "ongoing")

    def test_active_descendant_cut_by_the_budget_keeps_its_ancestors_working(self) -> None:
        self.fx.thread("old-root")
        self.fx.run("r-old", "old-root", 1, "completed")
        self.fx.thread("old-child", parent="old-root")
        self.fx.run("r-oc", "old-child", 1, "completed")
        self.fx.thread("old-grand", parent="old-child")
        self.fx.run("r-og", "old-grand", 1, "running")
        # A newer active family takes all but two slots, so the cut falls below old-child.
        self.fx.thread("big")
        self.fx.run("r-big", "big", 1, "running")
        for i in range(m.MAX_AGENTS - 3):
            self.fx.thread(f"b{i:03d}", parent="big")
            self.fx.run(f"rb{i:03d}", f"b{i:03d}", 1, "running")
        snap = snapshot(self.fx)
        agents = by_id(snap)
        self.assertTrue(snap.truncated)
        self.assertNotIn("t3-local:thread:old-grand", agents)
        self.assertEqual(agents["t3-local:thread:old-child"]["status"], "ongoing")
        self.assertIn("delegate is still active", agents["t3-local:thread:old-child"]["activity"])
        self.assertEqual(agents["t3-local:thread:old-root"]["status"], "ongoing")

    def test_pending_root_is_prioritized_like_other_active_roots(self) -> None:
        self.fx.thread("pending-root")
        self.fx.run("r-p", "pending-root", 1, "pending")
        for i in range(m.MAX_ROOTS + 5):
            self.fx.thread(f"t{i:03d}")
            self.fx.run(f"r{i:03d}", f"t{i:03d}", 1, "completed")
        snap = snapshot(self.fx)
        self.assertEqual(roots_of(snap)[0], "t3-local:thread:pending-root")
        self.assertEqual(by_id(snap)["t3-local:thread:pending-root"]["status"], "ongoing")

    def test_exact_agent_budget_omitting_another_root_is_partial(self) -> None:
        self.fx.thread("older")
        self.fx.thread("full")
        for i in range(m.MAX_AGENTS - 1):
            self.fx.thread(f"f{i:03d}", parent="full")
        snap = snapshot(self.fx)
        self.assertEqual(len(snap.agents), m.MAX_AGENTS)
        self.assertNotIn("t3-local:thread:older", by_id(snap))
        self.assertTrue(snap.truncated)

    def test_family_that_fits_exactly_is_not_partial(self) -> None:
        self.fx.thread("full")
        for i in range(m.MAX_AGENTS - 1):
            self.fx.thread(f"f{i:03d}", parent="full")
        snap = snapshot(self.fx)
        self.assertEqual(len(snap.agents), m.MAX_AGENTS)
        self.assertFalse(snap.truncated)


class SubagentLinkTests(FixtureCase):
    """BUG-003 (F2), BUG-020 and BUG-021: deduplication, orphans and lineage validation."""

    def test_records_for_one_archived_child_collapse_to_the_newest(self) -> None:
        self.fx.thread("root")
        self.fx.run("r", "root", 1, "completed")
        self.fx.thread("gone", parent="root", archived=True)
        self.fx.subagent("s-old", "root", child="gone", status="running", updated="2026-11-27T00:00:00.000Z")
        self.fx.subagent("s-new", "root", child="gone", status="completed", updated="2026-11-27T02:00:00.000Z")
        snap = snapshot(self.fx)
        children = [a for a in snap.agents if a["parentId"] == "t3-local:thread:root"]
        self.assertEqual([a["id"] for a in children], ["t3-local:subagent:s-new"])
        self.assertEqual(children[0]["status"], "finished")
        self.assertEqual(by_id(snap)["t3-local:thread:root"]["status"], "finished")

    def test_native_records_without_child_stay_independent(self) -> None:
        self.fx.thread("root")
        self.fx.run("r", "root", 1, "completed")
        self.fx.subagent("n1", "root", child=None, status="completed", origin="provider_native")
        self.fx.subagent("n2", "root", child=None, status="completed", origin="provider_native")
        ids = {a["id"] for a in snapshot(self.fx).agents}
        self.assertTrue({"t3-local:subagent:n1", "t3-local:subagent:n2"} <= ids)

    def test_record_naming_an_unrelated_thread_does_not_change_it(self) -> None:
        self.fx.thread("a")
        self.fx.run("ra", "a", 1, "completed")
        self.fx.thread("b")
        self.fx.run("rb", "b", 1, "completed")
        self.fx.subagent("cross", "a", child="b", status="running")
        self.fx.subagent("self", "a", child="a", status="running")
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents["t3-local:thread:a"]["status"], "finished")
        self.assertEqual(agents["t3-local:thread:b"]["status"], "finished")
        self.assertIsNone(agents["t3-local:thread:b"]["parentId"])
        self.assertNotIn("t3-local:subagent:cross", agents)

    def test_record_from_another_parent_does_not_merge_into_a_child(self) -> None:
        self.fx.thread("p1")
        self.fx.run("r1", "p1", 1, "completed")
        self.fx.thread("p2")
        self.fx.run("r2", "p2", 1, "completed")
        self.fx.thread("kid", parent="p1")
        self.fx.run("rk", "kid", 1, "completed")
        self.fx.subagent("wrong-parent", "p2", child="kid", status="running", title="Wrong")
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents["t3-local:thread:kid"]["status"], "finished")
        self.assertNotEqual(agents["t3-local:thread:kid"]["title"], "Wrong")
        self.assertEqual(agents["t3-local:thread:p1"]["status"], "finished")
        self.assertEqual(agents["t3-local:thread:p2"]["status"], "finished")

    def test_active_orphan_of_an_archived_parent_heads_its_own_family(self) -> None:
        self.fx.thread("parent", archived=True)
        self.fx.thread("orphan", parent="parent", title=PROMPT)
        self.fx.run("ro", "orphan", 1, "running")
        self.fx.thread("orphan-kid", parent="orphan")
        snap = snapshot(self.fx)
        agents = by_id(snap)
        orphan = agents["t3-local:thread:orphan"]
        self.assertIsNone(orphan["parentId"])
        self.assertEqual(workflow_id(orphan), "delegate")
        self.assertEqual(orphan["status"], "ongoing")
        self.assertEqual(orphan["title"], m.CHILD_TITLE)
        self.assertEqual(agents["t3-local:thread:orphan-kid"]["parentId"], "t3-local:thread:orphan")
        self.assertNotIn(PROMPT, json.dumps(snap.agents))

    def test_settled_orphan_stays_hidden_with_its_archived_parent(self) -> None:
        self.fx.thread("parent", archived=True)
        self.fx.thread("orphan", parent="parent")
        self.fx.run("ro", "orphan", 1, "completed")
        self.assertEqual(snapshot(self.fx).agents, [])


class PendingRequestTests(FixtureCase):
    """BUG-004 and N6: requests join the exact current run before any bound."""

    def test_request_without_a_run_does_not_block(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.request("q-null", "root", None, "approval")
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["status"], "ongoing")
        self.assertIsNone(agent["reason"])

    def test_unrelated_requests_cannot_push_out_the_current_approval(self) -> None:
        for i in range(m.MAX_PENDING_ROWS + 200):
            self.fx.request(f"noise{i:04d}", f"elsewhere{i % 7}", f"r-elsewhere{i}", "user_input")
        self.fx.thread("root")
        self.fx.run("r-old", "root", 1, "completed")
        for i in range(30):
            self.fx.request(f"stale{i}", "root", "r-old", "user_input")
        self.fx.run("r-now", "root", 2, "waiting")
        self.fx.request("q-now", "root", "r-now", "command")
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["status"], "blocked")
        self.assertEqual(agent["reason"], "Waiting for approval")

    def test_observed_request_kinds_get_specific_wording(self) -> None:
        expected = {"command": "Waiting for approval", "file-change": "Waiting for approval",
                    "permission": "Waiting for approval", "mcp-elicitation": "Waiting for user input",
                    "user_input": "Waiting for user input", "auth_refresh": "Waiting for a runtime request"}
        for i, kind in enumerate(expected):
            self.fx.thread(f"t{i}")
            self.fx.run(f"r{i}", f"t{i}", 1, "waiting")
            self.fx.request(f"q{i}", f"t{i}", f"r{i}", kind)
        agents = by_id(snapshot(self.fx))
        for i, (kind, reason) in enumerate(expected.items()):
            self.assertEqual(agents[f"t3-local:thread:t{i}"]["reason"], reason, kind)
            self.assertEqual(agents[f"t3-local:thread:t{i}"]["status"], "blocked", kind)


class MarkerEvidenceTests(FixtureCase):
    """BUG-005 and BUG-025: conflicting or cut evidence never paints a node."""

    def plan_agent(self, steps: list[tuple[str, str]]) -> dict:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.plan("p1", "root", "r1", steps)
        return by_id(snapshot(self.fx))["t3-local:thread:root"]

    def test_pending_and_completed_for_one_node_stay_neutral(self) -> None:
        agent = self.plan_agent([("[workflow:main/step-1] a", "pending"), ("[workflow:main/step-1] a", "completed")])
        self.assertEqual(agent["reportedProgress"], {})

    def test_unknown_status_conflicts_with_completed(self) -> None:
        agent = self.plan_agent([("[workflow:main/step-1] a", "completed"), ("[workflow:main/step-1] a", "mystery")])
        self.assertEqual(agent["reportedProgress"], {})

    def test_conflict_beyond_the_display_cap_is_detected(self) -> None:
        filler = [(f"plain step {i}", "completed") for i in range(m.MAX_PLAN_STEPS - 1)]
        agent = self.plan_agent([("[workflow:main/done] Done", "completed"), *filler,
                                 ("[workflow:main/done] Done", "pending")])
        self.assertNotIn("done", agent["reportedProgress"])
        self.assertEqual(len(agent["taskPlan"]), m.MAX_PLAN_STEPS)

    def test_marker_in_step_26_counts_but_is_not_displayed(self) -> None:
        filler = [(f"plain step {i}", "completed") for i in range(m.MAX_PLAN_STEPS)]
        agent = self.plan_agent([*filler, ("[workflow:main/step-8] Ship", "running")])
        self.assertEqual(agent["reportedProgress"], {"step-8": "ongoing"})
        self.assertEqual(current_node(agent), "step-8")
        self.assertEqual(len(agent["taskPlan"]), m.MAX_PLAN_STEPS)

    def test_marker_after_long_step_text_is_seen(self) -> None:
        agent = self.plan_agent([("x" * 2000 + " [workflow:main/step-1] a", "completed"),
                                 ("[workflow:main/step-1] a", "running")])
        self.assertEqual(agent["reportedProgress"], {})

    def test_oversized_newest_plan_gives_unknown_not_an_older_plan(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.plan("p-old", "root", "r1", [("[workflow:main/step-1] a", "completed")])
        self.fx.plan("p-big", "root", "r1", [("[workflow:main/step-2] " + "y" * m.MAX_PLAN_PAYLOAD_BYTES, "running")])
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["reportedProgress"], {})
        self.assertEqual(agent["workflow"]["resolution"], "none")
        self.assertEqual(agent["diagnostics"], [{"code": "plan-unreadable"}])


class TitlePrivacyTests(FixtureCase):
    """BUG-010: a delegated child's own title can be its prompt; only explicit metadata titles are shown."""

    def test_untitled_delegation_uses_a_neutral_label(self) -> None:
        self.fx.thread("root", title="Root visible title")
        self.fx.run("r", "root", 1, "running")
        self.fx.thread("kid", parent="root", title=PROMPT)
        self.fx.subagent("s1", "root", child="kid", status="running", title=None)
        self.fx.thread("named", parent="root", title=PROMPT + " two")
        self.fx.subagent("s2", "root", child="named", status="running", title="Explicit delegation title")
        self.fx.thread("unlinked", parent="root", title=PROMPT + " three")
        snap = snapshot(self.fx)
        agents = by_id(snap)
        self.assertEqual(agents["t3-local:thread:root"]["title"], "Root visible title")
        self.assertEqual(agents["t3-local:thread:kid"]["title"], m.CHILD_TITLE)
        self.assertEqual(agents["t3-local:thread:named"]["title"], "Explicit delegation title")
        self.assertEqual(agents["t3-local:thread:unlinked"]["title"], m.CHILD_TITLE)
        self.assertNotIn("PROMPT-SENTINEL", json.dumps(snap.agents))

    def test_fork_titles_follow_known_lineage(self) -> None:
        self.fx.thread("root", title="Root visible title")
        self.fx.thread("kid", parent="root", title=PROMPT)
        self.fx.thread("fork-of-kid", parent="kid", relationship="fork", title=PROMPT + " fork")
        self.fx.thread("fork-of-root", parent="root", relationship="fork", title="Root visible title fork")
        self.fx.thread("fork-of-fork", parent="fork-of-root", relationship="fork", title="Second fork")
        self.fx.thread("gone-kid", parent="root", archived=True, title=PROMPT)
        self.fx.thread("fork-of-gone-kid", parent="gone-kid", relationship="fork", title=PROMPT + " fork 2")
        self.fx.thread("gone-root", archived=True, title="Archived root")
        self.fx.thread("fork-of-gone-root", parent="gone-root", relationship="fork", title="Archived root fork")
        self.fx.thread("fork-of-missing", parent="never-existed", relationship="fork", title=PROMPT + " fork 3")
        snap = snapshot(self.fx)
        agents = by_id(snap)
        self.assertEqual(agents["t3-local:thread:fork-of-root"]["title"], "Root visible title fork")
        self.assertEqual(agents["t3-local:thread:fork-of-fork"]["title"], "Second fork")
        self.assertEqual(agents["t3-local:thread:fork-of-gone-root"]["title"], "Archived root fork")
        for tid in ("fork-of-kid", "fork-of-gone-kid", "fork-of-missing"):
            self.assertEqual(agents[f"t3-local:thread:{tid}"]["title"], m.FORK_TITLE, tid)
        self.assertNotIn("PROMPT-SENTINEL", json.dumps(snap.agents))

    def test_unreadable_lineage_does_not_expose_the_title(self) -> None:
        self.fx.thread("odd", title=PROMPT, payload=json.dumps({"lineage": {"relationshipToParent": {"x": 1}}}))
        self.assertEqual(by_id(snapshot(self.fx))["t3-local:thread:odd"]["title"], m.ROOT_TITLE)


class TypedMetadataTests(FixtureCase):
    """BUG-011, BUG-014 and BUG-018: only scalar strings become labels; malformed rows are skipped."""

    def test_nested_json_values_never_become_labels(self) -> None:
        nested = {"secret": SECRET}
        self.fx.thread("root", payload=json.dumps({"lineage": {"parentThreadId": None, "relationshipToParent": None},
                                                    "modelSelection": {"model": nested}}))
        self.fx.db.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES ('r1','root',1,'codex',NULL,'running','t',NULL,?,NULL)",
            (json.dumps({"modelSelection": {"model": [SECRET]}}),))
        self.fx.thread("kid", parent="root")
        self.fx.db.execute(
            "INSERT INTO orchestration_v2_projection_subagents VALUES "
            "('s1','root',NULL,'n','claudeAgent',NULL,'kid','app_owned','running',NULL,NULL,'2026-11-27T01:00:00Z',?,NULL,NULL,NULL)",
            (json.dumps({"title": nested, "model": nested}),))
        snap = snapshot(self.fx)
        agents = by_id(snap)
        self.assertEqual(agents["t3-local:thread:root"]["model"], "Unknown")
        self.assertEqual(agents["t3-local:thread:kid"]["title"], m.CHILD_TITLE)
        self.assertNotIn(SECRET, json.dumps(snap.agents))

    def test_malformed_run_rows_are_skipped_with_a_partial_flag(self) -> None:
        self.fx.thread("good")
        self.fx.run("rg", "good", 1, "running")
        self.fx.thread("blob")
        self.fx.db.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES (?,?,1,'codex',NULL,'running','t',NULL,'{}',NULL)",
            (b"\x00binary-run", "blob"))
        self.fx.thread("mixed")
        self.fx.run("rm1", "mixed", 1, "completed")
        self.fx.db.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES ('rm2','mixed','2x','codex',NULL,'running','t',NULL,'{}',NULL)")
        snap = snapshot(self.fx)
        agents = by_id(snap)
        self.assertTrue(snap.truncated)
        self.assertEqual(agents["t3-local:thread:good"]["status"], "ongoing")
        self.assertEqual(agents["t3-local:thread:mixed"]["runtimeStatus"], "completed")
        self.assertEqual(agents["t3-local:thread:blob"]["runtimeStatus"], "none")

    def test_validators_reject_a_trailing_newline(self) -> None:
        self.assertIsNone(m.clean_timestamp("2026-11-27T01:00:00Z\n"))
        self.assertEqual(m.clean_status_token("running\n"), "unknown")
        self.assertIsNone(m.HEX_COLOR_RE.fullmatch("#ffffff\n"))
        self.assertIsNone(m.THEME_ID_RE.fullmatch("purple\n"))
        (self.dir / "server-runtime.json").write_text(json.dumps({"serverVersion": "0.1.12\n"}))
        self.assertEqual(m.read_server_version(self.dir), "unknown")
        userdata = self.dir / "ud"
        (userdata / "themes").mkdir(parents=True)
        (userdata / "settings.json").write_text(json.dumps({"defaultTheme": "t\n"}))
        (userdata / "themes" / "t\n.json").write_text(json.dumps({"canvas": "#101010"}))
        self.assertEqual(m.read_theme(userdata), m.EMPTY_THEME)
        (userdata / "settings.json").write_text(json.dumps({"defaultTheme": "t"}))
        (userdata / "themes" / "t.json").write_text(json.dumps({"canvas": "#101010\n", "accent": "#202020"}))
        self.assertEqual(m.read_theme(userdata)["colors"], {"accent": "#202020"})


class FakeClocks:
    def __init__(self) -> None:
        self.mono = 1000.0
        self.wall = 1_800_000_000.0


class SamplerClockAndRevisionTests(FixtureCase):
    """BUG-019 and BUG-023."""

    def sampler(self, clocks: FakeClocks) -> m.StateSampler:
        return m.StateSampler(self.fx.path, self.dir, monotonic_clock=lambda: clocks.mono,
                              wall_clock=lambda: clocks.wall)

    def test_wall_clock_stepping_back_does_not_freeze_refresh(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.commit()
        clocks = FakeClocks()
        sampler = self.sampler(clocks)
        self.assertEqual(sampler.state()["agents"][0]["status"], "ongoing")
        self.fx.db.execute("UPDATE orchestration_v2_projection_runs SET status='completed'")
        self.fx.bump()
        clocks.mono += 2.0
        clocks.wall -= 50.0
        state = sampler.state()
        self.assertEqual(state["agents"][0]["status"], "finished")
        self.assertEqual(state["connection"]["sampledAt"], m.iso_timestamp(clocks.wall))

    def test_revision_changes_when_only_truncation_changes(self) -> None:
        for i in range(m.MAX_ROOTS):
            self.fx.thread(f"t{i:03d}")
            self.fx.run(f"r{i:03d}", f"t{i:03d}", 1, "running")
        self.fx.commit()
        clocks = FakeClocks()
        sampler = self.sampler(clocks)
        first = sampler.state()
        self.assertFalse(first["source"]["truncated"])
        self.fx.db.execute("INSERT INTO orchestration_v2_projection_threads VALUES "
                           "('older','p1','Older','codex','full','default',NULL,'2000-01-01T00:00:00Z',"
                           "'2000-01-01T00:00:00Z',NULL,NULL,'{\"lineage\":{\"relationshipToParent\":null}}',NULL)")
        self.fx.run("r-older", "older", 1, "running")
        self.fx.bump()
        clocks.mono += 2.0
        second = sampler.state()
        self.assertEqual(second["agents"], first["agents"])
        self.assertTrue(second["source"]["truncated"])
        self.assertNotEqual(second["source"]["revision"], first["source"]["revision"])


def png_of_size(size: int) -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    return signature + os.urandom(size - len(signature))


def frontend_constant(name: str) -> int:
    text = (MONITOR_DIR / "web/live.js").read_text(encoding="utf-8")
    found = re.search(rf"const {name} = (\d+);", text)
    assert found, name
    return int(found.group(1))


class WireLimitTests(FixtureCase):
    """BUG-006 and BUG-007: coherent finite bounds that fit every valid response."""

    def test_frontend_limits_match_the_backend(self) -> None:
        self.assertEqual(frontend_constant("MAX_BODY_CHARS"), m.MAX_JSON_BODY)
        self.assertEqual(frontend_constant("MAX_BACKGROUND_CHARS"), m.MAX_BACKGROUND_URL_CHARS)
        self.assertGreaterEqual(frontend_constant("MAX_AGENTS"), m.MAX_AGENTS)

    def test_largest_raster_background_is_accepted_and_one_byte_more_is_not(self) -> None:
        data = png_of_size(m.MAX_BACKGROUND_BYTES)
        url = m.extract_background("url(data:image/png;base64," + base64.b64encode(data).decode() + ")")
        self.assertIsNotNone(url)
        self.assertLessEqual(len(url), m.MAX_BACKGROUND_URL_CHARS)
        payload = json.dumps({"name": "x" * m.MAX_LABEL, "appearance": "dark", "background": url,
                              "colors": {k: "#ffffffff" for k in m.THEME_COLOR_KEYS}}, ensure_ascii=False)
        self.assertLessEqual(len(payload.encode()), m.MAX_JSON_BODY)
        bigger = png_of_size(m.MAX_BACKGROUND_BYTES + 1)
        self.assertIsNone(m.extract_background("url(data:image/png;base64," + base64.b64encode(bigger).decode() + ")"))

    def test_worst_case_valid_state_fits_the_response_bound(self) -> None:
        wide = "\U0001d538"  # four UTF-8 bytes, one character
        def long_id(i: int) -> str:
            return f"{i:03d}" + wide * (m.MAX_ID - 3)
        text = lambda n, i: f"[workflow:main/step-{i % 8 + 1}] " + wide * n  # noqa: E731
        self.fx.db.execute("UPDATE projection_projects SET title = ?", (wide * 200,))
        root = long_id(0)
        self.fx.thread(root, title=wide * 500, model=wide * 300)
        self.fx.run("r0", root, 1, "running", model=wide * 300)
        self.fx.plan("p0", root, "r0",
                     [(text(m.MAX_STEP_TEXT, i), "inProgress" if i == 0 else "completed")
                      for i in range(m.MAX_PLAN_STEPS)])
        for i in range(1, m.MAX_AGENTS):
            tid = long_id(i)
            self.fx.thread(tid, parent=root, model=wide * 300)
            self.fx.subagent(f"s{i}", root, child=tid, status="running", title=wide * 500, model=wide * 300)
            self.fx.run(f"r{i}", tid, 1, "running", model=wide * 300)
            self.fx.plan(f"p{i}", tid, f"r{i}",
                         [(text(m.MAX_STEP_TEXT, j), "inProgress" if j == 0 else "completed")
                          for j in range(m.MAX_PLAN_STEPS)])
        self.fx.commit()
        sampler = m.StateSampler(self.fx.path, self.dir)
        state = sampler.state()
        self.assertEqual(state["connection"]["status"], "connected")
        self.assertEqual(len(state["agents"]), m.MAX_AGENTS)
        self.assertFalse(state["source"]["truncated"])
        self.assertTrue(all(len(a["taskPlan"]) == m.MAX_PLAN_STEPS for a in state["agents"]))
        body = json.dumps(state, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.assertGreater(len(body), 8 * 1024 * 1024)  # far past the old 4 MiB gate
        self.assertLessEqual(len(body), m.MAX_JSON_BODY)


class CompatibleAvifTests(unittest.TestCase):
    """BUG-024: AVIF is recognized from the declared ftyp brands only."""

    @staticmethod
    def ftyp(major: bytes, compatible: list[bytes], tail: bytes = b"\x00" * 32) -> bytes:
        size = 16 + 4 * len(compatible)
        return size.to_bytes(4, "big") + b"ftyp" + major + b"\x00\x00\x00\x00" + b"".join(compatible) + tail

    def test_compatible_avif_brand_with_mif1_major_is_accepted(self) -> None:
        self.assertTrue(m.raster_matches("avif", self.ftyp(b"mif1", [b"avif", b"mif1", b"miaf"])))
        self.assertTrue(m.raster_matches("avif", self.ftyp(b"msf1", [b"avis"])))
        self.assertTrue(m.raster_matches("avif", self.ftyp(b"avif", [])))

    def test_brand_outside_the_box_or_inside_pixels_is_ignored(self) -> None:
        self.assertFalse(m.raster_matches("avif", self.ftyp(b"mif1", [b"heic"], tail=b"avif" * 8)))
        oversized = (20).to_bytes(4, "big") + b"ftypmif1\x00\x00\x00\x00"  # declares more than it holds
        self.assertFalse(m.raster_matches("avif", oversized))
        misaligned = self.ftyp(b"mif1", [b"avif"])
        misaligned = (18).to_bytes(4, "big") + misaligned[4:]
        self.assertFalse(m.raster_matches("avif", misaligned))


class DuplicateHeaderTests(FixtureCase):
    """BUG-022: one forbidden value among repeated Host or Origin headers is refused."""

    def setUp(self) -> None:
        super().setUp()
        self.fx.thread("root")
        self.fx.commit()
        index = self.dir / "index.html"
        index.write_text("<!doctype html><title>Live</title>")
        self.server = m.MonitorServer(0, m.StateSampler(self.fx.path, self.dir), m.ThemeCache(self.dir))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05})
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        super().tearDown()

    def status(self, headers: list[tuple[str, str]]) -> int:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.putrequest("GET", "/api/state", skip_host=True, skip_accept_encoding=True)
            for name, value in headers:
                conn.putheader(name, value)
            conn.endheaders()
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    def test_repeated_boundary_headers_are_forbidden(self) -> None:
        good_host = f"127.0.0.1:{self.port}"
        good_origin = f"http://{good_host}"
        self.assertEqual(self.status([("Host", good_host)]), 200)
        self.assertEqual(self.status([("Host", good_host), ("Host", "evil.example")]), 403)
        self.assertEqual(self.status([("Host", good_host), ("Host", good_host)]), 403)
        self.assertEqual(self.status([("Host", good_host), ("Origin", good_origin), ("Origin", "http://evil.example")]), 403)
        self.assertEqual(self.status([("Host", good_host), ("Sec-Fetch-Site", "same-origin"),
                                      ("Sec-Fetch-Site", "cross-site")]), 403)
        self.assertEqual(self.status([("Host", good_host), ("Sec-Fetch-Mode", "navigate"),
                                      ("Sec-Fetch-Mode", "cors")]), 403)
        self.assertEqual(self.status([("Host", good_host), ("Sec-Fetch-Dest", "document"),
                                      ("Sec-Fetch-Dest", "iframe")]), 403)


# ---------------------------------------------------------------------------
# Landlock boundary, child processes only

PROBE = r"""
import json, os, sys
sys.path.insert(0, sys.argv[1])
import monitor
target = sys.argv[2]
abi = monitor.restrict_filesystem_writes()
results = {}
def attempt(name, action):
    try:
        action()
        results[name] = "allowed"
    except PermissionError:
        results[name] = "denied"
    except OSError as exc:
        results[name] = f"error {exc.errno}"
existing = os.path.join(target, "existing.txt")
attempt("create", lambda: open(os.path.join(target, "new.txt"), "x").close())
attempt("write", lambda: open(existing, "r+").close())
attempt("truncate", lambda: os.truncate(existing, 0))
attempt("rename", lambda: os.rename(existing, os.path.join(target, "renamed.txt")))
attempt("unlink", lambda: os.unlink(existing))
attempt("mkdir", lambda: os.mkdir(os.path.join(target, "dir")))
attempt("symlink", lambda: os.symlink(existing, os.path.join(target, "link")))
with open(existing) as handle:
    results["read"] = handle.read()
results["abi"] = abi
print(json.dumps(results), flush=True)
"""


def directory_state(path: Path) -> dict[str, str]:
    return {entry.name: hashlib.sha256(entry.read_bytes()).hexdigest()
            for entry in sorted(path.iterdir()) if entry.is_file()}


class MonitorProcess:
    """The production CLI in a child process on an ephemeral loopback port."""

    def __init__(self, userdata: Path, extra_code: str | None = None) -> None:
        if extra_code is None:
            command = [sys.executable, "-B", str(MONITOR_DIR / "monitor.py"), "--port", "0", "--userdata", str(userdata)]
        else:
            command = [sys.executable, "-B", "-c", extra_code, str(MONITOR_DIR), str(userdata)]
        self.proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        self.port: int | None = None
        self.lines: list[str] = []
        deadline = time.monotonic() + 10
        while self.port is None and time.monotonic() < deadline:
            ready, _, _ = select.select([self.proc.stderr], [], [], 0.2)
            if ready:
                line = self.proc.stderr.readline()
                if not line:
                    break
                self.lines.append(line)
                found = re.search(r"serving http://127\.0\.0\.1:(\d+)/", line)
                if found:
                    self.port = int(found.group(1))

    def state(self) -> dict:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", "/api/state", headers={"Host": f"127.0.0.1:{self.port}"})
            return json.loads(conn.getresponse().read())
        finally:
            conn.close()

    def stop(self) -> int:
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
        try:
            code = self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            code = self.proc.wait(timeout=5)
        self.lines.extend(self.proc.stderr.readlines())
        self.proc.stderr.close()
        return code


@unittest.skipUnless(sys.platform == "linux", "Landlock is Linux only")
class LandlockBoundaryTests(unittest.TestCase):
    """BUG-009: the CLI denies filesystem writes before it opens the database."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.userdata = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_restricted_process_cannot_change_files_but_can_read(self) -> None:
        target = self.userdata / "target"
        target.mkdir()
        (target / "existing.txt").write_text("kept")
        before = directory_state(target)
        result = subprocess.run([sys.executable, "-B", "-c", PROBE, str(MONITOR_DIR), str(target)],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        outcome = json.loads(result.stdout)
        self.assertGreaterEqual(outcome.pop("abi"), m.LANDLOCK_MIN_ABI)
        self.assertEqual(outcome.pop("read"), "kept")
        self.assertEqual(set(outcome.values()), {"denied"}, outcome)
        self.assertEqual(directory_state(target), before)
        self.assertEqual([p.name for p in target.iterdir()], ["existing.txt"])

    def test_live_wal_database_stays_readable_and_unchanged(self) -> None:
        fx = Fixture(self.userdata)
        try:
            fx.thread("root", title="Before")
            fx.run("r1", "root", 1, "running")
            fx.commit()
            self.assertTrue((self.userdata / "statev2.sqlite-wal").exists())
            before = directory_state(self.userdata)
            proc = MonitorProcess(self.userdata)
            try:
                self.assertIsNotNone(proc.port, proc.lines)
                state = proc.state()
                self.assertEqual(state["connection"]["status"], "connected")
                self.assertEqual(state["agents"][0]["title"], "Before")
                self.assertEqual(directory_state(self.userdata), before)
                fx.db.execute("UPDATE orchestration_v2_projection_threads SET title='After'")
                fx.bump()
                time.sleep(m.REFRESH_MS / 1000 + 0.2)
                self.assertEqual(proc.state()["agents"][0]["title"], "After")
            finally:
                self.assertEqual(proc.stop(), 0, proc.lines)
        finally:
            fx.db.close()

    def test_closed_wal_database_is_unavailable_without_new_files(self) -> None:
        fx = Fixture(self.userdata)
        fx.thread("root")
        fx.commit()
        fx.db.close()
        for sidecar in ("statev2.sqlite-wal", "statev2.sqlite-shm"):
            self.assertFalse((self.userdata / sidecar).exists(), sidecar)
        before = directory_state(self.userdata)
        proc = MonitorProcess(self.userdata)
        try:
            self.assertIsNotNone(proc.port, proc.lines)
            state = proc.state()
            self.assertEqual(state["connection"]["status"], "unavailable")
            self.assertEqual(state["agents"], [])
            self.assertNotIn(str(self.userdata), json.dumps(state))
        finally:
            self.assertEqual(proc.stop(), 0, proc.lines)
        self.assertEqual(directory_state(self.userdata), before)

    def test_startup_fails_closed_without_landlock(self) -> None:
        code = ("import sys, platform; sys.path.insert(0, sys.argv[1]); import monitor; "
                "platform.machine = lambda: 'alpha'; "
                "sys.exit(monitor.main(['--port', '0', '--userdata', sys.argv[2]]))")
        proc = MonitorProcess(self.userdata, extra_code=code)
        self.assertIsNone(proc.port)
        self.assertEqual(proc.stop(), 1)
        self.assertIn("Not starting without the read-only filesystem boundary", "".join(proc.lines))
        self.assertEqual(list(self.userdata.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
