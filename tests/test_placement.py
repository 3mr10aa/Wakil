"""التوزيع على الكارت والرام والقرص: أرقام من الهيدر والجهاز، وسلّم تراجع.

الموديل هنا GGUF صناعي بأحجام مضبوطة، والجهاز أرقام محقونة — اللي بيتقاس
هو الحساب والمنطق، مش سرعة موديل حقيقي.
"""
import json
import struct
import tempfile
import unittest
from pathlib import Path

from agent import placement
from agent.gguf import read_layout
from agent.placement import (Plan, compute_reserve_mb, kv_per_token_bytes, machine_key,
                             plan, plan_for_model, ram_floor_mb, recall, remember,
                             thread_cap)


def make_gguf(path: Path, blocks: int = 28, dims=(4096, 14336), kind: int = 12,
              extra_tensors: int = 4, kv_heads: int = 8, heads: int = 32,
              emb: int = 4096) -> None:
    """ملف GGUF بأحجام قريبة من 7B: 28 طبقة × 4 تنسورات 4096×14336 بـQ4_K.

    الطبقة كده ~132 ميجا، والموديل كله ~3.7 جيجا — يعني التوزيع بيتقاس على
    أرقام شبيهة بالحقيقي مش على تنسورات صغيرة."""
    out = bytearray(b"GGUF")
    out += struct.pack("<I", 3)
    tensors = blocks * extra_tensors + 1
    kvs = [("general.architecture", 8, "llama"),
           ("llama.block_count", 4, blocks),
           ("llama.embedding_length", 4, emb),
           ("llama.attention.head_count", 4, heads),
           ("llama.attention.head_count_kv", 4, kv_heads),
           ("llama.context_length", 4, 32768)]
    out += struct.pack("<Q", tensors) + struct.pack("<Q", len(kvs))
    for k, t, v in kvs:
        kb = k.encode(); out += struct.pack("<Q", len(kb)) + kb + struct.pack("<I", t)
        if t == 8:
            vb = v.encode(); out += struct.pack("<Q", len(vb)) + vb
        else:
            out += struct.pack("<I", v)
    def tensor(name, d):
        nb = name.encode(); out.extend(struct.pack("<Q", len(nb)) + nb)
        out.extend(struct.pack("<I", len(d)))
        for x in d: out.extend(struct.pack("<Q", x))
        out.extend(struct.pack("<I", kind)); out.extend(struct.pack("<Q", 0))
    for i in range(blocks):
        for j in range(extra_tensors):
            tensor(f"blk.{i}.t{j}", list(dims))
    tensor("output.weight", [emb, 256])
    path.write_bytes(bytes(out))


HW_8GB = {"ram_total_mb": 8192, "ram_free_mb": 6000, "vram_total_mb": 4096,
          "vram_free_mb": 3800, "gpu": "Quadro P2000", "disk_free_mb": 100000,
          "cores": 8}
HW_16GB = dict(HW_8GB, ram_total_mb=16384, ram_free_mb=14000, vram_total_mb=6144,
               vram_free_mb=5800, gpu="RTX 3060")


