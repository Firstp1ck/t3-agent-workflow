#!/usr/bin/env python3
"""Read-only live companion server for the T3 agent workflow page.

Reads T3's V2 projection tables from ``statev2.sqlite`` through a read-only
connection and serves a sanitized snapshot using API contract v1 on 127.0.0.1.
Standard library only.

The module has no import-time side effects. ``main()`` first restricts the
process to read-only filesystem access with Linux Landlock, then opens the
database and starts the server.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import ctypes
import errno
import json
import os
import platform
import re
import signal
import sqlite3
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterable

API_SCHEMA_VERSION = 1
REFRESH_MS = 2000
FULL_REFRESH_MAX_AGE_S = 30.0
MAX_ROOTS = 80
MAX_AGENTS = 400
MAX_SHELL_ROWS = 20000
MAX_SUBAGENT_ROWS = 4000
MAX_PENDING_ROWS = 4000
MAX_PLAN_PAYLOAD_BYTES = 256 * 1024
MAX_PLAN_STEPS = 25
MAX_STEP_TEXT = 240
MAX_TITLE = 200
MAX_LABEL = 80
MAX_ID = 200
MAX_LINEAGE_DEPTH = 32
# One response bound for producer and consumer (index.html MAX_BODY_CHARS). The
# largest valid state, 400 agents with 25 steps of 240 four-byte characters plus
# every other bounded field, measured 10.7 MB; tests pin that it fits.
MAX_JSON_BODY = 16 * 1024 * 1024
SQLITE_BUSY_TIMEOUT_S = 1.0
QUERY_DEADLINE_S = 1.5
IN_CHUNK = 400

MAX_SETTINGS_BYTES = 2 * 1024 * 1024
MAX_THEME_BYTES = 12 * 1024 * 1024
MAX_BACKGROUND_BYTES = 6 * 1024 * 1024
# Base64 of MAX_BACKGROUND_BYTES plus the longest "data:image/<kind>;base64," prefix;
# index.html MAX_BACKGROUND_CHARS uses the same number.
MAX_BACKGROUND_URL_CHARS = 4 * ((MAX_BACKGROUND_BYTES + 2) // 3) + len("data:image/avif;base64,")
MAX_FTYP_BYTES = 4096
MAX_INDEX_BYTES = 6 * 1024 * 1024
THEME_CACHE_S = 5.0
REQUEST_SOCKET_TIMEOUT_S = 10.0

DEFAULT_PORT = 8876
DEFAULT_USERDATA = Path.home() / ".t3" / "userdata"

PROVIDER_LABELS = {
    "codex": "Codex",
    "claudeAgent": "Claude Code",
    "pi": "Pi",
    "antigravity": "Antigravity",
}

ROLE_IDS = frozenset({
    "main", "worker", "reviewer", "researcher", "scout", "designer", "tester",
    "oracle", "general-purpose", "Explore", "delegate", "web-fetch",
})
# Copied from the mainNodes and role-node registries in agent-workflow.html.
MAIN_NODE_IDS = frozenset({
    "start", "step-1", "step-2", "step-3", "step-4", "step-5", "authorization",
    "ask", "step-6", "direct", "child", "step-7", "passed", "review-needed",
    "review-brief", "review-first", "review-findings", "review-fixes-needed",
    "review-fix", "review-recheck", "review-clear", "review-blocked", "step-8",
    "done",
})
ROLE_NODE_IDS = frozenset({
    "role-start", "role-step-1", "role-step-2", "role-step-3", "role-step-4",
    "role-step-5", "role-gate", "role-gap", "role-handoff", "role-parent",
})

# The first five match the partial recovery index on runs, so selection can use it.
RUN_ACTIVE_INDEXED = ("queued", "preparing", "starting", "running", "waiting")
RUN_ACTIVE = frozenset(RUN_ACTIVE_INDEXED) | {"pending"}
# Active statuses of a turn that has started; a queued turn has not.
RUN_CURRENT_ACTIVE = RUN_ACTIVE - {"queued"}
SUBAGENT_ACTIVE = frozenset({"running", "pending", "queued", "starting", "waiting"})

RUN_ACTIVITY = {
    "queued": "Turn queued",
    "pending": "Turn pending",
    "preparing": "Turn preparing",
    "starting": "Turn starting",
    "running": "Turn running",
    "waiting": "Turn waiting",
    "completed": "Turn completed",
    "failed": "Turn failed",
    "cancelled": "Turn cancelled",
    "interrupted": "Turn interrupted",
    "rolled_back": "Turn rolled back",
    "idle": "Turn idle",
}
SUBAGENT_ACTIVITY = {
    "running": "Delegate running",
    "pending": "Delegate pending",
    "queued": "Delegate queued",
    "starting": "Delegate starting",
    "waiting": "Delegate waiting",
    "completed": "Delegate completed",
    "failed": "Delegate failed",
    "cancelled": "Delegate cancelled",
    "interrupted": "Delegate interrupted",
    "idle": "Delegate idle",
}
# T3's ProviderRequestKind values that ask the user to allow an action, plus the older "approval".
APPROVAL_REQUEST_KINDS = frozenset({"approval", "command", "file-read", "file-change", "permission"})
INPUT_REQUEST_KINDS = frozenset({"user_input", "mcp-elicitation"})
STEP_PROGRESS = {
    "completed": "finished",
    "running": "ongoing",
    "in_progress": "ongoing",
    "inProgress": "ongoing",
    "active": "ongoing",
    "blocked": "blocked",
    "failed": "failed",
}
UNKNOWN_STEP = "Unknown workflow position"
ROOT_TITLE = "Untitled task"
# Neutral labels for threads whose own title may hold a delegation prompt.
CHILD_TITLE = "Delegated task"
FORK_TITLE = "Forked task"

REQUIRED_COLUMNS = {
    "orchestration_v2_projection_metadata": {"projection_name", "schema_version", "last_sequence"},
    "orchestration_v2_projection_threads": {
        "thread_id", "project_id", "title", "default_provider", "created_at",
        "updated_at", "archived_at", "deleted_at", "payload_json",
    },
    "orchestration_v2_projection_runs": {
        "run_id", "thread_id", "ordinal", "provider", "status", "payload_json",
    },
    "orchestration_v2_projection_subagents": {
        "subagent_id", "thread_id", "provider", "child_thread_id", "origin",
        "status", "started_at", "updated_at", "payload_json",
    },
    "orchestration_v2_projection_plans": {"plan_id", "thread_id", "run_id", "payload_json"},
    "orchestration_v2_projection_runtime_requests": {"thread_id", "node_id", "kind", "status"},
    "orchestration_v2_projection_nodes": {"node_id", "run_id"},
    "projection_projects": {"project_id", "title"},
}
SUPPORTED_PROJECTION_SCHEMA = 2

MARKER_RE = re.compile(r"\[workflow:([A-Za-z][A-Za-z-]{0,31})/([a-z][a-z0-9-]{0,31})\]")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")
# Validators are used with fullmatch: "$" would also accept a trailing newline.
TIMESTAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})?")
STATUS_TOKEN_RE = re.compile(r"[A-Za-z_-]{1,32}")
VERSION_RE = re.compile(r"[0-9A-Za-z][0-9A-Za-z.+-]{0,63}")


class SchemaError(Exception):
    """The database does not have the observed V2 projection layout."""


class QueryDeadline(Exception):
    """A snapshot read exceeded QUERY_DEADLINE_S."""


# ---------------------------------------------------------------------------
# Text helpers


def clean_text(value: Any, limit: int) -> str | None:
    """Return ``value`` as single-line text of at most ``limit`` characters, or None."""
    if not isinstance(value, str):
        return None
    text = CONTROL_RE.sub(" ", value).strip()
    if not text:
        return None
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def clean_id(value: Any) -> str | None:
    if not isinstance(value, str) or not value or len(value) > MAX_ID:
        return None
    if CONTROL_RE.search(value):
        return None
    return value


def clean_timestamp(value: Any) -> str | None:
    if isinstance(value, str) and TIMESTAMP_RE.fullmatch(value):
        return value
    return None


def clean_status_token(value: Any) -> str:
    if isinstance(value, str) and STATUS_TOKEN_RE.fullmatch(value):
        return value
    return "unknown"


def iso_timestamp(epoch_s: float) -> str:
    return datetime.fromtimestamp(epoch_s, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def provider_identity(raw: Any) -> tuple[str, str]:
    if isinstance(raw, str) and raw in PROVIDER_LABELS:
        return raw, PROVIDER_LABELS[raw]
    return "other", "Other"


# ---------------------------------------------------------------------------
# SQLite access


def open_readonly(database: Path, deadline_s: float = QUERY_DEADLINE_S) -> sqlite3.Connection:
    """Open ``database`` read-only with bounded busy wait and query time.

    Uses ``mode=ro`` (never ``immutable``, so WAL changes stay visible) and
    ``PRAGMA query_only``. Every statement is interrupted once ``deadline_s``
    has elapsed since opening. Raises sqlite3.Error when the file cannot be
    opened; a missing file is never created.

    SQL read-only mode alone can still create ``-wal``/``-shm`` sidecars for a
    WAL database whose writer has closed. The CLI prevents that by applying
    ``restrict_filesystem_writes()`` before any database is opened.
    """
    uri = Path(database).absolute().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=SQLITE_BUSY_TIMEOUT_S,
                           isolation_level=None, check_same_thread=False)
    try:
        # Sort and index scratch stays in memory; temp files would be denied under Landlock.
        conn.execute("PRAGMA temp_store=MEMORY")
        conn.execute("PRAGMA query_only=ON")
        deadline = time.monotonic() + deadline_s
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 5000)
    except BaseException:
        conn.close()
        raise
    return conn


def check_schema(conn: sqlite3.Connection) -> None:
    for table, required in REQUIRED_COLUMNS.items():
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        missing = required - columns
        if missing:
            raise SchemaError(f"{table} lacks expected columns")


def read_sequence(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT schema_version, last_sequence FROM orchestration_v2_projection_metadata "
        "WHERE projection_name = 'thread-projections'"
    ).fetchone()
    if row is None or row[0] != SUPPORTED_PROJECTION_SCHEMA or not isinstance(row[1], int):
        raise SchemaError("unsupported thread-projections schema version")
    return row[1]


def chunks(items: list[str], size: int = IN_CHUNK) -> Iterable[list[str]]:
    for start in range(0, len(items), size):
        yield items[start:start + size]


def placeholders(count: int) -> str:
    return ",".join("?" * count)


def json_typed(column: str, path: str, json_type: str) -> str:
    # The outer CASE keeps SQLite from raising on malformed payload JSON. The
    # type guard matters because json_extract returns objects and arrays as
    # JSON text, which would otherwise pass for an ordinary string.
    return (f"CASE WHEN json_valid({column}) THEN CASE WHEN json_type({column}, '{path}') = '{json_type}' "
            f"THEN json_extract({column}, '{path}') END END")


def json_text(column: str, path: str) -> str:
    """SQL expression for a scalar JSON string at ``path``, else NULL."""
    return json_typed(column, path, "text")


def json_array(column: str, path: str) -> str:
    """SQL expression for the JSON text of an array at ``path``, else NULL."""
    return json_typed(column, path, "array")


def latest_subagent_clause(alias: str = "s") -> str:
    """Keep independent native tasks and the newest record for each linked child."""
    return (
        f"({alias}.child_thread_id IS NULL OR NOT EXISTS ("
        "SELECT 1 FROM orchestration_v2_projection_subagents newer "
        f"WHERE newer.child_thread_id = {alias}.child_thread_id AND ("
        f"COALESCE(newer.updated_at, '') > COALESCE({alias}.updated_at, '') OR ("
        f"COALESCE(newer.updated_at, '') = COALESCE({alias}.updated_at, '') "
        f"AND newer.subagent_id > {alias}.subagent_id))))"
    )


def lineage_relationship(column: str) -> str:
    """SQL expression for a thread's relationship to its parent.

    NULL means an explicit null relationship, an ordinary root. An unreadable
    or non-string lineage gives '' so that it never counts as a root whose
    title is known to be user-facing.
    """
    path = "$.lineage.relationshipToParent"
    return (f"CASE WHEN json_valid({column}) THEN CASE json_type({column}, '{path}') "
            f"WHEN 'text' THEN json_extract({column}, '{path}') WHEN 'null' THEN NULL ELSE '' END ELSE '' END")


# ---------------------------------------------------------------------------
# Snapshot model


@dataclass
class ThreadShell:
    thread_id: str
    updated_at: str | None
    relationship: str | None
    parent_id: str | None
    children: list[str] = field(default_factory=list)


@dataclass
class RunInfo:
    run_id: str
    status: str
    provider: str | None
    model: str | None


@dataclass
class SubagentRow:
    subagent_id: str
    parent_thread_id: str
    child_thread_id: str | None
    provider: str | None
    status: str
    title: str | None
    model: str | None
    started_at: str | None
    updated_at: str | None


@dataclass
class FamilySelection:
    """Chosen family roots and their visible thread members in budget priority order."""

    roots: list[str]
    families: dict[str, list[str]]
    on_active_path: set[str]
    truncated: bool


@dataclass
class Snapshot:
    sequence: int
    agents: list[dict[str, Any]]
    truncated: bool


def load_shells(conn: sqlite3.Connection) -> tuple[dict[str, ThreadShell], bool]:
    rel = lineage_relationship("payload_json")
    parent = json_text("payload_json", "$.lineage.parentThreadId")
    rows = conn.execute(
        f"SELECT thread_id, updated_at, {rel}, {parent} FROM orchestration_v2_projection_threads "
        "WHERE deleted_at IS NULL AND archived_at IS NULL ORDER BY updated_at DESC LIMIT ?",
        (MAX_SHELL_ROWS + 1,),
    ).fetchall()
    partial = len(rows) > MAX_SHELL_ROWS
    shells: dict[str, ThreadShell] = {}
    for thread_id, updated_at, relationship, parent_id in rows[:MAX_SHELL_ROWS]:
        tid = clean_id(thread_id)
        if tid is None:
            partial = True
            continue
        shells[tid] = ThreadShell(tid, clean_timestamp(updated_at), relationship, clean_id(parent_id))
    for shell in shells.values():
        if shell.relationship == "subagent" and shell.parent_id in shells and shell.parent_id != shell.thread_id:
            shells[shell.parent_id].children.append(shell.thread_id)
    return shells, partial


def visible_parent(shell: ThreadShell, shells: dict[str, ThreadShell]) -> str | None:
    """Return the visible subagent parent of ``shell``, or None for roots and orphans."""
    if shell.relationship != "subagent" or shell.parent_id == shell.thread_id or shell.parent_id not in shells:
        return None
    return shell.parent_id


def family_root(thread_id: str, shells: dict[str, ThreadShell]) -> str | None:
    """Walk subagent lineage up to the topmost visible thread; None for cycles.

    The walk ends at an ordinary root or at an orphan whose parent is archived,
    deleted or missing. The orphan then heads its own family.
    """
    current = thread_id
    seen: set[str] = set()
    for _ in range(MAX_LINEAGE_DEPTH):
        if current in seen:
            return None
        seen.add(current)
        parent = visible_parent(shells[current], shells)
        if parent is None:
            return current
        current = parent
    return None


def active_thread_ids(conn: sqlite3.Connection, shells: dict[str, ThreadShell]) -> set[str]:
    """Return visible threads with an applicable active run or an active subagent record.

    A queued run counts only when it is its thread's latest run, matching the
    current-run selection, so an old queued row behind a newer finished turn
    does not keep a family active. Child threads named by active subagent
    records count only when their lineage names the same parent.
    """
    active: set[str] = set()
    rows = conn.execute(
        "SELECT r.thread_id, r.status, r.ordinal = (SELECT MAX(m.ordinal) FROM orchestration_v2_projection_runs m "
        "  WHERE m.thread_id = r.thread_id AND typeof(m.ordinal) = 'integer' AND typeof(m.run_id) = 'text') "
        "FROM orchestration_v2_projection_runs r "
        f"WHERE r.status IN ({placeholders(len(RUN_ACTIVE_INDEXED))}) "
        "AND typeof(r.run_id) = 'text' AND typeof(r.ordinal) = 'integer'",
        RUN_ACTIVE_INDEXED,
    )
    for thread_id, status, is_latest in rows:
        if thread_id in shells and (status != "queued" or is_latest == 1):
            active.add(thread_id)
    # "pending" is outside the indexed status list, so it gets its own query.
    rows = conn.execute(
        "SELECT DISTINCT thread_id FROM orchestration_v2_projection_runs WHERE status = 'pending' "
        "AND typeof(run_id) = 'text' AND typeof(ordinal) = 'integer'"
    )
    active.update(r[0] for r in rows if r[0] in shells)
    statuses = sorted(SUBAGENT_ACTIVE)
    rows = conn.execute(
        "SELECT s.thread_id, s.child_thread_id FROM orchestration_v2_projection_subagents s "
        f"WHERE s.status IN ({placeholders(len(statuses))}) AND {latest_subagent_clause()} "
        "ORDER BY s.updated_at DESC, s.subagent_id DESC LIMIT ?",
        (*statuses, MAX_SUBAGENT_ROWS),
    )
    for parent_id, child_id in rows:
        child = shells.get(child_id) if isinstance(child_id, str) else None
        if child_id == parent_id or (child is not None and (
                child.relationship != "subagent" or child.parent_id != parent_id)):
            continue
        if parent_id in shells:
            active.add(parent_id)
        if child is not None and child.relationship == "subagent" and child.parent_id == parent_id != child_id:
            active.add(child_id)
    return active


def active_path(shells: dict[str, ThreadShell], active: set[str]) -> set[str]:
    """Return active threads plus every visible ancestor on their lineage."""
    path: set[str] = set()
    for tid in active:
        current: str | None = tid
        for _ in range(MAX_LINEAGE_DEPTH):
            if current is None or current in path:
                break
            path.add(current)
            current = visible_parent(shells[current], shells)
    return path


def select_families(shells: dict[str, ThreadShell], active: set[str]) -> FamilySelection:
    """Pick roots (active first, then recent) and list each family's visible threads breadth-first."""
    on_path = active_path(shells, active)
    active_roots = {family_root(tid, shells) or tid for tid in active}

    def recency(tid: str) -> str:
        return shells[tid].updated_at or ""

    ordered_active = sorted(active_roots, key=recency, reverse=True)
    recent = [s.thread_id for s in shells.values()
              if s.relationship != "subagent" and s.thread_id not in active_roots]
    recent.sort(key=recency, reverse=True)
    truncated = len(ordered_active) > MAX_ROOTS

    assigned: set[str] = set()
    roots: list[str] = []
    families: dict[str, list[str]] = {}
    for root in (ordered_active + recent)[:MAX_ROOTS]:
        if root in assigned:
            continue
        order: list[str] = []
        queue = deque([root])
        assigned.add(root)
        while queue:
            tid = queue.popleft()
            order.append(tid)
            for child in sorted(shells[tid].children, key=recency, reverse=True):
                if child not in assigned:
                    assigned.add(child)
                    queue.append(child)
        roots.append(root)
        families[root] = order
    return FamilySelection(roots, families, on_path, truncated)


