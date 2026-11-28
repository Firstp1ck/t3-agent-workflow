"""Tests for monitor.py against real SQLite fixtures shaped like T3's statev2 schema."""

from __future__ import annotations

import base64
import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import monitor as m  # noqa: E402

# Table definitions copied from the observed statev2.sqlite (T3 0.1.12-nightly.20261121.5038).
SCHEMA = """
CREATE TABLE orchestration_v2_projection_metadata (
  projection_name TEXT PRIMARY KEY, schema_version INTEGER NOT NULL,
  last_sequence INTEGER NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE orchestration_v2_projection_threads (
  thread_id TEXT PRIMARY KEY, project_id TEXT NOT NULL, title TEXT NOT NULL,
  default_provider TEXT NOT NULL, runtime_mode TEXT NOT NULL, interaction_mode TEXT NOT NULL,
  active_provider_thread_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  archived_at TEXT, deleted_at TEXT, payload_json TEXT NOT NULL, provider_instance_id TEXT);
CREATE TABLE orchestration_v2_projection_runs (
  run_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, ordinal INTEGER NOT NULL,
  provider TEXT NOT NULL, provider_thread_id TEXT, status TEXT NOT NULL,
  requested_at TEXT NOT NULL, completed_at TEXT, payload_json TEXT NOT NULL,
  provider_instance_id TEXT);
CREATE UNIQUE INDEX orchestration_v2_projection_runs_thread_ordinal_idx
  ON orchestration_v2_projection_runs(thread_id, ordinal);
CREATE TABLE orchestration_v2_projection_subagents (
  subagent_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, run_id TEXT,
  parent_node_id TEXT NOT NULL, provider TEXT NOT NULL, provider_thread_id TEXT,
  child_thread_id TEXT, origin TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT,
  completed_at TEXT, updated_at TEXT NOT NULL, payload_json TEXT NOT NULL,
  driver TEXT, provider_instance_id TEXT, completion_delivery_state TEXT);
CREATE TABLE orchestration_v2_projection_plans (
  plan_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, run_id TEXT, node_id TEXT NOT NULL,
  kind TEXT NOT NULL, status TEXT NOT NULL, payload_json TEXT NOT NULL);
CREATE TABLE orchestration_v2_projection_runtime_requests (
  runtime_request_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, node_id TEXT NOT NULL,
  provider_turn_id TEXT, kind TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
  resolved_at TEXT, payload_json TEXT NOT NULL);
CREATE TABLE orchestration_v2_projection_nodes (
  node_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, run_id TEXT, parent_node_id TEXT,
  root_node_id TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
  provider_thread_id TEXT, provider_turn_id TEXT, runtime_request_id TEXT,
  checkpoint_scope_id TEXT, started_at TEXT, completed_at TEXT, payload_json TEXT NOT NULL);
CREATE TABLE projection_projects (
  project_id TEXT PRIMARY KEY, title TEXT NOT NULL, workspace_root TEXT NOT NULL,
  scripts_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  deleted_at TEXT);
"""

SECRET = "SECRET-PAYLOAD-7f3a"
TS = "2026-11-27T01:00:{:02d}.000Z"


