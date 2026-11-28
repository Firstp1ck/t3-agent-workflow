#!/usr/bin/env python3
"""Exercise the one-command setup handoff and its actual page with disposable data."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

import verify_ui as ui
import setup
from configuration import ConfigurationStore


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    checks = []
    def check(name, condition):
        checks.append(bool(condition))
        print(('PASS ' if condition else 'FAIL ') + name, flush=True)
    with tempfile.TemporaryDirectory(prefix='workflow-setup-ui-') as directory:
        folder = Path(directory)
        project = folder / 'User project with spaces'
        project.mkdir()
        fixture = ui.Fixture(folder)
        fixture.thread('setup', title='Ready after one setup command')
        fixture.run('run', 'setup', 1, 'running')
        fixture.plan('plan', 'setup', 'run', [('[workflow:main/step-1] Understand the task', 'completed'),
                                            ('[workflow:main/step-2] Inspect the evidence', 'running')])
        fixture.commit()
        env = dict(os.environ, XDG_CONFIG_HOME=str(folder / 'config'), PYTHONDONTWRITEBYTECODE='1')
        config = folder / 'config/t3-agent-workflow/config.json'
        wrapper = ui.APP.parent / 'setup.sh'
        command = ['bash', str(wrapper), '--no-tailscale', '--userdata', str(folder), '--port', '0']
        browser = None
        try:
            started = time.monotonic()
            first = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True, timeout=35)
            cold_seconds = time.monotonic() - started
            assert first.returncode == 0, first.stderr
            report = json.loads(first.stdout)
            check('one command returns verified live URL', report['status'] == 'ready' and report['connection'] == 'connected')
            check('scoped reporting installed in caller project', all((project / name).exists() for name in ('AGENTS.md', 'CLAUDE.md')))
            check('actual marked plan observed without fixture smoke claims', report['markers'] == 'observed' and report['resolvedMarkerCount'] == 1)
            started = time.monotonic()
            second = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True, timeout=35)
            repeat_seconds = time.monotonic() - started
            assert second.returncode == 0, second.stderr
            repeated = json.loads(second.stdout)
            check('repeat setup reuses process and makes no reporting edits', repeated['pid'] == report['pid'] and repeated['projectFilesChanged'] == [] and repeated['process'] == 'reused')
            print(f'Fixture timings: cold={cold_seconds:.2f}s repeat={repeat_seconds:.2f}s; excludes clone and custom workflow authoring.', flush=True)
            browser = ui.Browser('chromium', folder / 'browser')
            browser.viewport(1360, 1040)
            browser.call('Page.navigate', {'url': report['url']})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            browser.wait("document.querySelector('.node-shape[data-node=step-1]')?.dataset.progress==='finished'")
            check('setup URL renders completed and active step evidence', browser.ev("document.querySelector('.node-shape[data-node=step-2]').dataset.progress==='ongoing'"))
            check('remaining gaps get a yellow tracking explanation', browser.ev("!document.getElementById('workflow-tracking-notice').hidden && document.getElementById('workflow-tracking-notice').textContent.includes('no progress report')"))
            check('page has no wallpaper', browser.ev("getComputedStyle(document.body,'::before').display==='none' && getComputedStyle(document.getElementById('agent-sidebar')).backgroundImage==='none'"))
            if args.screenshots:
                browser.screenshot(args.screenshots / 'setup-ready-desktop.png')
            browser.viewport(390, 844)
            check('mobile page stays within viewport', browser.ev('document.documentElement.scrollWidth<=innerWidth'))
            if args.screenshots:
                browser.screenshot(args.screenshots / 'setup-ready-mobile.png')
            check('no browser errors', not browser.exceptions)
            stopped = subprocess.run(['bash', str(wrapper), '--stop'], cwd=project, env=env, text=True, capture_output=True, timeout=15)
            assert stopped.returncode == 0, stopped.stderr
            check('same wrapper safely stops its own monitor', json.loads(stopped.stdout)['stopped'])
        finally:
            if browser:
                browser.close()
            store = ConfigurationStore(config)
            record_path = store.root / 'setup.json'
            if record_path.exists():
                setup.stop_owned(json.loads(record_path.read_text()), config)
            fixture.db.close()
    print(f'{sum(checks)}/{len(checks)} setup browser checks passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