def budget_order(selection: FamilySelection) -> list[str]:
    """Return every selected thread in agent-budget priority order.

    Threads on an active lineage path in any family come before all settled
    threads, so a budget cut never drops active work to make room for
    history. Breadth-first order within each pass keeps parents ahead of
    their children.
    """
    threads = [tid for root in selection.roots for tid in selection.families[root]]
    return ([tid for tid in threads if tid in selection.on_active_path]
            + [tid for tid in threads if tid not in selection.on_active_path])


def load_thread_details(conn: sqlite3.Connection, ids: list[str]) -> dict[str, dict[str, Any]]:
    model = json_text("payload_json", "$.modelSelection.model")
    details: dict[str, dict[str, Any]] = {}
    for part in chunks(ids):
        rows = conn.execute(
            f"SELECT thread_id, project_id, title, default_provider, created_at, updated_at, {model} "
            f"FROM orchestration_v2_projection_threads WHERE thread_id IN ({placeholders(len(part))})",
            part,
        )
        for thread_id, project_id, title, provider, created_at, updated_at, model_name in rows:
            details[thread_id] = {
                "project_id": project_id,
                "title": clean_text(title, MAX_TITLE),
                "provider": provider,
                "created_at": clean_timestamp(created_at),
                "updated_at": clean_timestamp(updated_at),
                "model": clean_text(model_name, MAX_LABEL),
            }
    return details


