#!/usr/bin/env python3
"""Check shared renderer exports under file:// using headless Chromium/CDP.

Uses disposable profiles, downloads and public fixtures only. No live server,
monitor, API, SQL or user configuration is accessed. Requires the same Chromium
and websockets tooling as verify_ui.py, with no new browser dependency.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from verify_ui import Browser
from test_pack_extraction import DECODE_ORACLE, OracleHTML, normalize

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
sys.path.insert(0, str(APP))
from assemble import export_reference
from catalog import Catalog, load_pack


def run(folder, screenshots):
    results = []
    resource_checks = []

    def check(name, passed):
        results.append(bool(passed))
        print(('PASS ' if passed else 'FAIL ') + name, flush=True)

    pack = load_pack(APP / 'examples/firstpick/pack.json').pack
    minimal = load_pack(APP / 'examples/minimal/pack.json').pack
    worked = load_pack(APP / 'tests/packs/accepted/worked-graph.json').pack
    pages = {}
    for name, source, workflow in [('firstpick', pack, 'main'), ('minimal', minimal, 'publish-note'), ('worked', worked, 'delivery')]:
        page = folder / (name + '.html')
        export_reference(Catalog([source], {source['id']: source['version']}), f"{source['id']}/{workflow}", page)
        pages[name] = page
    original = APP / 'tests/packs/oracles/reference-original.html'
    oracle = json.loads(subprocess.run(['node', '-e', DECODE_ORACLE, str(original)], check=True, capture_output=True, text=True, timeout=10).stdout)
    original_html = OracleHTML(original.read_text())
    browser = Browser('chromium', folder / 'profile')
    ev = browser.ev

    def click(ident):
        ev(f'document.getElementById({json.dumps(ident)}).click()')

    def node(ident):
        ev(f'document.querySelector(".graph-node[data-node={ident}]").click()')

    def open_page(name, width=1280, height=900, suffix=''):
        if ev('!!window.agentWorkflow'):
            resource_checks.append(ev("__fetches.length===0 && __violations.length===0 && performance.getEntriesByType('resource').every(r=>!/^https?:/.test(r.name))"))
        browser.viewport(width, height)
        browser.call('Page.navigate', {'url': pages[name].as_uri() + suffix})
        browser.wait('window.agentWorkflow && document.querySelectorAll(".graph-node").length>0', what=name)
        ev('scrollTo(0,0)')

    def shot(name):
        if screenshots:
            browser.screenshot(screenshots / name)

    def swipe(distance=120):
        point = ev("(() => {const r=document.querySelector('.sheet-handle').getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};})()")
        browser.call('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [point]})
        for part in range(1, 9):
            browser.call('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': point['x'], 'y': point['y'] + distance * part / 8}]})
            time.sleep(.025)
        browser.call('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})

    def wait_file(name):
        path = folder / name
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not path.exists():
            time.sleep(.05)
        return path

    try:
        browser.call('Page.addScriptToEvaluateOnNewDocument', {'source': "window.__fetches=[];window.fetch=(...args)=>{__fetches.push(String(args[0]));return Promise.reject(new Error('Offline test'));};window.__violations=[];document.addEventListener('securitypolicyviolation',e=>__violations.push(e.violatedDirective));"})
        browser.call('Page.setDownloadBehavior', {'behavior': 'allow', 'downloadPath': str(folder)})
        open_page('firstpick')
        check('single HTML opens offline, with neutral nodes and no live activity chrome', ev("location.protocol==='file:' && document.querySelectorAll('.graph-node').length===24 && !document.querySelector('#agent-sidebar,#live-monitor,#monitor-summary,#mode-activity,[data-progress],[data-impact]')"))
        check('portable dark theme has no wallpaper', ev("JSON.parse(document.getElementById('agent-monitor-theme').textContent).background===null && getComputedStyle(document.body,'::before').backgroundImage.includes('gradient')"))
        check('declared context, execute and verify phases have distinct rendered colors', ev("(()=>{const nodes=['step-1','step-6','step-7'].map(id=>document.querySelector('.node-shape[data-node='+id+']'));const styles=nodes.map(n=>getComputedStyle(n));const root=getComputedStyle(document.documentElement);return styles.every((s,i)=>s.getPropertyValue('--phase-color').trim()===root.getPropertyValue('--chart-'+(i+1)).trim()) && new Set(styles.map(s=>s.fill)).size===3;})()"))
        shot('reference-desktop-main.png')
        check('same-rank side branches stop at the receiving card boundary', ev("(()=>{const path=document.querySelector('.edge[data-from=authorization][data-to=ask]'),box=path.getBBox(),target=document.querySelector('.graph-node[data-node=ask]').getBoundingClientRect(),base=document.getElementById('workflow-diagram').getBoundingClientRect();return box.x>=target.right-base.left && box.height<1;})()"))
        # Compare actual rendered guidance and formatter output with independent
        # historical text, not freshly generated expectations from the pack.
        expected = []
        for index, workflow in enumerate(pack['workflows']):
            old_guides = oracle['guides'] if index == 0 else oracle['roles'][index - 1]['guides']
            guides = []
            for guide_index, old in enumerate(old_guides):
                guide_id = f'guide-{guide_index+1}'
                node_id = next(node['id'] for node in workflow['nodes'] if node.get('guideId') == guide_id)
                guides.append({'node': node_id, 'guide': old, 'detail': normalize(''.join(original_html.templates[guide_index])) if index == 0 else old['detail']})
            expected.append({'reference': f"firstpick/{workflow['id']}", 'markdown': oracle['markdown'][index], 'brief': oracle['brief'] if index == 0 else oracle['roles'][index - 1]['brief'], 'guides': guides, 'main': index == 0, 'panels': [] if index == 0 else [oracle['roles'][index-1]['permission'], oracle['roles'][index-1]['evidence'], oracle['runtimeToolNote']], 'references': [] if index == 0 else [[r['label'], r['url']] for r in oracle['roles'][index-1]['references']]})
        failures = ev('''(() => {
          const expected=EXPECTED, failures=[],norm=s=>s.replace(/\\s+/g,' ').trim();
          window.__copied='';navigator.clipboard.writeText=async text=>{window.__copied=text;};
          for(const view of expected){
            agentWorkflow.select(view.reference);
            if(agentWorkflow.markdown()!==view.markdown)failures.push(view.reference+' checklist');
            document.getElementById('copy-workflow').click();if(__copied!==view.markdown)failures.push(view.reference+' copied checklist');
            document.getElementById('copy-starter-brief').click();if(__copied!==view.brief)failures.push(view.reference+' copied brief');
            if(document.getElementById('starter-brief').textContent!==view.brief)failures.push(view.reference+' brief');
            for(const entry of view.guides){
              agentWorkflow.openNode(entry.node);
              document.querySelector('.technical-guidance').open=true;
              const text=norm(document.getElementById('detail-content').innerText);
              for(const part of [entry.guide.takeaway,...entry.guide.checks,entry.guide.output])if(!text.includes(norm(part)))failures.push(view.reference+'/'+entry.node+' summary');
              const detail=norm(document.querySelector('.technical-guidance>div').innerText);
              for(const part of view.panels)if(!detail.includes(norm(part)))failures.push(view.reference+'/'+entry.node+' panel');
              if(!view.main && JSON.stringify([...document.querySelectorAll('.technical-guidance a')].map(a=>[a.textContent,a.href]))!==JSON.stringify(view.references))failures.push(view.reference+'/'+entry.node+' sources');
              if(view.main?detail!==entry.detail:!detail.includes(norm(entry.detail)))failures.push(view.reference+'/'+entry.node+' rich content');
              document.getElementById('copy-step-prompt').click();
              if(__copied!==entry.guide.prompt+'\\n\\nTask: [Describe your task.]')failures.push(view.reference+'/'+entry.node+' prompt');
              agentWorkflow.close();
            }
          }
          return failures;
        })()'''.replace('EXPECTED', json.dumps(expected)))
        if failures:
            print('Content failures:', failures)
        check('all 103 original guides, rich details, prompts, 12 briefs and exact historical checklists render without loss', not failures)
        count = ev("(() => {let count=0;for(const button of document.querySelectorAll('#workflow-navigation button')){agentWorkflow.select(button.dataset.reference);count+=document.querySelectorAll('.graph-node').length;}return count;})()")
        check('all 12 views and 134 nodes use the shared controller', count == 134 and ev("document.querySelectorAll('#workflow-navigation button').length===12"))
        ev("agentWorkflow.select('firstpick/main')")
        links = ev("(() => {const links=[];for(const node of ['step-1','step-2','step-3','step-4','step-5','step-6','step-7','step-8','review-needed','review-brief','review-first','review-findings','review-fix','review-recheck','review-blocked']){agentWorkflow.openNode(node);for(const a of document.querySelectorAll('.technical-guidance a[href^=\"https://github.com/\"]'))links.push([a.textContent,a.href]);agentWorkflow.close();}return links;})()")
        old_links = [(normalize(''.join(anchor['text'])), anchor['href']) for anchor in original_html.anchors if anchor['href'].startswith('https://github.com/')]
        check('all 82 original main GitHub link occurrences and values survive DOM rendering', len(links) == 82 and set(map(tuple, links)) == set(old_links))
        ev("agentWorkflow.select('firstpick/worker');scrollTo(0,0)")
        shot('reference-desktop-role.png')
        node('role-step-1')
        check('keyboard activation focuses Close and desktop bubble stays inside the visible diagram viewport', ev("document.activeElement.id==='close-detail' && (()=>{const b=document.getElementById('workflow-detail').getBoundingClientRect(),v=document.getElementById('diagram-viewport').getBoundingClientRect();return b.left>=v.left && b.right<=v.right && b.top>=Math.max(v.top,0) && b.bottom<=innerHeight && ['right','left'].includes(document.getElementById('workflow-detail').dataset.placement);})()"))
        shot('reference-desktop-bubble.png')
        browser.key('Escape')
        check('desktop Escape closes details and restores node focus', ev("document.getElementById('workflow-detail').hidden && document.activeElement.dataset.node==='role-step-1'"))
        ev("agentWorkflow.select('firstpick/main');agentWorkflow.locate('child')")
        node('child')
        ev("document.querySelector('#detail-content a[href*=\"/worker\"]').click()")
        check('typed delegation navigation opens the child and back navigation restores the first workflow', ev("agentWorkflow.selection==='firstpick@1.0.0/worker'"))
        click('back-to-main')
        check('back action restores main', ev("document.getElementById('agent-workflow').dataset.workflow==='main'"))
        node('step-2')
        ev("navigator.clipboard.writeText=async()=>{throw new Error('Denied for test')};document.getElementById('copy-step').click()")
        browser.wait("document.getElementById('manual-copy').open")
        check('copy fallback offers original step Markdown and focuses its selected text', ev("document.activeElement.id==='manual-copy-text' && document.getElementById('manual-copy-text').value.includes('Read the active context')"))
        browser.key('Escape')
        click('close-detail')
        click('download-checklist')
        path = wait_file('main-checklist.md')
        check('offline checklist download matches the original formatter exactly', path.exists() and path.read_text() == oracle['markdown'][0] + '\n')
        click('download-reference')
        reference = wait_file('workflow-reference.html')
        check('HTML download contains a clean reusable page', reference.exists() and 'id="workflow-catalog"' in reference.read_text())
        browser.call('Page.navigate', {'url': reference.as_uri()})
        browser.wait("document.querySelectorAll('.graph-node').length===24")
        check('downloaded HTML reopens offline with exactly one graph', ev("document.querySelectorAll('.graph-node').length===24"))
        ev("agentWorkflow.setEvidence({'step-1':'finished','step-2':'ongoing','step-3':'ongoing','done':'invented'},'blocked')")
        check('explicit parallel evidence overlay is scoped and never inferred from edges', ev("document.querySelectorAll('.node-shape[data-impact=blocked]').length===2 && document.querySelectorAll('.node-shape[data-progress=finished]').length===1 && !document.querySelector('.node-shape[data-node=done]').hasAttribute('data-progress') && document.querySelector('.graph-node[data-node=step-2]').title==='Run blocked; this step was reported active'"))
        for status, fill, stroke in [('finished','rgb(37, 75, 61)','rgb(109, 185, 145)'),('ongoing','rgb(87, 70, 44)','rgb(213, 173, 102)'),('blocked','rgb(89, 46, 60)','rgb(237, 129, 139)'),('failed','rgb(89, 46, 60)','rgb(237, 129, 139)')]:
            ev('agentWorkflow.setEvidence('+json.dumps({'step-1':status})+')')
            ev("agentWorkflow.openNode('step-1')")
            check('selected '+status+' guidance preserves its rendered progress color', ev("(()=>{const node=document.querySelector('.node-shape[data-node=step-1]');node.style.transition='none';const style=getComputedStyle(node);return node.classList.contains('selected') && style.fill==="+json.dumps(fill)+" && style.stroke==="+json.dumps(stroke)+";})()"))
            ev('agentWorkflow.close()')
        for impact in ('blocked','failed'):
            ev("agentWorkflow.setEvidence({'step-1':'finished','step-2':'ongoing'},"+json.dumps(impact)+")")
            ev("agentWorkflow.openNode('step-2')")
            check('selected guidance preserves red '+impact+' run impact', ev("(()=>{const node=document.querySelector('.node-shape[data-node=step-2]');node.style.transition='none';const style=getComputedStyle(node);return node.classList.contains('selected') && style.fill==='rgb(89, 46, 60)' && style.stroke==='rgb(237, 129, 139)';})()"))
            ev('agentWorkflow.close()')
        ev('agentWorkflow.setEvidence({})')
        check('clearing evidence returns every node to neutral', ev("!document.querySelector('[data-progress],[data-impact]')"))
        ev("agentWorkflow.select('firstpick/missing','Unresolved workflow selection')")
        check('unknown selection displays an explicit empty state', ev("!document.getElementById('workflow-empty').hidden && document.getElementById('workflow-layout').hidden && document.getElementById('workflow-empty').textContent==='Unresolved workflow selection' && !document.querySelector('.graph-node')"))
        open_page('firstpick', 390, 844)
        shot('reference-mobile-main.png')
        node('step-2')
        check('mobile details are a focused modal sheet with independent scrolling', ev("document.getElementById('mobile-detail-sheet').matches(':modal') && document.getElementById('mobile-detail-sheet').contains(document.activeElement) && getComputedStyle(document.getElementById('detail-content')).overflowY==='auto'"))
        shot('reference-mobile-sheet.png')
        browser.call('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
        swipe(20)
        check('short swipes leave the mobile sheet open', ev("document.getElementById('mobile-detail-sheet').open"))
        swipe()
        check('downward swipe dismisses and restores node focus', ev("!document.getElementById('mobile-detail-sheet').open && document.activeElement.dataset.node==='step-2' && !document.documentElement.classList.contains('mobile-sheet-open')"))
        node('step-2')
        click('close-detail')
        check('mobile Close dismisses details', ev("!document.getElementById('mobile-detail-sheet').open"))
        node('step-2')
        browser.key('Escape')
        check('mobile Escape dismisses details', ev("!document.getElementById('mobile-detail-sheet').open"))
        ev("agentWorkflow.select('firstpick/worker');scrollTo(0,0)")
        shot('reference-mobile-role.png')
        node('role-step-1')
        check('role guidance shares the mobile sheet', ev("document.getElementById('mobile-detail-sheet').matches(':modal')"))
        browser.viewport(360, 640)
        check('smaller-phone sheet stays inside the viewport without page overflow', browser.eventually("document.getElementById('mobile-detail-sheet').getBoundingClientRect().bottom<=innerHeight && document.documentElement.scrollWidth<=innerWidth"))
        browser.viewport(1280, 900)
        check('resizing to desktop closes the modal cleanly', browser.eventually("!document.getElementById('mobile-detail-sheet').open && !document.documentElement.classList.contains('mobile-sheet-open')"))
        open_page('firstpick', suffix='#workflow/worker')
        check('original short role deep links remain usable', ev("agentWorkflow.selection==='firstpick@1.0.0/worker'"))
        for name, count in [('minimal', 3), ('worked', 7)]:
            open_page(name)
            check(name + ' renders its own arbitrary node count', ev("document.querySelectorAll('.graph-node').length") == count)
            if name == 'minimal':
                check('unphased nodes keep the neutral phase fallback',ev("(()=>{const node=document.querySelector('.node-shape');return node.classList.contains('phase-neutral') && getComputedStyle(node).getPropertyValue('--phase-color').trim()===getComputedStyle(document.getElementById('agent-workflow')).getPropertyValue('--wf-muted').trim();})()"))
            if name == 'worked':
                shot('reference-desktop-worked.png')
                check('automatic DAG joins stay below every input despite shortcuts and default retry cycles', ev("(()=>{const nodes=['root','a','b','join','end'].map(id=>({id,kind:'step',label:id}));const edges=[['root','a'],['root','b'],['a','join'],['b','join'],['join','end'],['root','end'],['end','root']].map(([from,to])=>({from,to}));const g=WorkflowLayout.layoutGraph({entryNode:'root',nodes,edges},900,()=>({w:244,h:58}));return g.geometry.get('end').y>g.geometry.get('join').y && g.geometry.get('join').y>g.geometry.get('a').y && g.geometry.get('a').y===g.geometry.get('b').y;})()"))
                check('conflicting column hints fall back to separated cards and self cycles remain routable', ev("(()=>{const nodes=[{id:'root',kind:'start',label:'Start'},...['a','b','c'].map(id=>({id,kind:'step',label:id,layout:{rank:1,column:.5}}))];const edges=['a','b','c'].map(to=>({from:'root',to}));edges.push({from:'a',to:'a'});const g=WorkflowLayout.layoutGraph({entryNode:'root',nodes,edges},390,()=>({w:244,h:58}));return g.geometry.get('b').x-g.geometry.get('a').x>=256 && g.geometry.get('c').x-g.geometry.get('b').x>=256 && !WorkflowLayout.routeEdge(edges[3],g,0).d.includes('NaN');})()"))
                check('bounded hint widening still separates cards near the column boundary', ev("(()=>{const nodes=[{id:'root',kind:'start',label:'Start'},...['a','b'].map((id,index)=>({id,kind:'step',label:id,layout:{rank:1,column:index*.05}}))];const edges=['a','b'].map(to=>({from:'root',to}));const g=WorkflowLayout.layoutGraph({entryNode:'root',nodes,edges},390,()=>({w:244,h:58}));return g.geometry.get('b').x-g.geometry.get('a').x>=256;})()"))
                check('independent parallel branches share a rank and precede join/review/delivery', ev("(()=>{const box=id=>document.querySelector('.graph-node[data-node='+id+']').getBoundingClientRect();const ys=['research','prototype','docs'].map(id=>{const r=box(id);return r.y+r.height/2;});return Math.max(...ys)-Math.min(...ys)<1 && box('join').top>Math.max(...ys) && box('review').top>box('join').bottom && box('delivery').top>box('review').bottom;})()"))
                check('branch, join and routed retry paths are actual graph edges', ev("document.querySelectorAll('.edge[data-from=triage]').length===3 && document.querySelectorAll('.edge[data-to=join]').length===3 && !!document.querySelector('.edge[data-from=review][data-to=prototype]')"))
                node('research')
                ev("document.querySelector('#detail-content a').click()")
                check('independent typed child navigation uses catalog lookup', ev("agentWorkflow.selection==='field-lab@2.1.0/investigation' && document.querySelectorAll('.graph-node').length===1"))
            open_page(name, 390, 844)
            check(name + ' keeps page width inside viewport while diagram alone may scroll', ev("document.documentElement.scrollWidth<=innerWidth && document.getElementById('diagram-viewport').clientWidth<=innerWidth"))
            check(name + ' long labels fit card bounds and touch targets remain at least 44px', ev("[...document.querySelectorAll('.graph-node')].every(b=>b.clientHeight>=44 && b.scrollHeight<=b.clientHeight+1 && b.scrollWidth<=b.clientWidth+1)"))
            if name == 'worked':
                shot('reference-mobile-worked.png')
                node('research')
                shot('reference-mobile-worked-sheet.png')
        # An independent valid hostile-text pack exercises the real embedding and
        # textContent boundary; CSP separately prevents executing injected code.
        hostile = '</script><img src=x onerror="window.__pwned=1"> & \u2028\u2029'
        toxic = json.loads(json.dumps(minimal))
        w = toxic['workflows'][0]
        w['nodes'][0]['label'] = hostile
        w['starterBrief'] = hostile
        first_guide = next(iter(w['guides'].values()))
        first_guide['details'] = [{'type': 'paragraph', 'runs': [{'type': 'text', 'text': hostile}]}, {'type': 'code', 'text': hostile}, {'type': 'references', 'refIds': ['source']}]
        w['references'] = [{'id': 'source', 'kind': 'external', 'label': 'Hostile link', 'url': 'https://example.org/source'}]
        pages['hostile'] = folder / 'hostile.html'
        export_reference(Catalog([toxic], {toxic['id']: toxic['version']}), f"{toxic['id']}/{w['id']}", pages['hostile'])
        # Corrupt the public catalog immediately before bootstrap, bypassing
        # Python deliberately to prove the separate JS link boundary is real.
        script_id = browser.call('Page.addScriptToEvaluateOnNewDocument', {'source': "document.addEventListener('DOMContentLoaded',()=>{const tag=document.getElementById('workflow-catalog');const c=JSON.parse(tag.textContent);for(const p of c.packs)for(const w of p.workflows)for(const r of w.references||[])if(r.id==='source')r.url='javascript:window.__pwned=2';tag.textContent=JSON.stringify(c);});"})['identifier']
        open_page('hostile')
        node(w['nodes'][0]['id'])
        check('hostile HTML/script-closer/code strings remain inert DOM text', ev("!window.__pwned && !document.querySelector('img') && document.getElementById('detail-content').textContent.includes('</script><img') && document.getElementById('starter-brief').textContent.includes('</script>')"))
        check('unsafe external links become inert at the JS boundary after validation bypass', ev("!document.querySelector('#detail-content a') && document.getElementById('detail-content').textContent.includes('unavailable reference')"))
        check('JS HTTPS allowlist rejects credentials, bad ports, backslashes, controls and custom schemes', ev("['javascript:alert(1)','file:///etc/passwd','https://u:p@example.org','https://example.org:0','https://example.org:65536','https://example.org\\\\evil','https://example.org/\\n','data:text/html,x','https://[::1]/'].every(u=>WorkflowRenderer.safeExternalURL(u)===null) && WorkflowRenderer.safeExternalURL('https://example.org:443/a?q=1#f')!==null"))
        browser.call('Page.removeScriptToEvaluateOnNewDocument', {'identifier': script_id})
        check('no renderer fetches, external resource loads or CSP violations occur on any fixture', all(resource_checks) and ev("__fetches.length===0 && performance.getEntriesByType('resource').every(r=>!/^https?:/.test(r.name)) && __violations.length===0"))
        check('no uncaught page exceptions', not browser.exceptions)
    finally:
        browser.close()
    print(f'{sum(results)}/{len(results)} reference checks passed', flush=True)
    return all(results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='reference-ui-') as temp:
        return 0 if run(Path(temp), args.screenshots) else 1


if __name__ == '__main__':
    raise SystemExit(main())
