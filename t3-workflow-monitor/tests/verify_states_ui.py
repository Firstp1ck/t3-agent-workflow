#!/usr/bin/env python3
"""Verify all recorded states through SQLite, HTTP, diagram and sidepanels."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import tempfile
import threading
from http.server import ThreadingHTTPServer

import verify_ui as ui
from catalog import Catalog


CASES = [
    ('pending', 'Pending', None, '#b7adc5', '#383142', '#655b73', '#eeeaf3'),
    ('queued', 'Queued', 'queued', '#91b9f4', '#283e5c', '#245a9b', '#e4efff'),
    ('running', 'Running', 'ongoing', '#d5ad66', '#57462c', '#8f5f00', '#fff0cc'),
    ('waiting', 'Waiting', 'waiting', '#9a9ca9', '#30313a', '#626571', '#ededf0'),
    ('blocked', 'Blocked', 'blocked', '#ed818b', '#592e3c', '#c42f2f', '#fce0e4'),
    ('completed', 'Completed', 'finished', '#6db991', '#254b3d', '#16794a', '#e0f2e8'),
    ('failed', 'Failed', 'failed', '#ed818b', '#592e3c', '#c42f2f', '#fce0e4'),
    ('interrupted', 'Interrupted', 'interrupted', '#efad75', '#563b2a', '#9b4e0e', '#fff0e2'),
    ('cancelled', 'Cancelled', 'cancelled', '#b7adc5', '#383142', '#655b73', '#eeeaf3'),
    ('skipped', 'Skipped', 'skipped', '#b7adc5', '#383142', '#655b73', '#eeeaf3'),
]


def rgb(value):
    return 'rgb(' + ', '.join(str(int(value[i:i + 2], 16)) for i in (1, 3, 5)) + ')'


def luminance(css):
    values = [int(v) / 255 for v in re.findall(r'\d+', css)[:3]]
    return sum((v / 12.92 if v <= .04045 else ((v + .055) / 1.055) ** 2.4) * w
               for v, w in zip(values, (.2126, .7152, .0722)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    nodes = [{'id': raw, 'kind': 'step', 'label': label + ' step',
              'layout': {'column': (index % 3) / 2, 'rank': index // 3}}
             for index, (raw, label, *_) in enumerate(CASES)]
    pack = {'schemaVersion': 1, 'id': 'state-sample', 'version': '1.0.0', 'title': 'State examples',
            'workflows': [{'id': 'delivery', 'title': 'Workflow states', 'entryNode': 'pending',
                           'starterBrief': 'Synthetic state demonstration.', 'guides': {},
                           'nodes': nodes, 'edges': [{'from': a['id'], 'to': b['id']}
                                                     for a, b in zip(nodes, nodes[1:])]}]}
    catalog = Catalog([pack], {'state-sample': '1.0.0'})
    ui.PAGE = ui.assemble_page(catalog, None, mode='live')
    ui.INDEX_CSP = ui.page_policy(ui.PAGE)
    checks = []
    with tempfile.TemporaryDirectory(prefix='workflow-states-') as temporary:
        folder = Path(temporary)
        fixture = ui.Fixture(folder)
        fixture.thread('root', title='Workflow state overview')
        fixture.run('run', 'root', 1, 'running')
        fixture.plan('plan', 'root', 'run', [(f'[workflow:state-sample/delivery/{raw}] {label}', raw)
                                           for raw, label, *_ in CASES])
        for raw, label, *_ in CASES:
            fixture.subagent(raw, 'root', child=None, status=raw, title=label + ' task')
        fixture.commit()
        def snapshot():
            state = ui.m.StateSampler(fixture.path, folder, catalog=catalog).state()
            state['connection']['refreshMs'] = 500
            return state
        scenario = ui.Scenario(snapshot())
        server = ThreadingHTTPServer(('127.0.0.1', 0), ui.make_handler(scenario))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = None
        def check(name, expression):
            passed = bool(browser.ev(expression))
            checks.append(passed)
            print(('PASS ' if passed else 'FAIL ') + name, flush=True)
        def shot(name):
            if args.screenshots:
                browser.screenshot(args.screenshots / name)
        try:
            browser = ui.Browser('chromium', folder / 'profile')
            browser.viewport(1440, 1040)
            browser.call('Page.navigate', {'url': f'http://127.0.0.1:{server.server_port}/'})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            browser.ev("document.getElementById('lineage-previous-toggle').click()")
            browser.wait("document.querySelectorAll('.agent-row,.lineage-agent').length===11")
            check('legend includes every state and unknown', "document.querySelectorAll('#progress-legend .state-badge').length===11")
            for appearance, offset in [('dark', 3), ('light', 5)]:
                browser.ev('document.documentElement.dataset.appearance=' + json.dumps(appearance))
                browser.ev("document.documentElement.style.removeProperty('--background')")
                for case in CASES:
                    raw, label, progress, *_ = case
                    row = 'document.querySelector(' + json.dumps(f'.lineage-agent[data-agent-id="t3-local:subagent:{raw}"]') + ')'
                    shape = 'document.querySelector(' + json.dumps(f'.node-shape[data-node="{raw}"]') + ')'
                    expected_color = rgb(case[offset])
                    expected_fill = rgb(case[offset + 1])
                    check(appearance + ' ' + label + ' lineage badge and row highlight', row + '.querySelector(".state-badge").textContent.includes(' + json.dumps(label) + ') && getComputedStyle(' + row + ').borderLeftColor===' + json.dumps(expected_color))
                    browser.ev(shape + ".style.transition='none'")
                    if progress:
                        check(appearance + ' ' + label + ' diagram color', shape + '.dataset.progress===' + json.dumps(progress) + ' && getComputedStyle(' + shape + ').fill===' + json.dumps(expected_fill))
                    else:
                        check(appearance + ' pending diagram stays neutral', '!' + shape + '.dataset.progress')
                    browser.ev('agentWorkflow.openNode(' + json.dumps(raw) + ',true)')
                    check(appearance + ' ' + label + ' guidance badge', 'document.querySelector("#detail-state .state-badge").textContent.includes(' + json.dumps(label) + ')')
                    pair = browser.ev('(()=>{const badge=' + row + '.querySelector(".state-badge");return [getComputedStyle(badge).color,getComputedStyle(badge).backgroundColor];})()')
                    low, high = sorted(map(luminance, pair))
                    checks.append((high + .05) / (low + .05) >= 4.5)
                    browser.ev('agentWorkflow.close()')
                shot('states-' + appearance + '.png')
            browser.ev("document.documentElement.dataset.appearance='dark';agentWorkflow.openNode('running',true)")
            shot('states-guidance.png')
            fixture.db.execute("UPDATE orchestration_v2_projection_runs SET status='interrupted' WHERE run_id='run'")
            fixture.commit()
            scenario.set(snapshot())
            browser.wait("document.querySelector('#agent-state .state-badge')?.dataset.state==='interrupted'")
            browser.ev("if(!document.querySelector('.agent-row[data-agent-id=\"t3-local:thread:root\"]'))document.getElementById('group-settled').click()")
            check('live interruption updates open guidance and sidebar', "document.querySelector('#detail-state .state-badge').dataset.state==='interrupted' && document.querySelector('.agent-row[data-agent-id=\"t3-local:thread:root\"]').dataset.state==='interrupted'")
            check('interruption preserves completed and failed steps', "document.querySelector('.node-shape[data-node=completed]').dataset.progress==='finished' && !document.querySelector('.node-shape[data-node=completed]').dataset.impact && document.querySelector('.node-shape[data-node=failed]').dataset.progress==='failed'")
            browser.ev('agentWorkflow.close()')
            fixture.db.execute("UPDATE orchestration_v2_projection_runs SET status='running' WHERE run_id='run'")
            fixture.commit();scenario.set(snapshot())
            browser.wait("document.querySelector('#agent-state .state-badge').dataset.state==='ongoing'")
            browser.viewport(390, 844)
            browser.ev("document.getElementById('show-agents').click()")
            check('mobile root sidebar fits and excludes subagent rows', "document.documentElement.scrollWidth<=innerWidth && document.querySelectorAll('#agent-sidebar [data-agent-id]').length===1")
            shot('states-mobile-sidebar.png')
            browser.ev("document.getElementById('close-agents').click();document.getElementById('lineage-overview').scrollIntoView({block:'start'})")
            check('mobile lineage retains subagent state colors', "getComputedStyle(document.querySelector('.lineage-agent[data-agent-id=\"t3-local:subagent:running\"]')).borderLeftColor==='rgb(213, 173, 102)' && document.documentElement.scrollWidth<=innerWidth")
            shot('states-mobile-lineage.png')
            browser.ev("agentWorkflow.openNode('failed',true)")
            browser.wait("document.getElementById('mobile-detail-sheet').open")
            check('mobile step sheet shows failed state', "document.querySelector('#detail-state .state-badge').dataset.state==='failed' && document.documentElement.scrollWidth<=innerWidth")
            shot('states-mobile-guidance.png')
            check('no uncaught browser errors', 'true' if not browser.exceptions else 'false')
        finally:
            if browser:
                browser.close()
            server.shutdown();server.server_close();thread.join(5)
            fixture.db.close()
    print(f'{sum(checks)}/{len(checks)} state checks passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
