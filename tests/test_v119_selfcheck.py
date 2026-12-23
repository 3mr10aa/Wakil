"""The app proves the four hard states itself, on the machine it runs on.

What goes wrong without these:
- A state that cannot be performed is reported as a pass, which is worse than
  no report: it makes a broken app look proved.
- The report does not say which engine and provider each line used, so the
  next person cannot tell what was actually exercised.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from agent.config import Config, ProviderCfg
from agent.selfcheck import FAIL, PASS, SKIP, SelfCheck


def agent_stub(tmp: str, *, engine_running=True, reply="أهلاً", provider="ollama"):
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("ollama", "http://x/v1", "m", kind="ollama"),
                     ProviderCfg("hosted", "http://y/v1", "m2",
                                 api_key_env="HOSTED_KEY")]
    return SimpleNamespace(
        cfg=cfg,
        chat=lambda text, **kw: {"reply": reply, "provider": provider},
        planner=SimpleNamespace(list_runs=lambda: [{"id": "run1"}],
                                resume_goal=lambda rid: {"reply": "resumed"}),
    )


class Checks(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def build(self, **kw):
        engine_running = kw.pop("engine_running", True)
        agent = agent_stub(str(self.root), engine_running=engine_running, **kw)
        stopped = {"n": 0}
        started = {"n": 0}
        check = SelfCheck(
            agent,
            net=lambda: False,
            engine=lambda: {"running": engine_running, "version": "1.2.3"},
            ask=lambda prompt: agent.chat(prompt),
            stop_engine=lambda: stopped.__setitem__("n", stopped["n"] + 1),
            start_engine=lambda: started.__setitem__("n", started["n"] + 1),
            resume=lambda: {"ok": True, "detail": "من الخطوة ٢"},
        )
        return check, stopped, started

    def test_a_missing_engine_is_could_not_run_not_a_pass(self):
        check, _, _ = self.build(engine_running=False)
        result = check.check_offline_local()
        self.assertEqual(result.status, SKIP)
        self.assertIn("مش شغال", result.detail)

    def test_local_model_answering_is_a_pass_with_its_name(self):
        check, _, _ = self.build()
        result = check.check_offline_local()
        self.assertEqual(result.status, PASS)
        self.assertIn("ollama", result.provider)
        self.assertTrue(result.detail)

    def test_engine_down_moves_to_a_hosted_provider(self):
        check, stopped, started = self.build(provider="hosted")
        result = check.check_engine_down()
        self.assertEqual(result.status, PASS)
        self.assertEqual(stopped["n"], 1)
        self.assertEqual(started["n"], 1, "المحرك ما رجعش يشتغل بعد الفحص")
        self.assertIn("hosted", result.provider)

    def test_engine_down_without_a_move_is_a_failure(self):
        check, _, _ = self.build(provider="ollama")
        result = check.check_engine_down()
        self.assertEqual(result.status, FAIL)
        self.assertIn("من غير تحويل", result.detail)

    def test_no_key_no_net_passes_only_when_it_names_what_is_missing(self):
        check, _, _ = self.build(reply="مفيش مفتاح ولا نت، بس عملت اللي أقدر عليه")
        self.assertEqual(check.check_no_key_no_net().status, PASS)
        check2, _, _ = self.build(reply="حاضر")
        self.assertEqual(check2.check_no_key_no_net().status, FAIL)

    def test_the_report_is_one_readable_file_naming_engine_and_provider(self):
        check, _, _ = self.build(provider="hosted")
        report = check.run()
        # ست حالات من 2026-12-22: سرعة المحرك المدمج (أول توكن، توكن/ثانية،
        # ذروة الرام) ونداء الأداة (بوابة على الموديل المختار) جنب الأربعة.
        self.assertEqual(report["failed"] + report["passed"] + report["could_not_run"], 6)
        text = (self.root / "data" / "selfcheck.txt").read_text(encoding="utf-8")
        self.assertIn("COULD-NOT-RUN", text)
        self.assertIn("engine=", text)
        self.assertIn("provider=", text)
        self.assertIn("ابعت الملف", text)


if __name__ == "__main__":
    unittest.main()
