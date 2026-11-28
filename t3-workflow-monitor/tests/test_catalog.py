"""Pack validation at the actual JSON boundary, with independent graph fixtures."""

from __future__ import annotations

import copy
import importlib.metadata
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import catalog as c

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/packs"


def fixture(name="accepted/worked-graph.json"):
    return json.loads((FIXTURES / name).read_text())


class PackTests(unittest.TestCase):
    def test_examples_and_accepted_json_documents(self):
        for path in sorted((FIXTURES / "accepted").glob("*.json")) + sorted(
            (ROOT / "examples").glob("*/pack.json")
        ):
            with self.subTest(path=path.name):
                result = c.load_pack(path)
                self.assertEqual(result.unresolved, ())
                self.assertEqual(result.warnings, ())

    def test_structural_rejections_at_json_boundary(self):
        for path in sorted((FIXTURES / "rejected-structure").glob("*.json")):
            with self.subTest(path=path.name), self.assertRaises(c.ValidationError):
                c.parse_pack(path.read_bytes())

    def test_semantic_rejections_are_independent(self):
        for path in sorted((FIXTURES / "rejected-semantic").glob("*.json")):
            with self.subTest(path=path.name):
                # These documents have supported fields and types. They fail the
                # graph/reference contract independently of schema validation.
                c.validate_structure(json.loads(path.read_text()))
                with self.assertRaises(c.ValidationError):
                    c.load_pack(path)

    def test_worked_branch_parallel_join_retry_is_not_a_linear_pipeline(self):
        workflow = c.validate_pack(fixture()).pack["workflows"][0]
        edges = {(e["from"], e["to"]) for e in workflow["edges"]}
        self.assertEqual(
            {target for source, target in edges if source == "triage"},
            {"research", "prototype", "docs"},
        )
        self.assertEqual(
            {source for source, target in edges if target == "join"},
            {"research", "prototype", "docs"},
        )
        self.assertIn(("review", "prototype"), edges)
        self.assertIn(("review", "delivery"), edges)
        self.assertEqual(
            workflow["nodes"][1]["delegation"]["referenceIds"], ["research-child"]
        )

    def test_duplicate_node_dangling_edge_and_unreachable_have_distinct_errors(self):
        for name, code in [
            ("duplicate-node", "duplicate-id"),
            ("dangling-edge", "missing-target"),
            ("unreachable-node", "unreachable"),
        ]:
            with self.subTest(name=name), self.assertRaises(
                c.ValidationError
            ) as caught:
                c.load_pack(FIXTURES / "rejected-semantic" / (name + ".json"))
            self.assertEqual(caught.exception.code, code)
            if name == "unreachable-node":
                self.assertIn("orphan", str(caught.exception))

    def test_duplicate_json_object_keys_are_rejected_before_overwriting(self):
        raw = json.dumps(fixture())
        for original, duplicate in [
            ('"id": "field-lab"', '"id":"overwritten","id":"field-lab"'),
            ('"guides": {}', '"guides":{},"guides":{}'),
        ]:
            with self.subTest(original=original), self.assertRaises(
                c.ValidationError
            ) as caught:
                c.parse_pack(raw.replace(original, duplicate, 1))
            self.assertEqual(caught.exception.code, "duplicate-key")

    def test_utf8_json_and_nonfinite_numbers(self):
        for raw in (
            b"\xff",
            b"{",
            b"NaN",
            b"Infinity",
            json.dumps(fixture()).replace("2.1.0", "\\ud800", 1).encode(),
        ):
            with self.subTest(raw=raw[:15]), self.assertRaises(c.ValidationError):
                c.parse_pack(raw)
        pack = fixture()
        pack["workflows"][0]["nodes"][0]["layout"] = {"column": float("nan")}
        with self.assertRaises(c.ValidationError):
            c.validate_pack(pack)

    def test_byte_limit_is_utf8_and_includes_document_whitespace(self):
        raw = json.dumps(fixture()).encode()
        padded = raw + b" " * (c.MAX_PACK_BYTES - len(raw))
        c.parse_pack(padded)
        with self.assertRaises(c.ValidationError) as caught:
            c.parse_pack(padded + b" ")
        self.assertEqual(caught.exception.code, "size")
        # Unicode code points do not measure the wire/document byte budget.
        pack = fixture()
        for i in range(32):
            pack["workflows"][0]["guides"][f"g-{i}"] = {
                "title": "😀" * 12000,
                "takeaway": "x",
                "checks": [],
                "output": "x",
                "prompt": "x",
            }
        with self.assertRaises(c.ValidationError) as caught:
            c.validate_pack(pack)
        self.assertEqual(caught.exception.code, "size")

    def test_node_edge_workflow_maxima_are_accepted(self):
        pack = fixture()
        workflow = pack["workflows"][0]
        workflow["nodes"] = [
            {"id": f"n-{i}", "kind": "step", "label": str(i)} for i in range(256)
        ]
        workflow["entryNode"] = "n-0"
        workflow["edges"] = [{"from": f"n-{i}", "to": f"n-{i+1}"} for i in range(255)]
        workflow["edges"] += [{"from": "n-255", "to": "n-0"}] * (1024 - 255)
        workflow.pop("references")
        pack["workflows"] = [workflow]
        c.validate_pack(pack)
        # Maxima are independent and the total byte budget still applies.
        workflow = fixture()["workflows"][1]
        pack["workflows"] = [
            dict(copy.deepcopy(workflow), id=f"w-{i}") for i in range(32)
        ]
        c.validate_pack(pack)

    def test_namespace_duplicates_and_all_reference_positions(self):
        pack = fixture("accepted/rich-blocks.json")
        for field in ("panels", "checklistSections"):
            value = copy.deepcopy(pack)
            value["workflows"][0][field].append(
                copy.deepcopy(value["workflows"][0][field][0])
            )
            with self.subTest(field=field), self.assertRaises(
                c.ValidationError
            ) as caught:
                c.validate_pack(value)
            self.assertEqual(caught.exception.code, "duplicate-id")
        for group in ("guides", "panels"):
            value = copy.deepcopy(pack)
            blocks = (
                value["workflows"][0]["guides"]["guide"]["details"]
                if group == "guides"
                else value["workflows"][0]["panels"][0]["blocks"]
            )
            blocks[-1]["refIds"] = ["missing"]
            with self.subTest(group=group), self.assertRaises(c.ValidationError):
                c.validate_pack(value)
        value = fixture()
        value["workflows"][0]["references"][0] = {
            "id": "research-child",
            "kind": "external",
            "label": "Not a child",
            "url": "https://example.org",
        }
        with self.assertRaises(c.ValidationError) as caught:
            c.validate_pack(value)
        self.assertEqual(caught.exception.code, "reference-kind")

    def test_ids_versions_and_source_delimiter(self):
        for valid in ("lab", "a" * 32, "lab-1"):
            self.assertEqual(c.validate_source_id(valid), valid)
        for invalid in ("lab:thread:b", "a" * 33, "Lab", "lab\n", "láb", ""):
            with self.subTest(invalid=invalid), self.assertRaises(c.ValidationError):
                c.validate_source_id(invalid)
        for version in ("0.0.0", "99999.99999.99999"):
            pack = fixture()
            pack["version"] = version
            c.validate_pack(pack)
        for version in ("01.0.0", "100000.0.0", "1.2", "1.2.3-beta", "1.2.3\n"):
            pack = fixture()
            pack["version"] = version
            with self.subTest(version=version), self.assertRaises(c.ValidationError):
                c.validate_pack(pack)

    def test_bounded_errors_do_not_echo_hostile_values(self):
        pack = fixture()
        pack["workflows"][0]["nodes"][0]["id"] = "secret" * 10000
        with self.assertRaises(c.ValidationError) as caught:
            c.validate_pack(pack)
        self.assertLess(len(str(caught.exception)), 600)
        self.assertNotIn("secret", str(caught.exception))

    def test_private_links_are_disclosed_without_fetching(self):
        pack = fixture()
        pack["workflows"][0]["references"].append(
            {
                "id": "local",
                "kind": "external",
                "label": "Private",
                "url": "https://100.100.100.100:443/private",
            }
        )
        pack["workflows"][0]["references"].append(
            {
                "id": "tailnet",
                "kind": "external",
                "label": "Private",
                "url": "https://machine.example.ts.net/docs",
            }
        )
        self.assertEqual(
            c.validate_pack(pack).warnings,
            ("private-reference:delivery/local", "private-reference:delivery/tailnet"),
        )


