"""CLI-owned immutable activation; read-only generation loading for the server.

The small config file is a pointer, published only after its complete generation.
Every generation carries the permanent identity ledger, including disabled packs.
"""
from __future__ import annotations

import copy
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from assemble import assemble_page
from catalog import (Catalog, ID_PATTERN, VERSION_PATTERN, MAX_PACK_BYTES,
                     canonical_bytes, load_pack, parse_pack, validate_pack, validate_source_id)
from evidence import EvidenceResolver, valid_raw_id

APP = Path(__file__).resolve().parent
MAX_CONFIG_BYTES = 4 * 1024 * 1024
MAX_REGISTRY = 4096
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
IDENTITY = re.compile(rf"({ID_PATTERN})@({VERSION_PATTERN})\Z")


class ConfigurationError(ValueError):
    """A bounded diagnostic without source paths or private values."""


def validate_registry_size(registry: dict) -> None:
    if len(registry) > MAX_REGISTRY:
        raise ConfigurationError("version registry exceeds 4096 identities")


def default_config_path() -> Path:
    root = os.environ.get("XDG_CONFIG_HOME")
    return (Path(root) if root else Path.home() / ".config") / "t3-agent-workflow/config.json"


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _object(value, keys, optional=()):
    if not isinstance(value, dict) or set(keys) - value.keys() or value.keys() - set(keys) - set(optional):
        raise ConfigurationError("invalid configuration fields")


def _hash(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ConfigurationError("invalid content digest")
    return value


def _nonfinite(_):
    raise ConfigurationError("non-finite configuration JSON")


def _pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ConfigurationError("duplicate configuration key")
        value[key] = item
    return value


def read_json(path: Path, maximum=MAX_CONFIG_BYTES):
    raw = read_bytes(path, maximum)
    return decode_json(raw)


def decode_json(raw):
    """Decode strict UTF-8 JSON, including native settings and report boundaries."""
    try:
        return json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw, object_pairs_hook=_pairs,
                          parse_constant=_nonfinite)
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise ConfigurationError("invalid configuration JSON") from exc


def read_bytes(path: Path, maximum: int) -> bytes:
    # No device/FIFO reads or symlink substitution at the final component.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ConfigurationError("configuration artifact must be a regular file")
        raw = source.read(maximum + 1)
    if len(raw) > maximum:
        raise ConfigurationError("configuration artifact exceeds byte limit")
    return raw


def bundled():
    return load_pack(APP / "examples/firstpick/pack.json").pack


def initial_effective():
    pack = bundled()
    return {"enabled": [digest(canonical_bytes(pack))], "activeVersions": {pack["id"]: pack["version"]},
            "selectedSource": "t3-local", "sources": {"t3-local": {"bindings": {}}}, "projects": []}