def load_lineage(conn: sqlite3.Connection, ids: set[str]) -> dict[str, tuple[Any, str | None]]:
    """Return (relationship, parent) for ``ids`` whether or not they are archived or deleted."""
    rel = lineage_relationship("payload_json")
    parent = json_text("payload_json", "$.lineage.parentThreadId")
    found: dict[str, tuple[Any, str | None]] = {}
    for part in chunks(sorted(ids)):
        rows = conn.execute(
            f"SELECT thread_id, {rel}, {parent} FROM orchestration_v2_projection_threads "
            f"WHERE thread_id IN ({placeholders(len(part))})",
            part,
        )
        for thread_id, relationship, parent_id in rows:
            found[thread_id] = (relationship, clean_id(parent_id))
    return found


def user_titled_forks(conn: sqlite3.Connection, shells: dict[str, ThreadShell], forks: list[str]) -> set[str]:
    """Return the forks whose title derives from a user-facing root title.

    T3 titles a fork ``<source title> fork`` unless given one, so a fork of a
    delegated child carries that child's prompt-derived title. A fork's title
    is shown only when its whole fork chain leads to an ordinary root.
    Unknown or over-deep lineage counts as unsafe.
    """
    known: dict[str, tuple[Any, str | None]] = {}

    def lineage(tid: str) -> tuple[Any, str | None] | None:
        shell = shells.get(tid)
        return (shell.relationship, shell.parent_id) if shell is not None else known.get(tid)

    def verdict(tid: str) -> bool | str:
        """True or False when decided, otherwise the ancestor ID still to look up."""
        current: str | None = tid
        seen: set[str] = set()
        for _ in range(MAX_LINEAGE_DEPTH):
            if current is None or current in seen:
                return False
            seen.add(current)
            entry = lineage(current)
            if entry is None:
                return current
            relationship, parent = entry
            if relationship is None:
                return True
            if relationship != "fork":
                return False
            current = parent
        return False

    unresolved = set(forks)
    looked_up: set[str] = set()
    result: set[str] = set()
    for _ in range(MAX_LINEAGE_DEPTH + 1):
        missing: set[str] = set()
        for tid in list(unresolved):
            outcome = verdict(tid)
            if isinstance(outcome, str) and outcome not in looked_up:
                missing.add(outcome)
                continue
            unresolved.discard(tid)
            if outcome is True:
                result.add(tid)
        if not missing:
            break
        looked_up |= missing
        known.update(load_lineage(conn, missing))
    return result


def load_projects(conn: sqlite3.Connection, project_ids: set[str]) -> dict[str, str]:
    ids = sorted(p for p in project_ids if isinstance(p, str))
    titles: dict[str, str] = {}
    for part in chunks(ids):
        rows = conn.execute(
            f"SELECT project_id, title FROM projection_projects WHERE project_id IN ({placeholders(len(part))})",
            part,
        )
        for project_id, title in rows:
            text = clean_text(title, MAX_LABEL)
            if text:
                titles[project_id] = text
    return titles


def load_current_runs(conn: sqlite3.Connection, ids: list[str]) -> tuple[dict[str, RunInfo], set[str], bool]:
    """Return each thread's current run, threads with a newer queued run, and a malformed-row flag.

    The current run is the newest active non-queued run, however many runs
    are queued after it. Without one it is the newest run, including a
    queued one, so an older turn's plan never stands in for a queued turn.
    Rows with a non-text run ID or a non-integer ordinal are skipped.
    """
    model = json_text("payload_json", "$.modelSelection.model")
    live = sorted(RUN_CURRENT_ACTIVE)
    live_marks = placeholders(len(live))
    picks: dict[str, dict[str, tuple[int, RunInfo]]] = {}
    newest_queued: dict[str, int] = {}
    malformed = False
    for part in chunks(ids):
        marks = placeholders(len(part))
        rows = conn.execute(
            "SELECT thread_id, ordinal, run_id, status, provider, model_name, latest_rank, max_queued FROM ("
            f"  SELECT thread_id, ordinal, run_id, status, provider, {model} AS model_name, "
            "    ROW_NUMBER() OVER (PARTITION BY thread_id ORDER BY ordinal DESC) AS latest_rank, "
            f"    ROW_NUMBER() OVER (PARTITION BY thread_id, status IN ({live_marks}) ORDER BY ordinal DESC) AS class_rank, "
            "    MAX(CASE WHEN status = 'queued' THEN ordinal END) OVER (PARTITION BY thread_id) AS max_queued "
            f"  FROM orchestration_v2_projection_runs WHERE thread_id IN ({marks}) "
            "  AND typeof(run_id) = 'text' AND typeof(ordinal) = 'integer'"
            f") WHERE latest_rank = 1 OR (class_rank = 1 AND status IN ({live_marks}))",
            (*live, *part, *live),
        )
        for thread_id, ordinal, run_id, status, provider, model_name, latest_rank, max_queued in rows:
            rid = clean_id(run_id)
            if rid is None:
                malformed = True
                continue
            info = RunInfo(rid, clean_status_token(status), provider, clean_text(model_name, MAX_LABEL))
            slot = picks.setdefault(thread_id, {})
            if latest_rank == 1:
                slot["latest"] = (ordinal, info)
            if info.status in RUN_CURRENT_ACTIVE:
                slot["active"] = (ordinal, info)
            if max_queued is not None:
                newest_queued[thread_id] = max_queued
        bad = conn.execute(
            f"SELECT count(*) FROM orchestration_v2_projection_runs WHERE thread_id IN ({marks}) "
            "AND (typeof(run_id) != 'text' OR typeof(ordinal) != 'integer')",
            part,
        ).fetchone()[0]
        malformed = malformed or bad > 0
    current: dict[str, RunInfo] = {}
    queued_after: set[str] = set()
    for thread_id, slot in picks.items():
        ordinal, info = slot.get("active") or slot["latest"]
        current[thread_id] = info
        if newest_queued.get(thread_id, ordinal) > ordinal:
            queued_after.add(thread_id)
    return current, queued_after, malformed