class LayoutTests(unittest.TestCase):
    def test_layer_count_and_size_come_from_the_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "m.gguf"
            make_gguf(f)
            lay = read_layout(f)
            self.assertTrue(lay["ok"])
            self.assertEqual(lay["block_count"], 28)
            # 4096×14336 عنصر × 144/256 بايت = 33,030,144 بايت للتنسور
            self.assertEqual(lay["layer_bytes"], 4 * 33_030_144)
            self.assertEqual(lay["meta"]["head_count_kv"], 8)

    def test_kv_size_comes_from_the_model_not_a_constant(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "m.gguf"
            make_gguf(f)
            lay = read_layout(f)
            per_tok = kv_per_token_bytes(lay, "f16")
            # 2 × 8 رؤوس × 128 بُعد × 28 طبقة × 2 بايت = 114,688 بايت/توكن
            self.assertEqual(int(per_tok), 114_688)
            self.assertAlmostEqual(kv_per_token_bytes(lay, "q8_0") * 2, per_tok)


class FloorTests(unittest.TestCase):
    def test_ram_floor_is_a_quarter_or_two_gb(self):
        self.assertEqual(ram_floor_mb({"ram_total_mb": 8192}), 2048)
        self.assertEqual(ram_floor_mb({"ram_total_mb": 32768}), 8192)
        self.assertEqual(ram_floor_mb({}), 2048)

    def test_threads_leave_one_core_alone(self):
        self.assertEqual(thread_cap({"cores": 8}), 7)
        self.assertEqual(thread_cap({"cores": 1}), 1)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.file = Path(self.tmp.name) / "m.gguf"
        make_gguf(self.file)
        self.layout = read_layout(self.file)

    def tearDown(self):
        self.tmp.cleanup()

    def test_4gb_card_gets_part_of_the_layers_and_the_rest_in_ram(self):
        p = plan(self.layout, HW_8GB)
        self.assertGreater(p.ngl, 0)
        self.assertLess(p.ngl, self.layout["block_count"])
        self.assertEqual(p.threads, 7)
        self.assertIn("على الكارت", p.reason)
        self.assertIn("في الرام", p.reason)

    def test_a_bigger_card_takes_more_layers(self):
        small = plan(self.layout, HW_8GB).ngl
        big = plan(self.layout, HW_16GB).ngl
        self.assertGreater(big, small)

    def test_no_card_puts_everything_in_ram(self):
        hw = dict(HW_8GB, vram_total_mb=None, vram_free_mb=None, gpu="")
        p = plan(self.layout, hw)
        self.assertEqual(p.ngl, 0)

    def test_tight_ram_steps_down_the_ladder_instead_of_failing(self):
        hw = dict(HW_8GB, ram_total_mb=8192, ram_free_mb=2400)   # بعد الأرضية مفيش حاجة
        p = plan(self.layout, hw)
        self.assertIn(p.rung, {"طبقات أقل", "سياق أصغر", "كاش أصغر", "الحد الأدنى"})
        self.assertLessEqual(p.ctx, 4096)

    def test_plan_says_why_in_arabic(self):
        p = plan(self.layout, HW_8GB)
        self.assertIn("أرضية رام", p.reason)
        self.assertIn("سياق", p.reason)


class MemoryTests(unittest.TestCase):
    def test_the_rung_that_worked_is_remembered_per_machine(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            key = machine_key(HW_8GB)
            self.assertIsNone(recall(d, key))
            remember(d, key, "كاش أصغر", {"ngl": 10})
            self.assertEqual(recall(d, key), "كاش أصغر")
            self.assertEqual(recall(d, machine_key(HW_16GB)), None)
            saved = json.loads((d / "placement.json").read_text(encoding="utf-8"))
            self.assertEqual(saved[key]["plan"]["ngl"], 10)

    def test_memory_errors_are_recognised_from_the_engine_words(self):
        from agent.engine_local import _is_memory_error
        self.assertTrue(_is_memory_error("CUDA error: out of memory"))
        self.assertTrue(_is_memory_error("failed to allocate buffer"))
        self.assertFalse(_is_memory_error("model file not found"))


class FakeServerFlagTests(unittest.TestCase):
    def test_placement_flags_reach_the_command_line(self):
        from agent.engine_local import EnginePaths, EngineServer
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            (root / "engine" / "models").mkdir(parents=True)
            make_gguf(root / "engine" / "models" / "m.gguf")
            argv_log = Path(tmp) / "argv.json"
            stub = Path(tmp) / "stub.py"
            stub.write_text(
                "import json,sys,os\n"
                f"open({str(argv_log)!r},'w').write(json.dumps(sys.argv[1:]))\n"
                "sys.exit(3)\n", encoding="utf-8")
            target = root / "engine" / "llama-server"
            target.write_text(f"#!/bin/sh\nexec {__import__('sys').executable} {stub} \"$@\"\n")
            target.chmod(0o755)
            # جهاز ثابت في الاختبار: التجربة بتقيس وصول الأعلام لسطر الأوامر،
            # مش ذاكرة الجهاز اللي بيشغّل الاختبار.
            srv = EngineServer(EnginePaths(root), startup_timeout=5, hardware={
                "ram_total_mb": 65536, "ram_free_mb": 60000, "vram_total_mb": None,
                "vram_free_mb": None, "cores": 8, "gpu": None})
            with self.assertRaises(Exception):
                srv.start()
            argv = json.loads(argv_log.read_text())
            joined = " ".join(argv)
            self.assertIn("-ngl", argv)
            self.assertIn("-c", argv)
            self.assertIn("--cache-type-k", argv)
            self.assertNotIn("11434", joined)


if __name__ == "__main__":
    unittest.main()