class CatalogTests(unittest.TestCase):
    def test_external_draft_discloses_and_catalog_resolves(self):
        pack = fixture()
        pack["workflows"][0]["references"][0].update(
            packId="library", version="1.0.0", workflowId="investigation"
        )
        pack["suggestedBindings"] = {"rootDefault": "library/investigation"}
        result = c.validate_pack(pack)
        self.assertEqual(
            result.unresolved, ("library/investigation", "library@1.0.0/investigation")
        )
        with self.assertRaises(c.ValidationError):
            c.Catalog([pack], {"field-lab": "2.1.0"})
        other = fixture()
        other.update(id="library", version="1.0.0")
        catalog = c.Catalog([pack, other], {"field-lab": "2.1.0", "library": "1.0.0"})
        self.assertEqual(
            catalog.require_workflow("library/investigation")["id"], "investigation"
        )
        catalog.validate_bindings(
            {"rootDefault": "field-lab/delivery", "childDefault": None}
        )
        for binding in ("field-lab/missing", "library@2.0.0/investigation", "delivery"):
            with self.subTest(binding=binding), self.assertRaises(c.ValidationError):
                catalog.validate_bindings({"rootDefault": binding})

    def test_unpinned_requires_explicit_active_selection(self):
        self.assertEqual(c.Catalog([]).packs, [])
        with self.assertRaises(c.ValidationError):
            c.Catalog([]).require_workflow("field-lab/delivery")
        with self.assertRaises(c.ValidationError):
            c.Catalog([fixture()], [])
        catalog = c.Catalog([fixture()])
        with self.assertRaises(c.ValidationError):
            catalog.require_workflow("field-lab/delivery")
        self.assertEqual(
            catalog.require_workflow("field-lab@2.1.0/delivery")["id"], "delivery"
        )
        with self.assertRaises(c.ValidationError):
            c.Catalog([fixture()], {"field-lab": "9.0.0"})

    def test_fixed_catalog_and_canonical_digest(self):
        pack = fixture()
        catalog = c.Catalog([pack], {"field-lab": "2.1.0"})
        pack["workflows"].clear()
        exported = catalog.packs
        exported[0]["workflows"].clear()
        workflow = catalog.require_workflow("field-lab/delivery")
        workflow["nodes"].clear()
        self.assertEqual(
            len(catalog.require_workflow("field-lab/delivery")["nodes"]), 7
        )
        reordered = json.loads(json.dumps(fixture(), sort_keys=True))
        self.assertEqual(catalog.digests, c.Catalog([reordered]).digests)
        self.assertEqual(len(catalog.digests["field-lab@2.1.0"]), 64)
        with self.assertRaises(c.ValidationError):
            c.Catalog([fixture(), fixture()])

    def test_catalog_count_and_byte_bounds(self):
        packs = [dict(fixture(), id=f"pack-{i}") for i in range(16)]
        c.Catalog(packs)
        with self.assertRaises(c.ValidationError):
            c.Catalog(packs + [dict(fixture(), id="one-more")])
        for pack in packs:
            pack["workflows"] = copy.deepcopy(pack["workflows"])
            for i in range(20):
                pack["workflows"][0]["guides"][f"g-{i}"] = {
                    "title": "x" * 12000,
                    "takeaway": "x",
                    "checks": [],
                    "output": "x",
                    "prompt": "x",
                }
        with self.assertRaises(c.ValidationError) as caught:
            c.Catalog(packs)
        self.assertEqual(caught.exception.code, "size")


class AuthoringSchemaParityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Required dev check, deliberately not silently skipped when absent.
        from jsonschema import Draft202012Validator

        if importlib.metadata.version("jsonschema") != "4.26.0":
            raise AssertionError(
                "Install requirements-schema-dev.txt for the pinned parity check"
            )
        schema = json.loads((ROOT / "schemas/workflow-pack.schema.json").read_text())
        Draft202012Validator.check_schema(schema)
        cls.validator = Draft202012Validator(schema)

    def test_shared_accepted_and_rejected_structural_documents(self):
        for directory, accepted in [
            ("accepted", True),
            ("rejected-structure", False),
            ("rejected-semantic", True),
        ]:
            for path in sorted((FIXTURES / directory).glob("*.json")):
                value = json.loads(path.read_text())
                with self.subTest(path=path):
                    self.assertEqual(self.validator.is_valid(value), accepted)
                    if accepted:
                        c.validate_structure(value)
                    else:
                        with self.assertRaises(c.ValidationError):
                            c.validate_structure(value)
        for path in (ROOT / "examples").glob("*/pack.json"):
            with self.subTest(path=path):
                self.validator.validate(json.loads(path.read_text()))


if __name__ == "__main__":
    unittest.main()
