"""Read-only workflow definitions. Runtime use requires only Python's standard library.

JSON Schema describes authoring structure; this module owns graph/catalog semantics.
All public loaders return detached JSON values. Catalog never writes snapshots/config.
"""

from __future__ import annotations

import copy
import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

MAX_PACK_BYTES = 1024 * 1024
MAX_CATALOG_BYTES = 3 * MAX_PACK_BYTES
MAX_PACK_VERSIONS = 16
ID_PATTERN = r"[a-z][a-z0-9-]{0,31}"
VERSION_PATTERN = r"(?:0|[1-9][0-9]{0,4})\.(?:0|[1-9][0-9]{0,4})\.(?:0|[1-9][0-9]{0,4})"
BINDING_PATTERN = rf"(?:{ID_PATTERN}(?:@{VERSION_PATTERN})?/)?{ID_PATTERN}"
# A deliberately small HTTPS vocabulary, shared with the authoring schema.
PORT_PATTERN = r"(?:[1-9][0-9]{0,3}|[1-5][0-9]{4}|6[0-4][0-9]{3}|65[0-4][0-9]{2}|655[0-2][0-9]|6553[0-5])"
URL_PATTERN = rf"https://[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::{PORT_PATTERN})?(?:[/?#][^\s\\\x00-\x1f\x7f-\x9f]*)?"
COLORS = ("context", "execute", "verify", "review", "neutral")


class ValidationError(ValueError):
    """One bounded, actionable validation error; no untrusted content is echoed."""

    def __init__(self, code: str, path: str, message: str):
        self.code = code
        self.path = path[:240]
        super().__init__(f"{self.path}: {code}: {message[:320]}")


def _fail(code, path, message):
    raise ValidationError(code, path, message)


def _object(value, path, required, optional=()):
    if not isinstance(value, dict):
        _fail("type", path, "expected object")
    if set(required) - value.keys():
        _fail(
            "required",
            path,
            "missing " + ", ".join(sorted(set(required) - value.keys())),
        )
    if value.keys() - set(required) - set(optional):
        _fail("unknown-field", path, "unsupported field")


def _array(value, path, maximum, minimum=0):
    if not isinstance(value, list):
        _fail("type", path, "expected array")
    if not minimum <= len(value) <= maximum:
        _fail("size", path, f"expected {minimum}..{maximum} items")


def _text(value, path, maximum=16384, minimum=0, pattern=None):
    if not isinstance(value, str):
        _fail("type", path, "expected string")
    if not minimum <= len(value) <= maximum:
        _fail("size", path, f"expected {minimum}..{maximum} characters")
    if any(
        0xD800 <= ord(c) <= 0xDFFF
        or ord(c) < 32
        and c not in "\n\r\t"
        or 127 <= ord(c) <= 159
        for c in value
    ):
        _fail("unicode", path, "surrogates and control characters are forbidden")
    if pattern and not re.fullmatch(pattern, value):
        _fail("grammar", path, "invalid syntax")


def _id(value, path):
    _text(value, path, 32, 1, ID_PATTERN)


def validate_source_id(value):
    """Validate a registration source ID, never an opaque runtime identity."""
    _id(value, "sourceId")
    return value


def _enum(value, path, choices):
    if not isinstance(value, str) or value not in choices:
        _fail("enum", path, "expected one of " + ", ".join(choices))


def _optional_texts(value, path, names):
    for name in names:
        if name in value:
            _text(value[name], f"{path}.{name}")


def _target(value, path, reference=False):
    required = ("id", "kind", "label", "workflowId") if reference else ("workflowId",)
    optional = ("packId", "version", "description")
    _object(value, path, required, optional)
    _id(value["workflowId"], path + ".workflowId")
    if "packId" in value:
        _id(value["packId"], path + ".packId")
    if "version" in value:
        _text(value["version"], path + ".version", 17, 5, VERSION_PATTERN)
    _optional_texts(value, path, ("description",))


def _reference(value, path):
    if not isinstance(value, dict):
        _fail("type", path, "expected reference object")
    if value.get("kind") == "workflow":
        _target(value, path, reference=True)
    else:
        _object(value, path, ("id", "kind", "label", "url"), ("description",))
        _enum(value["kind"], path + ".kind", ("external",))
        _text(value["url"], path + ".url", 2048, 1, URL_PATTERN)
        _optional_texts(value, path, ("description",))
    _id(value["id"], path + ".id")
    _text(value["label"], path + ".label", 512, 1)