def load_subagents(conn: sqlite3.Connection, parent_ids: list[str],
                   orphan_ids: list[str] | None = None) -> tuple[list[SubagentRow], bool]:
    title = json_text("s.payload_json", "$.title")
    model = (
        "COALESCE(" + json_text("s.payload_json", "$.modelSelection.model") + ", "
        + json_text("s.payload_json", "$.model") + ")"
    )
    result: list[SubagentRow] = []
    filters: list[str] = []
    parameters: list[Any] = []
    for column, ids in (("s.thread_id", parent_ids), ("s.child_thread_id", orphan_ids or [])):
        if ids:
            filters.append(f"{column} IN ({placeholders(len(ids))})")
            parameters.extend(ids)
    if not filters:
        return [], False
    active = sorted(SUBAGENT_ACTIVE)
    # Resolve replacement records before the cutoff, then reserve source slots
    # for active work. An orphan's owner may be archived but its record still
    # supplies the visible child's lifecycle and explicit title.
    rows = conn.execute(
        f"SELECT s.subagent_id, s.thread_id, s.child_thread_id, s.provider, s.status, {title}, {model}, "
        "s.started_at, s.updated_at FROM orchestration_v2_projection_subagents s "
        f"WHERE ({' OR '.join(filters)}) AND {latest_subagent_clause()} "
        f"ORDER BY (s.status IN ({placeholders(len(active))})) DESC, s.updated_at DESC, s.subagent_id DESC LIMIT ?",
        (*parameters, *active, MAX_SUBAGENT_ROWS + 1),
    ).fetchall()
    partial = len(rows) > MAX_SUBAGENT_ROWS
    for sid, parent, child, provider, status, name, model_name, started, updated in rows[:MAX_SUBAGENT_ROWS]:
        sid_clean = clean_id(sid)
        if sid_clean is None or clean_id(parent) is None:
            partial = True
            continue
        result.append(SubagentRow(
            sid_clean, parent, clean_id(child), provider, clean_status_token(status),
            clean_text(name, MAX_TITLE), clean_text(model_name, MAX_LABEL),
            clean_timestamp(started), clean_timestamp(updated),
        ))
    return result, partial


def load_plan_steps(conn: sqlite3.Connection, run_ids: list[str]) -> dict[str, list[dict[str, str]]]:
    """Return every step of each run's newest plan. Plans never cross run boundaries.

    An oversized or malformed newest plan yields no steps rather than an
    older plan of the same run.
    """
    steps_expr = json_array("payload_json", "$.steps")
    plans: dict[str, list[dict[str, str]]] = {}
    for part in chunks(run_ids):
        rows = conn.execute(
            f"SELECT run_id, CASE WHEN length(CAST(payload_json AS BLOB)) <= ? THEN {steps_expr} END FROM ("
            "  SELECT run_id, payload_json, ROW_NUMBER() OVER (PARTITION BY run_id ORDER BY rowid DESC) AS rn "
            f"  FROM orchestration_v2_projection_plans WHERE run_id IN ({placeholders(len(part))})"
            ") WHERE rn = 1",
            (MAX_PLAN_PAYLOAD_BYTES, *part),
        )
        for run_id, steps_json in rows:
            plans[run_id] = parse_steps(steps_json)
    return plans


def parse_steps(steps_json: Any) -> list[dict[str, str]]:
    """Parse all plan steps. The caller bounds the payload; only the first MAX_PLAN_STEPS are displayed."""
    if not isinstance(steps_json, str):
        return []
    try:
        raw = json.loads(steps_json)
    except ValueError:
        return []
    if not isinstance(raw, list):
        return []
    steps: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str):
            continue
        # Markers come from the full original text, so cleaning or clipping cannot cut one off.
        steps.append({
            "rawText": text,
            "text": clean_text(text, MAX_STEP_TEXT) or "",
            "status": clean_status_token(item.get("status")),
        })
    return steps


def request_reason(kinds: set[str]) -> str:
    if kinds & APPROVAL_REQUEST_KINDS:
        return "Waiting for approval"
    if kinds & INPUT_REQUEST_KINDS:
        return "Waiting for user input"
    return "Waiting for a runtime request"


