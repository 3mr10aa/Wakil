"""0.0.1 — C3: الإلغاء أثناء التنفيذ، والاستئناف قبل القرار، ونتيجة الفعل.

التلاتة دول كانوا ناقصين في تغطية C3:
* الاستئناف قبل ما عمرو يقرر يفضل معلّق **وبلا نداء موديل** (مش بس حالته paused).
* بعد الموافقة، نتيجة الفعل نفسه هي اللي بتدخل الخطوة.
* الإلغاء وسط تنفيذ خطوة بيوقف المهمة قبل الخطوة اللي بعدها.
"""
from __future__ import annotations

import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.mission import MissionLayer, MissionPolicy
from agent.providers import Router


class C3Tests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        (self.root / "data").mkdir(parents=True, exist_ok=True)
        (self.root / "ws").mkdir(parents=True, exist_ok=True)
        cfg = Config(data_dir=self.root / "data", workspace_dirs=[self.root / "ws"])
        cfg.config_path = str(self.root / "config.toml")
        cfg.skills_dir = str(self.root / "skills")
        (self.root / "skills").mkdir(parents=True, exist_ok=True)
        cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
        cfg.resolve_paths()
        self.agent = Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))
        self.addCleanup(self.agent.close)
        self.calls = []

    def layer(self) -> MissionLayer:
        layer = MissionLayer(self.agent, MissionPolicy(max_steps=2, max_parallel=1))
        self.addCleanup(layer.store.close)
        return layer

    def _approval_step(self, holder):
        def chat(text, allowed_tools=None, **kw):
            self.calls.append(text)
            run_id, step_idx = self.agent._scope
            if step_idx != 0:
                return {"reply": "تم", "trace": []}
            key = f"idem-{step_idx}"
            holder["key"] = key
            holder["approval"] = self.agent.actions.request_approval(
                key, "send_email", {"to": "amr@example.com"})
            return {"reply": "محتاج موافقة", "trace": [],
                    "pending_approval": holder["approval"]}
        self.agent.chat = chat

    def test_resume_before_the_decision_stays_paused_with_no_model_call(self):
        holder = {}
        self._approval_step(holder)
        layer = self.layer()
        started = layer.start("ابعت الإيميل")
        self.assertEqual(started["status"], "paused_for_approval")
        self.assertGreater(len(self.calls), 0, "التست مش بيقيس حاجة: الموديل ما اتناداش أصلاً")
        before = len(self.calls)
        again = layer.resume(started["mission_id"])
        self.assertEqual(again["status"], "paused_for_approval")
        self.assertEqual(len(self.calls), before,
                         "الاستئناف قبل القرار نادى الموديل — المفروض ولا نداء")

    def test_an_approved_action_result_lands_in_its_step(self):
        holder = {}
        self._approval_step(holder)
        layer = self.layer()
        started = layer.start("ابعت الإيميل")
        mid = started["mission_id"]
        self.agent.actions.decide(holder["approval"], True)
        self.agent.actions.record(holder["key"], "send_email",
                                  {"to": "amr@example.com"}, "succeeded",
                                  "اتبعت لعمرو")
        out = layer.resume(mid)
        step = next(s for s in out["steps"] if s["sid"] == "s1")
        self.assertEqual(step["status"], "done", out)
        self.assertIn("اتبعت لعمرو", str(step.get("result") or ""))

    def test_cancel_during_execution_stops_before_the_next_step(self):
        def chat(text, allowed_tools=None, **kw):
            run_id, step_idx = self.agent._scope
            self.calls.append(step_idx)
            time.sleep(0.4)
            return {"reply": "خلصت", "trace": []}
        self.agent.chat = chat
        import json as _json
        self.agent.model_call = lambda messages, task="chat": _json.dumps(
            {"steps": [{"id": "s1", "title": "الأولى", "role": "researcher", "depends_on": [],
                        "check": "دليل الخطوة الأولى"},
                       {"id": "s2", "title": "التانية", "role": "researcher",
                        "depends_on": ["s1"], "check": "دليل الخطوة التانية"}]}, ensure_ascii=False)
        layer = self.layer()
        # plan() بيبني المهمة بلا تنفيذ، فالإلغاء بيجي فعلًا وسط التنفيذ
        mid = layer.plan("خطوتين ورا بعض")["mission_id"]
        self.assertGreaterEqual(len(layer.store.steps(mid)), 2, "الخطة ما فيهاش خطوتين")
        runner = threading.Thread(target=layer.run, args=(mid,), daemon=True)
        runner.start()
        time.sleep(0.15)
        layer.cancel(mid)
        runner.join(timeout=10)
        state = layer.store.get(mid)
        self.assertIn(state["status"], ("cancelled", "cancelling", "needs_attention"),
                      state["status"])
        statuses = {s["sid"]: s["status"] for s in state["steps"]}
        self.assertNotEqual(statuses.get("s2"), "done", f"خطوة بعد الإلغاء اتنفذت: {statuses}")


if __name__ == "__main__":
    unittest.main()
