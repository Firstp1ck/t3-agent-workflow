#!/usr/bin/env python3
"""Validate, activate, diagnose and export workflow packs. No service installation."""
from __future__ import annotations

import argparse
import copy
import json
import os
from pathlib import Path
import re
import selectors
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request

from assemble import export_reference
from catalog import MAX_PACK_BYTES, ValidationError, parse_pack, validate_pack
from configuration import (ConfigurationError, ConfigurationStore,
                           decode_json, default_config_path, fallback, prepare, read_bytes, read_json, reference_catalog, selected_export, source_paths)


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    root.add_argument("--config", type=Path, help="explicit private config pointer; otherwise XDG user default")
    commands = root.add_subparsers(dest="command", required=True)
    report = commands.add_parser('report', help='report explicit workflow node transitions for the exact native execution')
    report.add_argument('--provider', required=True, choices=['claude', 'codex', 'antigravity', 'pi'])
    report.add_argument('--session', required=True)
    report.add_argument('--run', required=True)
    report.add_argument('--project', required=True, type=Path)
    report.add_argument('--workflow', required=True)
    report.add_argument('--steps', required=True, help='JSON object of node IDs to canonical states')
    hook = commands.add_parser('_hook', help=argparse.SUPPRESS)
    hook.add_argument('--provider', required=True, choices=['claude', 'codex', 'antigravity', 'pi'])
    hook.add_argument('--event', required=True, choices=['start', 'stop', 'waiting', 'error', 'close'])
    hook.add_argument('--project', required=True, type=Path)
    hook.add_argument('--workflow', help=argparse.SUPPRESS)
    setup = commands.add_parser('setup', help='configure, install project reporting and start/reuse a verified local monitor')
    setup.add_argument('--pack', type=Path, action='append', default=[], help='explicit workflow pack to activate')
    setup.add_argument('--workflow', help='explicit root workflow binding; existing defaults otherwise')
    setup.add_argument('--project', type=Path, help='install scoped reporting references in this project\'s AGENTS.md and CLAUDE.md')
    setup.add_argument('--project-id', help='exact T3 project ID when binding an explicit workflow to one project')
    setup.add_argument('--userdata', type=Path, help='explicit T3 userdata directory; configured or standard path otherwise')
    setup.add_argument('--database', type=Path, help='explicit T3 projection database')
    setup.add_argument('--port', type=int, default=8876, help='preferred loopback port; occupied ports get an OS-assigned alternative')
    setup.add_argument('--no-tailscale', action='store_true', help='keep setup local; remove only its unchanged owned Serve route')
    setup.add_argument('--tailscale-port', type=int, help='specific tailnet HTTPS port; never replace an existing service')
    setup.add_argument('--no-start', action='store_true', help='configure and install reporting without starting a process')
    setup.add_argument('--stop', action='store_true', help='stop only the verified setup-owned monitor')
    for name in ("validate", "configure"):
        command = commands.add_parser(name)
        command.add_argument("--pack", type=Path, action="append", default=[], help="enable and make this draft's version active")
        command.add_argument("--pin", type=Path, action="append", default=[], help="enable a draft for exact pins without changing active version")
        command.add_argument("--disable", action="append", default=[], metavar="PACK@VERSION")
        command.add_argument("--active", action="append", default=[], metavar="PACK@VERSION")
        command.add_argument("--settings", type=Path, help="complete selectedSource/sources/projects registration document")
        command.add_argument("--use-suggestions", metavar="PACK", help="explicitly copy this active pack's suggestions to selected source bindings")
        if name == "configure":
            command.add_argument("--rollback", action="store_true", help="restore previous effective configuration, retaining registry")
    doctor = commands.add_parser("doctor")
    doctor.add_argument("--source-check", action="store_true", help="deliberately sample the selected real source through Landlock, aggregate output only")
    doctor.add_argument("--database", type=Path)
    doctor.add_argument("--userdata", type=Path)
    doctor.add_argument("--source", help="explicit registered source ID")
    doctor.add_argument("--smoke", action="store_true", help="exercise disposable SQLite and HTTP on an ephemeral port")
    doctor.add_argument("--smoke-port", type=int, default=0, help="fixture HTTP port, default 0; 8876 forbidden; collision never replaces a process")
    doctor.add_argument("--_probe", action="store_true", help=argparse.SUPPRESS)
    export = commands.add_parser("export")
    export.add_argument("--pack", type=Path, action="append", default=[], help="explicit public draft set, bypassing private config")
    export.add_argument("--select", action="append", default=[], metavar="PACK@VERSION", help="explicit enabled public pack set, plus typed reference dependencies")
    export.add_argument("--workflow", required=True, help="full pack[@version]/workflow reference")
    export.add_argument("--output", required=True, type=Path)
    return root