def load_blocking_requests(conn: sqlite3.Connection, current_runs: dict[str, RunInfo]) -> tuple[dict[str, str], bool]:
    """Map thread_id to a blocking reason for pending requests of its active current run.

    Requests join the exact (thread, current run) pair before any limit, so
    orphans from older runs and requests whose node has no run neither block
    nor push the real request out of the bound. Answers and payloads are never
    selected. The flag reports a hit row limit.
    """
    pairs = sorted((tid, run.run_id) for tid, run in current_runs.items() if run.status in RUN_ACTIVE)
    kinds: dict[str, set[str]] = {}
    partial = False
    for part in chunks(pairs, IN_CHUNK // 2):
        values = ",".join(["(?,?)"] * len(part))
        rows = conn.execute(
            f"WITH cur(thread_id, run_id) AS (VALUES {values}) "
            "SELECT DISTINCT q.thread_id, q.kind FROM cur "
            "JOIN orchestration_v2_projection_runtime_requests q ON q.thread_id = cur.thread_id AND q.status = 'pending' "
            "JOIN orchestration_v2_projection_nodes n ON n.node_id = q.node_id AND n.run_id = cur.run_id "
            "LIMIT ?",
            (*(value for pair in part for value in pair), MAX_PENDING_ROWS + 1),
        ).fetchall()
        if len(rows) > MAX_PENDING_ROWS:
            partial = True
            rows = rows[:MAX_PENDING_ROWS]
        for thread_id, kind in rows:
            kinds.setdefault(thread_id, set()).add(kind if isinstance(kind, str) else "")
    return {tid: request_reason(found) for tid, found in kinds.items()}, partial


# ---------------------------------------------------------------------------
# Workflow markers


def workflow_progress(default_role: str, steps: list[dict[str, str]]) -> dict[str, Any]:
    """Derive role, progress and current position from explicit plan markers only.

    A step counts when it holds exactly one valid ``[workflow:<role>/<node>]``
    marker. Unknown markers are ignored; conflicting roles discard all marker
    evidence. A node gets a color only when every step naming it agrees on
    one colored status, so a pending or unknown status recorded alongside a
    completed one leaves the node neutral. Every step is checked, not just
    the displayed ones. Nodes without a marker are never filled in.
    """
    markers: list[tuple[str, str, str, str]] = []
    for step in steps:
        found = MARKER_RE.findall(step["rawText"])
        if len(found) != 1:
            continue
        role, node = found[0]
        if role not in ROLE_IDS:
            continue
        allowed = MAIN_NODE_IDS if role == "main" else ROLE_NODE_IDS
        if node not in allowed:
            continue
        markers.append((role, node, step["status"], step["text"]))

    empty = {"role": default_role, "progress": {}, "currentNode": None,
             "currentStep": UNKNOWN_STEP, "evidence": "runtime only"}
    roles = {m[0] for m in markers}
    if len(roles) != 1:
        return empty

    recorded: dict[str, set[str | None]] = {}
    texts: dict[str, str] = {}
    for _, node, status, text in markers:
        recorded.setdefault(node, set()).add(STEP_PROGRESS.get(status))
        texts[node] = text
    progress: dict[str, str] = {}
    for node, states in recorded.items():
        state = next(iter(states))
        if len(states) == 1 and state is not None:
            progress[node] = state

    current = None
    ongoing = [n for n, s in progress.items() if s == "ongoing"]
    halted = [n for n, s in progress.items() if s in ("blocked", "failed")]
    if len(ongoing) == 1:
        current = ongoing[0]
    elif not ongoing and len(halted) == 1:
        current = halted[0]
    return {
        "role": roles.pop(),
        "progress": progress,
        "currentNode": current,
        "currentStep": (texts.get(current) or UNKNOWN_STEP) if current else UNKNOWN_STEP,
        "evidence": "structured plan markers",
    }


# ---------------------------------------------------------------------------
# Normalization


def run_lifecycle(run: RunInfo | None) -> tuple[str, str, str, str | None]:
    """Return (status, runtimeStatus, activity, reason) for a thread's current run."""
    if run is None:
        return "unknown", "none", "No turn recorded", None
    raw = run.status
    activity = RUN_ACTIVITY.get(raw, "Unrecognized lifecycle status")
    if raw in RUN_ACTIVE:
        return "ongoing", raw, activity, None
    if raw == "completed":
        return "finished", raw, activity, None
    if raw == "failed":
        return "failed", raw, activity, "Turn failed"
    return "unknown", raw, activity, None


def subagent_lifecycle(status: str) -> tuple[str, str]:
    activity = SUBAGENT_ACTIVITY.get(status, "Unrecognized delegate status")
    if status in SUBAGENT_ACTIVE:
        return "ongoing", activity
    if status == "completed":
        return "finished", activity
    if status == "failed":
        return "failed", activity
    return "unknown", activity


def apply_run_failure(workflow: dict[str, Any], status: str) -> None:
    current = workflow["currentNode"]
    if current and workflow["progress"].get(current) == "ongoing" and status in ("blocked", "failed"):
        workflow["progress"][current] = status


def build_agent(
    *, agent_id: str, parent_id: str | None, title: str, project: str,
    provider_raw: Any, model: str | None, workflow: dict[str, Any], status: str,
    runtime_status: str, activity: str, reason: str | None,
    task_plan: list[dict[str, str]], updated_at: str | None,
) -> dict[str, Any]:
    provider, label = provider_identity(provider_raw)
    apply_run_failure(workflow, status)
    return {
        "id": agent_id,
        "parentId": parent_id,
        "title": title,
        "project": project,
        "provider": provider,
        "providerLabel": label,
        "model": model or "Unknown",
        "role": workflow["role"],
        "status": status,
        "runtimeStatus": runtime_status,
        "currentNode": workflow["currentNode"],
        "currentStep": workflow["currentStep"],
        "activity": activity,
        "reason": reason,
        "progress": workflow["progress"],
        "taskPlan": [{"text": s["text"], "status": s["status"]} for s in task_plan[:MAX_PLAN_STEPS]],
        "updatedAt": updated_at,
        "evidence": workflow["evidence"],
    }


def link_subagents(rows: list[SubagentRow], shells: dict[str, ThreadShell]) -> tuple[
        dict[str, SubagentRow], dict[str, list[SubagentRow]], bool]:
    """Split subagent records into child-thread merges and standalone entries per parent.

    Records naming the same non-null child thread collapse to the newest one,
    whether or not that thread is visible. A record merges into a visible
    child only when the child's lineage names the record's parent; records
    pointing at an unrelated thread or at their own parent are dropped and
    reported through the returned flag. Records without a child thread
    (provider-native tasks) stay independent.
    """
    by_child: dict[str, SubagentRow] = {}
    standalone: dict[str, list[SubagentRow]] = {}
    invalid = False
    for row in rows:  # newest first
        child = row.child_thread_id
        if child is None:
            standalone.setdefault(row.parent_thread_id, []).append(row)
            continue
        if child == row.parent_thread_id:
            invalid = True
            continue
        shell = shells.get(child)
        if shell is not None and (shell.relationship != "subagent" or shell.parent_id != row.parent_thread_id):
            invalid = True
            continue
        prior = by_child.get(child)
        if prior is None or (row.updated_at or "") > (prior.updated_at or ""):
            by_child[child] = row
    merges: dict[str, SubagentRow] = {}
    for child, row in by_child.items():
        if child in shells:
            merges[child] = row
        else:
            standalone.setdefault(row.parent_thread_id, []).append(row)
    return merges, standalone, invalid


def read_snapshot(conn: sqlite3.Connection) -> Snapshot:
    """Read one consistent, bounded snapshot from an open read-only connection."""
    check_schema(conn)
    conn.execute("BEGIN")
    try:
        sequence = read_sequence(conn)
        shells, partial = load_shells(conn)
        active = active_thread_ids(conn, shells)
        selection = select_families(shells, active)
        partial = partial or selection.truncated
        order = budget_order(selection)
        # No thread beyond the first MAX_AGENTS in this order can fit, so only those are read.
        candidates = order[:MAX_AGENTS]
        details = load_thread_details(conn, candidates)
        projects = load_projects(conn, {d["project_id"] for d in details.values()})
        runs, queued_after, malformed_runs = load_current_runs(conn, candidates)
        orphan_ids = [tid for tid in candidates if shells[tid].relationship == "subagent"
                      and visible_parent(shells[tid], shells) is None]
        subagents, sub_partial = load_subagents(conn, candidates, orphan_ids)
        plans = load_plan_steps(conn, sorted({r.run_id for r in runs.values()}))
        blocking, request_partial = load_blocking_requests(conn, runs)
        forks = [tid for tid in candidates if shells[tid].relationship == "fork"]
        titled_forks = user_titled_forks(conn, shells, forks)
    finally:
        conn.execute("ROLLBACK")
    partial = partial or malformed_runs or sub_partial or request_partial
    merges, standalone, invalid_links = link_subagents(subagents, shells)
    partial = partial or invalid_links

    # Budget pass in priority order: active paths with their active native tasks, then settled
    # threads, then settled native tasks. An entry needs its parent included first.
    candidate_set = set(candidates)
    included: set[str] = set()
    included_rows: dict[str, list[SubagentRow]] = {}
    hidden_activity: set[str] = set()
    count = 0

    def nearest_included(tid: str | None) -> str | None:
        for _ in range(MAX_LINEAGE_DEPTH):
            if tid is None or tid in included:
                return tid
            tid = visible_parent(shells[tid], shells)
        return None

    def offer(parent: str | None, active_entry: bool, eligible: bool = True) -> bool:
        nonlocal count, partial
        if eligible and count < MAX_AGENTS and (parent is None or parent in included):
            count += 1
            return True
        partial = True
        if active_entry:
            holder = nearest_included(parent)
            if holder is not None:
                hidden_activity.add(holder)
        return False

    def offer_rows(tid: str, want_active: bool) -> None:
        for row in sorted(standalone.get(tid, []), key=lambda r: r.started_at or ""):
            is_active = row.status in SUBAGENT_ACTIVE
            if is_active == want_active and offer(tid, is_active):
                included_rows.setdefault(tid, []).append(row)

    family_roots = set(selection.roots)
    for tid in order:
        parent = None if tid in family_roots else visible_parent(shells[tid], shells)
        if offer(parent, tid in active, eligible=tid in candidate_set):
            included.add(tid)
            offer_rows(tid, True)
    for tid in order:
        if tid in included:
            offer_rows(tid, False)

    def thread_title(tid: str, sub: SubagentRow | None, is_child_lineage: bool) -> str:
        if is_child_lineage:
            # A child thread's own title may be its delegation prompt; only explicit metadata is safe.
            return (sub.title if sub else None) or CHILD_TITLE
        relationship = shells[tid].relationship
        if relationship is None or (relationship == "fork" and tid in titled_forks):
            return details.get(tid, {}).get("title") or ROOT_TITLE
        return FORK_TITLE if relationship == "fork" else ROOT_TITLE

    def thread_agent(tid: str, parent: str | None) -> dict[str, Any]:
        detail = details.get(tid, {})
        run = runs.get(tid)
        status, runtime_status, activity, reason = run_lifecycle(run)
        if tid in queued_after:
            activity += "; follow-up queued"
        sub = merges.get(tid)
        if sub is not None:
            sub_status, sub_activity = subagent_lifecycle(sub.status)
            if run is None:
                status, runtime_status, activity = sub_status, sub.status, sub_activity
                reason = "Delegate failed" if sub_status == "failed" else None
            elif sub_status == "ongoing" and status not in ("ongoing", "blocked"):
                status, activity = "ongoing", f"{activity}; {sub_activity.lower()}"
            elif sub_status == "failed" and status in ("finished", "unknown"):
                status, activity, reason = "failed", f"{activity}; {sub_activity.lower()}", "Delegate failed"
        if tid in blocking:
            status, reason = "blocked", blocking[tid]
        steps = plans.get(run.run_id, []) if run else []
        child_lineage = parent is not None or shells[tid].relationship == "subagent"
        workflow = workflow_progress("delegate" if child_lineage else "main", steps)
        provider = run.provider if run and run.provider else detail.get("provider")
        if sub is not None and not provider:
            provider = sub.provider
        model = (run.model if run else None) or detail.get("model") or (sub.model if sub else None)
        return build_agent(
            agent_id=f"thread:{tid}", parent_id=parent, title=thread_title(tid, sub, child_lineage),
            project=projects.get(detail.get("project_id"), "No project"), provider_raw=provider,
            model=model, workflow=workflow, status=status, runtime_status=runtime_status,
            activity=activity, reason=reason, task_plan=steps,
            updated_at=detail.get("updated_at") or shells[tid].updated_at,
        )

    def native_agent(row: SubagentRow, parent: str, project: str) -> dict[str, Any]:
        status, activity = subagent_lifecycle(row.status)
        return build_agent(
            agent_id=f"subagent:{row.subagent_id}", parent_id=parent, title=row.title or CHILD_TITLE,
            project=project, provider_raw=row.provider, model=row.model,
            workflow=workflow_progress("delegate", []), status=status, runtime_status=row.status,
            activity=activity, reason="Delegate failed" if status == "failed" else None,
            task_plan=[], updated_at=row.updated_at,
        )

    agents: list[dict[str, Any]] = []
    children_of: dict[str, list[str]] = {}
    held_activity: set[str] = set()
    for root in selection.roots:
        if root not in included:
            continue
        stack: list[tuple[str, str | None]] = [(root, None)]
        while stack:
            tid, parent = stack.pop()
            agent = thread_agent(tid, parent)
            agents.append(agent)
            if tid in hidden_activity:
                held_activity.add(agent["id"])
            child_threads = [c for c in shells[tid].children if c in included]
            child_threads.sort(key=lambda c: details.get(c, {}).get("created_at") or "")
            rows = sorted(included_rows.get(tid, []), key=lambda r: r.started_at or "")
            agents.extend(native_agent(row, agent["id"], agent["project"]) for row in rows)
            # Reverse so the stack pops children in creation order.
            stack.extend((c, agent["id"]) for c in reversed(child_threads))
            children_of[agent["id"]] = ([f"thread:{c}" for c in child_threads]
                                        + [f"subagent:{r.subagent_id}" for r in rows])

    propagate_child_activity(agents, children_of, held_activity)
    return Snapshot(sequence, agents, partial)


def propagate_child_activity(agents: list[dict[str, Any]], children_of: dict[str, list[str]],
                             held_activity: set[str] = frozenset()) -> None:
    """Keep a parent whose turn completed marked ongoing while a descendant is active.

    ``held_activity`` names agents with an active descendant that the agent
    budget left out of the response.
    """
    by_id = {a["id"]: a for a in agents}
    busy: dict[str, bool] = {}

    def descendant_active(agent_id: str, depth: int = 0) -> bool:
        if agent_id in busy:
            return busy[agent_id]
        busy[agent_id] = False
        result = agent_id in held_activity
        if depth < MAX_LINEAGE_DEPTH:
            for child_id in children_of.get(agent_id, []):
                child = by_id.get(child_id)
                if child is None:
                    continue
                if child["status"] in ("ongoing", "blocked") or descendant_active(child_id, depth + 1):
                    result = True
        busy[agent_id] = result
        return result

    for agent in agents:
        if agent["status"] == "finished" and descendant_active(agent["id"]):
            agent["status"] = "ongoing"
            agent["activity"] = agent["activity"] + "; a delegate is still active"


# ---------------------------------------------------------------------------
# Shared sampler


def sanitize_error(exc: BaseException) -> str:
    if isinstance(exc, SchemaError):
        return "Unsupported T3 database schema"
    if isinstance(exc, sqlite3.OperationalError):
        message = str(exc).lower()
        if "interrupted" in message:
            return "Database read timed out"
        if "locked" in message or "busy" in message:
            return "Database busy"
        if "unable to open" in message or "no such table" in message:
            return "Database unavailable"
    if isinstance(exc, sqlite3.DatabaseError):
        return "Database read failed"
    return "Snapshot failed"


def read_server_version(userdata: Path) -> str:
    """Return only ``serverVersion`` from server-runtime.json, or 'unknown'."""
    path = userdata / "server-runtime.json"
    try:
        if path.stat().st_size > 64 * 1024:
            return "unknown"
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "unknown"
    version = data.get("serverVersion") if isinstance(data, dict) else None
    return version if isinstance(version, str) and VERSION_RE.fullmatch(version) else "unknown"


class StateSampler:
    """Cached, shared snapshot reader. At most one database read per interval.

    Requests call ``state()``; the first caller after the interval refreshes
    under a lock while concurrent callers wait for that read and reuse it.
    A failed read keeps the last good agents and reports ``stale``.
    """

    def __init__(self, database: Path, userdata: Path, *, interval_s: float = REFRESH_MS / 1000,
                 monotonic_clock: Callable[[], float] = time.monotonic,
                 wall_clock: Callable[[], float] = time.time,
                 connect: Callable[[Path], sqlite3.Connection] = open_readonly) -> None:
        # Intervals use the monotonic clock so a wall-clock step cannot freeze or skip refreshes;
        # the wall clock only labels sampledAt and lastSuccessAt.
        self._database = database
        self._userdata = userdata
        self._interval = interval_s
        self._monotonic = monotonic_clock
        self._wall = wall_clock
        self._connect = connect
        self._lock = threading.Lock()
        self._last_attempt: float | None = None
        self._last_full: float | None = None
        self._sampled_at: str | None = None
        self._last_success_at: str | None = None
        self._status = "unavailable"
        self._error: str | None = "Not sampled yet"
        self._snapshot: Snapshot | None = None
        self._revision = ""
        self._content_signature = ""
        self._version = "unknown"

    @property
    def connection_status(self) -> str:
        return self._status

    def state(self) -> dict[str, Any]:
        with self._lock:
            now = self._monotonic()
            if self._last_attempt is None or now - self._last_attempt >= self._interval:
                self._refresh(now)
            return self._payload()

    def _refresh(self, now: float) -> None:
        self._last_attempt = now
        self._sampled_at = iso_timestamp(self._wall())
        try:
            conn = self._connect(self._database)
        except Exception as exc:  # noqa: BLE001 - every failure becomes a sanitized state
            self._fail(exc)
            return
        try:
            check_schema(conn)
            sequence = read_sequence(conn)
            fresh = (self._snapshot is not None and self._status == "connected"
                     and sequence == self._snapshot.sequence
                     and self._last_full is not None and now - self._last_full < FULL_REFRESH_MAX_AGE_S)
            if not fresh:
                snapshot = read_snapshot(conn)
                self._last_full = now
                # Truncation is part of what the page shows, so a change to it alone is a new revision.
                signature = json.dumps({"agents": snapshot.agents, "truncated": snapshot.truncated}, sort_keys=True)
                if signature != self._content_signature or not self._revision:
                    self._revision = str(snapshot.sequence)
                    self._content_signature = signature
                self._snapshot = snapshot
                self._version = read_server_version(self._userdata)
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)
            return
        finally:
            conn.close()
        self._status = "connected"
        self._error = None
        self._last_success_at = self._sampled_at

    def _fail(self, exc: BaseException) -> None:
        self._error = sanitize_error(exc)
        print(f"t3-workflow-monitor: snapshot failed: {self._error} ({type(exc).__name__})", file=sys.stderr)
        if isinstance(exc, SchemaError) or self._snapshot is None:
            self._status = "unavailable"
            self._snapshot = None
            self._revision = ""
            self._content_signature = ""
        else:
            self._status = "stale"

    def _payload(self) -> dict[str, Any]:
        snapshot = self._snapshot
        return {
            "schemaVersion": API_SCHEMA_VERSION,
            "connection": {
                "status": self._status,
                "sampledAt": self._sampled_at,
                "lastSuccessAt": self._last_success_at,
                "refreshMs": REFRESH_MS,
                "error": self._error,
            },
            "source": {
                "kind": "t3-v2-readonly",
                "version": self._version,
                "revision": self._revision,
                "truncated": bool(snapshot and snapshot.truncated),
                "limits": {"roots": MAX_ROOTS, "agents": MAX_AGENTS},
            },
            "agents": list(snapshot.agents) if snapshot else [],
        }


