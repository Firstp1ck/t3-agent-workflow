#!/usr/bin/env python3
"""Isolated native-payload → CLI → SQLite → HTTP → browser live checks."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import verify_ui as ui
import cli
from configuration import ConfigurationStore
import reports
import setup


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    checks = []
    def check(name, value):
        checks.append(bool(value))
        print(('PASS ' if value else 'FAIL ') + name, flush=True)
    with tempfile.TemporaryDirectory(prefix='workflow-reports-ui-') as folder:
        folder = Path(folder)
        project = folder / 'Example project'
        project.mkdir()
        config = folder / 'private/config.json'
        setup.setup(cli.parser().parse_args(['--config', str(config), 'setup', '--no-start', '--project', str(project),
                                             '--database', str(folder / 'no-t3.sqlite')]))
        command = [sys.executable, '-B', str(ui.APP / 'cli.py'), '--config', str(config)]
        def invoke(*args, payload=None):
            result = subprocess.run(command + list(map(str, args)), input=json.dumps(payload) if payload else None,
                                    text=True, capture_output=True, timeout=8)
            assert result.returncode == 0, result.stderr
            return json.loads(result.stdout)
        for provider in ('claude', 'antigravity', 'pi', 'codex'):
            payload = {'conversationId' if provider == 'antigravity' else 'session_id': 'example-' + provider}
            invoke('_hook', '--provider', provider, '--event', 'start', '--project', project,
                   '--workflow', 'firstpick/main', payload=payload)
            if provider == 'claude':
                invoke('_hook', '--provider', provider, '--event', 'error', '--project', project, payload=payload)
            if provider == 'pi':
                invoke('_hook', '--provider', provider, '--event', 'close', '--project', project, payload=payload)
        store = ConfigurationStore(config)
        catalog = store.load().catalog
        path = store.root / 'live.sqlite'
        record = next(a for a in reports.read(path, catalog) if a['provider'] == 'codex')
        def progress(steps):
            invoke('report', '--provider', 'codex', '--session', 'example-codex', '--run', record['runId'],
                   '--project', project, '--workflow', 'firstpick/main', '--steps', json.dumps(steps))
        progress({'step-1': 'finished', 'step-2': 'ongoing', 'step-3': 'failed'})
        proc, port = cli.start_fixture_server(config, 0)
        browser = None
        try:
            browser = ui.Browser('chromium', folder / 'browser')
            browser.viewport(1360, 1040)
            browser.call('Page.navigate', {'url': f'http://127.0.0.1:{port}/'})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            browser.ev("if(document.getElementById('group-working').getAttribute('aria-expanded')!=='true')document.getElementById('group-working').click()")
            browser.wait("!!document.querySelector('[data-agent-id=\"local-codex:thread:example-codex\"]')")
            browser.ev("document.querySelector('[data-agent-id=\"local-codex:thread:example-codex\"]').click()")
            browser.ev("if(document.getElementById('group-settled').getAttribute('aria-expanded')!=='true')document.getElementById('group-settled').click()")
            browser.wait("document.querySelector('.node-shape[data-node=step-1]')?.dataset.progress==='finished'")
            check('all four providers appear with distinct native session identities', browser.ev("document.querySelectorAll('.agent-row').length===4"))
            check('node states are completed, active and failed', browser.ev("['finished','ongoing','failed'].every((state,i)=>document.querySelector('.node-shape[data-node=step-'+(i+1)+']').dataset.progress===state)"))
            check('colors render green, yellow and red', browser.ev("(()=>{const expected=['rgb(37, 75, 61)','rgb(87, 70, 44)','rgb(89, 46, 60)'];return expected.every((fill,i)=>{const n=document.querySelector('.node-shape[data-node=step-'+(i+1)+']');n.style.transition='none';return getComputedStyle(n).fill===fill;});})()"))
            check('sidebar shows native failures and interruption', browser.ev("document.querySelector('[data-agent-id=\"local-claude:thread:example-claude\"]').dataset.state==='failed' && document.querySelector('[data-agent-id=\"local-pi:thread:example-pi\"]').dataset.state==='interrupted'"))
            check('missing reports have a yellow explanation', browser.ev("!document.getElementById('workflow-tracking-notice').hidden && document.getElementById('workflow-tracking-notice').textContent.includes('no progress report')"))
            if args.screenshots:
                browser.screenshot(args.screenshots / 'standalone-live-desktop.png')
            progress({'step-2': 'finished', 'step-3': 'ongoing'})
            browser.wait("document.querySelector('.node-shape[data-node=step-2]')?.dataset.progress==='finished'")
            check('polling updates actual step reports without reload', browser.ev("document.querySelector('.node-shape[data-node=step-3]').dataset.progress==='ongoing'"))
            reports.write(path, 'codex', 'example-codex', project, 'start', turn='silent-run', now=time.time()-1000, workflow='firstpick/main')
            browser.wait("document.querySelector('[data-agent-id=\"local-codex:thread:example-codex\"]').dataset.state==='unknown'")
            check('silent session is unknown with a precise freshness explanation', browser.ev("document.getElementById('workflow-tracking-notice').textContent.includes('15 minutes')"))
            browser.viewport(390, 844)
            check('mobile stays within viewport', browser.ev('document.documentElement.scrollWidth<=innerWidth'))
            if args.screenshots:
                browser.screenshot(args.screenshots / 'standalone-stale-mobile.png')
            check('no browser exceptions', not browser.exceptions)
        finally:
            if browser:
                browser.close()
            cli.stop_fixture_server(proc)
    print(f'{sum(checks)}/{len(checks)} passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
