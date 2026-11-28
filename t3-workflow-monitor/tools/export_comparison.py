#!/usr/bin/env python3
"""Export the shared workflow diagram with before/after node comparisons."""

import base64
import copy
import difflib
import hashlib
import html
from pathlib import Path
import re
import sys

APP = Path(__file__).resolve().parents[1]
ROOT = APP.parent
sys.path.insert(0, str(APP))
from assemble import assemble_page, html_json
from catalog import Catalog, load_pack


def wording(before, after):
    a, b = re.findall(r"\s+|[^\s]+", before), re.findall(r"\s+|[^\s]+", after)
    left, right = [], []
    for tag, i, j, k, l in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        old, new = html.escape("".join(a[i:j])), html.escape("".join(b[k:l]))
        left.append(old if tag == "equal" else f"<del>{old}</del>" if old else "")
        right.append(new if tag == "equal" else f"<ins>{new}</ins>" if new else "")
    return "".join(left), "".join(right)


def block_text(block):
    kind = block["type"]
    if kind == "paragraph":
        return "".join(run["text"] for run in block["runs"])
    if kind == "code":
        return block["text"]
    if kind in {"routes", "choices", "list"}:
        return "\n\n".join(
            ((item.get("label", "") + ": ") if item.get("label") else "")
            + "\n".join(filter(None, (block_text(child) for child in item["blocks"])))
            for item in block["items"]
        )
    if kind == "references":
        return ""
    raise ValueError(f"Unsupported guidance block: {kind}")


def fields(guide):
    return [
        ("Checklist", "\n".join("• " + item for item in guide["checks"])),
        ("Guidance", "\n\n".join(filter(None, (block_text(block) for block in guide["details"])))),
        ("Copied prompt", guide["prompt"]),
    ]


def pair(before, after, *, highlight=True):
    left, right = wording(before, after) if highlight else (html.escape(before), html.escape(after))
    return (
        '<div class="comparison-pair">'
        f'<div><p class="comparison-version">Original · 1.0.0</p><div class="comparison-wording">{left}</div></div>'
        f'<div><p class="comparison-version">Simplified · 1.1.0</p><div class="comparison-wording">{right}</div></div></div>'
    )


# These captions explain the actual pack delta; the exact wording below is derived.
SUMMARIES = {
    ("main", "guide-3"): ("Skills by task category", "Skills when relevant", "Code-quality before writes; classify new features with the feature skill; unslop for prose.", "Use project conventions for routine coding. Load specialist skills only for matching work."),
    ("main", "guide-4"): ("Tool-count snapshot", "Live tool availability", "A snapshot lists 373 tools and 74 skills.", "Discover the current tool catalog and verify the access needed for the task."),
    ("main", "guide-6"): ("Direct work or delegation", "One-agent routine default", "Work directly unless delegation adds value; list provider and model routes from a snapshot.", "Use one agent for routine changes. Delegate useful independent workstreams when permitted; follow active routing."),
    ("main", "guide-9"): ("Review under instructions", "Review consequential changes", "Follow applicable review requirements; lightweight work does not automatically need delegated review.", "Explicitly review consequential authorization, data, migration and recovery changes. Keep named workflow contracts."),
    ("main", "guide-11"): ("Neon edge-case routing", "No automatic Neon slot", "Route edge-case searches to Gemini Neon when needed.", "Keep evidence-backed independent review; remove the automatic Neon routing instruction."),
    ("main", "guide-12"): ("Report confirmed defects", "Requested reports or QA", "Use bug-reporter for confirmed defects.", "Use bug-reporter for requested issue reports or tracked QA."),
    ("main", "guide-13"): ("Skill before every fix", "Follow project conventions", "Apply code-quality before permanent code writes.", "Make a focused correction using project conventions. Use the skill for dedicated review or substantial cleanup."),
    ("worker", "guide-4"): ("Skill before every write", "Follow project conventions", "Apply code-quality before permanent writes.", "Follow existing project patterns and the assigned write boundary."),
    ("tester", "guide-5"): ("Report demonstrated defects", "Requested reports or QA", "Report demonstrated defects with bug-reporter when applicable.", "Use bug-reporter for requested issue reports or tracked QA findings."),
    ("general-purpose", "guide-4"): ("Follow code-quality", "Follow project conventions", "Assigned edits follow code-quality and one-writer ownership.", "Assigned edits follow project conventions and one-writer ownership."),
}


