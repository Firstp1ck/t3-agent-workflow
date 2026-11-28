"""Bounded read-only T3 observations. No catalog, workflow or role inference."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from evidence import valid_raw_id
from states import execution_state, RUN_IMPACTS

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
SQLITE_BUSY_TIMEOUT_S = 1.0
QUERY_DEADLINE_S = 1.5
IN_CHUNK = 400

PROVIDER_LABELS = {
    "codex": "Codex",
    "claudeAgent": "Claude Code",
    "pi": "Pi",
    "antigravity": "Antigravity",
}

# The first five match the partial recovery index on runs, so selection can use it.
RUN_ACTIVE_INDEXED = ("queued", "preparing", "starting", "running", "waiting")
RUN_ACTIVE = frozenset(RUN_ACTIVE_INDEXED) | {"pending", "blocked"}
# Active statuses of a turn that has started; a queued turn has not.
RUN_CURRENT_ACTIVE = RUN_ACTIVE - {"queued"}
SUBAGENT_ACTIVE = frozenset({"running", "pending", "queued", "starting", "waiting", "blocked"})

RUN_ACTIVITY = {
    "queued": "Turn queued",
    "pending": "Turn pending",
    "preparing": "Turn preparing",
    "starting": "Turn starting",
    "running": "Turn running",
    "waiting": "Turn waiting",
    "blocked": "Turn blocked",
    "skipped": "Turn skipped",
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
    "blocked": "Delegate blocked",
    "skipped": "Delegate skipped",
    "completed": "Delegate completed",
    "failed": "Delegate failed",
    "cancelled": "Delegate cancelled",
    "interrupted": "Delegate interrupted",
    "idle": "Delegate idle",
}
# T3's ProviderRequestKind values that ask the user to allow an action, plus the older "approval".
APPROVAL_REQUEST_KINDS = frozenset({"approval", "command", "file-read", "file-change", "permission"})
INPUT_REQUEST_KINDS = frozenset({"user_input", "mcp-elicitation"})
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

CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff  ]+")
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
    return value if valid_raw_id(value) else None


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
    # SQLite json_extract can expose lone surrogate escapes as invalid UTF-8.
    # Preserve malformed bytes as surrogate escapes so display normalization
    # can remove them and identity validation can reject them without aliasing.
    conn.text_factory = lambda raw: raw.decode("utf-8", "surrogateescape")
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
    completed_at: str | None = None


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
    native_sessions: dict[tuple[str, str], str] = field(default_factory=dict)


def load_native_sessions(conn: sqlite3.Connection, ids: list[str]) -> list[tuple[str, str, str]]:
    """Read optional strong provider identities without exposing native metadata."""
    table = 'orchestration_v2_projection_provider_threads'
    columns = {row[1] for row in conn.execute(f'PRAGMA table_info({table})')}
    if not {'thread_id', 'provider', 'payload_json', 'updated_at'} <= columns or not ids:
        return []
    native = json_text('payload_json', '$.nativeThreadRef.nativeId')
    driver = json_text('payload_json', '$.nativeThreadRef.driver')
    strength = json_text('payload_json', '$.nativeThreadRef.strength')
    rows = list(conn.execute(
        f'SELECT thread_id, provider, {native} FROM {table} '
        f'WHERE thread_id IN ({placeholders(len(ids))}) AND {strength}=? AND {driver}=provider '
        'ORDER BY updated_at DESC LIMIT ?', [*ids, 'strong', MAX_SUBAGENT_ROWS + 1]))
    if len(rows) > MAX_SUBAGENT_ROWS:
        return []
    providers = {'claudeAgent': 'claude', 'codex': 'codex', 'pi': 'pi', 'antigravity': 'antigravity'}
    return [(tid, providers[provider], session) for tid, provider, session in rows
            if provider in providers and valid_raw_id(session)]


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
        "SELECT DISTINCT thread_id FROM orchestration_v2_projection_runs WHERE status IN ('pending','blocked') "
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
    columns = {row[1] for row in conn.execute('PRAGMA table_info(orchestration_v2_projection_threads)')}
    until = 'snoozed_until' if 'snoozed_until' in columns else json_text('payload_json', '$.snoozedUntil')
    since = 'snoozed_at' if 'snoozed_at' in columns else json_text('payload_json', '$.snoozedAt')
    settled = 'settled_override' if 'settled_override' in columns else json_text('payload_json', '$.settledOverride')
    details: dict[str, dict[str, Any]] = {}
    for part in chunks(ids):
        rows = conn.execute(
            f"SELECT thread_id, project_id, title, default_provider, created_at, updated_at, {model}, {until}, {since}, {settled} "
            f"FROM orchestration_v2_projection_threads WHERE thread_id IN ({placeholders(len(part))})",
            part,
        )
        for thread_id, project_id, title, provider, created_at, updated_at, model_name, snoozed_until, snoozed_at, settled_override in rows:
            details[thread_id] = {
                "project_id": project_id,
                "title": clean_text(title, MAX_TITLE),
                "provider": provider,
                "created_at": clean_timestamp(created_at),
                "updated_at": clean_timestamp(updated_at),
                "model": clean_text(model_name, MAX_LABEL),
                "snoozed_until": clean_timestamp(snoozed_until),
                "snoozed_at": clean_timestamp(snoozed_at),
                "settled_override": settled_override if settled_override in ('active', 'settled') else None,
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
    columns = {row[1] for row in conn.execute('PRAGMA table_info(orchestration_v2_projection_runs)')}
    completed = 'completed_at' if 'completed_at' in columns else 'NULL'
    live = sorted(RUN_CURRENT_ACTIVE)
    live_marks = placeholders(len(live))
    picks: dict[str, dict[str, tuple[int, RunInfo]]] = {}
    newest_queued: dict[str, int] = {}
    malformed = False
    for part in chunks(ids):
        marks = placeholders(len(part))
        rows = conn.execute(
            "SELECT thread_id, ordinal, run_id, status, provider, model_name, completed_at, latest_rank, max_queued FROM ("
            f"  SELECT thread_id, ordinal, run_id, status, provider, {model} AS model_name, {completed} AS completed_at, "
            "    ROW_NUMBER() OVER (PARTITION BY thread_id ORDER BY ordinal DESC) AS latest_rank, "
            f"    ROW_NUMBER() OVER (PARTITION BY thread_id, status IN ({live_marks}) ORDER BY ordinal DESC) AS class_rank, "
            "    MAX(CASE WHEN status = 'queued' THEN ordinal END) OVER (PARTITION BY thread_id) AS max_queued "
            f"  FROM orchestration_v2_projection_runs WHERE thread_id IN ({marks}) "
            "  AND typeof(run_id) = 'text' AND typeof(ordinal) = 'integer'"
            f") WHERE latest_rank = 1 OR (class_rank = 1 AND status IN ({live_marks}))",
            (*live, *part, *live),
        )
        for thread_id, ordinal, run_id, status, provider, model_name, completed_at, latest_rank, max_queued in rows:
            rid = clean_id(run_id)
            if rid is None:
                malformed = True
                continue
            info = RunInfo(rid, clean_status_token(status), provider, clean_text(model_name, MAX_LABEL), clean_timestamp(completed_at))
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


@dataclass
class PlanObservation:
    availability: str = "absent"
    steps: list[dict[str, str]] = field(default_factory=list)


def load_plan_steps(conn: sqlite3.Connection, run_ids: list[str]) -> dict[str, PlanObservation]:
    """Inspect only the newest bounded payload of each selected run.

    A row with unreadable content remains distinct from no row. Never recover
    earlier or partially readable steps as substitute evidence.
    """
    plans = {}
    for part in chunks(run_ids):
        rows = conn.execute(
            "SELECT run_id, CASE WHEN length(CAST(payload_json AS BLOB)) <= ? THEN payload_json END FROM ("
            "SELECT run_id, payload_json, ROW_NUMBER() OVER (PARTITION BY run_id ORDER BY rowid DESC) AS rn "
            f"FROM orchestration_v2_projection_plans WHERE run_id IN ({placeholders(len(part))})"
            ") WHERE rn = 1", (MAX_PLAN_PAYLOAD_BYTES, *part),
        )
        for run_id, payload in rows:
            plans[run_id] = parse_plan(payload)
    return plans


def _plan_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate plan key")
        result[key] = value
    return result


def _invalid_json_constant(_value):
    raise ValueError("non-finite plan value")


def parse_plan(payload: Any) -> PlanObservation:
    if not isinstance(payload, str):
        return PlanObservation("unreadable")
    try:
        payload.encode("utf-8", "strict")
        raw = json.loads(payload, object_pairs_hook=_plan_object, parse_constant=_invalid_json_constant)
    except (UnicodeError, ValueError, RecursionError):
        return PlanObservation("unreadable")
    if not isinstance(raw, dict) or not isinstance(raw.get("steps"), list):
        return PlanObservation("unreadable")
    steps = []
    for item in raw["steps"]:
        if (not isinstance(item, dict) or not isinstance(item.get("text"), str)
                or not isinstance(item.get("status"), str)):
            return PlanObservation("unreadable")
        text = item["text"]
        steps.append({"rawText": text, "text": clean_text(text, MAX_STEP_TEXT) or "",
                      "status": clean_status_token(item["status"])})
    return PlanObservation("inspected", steps)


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


def run_lifecycle(run: RunInfo | None) -> tuple[str, str, str, str | None]:
    """Return (status, runtimeStatus, activity, reason) for a thread's current run."""
    if run is None:
        return "unknown", "none", "No turn recorded", None
    raw = run.status
    activity = RUN_ACTIVITY.get(raw, "Unrecognized lifecycle status")
    if raw == 'blocked':
        return 'blocked', raw, 'Turn blocked', 'Execution blocked'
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


