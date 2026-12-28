"""Pin the structure of the bundled Firstpick workflow pack."""

import json
from pathlib import Path
import unittest

PACK = Path(__file__).resolve().parents[1] / "examples/firstpick/pack.json"


class FirstpickPackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pack = json.loads(PACK.read_text())

    def test_inventory_is_complete(self):
        workflows = self.pack["workflows"]
        self.assertEqual(len(workflows), 12)
        self.assertEqual(sum(len(w["nodes"]) for w in workflows), 134)
        self.assertEqual(len(workflows[0]["guides"]), 15)
        self.assertEqual(sum(len(w["guides"]) for w in workflows[1:]), 88)
        self.assertEqual(len(workflows[0]["checklistSections"]), 3)
        self.assertEqual(
            [g["displayLabel"] for g in list(workflows[0]["guides"].values())[8:]],
            ["R1", "R2", "R3", "R4", "R5", "R6", "R7"],
        )

    def test_review_graph_preserves_routes_and_blocker_exit(self):
        main = self.pack["workflows"][0]
        edges = {(e["from"], e["to"]): e for e in main["edges"]}
        expected = {
            ("authorization", "ask"),
            ("ask", "step-5"),
            ("step-6", "direct"),
            ("step-6", "child"),
            ("direct", "step-7"),
            ("child", "step-7"),
            ("passed", "step-6"),
            ("review-needed", "step-8"),
            ("review-findings", "review-blocked"),
            ("review-fixes-needed", "step-8"),
            ("review-fix", "review-recheck"),
            ("review-clear", "review-blocked"),
            ("review-clear", "step-8"),
        }
        self.assertTrue(expected <= edges.keys())
        self.assertFalse(any(source == "review-blocked" for source, _ in edges))
        self.assertEqual(edges["passed", "step-6"]["compactLabel"], "Retry")
        for workflow in self.pack["workflows"][1:]:
            self.assertIn(
                {
                    "from": "role-gate",
                    "to": "role-handoff",
                    "label": "Yes",
                    "route": "side-right",
                },
                workflow["edges"],
            )


if __name__ == "__main__":
    unittest.main()
