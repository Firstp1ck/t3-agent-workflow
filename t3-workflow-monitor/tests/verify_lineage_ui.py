#!/usr/bin/env python3
"""Real SQLite observations rendered as root navigation and T3-style lineage."""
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
    with tempfile.TemporaryDirectory(prefix='workflow-lineage-') as temp:
        folder = Path(temp)
        fixture = ui.Fixture(folder)
        fixture.thread('root', title='Use packages in OMP')
        fixture.run('r-root', 'root', 1, 'running')
        fixture.plan('p-root', 'root', 'r-root', [('[workflow:firstpick/main/step-1] Understand package requirements', 'completed'),
                                                 ('[workflow:firstpick/main/step-2] Read active context', 'running')])
        fixture.thread('child', parent='root', title='PRIVATE CHILD PROMPT')
        fixture.run('r-child', 'child', 1, 'running')
        fixture.plan('p-child', 'child', 'r-child', [('[workflow:firstpick/worker/role-step-1] Inspect package integration', 'running')])
        fixture.subagent('grandchild', 'child', child=None, status='running', title='Verify package metadata')
        for sid, status, title in [('build', 'running', 'Build OMP package: AUR release'),
                                   ('review', 'waiting', 'Review the dependency changes'),
                                   ('done', 'completed', 'Check package architecture'),
                                   ('failed', 'failed', 'Verify repository signature'),
                                   ('interrupted', 'interrupted', 'Inspect legacy release')]:
            fixture.subagent(sid, 'root', child=None, status=status, title=title)
        fixture.thread('other', title='Another task')
        fixture.run('r-other', 'other', 1, 'completed')
        # Keep the selected parent stable regardless of fixture wall time.
        fixture.db.execute("UPDATE orchestration_v2_projection_threads SET created_at='2026-11-28T21:00:00Z' WHERE thread_id='root'")
        fixture.commit()
        def snapshot():
            state = ui.m.StateSampler(fixture.path, folder, catalog=ui.CATALOG).state()
            state['connection']['refreshMs'] = 500
            return state
        initial = snapshot()
        scenario = ui.Scenario(initial)
        scenario.theme = {'appearance': 'dark', 'colors': {}}
        server = ThreadingHTTPServer(('127.0.0.1', 0), ui.make_handler(scenario))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = None
        try:
            browser = ui.Browser('chromium', folder / 'browser')
            ev = browser.ev
            def check(name, value):
                checks.append(bool(value)); print(('PASS ' if value else 'FAIL ') + name, flush=True)
            def click(id):
                ev('document.getElementById(' + json.dumps(id) + ').click()')
            def row(id):
                return 'document.querySelector(' + json.dumps('[data-agent-id="t3-local:' + id + '"]') + ')'
            def choose(id):
                ev(row(id) + '.click()')
            def shot(name):
                if args.screenshots:
                    browser.screenshot(args.screenshots / name)
            browser.viewport(1440, 1040)
            browser.call('Page.navigate', {'url': f'http://127.0.0.1:{server.server_port}/'})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            click('group-settled')
            check('sidebar contains roots only and no child tree controls', ev("document.querySelectorAll('#agent-sidebar [data-agent-id]').length===2 && !document.querySelector('#agent-sidebar .family-toggle,#agent-sidebar .family-children')"))
            check('active and previous counts use observed child states', ev("document.querySelectorAll('#lineage-active .lineage-agent').length===3 && document.getElementById('lineage-previous-count').textContent==='3' && document.getElementById('lineage-summary').textContent.includes('2 running') && document.getElementById('lineage-summary').textContent.includes('1 waiting')"))
            check('previous agents start collapsed', ev("document.getElementById('lineage-previous').hidden && document.getElementById('lineage-previous-toggle').getAttribute('aria-expanded')==='false'"))
            shot('lineage-desktop-collapsed.png')
            ev("document.getElementById('lineage-previous-toggle').focus()")
            for kind in ('keyDown', 'keyUp'):
                browser.call('Input.dispatchKeyEvent', {'type': kind, 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13,
                                                       **({'text': '\r', 'unmodifiedText': '\r'} if kind == 'keyDown' else {})})
            browser.wait("document.getElementById('lineage-previous-toggle').getAttribute('aria-expanded')==='true'")
            check('keyboard opens previous agents with semantic expansion state', ev("!document.getElementById('lineage-previous').hidden && document.getElementById('lineage-previous-toggle').getAttribute('aria-expanded')==='true'"))
            check('completed failed and interrupted rows retain state badges and colors', ev("['done','failed','interrupted'].every(id=>{const row=document.querySelector('#lineage-previous [data-agent-id=\"t3-local:subagent:'+id+'\"]');return row?.querySelector('.state-badge') && getComputedStyle(row).borderLeftStyle==='solid';})") and ev(row('subagent:done')+".dataset.state==='finished' && "+row('subagent:failed')+".dataset.state==='failed'"))
            shot('lineage-desktop-history.png')
            choose('thread:child')
            check('child opens its own workflow and keeps root highlighted', ev("liveWorkflow.selected==='t3-local:thread:child' && agentWorkflow.selection==='firstpick@1.0.0/worker' && document.querySelector('#agent-sidebar [aria-current=true]').dataset.agentId==='t3-local:thread:root' && document.activeElement.id==='agent-title'"))
            check('child overview contains its own child and a parent link', ev("document.querySelector('#lineage-active [data-agent-id=\"t3-local:subagent:grandchild\"]')!==null && document.querySelector('#lineage-parent button').textContent.includes('Use packages')"))
            choose('subagent:grandchild')
            check('grandchild navigation keeps complete ancestry', ev("liveWorkflow.selected==='t3-local:subagent:grandchild' && document.querySelectorAll('#agent-breadcrumb button').length===2 && document.querySelector('#lineage-parent button')!==null"))
            ev("document.querySelector('#agent-breadcrumb button').click()")
            check('parent navigation restores its preserved history disclosure', ev("liveWorkflow.selected==='t3-local:thread:root' && !document.getElementById('lineage-previous').hidden"))
            # A live transition must not make the focused row disappear into a collapsed list.
            click('lineage-previous-toggle')
            ev(row('subagent:build')+'.focus()')
            fixture.db.execute("UPDATE orchestration_v2_projection_subagents SET status='completed' WHERE subagent_id='build'")
            fixture.commit(); scenario.set(snapshot())
            browser.wait("document.getElementById('lineage-previous-count').textContent==='4'")
            check('completion moves a focused agent to visible history without losing focus', ev("!document.getElementById('lineage-previous').hidden && document.activeElement.dataset.agentId==='t3-local:subagent:build' && document.activeElement.dataset.state==='finished'"))
            check('live transition leaves selected workflow and sidebar intact', ev("liveWorkflow.selected==='t3-local:thread:root' && agentWorkflow.selection==='firstpick@1.0.0/main' && document.querySelectorAll('#agent-sidebar [data-agent-id]').length===2"))
            choose('thread:child')
            removed = snapshot(); removed['agents'] = [a for a in removed['agents'] if a['id'] not in ('t3-local:thread:child', 't3-local:subagent:grandchild')]
            scenario.set(removed)
            browser.wait("liveWorkflow.selected==='t3-local:thread:root'")
            check('removed child returns to surviving parent and clears obsolete rows', ev("!document.querySelector('[data-agent-id=\"t3-local:thread:child\"]')"))
            scenario.set(initial)
            browser.wait("document.querySelectorAll('#lineage-active .lineage-agent').length===3")
            browser.viewport(390, 844)
            check('mobile stacks overview without horizontal overflow', ev("document.documentElement.scrollWidth<=innerWidth && document.getElementById('lineage-overview').getBoundingClientRect().width<=innerWidth-32"))
            shot('lineage-mobile.png')
            choose('thread:child')
            check('mobile child opens workflow and leaves overview usable', ev("liveWorkflow.selected==='t3-local:thread:child' && !document.body.classList.contains('agents-open') && document.querySelector('#lineage-parent button')!==null"))
            ev("document.querySelector('#lineage-parent button').click()")
            many = copy.deepcopy(initial)
            template = next(a for a in initial['agents'] if a['id']=='t3-local:subagent:build')
            for i in range(200):
                agent=copy.deepcopy(template); agent.update(id=f't3-local:subagent:extra-{i}', title='Long package verification task ' + 'x'*120)
                many['agents'].append(agent)
            scenario.set(many)
            browser.wait("document.querySelectorAll('#lineage-active .lineage-agent').length===203")
            check('large lineage scrolls inside card with every child reachable', ev("document.getElementById('lineage-active').scrollHeight>document.getElementById('lineage-active').clientHeight && document.getElementById('lineage-active').clientHeight<=260 && document.documentElement.scrollWidth<=innerWidth"))
            orphan=copy.deepcopy(template); orphan.update(id='t3-local:subagent:orphan',parentId='t3-local:thread:missing')
            orphan_state=copy.deepcopy(initial); orphan_state['agents'].append(orphan); scenario.set(orphan_state)
            browser.wait("!document.getElementById('lineage-unlinked').hidden")
            check('missing parent does not promote subagent to sidebar or misattribute it', ev("!document.querySelector('#agent-sidebar [data-agent-id=\"t3-local:subagent:orphan\"]') && document.querySelector('#lineage-unlinked-list [data-agent-id=\"t3-local:subagent:orphan\"]')!==null"))
            ev("document.getElementById('lineage-unlinked').open=true")
            choose('subagent:orphan')
            check('unlinked agent remains accessible with an explicit parent gap', ev("liveWorkflow.selected==='t3-local:subagent:orphan' && document.getElementById('lineage-parent').textContent.includes('Parent unavailable')"))
            empty = copy.deepcopy(initial); empty['agents']=[]; empty['connection']['status']='unavailable'; scenario.set(empty)
            browser.wait("document.getElementById('agent-title').textContent==='No agents available'")
            check('unavailable snapshot clears lineage instead of leaving stale controls', ev("document.getElementById('lineage-overview').hidden && !document.querySelector('.lineage-agent')"))
            check('no uncaught browser errors', not browser.exceptions)
        finally:
            if browser:
                browser.close()
            server.shutdown();server.server_close();thread.join(5);fixture.db.close()
    print(f'{sum(checks)}/{len(checks)} lineage checks passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
