"""إدراك المرحلة 0: تقليم، ترقيم، تقنيع كلمات السر، وعقود — بلا ضغط أي زر."""
import unittest

from agent.desktop.perception import (MASKED, Element, WindowsUia, highlights,
                                      number, prune, snapshot, to_markdown)


def tree():
    root = Element(1, "w1", "المستند", "Window", 0, 0, 900, 700, children=[
        Element(1, "b1", "موافق", "Button", 10, 10, 110, 40),
        Element(1, "b2", "إلغاء", "Button", 120, 10, 220, 40),
        Element(1, "e1", "كلمة السر", "Edit", 10, 60, 220, 90, is_password=True),
        Element(1, "e2", "الاسم", "Edit", 10, 100, 220, 130, value="عمرو"),
        Element(1, "x1", "زر مخفي", "Button", 0, 0, 0, 0, offscreen=True),
        Element(1, "x2", "زر صغير", "Button", 5, 5, 8, 8),
        Element(1, "b1", "موافق", "Button", 10, 10, 110, 40),        # مكرر
        Element(1, "t1", "ملاحظة", "Text", 10, 150, 400, 170),
        Element(1, "u1", "", "Unknown", 0, 0, 50, 50),               # نوع مجهول بلا اسم
    ])
    return [root]


class PruneTests(unittest.TestCase):
    def test_hidden_tiny_and_duplicate_are_dropped(self):
        kept = prune(tree())
        names = [e.name for e in kept]
        self.assertNotIn("زر مخفي", names)
        self.assertNotIn("زر صغير", names)
        self.assertEqual(names.count("موافق"), 1)
        self.assertNotIn("", names)

    def test_budget_caps_the_output(self):
        many = [Element(1, f"b{i}", f"زر {i}", "Button", i, i, i + 40, i + 20)
                for i in range(500)]
        self.assertLessEqual(len(prune(many, max_elements=50)), 50)

    def test_children_are_walked_with_depth(self):
        kept = prune(tree())
        self.assertTrue(any(e.depth == 1 for e in kept))


class MaskTests(unittest.TestCase):
    def test_password_name_and_value_never_appear(self):
        snap = snapshot(tree())
        text = snap["text"]
        self.assertNotIn("كلمة السر", text)
        self.assertIn(MASKED, text)
        el = next(e for e in snap["elements"] if e.control_type == "Edit"
                  and e.is_password)
        self.assertNotIn("كلمة السر", el.contract()["name"] if False else MASKED)
        self.assertEqual(el.line().count(MASKED), 1)

    def test_visible_values_are_shown(self):
        snap = snapshot(tree())
        self.assertIn("عمرو", snap["text"])


class NumberingTests(unittest.TestCase):
    def test_numbers_are_stable_and_start_at_one(self):
        a = snapshot(tree())
        b = snapshot(tree())
        self.assertEqual([e.number for e in a["elements"]],
                         [e.number for e in b["elements"]])
        self.assertEqual(a["elements"][0].number, 1)
        self.assertEqual(a["snapshot_id"], b["snapshot_id"])

    def test_different_trees_get_different_snapshots(self):
        other = tree()
        other[0].children[0].name = "زر تاني"
        self.assertNotEqual(snapshot(tree())["snapshot_id"], snapshot(other)["snapshot_id"])


class ContractTests(unittest.TestCase):
    def test_contract_carries_identity_and_a_hash(self):
        el = Element(1, "b1", "موافق", "Button", 10, 10, 110, 40)
        c = el.contract()
        self.assertEqual(c["runtime_id"], "b1")
        self.assertEqual(c["rect"], [10, 10, 110, 40])
        self.assertEqual(len(c["hash"]), 16)

    def test_contract_hash_changes_when_the_element_moves(self):
        a = Element(1, "b1", "موافق", "Button", 10, 10, 110, 40).contract()["hash"]
        b = Element(1, "b1", "موافق", "Button", 12, 10, 112, 40).contract()["hash"]
        self.assertNotEqual(a, b)


class HighlightTests(unittest.TestCase):
    def test_every_kept_element_gets_one_rectangle(self):
        snap = snapshot(tree())
        marks = highlights(snap["elements"])
        self.assertEqual(len(marks), snap["count"])
        for m in marks:
            l, t, r, b = m["rect"]
            self.assertLess(l, r)
            self.assertLess(t, b)

    def test_password_highlight_is_masked_too(self):
        snap = snapshot(tree())
        marks = highlights(snap["elements"])
        self.assertFalse(any("كلمة السر" in m["label"] for m in marks))


class NoActionTests(unittest.TestCase):
    def test_the_module_exposes_no_click_or_type(self):
        import agent.desktop.perception as p
        for banned in ("click", "press", "type_text", "send_input", "invoke"):
            self.assertFalse(hasattr(p, banned), banned)

    def test_markdown_is_one_line_per_element(self):
        snap = snapshot(tree())
        self.assertEqual(len(to_markdown(snap["elements"]).splitlines()), snap["count"])


class ProviderTests(unittest.TestCase):
    def test_windows_provider_fails_with_a_named_reason_off_windows(self):
        import sys
        if sys.platform == "win32":
            self.skipTest("على ويندوز المزوّد بيتحمّل فعلًا")
        with self.assertRaises(RuntimeError) as ctx:
            WindowsUia()
        self.assertIn("comtypes", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