def build():
    old = load_pack(APP / "examples/firstpick/pack.json").pack
    new = load_pack(APP / "examples/firstpick-simplified/pack.json").pack
    presentation = copy.deepcopy(new)
    comparison = {}
    originals = {workflow["id"]: workflow for workflow in old["workflows"]}
    for workflow in presentation["workflows"]:
        previous = originals[workflow["id"]]
        changed = {}
        for key, guide in workflow["guides"].items():
            before = previous["guides"][key]
            if guide == before:
                continue
            short_old, short_new, summary_old, summary_new = SUMMARIES[(workflow["id"], key)]
            sections = [pair(summary_old, summary_new, highlight=False)]
            for (label, left), (_, right) in zip(fields(before), fields(guide)):
                if left != right:
                    opened = " open" if label == "Checklist" else ""
                    sections.append(f'<details class="comparison-field"{opened}><summary>{label} · exact wording</summary>' + pair(left, right) + '</details>')
            nodes = [node for node in workflow["nodes"] if node.get("guideId") == key]
            primary = next((node for node in nodes if node["kind"] == "step"), nodes[0])
            for node in nodes:
                if node is primary and node["kind"] == "step":
                    node["caption"] = f"Changed\nBefore: {short_old}\nAfter: {short_new}"
                else:
                    node["caption"] = (node.get("caption", "") + " · Changed").strip(" ·")
            changed[key] = {"html": "".join(sections), "nodeId": primary["id"], "label": guide["displayLabel"], "title": guide["title"]}
        order = list(dict.fromkeys(node["guideId"] for node in workflow["nodes"] if node.get("guideId") in changed))
        comparison[workflow["id"]] = {"guides": changed, "order": order, "nodes": {node["id"]: node.get("guideId") for node in workflow["nodes"]}}
    page = assemble_page(Catalog([presentation], {new["id"]: new["version"]}), "firstpick@1.1.0/main").decode()
    style = (APP / "web/comparison.css").read_text()
    script = (APP / "web/comparison.js").read_text()
    if "</script" in script.lower() or "</style" in style.lower():
        raise ValueError("comparison source contains an HTML closing delimiter")
    page = page.replace("</style>", style + "\n</style>", 1)
    page = page.replace("<title>Workflow reference</title>", "<title>Workflow diagram · original vs simplified</title>")
    page = page.replace('<main id="agent-workflow"', '<main data-comparison="true" id="agent-workflow"', 1)
    page = page.replace('<h1>Agent workflows</h1>', '<h1>Agent workflow · original vs simplified</h1>', 1)
    intro = '''<section class="comparison-intro" aria-label="About this comparison">
<p>The flow is unchanged. <strong>Changed</strong> nodes show before/after notes; select a node to compare its guidance in place.</p>
<p><a href="agent-workflow.html">Original guide · 1.0.0</a> <span aria-hidden="true"> / </span> <a href="agent-workflow-simplified.html">Simplified guide · 1.1.0</a></p></section>'''
    page = page.replace('</header>', '</header>' + intro, 1)
    page = page.replace('<div class="layout"', '<nav id="comparison-jumps" aria-label="Changed steps"></nav><div class="layout"', 1)
    brief = pair(old["workflows"][0]["starterBrief"], new["workflows"][0]["starterBrief"])
    page = page.replace('<pre class="brief-preview"', '<details class="comparison-field"><summary>Compare the main-agent starter brief</summary>' + brief + '</details><pre class="brief-preview"', 1)
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    # The assembler escapes CSP quotes inside its meta attribute.
    page = page.replace("script-src ", f"script-src &#x27;sha256-{digest}&#x27; ", 1)
    extra = '<script type="application/json" id="workflow-comparison">' + html_json(comparison) + '</script><script>' + script + '</script>'
    return page.replace('</body>', extra + '</body>', 1)


if __name__ == "__main__":
    output = ROOT / "agent-workflow-comparison.html"
    output.write_text(build(), encoding="utf-8")
    print(f"Wrote {output}")
