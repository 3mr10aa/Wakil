"""v1.0.54 — خطة الموديل لما تيجي JSON مكسور: بنصلّحها، وبنقول السبب الحقيقي.

اتكشف في تشغيل حقيقي ٢٣ ديسمبر على مزوّد مجاني (Pollinations): الموديل رجّع
خطة سبع خطوات فيها معيار لكل خطوة، بس JSON مكسور — مفتاح `title` من غير
قيمة. الكود كان بيقول للموديل «الخطة لازم تحتوي على مهمة واحدة على الأقل»
وهو سبب غلط، فما كانش يقدر يصلّح. دلوقتي بنصلّح اللي بيتصلّح، وبنقول الحرف
اللي وقف عنده.
"""
from __future__ import annotations

import unittest

from agent.mission import _repair_missing_values, repair_json_object, validate_plan

PROFILES = ("researcher", "coder", "organizer", "comms")

#: نفس شكل الخطأ اللي الموديل عمله في التشغيل الحقيقي: `"title","role"`.
BROKEN = (
    '{"steps":[{"id":"s1","title":"المسح","role":"researcher","depends_on":[],'
    '"check":"٣ أسماء"},{"id":"s2","title","role":"coder","depends_on":["s1"],'
    '"check":"index.md فيه ٣ أسماء"}]}'
)


class RepairTests(unittest.TestCase):
    def test_a_key_without_a_value_is_repaired_not_rejected(self):
        obj, why = repair_json_object(BROKEN)
        self.assertIsNotNone(obj, why)
        steps = obj["steps"]
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[1]["title"], "")       # القيمة الفاضية اتعرّفت
        self.assertEqual(steps[1]["role"], "coder")

    def test_the_repair_never_touches_text_inside_values(self):
        text = '{"steps":[{"id":"s1","title":"أ,b,c","role":"coder","check":"x, y"}]}'
        self.assertEqual(_repair_missing_values(text), text)
        obj, why = repair_json_object(text)
        self.assertIsNotNone(obj, why)
        self.assertEqual(obj["steps"][0]["title"], "أ,b,c")

    def test_an_element_inside_an_array_is_not_treated_as_a_key(self):
        text = '{"steps":[{"id":"s1","title":"ت","role":"coder","depends_on":["s2","s3"],"check":"x"}]}'
        self.assertEqual(_repair_missing_values(text), text)

    def test_a_fence_and_smart_quotes_are_handled(self):
        fenced = "```json\n{\"steps\": []}\n```"
        obj, _why = repair_json_object(fenced)
        self.assertEqual(obj, {"steps": []})

    def test_unrepairable_json_returns_a_real_reason_not_empty_plan(self):
        obj, why = repair_json_object("مفيش JSON هنا خالص")
        self.assertIsNone(obj)
        self.assertIn("JSON", why)

    def test_a_repaired_plan_passes_validation_only_when_titles_exist(self):
        # بعد الإصلاح فيه خطوة بلا عنوان ⇒ الرفض بيقول السبب الصح
        obj, _why = repair_json_object(BROKEN)
        with self.assertRaises(Exception) as ctx:
            validate_plan(obj["steps"], max_steps=8, profiles=PROFILES)
        self.assertIn("من غير عنوان", str(ctx.exception))
        fixed = '{"steps":[{"id":"s1","title":"المسح","role":"researcher",' \
                '"depends_on":[],"check":"٣ أسماء"}]}'
        obj2, _ = repair_json_object(fixed)
        steps = validate_plan(obj2["steps"], max_steps=8, profiles=PROFILES)
        self.assertEqual(steps[0]["role"], "researcher")


if __name__ == "__main__":
    unittest.main()
