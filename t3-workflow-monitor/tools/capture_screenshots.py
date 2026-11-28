#!/usr/bin/env python3
"""Refresh documentation PNGs with the real renderer and invented SQLite agents.

Requires Chromium and the same Python websockets dependency as the UI checks.
Use --serve for an interactive preview of the isolated fixture instead.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / 'tests'))
import verify_ui as ui


def fixture_state(folder):
    fixture = ui.Fixture(folder)
    try:
        fixture.db.execute("UPDATE projection_projects SET title='Documentation demo'")
        assignments = [
            ('root', None, 'Build the workflow monitor', 'main', 'running',
             {'start': 'completed', **{f'step-{i}': 'completed' for i in range(1, 5)}, 'step-5': 'running'}),
            ('worker', 'root', 'Implement workflow progress', 'worker', 'running',
             {'role-start': 'completed', 'role-step-1': 'completed', 'role-step-2': 'completed', 'role-step-3': 'running'}),
            ('reviewer', 'root', 'Review the monitor changes', 'reviewer', 'running',
             {'role-start': 'completed', 'role-step-1': 'completed', 'role-step-2': 'blocked'}),
        ]
        for tid, parent, title, workflow, status, progress in assignments:
            fixture.thread(tid, parent=parent, title=title, model=None)
            fixture.run('run-' + tid, tid, 1, status, model=None)
            definition = ui.CATALOG.require_workflow('firstpick@1.0.0/' + workflow)
            fixture.plan('plan-' + tid, tid, 'run-' + tid, [
                (f'[workflow:firstpick/{workflow}/{node["id"]}] {node["label"]}', progress.get(node['id'], 'pending'))
                for node in definition['nodes']
            ])
            if parent:
                fixture.subagent('task-' + tid, parent, child=tid, status=status,
                                 title=title, provider='codex', model='')
        for sid, status, title in [
            ('checked', 'completed', 'Verify workflow pack'),
            ('failed', 'failed', 'Check an unavailable reference'),
        ]:
            fixture.subagent(sid, 'root', child=None, status=status, title=title, model='')
        fixture.thread('settled', title='Prepare the example workflow', model=None)
        fixture.run('run-settled', 'settled', 1, 'completed', model=None)
        fixture.db.execute("UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json, '$.settledOverride', 'settled') WHERE thread_id='settled'")
        fixture.db.execute("UPDATE orchestration_v2_projection_threads SET created_at='2026-11-28T12:00:00Z' WHERE thread_id='root'")
        fixture.commit()
        return ui.m.StateSampler(fixture.path, folder, catalog=ui.CATALOG).state()
    finally:
        fixture.db.close()


def capture(browser, base, output):
    browser.viewport(1600, 1100)
    browser.call('Page.navigate', {'url': base})
    browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")

    def check(expression):
        if not browser.ev(expression):
            raise AssertionError(expression)

    def select(tid):
        browser.ev('document.querySelector(' + json.dumps('[data-agent-id="t3-local:thread:' + tid + '"]') + ').click()')
        browser.wait('liveWorkflow.selected===' + json.dumps('t3-local:thread:' + tid))
        browser.ev('window.scrollTo(0,0)')

    def shot(name):
        check("!document.body.innerText.includes('SECRET-PAYLOAD') && document.documentElement.scrollWidth<=innerWidth")
        browser.ev("document.activeElement?.blur()")
        browser.screenshot(output / name)
        print('Saved ' + name, flush=True)

    browser.ev("document.getElementById('group-settled').click();document.getElementById('lineage-previous-toggle').click()")
    check("document.querySelectorAll('#lineage-active .lineage-agent').length===2 && document.querySelectorAll('#lineage-previous .lineage-agent').length===2")
    shot('lineage-overview.png')

    select('worker')
    browser.wait("document.querySelector('.node-shape[data-node=role-step-3]')?.dataset.progress==='ongoing'")
    check("agentWorkflow.selection==='firstpick@1.0.0/worker' && document.querySelector('#lineage-parent button') && document.querySelector('.node-shape[data-node=role-step-1]').dataset.progress==='finished'")
    shot('worker-workflow.png')

    select('root')
    browser.ev("agentWorkflow.openNode('step-2',true)")
    browser.wait("!document.getElementById('workflow-detail').hidden")
    check("document.getElementById('detail-content').innerText.length>100 && document.querySelector('.node-shape[data-node=step-2]').dataset.progress==='finished'")
    shot('step-guidance.png')

    browser.ev('agentWorkflow.close()')
    select('reviewer')
    browser.wait("document.querySelector('.node-shape[data-node=role-step-2]')?.dataset.progress==='blocked'")
    check("agentWorkflow.selection==='firstpick@1.0.0/reviewer' && document.querySelector('.node-shape[data-node=role-step-1]').dataset.progress==='finished' && !document.querySelector('.node-shape[data-node=role-step-3]').dataset.progress")
    shot('blocked-review.png')
    if browser.exceptions:
        raise AssertionError(browser.exceptions)
    print('Verified lineage, workflow selection, progress states, guidance, privacy and overflow.', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=APP.parent / 'docs/media')
    parser.add_argument('--serve', action='store_true')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='workflow-docs-') as temporary:
        folder = Path(temporary)
        scenario = ui.Scenario(fixture_state(folder))
        scenario.theme = {'appearance': 'dark', 'colors': {}}
        server = ThreadingHTTPServer(('127.0.0.1', 0), ui.make_handler(scenario))
        base = f'http://127.0.0.1:{server.server_port}/'
        if args.serve:
            print(base, flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                server.server_close()
            return
        args.output.mkdir(parents=True, exist_ok=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = None
        try:
            browser = ui.Browser('chromium', folder / 'browser')
            capture(browser, base, args.output)
        finally:
            if browser:
                browser.close()
            server.shutdown()
            server.server_close()
            thread.join(5)


if __name__ == '__main__':
    main()