def read_draft(path):
    return parse_pack(read_bytes(path, MAX_PACK_BYTES)).pack


def _prepare(args, old):
    settings = read_json(args.settings) if args.settings is not None else None
    if args.settings is not None and not isinstance(settings, dict):
        raise ConfigurationError("settings must be an object")
    return prepare(old, [read_draft(path) for path in args.pack],
                   pins=[read_draft(path) for path in args.pin], disable=args.disable, active=args.active,
                   settings=settings, suggestions=args.use_suggestions)


def probe(args):
    """Runs only in a child. Landlock precedes configuration and source reads."""
    import monitor
    from evidence import PROGRESS
    result = {"configuration": "unknown", "connection": "not-requested", "readOnlyPlatform": "unknown",
              "structuredPlan": "unknown", "markers": "unknown", "runtimeRole": "unsupported",
              "planStatuses": {"observation": "unknown", "recognized": [], "unrecognizedPresent": False, "scope": "sampled-preview"}}
    try:
        abi = monitor.restrict_filesystem_writes()
    except monitor.FilesystemRestrictionError:
        result["readOnlyPlatform"] = "unsupported"
        return result
    result["readOnlyPlatform"] = f"landlock-abi-{abi}"
    try:
        loaded = ConfigurationStore(args.config or default_config_path()).load(allow_missing=args.config is None)
    except (ValueError, OSError):
        result["configuration"] = "invalid"
        return result
    result["configuration"] = "valid-fixed-generation" if loaded.generation else "bundled-default"
    if args.source_check:
        source_id, database, userdata = source_paths(loaded, args.source, database=args.database,
                                                    userdata=args.userdata, default_userdata=monitor.DEFAULT_USERDATA)
        state = monitor.StateSampler(database, userdata, catalog=loaded.catalog, source_id=source_id,
                                     source_bindings=loaded.source_bindings, project_bindings=loaded.project_bindings).state()
        result["connection"] = state["connection"]["status"]
        agents = state["agents"]
        inspected = sum(a["planAvailability"] == "inspected" for a in agents)
        unreadable = sum(a["planAvailability"] == "unreadable" for a in agents)
        marked = sum(a["workflow"]["resolution"] == "explicit-marker" for a in agents)
        statuses = {step["status"] for agent in agents for step in agent["taskPlan"]}
        recognized = sorted(statuses & PROGRESS.keys())
        result["planStatuses"] = {"observation": "observed" if statuses else "unknown", "recognized": recognized,
                                  "unrecognizedPresent": bool(statuses - PROGRESS.keys()), "scope": "sampled-preview"}
        result.update({"agentCount": len(agents), "inspectedPlanCount": inspected, "unreadablePlanCount": unreadable,
                       "resolvedMarkerCount": marked, "structuredPlan": "observed" if inspected else "unknown",
                       "markers": "observed" if marked else "unknown"})
    return result


