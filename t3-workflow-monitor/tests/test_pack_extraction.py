"""Compare pack content to both independently retained historical HTMLs, not pack snapshots.

Node is used only to decode trusted, saved JS literals and run the old checklist
formatter. No page, browser, service, private runtime data or extractor is used.
"""

from __future__ import annotations

from html.parser import HTMLParser
import hashlib
import json
from pathlib import Path
import re
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
PACK = ROOT / "t3-workflow-monitor/examples/firstpick/pack.json"


class OracleHTML(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.templates = []
        self.anchors = []
        self.current = None
        self.anchor = None
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "template":
            self.current = []
            self.templates.append(self.current)
        if tag in ("p", "li", "dt", "dd", "pre") and self.current is not None:
            self.current.append(" ")
        if tag == "a":
            self.anchor = {"href": attrs["href"], "text": []}
            self.anchors.append(self.anchor)

    def handle_endtag(self, tag):
        if tag in ("p", "li", "dt", "dd", "pre") and self.current is not None:
            self.current.append(" ")
        if tag == "template":
            self.current = None
        if tag == "a":
            self.anchor = None

    def handle_data(self, data):
        if self.current is not None:
            self.current.append(data)
        if self.anchor is not None:
            self.anchor["text"].append(data)


def normalize(text):
    return re.sub(r"\s+", " ", text).strip()


def block_text(blocks, references):
    text = []
    for block in blocks:
        kind = block["type"]
        if kind == "paragraph":
            text.append("".join(run["text"] for run in block["runs"]))
        elif kind == "code":
            text.append(block["text"])
        elif kind == "references":
            text.append(block.get("title", ""))
            for ref_id in block["refIds"]:
                ref = references[ref_id]
                text.append(ref["label"] + " " + ref.get("description", ""))
        else:
            for item in block["items"]:
                text.append(item.get("label", ""))
                text.append(block_text(item["blocks"], references))
    return " ".join(text)


def pack_markdown(workflow):
    sections = []
    for section in workflow["checklistSections"]:
        parts = ["# " + section["title"]]
        if section.get("introduction"):
            parts.append(section["introduction"])
        for guide_id in section["guideIds"]:
            guide = workflow["guides"][guide_id]
            parts.append(
                "## "
                + guide["displayLabel"]
                + ". "
                + guide["title"]
                + "\n\n"
                + guide["takeaway"]
                + "\n\n"
                + "\n".join("- [ ] " + check for check in guide["checks"])
                + "\n\nLeave with: "
                + guide["output"]
            )
        sections.append("\n\n".join(parts))
    return "\n\n".join(sections)


# These expressions are limited to the known saved source constants/functions.
# The extraction helper's tokenizer and rich-content conversion are not reused.
DECODE_ORACLE = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const literal = name => source.match(new RegExp('const ' + name + ' = ([\\s\\S]*?);\\n'))[1];
const guides = vm.runInNewContext('(' + literal('mainGuides') + ')');
const nodes = vm.runInNewContext('(' + literal('mainNodes') + ')');
const brief = vm.runInNewContext(literal('mainStarterBrief'));
const roles = JSON.parse(source.match(/<script type="application\/json" id="subagent-workflows-data">([\s\S]*?)<\/script>/)[1]);
const functions = source.slice(source.indexOf('  function stepNumber('), source.indexOf('  async function copyText('));
const context = vm.createContext({guides, activeWorkflow:null});
vm.runInContext(functions, context);
const markdown = [vm.runInContext('workflowMarkdown()', context)];
for (const role of roles) {
  context.guides = role.guides;
  context.activeWorkflow = role;
  markdown.push(vm.runInContext('workflowMarkdown()', context));
}
const runtimeToolNote = vm.runInNewContext(source.match(/toolNote.textContent = ('.*?');/)[1]);
process.stdout.write(JSON.stringify({guides, nodes, brief, roles, markdown, runtimeToolNote}));
"""


class ExtractionPreservationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pack = json.loads(PACK.read_text())
        cls.oracles = []
        for path in (
            ROOT / "t3-workflow-monitor/tests/packs/oracles/reference-original.html",
            ROOT / "t3-workflow-monitor/tests/packs/oracles/live-original.html",
        ):
            provenance = json.loads((path.parent / "provenance.json").read_text())
            expected = {
                "reference-original.html": "1cae4f9347bf44473cbcc31f332b5b3a9017b9482e8520ac61326b34eb6c1295",
                "live-original.html": "aec989e6eae62bd0e6194e1662b64015d040fe94689ce0a2878f8e5695b2d367",
            }[path.name]
            if provenance[path.name]["sha256"] != expected or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise AssertionError(f"Historical oracle provenance changed: {path.name}")
            output = subprocess.run(
                ["node", "-e", DECODE_ORACLE, str(path)],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
            cls.oracles.append(
                (path.name, json.loads(output.stdout), OracleHTML(path.read_text()))
            )

    def test_inventory_is_complete(self):
        workflows = self.pack["workflows"]
        self.assertEqual(len(workflows), 12)
        self.assertEqual(sum(len(w["nodes"]) for w in workflows), 134)
        self.assertEqual(len(workflows[0]["guides"]), 15)
        self.assertEqual(sum(len(w["guides"]) for w in workflows[1:]), 88)
        self.assertEqual(len(workflows[0]["checklistSections"]), 3)
        self.assertEqual(
            [g["displayLabel"] for g in list(workflows[0]["guides"].values())[8:]],
            ["R1", "R2", "R3", "R4", "R5", "R6", "R7"],
        )

    def test_main_guides_brief_and_all_template_text_match_both_oracles(self):
        main = self.pack["workflows"][0]
        references = {ref["id"]: ref for ref in main["references"]}
        for name, oracle, html in self.oracles:
            with self.subTest(oracle=name):
                self.assertEqual(main["starterBrief"], oracle["brief"])
                self.assertEqual(len(html.templates), 15)
                for index, old in enumerate(oracle["guides"]):
                    new = list(main["guides"].values())[index]
                    self.assertEqual(
                        {
                            k: new[k]
                            for k in ("title", "takeaway", "checks", "output", "prompt")
                        },
                        {
                            k: old[k]
                            for k in ("title", "takeaway", "checks", "output", "prompt")
                        },
                    )
                    self.assertEqual(
                        normalize(block_text(new["details"], references)),
                        normalize("".join(html.templates[index])),
                        f"{name}: guide {index+1} details",
                    )

    def test_node_ids_labels_captions_guide_sharing_and_phases_match(self):
        main = self.pack["workflows"][0]
        for name, oracle, _ in self.oracles:
            with self.subTest(oracle=name):
                self.assertEqual(
                    [n["id"] for n in main["nodes"]], [n["id"] for n in oracle["nodes"]]
                )
                for old, new in zip(oracle["nodes"], main["nodes"]):
                    self.assertEqual(new["label"], old["label"])
                    self.assertEqual(new.get("caption"), old.get("caption"))
                    self.assertEqual(new["guideId"], f'guide-{old["step"]}')
                    expected = (
                        "review"
                        if old["step"] > 8
                        else (
                            "context"
                            if old["step"] <= 4
                            else "execute" if old["step"] <= 6 else "verify"
                        )
                    )
                    self.assertEqual(new["phase"], expected)
                    self.assertIn("rank", new["layout"])
                    self.assertTrue(0 <= new["layout"]["column"] <= 1)
        links = {r["id"]: r for r in main["references"]}
        hint = next(n["delegation"] for n in main["nodes"] if n["id"] == "child")
        self.assertEqual(
            [links[key]["workflowId"] for key in hint["referenceIds"]],
            ["worker", "reviewer", "scout"],
        )

    def test_role_guides_details_briefs_introductions_and_sources_match(self):
        for name, oracle, _ in self.oracles:
            for role, new in zip(oracle["roles"], self.pack["workflows"][1:]):
                with self.subTest(oracle=name, role=role["id"]):
                    self.assertEqual(new["id"], role["id"].lower())
                    self.assertEqual(new["title"], role["name"] + " workflow")
                    self.assertEqual(
                        new["description"], role["label"] + ". " + role["permission"]
                    )
                    self.assertEqual(new["starterBrief"], role["brief"])
                    self.assertEqual(
                        new["panels"][-1]["blocks"][0]["runs"][0]["text"],
                        oracle["runtimeToolNote"],
                    )
                    self.assertEqual(new["panels"][-1]["placement"], "guidance")
                    self.assertEqual(new["nodes"][6]["label"], role["gate"])
                    self.assertEqual(new["nodes"][7]["label"], "7 · " + role["gap"])
                    self.assertEqual(
                        [n["phase"] for n in new["nodes"][1:9]],
                        [g["phase"] for g in role["guides"]],
                    )
                    for old, guide in zip(role["guides"], new["guides"].values()):
                        self.assertEqual(
                            {
                                key: guide[key]
                                for key in (
                                    "title",
                                    "takeaway",
                                    "checks",
                                    "output",
                                    "prompt",
                                )
                            },
                            {
                                key: old[key]
                                for key in (
                                    "title",
                                    "takeaway",
                                    "checks",
                                    "output",
                                    "prompt",
                                )
                            },
                        )
                        self.assertEqual(
                            block_text(guide["details"], {}), old["detail"]
                        )
                    self.assertEqual(
                        [
                            (r["label"], r["url"], r["description"])
                            for r in new["references"]
                        ],
                        [(r["label"], r["url"], r["kind"]) for r in role["references"]],
                    )
                    self.assertEqual(
                        new["panels"][0]["blocks"][0]["runs"][0]["text"],
                        role["evidence"],
                    )
                    self.assertEqual(
                        new["panels"][1]["blocks"][0]["runs"][0]["text"],
                        role["permission"],
                    )

    def test_reference_occurrences_sets_and_typed_child_links_match(self):
        main = self.pack["workflows"][0]
        for name, oracle, html in self.oracles:
            github = [
                (normalize("".join(a["text"])), a["href"])
                for a in html.anchors
                if a["href"].startswith("https://github.com/")
            ]
            with self.subTest(oracle=name):
                external = [
                    (r["label"], r["url"])
                    for r in main["references"]
                    if r["kind"] == "external"
                ]
                self.assertEqual(len(github), 82)
                self.assertEqual(external, github)
                self.assertEqual(set(external), set(github))
                self.assertEqual(sum(len(r["references"]) for r in oracle["roles"]), 36)
                child_links = [
                    (normalize("".join(a["text"])), a["href"].split("/")[-1].lower())
                    for a in html.anchors
                    if a["href"].startswith("#workflow/")
                ]
                self.assertEqual(
                    [
                        (r["label"], r["workflowId"])
                        for r in main["references"]
                        if r["kind"] == "workflow"
                    ],
                    child_links,
                )

    def test_entire_generated_checklist_matches_original_formatter(self):
        for name, oracle, _ in self.oracles:
            for index, workflow in enumerate(self.pack["workflows"]):
                with self.subTest(oracle=name, workflow=workflow["id"]):
                    self.assertEqual(pack_markdown(workflow), oracle["markdown"][index])

    def test_review_graph_preserves_routes_and_blocker_exit(self):
        main = self.pack["workflows"][0]
        edges = {(e["from"], e["to"]): e for e in main["edges"]}
        expected = {
            ("authorization", "ask"),
            ("ask", "step-5"),
            ("step-6", "direct"),
            ("step-6", "child"),
            ("direct", "step-7"),
            ("child", "step-7"),
            ("passed", "step-6"),
            ("review-needed", "step-8"),
            ("review-findings", "review-blocked"),
            ("review-fixes-needed", "step-8"),
            ("review-fix", "review-recheck"),
            ("review-clear", "review-blocked"),
            ("review-clear", "step-8"),
        }
        self.assertTrue(expected <= edges.keys())
        self.assertFalse(any(source == "review-blocked" for source, _ in edges))
        self.assertEqual(edges["passed", "step-6"]["compactLabel"], "Retry")
        for workflow in self.pack["workflows"][1:]:
            self.assertIn(
                {
                    "from": "role-gate",
                    "to": "role-handoff",
                    "label": "Yes",
                    "route": "side-right",
                },
                workflow["edges"],
            )


if __name__ == "__main__":
    unittest.main()
