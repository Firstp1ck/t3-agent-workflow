#!/usr/bin/env python3
"""Verify the standalone visualization as a lone file, without an HTTP server."""

import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import shutil
import tempfile
import time

from verify_ui import Browser


HTML = Path(__file__).resolve().parents[2] / 'agent-workflow.html'


class RepositoryLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.count = 0

    def handle_starttag(self, tag, attrs):
        if tag == 'a' and dict(attrs).get('href', '').startswith('https://github.com/'):
            self.count += 1


def run_checks(browser, page, downloads, shots):
    results = []

    def check(name, condition):
        results.append(bool(condition))
        print(('PASS ' if condition else 'FAIL ') + name, flush=True)

    def ev(expression):
        return browser.ev(expression)

    def click(ident):
        ev(f'document.getElementById({json.dumps(ident)}).click()')

    def node(ident):
        ev(f'document.querySelector(".graph-node[data-node={ident}]").click()')

    def swipe(distance=120):
        point = ev("(() => { const r=document.querySelector('.sheet-handle').getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()")
        browser.call('Input.dispatchTouchEvent', {'type':'touchStart', 'touchPoints':[point]})
        for part in range(1,9):
            browser.call('Input.dispatchTouchEvent', {'type':'touchMove', 'touchPoints':[{'x':point['x'], 'y':point['y']+distance*part/8}]})
            time.sleep(.025)
        browser.call('Input.dispatchTouchEvent', {'type':'touchEnd', 'touchPoints':[]})

    browser.call('Page.addScriptToEvaluateOnNewDocument', {'source':"window.__requests=[]; window.fetch=(...args)=>{__requests.push(String(args[0])); return Promise.reject(new Error('Offline verification'));};"})
    browser.viewport(1280,900)
    browser.call('Page.navigate', {'url':page.as_uri()})
    browser.wait("document.querySelectorAll('.graph-node').length===24", what='offline main workflow')
    check('single copied HTML opens directly on the main workflow', ev("location.protocol==='file:' && document.getElementById('agent-workflow').dataset.workflow==='main' && document.getElementById('workflow-diagram').offsetParent!==null"))
    check('agent panel, activity modes and mobile agent navigation are removed', ev("!document.querySelector('#agent-sidebar, #monitor-summary, #mode-activity, #mode-reference, .mobile-navigation, #connection-trigger')"))
    check('sample data and sample controls are removed', ev("!document.querySelector('#agent-monitor-data, #next-sample-event') && !document.body.innerText.includes('Sample data')"))
    check('reference steps have no simulated progress', ev("!document.querySelector('[data-progress], [data-current]')"))
    links = RepositoryLinks()
    links.feed(page.read_text())
    check('all 82 repository reference links remain present, including templates', links.count == 82)
    check('all 15 step templates remain present', ev("document.querySelectorAll('template[id^=content-step-]').length===15"))
    check('portable theme uses a CSS background without bundled wallpaper', ev("JSON.parse(document.getElementById('agent-monitor-theme').textContent).background===null && getComputedStyle(document.body,'::before').backgroundImage.includes('gradient')"))
    if shots:
        browser.screenshot(shots/'standalone-desktop.png')
    views = ev("[...document.querySelectorAll('#workflow-navigation button[data-workflow]')].map(b=>b.dataset.workflow)")
    count=0
    for view in views:
        ev(f"document.querySelector('#workflow-navigation button[data-workflow={view}]').click()")
        count+=ev("document.querySelectorAll('.graph-node').length")
    check('all 12 reference workflows and 134 nodes remain available', len(views)==12 and count==134)
    check('selected role has a reusable assignment brief', ev("document.getElementById('starter-brief').textContent.includes('RETURN TO PARENT')"))
    click('back-to-main')
    check('back to main restores the main diagram', ev("document.getElementById('agent-workflow').dataset.workflow==='main' && document.getElementById('back-to-main').hidden"))
    node('step-2')
    check('desktop details retain anchored bubbles', ev("!document.getElementById('mobile-detail-sheet').open && !document.getElementById('workflow-detail').hidden && getComputedStyle(document.getElementById('workflow-detail')).position==='absolute'"))
    ev("navigator.clipboard.writeText=async()=>{throw new Error('Denied for test')}; document.getElementById('copy-step').click(); true")
    browser.wait("document.getElementById('manual-copy').open", what='copy fallback')
    check('copy step still offers the selected text offline', ev("document.getElementById('manual-copy-text').value.includes('Read the active context')"))
    browser.key('Escape')
    click('close-detail')
    browser.call('Page.setDownloadBehavior', {'behavior':'allow','downloadPath':str(downloads)})
    click('download-checklist')
    deadline=time.monotonic()+5
    while time.monotonic()<deadline and not (downloads/'agent-workflow-checklist.md').exists():
        time.sleep(.1)
    checklist=downloads/'agent-workflow-checklist.md'
    check('checklist downloads without a server', checklist.exists() and 'Conditional review branch' in checklist.read_text())

    browser.viewport(390,844)
    browser.call('Page.navigate', {'url':page.as_uri()})
    browser.wait("document.querySelectorAll('.graph-node').length===24", what='mobile main workflow')
    check('mobile also opens directly on the workflow', ev("document.getElementById('workflow-diagram').offsetParent!==null && !document.querySelector('.mobile-navigation, #agent-sidebar')"))
    if shots:
        browser.screenshot(shots/'standalone-mobile-workflow.png')
    node('step-2')
    check('mobile step opens as a focused modal sheet', ev("document.getElementById('mobile-detail-sheet').matches(':modal') && document.getElementById('mobile-detail-sheet').contains(document.activeElement)"))
    if shots:
        browser.screenshot(shots/'standalone-mobile-sheet.png')
    browser.call('Emulation.setTouchEmulationEnabled', {'enabled':True,'maxTouchPoints':1})
    swipe(20)
    check('short drags keep details open', ev("document.getElementById('mobile-detail-sheet').open"))
    swipe()
    check('touch swipe dismisses the sheet and restores the step focus', ev("!document.getElementById('mobile-detail-sheet').open && document.activeElement.dataset.node==='step-2' && !document.documentElement.classList.contains('mobile-sheet-open')"))
    node('step-2')
    click('close-detail')
    check('Close remains available on mobile', ev("!document.getElementById('mobile-detail-sheet').open"))
    node('step-2')
    browser.key('Escape')
    check('Escape dismisses mobile details', ev("!document.getElementById('mobile-detail-sheet').open"))
    ev("document.querySelector('#workflow-navigation button[data-workflow=reviewer]').click()")
    node('role-step-1')
    check('role workflow details use the same focused sheet', ev("document.getElementById('mobile-detail-sheet').matches(':modal')"))
    browser.viewport(360,640)
    check('sheet fits a smaller phone without horizontal overflow', browser.eventually("document.getElementById('mobile-detail-sheet').getBoundingClientRect().bottom<=innerHeight && document.documentElement.scrollWidth<=innerWidth"))
    swipe()
    browser.viewport(1280,900)
    check('workflow remains visible after desktop resizing', browser.eventually("document.getElementById('workflow-diagram').offsetParent!==null && !document.getElementById('mobile-detail-sheet').open"))
    browser.call('Page.navigate', {'url':page.as_uri()+'#workflow/worker'})
    browser.wait("document.getElementById('agent-workflow')?.dataset.workflow==='worker'", what='role deep link')
    check('role deep links open directly on their workflow', True)
    check('no fetch calls or HTTP subresources were requested', ev("__requests.length===0 && performance.getEntriesByType('resource').every(r=>!/^https?:/.test(r.name))"))
    check('no uncaught JavaScript exceptions', not browser.exceptions)
    print(f'{sum(results)}/{len(results)} standalone checks passed', flush=True)
    return all(results)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots',type=Path)
    args=parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='standalone-ui-') as temp:
        folder=Path(temp)
        page=folder/'workflow.html'
        shutil.copyfile(HTML,page)
        browser=None
        try:
            browser=Browser('chromium',folder/'profile')
            return 0 if run_checks(browser,page,folder,args.screenshots) else 1
        finally:
            if browser:
                browser.close()


if __name__=='__main__':
    raise SystemExit(main())
