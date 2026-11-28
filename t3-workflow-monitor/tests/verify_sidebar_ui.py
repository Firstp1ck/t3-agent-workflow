"""Verify creation ordering, independent sections and T3 sidebar presentation."""
from __future__ import annotations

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
    with tempfile.TemporaryDirectory(prefix='workflow-sidebar-') as temporary:
        folder = Path(temporary)
        fx = ui.Fixture(folder)
        for tid, title in [('old', 'Package integration'), ('new', 'Build workflow monitor'), ('unknown', 'Import without creation date')]:
            fx.thread(tid, title=title)
            fx.run('run-' + tid, tid, 1, 'running')
        fx.thread('done', title='Review completed')
        fx.run('run-done', 'done', 1, 'completed')
        fx.thread('child', parent='old')
        fx.run('run-child', 'child', 1, 'running')
        fx.subagent('merged', 'old', child='child', status='running', title='Implement sidebar')
        for sid, title in [('tie-a', 'Review sorting'), ('tie-b', 'Review navigation'), ('native', 'Verify sidebar'), ('unknown', 'Legacy delegate')]:
            fx.subagent(sid, 'old', child=None, status='running', title=title)
        for tid, stamp in [('old', '2026-10-01T10:00:00Z'), ('new', '2026-11-28T18:00:00Z'),
                           ('child', '2026-11-28T14:00:00Z'), ('unknown', 'invalid')]:
            fx.db.execute('UPDATE orchestration_v2_projection_threads SET created_at=? WHERE thread_id=?', (stamp, tid))
        for sid, stamp in [('tie-a', '2026-11-28T16:00:00Z'), ('tie-b', '2026-11-28T17:00:00+01:00'),
                           ('native', '2026-11-28T15:00:00Z'), ('unknown', 'invalid')]:
            fx.db.execute('UPDATE orchestration_v2_projection_subagents SET started_at=? WHERE subagent_id=?', (stamp, sid))
        fx.commit()
        state = ui.m.StateSampler(fx.path, folder, catalog=ui.CATALOG).state()
        state['connection']['refreshMs'] = 500
        fx.db.close()
        scenario = ui.Scenario(state)
        server = ThreadingHTTPServer(('127.0.0.1', 0), ui.make_handler(scenario))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = None
        try:
            browser = ui.Browser('chromium', folder / 'profile')
            ev = browser.ev
            def check(name, value):
                checks.append(bool(value))
                print(('PASS ' if value else 'FAIL ') + name, flush=True)
            def click(ident):
                ev('document.getElementById(' + json.dumps(ident) + ').click()')
            def select(ident):
                ev('[...document.querySelectorAll(".agent-row")].find(b=>b.dataset.agentId===' + json.dumps(ident) + ').click()')
            def order(selector):
                return ev('[...document.querySelectorAll(' + json.dumps(selector) + ')].map(b=>b.dataset.agentId)')
            def shot(name):
                if args.screenshots:
                    browser.screenshot(args.screenshots / name)
            browser.viewport(1360, 940)
            browser.call('Page.navigate', {'url': f'http://127.0.0.1:{server.server_port}/'})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            roots = ['t3-local:thread:new', 't3-local:thread:old', 't3-local:thread:unknown']
            root_selector = '#working-families > .family > .family-row > .agent-row'
            check('roots sort newest first with unknown creation dates last', order(root_selector) == roots)
            check('initial selected agent is newest working root', ev("liveWorkflow.selected==='t3-local:thread:new'"))
            select('t3-local:thread:old')
            ev("[...document.querySelectorAll('.family-row')].find(row=>row.querySelector('.agent-row').dataset.agentId==='t3-local:thread:old').querySelector('.family-toggle').click()")
            child_selector = '#working-families .family-children .agent-row'
            children = ['t3-local:subagent:tie-a', 't3-local:subagent:tie-b', 't3-local:subagent:native', 't3-local:thread:child', 't3-local:subagent:unknown']
            check('native and thread children share creation order with deterministic ties and time zones', order(child_selector) == children)
            changed = copy.deepcopy(state)
            changed['agents'].reverse()
            for agent in changed['agents']:
                agent['updatedAt'] = '2099-01-01T00:00:00Z'
                if agent['id'] == 't3-local:thread:old':
                    agent['title'] = 'Package integration updated'
            scenario.set(changed)
            browser.wait("document.getElementById('agent-title').textContent==='Package integration updated'")
            check('activity updates and shuffled wire order do not move roots or children', order(root_selector) == roots and order(child_selector) == children)
            select('t3-local:thread:child')
            click('group-settled')
            check('expanding Settled leaves Working open and preserves selected child', ev("liveWorkflow.selected==='t3-local:thread:child' && document.getElementById('group-working').getAttribute('aria-expanded')==='true' && document.getElementById('group-settled').getAttribute('aria-expanded')==='true'"))
            click('group-working')
            check('collapsing Working preserves selection and Settled expansion', ev("liveWorkflow.selected==='t3-local:thread:child' && document.getElementById('working-families').hidden && !document.getElementById('settled-families').hidden"))
            finished = copy.deepcopy(changed)
            for agent in finished['agents']:
                if agent['id'] in ['t3-local:thread:old', *children]:
                    agent.update(status='finished', executionState='finished', runtimeStatus='completed', activity='Finished fixture')
            scenario.set(finished)
            browser.wait("[...document.querySelectorAll('#settled-families .agent-row')].some(b=>b.dataset.agentId==='t3-local:thread:old')")
            check('finishing a family preserves child selection and both section states', ev("liveWorkflow.selected==='t3-local:thread:child' && document.getElementById('group-working').getAttribute('aria-expanded')==='false' && document.getElementById('group-settled').getAttribute('aria-expanded')==='true' && document.querySelector('#settled-families .family-toggle').getAttribute('aria-expanded')==='true'"))
            click('group-settled')
            scenario.set(changed)
            browser.wait("document.getElementById('working-count').textContent==='3'")
            check('new activity cannot reopen either collapsed section or change selection', ev("liveWorkflow.selected==='t3-local:thread:child' && document.getElementById('working-families').hidden && document.getElementById('settled-families').hidden"))
            click('group-working');click('group-settled')
            check('sidebar uses T3 palette, monospace metadata and plain disclosure headings', ev("getComputedStyle(document.getElementById('agent-sidebar')).fontFamily.includes('monospace') && !document.querySelector('[aria-pressed]') && document.querySelector('.agent-meta .agent-project') && getComputedStyle(document.getElementById('group-working')).borderTopWidth==='0px'"))
            selected = ev("document.querySelector('.agent-row[aria-current=true]').closest('.family-row') && getComputedStyle(document.querySelector('.agent-row[aria-current=true]').closest('.family-row')).backgroundColor")
            expected = ev("(()=>{const p=document.createElement('span');p.style.color='var(--wf-row-selected)';document.body.append(p);const color=getComputedStyle(p).color;p.remove();return color;})()")
            check('selected row uses the T3 sidebar selection color', selected == expected)
            check('sidebar tree has no horizontal scrollbar', ev("getComputedStyle(document.getElementById('agent-list')).overflowX==='hidden'"))
            shot('sidebar-desktop.png')
            browser.viewport(390, 844);click('show-agents')
            check('mobile preserves both section states and fits viewport', ev("!document.getElementById('working-families').hidden && !document.getElementById('settled-families').hidden && document.documentElement.scrollWidth<=innerWidth"))
            shot('sidebar-mobile.png')
            check('no uncaught browser exceptions', not browser.exceptions)
        finally:
            if browser:
                browser.close()
            server.shutdown();server.server_close();thread.join(5)
    print(f'{sum(checks)}/{len(checks)} sidebar checks passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
