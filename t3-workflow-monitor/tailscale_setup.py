"""Scoped tailnet HTTPS publishing for the setup CLI, never for the monitor."""
from __future__ import annotations

import argparse
import copy
import http.client
import json
import shutil
import socket
import subprocess
from urllib.parse import urlsplit

from configuration import ConfigurationError, read_json
from monitor import tailscale_origin

SOCKET_PATH = '/var/run/tailscale/tailscaled.sock'


class TailscaleError(Exception):
    pass


def local_request(method, config=None, etag=None):
    """Use the daemon's checked-snapshot protocol; CLI mutations read a new snapshot.

    Contract: tailscale/client/local/serve.go GetServeConfig/SetServeConfig.
    Unsupported sockets, permissions or ETags leave local setup available.
    """
    connection = http.client.HTTPConnection('local-tailscaled.sock', timeout=8)
    try:
        connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.sock.settimeout(8)
        connection.sock.connect(SOCKET_PATH)
        headers = {'Content-Type': 'application/json'}
        if etag is not None:
            headers['If-Match'] = etag
        body = json.dumps(config).encode() if config is not None else None
        connection.request(method, '/localapi/v0/serve-config', body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read(2 * 1024 * 1024 + 1)
        if response.status == 412:
            raise TailscaleError('Tailscale configuration changed concurrently; rerun setup; existing services were preserved')
        if response.status != 200 or len(raw) > 2 * 1024 * 1024:
            raise TailscaleError('Tailscale local Serve API failed; check socket permissions and HTTPS enablement')
        if method == 'GET':
            tag = response.getheader('ETag')
            if not tag or len(tag) > 256 or '\r' in tag or '\n' in tag:
                raise TailscaleError('Tailscale lacks conditional Serve updates; existing services were preserved')
            value = json.loads(raw)
            value = {} if value is None else value
            validate_config(value)
            return value, tag
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise TailscaleError('Tailscale local Serve API unavailable or invalid; local monitor remains available') from exc
    finally:
        connection.close()


def snapshot():
    return local_request('GET')


def update(config, etag):
    local_request('POST', config, etag)


def command(*args):
    try:
        result = subprocess.run(['tailscale', *args], stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TailscaleError('Tailscale command unavailable or timed out') from exc
    if result.returncode:
        # Native output can contain account details and interactive auth links.
        raise TailscaleError('Tailscale command failed; check local Serve permissions and HTTPS enablement')
    return result.stdout


def document(*args):
    try:
        value = json.loads(command(*args))
    except ValueError as exc:
        raise TailscaleError('Tailscale returned invalid JSON') from exc
    if not isinstance(value, dict):
        raise TailscaleError('Tailscale returned an invalid status')
    if args[:2] == ('serve', 'status'):
        validate_config(value)
    return value


def validate_config(value, depth=0):
    if not isinstance(value, dict) or depth > 8:
        raise TailscaleError('Tailscale returned an invalid Serve configuration')
    for field in ('TCP', 'Web', 'AllowFunnel', 'Foreground'):
        mapping = value.get(field)
        if mapping is not None and not isinstance(mapping, dict):
            raise TailscaleError('Tailscale returned an invalid Serve configuration')
    for child in (value.get('Foreground') or {}).values():
        validate_config(child, depth + 1)


def load_record(store):
    path = store.root / 'tailscale.json'
    if not path.exists() and not path.is_symlink():
        return None
    record = read_json(path, 8192)
    try:
        if (not isinstance(record, dict) or set(record) - {'previousTarget'} != {'origin', 'target'}
                or tailscale_origin(record['origin']) != record['origin']):
            raise ValueError()
        for value in [record['target'], *([record['previousTarget']] if 'previousTarget' in record else [])]:
            if not isinstance(value, str):
                raise ValueError()
            target = urlsplit(value)
            if (target.scheme != 'http' or target.hostname != '127.0.0.1' or not target.port
                    or value != f'http://127.0.0.1:{target.port}'):
                raise ValueError()
    except (TypeError, ValueError, argparse.ArgumentTypeError) as exc:
        raise ConfigurationError('invalid setup Tailscale ownership record; preserve it for diagnosis') from exc
    return record


def authority(origin):
    parsed = urlsplit(origin)
    return f'{parsed.hostname}:{parsed.port or 443}'


def occupied(config, port):
    """Foreground Serve sessions reserve ports too; never replace their listener."""
    if (str(port) in (config.get('TCP') or {})
            or any(key.rsplit(':', 1)[-1] == str(port) for key in (config.get('Web') or {}))
            or any(key.rsplit(':', 1)[-1] == str(port) for key in (config.get('AllowFunnel') or {}))):
        return True
    return any(occupied(child, port) for child in (config.get('Foreground') or {}).values())


def matches(config, record):
    key = authority(record['origin'])
    port = urlsplit(record['origin']).port or 443
    targets = {record['target'], record.get('previousTarget', record['target'])}
    return ((config.get('TCP') or {}).get(str(port)) == {'HTTPS': True}
            and any((config.get('Web') or {}).get(key) == {'Handlers': {'/': {'Proxy': target}}} for target in targets)
            and not (config.get('AllowFunnel') or {}).get(key)
            and not any(other != key and other.rsplit(':', 1)[-1] == str(port)
                        for field in ('Web', 'AllowFunnel') for other in (config.get(field) or {}))
            and not any(occupied(child, port) for child in (config.get('Foreground') or {}).values()))


def remove_owned(store):
    record = load_record(store)
    if record is None:
        return 'not-configured'
    config, etag = snapshot()
    port = urlsplit(record['origin']).port or 443
    if matches(config, record):
        changed = copy.deepcopy(config)
        del changed['TCP'][str(port)]
        del changed['Web'][authority(record['origin'])]
        if changed.get('AllowFunnel') is not None:
            changed['AllowFunnel'].pop(authority(record['origin']), None)
        update(changed, etag)
        config, _ = snapshot()
        if occupied(config, port):
            raise TailscaleError('Tailscale route removal could not be verified')
    elif occupied(config, port):
        return 'changed-externally'
    (store.root / 'tailscale.json').unlink()
    return 'removed'


def detect(store, preferred, explicit=False):
    if not shutil.which('tailscale'):
        return None, {'status': 'not-installed'}
    status = document('status', '--json')
    if status.get('BackendState') != 'Running':
        return None, {'status': 'not-running'}
    try:
        host = status.get('Self', {}).get('DNSName', '').rstrip('.')
        tailscale_origin('https://' + host)
    except (AttributeError, argparse.ArgumentTypeError) as exc:
        raise TailscaleError('Tailscale has no usable HTTPS DNS name') from exc
    config = document('serve', 'status', '--json')
    previous = load_record(store)
    if previous and urlsplit(previous['origin']).hostname == host and matches(config, previous):
        port = urlsplit(previous['origin']).port or 443
        if not explicit or preferred == port:
            return previous['origin'], {'status': 'detected'}
    for port in range(preferred, min(preferred + (1 if explicit else 32), 65536)):
        if not occupied(config, port):
            return tailscale_origin(f'https://{host}:{port}'), {'status': 'detected'}
    raise TailscaleError('Tailscale HTTPS port is occupied; existing services were preserved')


def publish(store, origin, local_url):
    target = local_url.rstrip('/')
    record = {'origin': origin, 'target': target}
    previous = load_record(store)
    config, etag = snapshot()
    port = urlsplit(origin).port or 443
    if previous and previous['origin'] == origin and matches(config, record):
        store._atomic(store.root / 'tailscale.json', json.dumps(record, sort_keys=True).encode())
        return
    if occupied(config, port) and not (previous and previous['origin'] == origin and matches(config, previous)):
        raise TailscaleError('Tailscale HTTPS port changed during setup; existing service was preserved')
    if previous and previous['origin'] != origin:
        removed = remove_owned(store)
        if removed == 'changed-externally':
            raise TailscaleError('Previous Tailscale route changed externally; it was preserved')
        config, etag = snapshot()
        if occupied(config, port):
            raise TailscaleError('Tailscale HTTPS port changed during setup; existing service was preserved')
    # Either side of an interrupted backend update must remain identifiable as ours.
    intent = dict(record)
    if previous and previous['origin'] == origin and matches(config, previous):
        intent['previousTarget'] = config['Web'][authority(origin)]['Handlers']['/']['Proxy']
    store._atomic(store.root / 'tailscale.json', json.dumps(intent, sort_keys=True).encode())
    changed = copy.deepcopy(config)
    if changed.get('TCP') is None:
        changed['TCP'] = {}
    if changed.get('Web') is None:
        changed['Web'] = {}
    changed['TCP'][str(port)] = {'HTTPS': True}
    changed['Web'][authority(origin)] = {'Handlers': {'/': {'Proxy': target}}}
    update(changed, etag)
    actual, _ = snapshot()
    if not matches(actual, record):
        raise TailscaleError('Tailscale HTTPS route verification failed')
    store._atomic(store.root / 'tailscale.json', json.dumps(record, sort_keys=True).encode())
