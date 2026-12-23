"""إلغاء المهمة — ٢٣ ديسمبر.

العيب: `cancel` على مهمة «خلصت» أو «فشلت» كان بيحوّل حالتها لـ«اتلغت».
التقرير بعدها يقول إن الشغل اتلغى، وهو اتنفذ فعلًا (أو فشل بسبب معروف).
"""
import sys
import unittest
from pathlib import Path
from tempfile import mkdtemp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v142_mission_roles import make_agent  # noqa: E402
from agent.mission import MissionLayer, MissionPolicy  # noqa: E402


class MissionCancelTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(mkdtemp())
        (self.root / "ws").mkdir(parents=True, exist_ok=True)
        self.agent = make_agent(
            self.root, lambda p, m, s: {"content": "تم", "usage": {}, "tool_calls": []})
        self.layer = MissionLayer(self.agent, policy=MissionPolicy(max_parallel=1))
        self.mid = self.layer.start("مهمة قصيرة")["mission_id"]

    def tearDown(self):
        self.layer.close()
        self.agent.close()

    def _status(self):
        return self.layer.store.get(self.mid)["status"]

    def test_cancelling_a_done_mission_does_not_rewrite_it(self):
        self.layer.store.set_mission(self.mid, status="done", stop_reason="خلصت بسلام")
        out = self.layer.cancel(self.mid)
        self.assertEqual(self._status(), "done", "مهمة خلصت مايتبقاش «اتلغت»")
        self.assertFalse(out.get("cancelled"))
        self.assertIn("خلصت", out["reply"])
        self.assertEqual(self.layer.store.get(self.mid)["stop_reason"], "خلصت بسلام")

    def test_cancelling_a_failed_mission_keeps_the_failure(self):
        self.layer.store.set_mission(self.mid, status="failed", stop_reason="الموديل وقع")
        out = self.layer.cancel(self.mid)
        self.assertEqual(self._status(), "failed")
        self.assertIn("فشلت", out["reply"])
        self.assertIn("الموديل وقع", self.layer.store.get(self.mid)["stop_reason"])

    def test_a_mission_waiting_for_verification_is_not_cancelled_silently(self):
        self.layer.store.set_mission(self.mid, status="verification_required")
        out = self.layer.cancel(self.mid)
        self.assertEqual(self._status(), "verification_required")
        self.assertIn("تحقّق", out["reply"])

    def test_a_running_mission_is_still_cancelled(self):
        self.layer.store.set_mission(self.mid, status="running")
        out = self.layer.cancel(self.mid)
        self.assertEqual(self._status(), "cancelled")
        self.assertTrue(out.get("reply"))

    def test_an_unknown_mission_is_still_not_found(self):
        out = self.layer.cancel("mi_missing")
        self.assertEqual(out["status"], "not_found")


if __name__ == "__main__":
    unittest.main()