def _runs(value, path):
    _array(value, path, 256, 1)
    for index, run in enumerate(value):
        at = f"{path}[{index}]"
        if not isinstance(run, dict):
            _fail("type", at, "expected inline run")
        if run.get("type") == "reference":
            _object(run, at, ("type", "refId", "text"))
            _id(run["refId"], at + ".refId")
        else:
            _object(run, at, ("type", "text"))
            _enum(run["type"], at + ".type", ("text", "emphasis", "code"))
        _text(run["text"], at + ".text")


def _blocks(value, path, depth=1):
    _array(value, path, 128)
    if value and depth > 3:
        _fail("nesting", path, "rich blocks may nest at most three levels")
    for index, block in enumerate(value):
        at = f"{path}[{index}]"
        if not isinstance(block, dict):
            _fail("type", at, "expected rich block")
        kind = block.get("type")
        if kind == "paragraph":
            _object(block, at, ("type", "runs"), ("tone",))
            _runs(block["runs"], at + ".runs")
            if "tone" in block:
                _enum(block["tone"], at + ".tone", ("normal", "source"))
        elif kind == "code":
            _object(block, at, ("type", "text"))
            _text(block["text"], at + ".text")
        elif kind == "references":
            _object(block, at, ("type", "refIds"), ("title",))
            _array(block["refIds"], at + ".refIds", 128, 1)
            for i, ref in enumerate(block["refIds"]):
                _id(ref, f"{at}.refIds[{i}]")
            _optional_texts(block, at, ("title",))
        elif kind in ("list", "routes", "choices"):
            _object(
                block, at, ("type", "items"), ("ordered",) if kind == "list" else ()
            )
            if "ordered" in block and type(block["ordered"]) is not bool:
                _fail("type", at + ".ordered", "expected boolean")
            _array(block["items"], at + ".items", 128, 1)
            for i, item in enumerate(block["items"]):
                item_path = f"{at}.items[{i}]"
                _object(
                    item,
                    item_path,
                    ("blocks",) if kind == "list" else ("label", "blocks"),
                )
                if kind != "list":
                    _text(item["label"], item_path + ".label", 512, 1)
                _blocks(item["blocks"], item_path + ".blocks", depth + 1)
        else:
            _fail("block-type", at, "unsupported rich block type")


def _guide(value, path):
    _object(
        value,
        path,
        ("title", "takeaway", "checks", "output", "prompt"),
        ("displayLabel", "details"),
    )
    for name in ("title", "takeaway", "output", "prompt", "displayLabel"):
        if name in value:
            _text(value[name], path + "." + name, 16384, 1)
    _array(value["checks"], path + ".checks", 128)
    for i, check in enumerate(value["checks"]):
        _text(check, f"{path}.checks[{i}]", 16384, 1)
    if "details" in value:
        _blocks(value["details"], path + ".details")


def _layout(value, path):
    _object(value, path, (), ("rank", "column"))
    if "rank" in value and (
        type(value["rank"]) not in (int, float)
        or not 0 <= value["rank"] <= 1024
        or int(value["rank"]) != value["rank"]
    ):
        _fail("range", path + ".rank", "expected integer 0..1024")
    if "column" in value and (
        type(value["column"]) not in (int, float) or not 0 <= value["column"] <= 1
    ):
        _fail("range", path + ".column", "expected number 0..1")


def _bindings(value, path):
    _object(value, path, (), ("rootDefault", "childDefault"))
    for name, target in value.items():
        if target is not None:
            _text(target, path + "." + name, 83, 1, BINDING_PATTERN)


