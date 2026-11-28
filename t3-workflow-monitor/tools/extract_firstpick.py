"""One-shot, offline extraction from the two preserved HTML oracles.

Only the historical JS data literals are decoded, never executed. This tool is
not imported by the catalog or server. Run from any directory with Python 3.
"""

from __future__ import annotations

import ast
from html.parser import HTMLParser
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]


class Element:
    def __init__(self, tag="root", attrs=()):
        self.tag, self.attrs, self.children = tag, dict(attrs), []

    def text(self):
        return "".join(
            child if isinstance(child, str) else child.text() for child in self.children
        )


class Document(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.root = Element()
        self.stack = [self.root]
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        element = Element(tag, attrs)
        self.stack[-1].children.append(element)
        if tag not in ("meta", "link", "br", "img", "input", "hr"):
            self.stack.append(element)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)

    def all(self, tag):
        def walk(node):
            if isinstance(node, Element):
                if node.tag == tag:
                    yield node
                for child in node.children:
                    yield from walk(child)

        return list(walk(self.root))


def literal(source, name):
    start = re.search(r"\bconst " + name + r" = ", source).end()
    end = source.index(";\n", start)
    raw = source[start:end].strip()
    if raw.startswith("`"):
        # The saved brief has no substitutions or escaped backticks.
        assert "${" not in raw and raw.endswith("`")
        return ast.literal_eval("'" + raw[1:-1].replace("'", "\\'") + "'")
    tokens = re.findall(
        r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|[A-Za-z_][A-Za-z_0-9]*|[0-9]+|[^\s]",
        raw,
    )
    converted = []
    for token in tokens:
        if token[0] in "'\"":
            converted.append(json.dumps(ast.literal_eval(token)))
        elif re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", token):
            converted.append(json.dumps(token))
        else:
            converted.append(token)
    return json.loads("".join(converted))


def paragraph(text, tone=None):
    result = {"type": "paragraph", "runs": [{"type": "text", "text": text}]}
    if tone:
        result["tone"] = tone
    return result


def normalized(text):
    return re.sub(r"\s+", " ", text).strip()


class RichExtractor:
    def __init__(self):
        self.references = []

    def reference(self, anchor, description=None):
        href = anchor.attrs["href"]
        ref = {
            "id": f"source-{len(self.references)+1}",
            "label": normalized(anchor.text()),
        }
        if href.startswith("#workflow/"):
            ref.update(kind="workflow", workflowId=href.split("/")[-1].lower())
        else:
            ref.update(kind="external", url=href)
        if description:
            ref["description"] = description
        self.references.append(ref)
        return ref["id"]

    def runs(self, element, style="text"):
        runs = []
        for child in element.children:
            if isinstance(child, str):
                if child:
                    runs.append({"type": style, "text": re.sub(r"\s+", " ", child)})
            elif child.tag == "a":
                runs.append(
                    {
                        "type": "reference",
                        "refId": self.reference(child),
                        "text": normalized(child.text()),
                    }
                )
            else:
                runs.extend(
                    self.runs(
                        child,
                        (
                            "code"
                            if child.tag == "code"
                            else "emphasis" if child.tag in ("strong", "em") else style
                        ),
                    )
                )
        return runs or [{"type": "text", "text": ""}]

    def blocks(self, element):
        if element.tag == "li":
            return [{"type": "paragraph", "runs": self.runs(element)}]
        blocks = []
        for child in element.children:
            if isinstance(child, str):
                if child.strip():
                    blocks.append(paragraph(normalized(child)))
                continue
            cls = child.attrs.get("class", "")
            if cls == "resource-references":
                heading, listing, *tail = [
                    c for c in child.children if isinstance(c, Element)
                ]
                ids = []
                for item in listing.children:
                    if not isinstance(item, Element):
                        continue
                    anchor = next(
                        c
                        for c in item.children
                        if isinstance(c, Element) and c.tag == "a"
                    )
                    description = " ".join(
                        normalized(c.text())
                        for c in item.children
                        if isinstance(c, Element) and c.tag == "span"
                    )
                    ids.append(self.reference(anchor, description))
                blocks.append(
                    {
                        "type": "references",
                        "title": normalized(heading.text()),
                        "refIds": ids,
                    }
                )
                container = Element()
                container.children = tail
                blocks.extend(self.blocks(container))
            elif cls == "fork":
                items = []
                for branch in child.children:
                    if isinstance(branch, Element):
                        label = next(
                            c
                            for c in branch.children
                            if isinstance(c, Element) and c.tag == "span"
                        )
                        rest = Element()
                        rest.children = [c for c in branch.children if c is not label]
                        items.append(
                            {
                                "label": normalized(label.text()),
                                "blocks": self.blocks(rest),
                            }
                        )
                blocks.append({"type": "choices", "items": items})
            elif child.tag == "dl":
                items = []
                label = None
                for part in child.children:
                    if isinstance(part, Element) and part.tag == "dt":
                        label = normalized(part.text())
                    elif isinstance(part, Element) and part.tag == "dd":
                        items.append(
                            {
                                "label": label,
                                "blocks": [
                                    {"type": "paragraph", "runs": self.runs(part)}
                                ],
                            }
                        )
                blocks.append({"type": "routes", "items": items})
            elif child.tag in ("ol", "ul"):
                blocks.append(
                    {
                        "type": "list",
                        "ordered": child.tag == "ol",
                        "items": [
                            {"blocks": self.blocks(item)}
                            for item in child.children
                            if isinstance(item, Element) and item.tag == "li"
                        ],
                    }
                )
            elif child.tag == "pre":
                blocks.append({"type": "code", "text": child.text()})
            elif child.tag in ("p", "li", "dd"):
                block = {"type": "paragraph", "runs": self.runs(child)}
                if cls == "source":
                    block["tone"] = "source"
                blocks.append(block)
            else:
                raise ValueError(f"Unmapped rich element {child.tag} {cls}")
        return blocks