def validate_effective(effective: dict, snapshots: dict[str, dict]) -> Catalog:
    _object(effective, ("enabled", "activeVersions", "selectedSource", "sources", "projects"))
    enabled = effective["enabled"]
    if not isinstance(enabled, list) or len(enabled) > 16 or len(set(map(str, enabled))) != len(enabled):
        raise ConfigurationError("invalid enabled snapshot list")
    for value in enabled:
        _hash(value)
        if value not in snapshots:
            raise ConfigurationError("enabled snapshot missing from registry")
    if not isinstance(effective["activeVersions"], dict):
        raise ConfigurationError("activeVersions must be an object")
    catalog = Catalog([snapshots[value] for value in enabled], effective["activeVersions"])
    sources = effective["sources"]
    if not isinstance(sources, dict) or not 1 <= len(sources) <= 64:
        raise ConfigurationError("expected 1..64 registered sources")
    selected = validate_source_id(effective["selectedSource"])
    if selected not in sources:
        raise ConfigurationError("selected source is not registered")
    bindings = {}
    for source_id, source in sources.items():
        validate_source_id(source_id)
        _object(source, ("bindings",), ("database", "userdata"))
        for field in ("database", "userdata"):
            if field in source:
                value = source[field]
                if not isinstance(value, str) or not value or len(value) > 4096 or not Path(value).is_absolute() or any(ord(c) < 32 or 127 <= ord(c) <= 159 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
                    raise ConfigurationError("source paths must be absolute bounded strings")
        bindings[source_id] = source["bindings"]
    projects = effective["projects"]
    if not isinstance(projects, list) or len(projects) > 1024:
        raise ConfigurationError("expected at most 1024 project registrations")
    project_bindings = {}
    for project in projects:
        _object(project, ("sourceId", "projectId", "bindings"))
        source_id = validate_source_id(project["sourceId"])
        if source_id not in sources or not valid_raw_id(project["projectId"]):
            raise ConfigurationError("invalid project registration")
        key = source_id, project["projectId"]
        if key in project_bindings:
            raise ConfigurationError("duplicate source/project registration")
        project_bindings[key] = project["bindings"]
    EvidenceResolver(catalog, source_bindings=bindings, project_bindings=project_bindings)
    # The embedded pristine offline reference can make live larger than export.
    assemble_page(catalog, None)
    assemble_page(catalog, None, mode="live")
    return catalog


def reporting_instructions(catalog: Catalog) -> bytes:
    lines = ["# Workflow reporting", "", "Report the full relevant structured plan at the start of every run, including child runs.",
             "Use exactly one workflow marker per plan step and one entry per node. Update that entry in place, including retries.",
             "Choose one workflow target per run. Include these instructions and the assigned workflow in every child brief.",
             "Use the structured-plan tool and status values actually supported by your provider. If unavailable, report that gap; chat text is not structured evidence.",
             "Observed mappings: completed -> finished; running/in_progress/inProgress/active -> ongoing; pending stays neutral; blocked/failed are explicit evidence. Other values stay unknown.",
             "These mappings describe the T3 adapter, not a universal provider vocabulary. Tool names and provider capabilities may be unknown.",
             "Markers select workflows explicitly. Titles, model names and assignment roles do not select them.",
             "Instructions are advisory; they cannot force a harness to load a file or an agent to comply.", "",
             "Stable markers below follow the active version. Optional exact pins use [workflow:pack@version/workflow/node].", ""]
    for pack in sorted(catalog.packs, key=lambda p: (p["id"], p["version"])):
        active = catalog.active_versions.get(pack["id"]) == pack["version"]
        prefix = pack["id"] if active else f'{pack["id"]}@{pack["version"]}'
        for workflow in pack["workflows"]:
            lines.append(f'Workflow {pack["id"]}@{pack["version"]}/{workflow["id"]}:')
            lines.extend(f'[workflow:{prefix}/{workflow["id"]}/{node["id"]}]' for node in workflow["nodes"])
            lines.append("")
    return ("\n".join(lines) + "\n").encode("utf-8")


def compatibility_diff(old: Catalog, new: Catalog, *, registered=()) -> list[str]:
    """Identity removal requires a major increment; wording changes need review."""
    changes = []
    for pack in new.packs:
        if new.active_versions.get(pack["id"]) != pack["version"]:
            continue
        old_version = old.active_versions.get(pack["id"])
        if old_version is None or old_version == pack["version"]:
            continue
        previous = next(p for p in old.packs if p["id"] == pack["id"] and p["version"] == old_version)
        before = {w["id"]: w for w in previous["workflows"]}
        after = {w["id"]: w for w in pack["workflows"]}
        removed = [f'{pack["id"]}/{w}' for w in before.keys() - after.keys()]
        for wid in before.keys() & after.keys():
            if before[wid] != after[wid]:
                changes.append(f'review-workflow-content:{pack["id"]}/{wid}')
            old_nodes = {n["id"]: n for n in before[wid]["nodes"]}
            new_nodes = {n["id"]: n for n in after[wid]["nodes"]}
            removed.extend(f'{pack["id"]}/{wid}/{n}' for n in old_nodes.keys() - new_nodes.keys())
            for nid in old_nodes.keys() & new_nodes.keys():
                if old_nodes[nid] != new_nodes[nid]:
                    changes.append(f'review-node-meaning:{pack["id"]}/{wid}/{nid}')
        if removed:
            target_version = tuple(map(int, pack["version"].split(".")))
            previous_version = tuple(map(int, old_version.split(".")))
            registered_downgrade = (target_version < previous_version and
                                    f'{pack["id"]}@{pack["version"]}' in registered)
            if not registered_downgrade and target_version[0] <= previous_version[0]:
                raise ConfigurationError("removed/renamed IDs require a higher major version: " + ",".join(sorted(removed)[:8]))
            changes.extend("migration-required:" + item for item in removed)
    return sorted(changes)


@dataclass
class LoadedConfiguration:
    catalog: Catalog
    effective: dict
    registry: dict
    snapshots: dict
    generation: str | None
    previous: str | None
    instructions: bytes

    @property
    def source_bindings(self):
        return {key: source["bindings"] for key, source in self.effective["sources"].items()}

    @property
    def project_bindings(self):
        return {(p["sourceId"], p["projectId"]): p["bindings"] for p in self.effective["projects"]}


def source_paths(loaded: LoadedConfiguration, source_id=None, *, database=None, userdata=None, default_userdata: Path):
    """Select one registered source; explicit arguments override its private paths."""
    source_id = loaded.effective["selectedSource"] if source_id is None else validate_source_id(source_id)
    source = loaded.effective["sources"].get(source_id)
    if source is None:
        raise ConfigurationError("source is not registered")
    selected_userdata = Path(userdata) if userdata is not None else Path(source.get("userdata", default_userdata))
    if database is not None:
        selected_database = Path(database)
    elif userdata is not None:
        selected_database = selected_userdata / "statev2.sqlite"
    else:
        selected_database = Path(source.get("database", selected_userdata / "statev2.sqlite"))
    return source_id, selected_database, selected_userdata


def fallback() -> LoadedConfiguration:
    pack = bundled()
    raw = canonical_bytes(pack)
    effective = initial_effective()
    catalog = validate_effective(effective, {digest(raw): pack})
    return LoadedConfiguration(catalog, effective, {f'{pack["id"]}@{pack["version"]}': digest(raw)},
                               {digest(raw): pack}, None, None, reporting_instructions(catalog))


class ConfigurationStore:
    def __init__(self, path: str | Path):
        self.path = Path(path).absolute()
        self.root = self.path.parent / (self.path.name + ".d")

    def artifact(self, kind, identity):
        return self.root / kind / _hash(identity)

    def _content(self, kind, identity, maximum):
        try:
            raw = read_bytes(self.artifact(kind, identity), maximum)
        except OSError as exc:
            raise ConfigurationError(f"missing or unreadable {kind} artifact") from exc
        if digest(raw) != identity:
            raise ConfigurationError(f"corrupt {kind} content digest")
        return raw

    def _generation(self, identity):
        raw = self._content("generations", identity, MAX_CONFIG_BYTES)
        try:
            value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_nonfinite)
            _object(value, ("schemaVersion", "previous", "registry", "effective", "instructions"))
            if type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1:
                raise ConfigurationError("unsupported generation schema")
            if value["previous"] is not None:
                _hash(value["previous"])
            registry = value["registry"]
            if not isinstance(registry, dict) or len(registry) > MAX_REGISTRY:
                raise ConfigurationError("invalid version registry")
            snapshots = {}
            for key, content_digest in registry.items():
                if not isinstance(key, str) or not IDENTITY.fullmatch(key):
                    raise ConfigurationError("invalid registry identity")
                _hash(content_digest)
                pack_raw = self._content("snapshots", content_digest, MAX_PACK_BYTES)
                pack = parse_pack(pack_raw).pack
                if f'{pack["id"]}@{pack["version"]}' != key or canonical_bytes(pack) != pack_raw:
                    raise ConfigurationError("registry/snapshot identity mismatch")
                snapshots[content_digest] = pack
            catalog = validate_effective(value["effective"], snapshots)
            instructions = self._content("instructions", _hash(value["instructions"]), MAX_CONFIG_BYTES)
            if instructions != reporting_instructions(catalog):
                raise ConfigurationError("reporting instructions mismatch")
        except (TypeError, KeyError, RecursionError, UnicodeError, json.JSONDecodeError) as exc:
            raise ConfigurationError("invalid generation") from exc
        return LoadedConfiguration(catalog, value["effective"], registry, snapshots, identity, value["previous"], instructions)

    def load(self, *, allow_missing=False) -> LoadedConfiguration:
        try:
            pointer = read_json(self.path, 1024)
        except FileNotFoundError:
            if allow_missing and not self.path.is_symlink():
                return fallback()
            raise ConfigurationError("configuration file is missing") from None
        _object(pointer, ("schemaVersion", "generation"))
        if type(pointer["schemaVersion"]) is not int or pointer["schemaVersion"] != 1:
            raise ConfigurationError("unsupported configuration schema")
        current = self._generation(_hash(pointer["generation"]))
        if current.previous is not None:
            previous = self._generation(current.previous)
            if any(current.registry.get(key) != value for key, value in previous.registry.items()):
                raise ConfigurationError("registry lost or changed a previously activated identity")
        return current

    @contextmanager
    def lock(self):
        # Import lazily: portable validate/export must work without POSIX locking.
        try:
            import fcntl
        except ImportError as exc:
            raise ConfigurationError("configuration writes require POSIX flock; use portable validate/export here") from exc
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path.parent / ".t3-workflow.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ConfigurationError("configuration lock must be a regular file")
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise ConfigurationError("another configuration writer holds the directory lock") from exc
            yield
        finally:
            os.close(fd)

    def _atomic(self, path, raw):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".pending-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
            parent_fd = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _immutable(self, kind, raw):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        identity = digest(raw)
        path = self.artifact(kind, identity)
        if path.exists() or path.is_symlink():
            if self._content(kind, identity, max(MAX_CONFIG_BYTES, len(raw))) != raw:
                raise ConfigurationError("existing immutable content differs")
        else:
            self._atomic(path, raw)
        return identity

    def publish(self, old: LoadedConfiguration, effective: dict, snapshots: dict, registry: dict, *, checkpoint=lambda _: None):
        """Under lock, validate everything before writes; pointer replacement is last.

        checkpoint is an in-process fault-injection seam for recovery tests, never
        an environment flag or user-controlled instruction in the server.
        """
        catalog = validate_effective(effective, snapshots)
        instructions = reporting_instructions(catalog)
        instruction_path = str(self.artifact("instructions", digest(instructions)))
        if old.generation is not None and old.effective == effective and old.registry == registry:
            return {"changed": False, "generation": old.generation, "instructions": instruction_path, "warnings": [], "changes": configuration_diff(old, effective, registry)}
        validate_registry_size(registry)
        # Validate the complete permanent ledger, including inactive snapshots.
        for key, value in registry.items():
            if not IDENTITY.fullmatch(key) or value not in snapshots:
                raise ConfigurationError("invalid version registry")
            pack = validate_pack(snapshots[value]).pack
            if digest(canonical_bytes(pack)) != value or f'{pack["id"]}@{pack["version"]}' != key:
                raise ConfigurationError("registry/snapshot mismatch")
            if key in old.registry and old.registry[key] != value:
                raise ConfigurationError("same version has different normalized bytes")
        if any(registry.get(key) != value for key, value in old.registry.items()):
            raise ConfigurationError("permanent registry entries cannot be removed")
        generation = {"schemaVersion": 1, "previous": old.generation, "registry": registry,
                      "effective": effective, "instructions": digest(instructions)}
        raw = canonical_bytes(generation)
        if len(raw) > MAX_CONFIG_BYTES or len(instructions) > MAX_CONFIG_BYTES:
            raise ConfigurationError("generation/instructions exceed 4 MiB")
        for value in registry.values():
            self._immutable("snapshots", canonical_bytes(snapshots[value]))
        if old.generation is None:
            # Preserve the implicit bundled state as a real rollback target on
            # first activation, without ever publishing an intermediate pointer.
            baseline = {"schemaVersion": 1, "previous": None, "registry": old.registry,
                        "effective": old.effective, "instructions": self._immutable("instructions", old.instructions)}
            generation["previous"] = self._immutable("generations", canonical_bytes(baseline))
            raw = canonical_bytes(generation)
        self._immutable("instructions", instructions)
        identity = self._immutable("generations", raw)
        checkpoint("before-publish")
        self._atomic(self.path, canonical_bytes({"schemaVersion": 1, "generation": identity}))
        checkpoint("after-publish")
        return {"changed": True, "generation": identity, "instructions": instruction_path, "warnings": [], "changes": configuration_diff(old, effective, registry)}

    def rollback(self, *, checkpoint=lambda _: None):
        with self.lock():
            old = self.load()
            if old.previous is None:
                raise ConfigurationError("no previous generation to restore")
            previous = self._generation(old.previous)
            return self.publish(old, previous.effective, old.snapshots, old.registry, checkpoint=checkpoint)


