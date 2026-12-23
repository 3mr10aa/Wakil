"""0.0.1 — الذاكرة: سقف نمو بأرشفة، مش حذف.

المرحلة ٦: الحقائق القديمة بتتكتب في ملف بارد وبتتحول «مؤرشفة» فما بترجعش في
البحث، وبتفضل موجودة. والحقائق الحديثة ما بتتلمسش.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from agent.memory import Memory


def make_memory(root: Path) -> Memory:
    (root / "data").mkdir(parents=True, exist_ok=True)
    mem = Memory(str(root / "data" / "memory.db"))
    return mem


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.mem = make_memory(self.root)
        self.addCleanup(self.mem.close)

    def test_old_facts_go_to_a_cold_file_and_leave_search(self):
        old = time.time() - 500 * 86400
        fresh = time.time() - 2 * 86400
        fid_old = self.mem.remember("حقيقة قديمة عن الشغل", observed_at=old)
        fid_new = self.mem.remember("حقيقة حديثة عن الشغل", observed_at=fresh)
        result = self.mem.archive_facts(older_than_days=365)
        self.assertEqual(result["archived"], 1)
        self.assertTrue(Path(result["path"]).is_file())
        lines = Path(result["path"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("حقيقة قديمة", json.loads(lines[0])["text"])
        # القديمة اتأرشفت، والحديثة لسه نشطة
        rows = {r["id"]: r["status"] for r in
                self.mem.db.execute("SELECT id, status FROM facts")}
        self.assertEqual(rows[fid_old], "archived")
        self.assertEqual(rows[fid_new], "active")
        hits = [h["id"] for h in self.mem.search_facts("حقيقة عن الشغل")]
        self.assertNotIn(fid_old, hits)
        self.assertIn(fid_new, hits)

    def test_nothing_old_means_no_file_and_no_change(self):
        self.mem.remember("حقيقة حديثة", observed_at=time.time())
        result = self.mem.archive_facts(older_than_days=365)
        self.assertEqual(result["archived"], 0)
        self.assertEqual(result["path"], "")

    def test_archive_is_appended_not_overwritten(self):
        old = time.time() - 400 * 86400
        self.mem.remember("أولى", observed_at=old)
        first = self.mem.archive_facts(older_than_days=365)
        self.mem.remember("تانية", observed_at=old)
        second = self.mem.archive_facts(older_than_days=365)
        self.assertEqual(first["path"], second["path"])
        lines = Path(second["path"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)

    def test_capacity_reports_counts_and_size(self):
        self.mem.remember("حقيقة")
        cap = self.mem.capacity()
        self.assertEqual(cap["facts"], 1)
        self.assertIn("active", cap["by_status"])
        self.assertGreater(cap["bytes"], 0)
        self.assertIn("archive", cap["archive_dir"])

    def test_two_timestamps_are_kept_apart(self):
        observed = time.time() - 100 * 86400
        fid = self.mem.remember("حدثت قبل كده", observed_at=observed)
        row = self.mem.db.execute(
            "SELECT created_at, observed_at FROM facts WHERE id=?", (fid,)).fetchone()
        self.assertAlmostEqual(row["observed_at"], observed, delta=2)
        self.assertGreater(row["created_at"], observed + 86400)


if __name__ == "__main__":
    unittest.main()
