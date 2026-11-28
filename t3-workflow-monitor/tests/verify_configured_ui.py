#!/usr/bin/env python3
"""Fresh CLI activation -> Landlock server -> browser, using disposable data only."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))
from cli import start_fixture_server, stop_fixture_server
from test_monitor import Fixture
from verify_ui import Browser


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    if not shutil.which('chromium'):
        print('Chromium unavailable', file=sys.stderr)
        return 2
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    results = []
    def check(name, value):
        results.append(bool(value))
        print(('PASS ' if value else 'FAIL ') + name, flush=True)
    with tempfile.TemporaryDirectory(prefix='configured-ui-') as temporary:
        folder = Path(temporary)
        env = dict(os.environ, XDG_CONFIG_HOME=str(folder/'xdg'))
        fixture = Fixture(folder)
        server = browser = None
        try:
            fixture.thread('custom',title='Configured lab delivery')
            fixture.run('run','custom',1,'running')
            fixture.plan('plan','custom','run',[
                ('[workflow:field-lab/delivery/triage] Triage','completed'),
                ('[workflow:field-lab/delivery/prototype] Prototype','running'),
                ('[workflow:field-lab/delivery/docs] Docs','running'),
                ('[workflow:field-lab/delivery/join] Compare','pending')])
            fixture.commit()
            settings = folder/'settings.json'
            settings.write_text(json.dumps({'selectedSource':'lab','sources':{'lab':{'bindings':{'rootDefault':'field-lab/delivery'},'database':str(fixture.path),'userdata':str(folder)}},'projects':[]}))
            config = folder/'private/config.json'
            common = [sys.executable,'-B',str(APP/'cli.py'),'--config',str(config)]
            def cli(*arguments):
                return json.loads(subprocess.run([*common,*map(str,arguments)],env=env,check=True,capture_output=True,text=True,timeout=20).stdout)
            configured = cli('configure','--pack',APP/'tests/packs/accepted/worked-graph.json','--settings',settings)
            check('fresh CLI activates independent workflow and reports registered source',configured['changed'] and configured['changes']['effectiveFields']['selectedSource']['after']=='lab')
            exported = folder/'public.html'
            cli('export','--select','field-lab@2.1.0','--workflow','field-lab/delivery','--output',exported)
            server, port = start_fixture_server(config,0)
            browser = Browser('chromium',folder/'profile')
            browser.viewport(1360,940)
            browser.call('Page.navigate',{'url':f'http://127.0.0.1:{port}/'})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            check('configured catalog and source reach browser through actual server',browser.ev("agentWorkflow.selection==='field-lab@2.1.0/delivery' && document.querySelector('.agent-row').dataset.agentId==='lab:thread:custom'"))
            check('independent expected delivery nodes render through generic engine',browser.ev("JSON.stringify([...document.querySelectorAll('.graph-node')].map(n=>n.dataset.node))===JSON.stringify(['triage','research','prototype','docs','join','review','delivery'])"))
            check('actual SQLite markers color parallel nodes and retain neutral join',browser.ev("document.querySelector('.node-shape[data-node=triage]').dataset.progress==='finished' && document.querySelector('.node-shape[data-node=prototype]').dataset.progress==='ongoing' && document.querySelector('.node-shape[data-node=docs]').dataset.progress==='ongoing' && !document.querySelector('.node-shape[data-node=join]').dataset.progress"))
            if args.screenshots: browser.screenshot(args.screenshots/'configured-desktop.png')
            browser.ev("agentWorkflow.openNode('prototype',true)")
            check('configured node guidance opens and includes copy action',browser.ev("!document.getElementById('workflow-detail').hidden && !!document.getElementById('copy-step-prompt')"))
            browser.viewport(390,844)
            browser.ev("agentWorkflow.close(); agentWorkflow.openNode('review',true)")
            browser.wait("document.getElementById('mobile-detail-sheet').open")
            check('configured mobile view retains focused sheet without page overflow',browser.ev("document.documentElement.scrollWidth<=innerWidth && document.activeElement.id==='close-detail'"))
            if args.screenshots: browser.screenshot(args.screenshots/'configured-mobile.png')
            browser.key('Escape')
            browser.call('Page.navigate',{'url':exported.as_uri()})
            browser.viewport(1280,900)
            browser.wait("window.agentWorkflow && document.querySelectorAll('.graph-node').length===7")
            check('CLI export works under file URL without live state',browser.ev("location.protocol==='file:' && agentWorkflow.selection==='field-lab@2.1.0/delivery' && !document.getElementById('live-monitor') && !document.querySelector('[data-progress]')"))
            check('export excludes private source configuration and bundled unrelated pack',browser.ev("!document.getElementById('workflow-catalog').textContent.includes('firstpick') && JSON.parse(document.getElementById('agent-monitor-theme').textContent).background===null"))
            if args.screenshots: browser.screenshot(args.screenshots/'configured-export.png')
            check('configured browser scenario has no uncaught exceptions',not browser.exceptions)
        finally:
            if browser: browser.close()
            if server: stop_fixture_server(server)
            fixture.db.close()
    print(f'{sum(results)}/{len(results)} configured checks passed')
    return 0 if all(results) else 1


if __name__ == '__main__': sys.exit(main())