def prepare(old: LoadedConfiguration, packs=(), *, pins=(), disable=(), active=(), settings=None, suggestions=None):
    effective, snapshots, registry = copy.deepcopy(old.effective), dict(old.snapshots), dict(old.registry)
    warnings = []
    for pin_only, drafts in ((False, packs), (True, pins)):
        for draft in drafts:
            result = validate_pack(draft)
            pack = result.pack
            value = digest(canonical_bytes(pack))
            key = f'{pack["id"]}@{pack["version"]}'
            if key in registry and registry[key] != value:
                raise ConfigurationError("same version has different normalized bytes: " + key)
            registry[key] = value
            snapshots[value] = pack
            if value not in effective["enabled"]:
                effective["enabled"].append(value)
            if not pin_only:
                effective["activeVersions"][pack["id"]] = pack["version"]
            warnings.extend(f'{pack["id"]}:{warning}' for warning in result.warnings)
    for key in disable:
        if not isinstance(key, str) or not IDENTITY.fullmatch(key) or key not in registry:
            raise ConfigurationError("disable requires a registered pack@version")
        value = registry[key]
        effective["enabled"] = [item for item in effective["enabled"] if item != value]
        pack_id, version = key.split("@")
        if effective["activeVersions"].get(pack_id) == version:
            del effective["activeVersions"][pack_id]
    for key in active:
        if not isinstance(key, str) or not IDENTITY.fullmatch(key):
            raise ConfigurationError("active requires pack@version")
        pack_id, version = key.split("@")
        effective["activeVersions"][pack_id] = version
    if settings is not None:
        _object(settings, ("selectedSource", "sources", "projects"))
        effective.update(copy.deepcopy(settings))
    if suggestions is not None:
        if not isinstance(suggestions, str) or not re.fullmatch(ID_PATTERN, suggestions):
            raise ConfigurationError("suggestion selection requires a pack ID")
        version = effective["activeVersions"].get(suggestions)
        pack = next((p for p in snapshots.values() if p["id"] == suggestions and p["version"] == version), None)
        if pack is None:
            raise ConfigurationError("suggested binding pack is not active")
        sources = effective["sources"]
        selected = validate_source_id(effective["selectedSource"])
        if not isinstance(sources, dict) or selected not in sources:
            raise ConfigurationError("selected source is not registered")
        source = sources[selected]
        _object(source, ("bindings",), ("database", "userdata"))
        if not isinstance(source["bindings"], dict):
            raise ConfigurationError("source bindings must be an object")
        bindings = {}
        for field, target in pack.get("suggestedBindings", {}).items():
            bindings[field] = f'{pack["id"]}/{target}' if target is not None and "/" not in target else target
        effective["sources"][effective["selectedSource"]]["bindings"].update(bindings)
    validate_registry_size(registry)
    catalog = validate_effective(effective, snapshots)
    warnings.extend(compatibility_diff(old.catalog, catalog, registered=old.registry))
    return effective, snapshots, registry, sorted(set(warnings))


