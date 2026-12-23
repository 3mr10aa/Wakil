"""0.0.1 — المهمة بتتعلم من اللي جربته: مهام شبيهة بتظهر في التخطيط.

اللي التستات دي بتحرسه:
* `MissionStore.similar` بيلاقي مهمة سابقة قريبة من الهدف بكلمات مشتركة،
  وبيرجع فاضي للهدف اللي ملهوش علاقة (مش بيخمّن).
* الاقتراح بيوصل لبرومبت التخطيط كسطر للعبرة، ومع غياب تاريخ ما بيظهرش.
* غياب التاريخ أو خطأ في القراءة ما بيكسرش التخطيط.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router


def make_agent(root: Path) -> Agent:
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "ws").mkdir(parents=True, exist_ok=True)
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.config_path = str(root / "config.toml")
    cfg.skills_dir = str(root / "skills")
    (root / "skills").mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    cfg.resolve_paths()
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


class SimilarTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.agent = make_agent(self.root)
        self.addCleanup(self.agent.close)
        from agent.mission import MissionLayer
        self.layer = MissionLayer(self.agent)
        self.addCleanup(self.layer.store.close)

    def test_a_previous_similar_mission_is_found(self):
        self.layer.store.create(
            "رتّب خطة أسبوع للشغل وابحث عن بديل للـVPN",
            [{"id": "s1", "title": "بحث", "role": "researcher", "depends_on": []}],
            {"x": 1})
        found = self.layer.store.similar("رتّب خطة أسبوع للسفر")
        self.assertEqual(len(found), 1)
        self.assertGreaterEqual(found[0]["overlap"], 2)
        self.assertEqual(found[0]["steps"], 1)

    def test_an_unrelated_goal_returns_nothing(self):
        self.layer.store.create("رتّب خطة أسبوع للشغل",
                                [{"id": "s1", "title": "t", "role": "researcher",
                                  "depends_on": []}], {})
        self.assertEqual(self.layer.store.similar("اشتري طماطم وخيار"), [])

    def test_the_hint_reaches_the_planning_prompt(self):
        self.layer.store.create("رتّب خطة أسبوع للشغل وابحث عن بديل للـVPN",
                                [{"id": "s1", "title": "t", "role": "researcher",
                                  "depends_on": []}], {})
        seen = {}

        def capture(messages, task="chat"):
            seen["text"] = "\n".join(m["content"] for m in messages)
            return json.dumps({"steps": [{"id": "s1", "title": "خطوة",
                                          "role": "researcher", "depends_on": [],
                                          "check": "فيه دليل إجراء للخطوة"}]},
                              ensure_ascii=False)

        self.agent.model_call = capture
        plan, basis = self.layer._make_plan("رتّب خطة أسبوع للسفر")
        self.assertEqual(basis, "model")
        self.assertIn("مهام سابقة قريبة", seen["text"])
        self.assertIn("خطة أسبوع للشغل", seen["text"])

    def test_no_history_means_no_hint_and_plan_still_works(self):
        seen = {}

        def capture(messages, task="chat"):
            seen["text"] = "\n".join(m["content"] for m in messages)
            return json.dumps({"steps": [{"id": "s1", "title": "خطوة",
                                          "role": "researcher", "depends_on": [],
                                          "check": "فيه دليل إجراء للخطوة"}]},
                              ensure_ascii=False)

        self.agent.model_call = capture
        plan, basis = self.layer._make_plan("موضوع جديد تمامًا عن الحدائق")
        self.assertEqual(basis, "model")
        self.assertNotIn("مهام سابقة قريبة", seen["text"])


class PlanRetryTests(unittest.TestCase):
    """خطة مرفوضة ⇒ محاولة تانية بسبب الرفض مكتوب للموديل، مش خطوة واحدة على طول."""

    def test_a_rejected_plan_gets_one_more_try_with_the_reason(self):
        import json as _json
        import tempfile
        from pathlib import Path as _Path
        root = _Path(tempfile.mkdtemp())
        agent = make_agent(root)
        self.addCleanup(agent.close)
        from agent.mission import MissionLayer
        layer = MissionLayer(agent)
        self.addCleanup(layer.store.close)
        seen = []

        def capture(messages, task="chat"):
            text = "\n".join(m.get("content", "") for m in messages)
            seen.append(text)
            if len(seen) == 1:
                return _json.dumps({"steps": [{"id": "s1", "title": "خطوة",
                                               "role": "researcher",
                                               "depends_on": []}]},
                                   ensure_ascii=False)
            return _json.dumps({"steps": [{"id": "s1", "title": "خطوة",
                                           "role": "researcher", "depends_on": [],
                                           "check": "فيه دليل إجراء للخطوة"}]},
                               ensure_ascii=False)

        agent.model_call = capture
        plan, basis = layer._make_plan("رتّب خطة أسبوع")
        self.assertEqual(basis, "model_retry", basis)
        self.assertEqual(len(seen), 2, "الموديل ما اتعرضش عليه سبب الرفض")
        self.assertIn("اترفضت", seen[1])
        self.assertIn("check", seen[1])
        self.assertEqual(plan[0]["check"], "فيه دليل إجراء للخطوة")


class GapFillTests(unittest.TestCase):
    """جولة سد فجوة واحدة: بتتضاف مرة، وما بتتحولش لحلقة."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.agent = make_agent(self.root)
        self.addCleanup(self.agent.close)
        from agent.mission import MissionLayer
        self.layer = MissionLayer(self.agent)
        self.addCleanup(self.layer.store.close)

    def test_exactly_one_gap_step_per_mission(self):
        from agent.mission import GAP_SID
        started = self.layer.start("رتّب خطة أسبوع")
        mid = started["mission_id"]
        first = self.layer.run(mid)
        steps = self.layer.store.steps(mid)
        gaps = [s for s in steps if s["sid"] == GAP_SID]
        self.assertEqual(len(gaps), 1, f"خطوات سد الفجوة: {[s['sid'] for s in steps]}")
        self.assertIn(first["status"], ("verification_required", "done",
                                        "needs_attention", "paused_for_approval"))
        # تشغيل تاني ما بيضيفش جولة تانية
        self.layer.run(mid)
        gaps = [s for s in self.layer.store.steps(mid) if s["sid"] == GAP_SID]
        self.assertEqual(len(gaps), 1)

    def test_a_mission_that_starts_with_a_gap_step_gets_no_second_one(self):
        from agent.mission import GAP_SID
        mid = self.layer.store.create(
            "هدف", [{"id": "s1", "title": "خطوة", "role": "researcher", "depends_on": []}], {})
        self.layer.store.add_step(mid, GAP_SID, "سد الفجوة: تجربة", "researcher", [])
        state = self.layer.store.get(mid)
        self.assertIsNone(self.layer._gap_fill(mid, state, "سبب"))


if __name__ == "__main__":
    unittest.main()
