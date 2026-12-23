"""v1.0.47 — عقد الموافقة المجمّد: ملف مسجّل من تشغيل حقيقي، وسكربت بيفحصه.

الباني في بيئة تانية ومفيش شبكة بيننا، فالعقد بيتجمّد في ملف فيه طلب وردّ
بالحرف، والاتنين بيتفحصوا بنفس السكربت.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "contract"))

import contract_check                                    # noqa: E402
from record_contract import Live, CONFIRM_LINE           # noqa: E402

CONTRACT = ROOT / "contract" / "approval-contract.json"
WANTED = ["typed_missing_line", "typed_wrong_line", "typed_correct_line",
          "tap_without_line", "none_without_line", "missing_id",
          "approvals_item_shape"]


class ContractFileTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(CONTRACT.read_text(encoding="utf-8"))

    def test_the_file_carries_the_seven_cases_with_literal_requests(self):
        names = [c["name"] for c in self.data["cases"]]
        self.assertEqual(names, WANTED)
        for case in self.data["cases"]:
            self.assertIn("status", case["response"], case["name"])
            self.assertIn("path", case["request"], case["name"])
            self.assertIn("body", case["response"], case["name"])

    def test_it_says_it_was_recorded_not_written(self):
        meta = self.data["_meta"]
        self.assertIn("recorded_from", meta)
        self.assertIn("live server", meta["recorded_from"])
        self.assertEqual(meta["confirm_line"], CONFIRM_LINE)

    def test_the_expected_codes_are_the_ones_the_gate_needs(self):
        got = {c["name"]: c["response"]["status"] for c in self.data["cases"]}
        self.assertEqual(got["typed_missing_line"], 400)
        self.assertEqual(got["typed_wrong_line"], 400)
        self.assertEqual(got["typed_correct_line"], 200)
        self.assertEqual(got["tap_without_line"], 200)
        self.assertEqual(got["none_without_line"], 200)
        self.assertEqual(got["missing_id"], 404)
        self.assertEqual(got["approvals_item_shape"], 200)
        shape = [c for c in self.data["cases"]
                 if c["name"] == "approvals_item_shape"][0]
        for key in ("confirm", "confirm_text", "risk", "effect"):
            self.assertIn(key, shape["expect_item_keys"])


class CompareTests(unittest.TestCase):
    def test_a_wrong_status_is_reported(self):
        case = {"response": {"status": 400, "body": {"error": "x"}}}
        self.assertTrue(contract_check.compare(case, 200, '{"error": "x"}'))

    def test_a_missing_key_is_reported(self):
        case = {"response": {"status": 400, "body": {"error": "x", "confirm": "typed"}}}
        diffs = contract_check.compare(case, 400, '{"error": "x"}')
        self.assertTrue(any("ناقصة" in d for d in diffs), diffs)

    def test_a_matching_response_passes(self):
        case = {"response": {"status": 400,
                             "body": {"error": "أي صياغة", "confirm": "typed"}}}
        self.assertEqual(contract_check.compare(
            case, 400, '{"error": "صياغة تانية", "confirm": "typed"}'), [])


class LiveRunTests(unittest.TestCase):
    def test_the_checker_passes_on_a_live_server(self):
        tmp = tempfile.mkdtemp()
        live = Live(tmp)
        try:
            data = json.loads(CONTRACT.read_text(encoding="utf-8"))
            ws = Path(tmp) / "ws"
            fresh = {}
            for name, tool, args in (
                    ("typed_missing_line", "move_file",
                     {"source": "r1.txt", "destination": "d1.txt"}),
                    ("typed_wrong_line", "move_file",
                     {"source": "r2.txt", "destination": "d2.txt"}),
                    ("typed_correct_line", "move_file",
                     {"source": "r3.txt", "destination": "d3.txt"}),
                    ("tap_without_line", "write_file",
                     {"path": "t2.md", "content": "ن"}),
                    ("none_without_line", "list_files", {"path": "."})):
                if tool == "move_file":
                    (ws / args["source"]).write_text("x", encoding="utf-8")
                fresh[name] = live.agent.actions.request_approval(
                    f"test:{name}", tool, args)
            live.agent.actions.request_approval("test:shape", "move_file",
                                                {"source": "s.txt",
                                                 "destination": "t.txt"})
            out = contract_check.run(live.base, data, cookie=live.cookie,
                                     id_map=fresh, verbose=False)
            self.assertEqual(out["checked"], 7)
            self.assertEqual(out["passed"], 7,
                             [r for r in out["results"] if r["diffs"]])
        finally:
            live.close()


if __name__ == "__main__":
    unittest.main()
