"""Remaining accepted R2 cases, using the actual V2 reader boundary."""

from test_monitor import workflow_id, FixtureCase, by_id, snapshot


class FinalRecheckTests(FixtureCase):
    def test_superseded_delegation_does_not_displace_a_running_root(self):
        for i in range(80):
            tid = f"live-{i}"
            self.fx.thread(tid)
            self.fx.run(f"run-{i}", tid, 1, "running")
        self.fx.thread("finished")
        self.fx.run("done", "finished", 1, "completed")
        self.fx.thread("archived", parent="finished", archived=True)
        self.fx.subagent("old", "finished", child="archived", status="running",
                         updated="2026-11-27T00:00:00Z")
        self.fx.subagent("new", "finished", child="archived", status="completed",
                         updated="2026-11-27T01:00:00Z")
        agents = by_id(snapshot(self.fx))
        self.assertNotIn("t3-local:thread:finished", agents)
        self.assertEqual(sum(a["status"] == "ongoing" for a in agents.values()), 80)

    def test_active_native_delegate_survives_the_source_row_cap(self):
        self.fx.thread("root")
        self.fx.run("done", "root", 1, "completed")
        self.fx.subagent("active", "root", child=None, status="running", origin="provider_native")
        for i in range(4000):
            self.fx.subagent(f"done-{i}", "root", child=None, status="completed", origin="provider_native")
        snap = snapshot(self.fx)
        agents = by_id(snap)
        self.assertTrue(snap.truncated)
        self.assertEqual(agents["t3-local:thread:root"]["status"], "ongoing")
        self.assertEqual(agents["t3-local:subagent:active"]["status"], "ongoing")

    def test_orphan_uses_its_record_even_when_its_owner_is_archived(self):
        self.fx.thread("hidden", archived=True)
        self.fx.thread("child", parent="hidden")
        self.fx.subagent("task", "hidden", child="child", status="running", title="Explicit safe title")
        agents = by_id(snapshot(self.fx))
        self.assertNotIn("t3-local:thread:hidden", agents)
        child = agents["t3-local:thread:child"]
        self.assertIsNone(child["parentId"])
        self.assertEqual(workflow_id(child), "delegate")
        self.assertEqual(child["status"], "ongoing")
        self.assertEqual(child["runtimeStatus"], "running")
        self.assertEqual(child["title"], "Explicit safe title")

    def test_skipped_run_cannot_hide_a_queued_root_from_activity_selection(self):
        self.fx.thread("queued")
        self.fx.run("valid", "queued", 1, "queued")
        self.fx.run("invalid", "queued", 2, "completed")
        self.fx.db.execute("UPDATE orchestration_v2_projection_runs SET run_id=X'deadbeef' WHERE run_id='invalid'")
        for i in range(80):
            tid = f"settled-{i}"
            self.fx.thread(tid)
            self.fx.run(f"done-{i}", tid, 1, "completed")
        snap = snapshot(self.fx)
        self.assertTrue(snap.truncated)
        self.assertEqual(by_id(snap)["t3-local:thread:queued"]["runtimeStatus"], "queued")
