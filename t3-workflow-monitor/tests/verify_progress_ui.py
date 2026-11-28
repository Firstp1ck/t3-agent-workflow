#!/usr/bin/env python3
"""Check progress colors and missing-evidence guidance using disposable SQLite."""
from __future__ import annotations

import argparse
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
    with tempfile.TemporaryDirectory(prefix='workflow-progress-') as temporary:
        folder = Path(temporary)
        fixture = ui.Fixture(folder)
        fixture.thread('progress', title='Workflow progress example')
        fixture.run('run', 'progress', 1, 'running')
        fixture.plan('plan', 'progress', 'run', [
            ('[workflow:field-lab/delivery/triage] Triage', 'completed'),
            ('[workflow:field-lab/delivery/prototype] Prototype', 'running'),
            ('[workflow:field-lab/delivery/docs] Document', 'failed'),
            ('[workflow:field-lab/delivery/join] Compare', 'pending'),
        ])
        fixture.commit()
        def snapshot():
            state = ui.m.StateSampler(fixture.path, folder, catalog=ui.CATALOG).state()
            state['connection']['refreshMs'] = 500
            return state
        scenario = ui.Scenario(snapshot())
        server = ThreadingHTTPServer(('127.0.0.1', 0), ui.make_handler(scenario))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = None
        checks = []
        def check(name, expression):
            passed = bool(browser.ev(expression))
            checks.append(passed)
            print(('PASS ' if passed else 'FAIL ') + name, flush=True)
        def shot(name):
            if args.screenshots:
                browser.screenshot(args.screenshots / name)
        def update():
            fixture.commit()
            scenario.set(snapshot())
            browser.ev("document.dispatchEvent(new Event('visibilitychange'))")
        try:
            browser = ui.Browser('chromium', folder / 'profile')
            browser.viewport(1360, 1040)
            browser.call('Page.navigate', {'url': f'http://127.0.0.1:{server.server_port}/'})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            check('legend labels all colors', "['Completed','Running','Waiting','Blocked','Failed','Unknown'].every(text=>document.getElementById('progress-legend').textContent.includes(text))")
            browser.wait("document.querySelector('.node-shape[data-node=docs]')?.dataset.progress==='failed'")
            for node, status, fill in [('triage', 'finished', 'rgb(37, 75, 61)'), ('prototype', 'ongoing', 'rgb(87, 70, 44)'), ('docs', 'failed', 'rgb(89, 46, 60)')]:
                check(status + ' has expected rendered color', "(()=>{const shape=document.querySelector('.node-shape[data-node=" + node + "]');shape.style.transition='none';return shape.dataset.progress==='" + status + "' && getComputedStyle(shape).fill==='" + fill + "';})()")
            check('pending stays neutral', "!document.querySelector('.node-shape[data-node=join]').dataset.progress")
            shot('progress-desktop.png')
            browser.viewport(390, 844)
            browser.ev("document.getElementById('state-legend').open=true")
            check('mobile legend fits viewport', "document.getElementById('progress-legend').getBoundingClientRect().right<=innerWidth && document.documentElement.scrollWidth<=innerWidth")
            shot('progress-mobile.png')
            browser.viewport(1360, 1040)
            fixture.db.execute('DELETE FROM orchestration_v2_projection_plans')
            update()
            browser.wait("document.getElementById('workflow-evidence').textContent.includes('No structured plan reported for this run')")
            check('absent plan clears colors', "!document.querySelector('[data-progress]')")
            fixture.plan('unmarked', 'progress', 'run', [('Implement the change', 'running')])
            update()
            browser.wait("document.getElementById('workflow-evidence').textContent.includes('Plan has no workflow markers')")
            check('unmarked plan shows a valid configured marker and no invented colors', "document.getElementById('workflow-evidence').textContent.includes('[workflow:firstpick@1.0.0/main/step-1]') && !document.querySelector('[data-progress]')")
            shot('missing-progress-desktop.png')
            check('no uncaught browser errors', 'true' if not browser.exceptions else 'false')
        finally:
            if browser:
                browser.close()
            server.shutdown()
            server.server_close()
            thread.join(5)
            fixture.db.close()
    print(f'{sum(checks)}/{len(checks)} progress checks passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
