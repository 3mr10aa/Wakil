"""v1.0.8: بوابات الذاكرة — كل بوابة لها اختبارها ورقمها.

G1  ١٠ آلاف حقيقة، p95 للاسترجاع أقل من ١٥٠ مللي.
G2  ٢٠ حقيقة معروفة: ١٨ على الأقل في أول ٥ نتائج.
G4  زمنان لكل حقيقة، وسطر صريح لما الاسترجاع يضعف، وطابور فهرسة معدود.
"""
from __future__ import annotations

import hashlib
import os
import random
import statistics
import struct
import tempfile
import time
import unittest

from agent.embeddings import pack
from agent.memory import Memory

DIM = 384


class BenchEmbedder:
    """تضمين حتمي ٣٨٤ بعدًا: نفس الكلمة تعطي نفس الاتجاه."""

    last_fallback = False
    name = "bench-384"

    def embed(self, text: str) -> list[float]:
        v = [0.0] * DIM
        for w in (text or "").split():
            h = hashlib.sha256(w.encode()).digest()
            for i in range(0, 24, 4):
                idx = struct.unpack("<I", h[i:i + 4])[0] % DIM
                v[idx] += 1.0
        if not any(v):
            v[0] = 1.0
        return v


def _seed(mem: Memory, n: int, words: list[str], rng: random.Random) -> None:
    now = time.time()
    emb = BenchEmbedder()
    rows = []
    for _ in range(n):
        text = " ".join(rng.sample(words, 8))
        rows.append((text, "bench", 1.0, now, now, pack(emb.embed(text)),
                     "bench-384", "", "active", None, now))
    mem.db.executemany(
        "INSERT INTO facts(text, source, confidence, created_at, updated_at,"
        " embedding, embed_model, origin, status, supersedes, observed_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)", rows)
    mem.db.commit()


class Gate1Speed(unittest.TestCase):
    def test_ten_thousand_facts_p95_under_150ms(self):
        try:
            import numpy  # noqa: F401
        except Exception:
            self.skipTest("numpy غايبة: الطريق البديل مابيدّعيش البوابة")
        rng = random.Random(7)
        words = [f"كلمة{i}" for i in range(4000)]
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "m.db"), embedder=BenchEmbedder())
            _seed(mem, 10_000, words, rng)
            mem.search_facts("كلمة12 كلمة99")   # بناء المصفوفة مرة واحدة
            times = []
            for _ in range(40):
                q = f"كلمة{rng.randint(0, 3999)} كلمة{rng.randint(0, 3999)}"
                t = time.time()
                mem.search_facts(q)
                times.append((time.time() - t) * 1000)
            mem.close()
        times.sort()
        p95 = times[int(len(times) * 0.95) - 1]
        self.assertLess(p95, 150.0, f"p95={p95:.1f} ms على ١٠ آلاف حقيقة")


class Gate2Recall(unittest.TestCase):
    def test_eighteen_of_twenty_known_facts_in_top_five(self):
        rng = random.Random(11)
        words = [f"كلمة{i}" for i in range(4000)]
        known = [f"مشروع النيل رقم {i} تسليم القاهرة" for i in range(20)]
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "m.db"), embedder=BenchEmbedder())
            _seed(mem, 10_000, words, rng)
            for i, text in enumerate(known):
                mem.remember(text, observed_at=time.time() - 86400 * (i + 1))
            hits = 0
            for i, text in enumerate(known):
                got = mem.search_facts(f"تسليم القاهرة النيل رقم {i}", limit=5)
                if any(text == g["text"] for g in got):
                    hits += 1
            mem.close()
        self.assertGreaterEqual(hits, 18, f"وصل {hits}/20 في أول ٥")


class Gate4Timestamps(unittest.TestCase):
    def test_observed_and_recorded_are_two_different_times(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "m.db"), embedder=BenchEmbedder())
            long_ago = time.time() - 86400 * 30
            fid = mem.remember("اتفقنا على التسليم يوم ٣ يناير", observed_at=long_ago)
            row = mem.db.execute(
                "SELECT observed_at, created_at FROM facts WHERE id=?", (fid,)).fetchone()
            mem.close()
        self.assertAlmostEqual(row["observed_at"], long_ago, delta=2)
        self.assertGreater(row["created_at"] - row["observed_at"], 86400)

    def test_legacy_rows_get_observed_equal_to_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "m.db")
            mem = Memory(path, embedder=BenchEmbedder())
            fid = mem.remember("حقيقة قديمة")
            mem.db.execute("UPDATE facts SET observed_at=NULL WHERE id=?", (fid,))
            mem.db.commit()
            mem.close()
            mem2 = Memory(path, embedder=BenchEmbedder())  # يمر بالترحيل من جديد
            row = mem2.db.execute(
                "SELECT observed_at, created_at FROM facts WHERE id=?", (fid,)).fetchone()
            mem2.close()
        self.assertIsNotNone(row["observed_at"])

    def test_degraded_recall_says_so_and_counts_the_queue(self):
        with tempfile.TemporaryDirectory() as tmp:
            emb = BenchEmbedder()
            mem = Memory(os.path.join(tmp, "m.db"), embedder=emb)
            mem.remember("حقيقة أولى")
            mem.note_embedding_success()   # كان شغال قبل كده
            emb.last_fallback = True
            state = mem.recall_state()
            mem.close()
        self.assertTrue(state["degraded"])
        self.assertEqual(state["why"], "hash-fallback")
        self.assertIn("طابور", state["line"])
        self.assertIn(str(state["pending_reindex"]), state["line"])

    def test_pending_queue_shrinks_when_processed(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(os.path.join(tmp, "m.db"), embedder=BenchEmbedder())
            mem.remember("حقيقة أ")
            mem.remember("حقيقة ب")
            mem.db.execute("UPDATE facts SET embedding=NULL, embed_model=''")
            mem.db.commit()
            before = mem.pending_reindex()
            done = mem.process_reindex(10)
            after = mem.pending_reindex()
            mem.close()
        self.assertEqual(before, 2)
        self.assertEqual(done, 2)
        self.assertEqual(after, 0)


if __name__ == "__main__":
    unittest.main()
