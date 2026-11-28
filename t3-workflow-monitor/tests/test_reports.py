"""Real process, SQLite and HTTP boundaries for standalone observation."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import urllib.request

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from configuration import ConfigurationStore
import cli
import connectors
import reports
import setup


class ReportsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='local-workflow-')
        self.folder = Path(self.temp.name)
        self.project = self.folder / "project's $directory"
        self.project.mkdir()
        self.config = self.folder / 'config/config.json'
        args = cli.parser().parse_args(['--config', str(self.config), 'setup', '--no-start', '--project', str(self.project),
                                        '--database', str(self.folder / 'absent-t3.sqlite')])
        self.setup_report = setup.setup(args)
        self.store = ConfigurationStore(self.config)
        self.path = self.store.root / 'live.sqlite'
        self.catalog = self.store.load().catalog

    def tearDown(self):
        self.temp.cleanup()

    def command(self, *args, payload=None, expected=0):
        result = subprocess.run([sys.executable, '-B', str(APP / 'cli.py'), '--config', str(self.config), *map(str, args)],
                                input=json.dumps(payload) if payload is not None else None,
                                text=True, capture_output=True, timeout=8)
        self.assertEqual(result.returncode, expected, result.stderr)
        return json.loads(result.stdout) if not expected else result.stderr

    def start(self, provider='codex', session='native-session', turn='turn-1', now=None):
        return reports.write(self.path, provider, session, self.project, 'start', turn=turn, now=now)[0]

    def update(self, record, **steps):
        updates = reports.report_steps(self.catalog, 'firstpick/main', steps)
        return reports.write(self.path, record['provider'], record['session'], self.project, 'report', run=record['run'], updates=updates)[0]

    def test_cli_reports_real_step_transitions_and_never_completes_other_steps(self):
        hook = self.command('_hook', '--provider', 'codex', '--event', 'start', '--project', self.project,
                            payload={'session_id': 'native-session', 'turn_id': 'turn-1', 'prompt': 'SECRET', 'transcript_path': '/never/read'})
        record = self.start()
        self.assertIn(record['run'], hook['hookSpecificOutput']['additionalContext'])
        self.command('report', '--provider', 'codex', '--session', record['session'], '--run', record['run'], '--project', self.project,
                     '--workflow', 'firstpick/main', '--steps', json.dumps({'step-1': 'finished', 'step-2': 'ongoing', 'step-3': 'failed'}))
        self.command('_hook', '--provider', 'codex', '--event', 'stop', '--project', self.project,
                     payload={'session_id': record['session'], 'turn_id': 'turn-1', 'last_assistant_message': 'SECRET'})
        agent = reports.read(self.path, self.catalog)[0]
        self.assertEqual(agent['executionState'], 'finished')
        self.assertEqual(agent['reportedProgress'], {'step-1': 'finished', 'step-2': 'ongoing', 'step-3': 'failed'})
        self.assertNotIn('SECRET', json.dumps(agent))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertNotIn('SECRET', db.execute('SELECT record FROM local_sessions').fetchone()[0])

    def test_parallel_provider_sessions_and_late_run_reports_are_isolated(self):
        first = self.start()
        other = self.start('claude', 'native-session')
        second = self.start(turn='turn-2')
        with self.assertRaisesRegex(ValueError, 'current, active'):
            self.update(first, **{'step-1': 'finished'})
        with self.assertRaisesRegex(ValueError, 'another run'):
            reports.write(self.path, 'codex', first['session'], self.project, 'stop', turn='turn-1')
        self.update(second, **{'step-2': 'ongoing'})
        self.update(other, **{'step-3': 'blocked'})
        agents = {a['provider']: a for a in reports.read(self.path, self.catalog)}
        self.assertEqual(agents['codex']['reportedProgress'], {'step-2': 'ongoing'})
        self.assertEqual(agents['claude']['reportedProgress'], {'step-3': 'blocked'})

    def test_concurrent_reports_merge_and_rejected_transaction_preserves_record(self):
        record = self.start()
        nodes = ['step-1', 'step-2', 'step-3', 'step-4']
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda node: self.update(record, **{node: 'finished'}), nodes))
        self.assertEqual(reports.read(self.path, self.catalog)[0]['reportedProgress'], dict.fromkeys(nodes, 'finished'))
        with self.assertRaisesRegex(ValueError, 'one workflow'):
            updates = reports.report_steps(self.catalog, 'firstpick/worker', {'role-step-1': 'ongoing'})
            reports.write(self.path, 'codex', record['session'], self.project, 'report', run=record['run'], updates=updates)
        self.assertEqual(reports.read(self.path, self.catalog)[0]['reportedProgress'], dict.fromkeys(nodes, 'finished'))

    def test_stale_running_session_becomes_unknown_and_finished_does_not_expire(self):
        record = self.start(now=1000)
        agent = reports.read(self.path, self.catalog, now=2000)[0]
        self.assertTrue(agent['observation']['stale'])
        self.assertEqual(agent['executionState'], 'unknown')
        reports.write(self.path, 'codex', record['session'], self.project, 'stop', turn='turn-1', now=1100)
        agent = reports.read(self.path, self.catalog, now=10000)[0]
        self.assertEqual(agent['executionState'], 'finished')
        self.assertFalse(agent['observation']['stale'])

    def test_invalid_node_state_run_and_ended_reports_are_rejected_without_mutation(self):
        record = self.start()
        before = self.path.read_bytes()
        for values in ({'invented': 'ongoing'}, {'step-1': 'success'}, {'step-1': []}):
            with self.assertRaises(ValueError):
                reports.report_steps(self.catalog, 'firstpick/main', values)
        self.assertEqual(self.path.read_bytes(), before)
        reports.write(self.path, 'codex', record['session'], self.project, 'close')
        with self.assertRaises(ValueError):
            self.update(record, **{'step-1': 'finished'})

    def test_native_stop_continuation_can_report_until_session_closes(self):
        record = self.start()
        reports.write(self.path, 'codex', record['session'], self.project, 'stop', turn='turn-1')
        self.update(record, **{'step-1': 'finished', 'step-2': 'ongoing'})
        agent = reports.read(self.path, self.catalog)[0]
        self.assertEqual(agent['executionState'], 'ongoing')
        self.assertEqual(agent['reportedProgress']['step-2'], 'ongoing')
        reports.write(self.path, 'codex', record['session'], self.project, 'close')
        reports.write(self.path, 'codex', record['session'], self.project, 'stop', turn='turn-1')
        self.assertEqual(reports.read(self.path, self.catalog)[0]['executionState'], 'interrupted')
        with self.assertRaises(ValueError):
            self.update(record, **{'step-2': 'finished'})

    def test_unknown_store_version_is_preserved(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('PRAGMA user_version=99')
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, 'version'):
            reports.initialize(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_supported_hook_contracts_and_antigravity_continuations(self):
        base = [sys.executable, '-B', str(APP / 'cli.py'), '--config', str(self.config)]
        for provider in ('codex', 'claude', 'antigravity', 'pi'):
            with self.subTest(provider=provider):
                payload = {'conversationId' if provider == 'antigravity' else 'session_id': 'session-' + provider}
                result = reports.hook(self.path, provider, 'start', payload, self.project, base)
                self.assertTrue(result)
                if provider == 'antigravity':
                    current = reports.read(self.path, self.catalog)[0]['runId']
                    self.assertEqual(reports.hook(self.path, provider, 'start', payload, self.project, base), {})
                    self.assertEqual(reports.read(self.path, self.catalog)[0]['runId'], current)
                    payload.update(terminationReason='model_stop', fullyIdle=False)
                    reports.hook(self.path, provider, 'stop', payload, self.project, base)
                    self.assertEqual(reports.read(self.path, self.catalog)[0]['executionState'], 'waiting')
                    payload.update(fullyIdle=True)
                reports.hook(self.path, provider, 'stop', payload, self.project, base)
                self.assertEqual(reports.read(self.path, self.catalog)[0]['executionState'], 'finished')

    def test_claude_native_prompt_id_deduplicates_start_and_rejects_old_stop(self):
        command = [sys.executable, '-B', str(APP / 'cli.py'), '--config', str(self.config)]
        payload = {'session_id': 'claude-prompt-id', 'prompt_id': 'prompt-1'}
        first = reports.hook(self.path, 'claude', 'start', payload, self.project, command)
        record = reports.read(self.path, self.catalog)[0]
        self.assertIn(record['runId'], first['hookSpecificOutput']['additionalContext'])
        self.assertEqual(reports.hook(self.path, 'claude', 'start', payload, self.project, command), {})
        self.assertEqual(reports.read(self.path, self.catalog)[0]['runId'], record['runId'])
        reports.hook(self.path, 'claude', 'start', dict(payload, prompt_id='prompt-2'), self.project, command)
        with self.assertRaisesRegex(ValueError, 'another run'):
            reports.hook(self.path, 'claude', 'stop', payload, self.project, command)

    def test_setup_preserves_native_settings_and_is_repeatable(self):
        path = self.project / '.claude/settings.local.json'
        settings = {'permissions': {'allow': ['Read']}, 'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'echo personal'}]}]}}
        path.write_text(json.dumps(settings))
        prepared = connectors.edits(self.project, self.config, Path(self.setup_report['instructions']), 'firstpick/main')
        setup.install_reporting(self.store, prepared)
        value = json.loads(path.read_text())
        self.assertEqual(value['permissions'], settings['permissions'])
        self.assertEqual(value['hooks']['Stop'][0], settings['hooks']['Stop'][0])
        self.assertEqual(len(value['hooks']['Stop']), 2)
        again = connectors.edits(self.project, self.config, Path(self.setup_report['instructions']), 'firstpick/main')
        self.assertEqual(setup.install_reporting(self.store, again), [])

    def test_real_installed_shell_hooks_handle_paths_without_shell_expansion(self):
        value = json.loads((self.project / '.claude/settings.local.json').read_text())
        command = value['hooks']['UserPromptSubmit'][0]['hooks'][0]['command']
        result = subprocess.run(command, shell=True, input=json.dumps({'session_id': 'claude-real'}), text=True,
                                cwd=self.project, capture_output=True, timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reports.read(self.path, self.catalog)[0]['provider'], 'claude')

    def test_pi_generated_extension_loads_through_installed_native_loader(self):
        pi = shutil.which('pi')
        if not pi or not shutil.which('node'):
            self.skipTest('native Pi/Node is not installed')
        loader = Path(pi).resolve().parents[1] / 'core/extensions/loader.js'
        if not loader.exists():
            self.skipTest('installed Pi does not expose its extension loader')
        extension = self.project / '.pi/extensions/t3-agent-workflow.js'
        script = '''const {loadExtensions} = await import(process.argv[1]);
const loaded=await loadExtensions([process.argv[2]], process.argv[3]);
if(loaded.errors.length || loaded.extensions.length!==1)throw Error(JSON.stringify(loaded.errors));
const handlers=loaded.extensions[0].handlers;
const ctx={sessionManager:{getSessionId:()=>"native-pi-loader"},ui:{notify:(text)=>{throw Error(text)}}};
for(const h of handlers.get('before_agent_start')) {
  const result=await h({},ctx);if(!result.message.content.includes('--run'))throw Error('No execution context');
}
for(const h of handlers.get('turn_end'))await h({message:{stopReason:'error'}},ctx);
for(const h of handlers.get('agent_settled'))await h({aborted:false},ctx);
console.log('native loader and lifecycle passed');'''
        result = subprocess.run(['node', '--input-type=module', '-e', script, loader.as_uri(), str(extension), str(self.project)],
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(reports.read(self.path, self.catalog)[0]['executionState'], 'failed')

    def test_workflow_reassignment_replaces_own_hooks_and_preserves_others(self):
        before = (self.project / '.codex/hooks.json').read_text()
        prepared = connectors.edits(self.project, self.config, Path(self.setup_report['instructions']), 'firstpick/worker')
        setup.install_reporting(self.store, prepared)
        value = json.loads((self.project / '.codex/hooks.json').read_text())
        self.assertEqual(len(value['hooks']['UserPromptSubmit']), 1)
        self.assertIn('--workflow firstpick/worker', value['hooks']['UserPromptSubmit'][0]['hooks'][0]['command'])
        self.assertNotEqual((self.project / '.codex/hooks.json').read_text(), before)

    def test_user_hook_disable_flags_and_native_options_survive_setup(self):
        anti = self.project / '.agents/hooks.json'
        value = json.loads(anti.read_text())
        value['t3-agent-workflow']['enabled'] = False
        value['t3-agent-workflow']['Stop'][0]['timeout'] = 3
        anti.write_text(json.dumps(value))
        codex = self.project / '.codex/hooks.json'
        settings = json.loads(codex.read_text())
        settings['hooks']['Stop'][0]['matcher'] = 'custom'
        settings['hooks']['Stop'][0]['hooks'][0]['timeout'] = 2
        codex.write_text(json.dumps(settings))
        prepared = connectors.edits(self.project, self.config, Path(self.setup_report['instructions']), 'firstpick/worker')
        setup.install_reporting(self.store, prepared)
        value = json.loads(anti.read_text())['t3-agent-workflow']
        self.assertFalse(value['enabled'])
        self.assertEqual(value['Stop'][0]['timeout'], 3)
        settings = json.loads(codex.read_text())
        self.assertEqual(settings['hooks']['Stop'][0]['matcher'], 'custom')
        self.assertEqual(settings['hooks']['Stop'][0]['hooks'][0]['timeout'], 2)

    def test_duplicate_report_and_native_setting_keys_are_rejected(self):
        record = self.start()
        error = self.command('report', '--provider', 'codex', '--session', record['session'], '--run', record['run'],
                             '--project', self.project, '--workflow', 'firstpick/main',
                             '--steps', '{"step-1":"finished","step-1":"failed"}', expected=1)
        self.assertIn('invalid configuration JSON', error)
        self.assertEqual(reports.read(self.path, self.catalog)[0]['reportedProgress'], {})
        path = self.project / '.codex/hooks.json'
        path.write_text('{"hooks":{},"hooks":{}}')
        before = path.read_bytes()
        with self.assertRaises(ValueError):
            connectors.edits(self.project, self.config, Path(self.setup_report['instructions']), 'firstpick/main')
        self.assertEqual(path.read_bytes(), before)

    def test_live_http_reads_new_reports_after_start_without_writing_store(self):
        proc, port = cli.start_fixture_server(self.config, 0)
        try:
            def state():
                with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/state', timeout=5) as response:
                    return json.load(response)
            self.assertEqual(state()['agents'], [])
            first = self.start()
            self.update(first, **{'step-1': 'ongoing'})
            before = self.path.read_bytes()
            live = state()
            self.assertEqual(live['connection']['status'], 'connected')
            self.assertEqual(live['agents'][0]['reportedProgress'], {'step-1': 'ongoing'})
            self.assertEqual(self.path.read_bytes(), before)
            self.update(first, **{'step-1': 'finished', 'step-2': 'failed'})
            self.assertEqual(state()['agents'][0]['reportedProgress'], {'step-1': 'finished', 'step-2': 'failed'})
        finally:
            cli.stop_fixture_server(proc)

    def test_source_health_disambiguates_a_configured_local_reports_source_name(self):
        import monitor
        self.start()
        t3 = monitor.StateSampler(self.folder / 'absent.sqlite', self.folder, catalog=self.catalog, source_id='local-reports')
        state = reports.CombinedSampler(t3, self.path).state()
        self.assertEqual([(s['kind'], s['status']) for s in state['sources']], [('t3', 'unavailable'), ('local-report', 'connected')])
        self.assertEqual(state['connection']['status'], 'connected')

    def test_t3_native_session_prevents_a_duplicate_failed_hook_card(self):
        import monitor
        from test_monitor import Fixture
        fixture = Fixture(self.folder)
        self.addCleanup(fixture.db.close)
        fixture.thread('settled-thread', provider='claudeAgent')
        fixture.run('failed-run', 'settled-thread', 1, 'failed', provider='claudeAgent')
        fixture.db.execute("UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json, '$.settledOverride', 'settled')")
        fixture.db.execute('CREATE TABLE orchestration_v2_projection_provider_threads (thread_id TEXT, provider TEXT, payload_json TEXT, updated_at TEXT)')
        native = {'nativeThreadRef': {'driver': 'claudeAgent', 'nativeId': 'native-session', 'strength': 'strong'}}
        fixture.db.execute('INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?,?)',
                           ('settled-thread', 'claudeAgent', json.dumps(native), '2026-11-28T12:00:00Z'))
        fixture.commit()
        self.start('claude')
        reports.write(self.path, 'claude', 'native-session', self.project, 'error')
        reports.write(self.path, 'claude', 'native-session', self.project, 'close')
        # An identical session string on another provider is still independent.
        self.start('codex')
        t3 = monitor.StateSampler(fixture.path, self.folder, catalog=self.catalog, interval_s=0)
        combined = reports.CombinedSampler(t3, self.path)
        state = combined.state()
        self.assertEqual([a['id'] for a in state['agents']],
                         ['local-codex:thread:native-session', 't3-local:thread:settled-thread'])
        self.assertEqual(state['agents'][1]['settledOverride'], 'settled')
        self.assertEqual(state['agents'][1]['executionState'], 'failed')
        self.assertNotIn('nativeThreadRef', json.dumps(state))
        # Reopening T3 uses its existing card, without resurrecting the duplicate.
        fixture.db.execute("UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json, '$.settledOverride', 'active')")
        fixture.bump()
        self.assertEqual(combined.state()['agents'][1]['settledOverride'], 'active')
        # The canonical card keeps the local observation's place in the budget.
        fixture.thread('newer-root')
        fixture.run('newer-run', 'newer-root', 1, 'running')
        fixture.bump()
        from unittest.mock import patch
        with patch.object(reports, 'MAX_SESSIONS', 2):
            limited = combined.state()
        self.assertEqual([a['id'] for a in limited['agents']],
                         ['local-codex:thread:native-session', 't3-local:thread:settled-thread'])
        self.assertTrue(limited['source']['truncated'])
        # Local observations remain a fallback if T3 is unavailable.
        with closing(sqlite3.connect(fixture.path)) as conn:
            conn.execute('DROP TABLE orchestration_v2_projection_metadata')
        self.assertIn('local-claude:thread:native-session', [a['id'] for a in combined.state()['agents']])

    def test_weak_or_mismatched_t3_native_references_do_not_hide_local_sessions(self):
        import monitor
        from test_monitor import Fixture
        fixture = Fixture(self.folder)
        self.addCleanup(fixture.db.close)
        fixture.thread('root', provider='claudeAgent')
        fixture.run('run', 'root', 1, 'completed', provider='claudeAgent')
        fixture.db.execute('CREATE TABLE orchestration_v2_projection_provider_threads (thread_id TEXT, provider TEXT, payload_json TEXT, updated_at TEXT)')
        for strength, driver in [('weak', 'claudeAgent'), ('strong', 'codex')]:
            fixture.db.execute('INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?,?)',
                               ('root', 'claudeAgent', json.dumps({'nativeThreadRef': {
                                   'driver': driver, 'nativeId': 'native-session', 'strength': strength}}), '2026-11-28T12:00:00Z'))
        fixture.commit()
        self.start('claude')
        t3 = monitor.StateSampler(fixture.path, self.folder, catalog=self.catalog)
        self.assertIn('local-claude:thread:native-session',
                      [a['id'] for a in reports.CombinedSampler(t3, self.path).state()['agents']])

    def test_ambiguous_t3_native_session_ownership_keeps_the_local_observation(self):
        import monitor
        from test_monitor import Fixture
        fixture = Fixture(self.folder)
        self.addCleanup(fixture.db.close)
        fixture.db.execute('CREATE TABLE orchestration_v2_projection_provider_threads (thread_id TEXT, provider TEXT, payload_json TEXT, updated_at TEXT)')
        for tid in ['first', 'second']:
            fixture.thread(tid, provider='claudeAgent')
            fixture.run('run-' + tid, tid, 1, 'completed', provider='claudeAgent')
            fixture.db.execute('INSERT INTO orchestration_v2_projection_provider_threads VALUES (?,?,?,?)',
                               (tid, 'claudeAgent', json.dumps({'nativeThreadRef': {
                                   'driver': 'claudeAgent', 'nativeId': 'native-session', 'strength': 'strong'}}), '2026-11-28T12:00:00Z'))
        fixture.commit()
        self.start('claude')
        t3 = monitor.StateSampler(fixture.path, self.folder, catalog=self.catalog)
        self.assertIn('local-claude:thread:native-session',
                      [a['id'] for a in reports.CombinedSampler(t3, self.path).state()['agents']])


if __name__ == '__main__':
    unittest.main()
