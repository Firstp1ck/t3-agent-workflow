"""Prepare preserving, project-local native lifecycle integrations for setup."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shlex
import sys

from configuration import APP, ConfigurationError, decode_json, read_bytes

NAME = 't3-agent-workflow'
MAX_CONFIG = 1024 * 1024


def safe_original(project, relative):
    path = project / relative
    for parent in (path, *path.parents):
        if parent == project:
            break
        if parent.is_symlink():
            raise ConfigurationError('connector paths must not contain symlinks')
    if path.exists() and not path.is_file():
        raise ConfigurationError('connector path must be a regular file')
    return path, read_bytes(path, MAX_CONFIG) if path.exists() else None


def edits(project, config, instructions, workflow):
    if project is None:
        return []
    project = project.resolve(strict=True)
    base = [sys.executable, '-B', str(APP / 'cli.py'), '--config', str(config)]
    prepared = []

    def command(provider, event):
        return shlex.join(base + ['_hook', '--provider', provider, '--event', event, '--project', str(project)] + (['--workflow', workflow] if workflow else []))

    def owns_command(value, provider, event):
        if not isinstance(value, str):
            return False
        try:
            parts = shlex.split(value)
        except ValueError:
            return False
        if len(parts) < 12 or parts[:3] != base[:3] or parts[3] != '--config' or parts[5] != '_hook' or len(parts[6:]) % 2:
            return False
        options = dict(zip(parts[6::2], parts[7::2]))
        return (set(options) <= {'--provider', '--event', '--project', '--workflow'}
                and options.get('--provider') == provider and options.get('--event') == event
                and options.get('--project') == str(project))

    for provider, relative, events in (
        ('claude', '.claude/settings.local.json', {'UserPromptSubmit': 'start', 'Stop': 'stop', 'StopFailure': 'error', 'SessionEnd': 'close'}),
        ('codex', '.codex/hooks.json', {'UserPromptSubmit': 'start', 'Stop': 'stop', 'Interrupt': 'close', 'SessionEnd': 'close'}),
    ):
        path, original = safe_original(project, relative)
        try:
            value = decode_json(original) if original else {}
        except (ValueError, UnicodeError) as exc:
            raise ConfigurationError('native connector settings must be valid JSON') from exc
        if not isinstance(value, dict) or not isinstance(value.get('hooks', {}), dict):
            raise ConfigurationError('native connector settings/hooks must be objects')
        hooks = value.setdefault('hooks', {})
        for native, event in events.items():
            groups = hooks.setdefault(native, [])
            if not isinstance(groups, list):
                raise ConfigurationError('native connector event must be a list')
            # Our exact per-project command identifies ownership. Unrelated hooks
            # remain byte-for-byte equivalent as JSON values, in their original order.
            managed = command(provider, event)
            replacement = {'hooks': [{'type': 'command', 'command': managed, 'timeout': 5}]}
            found = False
            for i, group in enumerate(groups):
                handlers = group.get('hooks') if isinstance(group, dict) else None
                if isinstance(handlers, list) and len(handlers) == 1 and isinstance(handlers[0], dict) and handlers[0].get('type') == 'command' and owns_command(handlers[0].get('command'), provider, event):
                    if found:
                        raise ConfigurationError('duplicate managed native hooks; preserve and repair settings before setup')
                    handlers[0]['command'] = managed
                    found = True
            if not found:
                groups.append(replacement)
        prepared.append((path, original, (json.dumps(value, indent=2, ensure_ascii=False) + '\n').encode()))

    path, original = safe_original(project, '.agents/hooks.json')
    try:
        value = decode_json(original) if original else {}
    except (ValueError, UnicodeError) as exc:
        raise ConfigurationError('Antigravity hooks must be valid JSON') from exc
    if not isinstance(value, dict):
        raise ConfigurationError('Antigravity hooks must be an object')
    managed = {native: [{'type': 'command', 'command': command('antigravity', event), 'timeout': 5}]
               for native, event in {'PreInvocation': 'start', 'Stop': 'stop'}.items()}
    if NAME in value and value[NAME] != managed:
        previous = value[NAME]
        if (not isinstance(previous, dict) or set(previous) - {'enabled'} != set(managed)
                or ('enabled' in previous and type(previous['enabled']) is not bool) or not all(
                isinstance(previous[native], list) and len(previous[native]) == 1
                and isinstance(previous[native][0], dict) and owns_command(previous[native][0].get('command'), 'antigravity', event)
                for native, event in {'PreInvocation': 'start', 'Stop': 'stop'}.items())):
            raise ConfigurationError('Antigravity managed hook name is already occupied; preserve it before setup')
        for native in managed:
            previous[native][0]['command'] = managed[native][0]['command']
    else:
        value[NAME] = managed
    prepared.append((path, original, (json.dumps(value, indent=2, ensure_ascii=False) + '\n').encode()))

    path, original = safe_original(project, '.pi/extensions/t3-agent-workflow.js')
    template = (APP / 'integrations/pi.js').read_text()
    variables = {'COMMAND': base, 'PROJECT': str(project), 'WORKFLOW': workflow}
    generated = re.sub(r'__(COMMAND|PROJECT|WORKFLOW)__', lambda match: json.dumps(variables[match[1]]), template)
    if original and not original.startswith(b'// Managed by t3-agent-workflow.'):
        raise ConfigurationError('Pi connector file is already occupied')
    prepared.append((path, original, generated.encode()))
    path, original = safe_original(project, '.t3-agent-workflow/reporting.md')
    text = ('<!-- Managed by t3-agent-workflow. -->\n'
            f'Workflow: {workflow or "select explicitly"}\nReporting instructions: {instructions}\n\n'
            'Inside T3 use its structured plan with workflow markers. Standalone sessions use the exact report command injected by the native connector. '
            'For standalone reporting, use the linked instructions as the node catalog; their structured-plan-tool guidance applies inside T3. '
            'Report only actual transitions, batching related node updates in one command. '
            'Never use another session or run token. A successful turn does not finish unreported steps.\n')
    if original and not original.startswith(b'<!-- Managed by t3-agent-workflow. -->'):
        raise ConfigurationError('local reporting reference is already occupied')
    prepared.append((path, original, text.encode()))
    return prepared
