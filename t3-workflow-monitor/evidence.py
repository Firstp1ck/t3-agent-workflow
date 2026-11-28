"""Resolve bounded current-run observations against one fixed workflow catalog.

This module never reads runtime storage, infers a role, or follows graph edges.
Bindings are explicit source/project IDs supplied by the configuration owner.
"""
from __future__ import annotations

import re

from catalog import Catalog, validate_source_id

ID = r"[a-z][a-z0-9-]{0,31}"
VERSION = r"(?:0|[1-9][0-9]{0,4})\.(?:0|[1-9][0-9]{0,4})\.(?:0|[1-9][0-9]{0,4})"
NEW_MARKER = re.compile(rf"\[workflow:({ID})(?:@({VERSION}))?/({ID})/({ID})\]", re.ASCII)
LEGACY_MARKER = re.compile(r"\[workflow:([A-Za-z][A-Za-z-]{0,31})/([a-z][a-z0-9-]{0,31})\]", re.ASCII)
LEGACY_ALIASES = {name: name for name in (
    "main", "worker", "reviewer", "researcher", "scout", "designer", "tester",
    "oracle", "general-purpose", "delegate", "web-fetch",
)} | {"Explore": "explore"}
PROGRESS = {"completed": "finished", "running": "ongoing", "in_progress": "ongoing",
            "inProgress": "ongoing", "active": "ongoing", "pending": "pending",
            "blocked": "blocked", "failed": "failed"}
MAX_DIAGNOSTICS = 4
MAX_AGENT_BYTES = 32 * 1024
MAX_ENVELOPE_BYTES = 512 * 1024


def result(resolution, requested=None, resolved=None, progress=None, diagnostics=None):
    return {"workflow": {"resolution": resolution, "requestedRef": requested, "resolvedRef": resolved},
            "reportedProgress": progress or {}, "diagnostics": (diagnostics or [])[:MAX_DIAGNOSTICS]}


class EvidenceResolver:
    """A fixed catalog with validated, detached effective binding inputs.

    Per-project fields override source fields. Missing fields inherit; null
    disables. Bundled compatibility defaults apply to every registered source
    only when Firstpick's active snapshot is enabled.
    """

    def __init__(self, catalog: Catalog, *, source_bindings=None, project_bindings=None):
        self.catalog = catalog
        self.active = catalog.active_versions
        self.targets = {}
        for pack in catalog.packs:
            for workflow in pack["workflows"]:
                key = f"{pack['id']}@{pack['version']}/{workflow['id']}"
                self.targets[key] = frozenset(node["id"] for node in workflow["nodes"])
        self.source_bindings = {}
        for source, bindings in (source_bindings or {}).items():
            validate_source_id(source)
            catalog.validate_bindings(bindings)
            self.source_bindings[source] = dict(bindings)
        self.project_bindings = {}
        for (source, project), bindings in (project_bindings or {}).items():
            validate_source_id(source)
            if not valid_raw_id(project):
                raise ValueError("invalid opaque project ID")
            catalog.validate_bindings(bindings)
            self.project_bindings[source, project] = dict(bindings)
        self.compatibility = {}
        for field, ref in (("rootDefault", "firstpick/main"), ("childDefault", "firstpick/delegate")):
            if self.pin(ref):
                self.compatibility[field] = ref

    def pin(self, reference):
        pack, workflow = reference.split("/", 1)
        if "@" not in pack:
            pack = f"{pack}@{self.active.get(pack)}"
        key = f"{pack}/{workflow}"
        return key if key in self.targets else None

    def resolve(self, source_id, project_id, lineage_kind, availability, steps):
        validate_source_id(source_id)
        if availability == "unreadable":
            return result("none", diagnostics=[{"code": "plan-unreadable"}])
        if availability not in ("absent", "inspected"):
            raise ValueError("invalid plan availability")
        markers, targets = [], set()
        invalid = multiple = False
        for step in steps:
            text = step["rawText"]
            starts = [match.start() for match in re.finditer(r"\[workflow:", text)]
            multiple |= len(starts) > 1
            for start in starts:
                end = text.find("]", start, start + 129)
                token = text[start:end + 1] if end != -1 else ""
                if not token or len(token) > 128 or not token.isascii():
                    invalid = True
                    continue
                new = NEW_MARKER.fullmatch(token)
                legacy = LEGACY_MARKER.fullmatch(token)
                if new:
                    pack, version, workflow, node = new.groups()
                    target = ("new", pack, version, workflow)
                elif legacy:
                    role, node = legacy.groups()
                    # Unknown legacy roles still select a syntactic target. They
                    # cannot disappear before the ambiguity/lookup decisions.
                    target = ("legacy", "firstpick", None, role)
                else:
                    invalid = True
                    continue
                targets.add(target)
                markers.append((target, node, PROGRESS.get(step["status"], "unknown")))
        if invalid:
            return result("invalid-marker", diagnostics=[{"code": "invalid-marker"}])
        if multiple or len(targets) > 1:
            return result("ambiguous-marker", diagnostics=[{"code": "ambiguous-marker"}])
        if targets:
            format_name, pack, version, workflow = next(iter(targets))
            known_alias = format_name != "legacy" or workflow in LEGACY_ALIASES
            if format_name == "legacy":
                workflow = LEGACY_ALIASES.get(workflow, workflow)
            requested = f"{pack}{'@' + version if version else ''}/{workflow}"
            pinned = self.pin(requested) if known_alias else None
            if pinned is None:
                return result("unresolved-marker", requested, diagnostics=[{"code": "missing-target", "ref": requested}])
            recorded, diagnostics = {}, []
            def diagnose(code, **args):
                entry = {"code": code, **args}
                if entry not in diagnostics and len(diagnostics) < MAX_DIAGNOSTICS:
                    diagnostics.append(entry)
            for _, node, status in markers:
                if node not in self.targets[pinned]:
                    diagnose("unknown-node", node=node)
                    continue
                recorded.setdefault(node, set()).add(status)
                if status == "unknown":
                    diagnose("unknown-status")
            progress = {}
            for node, states in recorded.items():
                if len(states) == 1:
                    progress[node] = next(iter(states))
                else:
                    diagnose("conflicting-status", node=node)
            return result("explicit-marker", requested, pinned, progress, diagnostics)
        bindings = self.compatibility | self.source_bindings.get(source_id, {}) | self.project_bindings.get((source_id, project_id), {})
        ref = bindings.get("childDefault" if lineage_kind == "subagent" else "rootDefault")
        return result("reference-binding", resolved=self.pin(ref)) if ref else result("none")


def valid_raw_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 200
            and not re.search(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u2028\u2029]", value))


def agent_identity(source_id, kind, raw_id):
    validate_source_id(source_id)
    if kind not in ("thread", "subagent") or not valid_raw_id(raw_id):
        raise ValueError("invalid runtime identity")
    return f"{source_id}:{kind}:{raw_id}"
