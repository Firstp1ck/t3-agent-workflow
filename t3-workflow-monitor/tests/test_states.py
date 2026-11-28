"""Worked state expectations at the real SQLite-to-monitor boundary."""
from test_monitor import FixtureCase, snapshot, by_id


class ExpandedStatesTests(FixtureCase):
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