def selected_export(catalog: Catalog, selections: list[str]) -> Catalog:
    """Export only explicit identities plus their typed workflow dependencies.

    Suggested bindings are inert author hints, so they are not dependency roots.
    The returned portable copies omit suggestions and recompute public digests.
    """
    available = {f'{p["id"]}@{p["version"]}': p for p in catalog.packs}
    chosen = {}
    def include(key):
        if key not in available:
            raise ConfigurationError("export pack/version is not enabled")
        if key in chosen:
            return
        pack = available[key]
        chosen[key] = pack
        for workflow in pack["workflows"]:
            for ref in workflow.get("references", []):
                if ref["kind"] != "workflow":
                    continue
                pack_id = ref.get("packId", pack["id"])
                version = ref.get("version") or (pack["version"] if pack_id == pack["id"] else catalog.active_versions.get(pack_id))
                include(f'{pack_id}@{version}')
    for selection in selections:
        if not isinstance(selection, str) or not IDENTITY.fullmatch(selection):
            raise ConfigurationError("export requires explicit pack@version selections")
        include(selection)
    if not chosen:
        raise ConfigurationError("select at least one public pack for export")
    active = {key: value for key, value in catalog.active_versions.items() if f"{key}@{value}" in chosen}
    # Suggestions configure a local setup, not reference navigation. Omitting
    # these inert hints avoids pulling unrelated packs into an offline export.
    return reference_catalog(chosen.values(), active)


def reference_catalog(packs, active):
    """Portable definitions omit inert local-setup suggestions and rehash copies."""
    public = copy.deepcopy(list(packs))
    for pack in public:
        pack.pop("suggestedBindings", None)
    return Catalog(public, active)


def configuration_diff(old: LoadedConfiguration, effective: dict, registry: dict) -> dict:
    """Exact local change summary; never used in HTTP or portable documents."""
    before = {key for key, value in old.registry.items() if value in old.effective["enabled"]}
    after = {key for key, value in registry.items() if value in effective["enabled"]}
    return {"enabledAdded": sorted(after - before), "enabledRemoved": sorted(before - after),
            "registeredAdded": sorted(registry.keys() - old.registry.keys()),
            "effectiveFields": {key: {"before": old.effective[key], "after": effective[key]}
                                for key in ("activeVersions", "selectedSource", "sources", "projects")
                                if old.effective[key] != effective[key]}}
