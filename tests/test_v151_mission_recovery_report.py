"""v1.0.51 — التقرير بيقول بأنهي خطوة مش هتتعاد لو حصل انقطاع.

القاعدة الذهبية (من القتل الحقيقي ٢٣ ديسمبر):
* أثر قابل للتحقق + موجود => تمت بدليل وحكم.
* أثر قابل للتحقق + مش موجود => تأخير مش فشل، الخطوة تتعاد.
* أثر مش قابل للتحقق (بريد، دفع، نداء خارجي) => وقفة، ومش بتتعاد أبدًا.

عشان كده التقرير لازم يوضّح لكل خطوة: ``retry_safe``، ويجمّع في
``recovery.no_retry_steps`` الخطوات اللي لو انقطعت في نصّها هتوقف.
"""
from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from tempfile import mkdtemp

from agent.actions import VERIFIABLE_TOOLS


def make_agent(root: Path):
    from agent.config import Config, ProviderCfg
    from agent.loop import Agent
    from agent.providers import Router

    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "mock-model")]
    return Agent(cfg, router=Router(cfg, transport=lambda *a, **k: "تم"))


class RecoveryReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(mkdtemp())
        self.agent = make_agent(self.root)
        from agent.mission import MissionLayer, MissionPolicy
        self.layer = MissionLayer(self.agent, policy=MissionPolicy(max_parallel=1))
        self.mid = self.layer.store.create(
            "مهمة تجريبية",
            [{"id": "s1", "title": "قايمة", "role": "researcher", "depends_on": [],
              "check": "قايمة موجودة"},
             {"id": "s2", "title": "تنفيذ", "role": "coder", "depends_on": ["s1"],
              "check": "الأثر موجود"}],
            {"max_parallel": 1})

    def tearDown(self) -> None:
        self.layer.close()
        self.agent.close()

    def _step(self, idx, sid, evidence, status="done"):
        self.layer.store.set_step(
            self.mid, idx, status=status, verdict="pass", finished_at=time.time(),
            evidence=json.dumps(evidence, ensure_ascii=False))

    def test_a_mission_of_verifiable_tools_says_interruption_is_only_delay(self):
        self._step(0, "s1", [{"tool": "list_files", "status": "succeeded",
                              "result": "٢٠ ملف"}])
        self._step(1, "s2", [{"tool": "write_file", "status": "succeeded",
                              "result": "index.md"}])
        report = self.layer._report(self.mid)
        self.assertEqual([r["retry_safe"] for r in report["steps"]], [True, True])
        self.assertEqual(report["recovery"]["no_retry_steps"], [])
        self.assertIn("مش فشل", report["recovery"]["note"])

    def test_a_step_with_an_unverifiable_tool_is_named_as_not_retried(self):
        self._step(0, "s1", [{"tool": "write_file", "status": "succeeded",
                              "result": "index.md"}])
        self._step(1, "s2", [{"tool": "send_email", "status": "succeeded",
                              "result": "اتبعِت"}])
        report = self.layer._report(self.mid)
        by_sid = {r["sid"]: r for r in report["steps"]}
        self.assertTrue(by_sid["s1"]["retry_safe"])
        self.assertFalse(by_sid["s2"]["retry_safe"])
        self.assertEqual(report["recovery"]["no_retry_steps"], ["s2"])
        self.assertIn("ما بتتعادش", report["recovery"]["note"])

    def test_the_allow_list_is_closed_so_a_new_tool_is_unverifiable_by_default(self):
        # أي أداة مش مذكورة بالاسم في القائمة = مش قابلة للتحقق.
        self.assertNotIn("send_email", VERIFIABLE_TOOLS)
        self.assertNotIn("pay", VERIFIABLE_TOOLS)
        self.assertNotIn("brand_new_tool", VERIFIABLE_TOOLS)
        state, reason = self.agent.actions.reconcile_after_crash(
            "key-x", "brand_new_tool", {"path": "x.md"})
        # الحالة اللي بتتسجل في قاعدة البيانات «uncertain»: وقفة، مش إعادة.
        self.assertEqual(state, "unknown", reason)
        self.assertIn("مفيش طريقة نتحقق", reason)

    def test_a_verifiable_effect_that_is_missing_is_retried_not_failed(self):
        # أثر قابل للتحقق + مش موجود => تأخير: المحاولة تتشال والخطوة تتعاد.
        target = self.root / "ws" / "gone.md"
        state, reason = self.agent.actions.reconcile_after_crash(
            "key-y", "write_file", {"path": str(target), "content": "x"})
        self.assertEqual(state, "dropped", reason)
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