# ---------------------------------------------------------------------------
# Theme


THEME_COLOR_KEYS = frozenset({
    "chrome", "toolbar", "toolbarBorder", "toolbarControl", "toolbarControlHover",
    "surface", "surfaceRaised", "surfaceOverlay", "border", "input", "focus",
    "secondary", "muted", "accentSurface", "accentSurfaceForeground",
    "messageSurface", "messageAction", "messageActionHover", "sidebarRowHover",
    "sidebarRowActive", "sidebarRowSelected", "sidebarBorder", "foreground",
    "mutedForeground",
})
HEX_COLOR_RE = re.compile(r"#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")
THEME_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*")
DATA_URL_RE = re.compile(
    r"url\(\s*([\"']?)data:image/(avif|png|jpeg|webp|gif);base64,([A-Za-z0-9+/]+={0,2})\1\s*\)"
)
EMPTY_THEME: dict[str, Any] = {"name": None, "appearance": None, "colors": {}, "background": None}


def ftyp_brands(data: bytes) -> set[bytes]:
    """Return the major and compatible brands of a leading ISO BMFF ``ftyp`` box, or an empty set.

    Only the declared box is read: size (4 bytes), ``ftyp``, major brand,
    minor version, then four-byte compatible brands up to the box end.
    """
    if len(data) < 16 or data[4:8] != b"ftyp":
        return set()
    size = int.from_bytes(data[:4], "big")
    if size < 16 or size > min(len(data), MAX_FTYP_BYTES) or size % 4:
        return set()
    return {data[8:12], *(data[offset:offset + 4] for offset in range(16, size, 4))}