def _workflow(value, path):
    _object(
        value,
        path,
        ("id", "title", "entryNode", "starterBrief", "guides", "nodes", "edges"),
        ("description", "phases", "panels", "references", "checklistSections"),
    )
    _id(value["id"], path + ".id")
    _id(value["entryNode"], path + ".entryNode")
    for name in ("title", "starterBrief", "description"):
        if name in value:
            _text(value[name], path + "." + name, 16384, 1)
    if not isinstance(value["guides"], dict) or len(value["guides"]) > 256:
        _fail("type", path + ".guides", "expected at most 256 keyed guides")
    for key, guide in value["guides"].items():
        _id(key, path + ".guides.key")
        _guide(guide, path + ".guides." + key)
    _array(value["nodes"], path + ".nodes", 256, 1)
    for i, node in enumerate(value["nodes"]):
        at = f"{path}.nodes[{i}]"
        _object(
            node,
            at,
            ("id", "kind", "label"),
            ("caption", "guideId", "phase", "delegation", "layout"),
        )
        _id(node["id"], at + ".id")
        _enum(
            node["kind"], at + ".kind", ("start", "step", "decision", "branch", "end")
        )
        _text(node["label"], at + ".label", 512, 1)
        _optional_texts(node, at, ("caption",))
        for name in ("guideId", "phase"):
            if name in node:
                _id(node[name], at + "." + name)
        if "layout" in node:
            _layout(node["layout"], at + ".layout")
        if "delegation" in node:
            hint = node["delegation"]
            _object(hint, at + ".delegation", ("referenceIds",), ("instructions",))
            _array(hint["referenceIds"], at + ".delegation.referenceIds", 32, 1)
            for ref in hint["referenceIds"]:
                _id(ref, at + ".delegation.referenceIds")
            _optional_texts(hint, at + ".delegation", ("instructions",))
    _array(value["edges"], path + ".edges", 1024)
    for i, edge in enumerate(value["edges"]):
        at = f"{path}.edges[{i}]"
        _object(edge, at, ("from", "to"), ("label", "compactLabel", "route"))
        _id(edge["from"], at + ".from")
        _id(edge["to"], at + ".to")
        _optional_texts(edge, at, ("label", "compactLabel"))
        if "route" in edge:
            _enum(
                edge["route"],
                at + ".route",
                ("direct", "side-left", "side-right", "merge"),
            )
    for field, maximum in (
        ("references", 256),
        ("phases", 32),
        ("panels", 32),
        ("checklistSections", 32),
    ):
        _array(value.get(field, []), path + "." + field, maximum)
    for i, ref in enumerate(value.get("references", [])):
        _reference(ref, f"{path}.references[{i}]")
    for i, phase in enumerate(value.get("phases", [])):
        at = f"{path}.phases[{i}]"
        _object(phase, at, ("id", "label", "color"))
        _id(phase["id"], at + ".id")
        _text(phase["label"], at + ".label", 512, 1)
        _enum(phase["color"], at + ".color", COLORS)
    for i, panel in enumerate(value.get("panels", [])):
        at = f"{path}.panels[{i}]"
        _object(panel, at, ("id", "title", "blocks"), ("placement",))
        if "placement" in panel:
            _enum(
                panel["placement"], at + ".placement", ("workflow", "guidance", "both")
            )
        _id(panel["id"], at + ".id")
        _text(panel["title"], at + ".title", 512, 1)
        _blocks(panel["blocks"], at + ".blocks")
    for i, section in enumerate(value.get("checklistSections", [])):
        at = f"{path}.checklistSections[{i}]"
        _object(section, at, ("id", "title", "guideIds"), ("introduction",))
        _id(section["id"], at + ".id")
        _text(section["title"], at + ".title", 512, 1)
        _optional_texts(section, at, ("introduction",))
        _array(section["guideIds"], at + ".guideIds", 256, 1)
        for guide in section["guideIds"]:
            _id(guide, at + ".guideIds")


