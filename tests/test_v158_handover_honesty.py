"""التسليم بين الموبايل واللابتوب — ٢٣ ديسمبر.

كل اختبار هنا بيفشل على الكود القديم:
١. استثناء غير متوقع من النقل كان يخلي الصف «اتسلّم» للأبد والنداء يقع،
   وبعدها أي إعادة إرسال تتقفل كـ«مكرر» — مهمة تايهة.
٢. «النتيجة مش معروفة» (indeterminate) كان يتحوّل لـ«قديمة» بـmark_stale،
   والاستكمال بعده يبعت تاني بلا قرار المستخدم = تنفيذ مزدوج صامت.
٣. رد النقل كبايتس كان يتقري «الوكيل رفض» — سبب غلط.
٤. نطاق مش قايمة كان بيتحول لقايمة حروف.
"""
import errno
import json
import tempfile
import types
import unittest
from pathlib import Path

from agent.handover import Contract, Handover

PEER = "http://127.0.0.1:9/api/handover"


def _handover():
    tmp = Path(tempfile.mkdtemp())
    agent = types.SimpleNamespace(
        cfg=types.SimpleNamespace(data_dir=str(tmp), device_name="test"))
    return Handover(agent)


def _reply(frame_id="f1", **extra):
    return json.dumps({"accepted": True, "frame_id": frame_id,
                       "result": "تم", **extra}).encode()


class UnexpectedTransportFailureTests(unittest.TestCase):
    def test_a_crash_in_the_transport_is_recorded_not_raised(self):
        h = _handover()

        def boom(url, payload):
            raise ValueError("الأنبوب اتقطع في النص")

        out = h.send(PEER, Contract(goal="أ", frame_id="f1"), transport=boom)
        self.assertFalse(out["ok"])
        self.assertIn(out["code"], ("outcome_unknown", "peer_unreachable"))
        row = h.get(out["id"])
        self.assertNotEqual(row["status"], "handed_over",
                            "الصف ما يفضلش «اتسلّم» لما النداء وقع")
        self.assertEqual(row["code"], out["code"])

    def test_a_crashed_mission_is_reachable_for_a_decision_not_lost(self):
        """الحارس بيمنع تسليم جديد، بس لازم يدل على صف تعرف تكمّله."""
        h = _handover()

        def boom(url, payload):
            raise ValueError("وقع")

        first = h.send(PEER, Contract(goal="أ", frame_id="f1"), transport=boom)
        again = h.send(PEER, Contract(goal="أ", frame_id="f1"),
                       transport=lambda u, p: _reply("f1"))
        self.assertEqual(again.get("code"), "duplicate")
        self.assertEqual(again.get("id"), first["id"], "الحارس يدل على نفس الصف")
        self.assertNotEqual(again.get("status"), "handed_over")
        done = h.resume(first["id"], transport=lambda u, p: _reply("f1"), force=True)
        self.assertTrue(done["ok"], done)

    def test_a_bytes_reply_is_understood_not_called_a_refusal(self):
        h = _handover()
        out = h.send(PEER, Contract(goal="أ", frame_id="f1"),
                     transport=lambda u, p: _reply("f1"))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["code"], "returned")


class UnknownOutcomeStaysUnknownTests(unittest.TestCase):
    def _cut_send(self, h):
        def cut(url, payload):
            raise OSError(errno.ECONNRESET, "الاتصال اتقطع بعد الإرسال")
        return h.send(PEER, Contract(goal="ب", frame_id="f2"), transport=cut)

    def test_mark_stale_refuses_to_erase_an_unknown_outcome(self):
        h = _handover()
        sent = self._cut_send(h)
        self.assertEqual(sent["code"], "outcome_unknown")
        out = h.mark_stale(sent["id"])
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "needs_decision")
        self.assertEqual(h.get(sent["id"])["status"], "indeterminate")

    def test_resume_does_not_resend_without_an_explicit_decision(self):
        h = _handover()
        sent = self._cut_send(h)
        calls = {"n": 0}

        def ok(url, payload):
            calls["n"] += 1
            return _reply("f2")

        out = h.resume(sent["id"], transport=ok)
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "needs_decision")
        self.assertEqual(calls["n"], 0, "ما اتبعتش تاني بلا قرار")

    def test_an_explicit_decision_does_resend(self):
        h = _handover()
        sent = self._cut_send(h)
        calls = {"n": 0}

        def ok(url, payload):
            calls["n"] += 1
            return _reply("f2")

        out = h.resume(sent["id"], transport=ok, force=True)
        self.assertTrue(out["ok"], out)
        self.assertEqual(calls["n"], 1)

    def test_a_stale_mission_can_still_be_resumed(self):
        """العكس مهم: «مفيش رد» العادية تفضل قابلة للاستكمال."""
        h = _handover()
        sent = self._cut_send(h)
        h.db.execute("UPDATE handovers SET status='stale', code='no_reply' WHERE id=?",
                     (sent["id"],))
        h.db.commit()
        out = h.resume(sent["id"], transport=lambda u, p: _reply("f2"))
        self.assertTrue(out["ok"], out)


class InboundContractTests(unittest.TestCase):
    def test_a_scope_that_is_not_a_list_is_refused(self):
        h = _handover()
        code, body = h.receive({"contract_version": 1, "frame_id": "f1",
                                "goal": "س", "scope": "abc", "grade": "no_train"})
        self.assertEqual(code, 400)
        self.assertEqual(body["code"], "bad_scope")

    def test_a_normal_contract_is_still_accepted(self):
        h = _handover()
        code, body = h.receive({"contract_version": 1, "frame_id": "f1",
                                "goal": "س", "scope": ["read_file"],
                                "grade": "no_train"}, peer_name="127.0.0.1")
        self.assertEqual(code, 200)
        self.assertTrue(body["accepted"])
        self.assertEqual(body["frame_id"], "f1")


if __name__ == "__main__":
    unittest.main()
