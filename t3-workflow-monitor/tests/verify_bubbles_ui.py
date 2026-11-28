"""Check disclosure bubbles with real pointer/keyboard input and isolated data."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

import verify_ui as ui


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--screenshots', type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    checks = []
    with tempfile.TemporaryDirectory(prefix='workflow-bubbles-') as temporary:
        folder = Path(temporary)
        scenario = ui.Scenario(ui.fixture_state(folder))
        next(agent for agent in scenario.body['agents'] if agent['id'] == ui.ROOT_ID)['title'] = 'Workflow monitor'
        scenario.theme = {'appearance': 'dark', 'colors': {}}
        server = ThreadingHTTPServer(('127.0.0.1', 0), ui.make_handler(scenario))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        browser = None
        try:
            browser = ui.Browser('chromium', folder / 'profile')
            ev = browser.ev

            def check(name, expression):
                passed = bool(ev(expression))
                checks.append(passed)
                print(('PASS ' if passed else 'FAIL ') + name, flush=True)

            def click(selector):
                point = ev("(()=>{const e=document.querySelector(" + json.dumps(selector) + ");e.scrollIntoView({block:'nearest'});const r=e.getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};})()")
                for kind in ('mousePressed', 'mouseReleased'):
                    browser.call('Input.dispatchMouseEvent', {'type': kind, **point, 'button': 'left', 'clickCount': 1})

            def open_bubble(selector):
                ev("window.scrollTo(0,0)")
                panel_id = ev('document.querySelector(' + json.dumps(selector + ' > summary') + ").getAttribute('aria-controls')")
                click(selector + ' > summary')
                browser.wait("(()=>{const p=document.getElementById(" + json.dumps(panel_id) + "),s=document.getElementById('mobile-detail-sheet');return p.matches(':popover-open') || (s.open && s.contains(p));})()")

            def swipe(distance=120, selector='.sheet-handle'):
                point = ev("(()=>{const r=document.querySelector(" + json.dumps(selector) + ").getBoundingClientRect();return {x:r.x+r.width/3,y:r.y+r.height/2};})()")
                browser.call('Input.dispatchTouchEvent', {'type': 'touchStart', 'touchPoints': [point]})
                for part in range(1, 9):
                    browser.call('Input.dispatchTouchEvent', {'type': 'touchMove', 'touchPoints': [{'x': point['x'], 'y': point['y'] + distance * part / 8}]})
                    time.sleep(.025)
                browser.call('Input.dispatchTouchEvent', {'type': 'touchEnd', 'touchPoints': []})

            def shot(name):
                if args.screenshots:
                    browser.screenshot(args.screenshots / name)

            browser.viewport(1360, 940)
            browser.call('Page.navigate', {'url': f'http://127.0.0.1:{server.server_port}/'})
            browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
            for width, height in ((1360, 940), (390, 844)):
                browser.viewport(width, height)
                for selector, name in (('#state-legend', 'colors'), ('#agent-facts', 'facts'), ('.workflow-options', 'guide')):
                    ev("window.__graphTop=document.getElementById('workflow-layout').getBoundingClientRect().top+scrollY")
                    open_bubble(selector)
                    check(f'{name} floats without moving diagram at {width}px', "Math.abs(document.getElementById('workflow-layout').getBoundingClientRect().top+scrollY-__graphTop)<1")
                    if width > 760:
                        check(f'{name} bubble and tail fit viewport at {width}px', "(()=>{const p=document.querySelector('.info-bubble:popover-open'),r=p.getBoundingClientRect();return r.left>=15 && r.right<=innerWidth-15 && r.top>=63 && r.bottom<=innerHeight-15 && getComputedStyle(p,'::before').content!=='none' && getComputedStyle(p).borderRadius==='18px';})()")
                    else:
                        check(f'{name} opens a focused modal popup on mobile', "!!document.querySelector('#mobile-detail-sheet:modal .info-bubble') && document.getElementById('mobile-detail-sheet').contains(document.activeElement) && document.documentElement.classList.contains('mobile-sheet-open')")
                        check(f'{name} popup fits mobile viewport', "(()=>{const r=document.getElementById('mobile-detail-sheet').getBoundingClientRect();return r.left>=7 && r.right<=innerWidth-7 && r.bottom<=innerHeight-7 && r.top>=0;})()")
                        check(f'{name} popup stacks heading above scrollable content', "(()=>{const p=document.querySelector('#mobile-detail-sheet .info-bubble'),h=p.querySelector('.info-bubble-heading').getBoundingClientRect(),c=p.querySelector('.info-bubble-content').getBoundingClientRect();return c.top>=h.bottom-1 && c.width<=p.clientWidth && getComputedStyle(p,'::before').display==='none';})()")
                    shot(f'bubble-{name}-{width}.png')
                    if width <= 760 and name == 'facts':
                        updated = copy.deepcopy(scenario.body)
                        next(agent for agent in updated['agents'] if agent['id'] == ui.ROOT_ID)['title'] = 'Updated mobile fixture'
                        scenario.set(updated)
                        browser.wait("document.getElementById('agent-title').textContent==='Updated mobile fixture'")
                        check('live polling preserves the open mobile facts popup', "!!document.querySelector('#mobile-detail-sheet:modal #agent-facts-bubble')")
                    click(':is(.info-bubble:popover-open, #mobile-detail-sheet[open] .info-bubble) .bubble-close')
                    browser.wait("!document.querySelector('.info-bubble:popover-open') && !document.getElementById('mobile-detail-sheet').open")
                    check(f'{name} Close returns focus to trigger at {width}px', "document.activeElement.matches(" + json.dumps(selector + ' > summary') + ") && !document.querySelector(" + json.dumps(selector) + ").open")
                    if width <= 760:
                        browser.call('Emulation.setTouchEmulationEnabled', {'enabled': True, 'maxTouchPoints': 1})
                        open_bubble(selector)
                        swipe(20)
                        check(name + ' short swipe keeps popup open', "document.getElementById('mobile-detail-sheet').open")
                        swipe()
                        check(name + ' swipe closes popup and restores focus', "!document.getElementById('mobile-detail-sheet').open && !document.documentElement.classList.contains('mobile-sheet-open') && document.activeElement.matches(" + json.dumps(selector + ' > summary') + ")")
                        open_bubble(selector)
                        swipe(selector='#mobile-detail-sheet .info-bubble-heading')
                        check(name + ' heading also supports swipe to close', "!document.getElementById('mobile-detail-sheet').open")
            browser.viewport(1360, 940)
            open_bubble('#agent-facts')
            updated = copy.deepcopy(scenario.body)
            selected = ev('liveWorkflow.selected')
            next(agent for agent in updated['agents'] if agent['id'] == selected)['title'] = 'Updated bubble fixture'
            scenario.set(updated)
            browser.wait("document.getElementById('agent-title').textContent==='Updated bubble fixture'")
            check('live poll preserves open facts', "!!document.querySelector('#agent-facts-bubble:popover-open')")
            browser.key('Escape')
            browser.wait("!document.querySelector('.info-bubble:popover-open')")
            check('Escape returns focus to facts trigger', "document.activeElement.id==='agent-facts-label' && !document.getElementById('agent-facts').open")
            open_bubble('#state-legend')
            ev("document.getElementById('agent-facts-label').focus({preventScroll:true})")
            for kind in ('keyDown', 'keyUp'):
                event = {'type': kind, 'key': 'Enter', 'code': 'Enter', 'windowsVirtualKeyCode': 13}
                if kind == 'keyDown':
                    event['text'] = '\r'
                browser.call('Input.dispatchKeyEvent', event)
            browser.wait("!!document.querySelector('#agent-facts-bubble:popover-open')")
            check('opening facts dismisses colors and syncs disclosures', "!document.getElementById('state-legend').open && document.querySelectorAll('.info-bubble:popover-open').length===1")
            click('#agent-title')
            browser.wait("!document.querySelector('.info-bubble:popover-open') && !document.getElementById('agent-facts').open")
            check('outside click closes the disclosure', "!document.getElementById('agent-facts').open")
            open_bubble('#agent-facts')
            ev("document.documentElement.dataset.appearance='light'")
            shot('bubble-facts-light.png')
            browser.key('Escape')
            for name in ('agent-workflow.html', 'agent-workflow-simplified.html', 'agent-workflow-comparison.html'):
                url = (ui.APP.parent / name).as_uri()
                navigation = browser.call('Page.navigate', {'url': url})
                if navigation.get('errorText'):
                    raise RuntimeError(f'{name}: {navigation["errorText"]}')
                browser.wait("location.href===" + json.dumps(url) + " && !!window.agentWorkflow && !!document.querySelector('.graph-node')", what=name)
                open_bubble('.workflow-options')
                check(name + ' exports working guide bubble', "!!document.querySelector('#workflow-guide-bubble:popover-open') && document.getElementById('copy-workflow').getBoundingClientRect().width>0")
                if name == 'agent-workflow.html':
                    browser.viewport(390, 600)
                    browser.wait("!!document.querySelector('.info-bubble:popover-open, #mobile-detail-sheet[open] .info-bubble')")
                    check('resizing desktop guide to mobile opens modal popup', "!!document.querySelector('#mobile-detail-sheet:modal #workflow-guide-bubble')")
                    check('long guide scrolls inside bubble with visible Close', "(()=>{const p=document.querySelector('.info-bubble-content'),r=document.querySelector('.bubble-close').getBoundingClientRect();return p.scrollHeight>p.clientHeight && getComputedStyle(p).overflowY==='auto' && r.top>0 && r.bottom<innerHeight;})()")
                    ev("document.querySelector('.info-bubble-content').scrollTop=0")
                    swipe(-120, '#mobile-detail-sheet .info-bubble-content')
                    check('swiping content scrolls without dismissing the popup', "document.getElementById('mobile-detail-sheet').open && document.querySelector('.info-bubble-content').scrollTop>0")
                    shot('bubble-guide-scroll-mobile.png')
                    ev("navigator.clipboard.writeText=async()=>{throw new Error('Denied for test')};document.getElementById('copy-workflow').click()")
                    browser.wait("document.getElementById('manual-copy').open")
                    browser.key('Escape')
                    check('closing copy fallback preserves the mobile guide popup', "!document.getElementById('manual-copy').open && !!document.querySelector('#mobile-detail-sheet:modal #workflow-guide-bubble')")
                    for kind in ('mousePressed', 'mouseReleased'):
                        browser.call('Input.dispatchMouseEvent', {'type': kind, 'x': 4, 'y': 4, 'button': 'left', 'clickCount': 1})
                    check('backdrop tap dismisses popup and unlocks the page', "!document.getElementById('mobile-detail-sheet').open && !document.documentElement.classList.contains('mobile-sheet-open') && document.activeElement.id==='workflow-guide-label'")
                    open_bubble('.workflow-options')
                    browser.viewport(1360, 940)
                    browser.wait("!document.getElementById('mobile-detail-sheet').open")
                    check('resizing to desktop closes popup and restores popover markup', "!document.getElementById('mobile-detail-sheet').open && !!document.querySelector('.workflow-options > #workflow-guide-bubble[popover]') && !document.documentElement.classList.contains('mobile-sheet-open')")
                browser.key('Escape')
                browser.viewport(1360, 940)
            check('no horizontal page overflow', 'document.documentElement.scrollWidth<=innerWidth')
            checks.append(not browser.exceptions)
            print(('PASS ' if not browser.exceptions else 'FAIL ') + 'no browser exceptions', flush=True)
        finally:
            if browser:
                browser.close()
            server.shutdown()
            server.server_close()
            thread.join(5)
    print(f'{sum(checks)}/{len(checks)} bubble checks passed')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    raise SystemExit(main())
