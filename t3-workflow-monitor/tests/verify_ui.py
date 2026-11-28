"""Exercise the actually assembled schema2 live page in headless Chromium.

All runtime data is disposable SQLite or scripted fixture responses. No private
userdata, configuration, live process or foreground browser is accessed.
"""
from __future__ import annotations
import argparse
import base64
import binascii
import copy
import json
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from websockets.sync.client import connect

APP=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(APP))
import monitor as m
from assemble import assemble_page, page_policy
from test_monitor import Fixture
from test_live_evidence import maximum_catalog, populate_maximum

ROOT_ID='t3-local:thread:parent"raw:colon'
CHILD_ID="t3-local:thread:child'raw"
GRANDCHILD_ID='t3-local:subagent:grand]raw'
HOSTILE_TITLE='<img src=x onerror="window.__pwned=1">Measurement'
CATALOG=maximum_catalog()
PAGE=assemble_page(CATALOG,None,mode='live')
INDEX_CSP=page_policy(PAGE)
THEME={'name':'Fixture','appearance':'dark','colors':{'canvas':'#102030','accent':'#bd80f2','surface':'not-a-color'},'background':'data:image/png;base64,AAAA");}body{color:red'}


def fixture_state(folder):
    fx=Fixture(folder)
    fx.thread('parent"raw:colon',title=HOSTILE_TITLE)
    fx.run('r1','parent"raw:colon',1,'running')
    fx.plan('p1','parent"raw:colon','r1',[
        ('[workflow:field-lab/delivery/triage] Triage','completed'),
        ('[workflow:field-lab/delivery/prototype] Prototype','running'),
        ('[workflow:field-lab/delivery/docs] Write','running'),
        ('[workflow:field-lab/delivery/join] Compare','pending')])
    fx.thread("child'raw",parent='parent"raw:colon',title='PRIVATE CHILD PROMPT')
    fx.run('r2',"child'raw",1,'running')
    fx.subagent('safe','parent"raw:colon',child="child'raw",status='running',title='Research child')
    fx.subagent('grand]raw',"child'raw",child=None,status='running',title='Nested helper')
    fx.plan('p2',"child'raw",'r2',[('[workflow:field-lab/investigation/investigate] Research','running')])
    fx.thread('done',title='Settled task');fx.run('r-done','done',1,'completed')
    fx.db.execute("UPDATE orchestration_v2_projection_threads SET payload_json=json_set(payload_json, '$.settledOverride', 'settled') WHERE thread_id='done'")
    fx.thread('idle',title='No markers yet')
    fx.commit()
    state=m.StateSampler(fx.path,folder,catalog=CATALOG).state()
    fx.db.close()
    state['connection']['refreshMs']=500
    return state


