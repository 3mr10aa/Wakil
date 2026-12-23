"""v1.0.8: بوابة الفهم — السؤال التالت ممنوع، والافتراض معلن لا صامت.

G3  نسبة الأسئلة تنزل بين الأسبوع الأول والتاني، وصفر افتراض حامل صامت،
    والسؤال المتكرر تالت مرة فشل.
"""
from __future__ import annotations

import os
import tempfile
import unittest

from agent.comprehension import MAX_ASKS, QuestionLedger, classify, label


class Classification(unittest.TestCase):
    def test_the_six_types_are_recognised(self):
        cases = {
            "أنهي ملف أفتح؟": "referent",
            "كام سطر أحذف؟": "scope",
            "بالمتر ولا بالقدم؟": "unit",
            "أبعت لمين؟": "recipient",
            "امتى بالظبط؟": "time",
            "أنفذ ولا أعرض بس؟": "authority",
        }
        for q, expected in cases.items():
            self.assertEqual(classify(q)[0], expected, q)

    def test_a_plain_question_is_not_forced_into_a_type(self):
        kind, _key = classify("إيه أحوال السوق النهارده")
        self.assertEqual(kind, "other")

    def test_every_type_has_an_arabic_label(self):
        for kind in ("referent", "scope", "unit", "recipient", "time", "authority"):
            self.assertTrue(label(kind))


class TheThirdAskIsForbidden(unittest.TestCase):
    def test_first_two_asks_are_allowed_and_the_third_is_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            led = QuestionLedger(os.path.join(tmp, "q.db"))
            kind, key = classify("أنهي ملف أفتح؟")
            self.assertEqual(led.should_ask(kind, key), (True, ""))
            led.record_ask(kind, key)
            self.assertEqual(led.should_ask(kind, key), (True, ""))
            led.record_ask(kind, key)
            self.assertEqual(led.should_ask(kind, key), (False, "third"))
            led.close()
        self.assertEqual(MAX_ASKS, 2)

    def test_an_answered_question_is_never_asked_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            led = QuestionLedger(os.path.join(tmp, "q.db"))
            kind, key = classify("أبعت لمين؟")
            led.record_ask(kind, key)
            led.record_answer(kind, key, "ابعت لسامي")
            self.assertEqual(led.should_ask(kind, key), (False, "answered"))
            self.assertEqual(led.answer_for(kind, key), "ابعت لسامي")
            led.close()

    def test_a_refused_question_leaves_a_written_assumption(self):
        """صفر افتراض صامت: الرفض بيكتب صفًا، مش نية في الكود."""
        with tempfile.TemporaryDirectory() as tmp:
            led = QuestionLedger(os.path.join(tmp, "q.db"))
            kind, key = classify("أنهي ملف أفتح؟")
            led.record_ask(kind, key)
            led.record_ask(kind, key)
            allowed, why = led.should_ask(kind, key)
            self.assertFalse(allowed)
            led.note_assumption("افترضت آخر ملف استخدمته", kind, why)
            rows = led.assumptions()
            led.close()
        self.assertEqual(len(rows), 1)
        self.assertIn("آخر ملف", rows[0]["text"])
        self.assertEqual(rows[0]["reason"], "third")


class TheRateFalls(unittest.TestCase):
    def test_asks_halve_between_the_first_week_and_the_second(self):
        """محاكاة ٤٠ طلبًا: ٥ أنواع غموض متكررة، والجواب بيتحفظ.

        الأسبوع الأول: كل نوع بيتسأل مرة، وجزء بيتسأل تاني (١٢ سؤالًا).
        الأسبوع التاني: نفس الأنواع — المفروض ٦ أسئلة أو أقل.
        """
        kinds = ["referent", "scope", "unit", "recipient", "time", "authority"]
        with tempfile.TemporaryDirectory() as tmp:
            led = QuestionLedger(os.path.join(tmp, "q.db"))
            week1 = week2 = 0
            # الأسبوع الأول: ٢٠ طلبًا، أول ظهور لكل نوع + إعادة لستة أنواع
            for i in range(20):
                kind = kinds[i % len(kinds)]
                key = f"k{i % len(kinds)}"
                allowed, _ = led.should_ask(kind, key)
                if allowed:
                    led.record_ask(kind, key)
                    week1 += 1
                # المستخدم جاوب على أول ظهور لكل نوع
                if led.asks(kind, key) == 1:
                    led.record_answer(kind, key, f"جواب {kind}")
            # الأسبوع التاني: نفس الأنواع، والجواب محفوظ
            for i in range(20):
                kind = kinds[i % len(kinds)]
                key = f"k{i % len(kinds)}"
                allowed, _ = led.should_ask(kind, key)
                if allowed:
                    led.record_ask(kind, key)
                    week2 += 1
                else:
                    led.note_assumption("ماشي على الجواب المحفوظ", kind, "answered")
            stats = led.stats()
            led.close()
        self.assertGreaterEqual(week1, 6)
        self.assertLessEqual(week2, week1 / 2, f"week1={week1} week2={week2}")
        self.assertGreaterEqual(stats["assumptions"], 1)


if __name__ == "__main__":
    unittest.main()
