"""0.0.1 — الاستقلالية بتقيد المدى، وعمرها ما بتلغي موافقة.

القاعدة اللي التست ده بيحرسها: أي أداة في ALWAYS_APPROVAL تفضل محتاجة موافقة
عند كل مستوى، والمستوى بيقلّل اللي المهمة توصله بس. والافتراضي `assist`
(أمر أمرو: مفيش تنفيذ تلقائي من غير إذنه)، و`shell` حرجة مهما كان تصنيفها في
السجل.
"""
from __future__ import annotations

import unittest

from agent import autonomy as A
from agent.registry import ALWAYS_APPROVAL, READ_ONLY


class AutonomyTests(unittest.TestCase):
    def test_the_default_level_is_assist(self):
        # أمر عمرو الدائم. مستند «الجزء ب» طلب balanced، وMain رجّع assist
        # مؤقتًا: تخفيف افتراضي أمان ما بيحصلش على أساس مستند، لازم كلام
        # عمرو نفسه. لو أكّد بنفسه، التغيير سطر واحد هنا وفي autonomy.py.
        self.assertEqual(A.DEFAULT_LEVEL, "assist")
        self.assertEqual(A.get_level(None).name, "assist")
        self.assertEqual(A.get_level("").name, "assist")

    def test_shell_is_critical_not_medium(self):
        self.assertEqual(A.risk_of("shell"), A.CRITICAL)
        # يعني مفيش مستوى غير full يوصّلها
        for name in ("observe", "assist", "balanced"):
            self.assertNotIn("shell", A.allowed_tools(A.get_level(name), {"shell"}))

    def test_no_level_can_reach_always_approval_tools_below_high(self):
        for name, level in A.LEVELS.items():
            reach = A.allowed_tools(level, set(ALWAYS_APPROVAL))
            for tool in reach:
                self.assertGreaterEqual(
                    A._ORDER[A.risk_of(tool)], A._ORDER["high"],
                    f"{name} وصل لأداة موافقة إلزامية من غير تصنيف عالي: {tool}")

    def test_assist_cannot_reach_critical_effects(self):
        reach = A.allowed_tools(A.get_level("assist"),
                                {"read_file", "delete_file", "http_request", "shell"})
        self.assertEqual(reach, {"read_file"})

    def test_observe_is_read_only(self):
        level = A.get_level("observe")
        reach = A.allowed_tools(level, set(READ_ONLY) | {"write_file", "shell"})
        self.assertTrue(reach <= set(READ_ONLY))
        self.assertNotIn("write_file", reach)

    def test_recursion_tools_are_never_reachable_even_at_full(self):
        reach = A.allowed_tools(A.get_level("full"), set(A.RECURSIVE_TOOLS))
        self.assertEqual(reach, set())

    def test_unknown_tool_is_not_treated_as_harmless(self):
        self.assertEqual(A.risk_of("some_new_tool"), A.MEDIUM)
        self.assertNotIn("some_new_tool", A.allowed_tools(A.get_level("observe"),
                                                          {"some_new_tool"}))

    def test_budget_counts_tasks_and_expires(self):
        clock = [100.0]
        b = A.Budget(10, 2, now=lambda: clock[0])
        self.assertTrue(b.take_task())
        self.assertTrue(b.take_task())
        self.assertFalse(b.take_task())
        self.assertFalse(b.expired())
        clock[0] = 111.0
        self.assertTrue(b.expired())
        self.assertEqual(b.remaining_seconds(), 0)

    def test_unknown_level_is_refused_by_name(self):
        with self.assertRaises(ValueError):
            A.get_level("godmode")


if __name__ == "__main__":
    unittest.main()