def start_fixture_server(config: Path, port: int):
    """Bounded subprocess handshake. Returns exact process handle and actual port."""
    proc = subprocess.Popen([sys.executable, "-B", str(Path(__file__).with_name("monitor.py")),
                             "--config", str(config), "--port", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stderr, selectors.EVENT_READ)
            pending = b""
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                for key, _ in selector.select(timeout=.2):
                    data = os.read(key.fd, 4096)
                    if not data:
                        raise ConfigurationError("fixture server did not start; platform/configuration/port unavailable")
                    pending = (pending + data)[-8192:]
                    match = re.search(rb"serving http://127\.0\.0\.1:(\d+)/", pending)
                    if match:
                        return proc, int(match[1])
                if proc.poll() is not None:
                    break
        raise ConfigurationError("fixture server startup timed out or port unavailable")
    except BaseException:
        stop_fixture_server(proc)
        raise


def stop_fixture_server(proc):
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    proc.stderr.close()


def fixture_smoke(loaded, port=0):
    """Disposable minimal T3 projection; never imports tests or real userdata."""
    from adapters.t3 import REQUIRED_COLUMNS
    if not 0 <= port <= 65535 or port == 8876:
        raise ConfigurationError("fixture port must be 0..65535 and never 8876")
    with tempfile.TemporaryDirectory(prefix="workflow-doctor-") as temporary:
        folder = Path(temporary)
        db = sqlite3.connect(folder / "statev2.sqlite")
        proc = None
        try:
            for table, columns in REQUIRED_COLUMNS.items():
                definitions = ",".join(f'{column} {"INTEGER" if column in ("schema_version", "last_sequence", "ordinal") else "TEXT"}' for column in sorted(columns))
                db.execute(f"CREATE TABLE {table} ({definitions})")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO orchestration_v2_projection_metadata (projection_name,schema_version,last_sequence) VALUES ('thread-projections',2,1)")
            pack = next((p for p in loaded.catalog.packs if loaded.catalog.active_versions.get(p["id"]) == p["version"]), None)
            if pack is None:
                raise ConfigurationError("fixture smoke needs one active workflow")
            workflow = pack["workflows"][0]
            marker = f'[workflow:{pack["id"]}/{workflow["id"]}/{workflow["entryNode"]}] Fixture step'
            stamp = "2026-01-01T00:00:00Z"
            db.execute("INSERT INTO orchestration_v2_projection_threads (thread_id,project_id,title,default_provider,created_at,updated_at,payload_json) VALUES ('fixture','fixture','Fixture','codex',?,?, '{}')", (stamp, stamp))
            db.execute("INSERT INTO orchestration_v2_projection_runs (run_id,thread_id,ordinal,provider,status,payload_json) VALUES ('run','fixture',1,'codex','running','{}')")
            db.execute("INSERT INTO orchestration_v2_projection_plans (plan_id,thread_id,run_id,payload_json) VALUES ('plan','fixture','run',?)",
                       (json.dumps({"steps": [{"text": marker, "status": "in_progress"}]}),))
            db.commit()
            settings = {"selectedSource": "fixture", "sources": {"fixture": {"bindings": {}, "userdata": str(folder), "database": str(folder / "statev2.sqlite")}}, "projects": []}
            effective = copy.deepcopy(loaded.effective)
            effective.update(settings)
            store = ConfigurationStore(folder / "config.json")
            with store.lock():
                store.publish(fallback(), effective, loaded.snapshots, loaded.registry)
            proc, actual = start_fixture_server(store.path, port)
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(f"http://127.0.0.1:{actual}/health", timeout=5) as response:
                healthy = response.status == 200
            with opener.open(f"http://127.0.0.1:{actual}/api/state", timeout=5) as response:
                state = json.load(response)
            progress = state["agents"][0]["reportedProgress"] if state["agents"] else {}
            return {"status": "passed" if healthy and progress == {workflow["entryNode"]: "ongoing"} else "failed",
                    "port": actual, "scope": "disposable-fixture-only", "liveVerification": False}
        finally:
            if proc is not None:
                stop_fixture_server(proc)
            db.close()


def doctor(args):
    if any(value is not None for value in (args.database, args.userdata, args.source)) and not args.source_check:
        raise ConfigurationError("source arguments require deliberate --source-check")
    if not 0 <= args.smoke_port <= 65535 or args.smoke_port == 8876 or (args.smoke_port and not args.smoke):
        raise ConfigurationError("smoke port requires --smoke, range 0..65535, never 8876")
    command = [sys.executable, "-B", str(Path(__file__).resolve())]
    if args.config:
        command.extend(["--config", str(args.config)])
    command.extend(["doctor", "--_probe"])
    if args.source_check:
        command.append("--source-check")
    for name in ("database", "userdata", "source"):
        value = getattr(args, name)
        if value is not None:
            command.extend(["--" + name, str(value)])
    result = subprocess.run(command, capture_output=True, text=True, timeout=30)
    if result.returncode and not result.stdout:
        raise ConfigurationError("read-only diagnostic subprocess failed")
    report = json.loads(result.stdout)
    if args.smoke:
        if report["configuration"] == "invalid" or report["readOnlyPlatform"] == "unsupported":
            report["fixture"] = {"status": "not-run", "reason": "configuration or read-only platform unavailable", "liveVerification": False}
            return report
        loaded = ConfigurationStore(args.config or default_config_path()).load(allow_missing=args.config is None)
        try:
            report["fixture"] = fixture_smoke(loaded, args.smoke_port)
        except ConfigurationError as exc:
            report["fixture"] = {"status": "failed", "reason": str(exc), "liveVerification": False}
    return report


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command in ('report', '_hook'):
            import reports
            store = ConfigurationStore((args.config or default_config_path()).expanduser().absolute())
            if args.command == 'report':
                if len(args.steps.encode()) > reports.MAX_INPUT:
                    raise ValueError('report input exceeds byte limit')
                updates = reports.report_steps(store.load().catalog, args.workflow, decode_json(args.steps))
                record, _ = reports.write(store.root / 'live.sqlite', args.provider, args.session, args.project,
                                          'report', run=args.run, updates=updates)
                print(json.dumps({'status': 'reported', 'run': record['run'], 'stepCount': len(updates)}))
            else:
                raw = sys.stdin.buffer.read(reports.MAX_INPUT + 1)
                if len(raw) > reports.MAX_INPUT:
                    raise ValueError('hook input exceeds byte limit')
                command = [sys.executable, '-B', str(Path(__file__).resolve()), '--config', str(store.path)]
                print(json.dumps(reports.hook(store.root / 'live.sqlite', args.provider, args.event,
                                             decode_json(raw), args.project, command, args.workflow)))
            return 0
        if args.command == 'setup':
            from setup import setup
            print(json.dumps(setup(args), sort_keys=True))
            return 0
        if args.command == "doctor":
            report = probe(args) if args._probe else doctor(args)
            print(json.dumps(report, sort_keys=True))
            return 1 if report.get("configuration") == "invalid" or report.get("readOnlyPlatform") == "unsupported" or report.get("fixture", {}).get("status") == "failed" or report.get("connection") in ("unavailable", "stale") else 0
        store = ConfigurationStore(args.config or default_config_path())
        if args.command == "export":
            if args.pack:
                if args.select:
                    raise ConfigurationError("choose draft --pack or configured --select, not both")
                packs = [read_draft(path) for path in args.pack]
                versions = {}
                for pack in packs:
                    if pack["id"] in versions:
                        raise ConfigurationError("draft export accepts one version per pack; use configured --select for pins")
                    versions[pack["id"]] = pack["version"]
                catalog = reference_catalog(packs, versions)
            else:
                loaded = store.load(allow_missing=args.config is None)
                catalog = selected_export(loaded.catalog, args.select)
            warnings = sorted(f'{p["id"]}:{w}' for p in catalog.packs for w in validate_pack(p).warnings)
            size = export_reference(catalog, args.workflow, args.output)
            print(json.dumps({"bytes": size, "packs": sorted(catalog.digests), "warnings": warnings}, sort_keys=True))
            return 0
        if args.command == "validate":
            old = store.load(allow_missing=args.config is None or bool(args.pack or args.pin or args.settings))
            effective, snapshots, registry, warnings = _prepare(args, old)
            print(json.dumps({"valid": True, "enabledVersions": sorted(key for key, value in registry.items() if value in effective["enabled"]), "activeVersions": effective["activeVersions"], "warnings": warnings}, sort_keys=True))
            return 0
        if args.rollback:
            if any((args.pack, args.pin, args.disable, args.active, args.settings, args.use_suggestions)):
                raise ConfigurationError("rollback cannot be combined with configuration edits")
            report = store.rollback()
        else:
            with store.lock():
                old = store.load(allow_missing=True)
                effective, snapshots, registry, warnings = _prepare(args, old)
                report = store.publish(old, effective, snapshots, registry)
                report["warnings"] = warnings
        report["restartRequired"] = bool(report["changed"])
        print(json.dumps(report, sort_keys=True))
        return 0
    except (ValueError, OSError, sqlite3.Error, RecursionError, subprocess.SubprocessError) as exc:
        # OSError strings can contain private paths. Validation errors already use
        # bounded identifiers, but arbitrary JSON/parser errors must stay private.
        message = str(exc) if isinstance(exc, ConfigurationError) else "validation, file access or bounded subprocess operation failed"
        if isinstance(exc, ValidationError):
            message = str(exc)
        if args.command in ('report', '_hook') and type(exc) is ValueError:
            message = 'local observation rejected: ' + str(exc)
        print("workflow: " + message, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
