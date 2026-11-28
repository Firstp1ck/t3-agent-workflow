"""Turnkey setup at real filesystem, SQLite, subprocess and HTTP boundaries."""
import copy
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.request

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import cli
from configuration import ConfigurationError, ConfigurationStore, digest
import setup
from test_monitor import Fixture


class SetupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='workflow-setup-')
        self.folder = Path(self.temp.name)
        self.project = self.folder / 'project with spaces'
        self.project.mkdir()
        self.config = self.folder / 'config/config.json'
        self.store = ConfigurationStore(self.config)
        self.fixture = Fixture(self.folder)
        self.fixture.thread('root', title='PRIVATE TITLE')
        self.fixture.run('r1', 'root', 1, 'running')
        self.fixture.plan('p1', 'root', 'r1', [('[workflow:main/step-1] PRIVATE PLAN', 'running')])
        self.fixture.commit()
        self.records = []

    def tearDown(self):
        record_path = self.store.root / 'setup.json'
        if record_path.exists() and not record_path.is_symlink():
            try:
                self.records.append(json.loads(record_path.read_text()))
            except ValueError:
                pass
        for record in self.records:
            setup.stop_owned(record, self.config)
        self.fixture.db.close()
        self.temp.cleanup()

    def run_setup(self, *extra, expected=0):
        result = subprocess.run([sys.executable, '-B', str(APP / 'cli.py'), '--config', str(self.config),
                                 'setup', *([] if '--stop' in extra else ['--no-tailscale']), *map(str, extra)], text=True, capture_output=True, timeout=35)
        self.assertEqual(result.returncode, expected, result.stderr + result.stdout)
        if expected:
            return result
        report = json.loads(result.stdout)
        if 'pid' in report:
            self.records.append(json.loads((self.store.root / 'setup.json').read_text()))
        return report

    def live_setup(self, *extra):
        return self.run_setup('--userdata', self.folder, '--project', self.project, '--port', 0, *extra)

    def test_cold_setup_is_live_reporting_installed_and_repeat_reuses_process(self):
        original = b'# Project rules\n\nKeep my policy.\n'
        (self.project / 'AGENTS.md').write_bytes(original)
        before = self.fixture.path.read_bytes()
        first = self.live_setup()
        self.assertEqual(first['status'], 'ready')
        self.assertEqual(first['connection'], 'connected')
        self.assertEqual(first['markers'], 'observed')
        self.assertEqual(first['workflow'], 'firstpick@1.0.0/main')
        self.assertEqual(first['mode'], 'lightweight')
        self.assertFalse(first['autostart'])
        self.assertNotIn('PRIVATE', json.dumps(first))
        self.assertTrue((self.project / 'AGENTS.md').read_bytes().startswith(original))
        self.assertEqual(Path(first['projectBackups'][0]['backup']).read_bytes(), original)
        self.assertIn(first['instructions'], (self.project / 'CLAUDE.md').read_text())
        with urllib.request.urlopen(first['url'], timeout=5) as response:
            self.assertIn(b'workflow-tracking-notice', response.read())
        self.assertEqual(self.fixture.path.read_bytes(), before)
        installed = (self.project / 'AGENTS.md').read_bytes()
        second = self.live_setup()
        self.assertEqual(second['pid'], first['pid'])
        self.assertEqual(second['url'], first['url'])
        self.assertEqual(second['process'], 'reused')
        self.assertFalse(second['configurationChanged'])
        self.assertEqual(second['projectFilesChanged'], [])
        self.assertEqual((self.project / 'AGENTS.md').read_bytes(), installed)

    def test_occupied_port_is_not_replaced(self):
        with socket.socket() as occupant:
            occupant.bind(('127.0.0.1', 0))
            occupant.listen()
            port = occupant.getsockname()[1]
            report = self.live_setup('--port', port)
            self.assertNotEqual(report['url'], f'http://127.0.0.1:{port}/')
            with socket.create_connection(('127.0.0.1', port), timeout=2):
                pass

    def test_native_observation_handoff_survives_t3_source_id_collision(self):
        self.live_setup()
        old = self.store.load()
        effective = copy.deepcopy(old.effective)
        effective['sources']['local-codex'] = effective['sources'].pop(effective['selectedSource'])
        effective['selectedSource'] = 'local-codex'
        with self.store.lock():
            self.store.publish(old, effective, old.snapshots, old.registry)
        import reports
        reports.write(self.store.root / 'live.sqlite', 'codex', 'native-session', self.project, 'start', workflow='firstpick/main')
        report = self.live_setup()
        self.assertTrue(report['standaloneConnectors']['observed'])
        with urllib.request.urlopen(report['url'] + 'api/state', timeout=5) as response:
            state = json.load(response)
        local = next(agent for agent in state['agents'] if agent.get('observation', {}).get('kind') == 'local-report')
        self.assertTrue(local['id'].startswith('report-local-codex:'))

    def test_missing_source_is_reference_ready_and_never_claims_tracking(self):
        report = self.live_setup('--database', self.folder / 'missing.sqlite')
        self.assertEqual(report['status'], 'reference-ready')
        self.assertEqual(report['connection'], 'unavailable')
        self.assertEqual(report['markers'], 'unknown')
        self.assertTrue(any('not verified' in warning for warning in report['warnings']))
        self.assertFalse((self.folder / 'missing.sqlite').exists())

    def test_changed_owned_configuration_restarts_only_its_process(self):
        first = self.live_setup()
        identity = setup.process_identity(first['pid'])
        second = self.live_setup('--database', self.folder / 'missing.sqlite')
        self.assertEqual(second['process'], 'restarted')
        self.assertNotEqual(second['pid'], first['pid'])
        self.assertNotEqual(setup.process_identity(first['pid']), identity)
        stopped = self.run_setup('--stop')
        self.assertTrue(stopped['stopped'])
        self.assertFalse((self.store.root / 'setup.json').exists())
        self.assertEqual(self.run_setup('--stop')['status'], 'not-owned-or-not-running')

    def test_custom_workflow_binding_and_existing_user_config_are_preserved(self):
        self.fixture.db.execute('UPDATE projection_projects SET workspace_root=?', (str(self.project),))
        self.fixture.commit()
        report = self.live_setup('--pack', APP / 'tests/packs/accepted/worked-graph.json',
                                 '--workflow', 'field-lab/delivery', '--project-id', 'p1')
        self.assertEqual(report['workflow'], 'field-lab@2.1.0/delivery')
        self.assertIn('field-lab', self.store.load().catalog.active_versions)
        repeat = self.run_setup('--project', self.project, '--port', 0)
        self.assertEqual(repeat['pid'], report['pid'])
        self.assertEqual(repeat['workflow'], 'field-lab@2.1.0/delivery')
        self.assertEqual(repeat['projectFilesChanged'], [])
        self.assertIn('Default root workflow: field-lab@2.1.0/delivery', (self.project / 'AGENTS.md').read_text())
        self.assertIn('field-lab', self.store.load().catalog.active_versions)
        self.assertEqual(self.store.load().effective['projects'][0]['bindings']['rootDefault'], 'field-lab/delivery')

    def test_foreign_process_record_is_never_signalled(self):
        self.run_setup('--no-start')
        proc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])
        try:
            record = {'schemaVersion': 1, 'pid': proc.pid, 'identity': setup.process_identity(proc.pid),
                      'launchPort': 0, 'url': 'http://127.0.0.1:1/', 'fingerprint': digest(b'foreign')}
            self.store._atomic(self.store.root / 'setup.json', json.dumps(record).encode())
            self.assertFalse(self.run_setup('--stop')['stopped'])
            self.live_setup()
            self.assertIsNone(proc.poll())
        finally:
            proc.terminate()
            proc.wait(timeout=5)

    def test_old_start_identity_is_never_treated_as_ownership(self):
        self.live_setup()
        path = self.store.root / 'setup.json'
        record = json.loads(path.read_text())
        record['identity']['start'] = '0'
        path.write_text(json.dumps(record))
        report = self.run_setup('--stop')
        self.assertFalse(report['stopped'])
        self.assertTrue(setup.owned_process(self.records[0], self.config))

    def test_no_start_installs_reporting_without_runtime_or_home_scanning(self):
        report = self.run_setup('--project', self.project, '--no-start')
        self.assertEqual(report['status'], 'configured')
        self.assertNotIn('pid', report)
        self.assertFalse((self.store.root / 'setup.json').exists())
        self.assertEqual(report['standaloneConnectors']['status'], 'installed')
        self.assertFalse(report['standaloneConnectors']['observed'])

    def test_symlink_or_malformed_policy_fails_before_config_publication(self):
        outside = self.folder / 'untouched.md'
        outside.write_text('Do not edit me')
        agents = self.project / 'AGENTS.md'
        agents.symlink_to(outside)
        self.run_setup('--project', self.project, '--no-start', expected=1)
        self.assertFalse(self.config.exists())
        self.assertEqual(outside.read_text(), 'Do not edit me')
        agents.unlink()
        agents.write_text(setup.BEGIN + '\nmissing end')
        self.run_setup('--project', self.project, '--no-start', expected=1)
        self.assertFalse(self.config.exists())

    def test_invalid_workflow_and_corrupt_config_fail_without_reset(self):
        self.run_setup('--workflow', 'missing/workflow', '--no-start', expected=1)
        self.assertFalse(self.config.exists())
        self.run_setup('--no-start')
        self.config.write_text('broken')
        self.run_setup('--no-start', expected=1)
        self.assertEqual(self.config.read_text(), 'broken')

    def test_corrupt_process_record_is_rejected_without_signalling_or_reset(self):
        self.live_setup()
        record_path = self.store.root / 'setup.json'
        record = json.loads(record_path.read_text())
        record['url'] = None
        raw = json.dumps(record)
        record_path.write_text(raw)
        result = self.run_setup('--stop', expected=1)
        self.assertIn('invalid setup process record', result.stderr)
        self.assertEqual(record_path.read_text(), raw)
        self.assertTrue(setup.owned_process(self.records[0], self.config))

    def test_empty_workflow_or_project_id_is_not_silently_ignored(self):
        self.run_setup('--workflow', '', '--no-start', expected=1)
        self.run_setup('--workflow', 'firstpick/main', '--project-id', '', '--no-start', expected=1)
        self.assertFalse(self.config.exists())

    def test_owned_monitor_can_be_stopped_even_when_configuration_is_corrupt(self):
        self.live_setup()
        self.config.write_text('broken')
        self.assertTrue(self.run_setup('--stop')['stopped'])
        self.assertEqual(self.config.read_text(), 'broken')

    def test_fifo_log_is_rejected_promptly_without_starting_monitor(self):
        self.run_setup('--no-start')
        log = self.store.root / 'setup.log'
        os.mkfifo(log)
        result = self.run_setup('--userdata', self.folder, '--port', 0, expected=1)
        self.assertIn('setup log must be a regular file', result.stderr)
        self.assertFalse((self.store.root / 'setup.json').exists())

    def test_user_edits_outside_managed_block_survive_and_receive_new_backup(self):
        self.run_setup('--project', self.project, '--no-start')
        agents = self.project / 'AGENTS.md'
        text = '# New user instruction\n' + agents.read_text()
        agents.write_text(text)
        report = self.run_setup('--project', self.project, '--no-start')
        self.assertEqual(agents.read_text(), text)
        self.assertEqual(report['projectFilesChanged'], [])

    def test_failed_record_publication_does_not_leave_unowned_monitor(self):
        args = cli.parser().parse_args(['--config', str(self.config), 'setup', '--no-tailscale', '--userdata', str(self.folder), '--port', '0'])
        processes = []
        popen = subprocess.Popen
        atomic = ConfigurationStore._atomic
        def launch(*args, **kwargs):
            proc = popen(*args, **kwargs)
            if 'monitor.py' in str(args[0]):
                processes.append(proc)
            return proc
        def fail_record(store, path, raw):
            if path.name == 'setup.json':
                raise OSError('injected record failure')
            return atomic(store, path, raw)
        with patch('setup.subprocess.Popen', side_effect=launch), patch.object(ConfigurationStore, '_atomic', fail_record):
            with self.assertRaises(OSError):
                setup.setup(args)
        self.assertTrue(processes)
        self.assertTrue(all(proc.poll() is not None for proc in processes))


if __name__ == '__main__':
    unittest.main()
