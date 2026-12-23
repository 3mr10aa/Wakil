"""0.0.1 — موديل جنب المثبّت يتركّب جوّه مجلد الموديلات، والتطبيق ما ينزّلوش.

قرار أمرو ٢٢ ديسمبر ٢٠٢٦: الموديل يتشحن جوّه المثبّت المرة دي، وبعدها ينزّل
عادي. اللي في الكود مفتاح: فيه أرشيف موديل جنب المثبّت؟ يتركّب. مفيش؟ السلوك
الحالي زي ما هو. والقاعدة اللي مش بتتغيّر: الاسم مش دليل — البصمة هي الدليل.
"""
from __future__ import annotations

import hashlib
import importlib.util
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path


def load_setup():
    here = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "setup_entry_model", here / "build" / "setup_entry.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ModelPackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.setup = load_setup()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = self.tmp / "payload"
        self.src.mkdir()
        self.dst = self.tmp / "app"
        self.dst.mkdir()

    def make_pack(self, payload: bytes = b"gguf-bytes") -> Path:
        pack = self.src / self.setup.MODEL_PACK
        with zipfile.ZipFile(pack, "w") as bundle:
            bundle.writestr("blobs/sha256-abc123", payload)
            bundle.writestr("manifests/registry.ollama.ai/library/qwen2.5/3b", b"{}")
        return pack

    def write_digest(self, pack: Path, digest: str | None = None) -> str:
        digest = digest or hashlib.sha256(pack.read_bytes()).hexdigest()
        (self.src / self.setup.MODEL_PACK_SHA).write_text(digest + "  " + pack.name,
                                                         encoding="utf-8")
        return digest

    def test_no_pack_keeps_the_current_behaviour(self):
        result = self.setup.install_model_pack(self.src, self.dst)
        self.assertTrue(result["ok"])
        self.assertEqual(result["reason"], "no_model_pack")
        self.assertFalse((self.dst / "engine" / "models").exists())

    def test_pack_with_the_right_digest_is_installed_and_marked(self):
        pack = self.make_pack()
        digest = self.write_digest(pack)
        result = self.setup.install_model_pack(self.src, self.dst)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["reason"], "model_pack_installed")
        models = self.dst / "engine" / "models"
        self.assertTrue((models / "blobs" / "sha256-abc123").is_file())
        self.assertTrue((models / "manifests").is_dir())
        marker = (models / ".from-installer.txt").read_text(encoding="utf-8")
        self.assertIn(self.setup.MODEL_PACK, marker)
        self.assertIn(digest, marker)

    def test_wrong_digest_is_refused_and_nothing_is_unpacked(self):
        pack = self.make_pack()
        self.write_digest(pack, "0" * 64)
        result = self.setup.install_model_pack(self.src, self.dst)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "wrong_model_pack")
        self.assertIn(self.setup.MODEL_PACK, result["message"])
        self.assertFalse((self.dst / "engine" / "models" / "blobs").exists())

    def test_pack_without_a_digest_file_is_refused(self):
        self.make_pack()
        result = self.setup.install_model_pack(self.src, self.dst)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "unpinned_model_pack")
        self.assertFalse((self.dst / "engine" / "models" / "blobs").exists())

    def test_paths_that_escape_the_models_folder_are_refused(self):
        pack = self.src / self.setup.MODEL_PACK
        with zipfile.ZipFile(pack, "w") as bundle:
            bundle.writestr("../outside.txt", b"x")
        self.write_digest(pack)
        result = self.setup.install_model_pack(self.src, self.dst)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "unsafe_model_pack")
        self.assertFalse((self.tmp / "outside.txt").exists())

    def test_empty_archive_is_refused(self):
        pack = self.src / self.setup.MODEL_PACK
        with zipfile.ZipFile(pack, "w"):
            pass
        self.write_digest(pack)
        result = self.setup.install_model_pack(self.src, self.dst)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "empty_model_pack")


if __name__ == "__main__":
    unittest.main()