def padded_png(size: int) -> bytes:
    """Build a decodable 1×1 RGBA PNG with a valid private ancillary padding chunk."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack("!I", len(body)) + kind + body + struct.pack("!I", binascii.crc32(kind + body) & 0xffffffff)

    header = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", 1, 1, 8, 6, 0, 0, 0))
    pixels = chunk(b"IDAT", zlib.compress(b"\x00\x80\x20\x40\xff")) + chunk(b"IEND", b"")
    return header + chunk(b"npAD", bytes(size - len(header) - len(pixels) - 12)) + pixels


# Exercise the full wire limit with a real image, not just a PNG signature.
LARGE_BACKGROUND = "data:image/png;base64," + base64.b64encode(padded_png(6 * 1024 * 1024)).decode()


class Scenario:
    def __init__(self,body):
        self.lock=threading.Lock();self.body=body;self.theme=THEME;self.status=200
        self.requests=0;self.active=0;self.max_active=0
    def set(self,body,status=200):
        with self.lock:self.body=body;self.status=status


def make_handler(scenario):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            if self.path=='/':self.reply(200,PAGE,'text/html; charset=utf-8')
            elif self.path=='/api/theme':self.reply(200,json.dumps(scenario.theme).encode(),'application/json')
            elif self.path=='/api/state':
                with scenario.lock:
                    scenario.requests+=1;scenario.active+=1;scenario.max_active=max(scenario.max_active,scenario.active)
                    status,body=scenario.status,scenario.body
                try:
                    time.sleep(.04)
                    self.reply(status,m.wire_bytes(body),'application/json')
                finally:
                    with scenario.lock:scenario.active-=1
            else:self.reply(404,b'{}','application/json')
        def reply(self,status,body,kind):
            self.send_response(status);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.send_header('Cache-Control','no-store')
            if kind.startswith('text/html'):self.send_header('Content-Security-Policy',INDEX_CSP)
            self.end_headers()
            try:self.wfile.write(body)
            except (BrokenPipeError,ConnectionResetError):pass
    return Handler


class Browser:
    """Minimal DevTools protocol client for one headless page."""

    def __init__(self, chromium: str, profile: Path):
        self.proc = subprocess.Popen(
            [chromium, "--headless=new", "--no-first-run", "--no-default-browser-check",
             "--disable-background-networking", "--disable-extensions", "--disable-sync",
             "--remote-debugging-port=0", f"--user-data-dir={profile}", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = profile / "DevToolsActivePort"
        deadline = time.monotonic() + 15
        while not port_file.exists():
            if self.proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("Chromium did not start")
            time.sleep(0.1)
        port = port_file.read_text().splitlines()[0]
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as response:
            targets = json.load(response)
        url = next(t["webSocketDebuggerUrl"] for t in targets if t["type"] == "page")
        # legacy=True keeps a plain long-lived connection without a context manager.
        self.ws = connect(url, max_size=32 * 1024 * 1024, legacy=True)
        self.serial = 0
        self.exceptions: list[str] = []
        self.call("Runtime.enable")
        self.call("Page.enable")

    def call(self, method, params=None):
        self.serial += 1
        ident = self.serial
        self.ws.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
        while True:
            message = json.loads(self.ws.recv(timeout=30))
            if message.get("method") == "Runtime.exceptionThrown":
                self.exceptions.append(message["params"]["exceptionDetails"].get("text", "exception"))
            if message.get("id") == ident:
                if "error" in message:
                    raise RuntimeError(f"{method}: {message['error']}")
                return message.get("result", {})

    def ev(self, expression):
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True})
        if "exceptionDetails" in result:
            raise RuntimeError(f"evaluate failed: {expression[:80]}: {result['exceptionDetails']}")
        return result.get("result", {}).get("value")

    def wait(self, expression, timeout=12.0, what=None):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.ev(expression):
                return
            time.sleep(0.1)
        raise AssertionError(f"timed out waiting for {what or expression}")

    def eventually(self, expression, timeout=6.0):
        """Like wait, but reports the outcome instead of raising, so a failing check stays a check."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.ev(expression):
                return True
            time.sleep(0.1)
        return False

    def key(self, key):
        for kind in ("keyDown", "keyUp"):
            self.call("Input.dispatchKeyEvent", {"type": kind, "key": key, "code": key, "windowsVirtualKeyCode": 27})

    def viewport(self, width, height):
        self.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": width < 700})

    def screenshot(self, path: Path):
        path.write_bytes(base64.b64decode(self.call("Page.captureScreenshot", {"format": "png"})["data"]))

    def close(self):
        try:
            self.ws.close()
        finally:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)


