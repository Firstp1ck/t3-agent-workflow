"""CLI-owned, repeatable local setup; the monitor remains read-only."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.request

from assemble import catalog_document
from configuration import (APP, ConfigurationError, ConfigurationStore, default_config_path,
                           digest, prepare, read_bytes, read_json, source_paths,
                           reporting_instructions, validate_effective)
from evidence import EvidenceResolver, valid_raw_id

BEGIN = '<!-- t3-agent-workflow:begin -->'
END = '<!-- t3-agent-workflow:end -->'
MAX_POLICY_BYTES = 1024 * 1024


def project_edits(project: Path | None, instructions: Path, root_workflow=None, child_workflow=None):
    """Prepare both edits before writes so malformed instructions fail early."""
    if project is None:
        return []
    project = project.resolve(strict=True)
    if not project.is_dir():
        raise ConfigurationError('project must be an existing directory')
    # JSON quoting keeps unusual paths on one line; this is text, never shell code.
    block = (BEGIN + '\n## Workflow progress reporting\n\n'
             'For tasks using a configured workflow, read the reporting instructions at '
             + json.dumps(str(instructions), ensure_ascii=False) + '.\n'
             'Use the normal agent interface. Inside T3 use its supported structured-plan tool; '
             'standalone sessions use the exact reporting command injected by their native connector '
             '(see .t3-agent-workflow/reporting.md). '
             'Report only observed progress; keep missing evidence explicit.\n'
             + 'Default root workflow: ' + (root_workflow or 'none; select a workflow explicitly') + '.\n'
             + 'Default child reference: ' + (child_workflow or 'none; use the explicit child assignment') + '. '
             'An explicit task or child-brief assignment takes precedence over these defaults.\n'
             'Include the assigned workflow and reporting reference in child briefs.\n'
             + END)
    edits = []
    for name in ('AGENTS.md', 'CLAUDE.md'):
        path = project / name
        if path.is_symlink():
            raise ConfigurationError('project instruction symlinks are not edited; select a local project')
        original = read_bytes(path, MAX_POLICY_BYTES) if path.exists() else None
        try:
            text = original.decode('utf-8') if original is not None else ''
        except UnicodeError as exc:
            raise ConfigurationError('project instructions must be UTF-8') from exc
        if BEGIN in text or END in text:
            if text.count(BEGIN) != 1 or text.count(END) != 1 or text.index(BEGIN) > text.index(END):
                raise ConfigurationError('project instructions contain a malformed managed reporting block')
            start, end = text.index(BEGIN), text.index(END) + len(END)
            updated = text[:start] + block + text[end:]
        else:
            updated = text + ('\n\n' if text and not text.endswith('\n') else '\n' if text else '') + block + '\n'
        raw = updated.encode('utf-8')
        if len(raw) > MAX_POLICY_BYTES:
            raise ConfigurationError('project instructions exceed setup byte limit')
        edits.append((path, original, raw))
    return edits


def install_reporting(store, edits):
    changes = []
    for path, original, raw in edits:
        if raw == original:
            continue
        # Recheck before replacing: a setup must not silently overwrite another edit.
        current = read_bytes(path, MAX_POLICY_BYTES) if path.exists() or path.is_symlink() else None
        if current != original:
            raise ConfigurationError('project instructions changed during setup; rerun setup')
        if original is not None:
            store._immutable('project-backups', original)
        path.parent.mkdir(parents=True, exist_ok=True)
        store._atomic(path, raw)
        changes.append(str(path))
    return changes


def process_identity(pid):
    if type(pid) is not int or pid <= 1:
        return None
    try:
        fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        if fields[0] == 'Z':
            return None
        return {'start': fields[19], 'boot': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except (OSError, IndexError):
        return None


def monitor_command(config, port, origin=None):
    command = [sys.executable, '-B', str(APP / 'monitor.py'), '--config', str(config), '--port', str(port)]
    return command + (['--tailscale-origin', origin] if origin else [])


def owned_process(record, config):
    if not isinstance(record, dict) or process_identity(record.get('pid')) != record.get('identity') or record.get('identity') is None:
        return False
    try:
        command = Path(f"/proc/{record['pid']}/cmdline").read_bytes().split(b'\0')[:-1]
        return command == [os.fsencode(part) for part in monitor_command(config, record.get('launchPort'), record.get('tailscaleOrigin'))]
    except OSError:
        return False


def validate_record(record):
    if record is None:
        return
    if (not isinstance(record, dict) or set(record) - {'tailscaleOrigin'} != {'schemaVersion', 'pid', 'identity', 'launchPort', 'url', 'fingerprint'}
            or type(record['schemaVersion']) is not int or record['schemaVersion'] != 1
            or type(record['pid']) is not int or record['pid'] <= 1
            or type(record['launchPort']) is not int or not 0 <= record['launchPort'] <= 65535
            or not isinstance(record['identity'], dict) or set(record['identity']) != {'start', 'boot'}
            or not isinstance(record['identity']['start'], str) or not re.fullmatch(r'[0-9]{1,24}', record['identity']['start'])
            or not isinstance(record['identity']['boot'], str) or not re.fullmatch(r'[a-f0-9-]{36}', record['identity']['boot'])
            or not isinstance(record['fingerprint'], str) or not re.fullmatch(r'[a-f0-9]{64}', record['fingerprint'])
            or not isinstance(record['url'], str) or not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}/', record['url'])
            or int(record['url'].rsplit(':', 1)[1][:-1]) > 65535):
        raise ConfigurationError('invalid setup process record; preserve it for diagnosis rather than resetting configuration')
    if 'tailscaleOrigin' in record:
        from monitor import tailscale_origin
        import argparse
        try:
            if tailscale_origin(record['tailscaleOrigin']) != record['tailscaleOrigin']:
                raise ValueError()
        except (TypeError, ValueError, argparse.ArgumentTypeError) as exc:
            raise ConfigurationError('invalid setup Tailscale origin') from exc


def stop_owned(record, config):
    if not owned_process(record, config):
        return False
    # A pidfd pins the process across the identity check, avoiding PID reuse races.
    if not hasattr(os, 'pidfd_open') or not hasattr(signal, 'pidfd_send_signal'):
        raise ConfigurationError('safe process restart requires Linux pidfd support')
    try:
        fd = os.pidfd_open(record['pid'])
    except ProcessLookupError:
        return False
    try:
        if not owned_process(record, config):
            return False
        try:
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        except ProcessLookupError:
            return False
        poller = select.poll()
        poller.register(fd, select.POLLIN)
        if not poller.poll(6000):
            raise ConfigurationError('owned monitor did not stop within six seconds; no replacement started')
        return True
    finally:
        os.close(fd)


def fetch(url, maximum):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=8) as response:
        raw = response.read(maximum + 1)
        if len(raw) > maximum:
            raise ConfigurationError('monitor readiness response exceeds byte limit')
        return raw


def registered_project(database, project):
    """Look up one exact registered workspace, inside a read-only subprocess."""
    script = '''import json, sqlite3, sys
from pathlib import Path
from monitor import open_readonly, restrict_filesystem_writes
restrict_filesystem_writes()
try:
    with open_readonly(Path(sys.argv[1])) as connection:
        rows = connection.execute("SELECT project_id FROM projection_projects WHERE workspace_root=? AND deleted_at IS NULL LIMIT 2", (sys.argv[2],)).fetchall()
    print(json.dumps(rows[0][0] if len(rows)==1 else None))
except (OSError, sqlite3.Error):
    print('null')
'''
    result = subprocess.run([sys.executable, '-B', '-c', script, str(database), str(project.resolve())],
                            cwd=APP, capture_output=True, text=True, timeout=10)
    if result.returncode:
        return None
    project_id = json.loads(result.stdout)
    return project_id if valid_raw_id(project_id) else None


def verify_page(url, revision, origin=None):
    if origin is not None:
        from monitor import tailscale_origin
        if tailscale_origin(origin) != origin or url != origin + '/':
            raise ConfigurationError('invalid Tailscale setup URL')
    elif not re.fullmatch(r'http://127\.0\.0\.1:[1-9][0-9]{0,4}/', url):
        raise ConfigurationError('invalid local setup URL')
    page = fetch(url, 6 * 1024 * 1024)
    if b'id="agent-workflow"' not in page:
        raise ConfigurationError('monitor page readiness failed')
    state = json.loads(fetch(url + 'api/state', 16 * 1024 * 1024))
    if state.get('schemaVersion') != 2 or state.get('catalogRevision') != revision:
        raise ConfigurationError('monitor serves a different catalog; rerun setup')
    return state


def start_monitor(store, port, fingerprint, revision, origin=None):
    log = store.root / 'setup.log'
    if log.is_symlink():
        raise ConfigurationError('setup log must not be a symlink')
    if log.exists() and not log.is_file():
        raise ConfigurationError('setup log must be a regular file')
    # The existing occupant is never stopped. Port 0 lets the OS choose safely.
    with socket.socket() as probe:
        try:
            probe.bind(('127.0.0.1', port))
        except OSError:
            port = 0
    for launch_port in dict.fromkeys((port, 0)):
        committed = False
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0), 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ConfigurationError('setup log must be a regular file')
            os.ftruncate(fd, 0)
        except BaseException:
            os.close(fd)
            raise
        with os.fdopen(fd, 'wb') as output:
            proc = subprocess.Popen(monitor_command(store.path, launch_port, origin), cwd=APP,
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                                    start_new_session=True)
        try:
            deadline = time.monotonic() + 15
            while proc.poll() is None and time.monotonic() < deadline:
                raw = read_bytes(log, 64 * 1024)
                match = re.search(rb'serving (http://127\.0\.0\.1:[0-9]+/)', raw)
                if match:
                    url = match[1].decode('ascii')
                    state = verify_page(url, revision)
                    record = {'schemaVersion': 1, 'pid': proc.pid, 'identity': process_identity(proc.pid),
                              'launchPort': launch_port, 'url': url, 'fingerprint': fingerprint}
                    if origin:
                        record['tailscaleOrigin'] = origin
                    if record['identity'] is None:
                        raise ConfigurationError('cannot establish monitor process ownership')
                    store._atomic(store.root / 'setup.json', json.dumps(record, sort_keys=True).encode())
                    committed = True
                    return record, state
                time.sleep(.05)
            if b'cannot bind' not in read_bytes(log, 64 * 1024) or launch_port == 0:
                raise ConfigurationError('monitor startup failed; inspect setup.log in the private config store')
        finally:
            if proc.poll() is None and not committed:
                proc.terminate()
                try:
                    proc.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
    raise ConfigurationError('monitor port allocation failed')


def setup(args):
    if not 0 <= args.port <= 65535:
        raise ConfigurationError('setup port must be between 0 and 65535')
    if args.tailscale_port is not None and (args.no_tailscale or not 1 <= args.tailscale_port <= 65535):
        raise ConfigurationError('tailscale-port requires Tailscale and a port between 1 and 65535')
    store = ConfigurationStore((args.config or default_config_path()).expanduser().absolute())
    state_path = store.root / 'setup.json'
    with store.lock():
        record = read_json(state_path, 8192) if state_path.exists() or state_path.is_symlink() else None
        validate_record(record)
        if args.stop:
            if any((args.pack, args.workflow, args.project, args.project_id, args.userdata, args.database, args.no_start, args.no_tailscale, args.tailscale_port)):
                raise ConfigurationError('setup --stop cannot be combined with setup edits')
            stopped = stop_owned(record, store.path)
            if stopped:
                state_path.unlink()
            from tailscale_setup import remove_owned, TailscaleError
            try:
                remote = remove_owned(store)
            except TailscaleError as exc:
                remote = str(exc)
            return {'status': 'stopped' if stopped else 'not-owned-or-not-running', 'stopped': stopped, 'tailscale': remote}
        old = store.load(allow_missing=True)
        effective = copy.deepcopy(old.effective)
        source = effective['sources'][effective['selectedSource']]
        if args.userdata:
            source['userdata'] = str(args.userdata.expanduser().resolve())
            source['database'] = str((args.database or args.userdata / 'statev2.sqlite').expanduser().resolve())
        elif args.database:
            source['database'] = str(args.database.expanduser().resolve())
        if args.workflow is not None:
            if args.project_id is not None:
                if not valid_raw_id(args.project_id):
                    raise ConfigurationError('invalid project ID')
                target = next((p for p in effective['projects'] if p['sourceId'] == effective['selectedSource'] and p['projectId'] == args.project_id), None)
                if target is None:
                    target = {'sourceId': effective['selectedSource'], 'projectId': args.project_id, 'bindings': {}}
                    effective['projects'].append(target)
                target['bindings']['rootDefault'] = args.workflow
            else:
                source['bindings']['rootDefault'] = args.workflow
        elif args.project_id is not None:
            raise ConfigurationError('project-id requires an explicit workflow')
        settings = {key: effective[key] for key in ('selectedSource', 'sources', 'projects')}
        drafts = [read_json(path, 1024 * 1024) for path in args.pack]
        effective, snapshots, registry, warnings = prepare(old, drafts, settings=settings)
        catalog = validate_effective(effective, snapshots)
        instructions = store.artifact('instructions', digest(reporting_instructions(catalog)))
        project_id = args.project_id
        if project_id is None and args.project is not None and not args.no_start:
            from monitor import DEFAULT_USERDATA
            userdata = Path(source.get('userdata', DEFAULT_USERDATA))
            database = Path(source.get('database', userdata / 'statev2.sqlite'))
            project_id = registered_project(database, args.project)
        resolver = EvidenceResolver(catalog,
                    source_bindings={key: value['bindings'] for key, value in effective['sources'].items()},
                    project_bindings={(value['sourceId'], value['projectId']): value['bindings'] for value in effective['projects']})
        refs = {kind: resolver.resolve(effective['selectedSource'], project_id, kind, 'absent', [])['workflow']['resolvedRef']
                for kind in ('root', 'subagent')}
        edits = project_edits(args.project, instructions, refs['root'], refs['subagent'])
        from connectors import edits as connector_edits
        native_edits = connector_edits(args.project, store.path, instructions, refs['root'])
        edits.extend(native_edits)
        if not args.no_start:
            check = subprocess.run([sys.executable, '-B', '-c', 'from monitor import restrict_filesystem_writes; restrict_filesystem_writes()'],
                                   cwd=APP, capture_output=True, timeout=10)
            if check.returncode:
                raise ConfigurationError('live setup requires Linux Landlock ABI 3 or newer; use the offline export command here')
        publication = store.publish(old, effective, snapshots, registry)
        from reports import initialize
        initialize(store.root / 'live.sqlite')
        changed_files = install_reporting(store, edits)
        loaded = store.load()
        report = {'status': 'configured', 'mode': 'lightweight', 'configurationChanged': publication['changed'],
                  'instructions': publication['instructions'], 'projectFilesChanged': changed_files, 'workflow': refs['root'],
                  'projectId': project_id,
                  'projectBackups': [{'file': str(path), 'backup': str(store.artifact('project-backups', digest(original)))}
                                     for path, original, raw in edits if original is not None and original != raw],
                  'warnings': warnings, 'standaloneConnectors': {'status': 'installed' if args.project else 'not-installed',
                      'providers': ['claude', 'codex', 'antigravity', 'pi'] if args.project else [],
                      'observed': False, 'activation': 'Start a new trusted project session; Pi also supports /reload. Native hook trust/enablement remains under your agent settings.'},
                  'autostart': False}
        if args.no_start:
            return report
        from tailscale_setup import detect, publish, remove_owned, TailscaleError
        origin = None
        remote = {'status': 'disabled' if args.no_tailscale else 'unavailable'}
        try:
            if args.no_tailscale:
                remote['cleanup'] = remove_owned(store)
            else:
                origin, remote = detect(store, args.tailscale_port or args.port or 8876,
                                        explicit=args.tailscale_port is not None)
        except TailscaleError as exc:
            remote['error'] = str(exc)
        if origin is None and not args.no_tailscale:
            report['warnings'].append('Tailscale HTTPS is unavailable; local setup remains ready. ' + remote.get('error', remote['status']))
        from monitor import DEFAULT_USERDATA
        source_id, database, userdata = source_paths(loaded, default_userdata=DEFAULT_USERDATA)
        fingerprint_data = [loaded.generation, str(APP), str(database), str(userdata), origin]
        files = [*APP.glob('*.py'), *APP.glob('adapters/*.py'), *APP.glob('web/*'), *APP.glob('integrations/*')]
        fingerprint_data.extend(digest(read_bytes(path, 6 * 1024 * 1024)) for path in sorted(files) if path.is_file())
        fingerprint = digest(json.dumps(fingerprint_data).encode())
        revision = catalog_document(loaded.catalog)['revision']
        state = None
        process = 'started'
        if owned_process(record, store.path):
            if record.get('fingerprint') == fingerprint:
                try:
                    state = verify_page(record['url'], revision)
                    process = 'reused'
                except (OSError, ValueError):
                    state = None
            if state is None:
                stop_owned(record, store.path)
                state_path.unlink(missing_ok=True)
                process = 'restarted'
        if state is None:
            record, state = start_monitor(store, args.port, fingerprint, revision, origin)
        if origin:
            try:
                publish(store, origin, record['url'])
                verify_page(origin + '/', revision, origin)
                remote = {'status': 'ready', 'url': origin + '/'}
            except (TailscaleError, OSError, ValueError, ConfigurationError) as exc:
                remote = {'status': 'unavailable', 'error': str(exc)}
                report['warnings'].append('Tailscale HTTPS could not be verified; use the loopback URL. ' + str(exc))
        report['tailscale'] = remote
        report['localUrl'] = record['url']
        agents = state.get('agents', [])
        connection = state.get('connection', {}).get('status', 'unavailable')
        marked = sum(agent['workflow']['resolution'] == 'explicit-marker' for agent in agents)
        t3_agents = [agent for agent in agents if agent.get('observation', {}).get('kind') != 'local-report']
        native_marked = sum(agent['workflow']['resolution'] == 'explicit-marker' for agent in t3_agents)
        report['standaloneConnectors']['observed'] = any(agent.get('observation', {}).get('kind') == 'local-report' for agent in agents)
        report.update(status='ready' if connection == 'connected' else 'reference-ready', url=remote.get('url', record['url']),
                      process=process, pid=record['pid'], connection=connection, source=source_id,
                      structuredPlan='observed' if any(agent['planAvailability'] == 'inspected' for agent in t3_agents) else 'unknown',
                      markers='observed' if native_marked else 'unknown', resolvedMarkerCount=native_marked,
                      explicitStepReports='observed' if any(agent.get('observation', {}).get('kind') == 'local-report' and agent['reportedProgress'] for agent in agents) else 'unknown',
                      reportedWorkflowCount=marked,
                      log=str(store.root / 'setup.log'), stopCommand=[sys.executable, '-B', str(APP / 'cli.py'), '--config', str(store.path), 'setup', '--stop'])
        if connection != 'connected':
            report['warnings'].append('Live T3 data is unavailable; the reference page is ready and the monitor will retry. Step tracking is not verified.')
        elif not marked:
            report['warnings'].append('Live activity is available, but no current explicit workflow step reports were observed. Step tracking is not verified.')
        return report