class Fixture:
    """Builds a statev2-shaped database with only the columns the monitor reads populated."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "statev2.sqlite"
        self.db = sqlite3.connect(self.path)
        self.db.executescript(SCHEMA)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=OFF")  # fixtures are disposable; keeps the suite fast
        self.sequence = 100
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_metadata VALUES ('thread-projections', 2, ?, ?)",
            (self.sequence, TS.format(0)),
        )
        self.db.execute("INSERT INTO projection_projects VALUES ('p1', 'Inventory app', '/private/root', '[]', ?, ?, NULL)",
                        (TS.format(0), TS.format(0)))
        self._tick = 0
        self.commit()

    def ts(self) -> str:
        self._tick += 1
        return f"2026-11-27T01:{self._tick // 60:02d}:{self._tick % 60:02d}.000Z"

    def commit(self) -> None:
        self.db.commit()

    def bump(self) -> None:
        self.sequence += 1
        self.db.execute("UPDATE orchestration_v2_projection_metadata SET last_sequence = ?", (self.sequence,))
        self.commit()

    def thread(self, tid: str, *, parent: str | None = None, root: str | None = None,
               relationship: str | None = None, provider: str = "codex", title: str = "Task",
               project: str = "p1", model: str | None = "gpt-test", archived: bool = False,
               deleted: bool = False, payload: str | None = None) -> None:
        if relationship is None and parent is not None:
            relationship = "subagent"
        lineage = {"parentThreadId": parent, "relationshipToParent": relationship,
                   "rootThreadId": root or parent or tid}
        body = payload if payload is not None else json.dumps({
            "title": title, "lineage": lineage, "secretNote": SECRET,
            "modelSelection": {"instanceId": provider, "model": model, "options": []},
        })
        stamp = self.ts()
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_threads VALUES (?,?,?,?,'full','default',NULL,?,?,?,?,?,?)",
            (tid, project, title, provider, stamp, stamp, stamp if archived else None,
             stamp if deleted else None, body, provider),
        )

    def run(self, rid: str, tid: str, ordinal: int, status: str, *, provider: str = "codex",
            model: str | None = "gpt-run") -> None:
        body = json.dumps({"id": rid, "status": status, "userMessageId": SECRET,
                           "modelSelection": {"instanceId": provider, "model": model}})
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES (?,?,?,?,NULL,?,?,NULL,?,?)",
            (rid, tid, ordinal, provider, status, self.ts(), body, provider),
        )

    def subagent(self, sid: str, parent: str, *, child: str | None, status: str,
                 origin: str = "app_owned", provider: str = "claudeAgent", title: str = "Sub task",
                 model: str = "claude-test", updated: str | None = None) -> None:
        body = json.dumps({"id": sid, "title": title, "prompt": SECRET, "result": SECRET,
                           "model": model, "status": status})
        stamp = updated or self.ts()
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_subagents VALUES (?,?,NULL,'node',?,NULL,?,?,?,?,NULL,?,?,?,?,NULL)",
            (sid, parent, provider, child, origin, status, stamp, stamp, body, provider, provider),
        )

    def plan(self, pid: str, tid: str, rid: str, steps: list[tuple[str, str]]) -> None:
        body = json.dumps({"id": pid, "steps": [{"id": f"s{i}", "text": t, "status": s}
                                                 for i, (t, s) in enumerate(steps)],
                           "explanation": SECRET})
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_plans VALUES (?,?,?,'n','todo_list','active',?)",
            (pid, tid, rid, body),
        )

    def request(self, qid: str, tid: str, rid: str | None, kind: str, status: str = "pending") -> None:
        node = f"node-{qid}"
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_nodes VALUES (?,?,?,NULL,'root','user_input_request','waiting',NULL,NULL,?,NULL,NULL,NULL,'{}')",
            (node, tid, rid, qid),
        )
        self.db.execute(
            "INSERT INTO orchestration_v2_projection_runtime_requests VALUES (?,?,?,NULL,?,?,?,NULL,?)",
            (qid, tid, node, kind, status, self.ts(), json.dumps({"answers": {"0": SECRET}})),
        )


def snapshot(fixture: Fixture) -> m.Snapshot:
    fixture.commit()
    conn = m.open_readonly(fixture.path)
    try:
        return m.read_snapshot(conn, m.EvidenceResolver(m.fixed_catalog()))
    finally:
        conn.close()


def workflow_id(agent):
    reference = agent["workflow"]["resolvedRef"]
    return reference.split("/")[-1] if reference else None


def current_node(agent):
    positions = [node for node, state in agent["reportedProgress"].items() if state in ("ongoing", "blocked", "failed")]
    return positions[0] if len(positions) == 1 else None


def by_id(snap: m.Snapshot) -> dict[str, dict]:
    return {a["id"]: a for a in snap.agents}


class FixtureCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.fx = Fixture(self.dir)

    def tearDown(self) -> None:
        self.fx.db.close()
        self._tmp.cleanup()


class NormalizationTests(FixtureCase):
    def test_lineage_links_children_and_grandchildren(self) -> None:
        self.fx.thread("root", title="Root task")
        self.fx.thread("child", parent="root", root="root", provider="claudeAgent")
        self.fx.thread("grand", parent="child", root="root", provider="pi")
        for i, tid in enumerate(("root", "child", "grand")):
            self.fx.run(f"r-{tid}", tid, 1, "completed", provider="codex" if i == 0 else "pi")
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents["t3-local:thread:root"]["parentId"], None)
        self.assertEqual(agents["t3-local:thread:child"]["parentId"], "t3-local:thread:root")
        self.assertEqual(agents["t3-local:thread:grand"]["parentId"], "t3-local:thread:child")
        self.assertEqual(workflow_id(agents["t3-local:thread:root"]), "main")
        self.assertEqual(workflow_id(agents["t3-local:thread:child"]), "delegate")
        self.assertEqual(agents["t3-local:thread:root"]["project"], "Inventory app")
        self.assertEqual(agents["t3-local:thread:root"]["title"], "Root task")

    def test_fork_is_its_own_root(self) -> None:
        self.fx.thread("orig")
        self.fx.thread("fork", parent="orig", root="orig", relationship="fork")
        agents = by_id(snapshot(self.fx))
        self.assertIsNone(agents["t3-local:thread:fork"]["parentId"])

    def test_native_subagent_without_child_thread_is_listed(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "completed")
        self.fx.subagent("native-1", "root", child=None, status="completed", origin="provider_native",
                         title="Explore code")
        agents = by_id(snapshot(self.fx))
        native = agents["t3-local:subagent:native-1"]
        self.assertEqual(native["parentId"], "t3-local:thread:root")
        self.assertEqual(native["status"], "finished")
        self.assertEqual(native["title"], "Explore code")
        self.assertEqual(native["provider"], "claudeAgent")
        self.assertEqual(workflow_id(native), "delegate")
        self.assertEqual(native["project"], "Inventory app")

    def test_duplicate_records_for_one_child_thread_become_one_agent(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "completed")
        self.fx.thread("child", parent="root", root="root", provider="claudeAgent")
        self.fx.run("rc", "child", 1, "completed", provider="claudeAgent")
        self.fx.subagent("app-old", "root", child="child", status="completed", updated="2026-11-27T00:00:00.000Z")
        self.fx.subagent("app-new", "root", child="child", status="running", origin="provider_native",
                         updated="2026-11-27T02:00:00.000Z")
        agents = snapshot(self.fx).agents
        ids = [a["id"] for a in agents]
        self.assertEqual(sorted(ids), ["t3-local:thread:child", "t3-local:thread:root"])
        child = by_id(snapshot(self.fx))["t3-local:thread:child"]
        self.assertEqual(child["status"], "ongoing")
        self.assertIn("delegate running", child["activity"])

    def test_provider_identities(self) -> None:
        expected = {"codex": ("codex", "Codex"), "claudeAgent": ("claudeAgent", "Claude Code"),
                    "pi": ("pi", "Pi"), "antigravity": ("antigravity", "Antigravity"),
                    "opencode": ("other", "Other")}
        for raw in expected:
            self.fx.thread(f"t-{raw}", provider=raw)
            self.fx.run(f"r-{raw}", f"t-{raw}", 1, "completed", provider=raw)
        agents = by_id(snapshot(self.fx))
        for raw, (provider, label) in expected.items():
            agent = agents[f"t3-local:thread:t-{raw}"]
            self.assertEqual((agent["provider"], agent["providerLabel"]), (provider, label), raw)
        self.assertEqual(agents["t3-local:thread:t-codex"]["model"], "gpt-run")

    def test_lifecycle_states_stay_distinguishable(self) -> None:
        self.fx.thread("norun")
        cases = {"idle": "unknown", "cancelled": "unknown", "interrupted": "unknown",
                 "rolled_back": "unknown", "failed": "failed", "completed": "finished",
                 "running": "ongoing", "weird": "unknown"}
        for status in cases:
            self.fx.thread(f"t-{status}")
            self.fx.run(f"r-{status}", f"t-{status}", 1, status)
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents["t3-local:thread:norun"]["status"], "unknown")
        self.assertEqual(agents["t3-local:thread:norun"]["runtimeStatus"], "none")
        for status, normalized in cases.items():
            agent = agents[f"t3-local:thread:t-{status}"]
            self.assertEqual(agent["status"], normalized, status)
            self.assertEqual(agent["runtimeStatus"], status)
        self.assertEqual(agents["t3-local:thread:t-failed"]["reason"], "Turn failed")
        self.assertEqual(agents["t3-local:thread:t-completed"]["reportedProgress"], {})

    def test_active_child_keeps_completed_parent_working(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "completed")
        self.fx.thread("child", parent="root", root="root")
        self.fx.thread("grand", parent="child", root="root")
        self.fx.run("rc", "child", 1, "completed")
        self.fx.run("rg", "grand", 1, "running")
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents["t3-local:thread:grand"]["status"], "ongoing")
        self.assertEqual(agents["t3-local:thread:child"]["status"], "ongoing")
        self.assertEqual(agents["t3-local:thread:root"]["status"], "ongoing")
        self.assertEqual(agents["t3-local:thread:root"]["runtimeStatus"], "completed")
        self.assertIn("delegate is still active", agents["t3-local:thread:root"]["activity"])

    def test_pending_request_blocks_only_an_active_run(self) -> None:
        self.fx.thread("live")
        self.fx.run("r-live", "live", 1, "waiting")
        self.fx.request("q1", "live", "r-live", "approval")
        self.fx.thread("orphan")
        self.fx.run("r-orphan", "orphan", 1, "completed")
        self.fx.request("q2", "orphan", "r-orphan", "user_input")
        self.fx.thread("resolved")
        self.fx.run("r-res", "resolved", 1, "running")
        self.fx.request("q3", "resolved", "r-res", "user_input", status="resolved")
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents["t3-local:thread:live"]["status"], "blocked")
        self.assertEqual(agents["t3-local:thread:live"]["reason"], "Waiting for approval")
        self.assertEqual(agents["t3-local:thread:orphan"]["status"], "finished")
        self.assertEqual(agents["t3-local:thread:resolved"]["status"], "ongoing")

    def test_blocked_child_keeps_parent_working(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "completed")
        self.fx.thread("child", parent="root", root="root")
        self.fx.run("rc", "child", 1, "running")
        self.fx.request("q", "child", "rc", "user_input")
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents["t3-local:thread:child"]["status"], "blocked")
        self.assertEqual(agents["t3-local:thread:child"]["reason"], "Waiting for user input")
        self.assertEqual(agents["t3-local:thread:root"]["status"], "ongoing")

    def test_creation_timestamps_do_not_follow_activity(self) -> None:
        self.fx.thread("root")
        self.fx.thread("child", parent="root")
        self.fx.subagent("native", "root", child=None, status="running")
        self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET created_at=?, updated_at=? WHERE thread_id='root'",
                           ("2026-11-20T10:00:00Z", "2026-12-01T10:00:00Z"))
        self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET created_at=? WHERE thread_id='child'",
                           ("2026-11-21T10:00:00Z",))
        self.fx.db.execute("UPDATE orchestration_v2_projection_subagents SET started_at=?, updated_at=?",
                           ("2026-11-22T10:00:00Z", "2026-12-02T10:00:00Z"))
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents["t3-local:thread:root"]["createdAt"], "2026-11-20T10:00:00Z")
        self.assertEqual(agents["t3-local:thread:child"]["createdAt"], "2026-11-21T10:00:00Z")
        self.assertEqual(agents["t3-local:subagent:native"]["createdAt"], "2026-11-22T10:00:00Z")
        self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET created_at='invalid' WHERE thread_id='root'")
        self.assertIsNone(by_id(snapshot(self.fx))["t3-local:thread:root"]["createdAt"])

    def test_no_private_payload_fields_are_exported(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.thread("child", parent="root", root="root")
        self.fx.subagent("s1", "root", child="child", status="running")
        self.fx.subagent("s2", "root", child=None, status="failed", origin="provider_native")
        self.fx.request("q", "root", "r1", "user_input")
        self.fx.plan("p", "root", "r1", [("Do it", "running")])
        dumped = json.dumps(snapshot(self.fx).agents)
        self.assertNotIn(SECRET, dumped)
        self.assertNotIn("/private/root", dumped)
        allowed = {"id", "parentId", "title", "project", "provider", "providerLabel", "model", "runtimeRole",
                   "status", "runtimeStatus", "executionState", "activity", "reason", "runId", "projectId", "lineageKind",
                   "reportedProgress", "taskPlan", "createdAt", "updatedAt", "workflow", "diagnostics", "runImpact", "previewTruncated", "planAvailability", "snoozedUntil", "settledOverride"}
        for agent in snapshot(self.fx).agents:
            self.assertEqual(set(agent), allowed)

    def test_archived_and_deleted_threads_are_excluded(self) -> None:
        self.fx.thread("kept")
        self.fx.thread("archived", archived=True)
        self.fx.thread("deleted", deleted=True)
        self.assertEqual([a["id"] for a in snapshot(self.fx).agents], ["t3-local:thread:kept"])

    def test_malformed_payload_does_not_break_snapshot(self) -> None:
        self.fx.thread("good")
        self.fx.thread("bad", payload="{not json")
        self.fx.run("r-bad", "bad", 1, "completed")
        self.fx.db.execute("UPDATE orchestration_v2_projection_runs SET payload_json='[' WHERE run_id='r-bad'")
        self.fx.db.execute(
            "INSERT INTO orchestration_v2_projection_plans VALUES ('pb','bad','r-bad','n','todo_list','active','{\"steps\":5}')")
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents["t3-local:thread:bad"]["status"], "finished")
        self.assertEqual(agents["t3-local:thread:bad"]["model"], "Unknown")
        self.assertEqual(agents["t3-local:thread:bad"]["taskPlan"], [])

    def test_active_families_come_first(self) -> None:
        self.fx.thread("active-old")
        self.fx.run("ra", "active-old", 1, "running")
        self.fx.thread("recent")
        self.fx.run("rr", "recent", 1, "completed")
        roots = [a["id"] for a in snapshot(self.fx).agents if a["parentId"] is None]
        self.assertEqual(roots, ["t3-local:thread:active-old", "t3-local:thread:recent"])


class WorkflowMarkerTests(FixtureCase):
    def roots_agent(self, steps: list[tuple[str, str]], run_status: str = "running") -> dict:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, run_status)
        self.fx.plan("p1", "root", "r1", steps)
        return by_id(snapshot(self.fx))["t3-local:thread:root"]

    def test_valid_markers_color_only_recorded_nodes(self) -> None:
        agent = self.roots_agent([
            ("[workflow:main/step-1] Define outcome", "completed"),
            ("[workflow:main/step-5] Plan the work", "running"),
            ("[workflow:main/step-7] Verify", "pending"),
            ("Free text without marker", "completed"),
        ])
        self.assertEqual(agent["reportedProgress"], {"step-1": "finished", "step-5": "ongoing", "step-7": "pending"})
        self.assertEqual(current_node(agent), "step-5")
        self.assertEqual(agent["taskPlan"][1]["text"], "[workflow:main/step-5] Plan the work")
        self.assertEqual(agent["workflow"]["resolution"], "explicit-marker")
        self.assertEqual(workflow_id(agent), "main")
        self.assertEqual(len(agent["taskPlan"]), 4)

    def test_child_role_marker_sets_role(self) -> None:
        self.fx.thread("root")
        self.fx.thread("child", parent="root", root="root")
        self.fx.run("rc", "child", 1, "running")
        self.fx.plan("pc", "child", "rc", [("[workflow:reviewer/role-step-2] Inspect", "in_progress")])
        child = by_id(snapshot(self.fx))["t3-local:thread:child"]
        self.assertEqual(workflow_id(child), "reviewer")
        self.assertEqual(child["reportedProgress"], {"role-step-2": "ongoing"})

    def test_unknown_markers_do_not_alter_progress(self) -> None:
        agent = self.roots_agent([
            ("[workflow:hacker/step-1] x", "completed"),
            ("[workflow:main/role-step-1] wrong registry", "completed"),
            ("[workflow:main/step-99] x", "completed"),
            ("[workflow:main/step-1][workflow:main/step-2] two markers", "completed"),
            ("[workflow:main/STEP-1] x", "completed"),
        ])
        self.assertEqual(agent["reportedProgress"], {})
        self.assertIsNone(current_node(agent))
        self.assertNotIn("currentStep", agent)
        self.assertEqual(agent["workflow"]["resolution"], "invalid-marker")

    def test_contradictory_markers_imply_nothing(self) -> None:
        roles = self.roots_agent([
            ("[workflow:main/step-1] a", "completed"),
            ("[workflow:worker/role-step-1] b", "completed"),
        ])
        self.assertEqual(roles["reportedProgress"], {})
        self.assertIsNone(workflow_id(roles))
        self.assertEqual(roles["workflow"]["resolution"], "ambiguous-marker")

    def test_conflicting_statuses_for_one_node_get_no_color(self) -> None:
        agent = self.roots_agent([
            ("[workflow:main/step-1] a", "completed"),
            ("[workflow:main/step-1] a again", "running"),
            ("[workflow:main/step-2] b", "running"),
        ])
        self.assertEqual(agent["reportedProgress"], {"step-2": "ongoing"})
        self.assertEqual(current_node(agent), "step-2")

    def test_no_marker_means_unknown_position_even_when_completed(self) -> None:
        agent = self.roots_agent([("Step one", "completed")], run_status="completed")
        self.assertEqual(agent["status"], "finished")
        self.assertEqual(agent["reportedProgress"], {})
        self.assertNotIn("currentStep", agent)

    def test_pending_request_turns_active_node_blocked(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "waiting")
        self.fx.plan("p1", "root", "r1", [("[workflow:main/step-1] a", "completed"),
                                          ("[workflow:main/step-5] b", "running")])
        self.fx.request("q", "root", "r1", "approval")
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["reportedProgress"], {"step-1": "finished", "step-5": "ongoing"})
        self.assertEqual(agent["runImpact"], "waiting")

    def test_failed_run_turns_active_node_failed(self) -> None:
        agent = self.roots_agent([("[workflow:main/step-7] verify", "running")], run_status="failed")
        self.assertEqual(agent["reportedProgress"], {"step-7": "ongoing"})
        self.assertEqual(agent["runImpact"], "failed")

    def test_plan_from_previous_run_does_not_leak(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "completed")
        self.fx.plan("p-old", "root", "r1", [("[workflow:main/step-1] old", "completed")])
        self.fx.run("r2", "root", 2, "running")
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["reportedProgress"], {})
        self.assertEqual(agent["taskPlan"], [])

    def test_queued_follow_up_keeps_current_run_plan(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.plan("p1", "root", "r1", [("[workflow:main/step-2] read", "running")])
        self.fx.run("r2", "root", 2, "queued")
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["runtimeStatus"], "running")
        self.assertEqual(agent["reportedProgress"], {"step-2": "ongoing"})

    def test_newest_plan_of_run_wins(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.plan("p-a", "root", "r1", [("[workflow:main/step-1] a", "running")])
        self.fx.plan("p-b", "root", "r1", [("[workflow:main/step-1] a", "completed"),
                                           ("[workflow:main/step-2] b", "running")])
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertEqual(agent["reportedProgress"], {"step-1": "finished", "step-2": "ongoing"})


class BoundsTests(FixtureCase):
    def test_root_limit(self) -> None:
        for i in range(m.MAX_ROOTS + 5):
            self.fx.thread(f"t{i:03d}")
        snap = snapshot(self.fx)
        self.assertEqual(len(snap.agents), m.MAX_ROOTS)
        self.assertFalse(snap.truncated)
        self.assertEqual(snap.agents[0]["id"], f"t3-local:thread:t{m.MAX_ROOTS + 4:03d}")

    def test_large_active_family_is_cut_and_flagged(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        for i in range(m.MAX_AGENTS + 10):
            self.fx.thread(f"c{i:03d}", parent="root", root="root")
        snap = snapshot(self.fx)
        self.assertEqual(len(snap.agents), m.MAX_AGENTS)
        self.assertTrue(snap.truncated)
        self.assertEqual(snap.agents[0]["id"], "t3-local:thread:root")

    def test_native_subagents_count_toward_agent_limit(self) -> None:
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        for i in range(m.MAX_AGENTS + 3):
            self.fx.subagent(f"n{i:03d}", "root", child=None, status="completed", origin="provider_native")
        snap = snapshot(self.fx)
        self.assertEqual(len(snap.agents), m.MAX_AGENTS)
        self.assertTrue(snap.truncated)

    def test_text_fields_are_bounded_and_single_line(self) -> None:
        self.fx.thread("root", title="T\n\x1b[31m" + "x" * 500, model="m" * 300)
        self.fx.run("r1", "root", 1, "running", model=None)
        self.fx.plan("p1", "root", "r1", [("s" * 1000, "running")] * (m.MAX_PLAN_STEPS + 5))
        agent = by_id(snapshot(self.fx))["t3-local:thread:root"]
        self.assertLessEqual(len(agent["title"]), m.MAX_TITLE)
        self.assertNotIn("\n", agent["title"])
        self.assertNotIn("\x1b", agent["title"])
        self.assertLessEqual(len(agent["model"]), m.MAX_LABEL)
        self.assertEqual(len(agent["taskPlan"]), m.MAX_PLAN_STEPS)
        self.assertLessEqual(max(len(s["text"]) for s in agent["taskPlan"]), m.MAX_STEP_TEXT)


class ReadOnlyTests(FixtureCase):
    def test_writes_are_rejected(self) -> None:
        conn = m.open_readonly(self.fx.path)
        try:
            for sql in ("INSERT INTO projection_projects VALUES ('x','x','x','[]','t','t',NULL)",
                        "CREATE TABLE evil(a)", "DELETE FROM orchestration_v2_projection_threads"):
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute(sql)
        finally:
            conn.close()

    def test_missing_database_is_not_created(self) -> None:
        missing = self.dir / "nope.sqlite"
        with self.assertRaises(sqlite3.OperationalError):
            m.open_readonly(missing)
        self.assertFalse(missing.exists())

    def test_unsupported_schema_is_reported(self) -> None:
        self.fx.db.execute("UPDATE orchestration_v2_projection_metadata SET schema_version = 3")
        with self.assertRaises(m.SchemaError):
            snapshot(self.fx)
        self.fx.db.execute("UPDATE orchestration_v2_projection_metadata SET schema_version = 2")
        self.fx.db.execute("ALTER TABLE orchestration_v2_projection_plans DROP COLUMN payload_json")
        with self.assertRaises(m.SchemaError):
            snapshot(self.fx)

    def test_query_deadline_interrupts(self) -> None:
        conn = m.open_readonly(self.fx.path, deadline_s=0.0)
        try:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) "
                             "SELECT count(*) FROM c").fetchone()
        finally:
            conn.close()


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


class SamplerTests(FixtureCase):
    def setUp(self) -> None:
        super().setUp()
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.commit()
        self.clock = FakeClock()
        self.connection_failure = False
        self.connects = 0
        (self.dir / "server-runtime.json").write_text(json.dumps(
            {"serverVersion": "0.1.12-nightly.20261121.5038", "pid": 4242, "host": "secret-host", "port": 1}))

        def connect(path: Path) -> sqlite3.Connection:
            self.connects += 1
            if self.connection_failure:
                raise sqlite3.OperationalError(f"unable to open database file {path}")
            return m.open_readonly(path)

        self.sampler = m.StateSampler(self.fx.path, self.dir, monotonic_clock=self.clock,
                                       wall_clock=self.clock, connect=connect)

    def test_connected_payload_shape(self) -> None:
        state = self.sampler.state()
        self.assertEqual(state["schemaVersion"], 2)
        self.assertEqual(state["connection"]["status"], "connected")
        self.assertEqual(state["connection"]["refreshMs"], 2000)
        self.assertIsNone(state["connection"]["error"])
        self.assertEqual(state["source"], {"id": "t3-local", "kind": "t3-v2-readonly", "version": "0.1.12-nightly.20261121.5038",
                                           "revision": "100", "truncated": False,
                                           "limits": {"roots": 80, "agents": 400}})
        self.assertNotIn("secret-host", json.dumps(state))
        self.assertEqual([a["id"] for a in state["agents"]], ["t3-local:thread:root"])

    def test_requests_within_interval_share_one_read(self) -> None:
        self.sampler.state()
        self.sampler.state()
        self.clock.now += 1.0
        self.sampler.state()
        self.assertEqual(self.connects, 1)
        self.clock.now += 1.0
        self.sampler.state()
        self.assertEqual(self.connects, 2)

    def test_concurrent_requests_share_one_read(self) -> None:
        threads = [threading.Thread(target=self.sampler.state) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(self.connects, 1)

    def test_failure_marks_stale_and_recovers(self) -> None:
        first = self.sampler.state()
        self.connection_failure = True
        self.clock.now += 2
        stale = self.sampler.state()
        self.assertEqual(stale["connection"]["status"], "stale")
        self.assertEqual(stale["connection"]["error"], "Database unavailable")
        self.assertEqual(stale["connection"]["lastSuccessAt"], first["connection"]["sampledAt"])
        self.assertNotEqual(stale["connection"]["sampledAt"], first["connection"]["sampledAt"])
        self.assertEqual(stale["agents"], first["agents"])
        self.assertNotIn(str(self.dir), json.dumps(stale))
        self.connection_failure = False
        self.fx.db.execute("UPDATE orchestration_v2_projection_runs SET status='completed'")
        self.fx.bump()
        self.clock.now += 2
        recovered = self.sampler.state()
        self.assertEqual(recovered["connection"]["status"], "connected")
        self.assertIsNone(recovered["connection"]["error"])
        self.assertEqual(recovered["agents"][0]["status"], "finished")
        self.assertEqual(recovered["source"]["revision"], "101")

    def test_unavailable_without_prior_success(self) -> None:
        self.connection_failure = True
        state = self.sampler.state()
        self.assertEqual(state["connection"]["status"], "unavailable")
        self.assertEqual(state["agents"], [])
        self.assertIsNone(state["connection"]["lastSuccessAt"])

    def test_schema_change_clears_agents(self) -> None:
        self.sampler.state()
        self.fx.db.execute("UPDATE orchestration_v2_projection_metadata SET schema_version = 9")
        self.fx.commit()
        self.clock.now += 2
        state = self.sampler.state()
        self.assertEqual(state["connection"]["status"], "unavailable")
        self.assertEqual(state["connection"]["error"], "Unsupported T3 database schema")
        self.assertEqual(state["agents"], [])

    def test_revision_changes_only_with_meaningful_change(self) -> None:
        self.assertEqual(self.sampler.state()["source"]["revision"], "100")
        self.fx.bump()  # sequence moves, normalized output does not
        self.clock.now += 2
        self.assertEqual(self.sampler.state()["source"]["revision"], "100")
        self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET title='Renamed'")
        self.fx.bump()
        self.clock.now += 2
        state = self.sampler.state()
        self.assertEqual(state["source"]["revision"], "102")
        self.assertEqual(state["agents"][0]["title"], "Renamed")

    def test_unchanged_sequence_skips_full_read(self) -> None:
        self.sampler.state()
        self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET title='Unseen'")
        self.fx.commit()
        self.clock.now += 2
        self.assertEqual(self.sampler.state()["agents"][0]["title"], "Task")
        self.clock.now += m.FULL_REFRESH_MAX_AGE_S
        self.assertEqual(self.sampler.state()["agents"][0]["title"], "Unseen")

    def test_version_is_validated(self) -> None:
        (self.dir / "server-runtime.json").write_text(json.dumps({"serverVersion": "<script>"}))
        self.assertEqual(m.read_server_version(self.dir), "unknown")
        (self.dir / "server-runtime.json").write_text("{bad")
        self.assertEqual(m.read_server_version(self.dir), "unknown")


AVIF = b"\x00\x00\x00\x20ftypavif\x00\x00\x00\x00" + b"\x00" * 16
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class ThemeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.userdata = Path(self._tmp.name) / "userdata"
        (self.userdata / "themes").mkdir(parents=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, theme_id: str, theme: dict, settings_extra: dict | None = None) -> None:
        settings = {"defaultTheme": theme_id, "secretSetting": SECRET, **(settings_extra or {})}
        (self.userdata / "settings.json").write_text(json.dumps(settings))
        (self.userdata / "themes" / f"{theme_id}.json").write_text(json.dumps(theme))

    def test_valid_theme_is_mapped_without_css(self) -> None:
        css = ('body{color:red} [x]{background-image:url("data:image/avif;base64,' + b64(AVIF)
               + '")} .evil{background:url(https://example.com/x.png)}')
        self.write("rich", {"name": "Purple · Rich", "appearance": "dark", "canvas": "#20162C",
                            "accent": "#bd80f2", "colors": {"surface": "#2a1b3b", "border": "red",
                                                            "unknownKey": "#ffffff", "focus": "#c186fa;x"},
                            "css": css})
        theme = m.read_theme(self.userdata)
        self.assertEqual(theme["name"], "Purple · Rich")
        self.assertEqual(theme["appearance"], "dark")
        self.assertEqual(theme["colors"], {"canvas": "#20162c", "accent": "#bd80f2", "surface": "#2a1b3b"})
        self.assertEqual(theme["background"], "data:image/avif;base64," + b64(AVIF))
        dumped = json.dumps(theme)
        self.assertNotIn("example.com", dumped)
        self.assertNotIn("color:red", dumped)
        self.assertNotIn(SECRET, dumped)
        self.assertEqual(set(theme), {"name", "appearance", "colors", "background"})

    def test_background_rejects_non_raster_or_mismatched_bytes(self) -> None:
        cases = [
            'url("data:image/svg+xml;base64,' + b64(b"<svg onload=alert(1)>") + '")',
            'url("data:image/png;base64,' + b64(AVIF) + '")',
            'url("data:image/avif;base64,!!notbase64")',
            "url(javascript:alert(1))",
            'url("data:image/png;base64,' + b64(PNG) + "')",
        ]
        for css in cases:
            self.assertIsNone(m.extract_background(css), css)
        self.assertEqual(m.extract_background("url(data:image/png;base64," + b64(PNG) + ")"),
                         "data:image/png;base64," + b64(PNG))

    def test_theme_id_traversal_is_rejected(self) -> None:
        outside = Path(self._tmp.name) / "outside.json"
        outside.write_text(json.dumps({"name": "Outside", "canvas": "#000000"}))
        for theme_id in ("../outside", "/etc/passwd", "a/b", "..", ".hidden", "x" * 200):
            (self.userdata / "settings.json").write_text(json.dumps({"defaultTheme": theme_id}))
            self.assertEqual(m.read_theme(self.userdata), m.EMPTY_THEME, theme_id)

    def test_symlink_escaping_themes_dir_is_rejected(self) -> None:
        outside = Path(self._tmp.name) / "outside.json"
        outside.write_text(json.dumps({"name": "Outside", "canvas": "#000000"}))
        os.symlink(outside, self.userdata / "themes" / "linked.json")
        (self.userdata / "settings.json").write_text(json.dumps({"defaultTheme": "linked"}))
        self.assertEqual(m.read_theme(self.userdata), m.EMPTY_THEME)

    def test_missing_or_malformed_theme_is_empty(self) -> None:
        self.assertEqual(m.read_theme(self.userdata), m.EMPTY_THEME)
        (self.userdata / "settings.json").write_text(json.dumps({"defaultTheme": "gone"}))
        self.assertEqual(m.read_theme(self.userdata), m.EMPTY_THEME)
        (self.userdata / "themes" / "broken.json").write_text("{")
        (self.userdata / "settings.json").write_text(json.dumps({"defaultTheme": "broken"}))
        self.assertEqual(m.read_theme(self.userdata), m.EMPTY_THEME)

    def test_appearance_is_allowlisted(self) -> None:
        self.write("t", {"name": "<b>x</b>", "appearance": "neon"})
        theme = m.read_theme(self.userdata)
        self.assertIsNone(theme["appearance"])
        self.assertEqual(theme["name"], "<b>x</b>")  # frontend renders text, never markup


class HttpTests(FixtureCase):
    def setUp(self) -> None:
        super().setUp()
        self.fx.thread("root")
        self.fx.run("r1", "root", 1, "running")
        self.fx.commit()
        (self.dir / "settings.json").write_text(json.dumps({"defaultTheme": "t"}))
        (self.dir / "themes").mkdir()
        (self.dir / "themes" / "t.json").write_text(json.dumps({"name": "T", "canvas": "#101010"}))
        self.index = self.dir / "index.html"
        self.index.write_text("<!doctype html><title>Live</title>")
        (self.dir / "secret.txt").write_text(SECRET)
        sampler = m.StateSampler(self.fx.path, self.dir)
        self.server = m.MonitorServer(0, sampler, m.ThemeCache(self.dir), )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05})
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        super().tearDown()

    def request(self, method: str, path: str, headers: dict[str, str] | None = None,
                host: str | None = None) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            conn.putheader("Host", host if host is not None else f"127.0.0.1:{self.port}")
            for name, value in (headers or {}).items():
                conn.putheader(name, value)
            conn.endheaders()
            response = conn.getresponse()
            return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
        finally:
            conn.close()

    def test_binds_loopback_only(self) -> None:
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_allowed_routes(self) -> None:
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers["content-type"])
        self.assertIn("frame-ancestors 'none'", headers["content-security-policy"])
        self.assertEqual(headers["referrer-policy"], "no-referrer")
        self.assertNotIn("access-control-allow-origin", headers)
        self.assertEqual(self.request("GET", "/index.html?x=1")[0], 200)
        status, _, body = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        state = json.loads(body)
        self.assertEqual(state["agents"][0]["id"], "t3-local:thread:root")
        self.assertNotIn(str(self.dir), body.decode())
        status, _, body = self.request("GET", "/api/theme", host=f"localhost:{self.port}")
        self.assertEqual((status, json.loads(body)["colors"]), (200, {"canvas": "#101010"}))
        status, _, body = self.request("GET", "/health")
        self.assertEqual(json.loads(body), {"ok": True, "connection": "connected"})

    def test_same_origin_header_is_accepted(self) -> None:
        status, _, _ = self.request("GET", "/api/state", {"Origin": f"http://127.0.0.1:{self.port}",
                                                          "Sec-Fetch-Site": "same-origin"})
        self.assertEqual(status, 200)

    def test_bad_host_and_origin_are_forbidden(self) -> None:
        self.assertEqual(self.request("GET", "/api/state", host="evil.example")[0], 403)
        self.assertEqual(self.request("GET", "/api/state", host=f"127.0.0.1:{self.port + 1}")[0], 403)
        self.assertEqual(self.request("GET", "/api/state", host="")[0], 403)
        for origin in ("http://evil.example", "null", f"https://127.0.0.1:{self.port}",
                       f"http://127.0.0.1:{self.port}.evil.example"):
            self.assertEqual(self.request("GET", "/api/state", {"Origin": origin})[0], 403, origin)
        self.assertEqual(self.request("GET", "/api/state", {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.request("GET", "/api/theme", {"Sec-Fetch-Site": "same-site"})[0], 403)
        self.assertEqual(self.request("GET", "/", {"Sec-Fetch-Site": "cross-site"})[0], 403)
        self.assertEqual(self.request("GET", "/", host="evil.example")[0], 403)

    def test_page_navigation_from_another_local_port_is_allowed(self) -> None:
        self.assertEqual(self.request("GET", "/", {"Sec-Fetch-Site": "same-site"})[0], 200)

    def test_non_get_methods_are_rejected(self) -> None:
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "HEAD", "PROPFIND", "TRACE"):
            status, headers, _ = self.request(method, "/api/state")
            self.assertEqual(status, 405, method)
            self.assertEqual(headers.get("allow"), "GET")
            self.assertNotIn("access-control-allow-origin", headers)

    def test_traversal_and_unknown_paths_are_not_served(self) -> None:
        for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/secret.txt", "/monitor.py",
                     "/index.html/", "/api/state/../../secret.txt", "/api", "/tests/", "//secret.txt"):
            status, _, body = self.request("GET", path)
            self.assertEqual(status, 404, path)
            self.assertNotIn(SECRET.encode(), body)
        # The stdlib handler collapses leading slashes, which still selects only the fixed index file.
        status, _, body = self.request("GET", "//index.html")
        self.assertEqual((status, body), (200, self.server.page))

    def test_page_is_frozen_in_memory_without_legacy_file(self) -> None:
        self.index.unlink()
        status, _, body = self.request("GET", "/")
        self.assertEqual((status, body), (200, self.server.page))
        self.assertNotIn(str(self.dir).encode(), body)


class ImportTests(unittest.TestCase):
    def test_parse_args_defaults(self) -> None:
        args = m.parse_args(["--userdata", "/x/userdata"])
        self.assertEqual(args.port, 8876)
        self.assertEqual(args.database, Path("/x/userdata/statev2.sqlite"))
        with self.assertRaises(SystemExit):
            m.parse_args(["--port", "70000"])


if __name__ == "__main__":
    unittest.main()
