"""v1.0.46 — التقرير والموافقة بيوصلوا للواجهة، مش قاعدين في الـJSON بس.

اللي بيتأكد هنا:
* ``effect_summary`` بتقول الأثر بجملة واحدة لكل أداة معروفة، وبجملة عامة
  لأي أداة تانية (مفيش حالة بترجع فاضي).
* السيرفر بيضيف ``effect`` لطلبات الموافقة، والواجهة بترسمه.
* كارت المهمة بيرسم لكل خطوة: المعيار، الحكم، الدليل، والسبب — وبيطلع
  تحذير ظاهر لأي خطوة «تمت» بلا حكم مراجع (دي أخطر حالة لأنها بتبان ناجحة).
* سبب رفع مستوى الاستقلال بيظهر في الكارت.

التستات دي بتتحقق من الربط (source-level) — الشكل النهائي بالبكسل بيتشاف
بفتح الواجهة، مش من هنا.
"""
from __future__ import annotations

import unittest
from pathlib import Path

from agent.approvals import (approve_guard, confirm_matches,
                             confirm_requirement, effect_summary)

SERVER = Path(__file__).resolve().parents[1] / "agent" / "server.py"


class EffectSummaryTests(unittest.TestCase):
    def test_a_write_says_which_file_and_that_old_content_goes(self):
        text = effect_summary("write_file", {"path": "index.md", "content": "x"})
        self.assertTrue(text.startswith("لو وافقت:"), text)
        self.assertIn("index.md", text)
        self.assertIn("هيتستبدل", text)

    def test_a_move_says_from_where_to_where(self):
        text = effect_summary("move_file", {"source": "a.txt",
                                            "destination": "sorted/a.txt"})
        self.assertIn("a.txt", text)
        self.assertIn("sorted/a.txt", text)
        self.assertIn("مش هيفضل في مكانه", text)

    def test_an_email_names_the_recipient(self):
        text = effect_summary("send_email", {"to": "amr@example.com"})
        self.assertIn("amr@example.com", text)
        self.assertIn("هيتبعت فعلاً", text)

    def test_an_unknown_tool_still_gets_a_clear_sentence(self):
        text = effect_summary("weird_tool", {})
        self.assertIn("لو وافقت", text)
        self.assertIn("weird_tool", text)
        self.assertIn("مش هينفع ترجع فيها", text)


class ConfirmStrengthTests(unittest.TestCase):
    """قوة التأكيد من مستوى الخطر، والسيرفر هو اللي بيفرضها."""

    def test_risk_decides_the_strength(self):
        self.assertEqual(confirm_requirement("list_files", {})["confirm"], "none")
        self.assertEqual(confirm_requirement("write_file", {"path": "x.md"})["confirm"],
                         "tap")
        high = confirm_requirement("move_file", {"source": "a.txt",
                                                 "destination": "sorted/a.txt"})
        self.assertEqual(high["confirm"], "typed")
        # السطر عربي خالص وقصير وثابت: مفيش أداة ولا مسار ولا حروف لاتينية
        self.assertEqual(high["confirm_text"], "أوافق على التنفيذ")
        self.assertFalse([c for c in high["confirm_text"]
                          if c.isascii() and c.isalpha()],
                         "السطر فيه حروف لاتينية — هيكلّف المستخدم يبدّل لوحة المفاتيح")
        self.assertLessEqual(len(high["confirm_text"]), 24)
        same = confirm_requirement("send_email", {"to": "amr@example.com"})
        self.assertEqual(same["confirm"], "typed")
        self.assertEqual(same["confirm_text"], high["confirm_text"],
                         "السطر لازم يكون واحد لكل الأفعال العالية")

    def test_a_high_risk_approval_is_refused_without_the_typed_line(self):
        row = {"tool": "move_file",
               "args": '{"source": "a.txt", "destination": "sorted/a.txt"}'}
        refused = approve_guard(row, None)
        self.assertIsNotNone(refused)
        self.assertEqual(refused["status"], 400)
        self.assertEqual(refused["confirm"], "typed")
        self.assertEqual(approve_guard(row, "أوافق على move_file")["error"],
                         refused["error"])
        # النص الصح بيمشي، والمسافات الزيادة مش بتفرق
        good = refused["confirm_text"]
        self.assertIsNone(approve_guard(row, good))
        self.assertIsNone(approve_guard(row, "  " + good.replace(" ", "  ") + " "))

    def test_a_tap_is_enough_for_medium_risk(self):
        row = {"tool": "write_file", "args": '{"path": "x.md"}'}
        self.assertIsNone(approve_guard(row, None))

    def test_a_missing_approval_is_a_404(self):
        self.assertEqual(approve_guard(None, "أي حاجة")["status"], 404)

    def test_the_match_is_exact_on_letters(self):
        need = confirm_requirement("move_file", {"destination": "a.txt"})
        self.assertTrue(confirm_matches(need, need["confirm_text"]))
        self.assertFalse(confirm_matches(need, need["confirm_text"] + "!"))
        self.assertFalse(confirm_matches(need, "أوافق"))


class UiWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.src = SERVER.read_text(encoding="utf-8")

    def test_the_approvals_endpoint_carries_the_effect_sentence(self):
        self.assertIn("from .approvals import confirm_requirement, effect_summary",
                      self.src)
        self.assertIn('item["effect"] = effect_summary(', self.src)

    def test_the_approval_card_shows_the_effect(self):
        self.assertIn("item.effect", self.src)
        self.assertIn(".approval .effect{", self.src)

    def test_the_mission_card_shows_check_verdict_evidence_and_reason(self):
        for needle in ("rep.check", "rep.verdict", "rep.evidence", "rep.reason"):
            self.assertIn(needle, self.src, needle)
        self.assertIn("المراجع: مقبول", self.src)
        self.assertIn("المراجع: مرفوض", self.src)

    def test_a_done_step_without_a_verdict_is_flagged_loudly(self):
        self.assertIn("اتنفذت بلا حكم مراجع", self.src)
        self.assertIn("warnbar", self.src)
        self.assertIn(".mission .vd.warn{", self.src)

    def test_arabic_text_uses_hindi_numerals(self):
        self.assertIn('const HIND=["٠","١","٢","٣","٤","٥","٦","٧","٨","٩"]', self.src)
        self.assertIn("function hind(", self.src)
        # رقم الموافقة وعدّاد التحذير ونص المهمة بيمرّوا على hind
        self.assertIn("hind(item.id)", self.src)
        self.assertIn("hind(noVerdict.length)", self.src)
        self.assertIn("textContent=hind(", self.src)
        # و hind معرّفة قبل أول استخدام في كارت الموافقة
        self.assertLess(self.src.index("function hind("),
                        self.src.index("function approvalCard("))

    def test_the_web_card_obeys_the_servers_confirm_strength(self):
        self.assertIn('item.confirm||"none"', self.src)
        self.assertIn('norm(ginput.value)!==norm(item.confirm_text)', self.src)
        self.assertIn("okBtn.disabled=true", self.src)
        self.assertIn('confirm_text:ginput?ginput.value:""', self.src)

    def test_the_server_enforces_the_typed_line(self):
        self.assertIn("from .approvals import approve_guard", self.src)
        self.assertIn("approve_guard(agent.actions.get_approval(approval_id),", self.src)

    def test_the_buttons_are_named_by_their_action(self):
        self.assertIn("اعتمد الخطة ونفّذ", self.src)
        self.assertIn("كمّل من آخر خطوة", self.src)
        self.assertIn("إلغاء المهمة", self.src)

    def test_the_level_reason_is_rendered(self):
        self.assertIn("data.level_note", self.src)
        self.assertIn(".mission .lvl{", self.src)


class StepDetailTests(unittest.TestCase):
    """تفاصيل الخطوة: دليل كامل من السجل، مش سطر مقصوص."""

    def _agent(self, root):
        from tests.test_v130_mission import FakeAgent
        long_result = "نتيجة طويلة " * 80           # أطول من ٣٠٠ حرف بكتير

        def chat(text, allowed_tools=None):
            run_id, step_idx = agent._scope
            agent.actions.record_event("list_files", {"path": "."}, "succeeded",
                                       long_result, evidence="preuve",
                                       run_id=run_id, step_idx=step_idx)
            return {"reply": "تم", "trace": []}

        agent = FakeAgent(root, chat=chat)
        return agent

    def test_the_full_evidence_comes_back_untruncated(self):
        import json as _json
        from tempfile import mkdtemp
        from agent.mission import MissionLayer, MissionPolicy
        agent = self._agent(Path(mkdtemp()))
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        try:
            out = layer.start("رتّب ملفات المشروع")
            mid = out["mission_id"]
            detail = layer.step_detail(mid, "s1")
            self.assertEqual(detail["status"], "ok", detail)
            self.assertTrue(detail["evidence"], "مفيش دليل")
            row = detail["evidence"][0]
            self.assertEqual(row["tool"], "list_files")
            self.assertGreater(len(row["result"]), 300,
                               "النتيجة اتقصّت — لازم تيجي كاملة")
            self.assertEqual(row["args"], {"path": "."})
            self.assertNotIn("mission_review",
                             {r["tool"] for r in detail["evidence"]})
            self.assertIn("check", detail)
            self.assertEqual(layer.step_detail(mid, "nope")["status"], "not_found")
        finally:
            layer.close()
            agent.close()


if __name__ == "__main__":
    unittest.main()
