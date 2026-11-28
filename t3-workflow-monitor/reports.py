"""Local observation writer and read-only adapter. Never reads provider transcripts."""
from __future__ import annotations

from datetime import datetime, timezone
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import time
import uuid

from evidence import EvidenceResolver, NEW_MARKER, result, valid_raw_id
from states import PLAN_STATUSES, RUN_IMPACTS

PROVIDERS = {'claude': 'Claude Code', 'codex': 'Codex', 'antigravity': 'Antigravity', 'pi': 'Pi'}
MAX_INPUT = 1024 * 1024
MAX_SESSIONS = 400
STALE_SECONDS = 15 * 60
FIELDS = {'provider', 'session', 'project', 'workflow', 'run', 'turn', 'state', 'steps', 'created', 'updated', 'ended', 'event'}


def stamp(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace('+00:00', 'Z')


def validate(record):
    if (not isinstance(record, dict) or set(record) != FIELDS
            or not isinstance(record['provider'], str) or record['provider'] not in PROVIDERS or not valid_raw_id(record['session'])
            or not isinstance(record['project'], str) or not Path(record['project']).is_absolute()
            or len(record['project']) > 4096 or not valid_raw_id(record['run'])
            or (record['workflow'] is not None and (not isinstance(record['workflow'], str) or not NEW_MARKER.fullmatch('[workflow:' + record['workflow'] + '/node]')))
            or (record['turn'] is not None and not valid_raw_id(record['turn']))
            or not isinstance(record['state'], str) or record['state'] not in PLAN_STATUSES.values() or type(record['ended']) is not bool
            or not isinstance(record['event'], str) or record['event'] not in {'start', 'stop', 'waiting', 'error', 'close', 'report'}
            or any(type(record[k]) not in (float, int) or not 0 < record[k] < 10**11 for k in ('created', 'updated'))
            or not isinstance(record['steps'], dict) or len(record['steps']) > 256):
        raise ValueError('invalid local observation record')
    for marker, status in record['steps'].items():
        if not isinstance(marker, str) or not NEW_MARKER.fullmatch(marker) or status not in PLAN_STATUSES.values():
            raise ValueError('invalid local workflow step')


def initialize(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError('local observation store must not be a symlink')
    import os
    import stat
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('local observation store must be a regular file')
    finally:
        os.close(fd)
    with closing(sqlite3.connect(path, timeout=1)) as conn, conn:
        version = conn.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1) or (version == 0 and conn.execute("SELECT name FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()):
            raise ValueError('unsupported local observation store version')
        conn.executescript('''
          CREATE TABLE IF NOT EXISTS local_sessions (
            provider TEXT NOT NULL CHECK(provider IN ('claude','codex','antigravity','pi')),
            session TEXT NOT NULL, updated REAL NOT NULL, record TEXT NOT NULL,
            PRIMARY KEY(provider,session), CHECK(length(record)<=65536));
          CREATE INDEX IF NOT EXISTS local_sessions_updated ON local_sessions(updated DESC);
          PRAGMA user_version=1;
        ''')


def write(path, provider, session, project, event, *, run=None, turn=None, state=None, updates=None, now=None, continuation=False, workflow=None):
    """Serialize observations; explicit reports require the exact current run token."""
    if provider not in PROVIDERS or not valid_raw_id(session) or event not in {'start', 'stop', 'waiting', 'error', 'close', 'report'}:
        raise ValueError('invalid provider, session or event')
    project = str(Path(project).resolve(strict=True))
    if len(project) > 4096 or (turn is not None and not valid_raw_id(turn)):
        raise ValueError('invalid project or native turn ID')
    now = time.time() if now is None else now
    # Setup owns creation. Hooks cannot accidentally write a second, unobserved store.
    uri = Path(path).resolve().as_uri() + '?mode=rw'
    started = False
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as conn, conn:
        if conn.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('unsupported local observation store version')
        conn.execute('BEGIN IMMEDIATE')
        row = conn.execute('SELECT record FROM local_sessions WHERE provider=? AND session=?', (provider, session)).fetchone()
        record = json.loads(row[0]) if row else None
        if record:
            validate(record)
            if record['project'] != project:
                raise ValueError('session belongs to another project')
        if event == 'report':
            response_stopped = record and record['provider'] in ('claude', 'codex') and record['event'] == 'stop' and record['state'] == 'finished'
            if not record or run != record['run'] or (record['ended'] and not response_stopped):
                raise ValueError('report requires a current, active run token')
            if not updates or len(updates) > 256:
                raise ValueError('report needs 1..256 explicit steps')
            workflows = {marker.rsplit('/', 1)[0] for marker in (*record['steps'], *updates)}
            if len(workflows) != 1:
                raise ValueError('one workflow target is allowed per execution')
            record['steps'].update(updates)
            if response_stopped:
                # Another native Stop hook may request continuation. Its exact
                # execution token remains current until a new prompt or close.
                record['state'], record['ended'] = 'ongoing', False
        elif event == 'start':
            if record and turn is not None and turn == record['turn'] and record['ended']:
                return record, False
            if not record or (turn is not None and turn != record['turn']) or record['ended'] or (turn is None and not continuation):
                started = True
                record = dict(provider=provider, session=session, project=project, workflow=workflow, run=str(uuid.uuid4()),
                              turn=turn, state='ongoing', steps={}, created=record['created'] if record else now,
                              updated=now, ended=False, event=event)
            record['state'] = 'ongoing'
        else:
            if not record:
                if event == 'close':
                    return None, False
                raise ValueError('lifecycle event has no observed run start')
            if turn is not None and record['turn'] is not None and turn != record['turn']:
                raise ValueError('late lifecycle event belongs to another run')
            if run is not None and run != record['run']:
                raise ValueError('late lifecycle event belongs to another run')
            if event == 'stop' and record['ended'] and record['event'] in ('close', 'error'):
                return record, False
            if event == 'stop':
                record['state'], record['ended'] = state or 'finished', True
            elif event == 'close':
                if not record['ended']:
                    record['state'] = 'interrupted'
                record['ended'] = True
            else:
                record['state'] = 'failed' if event == 'error' else 'waiting'
                record['ended'] = event == 'error'
        record['updated'], record['event'] = now, event
        validate(record)
        raw = json.dumps(record, ensure_ascii=False, separators=(',', ':'))
        if len(raw.encode()) > 65536:
            raise ValueError('local observation record exceeds byte limit')
        conn.execute('INSERT INTO local_sessions VALUES (?,?,?,?) ON CONFLICT(provider,session) DO UPDATE SET updated=excluded.updated,record=excluded.record',
                     (provider, session, now, raw))
        conn.execute('DELETE FROM local_sessions WHERE rowid IN (SELECT rowid FROM local_sessions ORDER BY updated DESC,provider,session LIMIT -1 OFFSET ?)', (MAX_SESSIONS,))
    return record, started


def report_steps(catalog, workflow, steps):
    resolver = EvidenceResolver(catalog)
    pinned = resolver.pin(workflow)
    if pinned is None or not isinstance(steps, dict) or not 1 <= len(steps) <= 256:
        raise ValueError('report needs a configured workflow and 1..256 step states')
    if any(node not in resolver.targets[pinned] or status not in PLAN_STATUSES.values() for node, status in steps.items()):
        raise ValueError('unknown workflow node or noncanonical state')
    return {f'[workflow:{pinned}/{node}]': status for node, status in steps.items()}


def context(command, record):
    import shlex
    base = shlex.join(command + ['report', '--provider', record['provider'], '--session', record['session'],
                                '--run', record['run'], '--project', record['project']])
    workflow = record['workflow'] or 'PACK/WORKFLOW'
    return ('Workflow monitoring session is active. Workflow assignment and node catalog reference: '
            + str(Path(record['project']) / '.t3-agent-workflow/reporting.md') + '. Read this reference. '
            'For this execution, report actual workflow transitions using '
            + base + ' --workflow ' + shlex.quote(workflow) + " --steps '{\"NODE\":\"ongoing\"}'. "
            'Use the assigned workflow and its real node IDs. Canonical states: pending, queued, ongoing, waiting, blocked, finished, failed, interrupted, cancelled, skipped, unknown. '
            'This command accepts only this execution token. A finished turn does not complete unreported steps.')


def hook(path, provider, event, payload, project, command, workflow=None):
    """Provider payloads are reduced to IDs/statuses; prompts and transcripts are ignored."""
    if not isinstance(payload, dict):
        raise ValueError('hook input must be an object')
    session = payload.get('conversationId') if provider == 'antigravity' else payload.get('session_id')
    # Native subagent payloads have separate IDs but insufficient correlation here.
    # T3 already owns subagent lineage; never merge them into a root observation.
    if payload.get('agent_id'):
        return {}
    turn = payload.get('prompt_id') if provider == 'claude' else payload.get('turn_id')
    if provider == 'pi' and payload.get('aborted') is True:
        event = 'close'
    state = None
    if provider == 'antigravity' and event == 'stop':
        reason = payload.get('terminationReason')
        if reason == 'error' or payload.get('error'):
            state = 'failed'
        elif reason == 'model_stop':
            state = 'finished' if payload.get('fullyIdle') is True else 'waiting'
        else:
            state = 'interrupted'
        if state == 'waiting':
            event = 'waiting'
    record, started = write(path, provider, session, project, event, turn=turn, state=state, continuation=provider == 'antigravity', workflow=workflow)
    if provider == 'antigravity' and payload.get('terminationReason') is not None:
        return {'decision': 'allow'}
    if record is None or event != 'start' or not started:
        return {}
    text = context(command, record)
    if provider == 'antigravity':
        return {'injectSteps': [{'systemMessage': {'systemMessage': text}}]}
    if provider == 'pi':
        return {'context': text, 'run': record['run']}
    return {'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': text}}


def read(path, catalog, *, now=None):
    """Bounded read-only snapshot; a silent active session becomes unknown, never failed."""
    now = time.time() if now is None else now
    agents = []
    resolver = EvidenceResolver(catalog)
    uri = Path(path).resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as conn:
        conn.execute('PRAGMA query_only=ON')
        if conn.execute('PRAGMA user_version').fetchone()[0] != 1:
            raise ValueError('unsupported local observation store version')
        deadline = time.monotonic() + 1.5
        conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
        rows = conn.execute('SELECT record FROM local_sessions ORDER BY updated DESC,provider,session LIMIT ?', (MAX_SESSIONS,)).fetchall()
    for (raw,) in rows:
        if len(raw.encode()) > 65536:
            raise ValueError('oversized local observation record')
        r = json.loads(raw)
        validate(r)
        stale = not r['ended'] and now - r['updated'] > STALE_SECONDS
        state = 'unknown' if stale else r['state']
        source = 'local-' + r['provider']
        steps = [{'rawText': marker, 'text': marker, 'status': status} for marker, status in r['steps'].items()]
        evidence = resolver.resolve(source, None, 'root', 'inspected' if steps else 'absent', steps)
        if not steps:
            pinned = resolver.pin(r['workflow']) if r['workflow'] else None
            evidence = result('reference-binding', resolved=pinned) if pinned else result('unresolved-marker', requested=r['workflow']) if r['workflow'] else result('none')
        agents.append(dict(id=f"{source}:thread:{r['session']}", parentId=None, lineageKind='root', runtimeRole=None,
                           projectId=None, runId=r['run'], title=PROVIDERS[r['provider']] + ' session',
                           project=Path(r['project']).name, provider=r['provider'], providerLabel=PROVIDERS[r['provider']],
                           model='Unknown', status='ongoing' if state in ('pending', 'queued', 'ongoing', 'waiting') else 'blocked' if state == 'blocked' else 'failed' if state == 'failed' else 'finished' if r['ended'] else 'unknown',
                           executionState=state, runtimeStatus=state, activity='Lifecycle observation · ' + r['event'],
                           reason=None, createdAt=stamp(r['created']), updatedAt=stamp(r['updated']),
                           planAvailability='inspected' if steps else 'absent', runImpact=state if state in RUN_IMPACTS else None,
                           taskPlan=[{'text': s['text'], 'status': s['status']} for s in steps[:25]], previewTruncated=len(steps) > 25,
                           observation={'kind': 'local-report', 'stale': stale, 'event': r['event']}, **evidence))
    return agents


class CombinedSampler:
    """Observe T3 plus the local store, preserving independent source health."""
    def __init__(self, t3_sampler, path):
        self.t3 = t3_sampler
        self.path = path
        self.catalog = t3_sampler.catalog
        self._last_error = None

    @property
    def connection_status(self):
        return self.state()['connection']['status']

    def state(self):
        result = self.t3.state()
        result['sources'] = [{'id': self.t3.source_id, 'kind': 't3', **result['connection']}]
        try:
            local = read(self.path, self.t3.catalog)
            # Project hooks also fire inside T3. Its strong native identities
            # keep one card whose lineage and settlement remain owned by T3.
            native_sessions = self.t3.native_sessions
            self._last_error = None
            result['sources'].append({'id': 'local-reports', 'kind': 'local-report', 'status': 'connected'})
            for agent in local:
                if agent['id'].split(':', 1)[0] == self.t3.source_id:
                    agent['id'] = 'report-' + agent['id']
            result['agents'] = [dict(agent, observation={'kind': 't3', 'stale': result['connection']['status'] != 'connected', 'event': 'snapshot'})
                                for agent in result['agents']]
            by_id = {agent['id']: agent for agent in result['agents']}
            all_agents, used = [], set()
            for agent in local:
                native = native_sessions.get((agent['provider'], agent['id'].split(':thread:', 1)[1]))
                canonical = by_id.get(native, agent)
                if canonical['id'] not in used:
                    all_agents.append(canonical)
                    used.add(canonical['id'])
            all_agents.extend(agent for agent in result['agents'] if agent['id'] not in used)
            result['source']['truncated'] |= len(all_agents) > MAX_SESSIONS or len(local) == MAX_SESSIONS
            result['agents'] = all_agents[:MAX_SESSIONS]
            result['source']['revision'] = hashlib.sha256(json.dumps(result['agents'], sort_keys=True).encode()).hexdigest()
            if result['connection']['status'] != 'connected' and local:
                result['connection'] = dict(status='connected', sampledAt=stamp(time.time()), lastSuccessAt=stamp(time.time()), refreshMs=2000, error=None)
        except (OSError, ValueError, sqlite3.Error) as exc:
            error = 'Local observation store invalid' if isinstance(exc, ValueError) else 'Local observation store unavailable'
            if error != self._last_error:
                print(f't3-workflow-monitor: local-reports snapshot failed: {error} ({type(exc).__name__})', file=sys.stderr)
                self._last_error = error
            result['sources'].append({'id': 'local-reports', 'kind': 'local-report', 'status': 'unavailable', 'error': error})
        return result
