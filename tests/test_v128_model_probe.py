"""0.0.1 — فحص الموديل جوّه التطبيق: بيردّ؟ بينادي أداة؟ ومقفول افتراضياً.

قرار أمرو: مفيش موديل يتسمّى «الأقوى» قبل ما يشتغل. الفحص بيشتغل على جهازه
جوّه التطبيق، ومش بيتشغّل من نفسه، وما بينزّلش حاجة.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from agent import model_probe
from agent.config import Config


def make_cfg(root: Path) -> Config:
    (root / "data").mkdir(parents=True, exist_ok=True)
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.resolve_paths()
    return cfg


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.cfg = make_cfg(self.root)

    def test_plain_and_tool_call_both_pass(self):
        def call(messages, tools):
            if tools:
                return {"choices": [{"message": {"content": "",
                        "tool_calls": [{"function": {"name": "get_time",
                                                     "arguments": "{}"}}]}}]}
            return {"choices": [{"message": {"content": "القاهرة"}}]}

        result = model_probe.probe(call, "m")
        self.assertTrue(result["plain_ok"])
        self.assertTrue(result["tools_ok"])
        self.assertEqual(result["tool_name"], "get_time")
        self.assertEqual(result["verdict"], "بيردّ وبينادي أداة")

    def test_model_that_answers_but_never_calls_a_tool_is_not_a_pass(self):
        def call(messages, tools):
            return {"choices": [{"message": {"content": "الساعة ١٠"}}]}

        result = model_probe.probe(call, "m")
        self.assertTrue(result["plain_ok"])
        self.assertFalse(result["tools_ok"])
        self.assertEqual(result["verdict"], "بيردّ، وما ناداش الأداة")

    def test_a_tool_call_to_the_wrong_tool_does_not_count(self):
        def call(messages, tools):
            if tools:
                return {"choices": [{"message": {"tool_calls": [
                    {"function": {"name": "delete_everything"}}]}}]}
            return {"choices": [{"message": {"content": "القاهرة"}}]}

        self.assertFalse(model_probe.probe(call, "m")["tools_ok"])

    def test_silent_model_is_reported_not_hidden(self):
        def call(messages, tools):
            return {"choices": [{"message": {"content": ""}}]}

        result = model_probe.probe(call, "m")
        self.assertFalse(result["plain_ok"])
        self.assertEqual(result["verdict"], "مردّش")

    def test_engine_failure_is_a_verdict_not_a_crash(self):
        def call(messages, tools):
            raise TimeoutError("no answer")

        result = model_probe.probe(call, "m")
        self.assertEqual(result["verdict"], "مردّش")
        self.assertIn("TimeoutError", result["note"])

    def test_result_is_saved_and_read_back(self):
        def call(messages, tools):
            return {"choices": [{"message": {"content": "القاهرة"}}]}

        model_probe.save(self.cfg, model_probe.probe(call, "m"))
        again = model_probe.last(self.cfg)
        self.assertEqual(again["model"], "m")
        self.assertEqual(json.loads(
            (Path(self.cfg.data_dir) / "model-probe.json").read_text("utf-8"))["model"], "m")

    def test_no_probe_yet_is_none_not_an_error(self):
        self.assertIsNone(model_probe.last(self.cfg))


class GateTests(unittest.TestCase):
    def test_probe_is_off_by_default(self):
        self.assertFalse(Config().model_probe_enabled)

    def test_flag_can_be_turned_on_in_config(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        path = root / "config.toml"
        path.write_text("[agent]\nmodel_probe_enabled = true\n", encoding="utf-8")
        self.assertTrue(Config.load(path).model_probe_enabled)

    def test_models_status_has_no_probe_row_until_one_runs(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        cfg = make_cfg(root)
        from agent.models_catalog import models_status
        status = models_status(cfg)
        self.assertIsNone(status["probe"])
        self.assertFalse(status["probe_enabled"])


if __name__ == "__main__":
    unittest.main()