def raster_matches(kind: str, data: bytes) -> bool:
    if kind == "png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if kind == "jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if kind == "gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if kind == "webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if kind == "avif":
        # AVIF files list avif or avis as a brand; the major brand may be another one such as mif1.
        return bool(ftyp_brands(data) & {b"avif", b"avis"})
    return False


def extract_background(css: Any) -> str | None:
    """Return the first raster data URL in ``css`` if its bytes match its type."""
    if not isinstance(css, str):
        return None
    for match in DATA_URL_RE.finditer(css):
        kind, encoded = match.group(2), match.group(3)
        if len(encoded) > MAX_BACKGROUND_URL_CHARS:
            continue
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            continue
        if len(data) <= MAX_BACKGROUND_BYTES and raster_matches(kind, data):
            return f"data:image/{kind};base64,{base64.b64encode(data).decode('ascii')}"
    return None


def read_bounded_json(path: Path, limit: int) -> Any:
    with path.open("rb") as handle:
        raw = handle.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("file too large")
    return json.loads(raw.decode("utf-8"))


def read_theme(userdata: Path) -> dict[str, Any]:
    """Return the active theme's allowlisted name, appearance, colors and background.

    Reads only ``defaultTheme`` from settings.json and ``themes/<id>.json``
    directly inside the themes directory. Theme CSS is never returned.
    """
    try:
        settings = read_bounded_json(userdata / "settings.json", MAX_SETTINGS_BYTES)
        theme_id = settings.get("defaultTheme") if isinstance(settings, dict) else None
        if not isinstance(theme_id, str) or len(theme_id) > 100 or not THEME_ID_RE.fullmatch(theme_id):
            return dict(EMPTY_THEME)
        themes_dir = (userdata / "themes").resolve(strict=True)
        theme_path = (themes_dir / f"{theme_id}.json").resolve(strict=True)
        if theme_path.parent != themes_dir or not theme_path.is_file():
            return dict(EMPTY_THEME)
        theme = read_bounded_json(theme_path, MAX_THEME_BYTES)
    except (OSError, ValueError, RuntimeError):
        return dict(EMPTY_THEME)
    if not isinstance(theme, dict):
        return dict(EMPTY_THEME)

    colors: dict[str, str] = {}
    for key in ("canvas", "accent"):
        value = theme.get(key)
        if isinstance(value, str) and HEX_COLOR_RE.fullmatch(value):
            colors[key] = value.lower()
    nested = theme.get("colors")
    if isinstance(nested, dict):
        for key in THEME_COLOR_KEYS:
            value = nested.get(key)
            if isinstance(value, str) and HEX_COLOR_RE.fullmatch(value):
                colors[key] = value.lower()
    appearance = theme.get("appearance")
    return {
        "name": clean_text(theme.get("name"), MAX_LABEL),
        "appearance": appearance if appearance in ("dark", "light") else None,
        "colors": colors,
        "background": extract_background(theme.get("css")),
    }


class ThemeCache:
    def __init__(self, userdata: Path, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._userdata = userdata
        self._clock = clock
        self._lock = threading.Lock()
        self._value: dict[str, Any] | None = None
        self._read_at = 0.0

    def get(self) -> dict[str, Any]:
        with self._lock:
            now = self._clock()
            if self._value is None or now - self._read_at >= THEME_CACHE_S:
                self._value = read_theme(self._userdata)
                self._read_at = now
            return self._value


# ---------------------------------------------------------------------------
# HTTP


SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
}
INDEX_CSP = (
    "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; base-uri 'none'; "
    "form-action 'none'; frame-ancestors 'none'"
)
API_CSP = "default-src 'none'; frame-ancestors 'none'"
ROUTE_LABELS = {"/": "index", "/index.html": "index", "/api/state": "state",
                "/api/theme": "theme", "/health": "health"}


def tailscale_origin(value: str) -> str:
    """Validate and normalize one explicitly trusted Tailscale HTTPS origin."""
    match = re.fullmatch(
        r"https://(?P<host>(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+ts\.net)"
        r"(?::(?P<port>[0-9]{1,5}))?", value,
    )
    if match is None or len(match["host"]) > 253:
        raise argparse.ArgumentTypeError("expected an HTTPS .ts.net origin without a path")
    port = int(match["port"] or "443")
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("origin port must be between 1 and 65535")
    suffix = f":{port}" if port != 443 else ""
    return f"https://{match['host']}{suffix}"


class MonitorServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int, sampler: StateSampler, theme: ThemeCache, index_path: Path,
                 *, verbose: bool = False, trusted_tailscale_origin: str | None = None) -> None:
        trusted_origin = tailscale_origin(trusted_tailscale_origin) if trusted_tailscale_origin else None
        super().__init__(("127.0.0.1", port), MonitorHandler)
        self.sampler = sampler
        self.theme = theme
        self.index_path = index_path
        self.verbose = verbose
        bound_port = self.server_address[1]
        hosts = {f"127.0.0.1:{bound_port}", f"localhost:{bound_port}"}
        origins = {f"http://{host}" for host in hosts}
        if trusted_origin:
            # Serve preserves the incoming Host; trust only the configured HTTPS address.
            hosts.add(trusted_origin.removeprefix("https://"))
            origins.add(trusted_origin)
        self.allowed_hosts = frozenset(hosts)
        self.allowed_origins = frozenset(origins)


