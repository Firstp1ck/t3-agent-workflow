#!/usr/bin/env python3
"""Verify tracking notices from disposable SQLite through HTTP and the rendered page."""
import argparse
import copy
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
    with tempfile.TemporaryDirectory(prefix='workflow-tracking-') as temporary:
        folder = Path(temporary)
        fixture = ui.Fixture(folder)
        fixture.thread('tracking', title='Workflow tracking example')
        fixture.run('run', 'tracking', 1, 'running')

        def snapshot():
            fixture.commit()
            state = ui.m.StateSampler(fixture.path, folder, catalog=ui.CATALOG).state()
            state['connection']['refreshMs'] = 500
            return state

        scenario = ui.Scenario(snapshot())
        server = ThreadingHTTPServer(('127.0.0.1', 0), ui.make_handler(scenario))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = None
        notice = "document.getElementById('workflow-tracking-notice')"
        def check(name, expression):
            passed = bool(browser.ev(expression))
            checks.append(passed)
            print(('PASS ' if passed else 'FAIL ') + name, flush=True)

        def publish(state):
            scenario.set(state)
            browser.ev("document.dispatchEvent(new Event('visibilitychange'))")

        def expect(reason):
            browser.wait(notice + ' && !' + notice + '.hidden && ' + notice + '.textContent.includes(' + json.dumps(reason) + ')')
            check(reason, notice + ".getAttribute('role')==='status' && getComputedStyle(" + notice + ").color==='rgb(213, 173, 102)'")

        def plan(steps):
            fixture.db.execute('DELETE FROM orchestration_v2_projection_plans')
            fixture.plan('plan', 'tracking', 'run', steps)
            publish(snapshot())

        marker = '[workflow:field-lab/investigation/investigate]'
        try:
            browser = ui.Browser('chromium', folder / 'profile')
            browser.viewport(1360, 1040)
            browser.call('Page.navigate', {'url': f'http://127.0.0.1:{server.server_port}/'})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            expect('No structured plan reported for this run')
            check('does not invent workflow usage', notice + ".textContent.includes('cannot determine whether this workflow is being followed') && !document.querySelector('[data-progress]')")
            if args.screenshots:
                browser.screenshot(args.screenshots / 'tracking-absent-desktop.png')
            cases = [
                ([], 'The structured plan is empty'),
                ([('Implement the change', 'running')], 'Plan has no workflow markers'),
                ([('[workflow:bad', 'running')], 'A workflow marker is malformed'),
                ([(marker + ' [workflow:main/step-1]', 'running')], 'Workflow markers identify conflicting targets'),
                ([('[workflow:missing/task/step]', 'running')], 'The requested workflow or version is unavailable'),
                ([('[workflow:field-lab/investigation/missing]', 'running')], 'Unknown step ID: missing'),
                ([(marker, 'unsupported')], 'A reported step status is unsupported'),
                ([(marker, 'running'), (marker, 'completed')], 'Conflicting statuses for step: investigate'),
            ]
            for steps, reason in cases:
                plan(steps)
                expect(reason)
                check('no invented progress for ' + reason, "!document.querySelector('[data-progress]')")
            fixture.db.execute("UPDATE orchestration_v2_projection_plans SET payload_json='broken'")
            publish(snapshot())
            expect('The current-run plan cannot be read')
            plan([('[workflow:field-lab/delivery/prototype]', 'running')])
            expect('3 diagram steps have no progress report')
            check('partial reports retain known colors', notice + ".textContent.startsWith('Workflow is partially tracked:') && document.querySelector('[data-node=prototype]').dataset.progress==='ongoing'")
            browser.viewport(390, 844)
            check('notice fits mobile viewport', notice + '.getBoundingClientRect().right<=innerWidth && document.documentElement.scrollWidth<=innerWidth')
            if args.screenshots:
                browser.screenshot(args.screenshots / 'tracking-partial-mobile.png')
            browser.ev("document.documentElement.dataset.appearance='light'")
            check('light theme keeps a readable yellow notice', "getComputedStyle(" + notice + ").color==='rgb(143, 95, 0)' && getComputedStyle(" + notice + ").backgroundColor==='rgb(255, 240, 204)'")
            browser.ev("document.documentElement.dataset.appearance='dark'")
            browser.viewport(1360, 1040)
            for status in ['running', 'completed', 'pending', 'skipped']:
                plan([(marker, status)])
                browser.wait(notice + '.hidden')
                check('complete reporting clears notice: ' + status, notice + ".textContent==='' ")
            fresh = snapshot()
            stale = copy.deepcopy(fresh)
            stale['connection']['status'] = 'stale'
            publish(stale)
            expect('The monitor connection is stale')
            unavailable = copy.deepcopy(fresh)
            unavailable['connection']['status'] = 'unavailable'
            unavailable['agents'] = []
            publish(unavailable)
            expect('The runtime data source is unavailable')
            publish(fresh)
            browser.wait(notice + '.hidden')
            changed = copy.deepcopy(fresh)
            changed['catalogRevision'] = 'changed'
            publish(changed)
            expect('The workflow catalog changed')
            publish(fresh)
            browser.wait(notice + '.hidden')
            no_run = copy.deepcopy(fresh)
            no_run['agents'][0].update(runId=None, planAvailability='absent', reportedProgress={}, diagnostics=[], workflow={'resolution':'none','requestedRef':None,'resolvedRef':None})
            publish(no_run)
            expect('No execution run is recorded for this agent')
            no_binding = copy.deepcopy(no_run)
            no_binding['agents'][0]['runId'] = 'run'
            publish(no_binding)
            expect('No workflow is assigned or configured')
            publish(fresh)
            browser.wait(notice + '.hidden')
            # Follow a real cross-workflow guide link to switch into reference browsing.
            plan([('[workflow:field-lab/delivery/research]', 'running')])
            browser.wait("agentWorkflow.selection==='field-lab@2.1.0/delivery' && document.querySelector('[data-node=research]')?.dataset.progress==='ongoing'")
            browser.ev("agentWorkflow.openNode('research',true)")
            browser.wait("!!document.querySelector('#detail-content a[href*=investigation]')")
            browser.ev("document.querySelector('#detail-content a[href*=investigation]').click()")
            expect('You are viewing reference guidance')
            browser.ev("document.querySelector('#workflow-evidence button').click()")
            expect('3 diagram steps have no progress report')
            plan([(marker, 'running')])
            browser.wait(notice + '.hidden')
            check('no uncaught browser errors', 'true' if not browser.exceptions else 'false')
        finally:
            if browser:
                browser.close()
            server.shutdown()
            server.server_close()
            thread.join(5)
            fixture.db.close()
    print(f'{sum(checks)}/{len(checks)} tracking checks passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
