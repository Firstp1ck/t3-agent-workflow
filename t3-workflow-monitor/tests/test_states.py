"""Worked state expectations at the real SQLite-to-monitor boundary."""
import json
from test_monitor import FixtureCase, snapshot, by_id


class ExpandedStatesTests(FixtureCase):
    def test_completed_runs_do_not_imply_t3_settlement(self):
        for tid, value in [('missing', None), ('active', 'active'), ('settled', 'settled'),
                           ('invalid', 'completed'), ('malformed', True)]:
            self.fx.thread(tid)
            self.fx.run('run-' + tid, tid, 1, 'completed')
            if value is not None:
                self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json, '$.settledOverride', json(?)) WHERE thread_id=?", (json.dumps(value), tid))
        agents = by_id(snapshot(self.fx))
        for tid, expected in [('missing', None), ('active', 'active'), ('settled', 'settled'),
                              ('invalid', None), ('malformed', None)]:
            self.assertEqual(agents['t3-local:thread:' + tid]['executionState'], 'finished')
            self.assertEqual(agents['t3-local:thread:' + tid]['settledOverride'], expected)

    def test_settlement_column_is_optional_authoritative_and_independent_of_run(self):
        self.fx.thread('root')
        self.fx.run('run', 'root', 1, 'running')
        self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json, '$.settledOverride', 'settled')")
        self.fx.db.execute('ALTER TABLE orchestration_v2_projection_threads ADD COLUMN settled_override TEXT')
        for value in [None, 'settled', 'active', 'invalid']:
            self.fx.db.execute('UPDATE orchestration_v2_projection_threads SET settled_override=?', (value,))
            agent = by_id(snapshot(self.fx))['t3-local:thread:root']
            self.assertEqual(agent['settledOverride'], value if value in ('active', 'settled') else None)
            self.assertEqual(agent['executionState'], 'ongoing')

    def test_native_delegate_does_not_inherit_parent_settlement(self):
        self.fx.thread('root')
        self.fx.subagent('native', 'root', child=None, status='completed')
        self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json, '$.settledOverride', 'settled')")
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents['t3-local:thread:root']['settledOverride'], 'settled')
        self.assertIsNone(agents['t3-local:subagent:native']['settledOverride'])

    def test_snooze_is_read_from_current_t3_thread_payload(self):
        self.fx.thread('root')
        self.fx.run('run', 'root', 1, 'running')
        self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json, '$.snoozedUntil', '2099-12-01T00:00:00.000Z', '$.snoozedAt', '2026-11-27T12:00:00.000Z')")
        self.assertEqual(by_id(snapshot(self.fx))['t3-local:thread:root']['snoozedUntil'], '2099-12-01T00:00:00.000Z')

    def test_snooze_columns_are_optional_and_malformed_dates_do_not_hide_threads(self):
        self.fx.thread('root')
        self.assertIsNone(by_id(snapshot(self.fx))['t3-local:thread:root']['snoozedUntil'])
        self.fx.db.execute('ALTER TABLE orchestration_v2_projection_threads ADD COLUMN snoozed_until TEXT')
        self.fx.db.execute('ALTER TABLE orchestration_v2_projection_threads ADD COLUMN snoozed_at TEXT')
        for value in ['2099-12-01T00:00:00.000Z', 'not-a-date', '2099-99-01T00:00:00.000Z', '2099-12-01T00:00:00']:
            self.fx.db.execute('UPDATE orchestration_v2_projection_threads SET snoozed_until=?', (value,))
            expected = value if value == '2099-12-01T00:00:00.000Z' else None
            self.assertEqual(by_id(snapshot(self.fx))['t3-local:thread:root']['snoozedUntil'], expected)

    def test_snoozed_threads_raise_attention_on_requests_and_new_completion(self):
        for tid, status in [('working', 'running'), ('approval', 'running'),
                            ('old-completion', 'completed'), ('new-completion', 'completed'),
                            ('old-failure', 'failed'), ('new-failure', 'failed')]:
            self.fx.thread(tid)
            self.fx.run('run-' + tid, tid, 1, status)
        self.fx.request('approval', 'approval', 'run-approval', 'approval')
        self.fx.db.execute('ALTER TABLE orchestration_v2_projection_threads ADD COLUMN snoozed_until TEXT')
        self.fx.db.execute('ALTER TABLE orchestration_v2_projection_threads ADD COLUMN snoozed_at TEXT')
        self.fx.db.execute("UPDATE orchestration_v2_projection_threads SET snoozed_until='2099-12-01T00:00:00.000Z', snoozed_at='2026-11-27T12:00:00.000Z'")
        self.fx.db.execute("UPDATE orchestration_v2_projection_runs SET completed_at='2026-11-27T13:00:00.000Z' WHERE thread_id IN ('new-completion','new-failure')")
        self.fx.db.execute("UPDATE orchestration_v2_projection_runs SET completed_at='2026-11-27T11:00:00.000Z' WHERE thread_id IN ('old-completion','old-failure')")
        agents = by_id(snapshot(self.fx))
        for tid in ['working', 'old-completion', 'old-failure']:
            self.assertEqual(agents['t3-local:thread:' + tid]['snoozedUntil'], '2099-12-01T00:00:00.000Z')
        for tid in ['approval', 'new-completion', 'new-failure']:
            self.assertIsNone(agents['t3-local:thread:' + tid]['snoozedUntil'])

    def test_every_reported_step_state_is_preserved(self):
        self.fx.thread('root')
        self.fx.run('run', 'root', 1, 'running')
        observed = ['pending', 'queued', 'running', 'waiting', 'blocked',
                    'completed', 'failed', 'interrupted', 'cancelled', 'skipped']
        nodes = ['start', 'step-1', 'step-2', 'step-3', 'step-4',
                 'step-5', 'step-6', 'step-7', 'step-8', 'done']
        self.fx.plan('plan', 'root', 'run', [(f'[workflow:main/{node}] {status}', status)
                                           for node, status in zip(nodes, observed)])
        agent = snapshot(self.fx).agents[0]
        expected = dict(zip(nodes, ['pending', 'queued', 'ongoing', 'waiting', 'blocked',
                                    'finished', 'failed', 'interrupted', 'cancelled', 'skipped']))
        self.assertEqual(agent['reportedProgress'], expected)
        self.assertEqual(agent['diagnostics'], [])

    def test_runtime_states_and_native_children_keep_their_distinctions(self):
        cases = {'pending': 'pending', 'queued': 'queued', 'running': 'ongoing',
                 'waiting': 'waiting', 'blocked': 'blocked', 'completed': 'finished',
                 'failed': 'failed', 'interrupted': 'interrupted', 'cancelled': 'cancelled',
                 'skipped': 'skipped', 'mystery': 'unknown'}
        self.fx.thread('root')
        for raw in cases:
            self.fx.thread(raw)
            self.fx.run('run-' + raw, raw, 1, raw)
            self.fx.subagent('native-' + raw, 'root', child=None, status=raw)
        agents = by_id(snapshot(self.fx))
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(agents['t3-local:thread:' + raw]['executionState'], expected)
                self.assertEqual(agents['t3-local:subagent:native-' + raw]['executionState'], expected)

    def test_parent_completion_does_not_hide_its_active_family(self):
        self.fx.thread('parent')
        self.fx.run('parent-run', 'parent', 1, 'completed')
        self.fx.thread('child', parent='parent')
        self.fx.run('child-run', 'child', 1, 'running')
        agents = by_id(snapshot(self.fx))
        self.assertEqual(agents['t3-local:thread:parent']['status'], 'ongoing')
        self.assertEqual(agents['t3-local:thread:parent']['executionState'], 'finished')
        self.assertEqual(agents['t3-local:thread:child']['executionState'], 'ongoing')

    def test_current_run_request_is_waiting_and_terminal_impact_is_scoped(self):
        for raw, impact in [('running', 'waiting'), ('cancelled', 'cancelled'),
                            ('interrupted', 'interrupted')]:
            self.fx.thread(raw)
            self.fx.run('run-' + raw, raw, 1, raw)
            self.fx.plan('plan-' + raw, raw, 'run-' + raw, [('[workflow:main/step-1] Work', 'running')])
            if raw == 'running':
                self.fx.request('approval', raw, 'run-' + raw, 'approval')
        agents = by_id(snapshot(self.fx))
        for raw, impact in [('running', 'waiting'), ('cancelled', 'cancelled'), ('interrupted', 'interrupted')]:
            self.assertEqual(agents['t3-local:thread:' + raw]['executionState'], impact)
            self.assertEqual(agents['t3-local:thread:' + raw]['runImpact'], impact)
            self.assertEqual(agents['t3-local:thread:' + raw]['reportedProgress'], {'step-1': 'ongoing'})