def edge(source, target, label=None, route=None, compact=None):
    value = {"from": source, "to": target}
    if label:
        value["label"] = label
    if route:
        value["route"] = route
    if compact:
        value["compactLabel"] = compact
    return value


def extract(source):
    document = Document(source)
    runtime_tool_note = ast.literal_eval(
        re.search(r"toolNote.textContent = ('.*?');", source).group(1)
    )
    role_json = next(
        e.text()
        for e in document.all("script")
        if e.attrs.get("id") == "subagent-workflows-data"
    )
    roles = json.loads(role_json)
    main_guides = literal(source, "mainGuides")
    rich = RichExtractor()
    templates = document.all("template")
    assert len(templates) == 15
    guides = {}
    for index, guide in enumerate(main_guides, 1):
        guide = dict(guide)
        guide["displayLabel"] = str(guide.pop("number", index))
        guide["details"] = rich.blocks(templates[index - 1])
        guides[f"guide-{index}"] = guide
    # A list item is inline content in the historical templates. Preserve its
    # text/emphasis/links together instead of inventing a separate block per run.
    nodes = []
    for index, original in enumerate(literal(source, "mainNodes")):
        node = {k: v for k, v in original.items() if k in ("id", "label", "caption")}
        node["kind"] = (
            "start"
            if index == 0
            else (
                "end"
                if original.get("type") == "terminal"
                else original.get("type", "step")
            )
        )
        step = original["step"]
        node.update(
            guideId=f"guide-{step}",
            phase=(
                "review"
                if step > 8
                else "context" if step <= 4 else "execute" if step <= 6 else "verify"
            ),
            layout={
                "rank": index,
                "column": (
                    0.15
                    if node["id"] == "ask"
                    else (
                        0.25
                        if node["id"] == "direct"
                        else 0.75 if node["id"] == "child" else 0.5
                    )
                ),
            },
        )
        nodes.append(node)
    # Direct/delegated paths are parallel alternatives on one logical rank.
    for node in nodes:
        if node["id"] == "ask":
            node["layout"]["rank"] = 6
        if node["id"] == "child":
            node["layout"]["rank"] = 9
    edges = [edge("start", "step-1")] + [
        edge(f"step-{i}", f"step-{i+1}") for i in range(1, 5)
    ]
    edges += [
        edge("step-5", "authorization"),
        edge("authorization", "ask", "No", "side-left"),
        edge("ask", "step-5", route="side-left"),
        edge("authorization", "step-6", "Yes"),
        edge("step-6", "direct", "No"),
        edge("step-6", "child", "Yes"),
        edge("direct", "step-7", route="merge"),
        edge("child", "step-7", route="merge"),
        edge("step-7", "passed"),
        edge("passed", "step-6", "Fail / retry", "side-right", "Retry"),
        edge("passed", "review-needed", "Yes"),
        edge("review-needed", "review-brief", "Yes"),
        edge("review-needed", "step-8", "No", "side-right"),
        edge("review-brief", "review-first"),
        edge("review-first", "review-findings"),
        edge("review-findings", "review-fixes-needed"),
        edge("review-findings", "review-blocked", "Blocked", "side-left"),
        edge("review-fixes-needed", "step-8", "No", "side-right"),
        edge("review-fixes-needed", "review-fix", "Yes"),
        edge("review-fix", "review-recheck"),
        edge("review-recheck", "review-clear"),
        edge("review-clear", "step-8", "Yes", "side-right"),
        edge("review-clear", "review-blocked", "No"),
        edge("step-8", "done"),
    ]
    main = {
        "id": "main",
        "title": "Main agent",
        "description": "Own the requested outcome, delegate bounded assignments when permitted, and verify the integrated result.",
        "entryNode": "start",
        "starterBrief": literal(source, "mainStarterBrief"),
        "guides": guides,
        "nodes": nodes,
        "edges": edges,
        "phases": [
            {"id": key, "label": label, "color": key}
            for key, label in [
                ("context", "01  Understand"),
                ("execute", "02  Execute"),
                ("verify", "03  Verify"),
                ("review", "04  Review"),
            ]
        ],
        "references": rich.references,
        "checklistSections": [
            {
                "id": "main",
                "title": "Agent workflow checklist",
                "introduction": "Follow the current runtime and project instructions. Scale the process to the task and stay within its authorized scope.",
                "guideIds": [f"guide-{i}" for i in range(1, 8)],
            },
            {
                "id": "review",
                "title": "Conditional review branch",
                "introduction": "After step 7, use R1 to select the required route. Skip to step 8 when formal review is not required. R7 is the blocker exit; do not treat it as a passed gate.",
                "guideIds": [f"guide-{i}" for i in range(9, 16)],
            },
            {
                "id": "complete",
                "title": "Complete the outcome",
                "guideIds": ["guide-8"],
            },
        ],
        "panels": [
            {
                "id": "evidence",
                "title": "Workflow evidence",
                "blocks": [
                    paragraph("Eight main steps with the conditional review branch.")
                ],
            }
        ],
    }
    # Preserve the library's contextual caveats as authored content too.
    source_paragraphs = [
        e
        for e in Document(
            source[
                source.index('<section class="workflow-library"') : source.index(
                    '<section class="workflow-heading"'
                )
            ]
        ).all("p")
    ]
    main["panels"].append(
        {
            "id": "library",
            "title": "How these workflows relate to the detected agents",
            "blocks": [
                paragraph(normalized(p.text()), "source") for p in source_paragraphs
            ],
        }
    )
    for name in ("worker", "reviewer", "scout"):
        ref_id = next(
            ref["id"]
            for ref in main["references"]
            if ref["kind"] == "workflow" and ref["workflowId"] == name
        )
        next(n for n in nodes if n["id"] == "child").setdefault(
            "delegation", {"referenceIds": []}
        )["referenceIds"].append(ref_id)
    workflows = [main]
    for role in roles:
        role_id = role["id"].lower()
        role_guides = {}
        for index, guide in enumerate(role["guides"], 1):
            role_guides[f"guide-{index}"] = {
                k: v for k, v in guide.items() if k not in ("phase", "detail")
            }
            role_guides[f"guide-{index}"].update(
                displayLabel=str(index), details=[paragraph(guide["detail"])]
            )
        refs = [
            {
                "id": f"source-{i}",
                "kind": "external",
                "label": ref["label"],
                "url": ref["url"],
                "description": ref["kind"],
            }
            for i, ref in enumerate(role["references"], 1)
        ]
        role_nodes = [
            {
                "id": "role-start",
                "kind": "start",
                "label": "Assigned task",
                "guideId": "guide-1",
                "phase": "context",
                "layout": {"rank": 0, "column": 0.5},
            }
        ]
        for index, guide in enumerate(role["guides"], 1):
            node_id = (
                f"role-step-{index}"
                if index <= 5
                else ["role-gate", "role-gap", "role-handoff"][index - 6]
            )
            label = (
                f'{index} · {guide["title"]}'
                if index <= 5
                else (
                    role["gate"]
                    if index == 6
                    else "7 · " + role["gap"] if index == 7 else "8 · Return to parent"
                )
            )
            node = {
                "id": node_id,
                "kind": "decision" if index == 6 else "step",
                "label": label,
                "guideId": f"guide-{index}",
                "phase": guide["phase"],
                "layout": {"rank": index, "column": 0.5},
            }
            if index == 7:
                node["caption"] = "Preserve work and state limits"
            if index == 8:
                node["caption"] = "Artifact, evidence and ownership"
            role_nodes.append(node)
        role_nodes.append(
            {
                "id": "role-parent",
                "kind": "end",
                "label": "Parent evaluates",
                "guideId": "guide-8",
                "phase": "verify",
                "layout": {"rank": 9, "column": 0.5},
            }
        )
        role_edges = [
            edge(a["id"], b["id"], "No" if a["id"] == "role-gate" else None)
            for a, b in zip(role_nodes, role_nodes[1:])
        ]
        role_edges.append(edge("role-gate", "role-handoff", "Yes", "side-right"))
        workflows.append(
            {
                "id": role_id,
                "title": role["name"] + " workflow",
                "description": role["label"] + ". " + role["permission"],
                "entryNode": "role-start",
                "starterBrief": role["brief"],
                "guides": role_guides,
                "nodes": role_nodes,
                "edges": role_edges,
                "phases": [
                    {"id": key, "label": label, "color": key}
                    for key, label in [
                        ("context", "01  Contract"),
                        ("execute", "02  Work"),
                        ("verify", "03  Evidence and handoff"),
                    ]
                ],
                "references": refs,
                "panels": [
                    {
                        "id": "evidence",
                        "title": "Workflow evidence",
                        "blocks": [paragraph(role["evidence"], "source")],
                    },
                    {
                        "id": "permission",
                        "title": "Assignment boundary",
                        "blocks": [paragraph(role["permission"])],
                    },
                    {
                        "id": "references",
                        "title": "Sources",
                        "blocks": [
                            {"type": "references", "refIds": [r["id"] for r in refs]}
                        ],
                    },
                ],
                "checklistSections": [
                    {
                        "id": "assignment",
                        "title": role["name"] + " subagent workflow",
                        "introduction": "Recommended guide for a detected label; not a live execution trace.\n\n"
                        + role["permission"]
                        + "\nFollow applicable instructions and the parent contract. Return material decisions to the parent; no child fanout unless explicitly assigned.",
                        "guideIds": list(role_guides),
                    }
                ],
            }
        )
    for workflow in workflows[1:]:
        for panel in workflow["panels"]:
            panel["placement"] = "both" if panel["id"] == "evidence" else "guidance"
        workflow["panels"].append(
            {
                "id": "runtime-tools",
                "title": "Runtime tools",
                "placement": "guidance",
                "blocks": [paragraph(runtime_tool_note, "source")],
            }
        )
    return {
        "schemaVersion": 1,
        "id": "firstpick",
        "version": "1.0.0",
        "title": "Firstpick agent workflows",
        "suggestedBindings": {"rootDefault": "main", "childDefault": None},
        "workflows": workflows,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--oracle", type=Path, default=ROOT / "t3-workflow-monitor/tests/packs/oracles/reference-original.html")
    args = parser.parse_args()
    oracle = args.oracle.read_text()
    pack = extract(oracle)
    import sys

    sys.path.insert(0, str(ROOT / "t3-workflow-monitor"))
    from catalog import validate_pack

    validate_pack(pack)
    output = ROOT / "t3-workflow-monitor/examples/firstpick/pack.json"
    output.write_text(json.dumps(pack, ensure_ascii=False, indent=2) + "\n")
    print(f'Extracted {len(pack["workflows"])} workflows into {output}')