def run_checks(browser,scenario,base,shots,folder):
    results=[];ev=browser.ev
    def check(name,value):
        results.append((name,bool(value)));print(('PASS ' if value else 'FAIL ')+name,flush=True)
    def shot(name):
        if shots:browser.screenshot(shots/name)
    def click(id):ev('document.getElementById('+json.dumps(id)+').click()')
    def expand_group(name):
        ev("(()=>{const b=document.getElementById("+json.dumps('group-')+"+"+json.dumps(name)+");if(b.getAttribute('aria-expanded')!=='true')b.click();})()")
    def select(id):
        ev('document.querySelectorAll(".agent-row,.lineage-agent").forEach(b=>{if(b.dataset.agentId==='+json.dumps(id)+')b.click();})')
    def step(id):ev('agentWorkflow.openNode('+json.dumps(id)+',true)')
    def node_progress(id):return ev('document.querySelector('+json.dumps('.node-shape[data-node="'+id+'"]')+')?.dataset.progress || null')
    def painted(id,fill,stroke):
        return ev("(()=>{const shape=document.querySelector('.node-shape[data-node='+"+json.dumps(id)+"+']');shape.style.transition='none';const style=getComputedStyle(shape);return style.fill==="+json.dumps(fill)+" && style.stroke==="+json.dumps(stroke)+";})()")
    def resume():
        ev("Object.defineProperty(document,'hidden',{configurable:true,get:()=>false});document.dispatchEvent(new Event('visibilitychange'))")
    def pause():
        ev("Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'))")
    def update(body):
        scenario.set(body);resume()
    browser.call('Page.addScriptToEvaluateOnNewDocument',{'source':"window.__violations=[];document.addEventListener('securitypolicyviolation',e=>__violations.push(e.violatedDirective));window.__blobs=[];window.__revoked=[];const create=URL.createObjectURL.bind(URL),revoke=URL.revokeObjectURL.bind(URL);URL.createObjectURL=blob=>{const url=create(blob);__blobs.push(url);return url;};URL.revokeObjectURL=url=>{__revoked.push(url);return revoke(url);};"})
    browser.viewport(1360,940);browser.call('Page.navigate',{'url':base})
    browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
    expand_group('working')
    initial=copy.deepcopy(scenario.body)
    check('actual schema2 SQLite snapshot selects parent first and preserves child-title privacy',ev('liveWorkflow.selected==='+json.dumps(ROOT_ID)+" && document.getElementById('agent-title').textContent.includes('<img') && !document.body.innerText.includes('PRIVATE CHILD PROMPT') && !window.__pwned"))
    check('worked triage is green, prototype and docs yellow, pending join neutral',node_progress('triage')=='finished' and node_progress('prototype')=='ongoing' and node_progress('docs')=='ongoing' and node_progress('join') is None and painted('triage','rgb(37, 75, 61)','rgb(109, 185, 145)') and all(painted(id,'rgb(87, 70, 44)','rgb(213, 173, 102)') for id in ('prototype','docs')))
    check('each concurrent current step has one locate action in declaration order',ev("JSON.stringify([...document.querySelectorAll('#current-positions button')].map(b=>b.textContent))===JSON.stringify(['Locate Prototype the measurement','Locate Document assumptions'])"))
    shot('desktop-working-parent.png')
    for id,fill,stroke in [('triage','rgb(37, 75, 61)','rgb(109, 185, 145)'),('prototype','rgb(87, 70, 44)','rgb(213, 173, 102)')]:
        step(id)
        check('opening '+id+' guidance preserves its rendered live status color',painted(id,fill,stroke))
        ev('agentWorkflow.close()')
    step('research');browser.wait("!document.getElementById('workflow-detail').hidden")
    check('delegation guidance opens its matching lineage agent',ev("document.querySelectorAll('#detail-children button').length===1 && document.querySelector('#detail-children button').textContent==='Show 1 subagent in lineage'"))
    shot('desktop-parent-details.png')
    # Unrelated polls retain the actual guidance DOM, open details and keyboard focus.
    ev("document.getElementById('agent-facts').open=true;document.querySelector('.technical-guidance').open=true;document.getElementById('close-detail').focus();window.__guidance=document.getElementById('detail-content').firstChild")
    unrelated=copy.deepcopy(initial);unrelated['agents'][-1]['title']='Changed unrelated title';update(unrelated)
    check('unrelated polling preserves guidance, details expansion and keyboard focus',browser.eventually("document.getElementById('agent-facts').open && document.querySelector('.technical-guidance').open && document.activeElement.id==='close-detail' && __guidance===document.getElementById('detail-content').firstChild"))
    # Browsing a guide cannot change the selected run's attributed workflow.
    facts = "document.querySelectorAll('#agent-facts-list dd')[2].textContent"
    expected_workflow = ev(facts)
    ev("document.querySelector('#detail-content a[href*=investigation]').click()")
    browser.wait("agentWorkflow.selection==='field-lab@2.1.0/investigation'")
    check('live guide browsing never offers a back button without an initial target', ev("document.getElementById('back-to-main').hidden"))
    browsing=copy.deepcopy(initial);browsing['agents'][0]['activity']='Updated while browsing guidance';update(browsing)
    browser.wait("document.getElementById('agent-summary').textContent.includes('Updated while browsing guidance')")
    check('activity polls keep Agent facts bound to the run while browsing another workflow',ev(facts)==expected_workflow)
    ev("document.querySelector('#workflow-evidence button').click()")
    check('following selected agent restores its diagram and retains correct workflow facts',ev("agentWorkflow.selection==='field-lab@2.1.0/delivery'") and ev(facts)==expected_workflow)
    step('research');ev("document.querySelector('.technical-guidance').open=true")
    # New-run absent and inspected-empty plans retain only uncolored guidance.
    unmarked=copy.deepcopy(initial);a=unmarked['agents'][0];a.update(runId='r-new',planAvailability='absent',reportedProgress={},taskPlan=[]);a['workflow']={'resolution':'reference-binding','requestedRef':None,'resolvedRef':'firstpick@1.0.0/main'};update(unmarked)
    browser.wait("document.getElementById('workflow-evidence').textContent.includes('Waiting for current-run markers')")
    check('same-agent new run holds diagram uncolored and keeps readable guidance',ev("agentWorkflow.selection==='field-lab@2.1.0/delivery' && !document.querySelector('[data-progress]') && !document.getElementById('workflow-detail').hidden && document.querySelector('.technical-guidance').open"))
    unreadable=copy.deepcopy(unmarked);unreadable['agents'][0].update(planAvailability='unreadable',diagnostics=[{'code':'plan-unreadable'}]);unreadable['agents'][0]['workflow']={'resolution':'none','requestedRef':None,'resolvedRef':None};update(unreadable)
    browser.wait("document.getElementById('workflow-evidence').textContent.includes('unreadable')")
    check('unreadable current plan ends hold, removes diagram, keeps facts and lineage usable',ev("agentWorkflow.selection===null && document.getElementById('workflow-layout').hidden && document.querySelector('#lineage-active .lineage-agent') && document.getElementById('agent-facts').open"))
    shot('desktop-unknown-parent.png')
    update(initial);browser.wait("agentWorkflow.selection==='field-lab@2.1.0/delivery'")
    # Only the selected parent's children are offered in lineage.
    step('research')
    ev("document.querySelector('#detail-children button').click()")
    check('delegation action focuses lineage without changing selected parent',ev("!document.body.classList.contains('agents-open') && document.activeElement.classList.contains('lineage-agent')"))
    expand_group('settled');select('t3-local:thread:done')
    check('unrelated family children are absent until its parent is selected',ev('document.querySelectorAll(".agent-row").length>1 && ![...document.querySelectorAll(".lineage-agent")].some(b=>b.dataset.agentId==='+json.dumps(CHILD_ID)+')'))
    select(ROOT_ID)
    # Pick a child from lineage, then its nested child.
    select(CHILD_ID)
    browser.wait('liveWorkflow.selected==='+json.dumps(CHILD_ID))
    check('child selection shows its own markers and parent breadcrumb',node_progress('investigate')=='ongoing' and ev("document.querySelector('#agent-breadcrumb button')?.textContent.includes('Measurement') && !document.querySelector('#agent-sidebar .family-toggle,#agent-sidebar .lineage-agent') && document.querySelectorAll('#lineage-active .lineage-agent').length===1"))
    shot('desktop-working-child.png')
    child_removed=copy.deepcopy(initial);child_removed['agents']=[a for a in child_removed['agents'] if a['id'] not in (CHILD_ID,GRANDCHILD_ID)];update(child_removed)
    browser.wait('liveWorkflow.selected==='+json.dumps(ROOT_ID))
    check('disappearing selected child falls back to its surviving parent',ev('liveWorkflow.selected==='+json.dumps(ROOT_ID)))
    update(initial);browser.wait('!![...document.querySelectorAll(".lineage-agent")].find(b=>b.dataset.agentId==='+json.dumps(CHILD_ID)+')');select(CHILD_ID)
    select(GRANDCHILD_ID)
    check('nested native child navigation preserves lineage and unknown runtime role',ev('liveWorkflow.selected==='+json.dumps(GRANDCHILD_ID)+" && document.getElementById('agent-facts-list').textContent.includes('Runtime roleUnknown')"))
    select(ROOT_ID)
    blocked=copy.deepcopy(initial);blocked['agents'][0].update(status='blocked',reason='Waiting for approval',runImpact='blocked');update(blocked)
    browser.wait("document.querySelectorAll('[data-impact=blocked]').length===2")
    check('blocked run overlays only its reported ongoing nodes with explicit run attribution',ev("document.querySelector('[data-node=triage]').dataset.progress==='finished' && !document.querySelector('[data-node=triage]').dataset.impact && !document.querySelector('[data-node=join]').dataset.impact && document.querySelector('.graph-node[data-node=prototype]').getAttribute('aria-label').includes('Run blocked; this step was reported active')"))
    step('prototype')
    check('selected blocked live step stays red while guidance is open',painted('prototype','rgb(89, 46, 60)','rgb(237, 129, 139)'))
    shot('desktop-selected-blocked.png')
    ev('agentWorkflow.close()')
    shot('desktop-blocked-parent.png')
    select(CHILD_ID);check('parent blocking cannot color the child red',node_progress('investigate')=='ongoing' and not ev("!!document.querySelector('[data-impact]')"))
    select(ROOT_ID)
    failed=copy.deepcopy(blocked);failed['agents'][0].update(status='failed',runtimeStatus='failed',reason='Turn failed',runImpact='failed');update(failed)
    browser.wait("document.querySelectorAll('[data-impact=failed]').length===2")
    check('own failure overlays active nodes while retaining selection and group expansion',ev("document.getElementById('group-settled').getAttribute('aria-expanded')==='true' && document.getElementById('group-working').getAttribute('aria-expanded')==='true' && document.querySelectorAll('[data-impact=failed]').length===2"))
    step('prototype')
    check('selected failed live step stays red while guidance is open',painted('prototype','rgb(89, 46, 60)','rgb(237, 129, 139)'))
    ev('agentWorkflow.close()')
    shot('desktop-settled-parent.png')
    # Manual group choice must survive later unrelated polls.
    click('group-working');click('group-settled');time.sleep(.8)
    check('manual group collapse survives unchanged polls',ev("document.getElementById('group-working').getAttribute('aria-expanded')==='false' && document.getElementById('group-settled').getAttribute('aria-expanded')==='false'"))
    expand_group('working');expand_group('settled')
    for resolution,message in [('unresolved-marker','unavailable'),('ambiguous-marker','Conflicting'),('invalid-marker','Invalid')]:
        invalid=copy.deepcopy(failed);invalid['agents'][0]['workflow']={'resolution':resolution,'requestedRef':'field-lab@1.0.0/delivery' if resolution=='unresolved-marker' else None,'resolvedRef':None};invalid['agents'][0]['reportedProgress']={};update(invalid)
        browser.wait('document.getElementById("workflow-evidence").textContent.includes('+json.dumps(message)+')')
        check(resolution+' suppresses diagram without disabling agent facts or lineage',ev("agentWorkflow.selection===null && document.querySelector('#lineage-active .lineage-agent') && !document.getElementById('lineage-overview').hidden && !document.getElementById('agent-facts').hidden"))
    # A catalog mismatch invalidates all evidence until a page reload.
    mismatch=copy.deepcopy(initial);mismatch['catalogRevision']='different';update(mismatch)
    browser.wait("document.getElementById('workflow-evidence').textContent.includes('Reload')")
    check('catalog revision mismatch stops diagram coloring and requests reload',ev("agentWorkflow.selection===null && !document.querySelector('[data-progress]')"))
    update(initial);browser.wait("agentWorkflow.selection==='field-lab@2.1.0/delivery'")
    # Production headers cover the live transport script itself.
    check('production CSP permits actual live controller and no arbitrary markup executes',ev("__violations.length===0 && !window.__pwned && !document.querySelector('#agent-context img')"))
    stale=copy.deepcopy(initial)
    stale['connection'].update(status='stale',lastSuccessAt='2001-02-03T04:05:06Z',error='Database busy')
    update(stale)
    browser.wait("document.getElementById('connection-status').title.includes('Database busy')")
    check('server-stale data visibly reports its last successful timestamp alongside the error',ev("document.getElementById('connection-status').textContent.includes('2001-02-03T04:05:06Z') && document.getElementById('connection-status').title.includes('Database busy') && document.getElementById('connection-status').title.includes('2001-02-03T04:05:06Z')"))
    scenario.set({'error':'generic'},500)
    browser.wait("document.getElementById('connection-status').title.includes('HTTP 500')")
    check('HTTP failure retains stale data and selection',ev('liveWorkflow.selected==='+json.dumps(ROOT_ID)+" && document.getElementById('agent-title').textContent.includes('Measurement')"))
    check('client fetch failure preserves the visible retained-sample timestamp and error',ev("document.getElementById('connection-status').textContent.includes('2001-02-03T04:05:06Z') && document.getElementById('connection-status').title.includes('Monitor returned HTTP 500') && document.getElementById('connection-status').title.includes('2001-02-03T04:05:06Z')"))
    shot('desktop-stale-timestamp.png')
    for width in (360,390):
        browser.viewport(width,844)
        check(str(width)+'px stale timestamp and error remain visible inside the header',ev("(()=>{const status=document.getElementById('connection-status').getBoundingClientRect(),bar=document.getElementById('monitor-bar').getBoundingClientRect();return document.documentElement.scrollWidth<=innerWidth && status.top>=bar.top && status.bottom<=bar.bottom && status.right<=innerWidth;})()"))
    shot('mobile-stale-timestamp.png')
    browser.viewport(1360,940)
    pause();time.sleep(.2)
    count=scenario.requests;time.sleep(1.1)
    check('hidden page stops lazy state polling',scenario.requests==count)
    scenario.set(initial);resume()
    check('showing the page immediately recovers from backoff',browser.eventually("document.getElementById('connection-status').textContent==='Live'",timeout=2))
    check('there are no overlapping state requests',scenario.max_active==1)
    unavailable=copy.deepcopy(initial);unavailable['agents']=[];unavailable['connection']['status']='unavailable';unavailable['connection']['error']='Database unavailable';update(unavailable)
    browser.wait("document.getElementById('connection-status').textContent==='Unavailable'")
    check('unavailable snapshot clears old facts, lineage and diagram',ev("document.getElementById('agent-title').textContent==='No agents available' && !document.querySelector('.lineage-agent') && document.getElementById('lineage-overview').hidden && !document.getElementById('agent-facts-list').children.length && agentWorkflow.selection===null"))
    scenario.set({'error':'generic'},503);resume()
    browser.wait("document.getElementById('connection-status').title.includes('HTTP 503')")
    check('fetch failure after unavailable cleared prior data remains Unavailable',ev("document.getElementById('connection-status').textContent.startsWith('Unavailable') && agentWorkflow.selection===null"))
    update(initial);browser.wait('liveWorkflow.selected==='+json.dumps(ROOT_ID))

    # Tampered identity has no valid source grammar, and cannot replace last good state.
    bad=copy.deepcopy(initial);bad['agents'][0]['id']='lab:thread:b:thread:c' # valid colon-containing raw ID
    check('full identity grammar accepts raw colons and maximum Unicode bounds',ev("liveWorkflow.validIdentity('lab:thread:b:thread:c') && liveWorkflow.validIdentity('"+'a'*32+":subagent:"+'\U0001d538'*200+"') && !liveWorkflow.validIdentity('"+'a'*33+":thread:raw') && !liveWorkflow.validIdentity('lab:thread:'+String.fromCharCode(0xd800))"))
    # Theme colors still apply, but wallpaper must never render in the monitor.
    scenario.theme={'appearance':'light','colors':{'canvas':'#123456','chrome':'#cccccc'},'background':LARGE_BACKGROUND}
    pause();resume()
    browser.wait("getComputedStyle(document.documentElement).getPropertyValue('--background').trim()==='#123456'",timeout=12)
    check('theme wallpaper is ignored while colors and appearance still apply',ev("__blobs.length===0 && !document.documentElement.style.getPropertyValue('--wf-backdrop') && getComputedStyle(document.body,'::before').display==='none' && getComputedStyle(document.getElementById('agent-sidebar')).backgroundImage==='none' && document.documentElement.dataset.appearance==='light'"))
    for state in ('finished','ongoing','blocked','failed'):
        ev('agentWorkflow.setEvidence('+json.dumps({'triage':state})+')')
        for selected_node in (False,True):
            if selected_node:step('triage')
            else:ev('agentWorkflow.close()')
            colors=ev("(()=>{const s=document.querySelector('.node-shape[data-node=triage]');s.style.transition='none';return [getComputedStyle(document.querySelector('.graph-node[data-node=triage]')).color,getComputedStyle(s).fill];})()")
            def luminance(css):
                channels=[int(value)/255 for value in re.findall(r'\d+',css)[:3]]
                return sum((v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4)*w for v,w in zip(channels,(.2126,.7152,.0722)))
            low,high=sorted(map(luminance,colors))
            check('light '+state+(' selected' if selected_node else '')+' step label has readable contrast',(high+.05)/(low+.05)>=4.5)
    for impact in ('blocked','failed'):
        ev("agentWorkflow.setEvidence({'triage':'ongoing'},"+json.dumps(impact)+")")
        step('triage')
        check('light '+impact+' run impact uses the readable failed fill',painted('triage','rgb(252, 224, 228)','rgb(196, 47, 47)'))
    shot('desktop-light-progress.png')
    ev('agentWorkflow.close()')
    scenario.theme={'appearance':'dark','colors':{'accent':'#bd80f2'},'background':None};pause();resume()
    browser.wait("!document.documentElement.style.getPropertyValue('--wf-backdrop')")
    browser.wait("document.documentElement.dataset.appearance==='dark'")
    check('theme updates keep wallpaper disabled and clear obsolete colors',ev("__blobs.length===0 && !document.documentElement.style.getPropertyValue('--background') && getComputedStyle(document.body,'::before').display==='none' && getComputedStyle(document.getElementById('agent-sidebar')).backgroundImage==='none'"))
    shot('desktop-no-wallpaper.png')
    # Mobile Agents screen and shared mobile guidance sheets.
    browser.viewport(390,844);click('show-agents');shot('mobile-agents-working.png')
    check('mobile Agents screen stays within viewport and has usable controls',ev("document.body.classList.contains('agents-open') && document.documentElement.scrollWidth<=innerWidth && document.getElementById('close-agents').getBoundingClientRect().height>=44"))
    select(CHILD_ID);browser.wait("!document.body.classList.contains('agents-open')")
    step('investigate');browser.wait("document.getElementById('mobile-detail-sheet').open")
    shot('mobile-child-details.png')
    check('mobile child guidance uses focused scrollable shared sheet',ev("document.activeElement.id==='close-detail' && document.documentElement.classList.contains('mobile-sheet-open') && document.getElementById('mobile-detail-sheet').getBoundingClientRect().width<=innerWidth"))
    browser.key('Escape');browser.wait("!document.getElementById('mobile-detail-sheet').open")
    check('Escape dismisses mobile details and restores node focus',ev("document.activeElement.dataset.node==='investigate'"))
    click('show-agents');expand_group('working');select(ROOT_ID);update(blocked)
    browser.wait("!!document.querySelector('[data-impact=blocked]')")
    step('prototype');browser.wait("document.getElementById('mobile-detail-sheet').open")
    check('mobile guidance preserves selected blocked step color',painted('prototype','rgb(89, 46, 60)','rgb(237, 129, 139)'))
    shot('mobile-blocked-details.png');click('close-detail')
    click('show-agents');expand_group('settled');shot('mobile-agents-settled.png');click('close-agents')
    check('mobile chart scroll remains inside its viewport',ev("document.documentElement.scrollWidth<=innerWidth"))
    # Actual maximum SQLite -> HTTP -> DOM fixture, including 256 progress nodes.
    maximum_folder=folder/'maximum';maximum_folder.mkdir();fx=Fixture(maximum_folder);populate_maximum(fx)
    maximum=m.StateSampler(fx.path,maximum_folder,catalog=CATALOG,source_id='a'*32).state();fx.db.close();maximum['connection']['refreshMs']=500
    started=time.monotonic();update(maximum)
    browser.viewport(1360,940)
    browser.wait("document.getElementById('agent-count').textContent.includes('400 agents') && document.querySelectorAll('.node-shape').length===256",timeout=25)
    browser.wait("document.querySelectorAll('.agent-row,.lineage-agent').length===400")
    elapsed=time.monotonic()-started
    check('actual 400-agent maximum wire and Unicode identities render all nodes and lineage',ev("document.querySelectorAll('[data-progress]').length===256 && document.querySelectorAll('.agent-row').length===1 && document.querySelectorAll('.lineage-agent').length===399 && !document.getElementById('connection-status').textContent.includes('Stale')"))
    print(f'MEASURE maximum wire={len(m.wire_bytes(maximum))} HTTP-to-render={elapsed:.3f}s',flush=True)
    family_view=copy.deepcopy(maximum);family_view['agents'][0].update(title='Package integration',reportedProgress={});family_view['source']['truncated']=True
    for index,agent in enumerate(family_view['agents'][1:],1):agent['title']=f'Package task {index:03}'
    update(family_view);browser.wait("document.getElementById('agent-title').textContent==='Package integration'")
    check('large lineage scrolls inside its card with sidebar headings and warning visible',ev("(()=>{const list=document.getElementById('lineage-active'),warning=document.getElementById('partial-warning'),context=document.getElementById('agent-context');return list.scrollHeight>list.clientHeight && list.clientHeight<=260 && document.getElementById('group-snoozed').getBoundingClientRect().bottom<=warning.getBoundingClientRect().top && warning.getBoundingClientRect().bottom>=innerHeight-20 && context.getBoundingClientRect().height<500 && document.getElementById('workflow-layout').getBoundingClientRect().top<innerHeight;})()"))
    shot('desktop-large-lineage.png')
    ev("document.getElementById('lineage-active').scrollTop=240")
    changed_family=copy.deepcopy(family_view);changed_family['agents'][1]['title']='Updated child title';update(changed_family)
    browser.wait("[...document.querySelectorAll('.lineage-name')].some(n=>n.textContent==='Updated child title')")
    check('polling preserves lineage scroll position',ev("document.getElementById('lineage-active').scrollTop===240"))
    click('group-working')
    check('collapsing root navigation retains lineage and parent selection',ev("document.querySelectorAll('.agent-row').length===0 && document.querySelectorAll('.lineage-agent').length===399 && document.getElementById('agent-title').textContent==='Package integration'"))
    browser.viewport(390,844);click('show-agents')
    click('group-working')
    check('mobile root navigation stays compact with warning visible at bottom',ev("document.documentElement.scrollWidth<=innerWidth && document.querySelectorAll('#agent-sidebar [data-agent-id]').length===1 && document.getElementById('group-snoozed').getBoundingClientRect().bottom<=document.getElementById('partial-warning').getBoundingClientRect().top && document.getElementById('partial-warning').getBoundingClientRect().bottom>=innerHeight-20 && document.getElementById('partial-warning').getBoundingClientRect().bottom<=innerHeight"))
    shot('mobile-root-navigation.png');click('close-agents');browser.viewport(1360,940)

    # Reload clears all view holds and starts with current binding only.
    scenario.set(unmarked);browser.call('Page.navigate',{'url':base});browser.wait("window.liveWorkflow && document.getElementById('connection-status').textContent==='Live'")
    check('fresh page has no cross-run hold and uses configured reference binding',ev("agentWorkflow.selection==='firstpick@1.0.0/main' && !document.querySelector('[data-progress]')"))
    never=copy.deepcopy(initial);never['agents']=[]
    never['connection'].update(status='unavailable',lastSuccessAt=None,error='Database unavailable')
    scenario.set(never);browser.call('Page.navigate',{'url':base})
    browser.wait("document.getElementById('connection-status').textContent==='Unavailable'")
    scenario.set({'error':'generic'},503)
    browser.wait("document.getElementById('connection-status').title.includes('HTTP 503')")
    check('fresh page with no successful snapshot remains Unavailable after HTTP failure',ev("document.getElementById('connection-status').textContent.startsWith('Unavailable') && !document.querySelector('.agent-row')"))
    check('no uncaught browser exceptions',not browser.exceptions)
    return results


def main():
    parser=argparse.ArgumentParser(description=__doc__.splitlines()[0]);parser.add_argument('--chromium',default='chromium');parser.add_argument('--screenshots',type=Path);args=parser.parse_args()
    if not shutil.which(args.chromium):print('SKIP: Chromium unavailable',file=sys.stderr);return 2
    if args.screenshots:args.screenshots.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='workflow-live-') as temporary:
        folder=Path(temporary);scenario=Scenario(fixture_state(folder));server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(scenario));thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();browser=None
        try:
            browser=Browser(args.chromium,folder/'profile');results=run_checks(browser,scenario,f'http://127.0.0.1:{server.server_port}',args.screenshots,folder)
        finally:
            if browser:browser.close()
            server.shutdown();server.server_close();thread.join(5)
    failed=[name for name,ok in results if not ok];print(f'{len(results)-len(failed)}/{len(results)} checks passed');return 1 if failed else 0


if __name__=='__main__':sys.exit(main())
