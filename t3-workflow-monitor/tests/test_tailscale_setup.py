"""Serve CLI fixture with persistent state; never touches the host's Tailscale."""
import json
import hashlib
from http.server import BaseHTTPRequestHandler
import os
from pathlib import Path
import sys
import tempfile
from socketserver import UnixStreamServer
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
import cli
from configuration import ConfigurationError, ConfigurationStore
import setup
import tailscale_setup as ts
from test_monitor import Fixture

HOST = 'example.test-tail.ts.net'
ORIGIN = 'https://' + HOST + ':8876'

FAKE_CLI = r'''
import json, os, sys
from pathlib import Path
p = Path(os.environ['TS_TEST_STATE'])
state = json.loads(p.read_text())
a = sys.argv[1:]
with p.with_suffix('.calls').open('a') as log:
    log.write(json.dumps(a) + '\n')
if state.get('fail'):
    print('private account information', file=sys.stderr)
    sys.exit(1)
if a == ['status', '--json']:
    print(json.dumps({'BackendState': state.get('backend', 'Running'),
                     'Self': {'DNSName': 'example.test-tail.ts.net.'}}))
elif a == ['serve', 'status', '--json']:
    print(json.dumps(state['config']))
else:
    sys.exit(2)
'''


class TailscaleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='workflow-tailscale-')
        self.folder = Path(self.temp.name)
        self.bin = self.folder / 'bin'
        self.bin.mkdir()
        executable = self.bin / 'tailscale'
        executable.write_text('#!' + sys.executable + '\n' + FAKE_CLI)
        executable.chmod(0o700)
        self.state_path = self.folder / 'tailscale-state.json'
        self.write_state({})
        self.env = patch.dict(os.environ, {'PATH': str(self.bin) + os.pathsep + os.environ['PATH'],
                                          'TS_TEST_STATE': str(self.state_path)})
        self.env.start()
        state_path = self.state_path
        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):
                state = json.loads(state_path.read_text())
                raw = json.dumps(state['config'], sort_keys=True).encode()
                handler.send_response(200)
                if not state.get('omit_etag'):
                    handler.send_header('ETag', hashlib.sha256(raw).hexdigest())
                handler.end_headers()
                handler.wfile.write(raw)

            def do_POST(handler):
                proposed = json.loads(handler.rfile.read(int(handler.headers['Content-Length'])))
                state = json.loads(state_path.read_text())
                with state_path.with_suffix('.posts').open('a') as log:
                    log.write(json.dumps(proposed) + '\n')
                # Insert an independent client's change after setup's checked read.
                if state.get('race'):
                    state['config'].setdefault('TCP', {})['8876'] = {'HTTPS': True}
                    state['config'].setdefault('Web', {})[HOST + ':8876'] = {'Handlers': {'/': {'Text': 'foreign race'}}}
                    state_path.write_text(json.dumps(state))
                tag = hashlib.sha256(json.dumps(state['config'], sort_keys=True).encode()).hexdigest()
                if handler.headers.get('If-Match') != tag:
                    handler.send_response(412)
                elif state.get('fail_publish'):
                    handler.send_response(500)
                else:
                    state['config'] = proposed
                    state_path.write_text(json.dumps(state))
                    handler.send_response(200)
                handler.end_headers()

            def log_message(handler, *args):
                pass
        self.socket_path = str(self.folder / 'tailscaled.sock')
        self.server = UnixStreamServer(self.socket_path, Handler)
        self.server_thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.server_thread.start()
        self.socket_patch = patch.object(ts, 'SOCKET_PATH', self.socket_path)
        self.socket_patch.start()
        self.store = ConfigurationStore(self.folder / 'config.json')
        self.store.root.mkdir()

    def tearDown(self):
        self.socket_patch.stop()
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=2)
        self.env.stop()
        self.temp.cleanup()

    def write_state(self, config, **extra):
        self.state_path.write_text(json.dumps({'config': config, **extra}))

    def config(self):
        return json.loads(self.state_path.read_text())['config']

    def test_detect_publish_reuse_and_remove_only_owned_route(self):
        other = {'TCP': {'443': {'HTTPS': True}}, 'Web': {HOST + ':443': {'Handlers': {'/': {'Text': 'existing'}}}}}
        self.write_state(other)
        origin, report = ts.detect(self.store, 8876)
        self.assertEqual(origin, ORIGIN)
        ts.publish(self.store, origin, 'http://127.0.0.1:12345/')
        first = self.config()
        self.assertEqual(first['TCP']['443'], other['TCP']['443'])
        self.assertEqual(first['Web'][HOST + ':443'], other['Web'][HOST + ':443'])
        ts.publish(self.store, origin, 'http://127.0.0.1:12345/')
        self.assertEqual(len(self.state_path.with_suffix('.posts').read_text().splitlines()), 1)
        self.assertEqual(ts.detect(self.store, 8876)[0], origin)
        self.assertEqual(ts.remove_owned(self.store), 'removed')
        self.assertEqual(self.config(), other)

    def test_occupied_ports_include_foreground_tcp_web_and_funnel(self):
        self.write_state({'TCP': {'8876': {'TCPForward': 'localhost:1'}},
                          'Web': {HOST + ':8877': {'Handlers': {}}},
                          'AllowFunnel': {HOST + ':8878': True},
                          'Foreground': {'session': {'TCP': {'8879': {'HTTPS': True}}}}})
        before = self.config()
        self.assertEqual(ts.detect(self.store, 8876)[0], 'https://' + HOST + ':8880')
        with self.assertRaises(ts.TailscaleError):
            ts.detect(self.store, 8876, explicit=True)
        self.assertEqual(self.config(), before)

    def test_changed_or_public_route_is_not_modified_or_removed(self):
        for kind in ('backend', 'path', 'funnel', 'shared-web', 'shared-funnel'):
            with self.subTest(kind=kind):
                self.write_state({})
                ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12345/')
                config = self.config()
                if kind == 'backend':
                    config['Web'][HOST + ':8876']['Handlers']['/']['Proxy'] = 'http://127.0.0.1:2'
                elif kind == 'path':
                    config['Web'][HOST + ':8876']['Handlers']['/other'] = {'Text': 'foreign'}
                elif kind == 'funnel':
                    config['AllowFunnel'] = {HOST + ':8876': True}
                elif kind == 'shared-web':
                    config['Web']['other.test-tail.ts.net:8876'] = {'Handlers': {'/': {'Text': 'foreign'}}}
                else:
                    config['AllowFunnel'] = {'other.test-tail.ts.net:8876': True}
                self.write_state(config)
                with self.assertRaises(ts.TailscaleError):
                    ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12346/')
                self.assertEqual(ts.remove_owned(self.store), 'changed-externally')
                self.assertEqual(self.config(), config)

    def test_concurrent_publish_and_remove_preserve_foreign_change(self):
        for operation in ('publish', 'remove'):
            with self.subTest(operation=operation):
                self.write_state({})
                if operation == 'remove':
                    ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12345/')
                self.write_state(self.config(), race=True)
                with self.assertRaisesRegex(ts.TailscaleError, 'changed concurrently'):
                    if operation == 'publish':
                        ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12346/')
                    else:
                        ts.remove_owned(self.store)
                self.assertEqual(self.config()['Web'][HOST + ':8876']['Handlers']['/'], {'Text': 'foreign race'})

    def test_backend_change_updates_owned_route_and_detects_port_race(self):
        ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12345/')
        ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12346/')
        self.assertTrue(ts.matches(self.config(), ts.load_record(self.store)))
        origin, _ = ts.detect(self.store, 9999, explicit=True)
        config = self.config()
        config['TCP']['9999'] = {'TCPForward': 'localhost:5'}
        self.write_state(config)
        with self.assertRaises(ts.TailscaleError):
            ts.publish(self.store, origin, 'http://127.0.0.1:12346/')
        self.assertEqual(self.config(), config)

    def test_absent_offline_error_and_malformed_state(self):
        with patch.object(ts.shutil, 'which', return_value=None):
            self.assertEqual(ts.detect(self.store, 8876), (None, {'status': 'not-installed'}))
        self.write_state({}, backend='Stopped')
        self.assertEqual(ts.detect(self.store, 8876), (None, {'status': 'not-running'}))
        self.write_state({}, fail=True)
        with self.assertRaises(ts.TailscaleError) as error:
            ts.detect(self.store, 8876)
        self.assertNotIn('private', str(error.exception))
        self.write_state({'TCP': []})
        with self.assertRaises(ts.TailscaleError):
            ts.detect(self.store, 8876)
        (self.store.root / 'tailscale.json').write_text('[]')
        with self.assertRaises(ConfigurationError):
            ts.load_record(self.store)

    def test_missing_conditional_api_support_or_socket_preserves_services(self):
        other = {'TCP': {'443': {'HTTPS': True}}}
        self.write_state(other, omit_etag=True)
        with self.assertRaisesRegex(ts.TailscaleError, 'conditional Serve updates'):
            ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12345/')
        self.assertEqual(self.config(), other)
        self.assertFalse(self.state_path.with_suffix('.posts').exists())
        with patch.object(ts, 'SOCKET_PATH', str(self.folder / 'missing.sock')):
            with self.assertRaisesRegex(ts.TailscaleError, 'API unavailable'):
                ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12345/')
        self.assertEqual(self.config(), other)

    def test_failed_backend_update_preserves_ownership_for_retry_and_stop(self):
        for retry in (True, False):
            with self.subTest(retry=retry):
                self.write_state({})
                ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12345/')
                self.write_state(self.config(), fail_publish=True)
                with self.assertRaises(ts.TailscaleError):
                    ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12346/')
                intent = ts.load_record(self.store)
                self.assertEqual(intent['previousTarget'], 'http://127.0.0.1:12345')
                self.assertTrue(ts.matches(self.config(), intent))
                self.write_state(self.config())
                if retry:
                    self.assertEqual(ts.detect(self.store, 8876)[0], ORIGIN)
                    ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12346/')
                    self.assertNotIn('previousTarget', ts.load_record(self.store))
                    self.assertEqual(ts.load_record(self.store)['target'], 'http://127.0.0.1:12346')
                self.assertEqual(ts.remove_owned(self.store), 'removed')

    def test_interruption_after_backend_update_is_recovered_on_repeat(self):
        ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12345/')
        atomic = self.store._atomic
        def interrupt_commit(path, raw):
            if path.name == 'tailscale.json' and 'previousTarget' not in json.loads(raw):
                raise OSError('injected interruption after applying Serve update')
            return atomic(path, raw)
        with patch.object(self.store, '_atomic', side_effect=interrupt_commit):
            with self.assertRaises(OSError):
                ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12346/')
        self.assertTrue(ts.matches(self.config(), ts.load_record(self.store)))
        ts.publish(self.store, ORIGIN, 'http://127.0.0.1:12346/')
        self.assertEqual(ts.load_record(self.store), {'origin': ORIGIN, 'target': 'http://127.0.0.1:12346'})
        self.assertEqual(ts.remove_owned(self.store), 'removed')

    def test_setup_real_monitor_trusts_only_detected_origin_and_reuses_then_stops(self):
        fixture = Fixture(self.folder)
        fixture.commit()
        parser = cli.parser()
        args = parser.parse_args(['--config', str(self.store.path), 'setup', '--userdata', str(self.folder), '--port', '0'])
        original_verify = setup.verify_page
        remote_checks = []

        def verify(url, revision, origin=None):
            if origin:
                # Verify proxy boundary against the real loopback server. Real TLS is
                # separately checked on the live host; the fixture owns no certificate.
                record = json.loads((self.store.root / 'setup.json').read_text())
                for path in ('', 'api/state'):
                    request = urllib.request.Request(record['url'] + path, headers={'Host': HOST + ':8876', 'Origin': origin})
                    with urllib.request.urlopen(request, timeout=5) as response:
                        self.assertEqual(response.status, 200)
                remote_checks.append(url)
                return {}
            return original_verify(url, revision)

        try:
            with patch.object(setup, 'verify_page', side_effect=verify):
                first = setup.setup(args)
                self.assertEqual(first['tailscale'], {'status': 'ready', 'url': ORIGIN + '/'})
                self.assertEqual(first['url'], ORIGIN + '/')
                record = json.loads((self.store.root / 'setup.json').read_text())
                setup.validate_record(record)
                self.assertTrue(setup.owned_process(record, self.store.path))
                second = setup.setup(args)
                self.assertEqual(second['pid'], first['pid'])
                self.assertEqual(second['process'], 'reused')
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(urllib.request.Request(first['localUrl'], headers={'Host': 'foreign.test:8876'}))
                self.assertEqual(error.exception.code, 403)
                error.exception.close()
                self.assertEqual(len(remote_checks), 2)
            def failed_tls(url, revision, origin=None):
                if origin:
                    raise OSError('fixture TLS verification failure')
                return original_verify(url, revision)
            with patch.object(setup, 'verify_page', side_effect=failed_tls):
                failed = setup.setup(args)
                self.assertEqual(failed['tailscale']['status'], 'unavailable')
                self.assertEqual(failed['url'], first['localUrl'])
                self.assertEqual(failed['status'], 'ready')
                self.assertTrue(any('could not be verified' in warning for warning in failed['warnings']))
            disabled_args = parser.parse_args(['--config', str(self.store.path), 'setup', '--no-tailscale', '--port', '0'])
            disabled = setup.setup(disabled_args)
            self.assertEqual(disabled['tailscale'], {'status': 'disabled', 'cleanup': 'removed'})
            with self.assertRaises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(urllib.request.Request(disabled['url'], headers={'Host': HOST + ':8876'}))
            self.assertEqual(error.exception.code, 403)
            error.exception.close()
            stop_args = parser.parse_args(['--config', str(self.store.path), 'setup', '--stop'])
            stopped = setup.setup(stop_args)
            self.assertTrue(stopped['stopped'])
            self.assertEqual(stopped['tailscale'], 'not-configured')
            self.assertEqual(self.config(), {'TCP': {}, 'Web': {}})
        finally:
            path = self.store.root / 'setup.json'
            if path.exists():
                setup.stop_owned(json.loads(path.read_text()), self.store.path)
            fixture.db.close()


if __name__ == '__main__':
    unittest.main()