def canonical_bytes(pack):
    """Stable snapshot/digest bytes; validation is the caller's prerequisite."""
    return json.dumps(
        pack, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def _json_boundary(value, path="$", depth=0):
    if depth > 24:
        _fail("nesting", path, "JSON nesting exceeds 24 levels")
    if isinstance(value, str):
        _text(value, path)
    elif isinstance(value, dict):
        for key, child in value.items():
            _text(key, path + ".key", 256)
            _json_boundary(child, path + ".value", depth + 1)
    elif isinstance(value, list):
        for child in value:
            _json_boundary(child, path + "[]", depth + 1)
    elif value is not None and type(value) not in (int, float, bool):
        _fail("type", path, "expected JSON value")


def validate_structure(pack):
    """Validate supported fields/types without graph or cross-catalog lookup."""
    _json_boundary(pack)
    try:
        size = len(canonical_bytes(pack))
    except (ValueError, OverflowError, RecursionError):
        _fail("json", "$", "non-finite or excessively nested JSON")
    if size > MAX_PACK_BYTES:
        _fail("size", "$", "pack exceeds 1 MiB")
    _object(
        pack,
        "$",
        ("schemaVersion", "id", "version", "title", "workflows"),
        ("suggestedBindings",),
    )
    if type(pack["schemaVersion"]) not in (int, float) or pack["schemaVersion"] != 1:
        _fail("schema-version", "$.schemaVersion", "expected integer 1")
    _id(pack["id"], "$.id")
    _text(pack["version"], "$.version", 17, 5, VERSION_PATTERN)
    _text(pack["title"], "$.title", 16384, 1)
    _array(pack["workflows"], "$.workflows", 32, 1)
    if "suggestedBindings" in pack:
        _bindings(pack["suggestedBindings"], "$.suggestedBindings")
    for i, workflow in enumerate(pack["workflows"]):
        _workflow(workflow, f"$.workflows[{i}]")


def _unique(items, path):
    found = set()
    for item in items:
        key = item["id"]
        if key in found:
            _fail("duplicate-id", path, f"duplicate ID {key}")
        found.add(key)
    return found


def _exists(target, known, path):
    if target not in known:
        _fail("missing-target", path, f"unknown target {target}")


def _block_refs(blocks):
    for block in blocks:
        for run in block.get("runs", []):
            if run["type"] == "reference":
                yield run["refId"]
        yield from block.get("refIds", [])
        for item in block.get("items", []):
            yield from _block_refs(item["blocks"])


def _binding_target(text, default_pack=None):
    if "/" not in text:
        return default_pack, None, text
    pack, workflow = text.split("/")
    pack_id, separator, version = pack.partition("@")
    return pack_id, version if separator else None, workflow


@dataclass(frozen=True)
class ValidationResult:
    pack: dict
    unresolved: tuple[str, ...]
    warnings: tuple[str, ...]


def validate_pack(pack):
    """Validate a draft. External targets are disclosed, never silently accepted.

    Use Catalog to validate enabled versions and resolve external references.
    """
    validate_structure(pack)
    workflows = _unique(pack["workflows"], "$.workflows")
    unresolved, warnings = set(), set()

    def target(pack_id, version, workflow_id, path):
        if pack_id == pack["id"] and (version is None or version == pack["version"]):
            _exists(workflow_id, workflows, path)
        else:
            unresolved.add(f"{pack_id}{'@' + version if version else ''}/{workflow_id}")

    for workflow in pack["workflows"]:
        path = "$.workflows." + workflow["id"]
        nodes = _unique(workflow["nodes"], path + ".nodes")
        references = _unique(workflow.get("references", []), path + ".references")
        phases = _unique(workflow.get("phases", []), path + ".phases")
        _unique(workflow.get("panels", []), path + ".panels")
        _unique(workflow.get("checklistSections", []), path + ".checklistSections")
        guides = workflow["guides"]
        _exists(workflow["entryNode"], nodes, path + ".entryNode")
        adjacency = {node: [] for node in nodes}
        for edge in workflow["edges"]:
            _exists(edge["from"], nodes, path + ".edges.from")
            _exists(edge["to"], nodes, path + ".edges.to")
            adjacency[edge["from"]].append(edge["to"])
        reached, pending = set(), [workflow["entryNode"]]
        while pending:
            current = pending.pop()
            if current not in reached:
                reached.add(current)
                pending.extend(adjacency[current])
        if nodes - reached:
            _fail(
                "unreachable",
                path + ".nodes",
                "unreachable IDs: "
                + ", ".join(sorted(nodes - reached)[:8])
                + (
                    f"; {len(nodes - reached) - 8} more"
                    if len(nodes - reached) > 8
                    else ""
                ),
            )
        ref_map = {ref["id"]: ref for ref in workflow.get("references", [])}
        for node in workflow["nodes"]:
            if "guideId" in node:
                _exists(node["guideId"], guides, path + ".nodes.guideId")
            if "phase" in node:
                _exists(node["phase"], phases, path + ".nodes.phase")
            for ref_id in node.get("delegation", {}).get("referenceIds", []):
                _exists(ref_id, references, path + ".nodes.delegation")
                if ref_map[ref_id]["kind"] != "workflow":
                    _fail(
                        "reference-kind",
                        path + ".nodes.delegation",
                        "delegation needs a workflow reference",
                    )
        for section in workflow.get("checklistSections", []):
            for guide_id in section["guideIds"]:
                _exists(guide_id, guides, path + ".checklistSections.guideIds")
        block_groups = [guide.get("details", []) for guide in guides.values()]
        block_groups.extend(panel["blocks"] for panel in workflow.get("panels", []))
        for blocks in block_groups:
            for ref_id in _block_refs(blocks):
                _exists(ref_id, references, path + ".blocks.reference")
        for ref in ref_map.values():
            if ref["kind"] == "workflow":
                target(
                    ref.get("packId", pack["id"]),
                    ref.get("version"),
                    ref["workflowId"],
                    path + ".references",
                )
            elif _private_url(ref["url"]):
                warnings.add(f"private-reference:{workflow['id']}/{ref['id']}")
    for name, binding in pack.get("suggestedBindings", {}).items():
        if binding is not None:
            target(*_binding_target(binding, pack["id"]), "$.suggestedBindings." + name)
    return ValidationResult(
        copy.deepcopy(pack), tuple(sorted(unresolved)), tuple(sorted(warnings))
    )


def _private_url(url):
    host = urlsplit(url).hostname or ""
    if (
        host == "localhost"
        or host.endswith((".localhost", ".local", ".ts.net"))
        or "." not in host
    ):
        return True
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        return False


def _pairs(pairs):
    value = {}
    for key, child in pairs:
        if key in value:
            _fail("duplicate-key", "$", "duplicate JSON object key")
        value[key] = child
    return value


def parse_pack(raw):
    """Read a bounded UTF-8 JSON document, rejecting duplicate keys and NaN."""
    if not isinstance(raw, (str, bytes)):
        _fail("type", "$", "expected UTF-8 bytes or JSON string")
    try:
        encoded = raw.encode("utf-8") if isinstance(raw, str) else raw
        if len(encoded) > MAX_PACK_BYTES:
            _fail("size", "$", "pack exceeds 1 MiB")
        value = json.loads(
            encoded.decode("utf-8"),
            object_pairs_hook=_pairs,
            parse_constant=lambda _: _fail("json", "$", "non-finite JSON number"),
        )
    except (UnicodeError, json.JSONDecodeError, RecursionError, ValueError) as error:
        if isinstance(error, ValidationError):
            raise
        _fail("json", "$", "invalid UTF-8 JSON")
    return validate_pack(value)


def load_pack(path):
    with Path(path).open("rb") as source:
        return parse_pack(source.read(MAX_PACK_BYTES + 1))


class Catalog:
    """Fixed enabled versions. Explicit active versions resolve unpinned targets.

    Input packs are detached. No activation, disk discovery, default bindings or
    runtime marker inference occurs here. W4 must also check assembled page size.
    """

    def __init__(self, packs, active_versions=None):
        packs = list(packs)
        if len(packs) > MAX_PACK_VERSIONS:
            _fail("size", "catalog", "expected at most 16 pack versions")
        results = [validate_pack(pack) for pack in packs]
        self._packs = {}
        self._digests = {}
        for result in results:
            pack = result.pack
            key = (pack["id"], pack["version"])
            if key in self._packs:
                _fail("duplicate-version", "catalog", "duplicate enabled pack identity")
            self._packs[key] = pack
            self._digests[key] = hashlib.sha256(canonical_bytes(pack)).hexdigest()
        if len(canonical_bytes(list(self._packs.values()))) > MAX_CATALOG_BYTES:
            _fail("size", "catalog", "normalized catalog exceeds 3 MiB")
        if active_versions is not None and not isinstance(active_versions, dict):
            _fail("type", "catalog.active", "expected pack ID to version object")
        self._active = dict(active_versions or {})
        for pack_id, version in self._active.items():
            _id(pack_id, "catalog.active.packId")
            _text(version, "catalog.active.version", 17, 5, VERSION_PATTERN)
            if (pack_id, version) not in self._packs:
                _fail(
                    "missing-target", "catalog.active", "active version is not enabled"
                )
        for result in results:
            for external in result.unresolved:
                self.require_workflow(external)

    @property
    def packs(self):
        return copy.deepcopy(list(self._packs.values()))

    @property
    def digests(self):
        return {
            f"{pack}@{version}": digest
            for (pack, version), digest in self._digests.items()
        }

    @property
    def active_versions(self):
        return dict(self._active)

    def require_workflow(self, reference):
        _text(reference, "workflowRef", 83, 1, BINDING_PATTERN)
        pack_id, version, workflow_id = _binding_target(reference)
        if pack_id is None:
            _fail("grammar", "workflowRef", "catalog reference must include pack ID")
        version = version or self._active.get(pack_id)
        pack = self._packs.get((pack_id, version))
        if pack:
            for workflow in pack["workflows"]:
                if workflow["id"] == workflow_id:
                    return copy.deepcopy(workflow)
        _fail(
            "missing-target", "workflowRef", "workflow/version is not enabled or active: " + reference
        )

    def validate_bindings(self, bindings):
        """Check effective root/child bindings; full catalog references required."""
        _bindings(bindings, "bindings")
        for target in bindings.values():
            if target is not None:
                self.require_workflow(target)
