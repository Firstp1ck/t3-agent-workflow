"""A completed parent stays Waiting until all active descendants settle."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile
import threading
from http.server import ThreadingHTTPServer

import verify_ui as ui


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    checks = []
    with tempfile.TemporaryDirectory(prefix='workflow-family-states-') as temporary:
        folder = Path(temporary)
        fixture = ui.Fixture(folder)
        for tid, parent, status in [('root', None, 'completed'), ('child', 'root', 'completed'),
                                    ('grandchild', 'child', 'running')]:
            fixture.thread(tid, parent=parent, title='Package workflow')
            fixture.run('run-' + tid, tid, 1, status)
            fixture.plan('plan-' + tid, tid, 'run-' + tid,
                         [('[workflow:firstpick/main/step-1] Inspect the project', 'completed')])
        fixture.subagent('native', 'root', child=None, status='running', title='Build package')
        fixture.commit()

        def snapshot():
            state = ui.m.StateSampler(fixture.path, folder, catalog=ui.CATALOG).state()
            state['connection']['refreshMs'] = 500
            return state

        scenario = ui.Scenario(snapshot())
        scenario.theme = {'appearance': 'dark', 'colors': {}}
        server = ThreadingHTTPServer(('127.0.0.1', 0), ui.make_handler(scenario))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = None
        try:
            browser = ui.Browser('chromium', folder / 'profile')
            ev = browser.ev

            def row(tid, kind='thread'):
                return 'document.querySelector(' + json.dumps(f'[data-agent-id="t3-local:{kind}:{tid}"]') + ')'

            def check(name, expression):
                passed = bool(ev(expression))
                checks.append(passed)
                print(('PASS ' if passed else 'FAIL ') + name, flush=True)

            def select(tid):
                ev(row(tid) + '.click()')

            def update():
                fixture.bump()
                scenario.set(snapshot())

            def shot(name):
                if args.screenshots:
                    browser.screenshot(args.screenshots / name)

            browser.viewport(1360, 940)
            browser.call('Page.navigate', {'url': f'http://127.0.0.1:{server.server_port}/'})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            ev("document.getElementById('group-settled').click()")
            check('completed parent with active children displays Waiting in sidebar', row('root') + ".dataset.state==='waiting' && " + row('root') + ".querySelector('.state-badge').textContent.includes('Waiting')")
            check('selected parent displays Waiting and explains its children', "document.querySelector('#agent-state .state-badge').dataset.state==='waiting' && document.getElementById('agent-reason').textContent.includes('child agents')")
            check('family stays Working instead of Settled', "document.getElementById('working-count').textContent==='1' && document.getElementById('settled-count').textContent==='0'")
            check('own completed run and completed step evidence are preserved', "document.querySelectorAll('#agent-facts-list dd')[4].textContent==='completed' && document.querySelector('.node-shape[data-node=step-1]').dataset.progress==='finished' && !document.querySelector('[data-impact]')")
            select('child')
            check('active grandchild keeps every completed ancestor Waiting', row('grandchild') + ".dataset.state==='ongoing' && " + row('root') + ".dataset.state==='waiting' && document.querySelector('#agent-state .state-badge').dataset.state==='waiting'")
            select('root')
            fixture.db.execute("UPDATE orchestration_v2_projection_subagents SET status='completed' WHERE subagent_id='native'")
            update()
            browser.wait("document.getElementById('lineage-previous-count').textContent==='1'")
            ev("document.getElementById('lineage-previous-toggle').click()")
            browser.wait(row('native', 'subagent') + ".dataset.state==='finished'")
            check('finishing one child cannot complete ancestors of a running grandchild', row('root') + ".dataset.state==='waiting' && " + row('child') + ".dataset.state==='waiting'")
            fixture.db.execute("UPDATE orchestration_v2_projection_runs SET status='completed' WHERE run_id='run-grandchild'")
            fixture.db.execute("UPDATE orchestration_v2_projection_subagents SET status='running' WHERE subagent_id='native'")
            update()
            browser.wait(row('child') + ".dataset.state==='finished' && " + row('native', 'subagent') + ".dataset.state==='ongoing'")
            check('completed child settles while parent still waits for native delegate', row('child') + ".dataset.state==='finished' && " + row('root') + ".dataset.state==='waiting'")
            shot('family-waiting-desktop.png')
            browser.viewport(390, 844)
            ev("document.getElementById('show-agents').click()")
            check('mobile parent uses Waiting with active child', row('root') + ".dataset.state==='waiting' && document.documentElement.scrollWidth<=innerWidth")
            shot('family-waiting-mobile.png')
            ev("document.getElementById('close-agents').click()")
            fixture.db.execute("UPDATE orchestration_v2_projection_runs SET status='failed' WHERE run_id='run-root'")
            update()
            browser.wait("document.querySelector('#agent-state .state-badge').dataset.state==='failed'")
            check('active child does not hide a parent failure', row('root') + ".dataset.state==='failed'")
            fixture.db.execute("UPDATE orchestration_v2_projection_runs SET status='completed' WHERE run_id='run-root'")
            fixture.db.execute("UPDATE orchestration_v2_projection_subagents SET status='completed' WHERE subagent_id='native'")
            update()
            browser.wait(row('native', 'subagent') + ".dataset.state==='finished'")
            check('parent becomes Completed only after last active child finishes', row('root') + ".dataset.state==='finished' && document.querySelector('#agent-state .state-badge').dataset.state==='finished' && document.getElementById('agent-reason').hidden")
            check('completed family returns to inbox without settling or changing selection', "document.getElementById('working-count').textContent==='0' && document.getElementById('settled-count').textContent==='0' && document.querySelector('#inbox-families [data-agent-id=\"t3-local:thread:root\"]') && liveWorkflow.selected==='t3-local:thread:root'")
            check('no uncaught browser exceptions', 'true' if not browser.exceptions else 'false')
        finally:
            if browser:
                browser.close()
            server.shutdown();server.server_close();thread.join(5)
            fixture.db.close()
    print(f'{sum(checks)}/{len(checks)} family state checks passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
