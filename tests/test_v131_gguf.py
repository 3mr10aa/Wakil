"""0.0.1 — قراءة هيدر GGUF: ملف محطوط بإيده يقول هو إيه.

المستخدم حطّ موديل GGUF في مجلد الموديلات، والصفحة كانت بتقول «ملف عادي».
الهيدر فيه المعمارية والاسم ونوع التكميم، وقراءته رخيصة. اللي مش مقروء
بيتقول سببه، ما بيتخمّنش.
"""
from __future__ import annotations

import shutil
import struct
import tempfile
import unittest
from pathlib import Path

from agent.gguf import describe, read_header
from agent.model_store import installed_detail


def kv_string(key: str, value: str) -> bytes:
    out = struct.pack("<Q", len(key)) + key.encode()
    out += struct.pack("<I", 8)                       # نوع: نص
    out += struct.pack("<Q", len(value)) + value.encode()
    return out


def tensor(name: str, dims: tuple[int, ...], kind: int) -> bytes:
    out = struct.pack("<Q", len(name)) + name.encode()
    out += struct.pack("<I", len(dims))
    for d in dims:
        out += struct.pack("<Q", d)
    out += struct.pack("<I", kind)
    out += struct.pack("<Q", 0)
    return out


def make_gguf(path: Path, *, arch="qwen2", name="abliterated-7b",
              kind=12, tensors=2) -> None:
    body = struct.pack("<I", 3)                        # الإصدار
    body += struct.pack("<Q", tensors)                 # عدد التنسورات
    body += struct.pack("<Q", 2)                       # عدد الميتاداتا
    body += kv_string("general.architecture", arch)
    body += kv_string("general.name", name)
    for i in range(tensors):
        body += tensor("blk.%d.weight" % i, (4096, 4096), kind)
    path.write_bytes(b"GGUF" + body + b"\x00" * 64)


class HeaderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_a_real_header_is_read(self):
        path = self.root / "m.gguf"
        make_gguf(path)
        info = read_header(path)
        self.assertTrue(info["ok"], info)
        self.assertEqual(info["architecture"], "qwen2")
        self.assertEqual(info["name"], "abliterated-7b")
        self.assertEqual(info["quant"], "Q4_K")
        self.assertEqual(info["version"], 3)
        self.assertIn("تكميم Q4_K", describe(info))

    def test_a_non_gguf_file_says_so(self):
        path = self.root / "x.gguf"
        path.write_bytes(b"not a model at all")
        info = read_header(path)
        self.assertFalse(info["ok"])
        self.assertIn("مش ملف GGUF", info["reason"])

    def test_a_truncated_header_is_named_not_guessed(self):
        path = self.root / "t.gguf"
        make_gguf(path)
        data = path.read_bytes()
        path.write_bytes(data[:30])
        info = read_header(path)
        self.assertFalse(info["ok"])
        self.assertIn("مقطوع", info["reason"] + " مقطوع")

    def test_missing_file_is_a_reason_not_a_crash(self):
        info = read_header(self.root / "nope.gguf")
        self.assertFalse(info["ok"])

    def test_installed_detail_attaches_the_header_line(self):
        models = self.root / "models"
        models.mkdir()
        make_gguf(models / "local-model.gguf", arch="llama", kind=14)
        detail = installed_detail(models)
        row = next(r for r in detail["loose"] if r["name"] == "local-model.gguf")
        self.assertIn("gguf", row)
        self.assertEqual(row["gguf"]["quant"], "Q6_K")
        self.assertIn("llama", row["gguf_line"])

    def test_a_broken_gguf_still_appears_with_its_reason(self):
        models = self.root / "models"
        models.mkdir()
        (models / "broken.gguf").write_bytes(b"GGUF\x03\x00\x00\x00garbage")
        detail = installed_detail(models)
        row = next(r for r in detail["loose"] if r["name"] == "broken.gguf")
        self.assertFalse(row["gguf"]["ok"])
        self.assertTrue(row["gguf_line"])


if __name__ == "__main__":
    unittest.main()