class MonitorHandler(BaseHTTPRequestHandler):
    server: MonitorServer
    server_version = "t3-workflow-monitor"
    sys_version = ""
    timeout = REQUEST_SOCKET_TIMEOUT_S
    protocol_version = "HTTP/1.1"

    def __getattr__(self, name: str) -> Any:
        # BaseHTTPRequestHandler looks up do_<METHOD>; answering every method
        # other than GET here gives 405 instead of the stdlib's 501.
        if name.startswith("do_") and name != "do_GET":
            return self._method_not_allowed
        raise AttributeError(name)

    def _method_not_allowed(self) -> None:
        # The request body is never read, so the connection cannot be reused.
        self.close_connection = True
        self._send(HTTPStatus.METHOD_NOT_ALLOWED, b'{"error":"Method not allowed"}',
                   "application/json", extra={"Allow": "GET", "Connection": "close"})

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        route = self.path.split("?", 1)[0].split("#", 1)[0]
        if not self._request_allowed(is_page=route in ("/", "/index.html")):
            self._send(HTTPStatus.FORBIDDEN, b'{"error":"Forbidden"}', "application/json")
            return
        if route in ("/", "/index.html"):
            self._serve_index()
        elif route == "/api/state":
            self._send_json(self.server.sampler.state(), MAX_JSON_BODY)
        elif route == "/api/theme":
            self._send_json(self.server.theme.get(), MAX_JSON_BODY)
        elif route == "/health":
            self._send_json({"ok": True, "connection": self.server.sampler.connection_status}, 1024)
        else:
            self._send(HTTPStatus.NOT_FOUND, b'{"error":"Not found"}', "application/json")

    def _request_allowed(self, *, is_page: bool) -> bool:
        """Accept only configured Host values and same-origin callers.

        The Host check blocks DNS rebinding for every route. The page itself may
        be opened by a navigation from another localhost port (such as T3's
        Browser panel), or by an external link as a top-level document. Data
        routes only accept same-origin fetches from that page. A repeated boundary header is
        refused, since only one of its values would otherwise be checked.
        """
        for name in ("Host", "Origin", "Sec-Fetch-Site", "Sec-Fetch-Mode", "Sec-Fetch-Dest"):
            if len(self.headers.get_all(name) or ()) > 1:
                return False
        if self.headers.get("Host") not in self.server.allowed_hosts:
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self.server.allowed_origins:
            return False
        fetch_site = self.headers.get("Sec-Fetch-Site")
        if is_page:
            # Opening a link must work; navigation does not grant the referring site API access.
            navigation = (self.headers.get("Sec-Fetch-Mode") == "navigate"
                          and self.headers.get("Sec-Fetch-Dest") == "document")
            return fetch_site != "cross-site" or navigation
        return fetch_site not in ("cross-site", "same-site")

    def _serve_index(self) -> None:
        try:
            with self.server.index_path.open("rb") as handle:
                body = handle.read(MAX_INDEX_BYTES + 1)
        except OSError:
            self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"Frontend not installed", "text/plain; charset=utf-8")
            return
        if len(body) > MAX_INDEX_BYTES:
            self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"Frontend too large", "text/plain; charset=utf-8")
            return
        self._send(HTTPStatus.OK, body, "text/html; charset=utf-8", csp=INDEX_CSP)

    def _send_json(self, payload: dict[str, Any], limit: int) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(body) > limit:
            self._send(HTTPStatus.SERVICE_UNAVAILABLE, b'{"error":"Response too large"}', "application/json")
            return
        self._send(HTTPStatus.OK, body, "application/json; charset=utf-8")

    def _send(self, status: HTTPStatus, body: bytes, content_type: str, *, csp: str = API_CSP,
              extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", csp)
        for name, value in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        if self.server.verbose:
            route = ROUTE_LABELS.get(self.path.split("?", 1)[0], "other")
            method = self.command if self.command in ("GET", "POST", "PUT", "DELETE", "HEAD") else "OTHER"
            print(f"t3-workflow-monitor: {method} {route} {code}", file=sys.stderr)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - stdlib signature
        # Stdlib messages can echo raw request lines; keep them out of logs.
        return


# ---------------------------------------------------------------------------
# Read-only filesystem boundary (Linux Landlock)
# https://docs.kernel.org/userspace-api/landlock.html


class FilesystemRestrictionError(RuntimeError):
    """The process could not be restricted to read-only filesystem access."""


# Landlock ABI 3 adds the truncate right; earlier ABIs cannot deny truncation.
LANDLOCK_MIN_ABI = 3
# Generic syscall numbers shared by these architectures' tables (alpha and MIPS differ).
LANDLOCK_CREATE_RULESET = 444
LANDLOCK_RESTRICT_SELF = 446
LANDLOCK_MACHINES = frozenset({
    "x86_64", "amd64", "i386", "i686", "aarch64", "arm64", "armv7l", "armv6l",
    "riscv64", "ppc64le", "ppc64", "s390x", "loongarch64",
})
LANDLOCK_CREATE_RULESET_VERSION = 1 << 0
PR_SET_NO_NEW_PRIVS = 38
# Every filesystem right that changes files or directories: write, remove,
# create of each node type, refer (cross-directory link and rename) and
# truncate. Read, read-dir and execute stay unhandled and therefore allowed.
LANDLOCK_WRITE_ACCESS = (
    (1 << 1)      # WRITE_FILE
    | (1 << 4)    # REMOVE_DIR
    | (1 << 5)    # REMOVE_FILE
    | (1 << 6)    # MAKE_CHAR
    | (1 << 7)    # MAKE_DIR
    | (1 << 8)    # MAKE_REG
    | (1 << 9)    # MAKE_SOCK
    | (1 << 10)   # MAKE_FIFO
    | (1 << 11)   # MAKE_BLOCK
    | (1 << 12)   # MAKE_SYM
    | (1 << 13)   # REFER, ABI 2
    | (1 << 14)   # TRUNCATE, ABI 3
)


def restrict_filesystem_writes() -> int:
    """Deny this process every filesystem write, create, remove, rename and truncate.

    Applies an empty Landlock ruleset that handles only write rights, so no
    path grants them. Reading files and directories, network sockets and
    already-open descriptors such as inherited stdout and stderr keep
    working. The restriction binds the calling thread and every thread or
    child created afterwards, so call it before any other thread starts.
    It cannot be lifted. Returns the kernel's Landlock ABI version.

    Raises FilesystemRestrictionError when the platform, kernel or Landlock
    ABI (minimum 3) cannot provide the restriction.
    """
    if sys.platform != "linux":
        raise FilesystemRestrictionError("Linux Landlock is required, and this is not Linux")
    machine = platform.machine()
    if machine not in LANDLOCK_MACHINES:
        raise FilesystemRestrictionError(f"Linux Landlock syscalls are not mapped for the {machine or 'unknown'} architecture")
    libc = ctypes.CDLL(None, use_errno=True)
    syscall = libc.syscall
    syscall.restype = ctypes.c_long

    def failure(what: str) -> FilesystemRestrictionError:
        code = ctypes.get_errno()
        hint = {errno.ENOSYS: "the kernel has no Landlock support",
                errno.EOPNOTSUPP: "Landlock is disabled in this kernel's boot configuration"}.get(code)
        return FilesystemRestrictionError(f"{what} failed: {hint or os.strerror(code)}")

    abi = syscall(ctypes.c_long(LANDLOCK_CREATE_RULESET), None, ctypes.c_size_t(0),
                  ctypes.c_uint32(LANDLOCK_CREATE_RULESET_VERSION))
    if abi < 0:
        raise failure("Landlock version check")
    if abi < LANDLOCK_MIN_ABI:
        raise FilesystemRestrictionError(f"Linux Landlock ABI {abi} is too old; ABI {LANDLOCK_MIN_ABI} or newer is required")
    # struct landlock_ruleset_attr starts with handled_access_fs; the kernel zero-fills later fields.
    attr = ctypes.c_uint64(LANDLOCK_WRITE_ACCESS)
    fd = syscall(ctypes.c_long(LANDLOCK_CREATE_RULESET), ctypes.byref(attr),
                 ctypes.c_size_t(ctypes.sizeof(attr)), ctypes.c_uint32(0))
    if fd < 0:
        raise failure("Landlock ruleset creation")
    try:
        if libc.prctl(ctypes.c_int(PR_SET_NO_NEW_PRIVS), ctypes.c_ulong(1), ctypes.c_ulong(0),
                      ctypes.c_ulong(0), ctypes.c_ulong(0)) != 0:
            raise failure("Setting no_new_privs")
        if syscall(ctypes.c_long(LANDLOCK_RESTRICT_SELF), ctypes.c_int(fd), ctypes.c_uint32(0)) != 0:
            raise failure("Landlock enforcement")
    finally:
        os.close(fd)
    return abi


# ---------------------------------------------------------------------------
# CLI


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Read-only T3 live workflow companion (127.0.0.1 only).")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="TCP port on 127.0.0.1 (default 8876)")
    parser.add_argument("--userdata", type=Path, default=DEFAULT_USERDATA,
                        help="T3 userdata directory for theme and version (default ~/.t3/userdata)")
    parser.add_argument("--database", type=Path, default=None,
                        help="statev2.sqlite path (default <userdata>/statev2.sqlite)")
    parser.add_argument("--verbose", action="store_true", help="log method, route and status per request")
    parser.add_argument("--tailscale-origin", type=tailscale_origin, default=None,
                        help="exact trusted HTTPS .ts.net origin used by Tailscale Serve")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if args.database is None:
        args.database = args.userdata / "statev2.sqlite"
    return args


def main(argv: list[str] | None = None) -> int:
    # Bytecode caches are writes, which the restriction below denies.
    sys.dont_write_bytecode = True
    args = parse_args(argv)
    # The restriction must precede every database open and the request threads, which inherit it.
    try:
        restrict_filesystem_writes()
    except FilesystemRestrictionError as exc:
        print(f"t3-workflow-monitor: {exc}. Not starting without the read-only filesystem boundary.",
              file=sys.stderr)
        return 1
    sampler = StateSampler(args.database, args.userdata)
    theme = ThemeCache(args.userdata)
    index_path = Path(__file__).resolve().parent / "index.html"
    try:
        server = MonitorServer(args.port, sampler, theme, index_path, verbose=args.verbose,
                               trusted_tailscale_origin=args.tailscale_origin)
    except OSError as exc:
        print(f"t3-workflow-monitor: cannot bind 127.0.0.1:{args.port}: {exc.strerror}", file=sys.stderr)
        return 1

    def stop(_signum: int, _frame: Any) -> None:
        # shutdown() blocks until serve_forever returns, so it cannot run on the serving thread.
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    print(f"t3-workflow-monitor: serving http://127.0.0.1:{server.server_address[1]}/ (Ctrl+C to stop)",
          file=sys.stderr, flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
    print("t3-workflow-monitor: stopped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
