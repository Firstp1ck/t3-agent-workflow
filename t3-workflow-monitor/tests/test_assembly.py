"""Exercise the actual validated-catalog-to-offline-page boundary."""

import base64
import copy
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assemble import MAX_PAGE_BYTES, assemble_page, catalog_document, export_reference, html_json
from catalog import Catalog, ValidationError, load_pack

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "t3-workflow-monitor"


class PageParts(HTMLParser):
    def __init__(self, raw):
        super().__init__()
        self.policy = ""
        self.scripts = {}
        self.active = None
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta" and attrs.get("http-equiv") == "Content-Security-Policy":
            self.policy = attrs["content"]
        if tag == "script":
            self.active = attrs.get("id", "executable")
            self.scripts[self.active] = ""

    def handle_data(self, data):
        if self.active is not None:
            self.scripts[self.active] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self.active = None


def example(name="firstpick"):
    pack = load_pack(APP / f"examples/{name}/pack.json").pack
    return Catalog([pack], {pack["id"]: pack["version"]})


class AssemblyTests(unittest.TestCase):
    def test_reference_is_reproducible_and_self_contained(self):
        page = assemble_page(example(), "firstpick@1.0.0/main")
        self.assertEqual(page, (ROOT / "agent-workflow.html").read_bytes())
        parts = PageParts(page.decode())
        self.assertEqual(len(parts.scripts), 4)
        self.assertNotIn("<script src", page.decode())
        self.assertNotIn("live-monitor", page.decode())
        self.assertNotIn("fetch(", parts.scripts["executable"])
        self.assertLess(len(page), MAX_PAGE_BYTES)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "alone.html"
            self.assertEqual(export_reference(example(), "firstpick@1.0.0/main", path), len(page))
            self.assertEqual(path.read_bytes(), page)

    def test_csp_hash_matches_actual_script_and_offline_policy_blocks_network(self):
        parts = PageParts(assemble_page(example("minimal"), "lab-notes/publish-note").decode())
        digest = base64.b64encode(hashlib.sha256(parts.scripts["executable"].encode()).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}'", parts.policy)
        for directive in ("default-src 'none'", "connect-src 'none'", "frame-src 'none'", "object-src 'none'", "base-uri 'none'", "form-action 'none'"):
            self.assertIn(directive, parts.policy)
        self.assertNotIn("unsafe-eval", parts.policy)
        self.assertNotIn("script-src 'unsafe-inline'", parts.policy)

    def test_json_escaping_survives_script_closers_and_unicode(self):
        hostile = '</ScRiPt><img src=x onerror="globalThis.pwned=1">&>\u2028\u2029'
        encoded = html_json({"text": hostile})
        self.assertEqual(json.loads(encoded)["text"], hostile)
        for character in "<>&\u2028\u2029":
            self.assertNotIn(character, encoded)
        pack = example("minimal").packs[0]
        pack["workflows"][0]["starterBrief"] = hostile
        catalog = Catalog([pack], {pack["id"]: pack["version"]})
        parts = PageParts(assemble_page(catalog, "lab-notes/publish-note").decode())
        self.assertEqual(json.loads(parts.scripts["workflow-catalog"])["packs"][0]["workflows"][0]["starterBrief"], hostile)
        self.assertEqual(len(parts.scripts), 4)

    def test_catalog_revision_tracks_definitions_and_active_versions(self):
        catalog = example()
        document = catalog_document(catalog)
        self.assertEqual(document["revision"], catalog_document(catalog)["revision"])
        pack = catalog.packs[0]
        pack["title"] += " revised"
        self.assertNotEqual(document["revision"], catalog_document(Catalog([pack], catalog.active_versions))["revision"])
        self.assertNotEqual(document["revision"], catalog_document(Catalog(catalog.packs))["revision"])
        self.assertEqual(document["digests"], catalog.digests)

    def test_private_theme_fields_are_never_embedded(self):
        secret = "PRIVATE-config-sessions-sourcepaths-wallpaper"
        page = assemble_page(example(), "firstpick/main", theme={"name": secret, "sourcePath": secret, "background": secret, "colors": {"canvas": "#123456", "unknown": secret, "accent": "red; background:url(secret)"}})
        self.assertNotIn(secret.encode(), page)
        theme = json.loads(PageParts(page.decode()).scripts["agent-monitor-theme"])
        self.assertEqual(theme, {"appearance": "dark", "background": None, "colors": {"canvas": "#123456"}})

    def test_validation_precedes_writes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "existing.html"
            path.write_text("keep me")
            with self.assertRaises(ValidationError):
                export_reference(example(), "firstpick/missing", path)
            with self.assertRaisesRegex(ValueError, "requires a workflow"):
                export_reference(example(), None, path)
            self.assertEqual(path.read_text(), "keep me")
        with self.assertRaises(TypeError):
            assemble_page({"packs": []}, None)
        with self.assertRaises(ValueError):
            assemble_page(example(), None, mode="unknown")

    def test_live_page_bundles_transport_and_pristine_offline_export(self):
        live = assemble_page(example(), None, mode="live").decode()
        self.assertIn('id="live-monitor"', live)
        self.assertIn("connect-src 'self'", PageParts(live).policy)
        self.assertIn("fetch(", PageParts(live).scripts["executable"])
        from assemble import page_policy
        parts = PageParts(live)
        digest = base64.b64encode(hashlib.sha256(parts.scripts["executable"].encode()).digest()).decode()
        self.assertIn(f"script-src 'sha256-{digest}'", page_policy(live.encode()))
        offline = json.loads(parts.scripts["offline-reference"])
        self.assertNotIn("fetch(", PageParts(offline).scripts["executable"])
        self.assertNotIn('id="live-monitor"', offline)
        from states import STATES, RUN_IMPACTS
        self.assertEqual(json.loads(PageParts(live).scripts["workflow-options"]),
                         {"initialWorkflow": None, "followHash": False, "states": STATES,
                          "runImpacts": sorted(RUN_IMPACTS)})

    def test_final_limit_applies_after_html_escaping(self):
        # Six individually valid packs fit the 3 MiB normalized catalog. Their
        # '<' rich text expands sixfold in HTML, so only assembly must reject it.
        template = example("minimal").packs[0]
        packs = []
        for index in range(6):
            pack = copy.deepcopy(template)
            pack["id"] = f"sample-{index}"
            workflow = pack["workflows"][0]
            workflow["starterBrief"] = "<" * 16000
            for guide in workflow["guides"].values():
                for key in ("takeaway", "output", "prompt"):
                    guide[key] = "<" * 16000
                guide["checks"] = ["<" * 16000] * 3
            packs.append(pack)
        catalog = Catalog(packs, {pack["id"]: pack["version"] for pack in packs})
        with self.assertRaisesRegex(ValueError, "6 MiB"):
            assemble_page(catalog, "sample-0/publish-note")


if __name__ == "__main__":
    unittest.main()
