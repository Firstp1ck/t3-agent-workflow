#!/usr/bin/env python3
"""Read-only live companion server for the T3 agent workflow page.

Reads T3's V2 projection tables from ``statev2.sqlite`` through a read-only
connection and serves a sanitized snapshot using API contract v2 on 127.0.0.1.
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
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

if __name__ == "__main__":
    # Local imports precede main's filesystem restriction on direct startup.
    sys.dont_write_bytecode = True

from adapters.t3 import (
    CHILD_TITLE, FORK_TITLE, ROOT_TITLE, MAX_AGENTS, MAX_ID, MAX_LABEL,
    MAX_PLAN_PAYLOAD_BYTES, MAX_PLAN_STEPS, MAX_STEP_TEXT, MAX_TITLE, MAX_ROOTS,
    MAX_PENDING_ROWS, FULL_REFRESH_MAX_AGE_S, REFRESH_MS,
    Snapshot, SchemaError, active_thread_ids, clean_id, clean_status_token,
    clean_text, clean_timestamp, iso_timestamp, open_readonly, read_sequence,
    check_schema, VERSION_RE,
)
from adapters import t3
from assemble import assemble_page, catalog_document, page_policy
from catalog import Catalog, load_pack
from evidence import EvidenceResolver, MAX_AGENT_BYTES, agent_identity
from configuration import ConfigurationStore, default_config_path, source_paths

API_SCHEMA_VERSION = 2
MAX_JSON_BODY = 16 * 1024 * 1024
MAX_SETTINGS_BYTES = 2 * 1024 * 1024
MAX_THEME_BYTES = 12 * 1024 * 1024
MAX_BACKGROUND_BYTES = 6 * 1024 * 1024
MAX_BACKGROUND_URL_CHARS = 4 * ((MAX_BACKGROUND_BYTES + 2) // 3) + len("data:image/avif;base64,")
MAX_FTYP_BYTES = 4096
MAX_INDEX_BYTES = 6 * 1024 * 1024
THEME_CACHE_S = 5.0
REQUEST_SOCKET_TIMEOUT_S = 10.0
DEFAULT_PORT = 8876
DEFAULT_USERDATA = Path.home() / ".t3" / "userdata"

def fixed_catalog() -> Catalog:
    """Bundled fallback for library callers; main loads validated configuration."""
    pack = load_pack(Path(__file__).resolve().parent / "examples/firstpick/pack.json").pack
    return Catalog([pack], {pack["id"]: pack["version"]})


def wire_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def read_snapshot(conn, resolver: EvidenceResolver, source_id="t3-local") -> Snapshot:
    observed = t3.read_snapshot(conn)
    agents = []
    for observation in observed.agents:
        agent = dict(observation)
        kind, raw_id = agent["id"].split(":", 1)
        agent["id"] = agent_identity(source_id, kind, raw_id)
        if agent["parentId"] is not None:
            kind, raw_parent = agent["parentId"].split(":", 1)
            agent["parentId"] = agent_identity(source_id, kind, raw_parent)
        steps = agent.pop("_steps")
        agent.update(resolver.resolve(source_id, agent["projectId"], agent["lineageKind"], agent["planAvailability"], steps))
        # Evidence always uses the complete bounded plan. Only display previews
        # yield to the record ceiling; the mandatory constructor must fit alone.
        agent["taskPlan"] = []
        agent["previewTruncated"] = len(steps) > MAX_PLAN_STEPS
        if len(wire_bytes(agent)) > MAX_AGENT_BYTES:
            raise ValueError("mandatory agent record exceeds budget")
        for step in steps[:MAX_PLAN_STEPS]:
            preview = {"text": step["text"], "status": step["status"]}
            agent["taskPlan"].append(preview)
            if len(wire_bytes(agent)) > MAX_AGENT_BYTES:
                agent["taskPlan"].pop()
                agent["previewTruncated"] = True
                break
        agents.append(agent)
    return Snapshot(observed.sequence, agents, observed.truncated,
                    {key: agent_identity(source_id, 'thread', value.removeprefix('thread:'))
                     for key, value in observed.native_sessions.items()})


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
                 connect: Callable[[Path], sqlite3.Connection] = open_readonly,
                 catalog: Catalog | None = None, source_id: str = "t3-local",
                 source_bindings: dict | None = None, project_bindings: dict | None = None) -> None:
        # Intervals use the monotonic clock so a wall-clock step cannot freeze or skip refreshes;
        # the wall clock only labels sampledAt and lastSuccessAt.
        self.catalog = catalog if catalog is not None else fixed_catalog()
        self.resolver = EvidenceResolver(self.catalog, source_bindings=source_bindings, project_bindings=project_bindings)
        agent_identity(source_id, "thread", "validation")
        self.source_id = source_id
        self.catalog_revision = catalog_document(self.catalog)["revision"]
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

    @property
    def native_sessions(self) -> dict[tuple[str, str], str]:
        with self._lock:
            return dict(self._snapshot.native_sessions) if self._status == 'connected' and self._snapshot else {}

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
                snapshot = read_snapshot(conn, self.resolver, self.source_id)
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
            "catalogRevision": self.catalog_revision,
            "connection": {
                "status": self._status,
                "sampledAt": self._sampled_at,
                "lastSuccessAt": self._last_success_at,
                "refreshMs": REFRESH_MS,
                "error": self._error,
            },
            "source": {
                "id": self.source_id,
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

    def __init__(self, port: int, sampler: StateSampler, theme: ThemeCache, page: bytes | None = None,
                 *, verbose: bool = False, trusted_tailscale_origin: str | None = None) -> None:
        trusted_origin = tailscale_origin(trusted_tailscale_origin) if trusted_tailscale_origin else None
        self.page = page if page is not None else assemble_page(sampler.catalog, None, mode="live")
        if not isinstance(self.page, bytes) or len(self.page) > MAX_INDEX_BYTES:
            raise ValueError("invalid assembled page")
        self.page_csp = page_policy(self.page)
        super().__init__(("127.0.0.1", port), MonitorHandler)
        self.sampler = sampler
        self.theme = theme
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
        self._send(HTTPStatus.OK, self.server.page, "text/html; charset=utf-8", csp=self.server.page_csp)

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
    parser.add_argument("--config", type=Path, default=None, help="private configuration pointer, default XDG user config")
    parser.add_argument("--source", default=None, help="explicit registered source ID, default selected source")
    parser.add_argument("--userdata", type=Path, default=None,
                        help="T3 userdata directory for theme and version (default ~/.t3/userdata)")
    parser.add_argument("--database", type=Path, default=None,
                        help="statev2.sqlite path (default <userdata>/statev2.sqlite)")
    parser.add_argument("--verbose", action="store_true", help="log method, route and status per request")
    parser.add_argument("--tailscale-origin", type=tailscale_origin, default=None,
                        help="exact trusted HTTPS .ts.net origin used by Tailscale Serve")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    args.userdata_explicit = args.userdata is not None
    args.database_explicit = args.database is not None
    if args.userdata is None:
        args.userdata = DEFAULT_USERDATA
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
    try:
        loaded = ConfigurationStore(args.config or default_config_path()).load(allow_missing=args.config is None)
        source_id, args.database, args.userdata = source_paths(
            loaded, args.source, database=args.database if args.database_explicit else None,
            userdata=args.userdata if args.userdata_explicit else None, default_userdata=DEFAULT_USERDATA)
        page = assemble_page(loaded.catalog, None, mode="live")
        sampler = StateSampler(args.database, args.userdata, catalog=loaded.catalog, source_id=source_id,
                               source_bindings=loaded.source_bindings, project_bindings=loaded.project_bindings)
        reports_path = ConfigurationStore(args.config or default_config_path()).root / 'live.sqlite'
        if reports_path.exists():
            from reports import CombinedSampler
            sampler = CombinedSampler(sampler, reports_path)
    except (ValueError, OSError):
        print("t3-workflow-monitor: cannot load configuration or assemble workflow catalog; validate the selected config with cli.py", file=sys.stderr)
        return 1
    theme = ThemeCache(args.userdata)
    try:
        server = MonitorServer(args.port, sampler, theme, page, verbose=args.verbose,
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
