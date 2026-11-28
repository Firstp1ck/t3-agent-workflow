"""Fixture-driven checks for the live page in headless Chromium.

Serves index.html with scripted /api/state and /api/theme responses on an
ephemeral loopback port, drives headless Chromium over the DevTools protocol
and checks selection, polling, stale recovery, injection safety and theming.
It never reads T3 data. Requires the `chromium` binary and the `websockets`
Python package; exits 2 when either is missing.

    python3 tests/verify_ui.py [--screenshots DIR]
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import shutil
import subprocess
import struct
import sys
import tempfile
import threading
import time
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:
    from websockets.sync.client import connect
except ImportError:  # pragma: no cover - environment check
    print("SKIP: the websockets package is not installed", file=sys.stderr)
    sys.exit(2)

INDEX = Path(__file__).resolve().parent.parent / "index.html"
sys.path.insert(0, str(INDEX.parent))
from monitor import INDEX_CSP  # noqa: E402

ROOT_ID = 'thread:a"b:c'
CHILD_ID = "thread:child'1 x"
GRANDCHILD_ID = "subagent:g]1"
HOSTILE_TITLE = '<img src=x onerror="window.__pwned=1">Import'


def agent(**fields):
    base = {
        "parentId": None, "title": "Untitled", "project": "Demo project", "provider": "codex",
        "providerLabel": "Codex", "model": "test-model", "role": "main", "status": "unknown",
        "runtimeStatus": "none", "currentNode": None, "currentStep": "Unknown workflow position",
        "activity": "No run recorded", "reason": None, "progress": {}, "taskPlan": [],
        "updatedAt": "2026-11-27T10:00:00Z", "evidence": "runtime only",
    }
    base.update(fields)
    return base


def fixture_agents(settled_title="Settled run", root_title=HOSTILE_TITLE, root_status="ongoing",
                   child_title="Worker child", child_status="ongoing"):
    return [
        agent(id=ROOT_ID, title=root_title, status=root_status, runtimeStatus="running",
              progress={"step-1": "finished", "step-2": "ongoing"}, currentNode="step-2",
              currentStep="[workflow:main/step-2] Read context", activity="Turn running",
              evidence="structured plan markers",
              taskPlan=[{"text": "[workflow:main/step-1] Define", "status": "completed"},
                        {"text": "[workflow:main/step-2] Read context", "status": "inProgress"}]),
        agent(id=CHILD_ID, parentId=ROOT_ID, title=child_title, role="worker", provider="claudeAgent",
              providerLabel="Claude Code", status=child_status, runtimeStatus="running",
              progress={"role-step-1": "finished"}, evidence="structured plan markers"),
        agent(id=GRANDCHILD_ID, parentId=CHILD_ID, title="Nested helper", role="mystery", provider="pi",
              providerLabel="Pi", status="unknown"),
        agent(id="thread:done", title=settled_title, provider="antigravity", providerLabel="Antigravity",
              status="finished", runtimeStatus="completed", activity="Turn completed"),
        agent(id="thread:idle", title="Idle thread", status="unknown"),
    ]


def state(agents, status="connected", error=None, revision="1", last_success="2026-11-27T10:00:01Z"):
    return {
        "schemaVersion": 1,
        "connection": {"status": status, "sampledAt": "2026-11-27T10:00:01Z",
                       "lastSuccessAt": last_success, "refreshMs": 1000, "error": error},
        "source": {"kind": "t3-v2-readonly", "version": "test", "revision": revision,
                   "truncated": True, "limits": {"roots": 80, "agents": 400}},
        "agents": agents,
    }


THEME = {
    "name": "Fixture", "appearance": "dark",
    "colors": {"canvas": "#102030", "accent": "#bd80f2", "surface": "not-a-color"},
    "background": 'data:image/png;base64,AAAA");}body{color:red',
}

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
    """Mutable response script shared with the request handler threads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.status = 200
        self.body: object = state(fixture_agents())
        self.theme: object = THEME
        self.active = 0
        self.max_active = 0
        self.requests = 0

    def set(self, body, status=200):
        with self.lock:
            self.body, self.status = body, status


