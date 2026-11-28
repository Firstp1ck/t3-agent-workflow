"""Assemble fixed validated workflow catalogs into portable, self-contained pages.

No configuration, sessions, source paths or wallpaper enter this module. W3 owns
live transport; W4 supplies the export catalog and owns configuration writes.
"""

from __future__ import annotations

import base64
import hashlib
import html
from pathlib import Path
import re

from catalog import Catalog, canonical_bytes
from states import STATES, RUN_IMPACTS, state_css

WEB = Path(__file__).resolve().parent / "web"
MAX_PAGE_BYTES = 6 * 1024 * 1024
_COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")
_THEME_KEYS = {"canvas", "foreground", "accent", "surface", "surfaceOverlay", "border", "secondary", "focus", "mutedForeground"}


def html_json(value) -> str:
    """Serialize inert JSON, escaping HTML delimiters and JS line separators."""
    text = canonical_bytes(value).decode("utf-8")
    for char, escaped in (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"), ("\u2028", "\\u2028"), ("\u2029", "\\u2029")):
        text = text.replace(char, escaped)
    return text


def catalog_document(catalog: Catalog) -> dict:
    """Return public definitions and a stable revision of the complete catalog."""
    if not isinstance(catalog, Catalog):
        raise TypeError("assembly requires a validated Catalog")
    body = {"packs": catalog.packs, "activeVersions": catalog.active_versions, "digests": catalog.digests}
    return {**body, "revision": hashlib.sha256(canonical_bytes(body)).hexdigest()}


def portable_theme(theme: dict | None = None) -> dict:
    """Select portable color fields only; never include a wallpaper or paths."""
    theme = theme or {}
    colors = theme.get("colors", {})
    if not isinstance(colors, dict):
        raise ValueError("theme colors must be an object")
    return {
        "appearance": "light" if theme.get("appearance") == "light" else "dark",
        "colors": {key: value for key, value in colors.items() if key in _THEME_KEYS and isinstance(value, str) and _COLOR.fullmatch(value)},
        "background": None,
    }


def assemble_page(catalog: Catalog, workflow_ref: str | None, *, mode: str = "reference", theme: dict | None = None) -> bytes:
    """Return bounded UTF-8 HTML from shared sources and a fixed catalog.

    Reference pages make no requests. Live pages add bounded same-origin polling
    and embed a pristine offline reference for sharing. The HTTP server derives
    its policy from these final assembled bytes. A null workflow starts empty.
    """
    if mode not in ("reference", "live"):
        raise ValueError("unsupported page mode")
    if workflow_ref is not None:
        catalog.require_workflow(workflow_ref)
    document = catalog_document(catalog)
    options = {"initialWorkflow": workflow_ref, "followHash": mode == "reference",
               "states": STATES, "runImpacts": sorted(RUN_IMPACTS)}
    style = (WEB / "styles.css").read_text(encoding="utf-8")
    style += '\n' + state_css()
    if mode == "live":
        style += "\n" + (WEB / "live.css").read_text(encoding="utf-8")
    reference_data = ""
    if mode == "live":
        offline = assemble_page(catalog, workflow_ref, theme=theme).decode("utf-8")
        reference_data = '<script type="application/json" id="offline-reference">' + html_json(offline) + '</script>'
    script = "\n".join((WEB / name).read_text(encoding="utf-8") for name in ("layout.js", "renderer.js"))
    script += "\ndocument.addEventListener('DOMContentLoaded', () => {\n"
    script += "const referenceHTML='<!doctype html>\\n'+document.documentElement.outerHTML;\n"
    script += "const catalog=JSON.parse(document.getElementById('workflow-catalog').textContent);\n"
    script += "const options=JSON.parse(document.getElementById('workflow-options').textContent);\n"
    if mode == "reference":
        script += "options.referenceHTML=referenceHTML;\n"
    else:
        script += "options.referenceHTML=JSON.parse(document.getElementById('offline-reference').textContent);\n"
    script += "window.agentWorkflow=WorkflowRenderer.create(document.getElementById('agent-workflow'),catalog,options);\n"
    script += (WEB / "mobile.js").read_text(encoding="utf-8")
    script += (WEB / "theme.js").read_text(encoding="utf-8")
    script += (WEB / "disclosures.js").read_text(encoding="utf-8")
    if mode == "live":
        script += (WEB / "live.js").read_text(encoding="utf-8")
    script += "\n});\n"
    if "</script" in script.lower() or "</style" in style.lower():
        raise ValueError("shared source contains an HTML closing delimiter")
    digest = base64.b64encode(hashlib.sha256(script.encode("utf-8")).digest()).decode("ascii")
    connect = "'none'" if mode == "reference" else "'self'"
    policy = f"default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; img-src data: blob:; connect-src {connect}; frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'"
    shell = (WEB / "shell.html").read_text(encoding="utf-8")
    live_host = (WEB / "live.html").read_text(encoding="utf-8") if mode == "live" else ""
    page = f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta http-equiv="Content-Security-Policy" content="{html.escape(policy, quote=True)}">
<title>Workflow reference</title><style>{style}</style></head><body data-mode="{mode}">
{live_host}{shell}
<script type="application/json" id="workflow-catalog">{html_json(document)}</script>
<script type="application/json" id="workflow-options">{html_json(options)}</script>
<script type="application/json" id="agent-monitor-theme">{html_json(portable_theme(theme))}</script>
{reference_data}<script>{script}</script></body></html>
'''.encode("utf-8")
    if len(page) > MAX_PAGE_BYTES:
        raise ValueError("assembled page exceeds 6 MiB")
    return page


def export_reference(catalog: Catalog, workflow_ref: str, output: str | Path, *, theme: dict | None = None) -> int:
    """Validate/assemble before writing an explicit output path; return bytes."""
    if workflow_ref is None:
        raise ValueError("reference export requires a workflow")
    page = assemble_page(catalog, workflow_ref, theme=theme)
    return Path(output).write_bytes(page)


def page_policy(page: bytes) -> str:
    """Return the assembler's actual CSP with the HTTP-only framing directive."""
    match = re.search(rb'<meta http-equiv="Content-Security-Policy" content="([^"]+)">', page)
    if match is None:
        raise ValueError("assembled page has no policy")
    return html.unescape(match[1].decode("ascii")) + "; frame-ancestors 'none'"
