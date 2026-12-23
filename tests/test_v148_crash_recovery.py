"""v1.0.48 — المهمة بتعيش بعد انقطاع: الأثر على القرص هو اللي يقرر.

* انقطاع قبل أي أثر ⇒ الخطوة تتعاد وتخلص (تأخير، مش فشل).
* انقطاع بعد الأثر (الملف اتكتب والصف لسه «executing») ⇒ الخطوة تقفل
  بدليلها **من غير إعادة تنفيذ**.
* أثر مش قابل للتحقق ⇒ ``uncertain``، ومش بيتنفذ تاني لوحده.

الانقطاع الحقيقي (kill -9 لعملية منفصلة) اتعمل برّه السويت بـ`/tmp/crash/driver.py`،
ونتيجته في التقرير.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import mkdtemp

from tests.test_v130_mission import FakeAgent


def make(tmp: Path):
    from agent.mission import MissionLayer, MissionPolicy
    agent = FakeAgent(tmp)
    layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
    return agent, layer


class CrashRecoveryTests(unittest.TestCase):
    def _mission(self, agent, layer, plan):
        agent.plan_text = json.dumps(plan, ensure_ascii=False)
        return layer.plan("اكتب ملف")["mission_id"]

    def test_a_killed_write_that_left_no_file_is_retried(self):
        tmp = Path(mkdtemp())
        agent, layer = make(tmp)
        try:
            plan = {"steps": [{"id": "s1", "title": "اكتب out.txt", "role": "coder",
                               "depends_on": [], "check": "out.txt موجود"}]}
            mid = self._mission(agent, layer, plan)
            key = "deadbeef01"
            args = {"path": "out.txt", "content": "محتوى"}
            agent.actions.plan(key, "write_file", args)
            agent.actions.attribute(key, mid, 0)
            agent.actions.claim(key, "write_file", args)
            layer.store.set_step(mid, 0, status="running", started_at=0.0)
            out = layer.resume(mid)
            self.assertEqual(out["status"], "done", out["steps"][0])
            self.assertTrue(agent.calls, "الخطوة ما اتعادتش بعد ما اتشال الصف الميت")
        finally:
            layer.close()
            agent.close()

    def test_a_killed_write_that_left_the_file_is_not_repeated(self):
        tmp = Path(mkdtemp())
        agent, layer = make(tmp)
        try:
            plan = {"steps": [{"id": "s1", "title": "اكتب out.txt", "role": "coder",
                               "depends_on": [], "check": "out.txt موجود"}]}
            mid = self._mission(agent, layer, plan)
            (tmp / "out.txt").write_text("محتوى", encoding="utf-8")
            key = "deadbeef02"
            args = {"path": "out.txt", "content": "محتوى"}
            agent.actions.plan(key, "write_file", args)
            agent.actions.attribute(key, mid, 0)
            agent.actions.claim(key, "write_file", args)
            layer.store.set_step(mid, 0, status="running", started_at=0.0)
            out = layer.resume(mid)
            self.assertEqual(out["status"], "done", out["steps"][0])
            self.assertEqual(agent.calls, [],
                             "الملف موجود والأثر مطابق — الخطوة اتعادت بلا داعي")
            row = out["steps"][0]
            self.assertEqual(row["verdict"], "pass")
            self.assertTrue(json.loads(row["evidence"]), "مفيش دليل للخطوة المستعادة")
        finally:
            layer.close()
            agent.close()

    def test_a_stale_row_that_cannot_be_verified_stays_uncertain(self):
        tmp = Path(mkdtemp())
        agent, layer = make(tmp)
        try:
            plan = {"steps": [{"id": "s1", "title": "ابعت", "role": "comms",
                               "depends_on": [], "check": "الرسالة اتبعتت"}]}
            mid = self._mission(agent, layer, plan)
            key = "deadbeef03"
            args = {"to": "a@b.c"}
            agent.actions.plan(key, "send_email", args)
            agent.actions.attribute(key, mid, 0)
            agent.actions.claim(key, "send_email", args)
            layer.store.set_step(mid, 0, status="running", started_at=0.0)
            out = layer.resume(mid)
            # الفعل الغامض نفسه ما اتعادش: صف واحد بس لـsend_email، ولسه uncertain
            sends = [r for r in agent.actions.trace(limit=50)
                     if r.get("tool") == "send_email"]
            self.assertEqual(len(sends), 1, f"الفعل الغامض اتعاد: {len(sends)}")
            self.assertEqual(sends[0]["status"], "uncertain", sends[0]["status"])
            self.assertIn(out["status"], ("needs_attention", "done"), out["status"])
        finally:
            layer.close()
            agent.close()


if __name__ == "__main__":
    unittest.main()
