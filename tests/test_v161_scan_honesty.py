"""فحص التنظيف — ٢٣ ديسمبر.

العيب: مجلد بلا صلاحية كان يختفي من نتيجة الفحص في سكوت. الشاشة تقول «مفيش
موديلات» وهو فيه جيجابايتات مش مقروءة.
"""
import os
import tempfile
import types
import unittest
from pathlib import Path

from agent import model_cleanup, server


def _tree():
    root = Path(tempfile.mkdtemp())
    (root / "good.gguf").write_bytes(b"GGUF" * 100)
    blocked = root / "blocked"
    blocked.mkdir()
    (blocked / "hidden.gguf").write_bytes(b"GGUF" * 100)
    return root, blocked


class ScanHonestyTests(unittest.TestCase):
    def test_an_unreadable_folder_is_reported_not_dropped(self):
        root, blocked = _tree()
        os.chmod(blocked, 0o000)
        try:
            notes = []
            items = model_cleanup.discover([root], notes=notes)
        finally:
            os.chmod(blocked, 0o755)
        self.assertEqual(len(items), 1)
        self.assertTrue(notes, "المجلد اللي ما اتقراش لازم يبان في الملاحظات")
        self.assertTrue(any(str(blocked) in n["path"] for n in notes))

    def test_a_clean_scan_has_no_notes(self):
        root, blocked = _tree()
        notes = []
        model_cleanup.discover([root], notes=notes)
        self.assertEqual(notes, [])

    def test_the_cleanup_screen_says_how_many_places_were_unreadable(self):
        root, blocked = _tree()
        os.chmod(blocked, 0o000)
        cfg = types.SimpleNamespace(data_dir=str(root), cleanup_dirs=[str(root)],
                                    gguf_model="")
        try:
            out = server.cleanup_scan(cfg, None)
        finally:
            os.chmod(blocked, 0o755)
        self.assertGreaterEqual(out.get("unreadable_count", 0), 1)
        self.assertIn("ما اتقراش", out.get("blocked_note", ""))


if __name__ == "__main__":
    unittest.main()