def build_agent(*, agent_id, parent_id, title, project, project_id, lineage_kind,
                run_id, provider_raw, model, status, runtime_status, activity, reason,
                plan, run_impact, updated_at, created_at=None, waiting=False, snoozed_until=None, settled_override=None):
    provider, label = provider_identity(provider_raw)
    return {"id": agent_id, "parentId": parent_id, "lineageKind": lineage_kind,
            "projectId": clean_id(project_id), "runId": run_id, "runtimeRole": None,
            "title": title, "project": project, "provider": provider, "providerLabel": label,
            "model": model or "Unknown", "status": status, "runtimeStatus": runtime_status,
            "executionState": execution_state(runtime_status, waiting=waiting),
            "snoozedUntil": snoozed_until,
            "settledOverride": settled_override,
            "activity": activity, "reason": reason, "createdAt": created_at, "updatedAt": updated_at,
            "planAvailability": plan.availability, "runImpact": run_impact, "_steps": plan.steps}


def observed_snooze_until(detail: dict, run: RunInfo | None, waiting: bool) -> str | None:
    """Keep a valid snooze unless the current run needs attention or finished after it."""
    until = detail.get('snoozed_until')
    if not until or waiting:
        return None
    try:
        wake = datetime.fromisoformat(until.replace('Z', '+00:00'))
        since = datetime.fromisoformat(detail['snoozed_at'].replace('Z', '+00:00')) if detail.get('snoozed_at') else None
        ended = datetime.fromisoformat(run.completed_at.replace('Z', '+00:00')) if run and run.completed_at else None
    except ValueError:
        return None
    if any(stamp is not None and stamp.tzinfo is None for stamp in (wake, since, ended)):
        return None
    if run and run.status in ('completed', 'failed'):
        if ended and since and ended > since:
            return None
        if run.status == 'failed' and (not ended or not since):
            return None
    return until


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
        native_sessions = load_native_sessions(conn, candidates)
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
        plan = plans.get(run.run_id, PlanObservation()) if run else PlanObservation()
        child_lineage = parent is not None or shells[tid].relationship == "subagent"
        provider = run.provider if run and run.provider else detail.get("provider")
        if sub is not None and not provider:
            provider = sub.provider
        model = (run.model if run else None) or detail.get("model") or (sub.model if sub else None)
        return build_agent(
            agent_id=f"thread:{tid}", parent_id=parent, title=thread_title(tid, sub, child_lineage),
            project=projects.get(detail.get("project_id"), "No project"), provider_raw=provider,
            project_id=detail.get("project_id"),
            lineage_kind="subagent" if child_lineage else "fork" if shells[tid].relationship == "fork" else "root",
            run_id=run.run_id if run else None, model=model, status=status, runtime_status=runtime_status,
            activity=activity, reason=reason, plan=plan,
            run_impact='waiting' if tid in blocking else execution_state(run.status) if run and execution_state(run.status) in RUN_IMPACTS else None,
            waiting=tid in blocking,
            snoozed_until=observed_snooze_until(detail, run, tid in blocking),
            settled_override=detail.get('settled_override'),
            created_at=detail.get("created_at"),
            updated_at=detail.get("updated_at") or shells[tid].updated_at,
        )

    def native_agent(row: SubagentRow, parent: str, project: str, project_id: str | None) -> dict[str, Any]:
        status, activity = subagent_lifecycle(row.status)
        return build_agent(
            agent_id=f"subagent:{row.subagent_id}", parent_id=parent, title=row.title or CHILD_TITLE,
            project=project, provider_raw=row.provider, model=row.model,
            project_id=project_id, lineage_kind="subagent", run_id=None, status=status, runtime_status=row.status,
            activity=activity, reason="Delegate failed" if status == "failed" else None,
            plan=PlanObservation(), run_impact=None, created_at=row.started_at, updated_at=row.updated_at,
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
            agents.extend(native_agent(row, agent["id"], agent["project"], agent["projectId"]) for row in rows)
            # Reverse so the stack pops children in creation order.
            stack.extend((c, agent["id"]) for c in reversed(child_threads))
            children_of[agent["id"]] = ([f"thread:{c}" for c in child_threads]
                                        + [f"subagent:{r.subagent_id}" for r in rows])

    propagate_child_activity(agents, children_of, held_activity)
    visible_threads = {agent['id'].removeprefix('thread:') for agent in agents if agent['id'].startswith('thread:')}
    owners: dict[tuple[str, str], set[str]] = {}
    for tid, provider, session in native_sessions:
        if tid in visible_threads:
            owners.setdefault((provider, session), set()).add('thread:' + tid)
    return Snapshot(sequence, agents, partial,
                    {key: next(iter(ids)) for key, ids in owners.items() if len(ids) == 1})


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
