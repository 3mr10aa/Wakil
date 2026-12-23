"""0.0.1 — الموديل الافتراضي: قرار أمرو، وبصمة، وعدم ادعاء الحضور.

قراره (٢٢ ديسمبر ٢٠٢٦): huihui_ai/qwen2.5-abliterate:7b افتراضي، التطبيق
ينزّله بنفسه، ويتحقق من الحجم والبصمة بعد التنزيل، ويقول بصراحة لو ناقص أو
التنزيل فشل. وqwen3-abliterated:8b يفضل معلومة، مش افتراضي.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.config import Config
from agent.models_catalog import (CATALOG, DEFAULT_MODEL, PRIMARY_CHOICES,
                                  verify_manifest)
from agent.model_store import installed_detail


def build_manifest(models: Path, name: str, digest: str, size: int) -> None:
    blobs = models / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    (blobs / ("sha256-" + digest)).write_bytes(b"x" * 16)
    man = models / "manifests" / "registry.ollama.ai" / "library"
    man.mkdir(parents=True, exist_ok=True)
    (man / name.split(":")[0] / name.split(":")[1]).parent.mkdir(parents=True,
                                                                  exist_ok=True)
    (man / name.split(":")[0] / name.split(":")[1]).write_bytes(json.dumps(
        {"schemaVersion": 2,
         "layers": [{"mediaType": "application/vnd.ollama.image.model",
                     "digest": "sha256:" + digest, "size": size}]}).encode())


class DefaultTests(unittest.TestCase):
    def test_the_default_is_the_verified_abliterated_build(self):
        self.assertEqual(DEFAULT_MODEL, "huihui_ai/qwen2.5-abliterate:7b")
        entry = next(m for m in CATALOG if m["name"] == DEFAULT_MODEL)
        self.assertTrue(entry["primary"])
        self.assertEqual(entry["role"], "default")
        self.assertIn("بلا رفض", entry["note_ar"])

    def test_it_is_a_primary_choice(self):
        self.assertIn(DEFAULT_MODEL, PRIMARY_CHOICES)

    def test_qwen3_is_offered_as_information_not_as_default(self):
        entry = next(m for m in CATALOG
                     if m["name"] == "huihui_ai/qwen3-abliterated:8b")
        self.assertFalse(entry["primary"])
        self.assertEqual(entry["role"], "tested_rejected")
        self.assertIn("9.9", entry["ram_ar"])
        self.assertNotIn(entry["name"], PRIMARY_CHOICES)

    def test_plain_qwen_is_not_the_default_any_more(self):
        self.assertNotEqual(DEFAULT_MODEL, "qwen2.5:3b")
        self.assertNotEqual(DEFAULT_MODEL, "qwen2.5:7b")


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.models = self.root / "models"

    def test_a_complete_matching_model_verifies(self):
        build_manifest(self.models, DEFAULT_MODEL, "103482475c9b00aa11bb2219",
                       4_683_074_048)
        result = verify_manifest(self.models, DEFAULT_MODEL)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["reason"], "verified")
        self.assertIn("Q4_K_M", result["message"])

    def test_wrong_digest_is_refused(self):
        build_manifest(self.models, DEFAULT_MODEL, "ffff0000ffff0000ffff", 4_683_074_048)
        result = verify_manifest(self.models, DEFAULT_MODEL)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "digest_mismatch")

    def test_wrong_size_is_refused(self):
        build_manifest(self.models, DEFAULT_MODEL, "103482475c9b00aa11bb2219", 123)
        self.assertEqual(verify_manifest(self.models, DEFAULT_MODEL)["reason"],
                         "size_mismatch")

    def test_missing_model_is_named_not_ignored(self):
        result = verify_manifest(self.models, DEFAULT_MODEL)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "not_found")

    def test_incomplete_model_is_not_called_installed(self):
        build_manifest(self.models, DEFAULT_MODEL, "103482475c9b00aa11bb2219",
                       4_683_074_048)
        (self.models / "blobs" / "sha256-103482475c9b00aa11bb2219").unlink()
        detail = installed_detail(self.models)
        row = next(r for r in detail["models"] if r["name"] == DEFAULT_MODEL)
        self.assertEqual(row["state"], "ناقص")
        self.assertEqual(verify_manifest(self.models, DEFAULT_MODEL)["reason"],
                         "incomplete")


class StatusTests(unittest.TestCase):
    def test_status_names_the_default_and_its_verification(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
        cfg.models_dir = str(root / "models")
        cfg.resolve_paths()
        from agent.models_catalog import models_status
        status = models_status(cfg)
        self.assertEqual(status["default_model"], DEFAULT_MODEL)
        self.assertFalse(status["verified"]["ok"])   # مش متثبّت = مش متحقق

    def test_the_fallback_provider_points_at_the_default_model(self):
        # إعداد من غير ملف: المزود الاحتياطي لازم يكون الموديل الافتراضي نفسه،
        # وإلا التطبيق يدوّر على موديل تاني ويقول «مش متثبّت» وهو متثبّت.
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        with mock.patch.object(Config, "package_root",
                               staticmethod(lambda: root)):
            cfg = Config.load(root / "config.toml")
        self.assertEqual(cfg.providers[0].model, DEFAULT_MODEL)

    def test_the_shipped_config_points_at_the_default_model(self):
        path = Path(__file__).resolve().parents[1] / "config.toml"
        text = path.read_text(encoding="utf-8")
        self.assertIn('model = "%s"' % DEFAULT_MODEL, text)

    def test_auto_download_is_on_by_default_and_can_be_switched_off(self):
        self.assertTrue(Config().auto_model_download)
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        path = root / "config.toml"
        path.write_text("[agent]\nauto_model_download = false\n", encoding="utf-8")
        self.assertFalse(Config.load(path).auto_model_download)


if __name__ == "__main__":
    unittest.main()