def make_handler(scenario: Scenario):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):  # noqa: N802 - stdlib naming
            if self.path in ("/", "/index.html"):
                self.reply(200, INDEX.read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/theme":
                with scenario.lock:
                    theme = scenario.theme
                self.reply(200, json.dumps(theme).encode(), "application/json")
            elif self.path == "/api/state":
                with scenario.lock:
                    scenario.active += 1
                    scenario.requests += 1
                    scenario.max_active = max(scenario.max_active, scenario.active)
                    status, body = scenario.status, scenario.body
                try:
                    time.sleep(0.05)
                    self.reply(status, json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode(), "application/json")
                finally:
                    with scenario.lock:
                        scenario.active -= 1
            else:
                self.reply(404, b"{}", "application/json")

        def reply(self, status, body, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if content_type.startswith("text/html"):
                self.send_header("Content-Security-Policy", INDEX_CSP)
            self.end_headers()
            self.wfile.write(body)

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


JS_HELPERS = """
window.__t = {
  tree: () => [...document.querySelectorAll('#agent-tree button[data-agent]')],
  treeButton: id => window.__t.tree().find(b => b.dataset.agent === id),
  selected: () => document.querySelector('#agent-tree [aria-current="true"]')?.dataset.agent ?? null,
  node: id => [...document.querySelectorAll('.graph-node')].find(b => b.dataset.node === id),
  progress: id => [...document.querySelectorAll('.node-shape')].find(s => s.dataset.node === id)?.dataset.progress,
};
true
"""


def run_checks(browser: Browser, scenario: Scenario, base: str, shots: Path | None):
    results = []

    def check(name, condition):
        results.append((name, bool(condition)))
        print(("PASS " if condition else "FAIL ") + name)

    sel = json.dumps
    browser.viewport(1280, 900)
    browser.call("Page.navigate", {"url": base + "/"})
    browser.wait("document.readyState === 'complete' && document.querySelectorAll('#agent-tree button[data-agent]').length > 0", what="first render")
    browser.ev(JS_HELPERS)

    check("default selection is the working root", browser.ev("__t.selected()") == ROOT_ID)
    check("hostile title rendered as text", browser.ev("document.getElementById('selected-agent-title').textContent") == HOSTILE_TITLE)
    check("no injected element or script ran", browser.ev("document.querySelectorAll('img').length === 0 && !window.__pwned"))
    check("groups split working and settled", browser.ev("[...document.querySelectorAll('#agent-tree details[data-group]')].map(d => d.dataset.group + ':' + d.querySelector('.agent-group-count').textContent).join()") == "working:1,settled:2")
    check("main workflow has 24 nodes", browser.ev("document.querySelectorAll('.graph-node').length") == 24)
    check("marked steps are colored, others neutral", browser.ev("[__t.progress('step-1'), __t.progress('step-2'), __t.progress('step-3'), __t.progress('done')].join()") == "finished,ongoing,unknown,unknown")
    check("current node flagged", browser.ev("__t.node('step-2').dataset.current") == "true")
    check("truncation note visible", browser.ev("!document.getElementById('agent-list-note').hidden && document.getElementById('agent-list-note').textContent.includes('Partial')"))

    browser.ev(f"(() => {{ const b = document.createElement('button'); b.dataset.agent = {sel(GRANDCHILD_ID)}; document.getElementById('agent-workflow').append(b); b.click(); b.remove(); }})()")
    check("parent-first guard rejects grandchild", browser.ev("__t.selected()") == ROOT_ID)
    check("grandchild hidden before its parent is selected", browser.ev(f"!__t.treeButton({sel(GRANDCHILD_ID)})"))

    browser.ev(f"__t.treeButton({sel(CHILD_ID)}).click()")
    check("child selected after parent", browser.ev("__t.selected()") == CHILD_ID)
    check("worker workflow shown for worker child", browser.ev("document.getElementById('agent-workflow').dataset.workflow") == "worker" and browser.ev("document.querySelectorAll('.graph-node').length") == 10)
    check("child progress applied", browser.ev("__t.progress('role-step-1') + ',' + __t.progress('role-step-2')") == "finished,unknown")

    browser.ev(f"__t.treeButton({sel(GRANDCHILD_ID)}).click()")
    check("nested grandchild selectable from its parent", browser.ev("__t.selected()") == GRANDCHILD_ID)
    check("unknown role falls back to delegate", browser.ev("document.getElementById('agent-workflow').dataset.workflow") == "delegate")
    check("unknown position leaves every node neutral", browser.ev("[...document.querySelectorAll('.node-shape')].every(s => s.dataset.progress === 'unknown')"))

    browser.ev(f"[...document.querySelectorAll('#agent-breadcrumb button')].find(b => b.dataset.agent === {sel(ROOT_ID)}).click()")
    check("breadcrumb returns to the root", browser.ev("__t.selected()") == ROOT_ID)

    browser.ev("__t.node('step-6').click()")
    check("delegation bubble lists child buttons", browser.ev(f"!document.getElementById('workflow-detail').hidden && [...document.querySelectorAll('.bubble-child-list button')].some(b => b.dataset.agent === {sel(CHILD_ID)})"))
    browser.ev("document.querySelector('.bubble-agent-state').__marker = 1; document.querySelector('#agent-tree details[data-group=\"settled\"]').open = false; true")
    time.sleep(0.2)
    scenario.set(state(fixture_agents(settled_title="Settled run renamed"), revision="2"))
    browser.wait("document.querySelector('#agent-tree details[data-group=\"settled\"] .agent-name')?.textContent === 'Settled run renamed'", what="unrelated poll")
    check("open bubble survives an unrelated poll", browser.ev("!document.getElementById('workflow-detail').hidden && document.querySelector('.bubble-agent-state').__marker === 1"))
    check("collapsed group stays collapsed", browser.ev("document.querySelector('#agent-tree details[data-group=\"settled\"]').open === false"))
    check("selection stable across poll", browser.ev("__t.selected()") == ROOT_ID)
    if shots:
        browser.screenshot(shots / "ui-desktop-bubble.png")

    browser.key("Escape")
    check("Escape closes the step bubble", browser.ev("document.getElementById('workflow-detail').hidden"))

    browser.ev("document.getElementById('toggle-agent-details').click()")
    check("details show runtime facts and task plan", browser.ev("!document.getElementById('agent-details').hidden && document.getElementById('selected-agent-facts').textContent.includes('Runtime status') && document.querySelectorAll('#selected-agent-plan-list li').length === 2"))
    if shots:
        browser.screenshot(shots / "ui-desktop-details.png")
    browser.key("Escape")
    check("Escape closes agent details", browser.ev("document.getElementById('agent-details').hidden"))

    browser.ev("document.querySelector('#agent-tree details[data-group=\"settled\"]').open = true; true")
    browser.ev("__t.treeButton('thread:done').click()")
    check("finished run without markers stays neutral", browser.ev("[...document.querySelectorAll('.node-shape')].every(s => s.dataset.progress === 'unknown')"))

    count_before = browser.ev("__t.tree().length")
    scenario.set({"error": "boom"}, status=500)
    browser.wait("document.getElementById('connection-label').textContent.startsWith('Stale')", what="stale after HTTP 500")
    check("fetch failure keeps last-known agents", browser.ev("__t.tree().length") == count_before)
    scenario.set({"schemaVersion": 2, "agents": "nope"})
    time.sleep(2.5)
    check("invalid schema keeps stale state", browser.ev("document.getElementById('connection-label').textContent.startsWith('Stale') && __t.tree().length") == count_before)
    scenario.set(state(fixture_agents(), revision="3"))
    browser.wait("document.getElementById('connection-label').textContent.startsWith('Live')", timeout=20, what="recovery")
    check("polling recovers automatically", True)

    scenario.set(state([], revision="4"))
    browser.wait("document.querySelector('#agent-tree .agent-list-empty')?.textContent.startsWith('No agent threads')", what="empty state")
    check("empty state is explicit", True)
    scenario.set(state([], status="unavailable", error="Database unavailable"))
    browser.wait("document.querySelector('#agent-tree .agent-list-empty')?.textContent.startsWith('T3 data unavailable')", what="unavailable state")
    check("unavailable differs from empty", browser.ev("document.getElementById('connection-label').textContent").startswith("Unavailable"))

    check("theme canvas applied", browser.ev("getComputedStyle(document.documentElement).getPropertyValue('--background').trim()") == "#102030")
    check("invalid theme color ignored", browser.ev("document.documentElement.style.getPropertyValue('--card')") == "")
    check("unsafe background rejected", browser.ev("document.documentElement.style.getPropertyValue('--wf-backdrop')") == "")

    review_fix_checks(browser, scenario, base, check)

    scenario.set(state(fixture_agents(), revision="5"))
    browser.wait("__t.tree().length > 0", what="data after unavailable")
    browser.viewport(390, 844)
    browser.ev("scrollTo(0, 0)")
    time.sleep(0.5)
    mobile_checks(browser, scenario, check, shots)
    check("no horizontal overflow at 390px", browser.ev("document.documentElement.scrollWidth <= innerWidth"))
    if shots:
        browser.screenshot(shots / "ui-mobile.png")

    check("state polling never overlapped", scenario.max_active == 1)
    check("no uncaught page exceptions", not browser.exceptions)
    if browser.exceptions:
        print("  exceptions:", browser.exceptions)
    return results


def mobile_checks(browser, scenario, check, shots):
    browser.call("Page.navigate", {"url": browser.ev("location.origin + '/' ")})
    browser.wait("document.getElementById('connection-label').textContent.startsWith('Live')", what="mobile initial load")
    browser.ev(JS_HELPERS)
    browser.wait("!!__t.treeButton(" + json.dumps(ROOT_ID) + ")", what="mobile fixture roots")
    check("mobile opens the agent screen without an Agents accordion",
          browser.ev("document.getElementById('agent-workflow').dataset.mobileView === 'agents' && getComputedStyle(document.querySelector('#agent-list-panel > summary')).display === 'none' && document.querySelector('.monitor-workspace').offsetParent === null"))
    check("mobile navigation is visible with Agents selected",
          browser.ev("document.getElementById('mobile-agents').getAttribute('aria-current') === 'page' && document.querySelector('.mobile-navigation').getBoundingClientRect().bottom <= innerHeight"))
    check("mobile starts with settled agents visible and subagents collapsed",
          browser.ev("document.querySelector('#agent-tree details[data-group=settled]').open && document.querySelector('button[data-expand]').getAttribute('aria-expanded') === 'false'"))
    if shots:
        browser.screenshot(shots / "ui-mobile-list.png")
    browser.ev("document.querySelector('button[data-expand]').click()")
    check("expanding a mobile family stays on the list",
          browser.ev("document.getElementById('agent-workflow').dataset.mobileView === 'agents'"))
    browser.ev("__t.treeButton(" + json.dumps(ROOT_ID) + ").click()")
    check("selecting a mobile agent opens only its workflow",
          browser.ev("document.getElementById('agent-workflow').dataset.mobileView === 'workflow' && document.getElementById('agent-sidebar').offsetParent === null && document.querySelector('.monitor-workspace').offsetParent !== null"))
    if shots:
        browser.screenshot(shots / "ui-mobile-workflow.png")
    browser.ev("__t.node('step-2').scrollIntoView({block:'center'}); true")
    browser.ev("__t.node('step-2').click()")
    mobile_sheet_checks(browser, scenario, check, shots)
    browser.ev("document.getElementById('mobile-back').click()")
    check("mobile back preserves selection and closes details",
          browser.ev("document.getElementById('agent-workflow').dataset.mobileView === 'agents' && document.getElementById('workflow-detail').hidden && __t.selected() === " + json.dumps(ROOT_ID)))
    browser.ev("(() => { const b=document.querySelector('button[data-expand]'); if(b.getAttribute('aria-expanded')!=='true') b.click(); })()")
    browser.ev("__t.treeButton(" + json.dumps(CHILD_ID) + ").click()")
    check("mobile child selection opens the child workflow",
          browser.ev("document.getElementById('agent-workflow').dataset.mobileView === 'workflow' && document.getElementById('agent-workflow').dataset.workflow === 'worker' && __t.selected() === " + json.dumps(CHILD_ID)))
    browser.ev("document.getElementById('mobile-agents').click()")
    check("bottom Agents returns to the selected subagent family",
          browser.ev("document.getElementById('agent-workflow').dataset.mobileView === 'agents' && !!__t.treeButton(" + json.dumps(CHILD_ID) + ") && __t.selected() === " + json.dumps(CHILD_ID)))
    scenario.set(state(fixture_agents(child_status="blocked"), revision="mobile-poll"))
    browser.wait("__t.treeButton(" + json.dumps(CHILD_ID) + ").dataset.status === 'blocked'", what="mobile poll")
    check("polling updates the mobile list without opening the workflow",
          browser.ev("document.getElementById('agent-workflow').dataset.mobileView === 'agents' && __t.selected() === " + json.dumps(CHILD_ID)))
    browser.ev("document.getElementById('mobile-workflow').click(); document.getElementById('mode-reference').click(); true")
    check("reference workflows remain reachable on mobile",
          browser.ev("document.getElementById('agent-workflow').dataset.mobileView === 'workflow' && !document.querySelector('.workflow-library').hidden && document.querySelector('.workflow-library').offsetParent !== null"))
    browser.ev("__t.node('role-step-1').click()")
    check("reference step details also open as mobile sheets",
          browser.ev("document.getElementById('mobile-detail-sheet').matches(':modal')"))
    browser.ev("document.getElementById('close-detail').click()")
    browser.ev("document.getElementById('mobile-agents').click()")
    browser.viewport(1280, 900)
    check("desktop still shows sidebar and workflow together",
          browser.ev("getComputedStyle(document.querySelector('.mobile-navigation')).display === 'none' && document.getElementById('agent-sidebar').offsetParent !== null && document.querySelector('.monitor-workspace').offsetParent !== null"))
    browser.viewport(390, 844)


def mobile_sheet_checks(browser, scenario, check, shots):
    """Exercise the production dialog and real touch input, with fixture state only."""
    sheet = "document.getElementById('mobile-detail-sheet')"
    browser.call("Emulation.setTouchEmulationEnabled", {"enabled": True, "maxTouchPoints": 1})

    def swipe(distance, selector=".sheet-handle"):
        point = browser.ev("(() => { const r=document.querySelector(" + json.dumps(selector) + ").getBoundingClientRect(); return {x:r.x+r.width/2,y:r.y+r.height/2}; })()")
        browser.call("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
        for part in range(1, 9):
            browser.call("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": point["x"], "y": point["y"] + distance * part / 8}]})
            time.sleep(0.025)
        browser.call("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})

    check("mobile step opens a focused modal sheet within the viewport",
          browser.ev(f"{sheet}.open && {sheet}.matches(':modal') && {sheet}.contains(document.activeElement) && {sheet}.getBoundingClientRect().top >= 0 && {sheet}.getBoundingClientRect().bottom <= innerHeight && !document.getElementById('workflow-detail').hidden"))
    check("sheet locks the page and dims its backdrop",
          browser.ev(f"getComputedStyle(document.documentElement).overflow === 'hidden' && getComputedStyle({sheet},'::backdrop').backgroundColor !== 'rgba(0, 0, 0, 0)'"))
    browser.ev("document.getElementById('mobile-back').focus(); true")
    check("background controls cannot take focus while details are open",
          browser.ev(f"{sheet}.contains(document.activeElement)"))
    browser.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": 2, "y": 5, "button": "left", "clickCount": 1})
    browser.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": 2, "y": 5, "button": "left", "clickCount": 1})
    check("tapping the backdrop keeps details open", browser.ev(f"{sheet}.open"))
    swipe(20)
    check("a short drag keeps the sheet open", browser.ev(f"{sheet}.open"))
    browser.ev("document.querySelector('#detail-content details summary').click()")
    swipe(-160, '#detail-content')
    check("detail content scrolls without dismissing the sheet",
          browser.eventually(f"{sheet}.open && document.getElementById('detail-content').scrollTop > 0"))
    scenario.set(state(fixture_agents(child_title="Mobile sheet poll"), revision="sheet-poll"))
    browser.wait("document.getElementById('connection-facts').textContent.includes('sheet-poll')", what="poll with open sheet")
    check("live polling preserves the focused sheet", browser.ev(f"{sheet}.open && {sheet}.contains(document.activeElement)"))
    if shots:
        browser.screenshot(shots / "ui-mobile-sheet.png")
    browser.ev("window.__clipboardWrite = navigator.clipboard.writeText; navigator.clipboard.writeText = async () => { throw new Error('Test denied'); }; document.getElementById('copy-step').click(); true")
    browser.wait("document.getElementById('manual-copy').open", what="manual copy from modal")
    check("copy fallback opens above the sheet with selected step text",
          browser.ev(f"{sheet}.open && document.getElementById('manual-copy').contains(document.activeElement) && document.getElementById('manual-copy-text').value.includes('Read the active context')"))
    browser.key("Escape")
    check("closing manual copy keeps the step sheet focused",
          browser.ev(f"{sheet}.open && !document.getElementById('manual-copy').open && {sheet}.contains(document.activeElement)"))
    browser.ev("navigator.clipboard.writeText = window.__clipboardWrite; true")
    swipe(120)
    check("swiping down dismisses the step sheet and restores focus",
          browser.eventually(f"!{sheet}.open && document.getElementById('workflow-detail').hidden && document.activeElement === __t.node('step-2') && !document.documentElement.classList.contains('mobile-sheet-open')"))
    browser.ev("document.getElementById('toggle-agent-details').click()")
    check("agent details use the same focused sheet",
          browser.ev(f"{sheet}.open && {sheet}.contains(document.getElementById('agent-details')) && {sheet}.contains(document.activeElement)"))
    swipe(120)
    check("agent details dismiss by swipe and return to their trigger",
          browser.ev(f"!{sheet}.open && document.getElementById('agent-details').hidden && document.activeElement.id === 'toggle-agent-details'"))
    browser.ev("document.getElementById('connection-trigger').click()")
    check("connection details use the same focused sheet",
          browser.ev(f"{sheet}.open && {sheet}.contains(document.getElementById('connection-details'))"))
    swipe(120)
    check("connection details dismiss by swipe", browser.ev(f"!{sheet}.open && document.getElementById('connection-details').hidden && document.activeElement.id === 'connection-trigger'"))
    browser.ev("__t.node('step-2').click(); document.getElementById('close-detail').click(); true")
    check("Close remains available on mobile", browser.ev(f"!{sheet}.open && document.activeElement === __t.node('step-2')"))
    browser.ev("__t.node('step-2').click()")
    browser.key("Escape")
    check("Escape dismisses the modal and restores focus", browser.ev(f"!{sheet}.open && document.activeElement === __t.node('step-2')"))
    browser.ev("__t.node('step-2').click()")
    browser.viewport(1280, 900)
    check("desktop resize restores the panel to its diagram",
          browser.eventually(f"!{sheet}.open && document.getElementById('workflow-diagram').contains(document.getElementById('workflow-detail')) && document.getElementById('workflow-detail').getAttribute('role') === 'dialog'"))
    browser.ev("__t.node('step-2').click()")
    check("desktop step details remain anchored and nonmodal",
          browser.ev(f"!{sheet}.open && !document.getElementById('workflow-detail').hidden && getComputedStyle(document.getElementById('workflow-detail')).position === 'absolute'"))
    browser.viewport(390, 844)
    check("open desktop details become a modal when resized to mobile",
          browser.eventually(f"{sheet}.matches(':modal') && {sheet}.contains(document.getElementById('workflow-detail'))"))
    browser.viewport(360, 640)
    check("expanded details fit a shorter mobile viewport",
          browser.eventually(f"{sheet}.getBoundingClientRect().top >= 0 && {sheet}.getBoundingClientRect().bottom <= innerHeight && document.documentElement.scrollWidth <= innerWidth"))
    if shots:
        browser.screenshot(shots / "ui-mobile-sheet-small.png")
    browser.ev("document.getElementById('close-detail').click()")
    browser.viewport(390, 844)
    browser.call("Emulation.setTouchEmulationEnabled", {"enabled": False})


def requests_seen(scenario: Scenario) -> int:
    with scenario.lock:
        return scenario.requests


def review_fix_checks(browser: Browser, scenario: Scenario, base: str, check) -> None:
    """Focus restore, group following, hidden-page timers, initial unavailable and the theme bound."""
    sel = json.dumps
    scenario.set(state(fixture_agents(), revision="10"))
    browser.wait("document.getElementById('connection-label').textContent.startsWith('Live') && !!__t.treeButton(" + sel(ROOT_ID) + ")", what="data for focus checks")
    browser.ev(f"__t.treeButton({sel(ROOT_ID)}).click()")

    browser.ev("document.getElementById('toggle-agent-details').click()")
    browser.ev(f"[...document.querySelectorAll('#delegation-map button')].find(b => b.dataset.agent === {sel(CHILD_ID)}).focus()")
    scenario.set(state(fixture_agents(child_title="Worker child renamed"), revision="11"))
    browser.wait("[...document.querySelectorAll('#delegation-map button')].some(b => b.textContent.includes('renamed'))", what="details rebuild")
    check("details rebuild keeps focus on the child button",
          browser.ev(f"document.getElementById('delegation-map').contains(document.activeElement) && document.activeElement.dataset.agent === {sel(CHILD_ID)}"))
    browser.key("Escape")

    browser.ev("__t.node('step-6').click()")
    browser.ev(f"[...document.querySelectorAll('.bubble-child-list button')].find(b => b.dataset.agent === {sel(CHILD_ID)}).focus()")
    scenario.set(state(fixture_agents(child_title="Worker child renamed", child_status="blocked"), revision="12"))
    browser.wait("[...document.querySelectorAll('.bubble-child-list button')].some(b => b.dataset.status === 'blocked')", what="bubble rebuild")
    check("bubble rebuild keeps focus on the child button",
          browser.ev(f"document.activeElement?.closest('.bubble-child-list') !== null && document.activeElement.dataset.agent === {sel(CHILD_ID)}"))
    browser.key("Escape")

    browser.ev("document.querySelector('#agent-tree details[data-group=\"working\"] summary').focus()")
    scenario.set(state(fixture_agents(root_title="Root renamed"), revision="13"))
    browser.wait(f"__t.treeButton({sel(ROOT_ID)})?.textContent.includes('Root renamed')", what="tree rebuild")
    check("tree rebuild keeps focus on the group heading",
          browser.ev("document.activeElement?.matches('summary.agent-group-title') && document.activeElement.parentElement.dataset.group === 'working'"))

    browser.ev("document.querySelector('#agent-tree details[data-group=\"settled\"]').open = false; true")
    time.sleep(0.2)
    scenario.set(state(fixture_agents(root_title="Root renamed", root_status="finished"), revision="14"))
    check("selected root moving to a collapsed group opens it",
          browser.eventually("document.querySelector('#agent-tree details[data-group=\"settled\"]')?.open === true && __t.selected() === " + sel(ROOT_ID)))

    # Hide just after a poll completes, so the next poll's timer is certainly pending at that moment.
    polled = requests_seen(scenario)
    deadline = time.monotonic() + 5
    while requests_seen(scenario) == polled and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.15)
    browser.ev("Object.defineProperty(document, 'hidden', {configurable:true, get:() => true}); document.dispatchEvent(new Event('visibilitychange')); true")
    hidden_start = requests_seen(scenario)
    time.sleep(2.5)
    check("hidden page sends no state requests", requests_seen(scenario) == hidden_start)
    browser.ev("Object.defineProperty(document, 'hidden', {configurable:true, get:() => false}); document.dispatchEvent(new Event('visibilitychange')); document.dispatchEvent(new Event('visibilitychange')); true")
    time.sleep(0.6)
    check("showing the page resumes with exactly one poll", requests_seen(scenario) - hidden_start == 1)
    browser.ev("delete document.hidden; true")

    with scenario.lock:
        scenario.theme = dict(THEME, background=LARGE_BACKGROUND)
    check("full 6 MiB background uses a short Blob URL under production CSP",
          browser.eventually("document.documentElement.style.getPropertyValue('--wf-backdrop').startsWith('url(\"blob:')", timeout=12))
    check("full 6 MiB background decodes to image pixels",
          browser.ev("(async()=>{const value=document.documentElement.style.getPropertyValue('--wf-backdrop'); const url=value.slice(5,-2); window.__oldBackgroundUrl=url; const image=new Image(); image.src=url; await image.decode(); return image.naturalWidth===1 && image.naturalHeight===1;})()"))
    with scenario.lock:
        scenario.theme = THEME
    check("replacing a background clears its CSS value",
          browser.eventually("document.documentElement.style.getPropertyValue('--wf-backdrop') === ''", timeout=12))
    check("replacing a background revokes its old Blob URL",
          browser.ev("(async()=>{const image=new Image(); image.src=window.__oldBackgroundUrl; return image.decode().then(()=>false,()=>true);})()"))

    scenario.set(state([], status="unavailable", error="Database unavailable", last_success=None))
    browser.call("Page.navigate", {"url": base + "/"})
    browser.wait("document.querySelector('#agent-tree .agent-list-empty')?.textContent.startsWith('T3 data unavailable')", what="initial unavailable")
    browser.ev(JS_HELPERS)
    scenario.set({"error": "boom"}, status=500)
    check("initial unavailable plus fetch failure stays unavailable",
          browser.eventually("document.querySelector('#agent-tree .agent-list-empty')?.textContent.startsWith('Monitor unavailable: Monitor returned HTTP 500')")
          and browser.ev("document.getElementById('connection-label').textContent").startswith("Unavailable"))

    # Source IDs count Unicode code points, while JavaScript strings use UTF-16.
    ids = [f"thread:{i:03d}" + "\U0001f680" * 197 for i in range(400)]
    steps = [{"text": "\U0001f680" * 240, "status": "pending"} for _ in range(25)]
    maximum = [agent(id=identity, parentId=None if i == 0 else ids[0], role="main" if i == 0 else "worker",
                     status="ongoing", title="\U0001f680" * 200, taskPlan=steps)
               for i, identity in enumerate(ids)]
    scenario.set(state(maximum, revision="maximum"))
    check("maximum Unicode IDs and 400 large plans survive HTTP-to-DOM normalization",
          browser.eventually("__t.tree().length === 400 && !document.querySelector('#agent-tree .agent-list-empty')", timeout=20))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chromium", default="chromium")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if not shutil.which(args.chromium):
        print(f"SKIP: {args.chromium} not found", file=sys.stderr)
        return 2
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)

    scenario = Scenario()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(scenario))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    profile = Path(tempfile.mkdtemp(prefix="verify-ui-"))
    browser = None
    try:
        browser = Browser(args.chromium, profile)
        results = run_checks(browser, scenario, f"http://127.0.0.1:{server.server_port}", args.screenshots)
    finally:
        if browser:
            browser.close()
        server.shutdown()
        server.server_close()
        shutil.rmtree(profile, ignore_errors=True)
    failed = [name for name, ok in results if not ok]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
