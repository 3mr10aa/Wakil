"""0.0.1 — صفحة الموديلات تفتح باللي متثبت فعلاً، مش بالكتالوج.

العيب اللي أمرو شافه: عنده موديلات من بناءات قديمة في مجلد المحرك، والصفحة
كانت بتعرض الكتالوج بس، فالموديلات دي مش ظاهرة. التستات دي بتحرس إن أي ملف
في المجلد بيتقال — موديل كامل، موديل ناقص، مانيفست تالف، بلوب بلا تعريف،
وملف GGUF محطوط بإيده.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from agent.config import Config
from agent.model_store import installed_detail
from agent.models_catalog import models_status


def manifest(layers):
    return json.dumps({"schemaVersion": 2, "layers": layers}).encode("utf-8")


def layer(digest: str, size: int, media: str) -> dict:
    return {"mediaType": "application/vnd.ollama.image." + media,
            "digest": "sha256:" + digest, "size": size}


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.models = self.root / "models"
        (self.models / "blobs").mkdir(parents=True)
        (self.models / "blobs" / "sha256-aaa111").write_bytes(b"x" * 1000)
        (self.models / "blobs" / "sha256-bbb222").write_bytes(b"y" * 40)
        (self.models / "blobs" / "sha256-orphan").write_bytes(b"z" * 70)
        man = self.models / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5"
        man.mkdir(parents=True)
        (man / "3b").write_bytes(manifest([layer("aaa111", 1000, "model"),
                                           layer("bbb222", 40, "params")]))
        (man / "7b").write_bytes(manifest([layer("missing999", 5000, "model")]))
        (man / "broken").write_bytes(b"{not json")
        (self.models / "mymodel.gguf").write_bytes(b"g" * 200)

    def test_installed_models_come_from_the_folder(self):
        detail = installed_detail(self.models)
        names = {m["name"]: m for m in detail["models"]}
        self.assertIn("qwen2.5:3b", names)
        self.assertEqual(names["qwen2.5:3b"]["state"], "كامل")
        self.assertEqual(names["qwen2.5:3b"]["size_bytes"], 1040)
        self.assertEqual(names["qwen2.5:3b"]["files"], 2)

    def test_a_model_missing_a_layer_is_listed_as_incomplete(self):
        names = {m["name"]: m for m in installed_detail(self.models)["models"]}
        self.assertEqual(names["qwen2.5:7b"]["state"], "ناقص")
        self.assertEqual(names["qwen2.5:7b"]["missing"], 1)

    def test_a_broken_manifest_is_listed_not_dropped(self):
        names = {m["name"]: m for m in installed_detail(self.models)["models"]}
        self.assertIn("qwen2.5:broken", names)
        self.assertEqual(names["qwen2.5:broken"]["state"], "مانيفست تالف")

    def test_blobs_without_a_manifest_are_listed(self):
        detail = installed_detail(self.models)
        unmapped = [u["name"] for u in detail["unmapped"]]
        self.assertIn("sha256-orphan", unmapped)
        self.assertNotIn("sha256-aaa111", unmapped)   # ده مربوط بموديل

    def test_loose_files_are_listed(self):
        loose = [u["name"] for u in installed_detail(self.models)["loose"]]
        self.assertIn("mymodel.gguf", loose)

    def test_total_is_the_sum_of_what_is_on_disk(self):
        detail = installed_detail(self.models)
        # الموجود بس: البلوبات الحقيقية والملفات. الطبقة الناقصة بتتقال
        # في صفها كـ«ناقص»، وما بتتحسبش كأنها على القرص.
        self.assertEqual(detail["total_bytes"], 1040 + 70 + 200)
        rows = {m["name"]: m for m in detail["models"]}
        self.assertEqual(rows["qwen2.5:7b"]["size_bytes"], 0)
        self.assertEqual(rows["qwen2.5:7b"]["declared_bytes"], 5000)

    def test_empty_or_missing_folder_is_honest(self):
        missing = installed_detail(self.root / "nope")
        self.assertFalse(missing["exists"])
        self.assertEqual(missing["models"], [])
        empty = self.models.parent / "empty"
        empty.mkdir()
        self.assertEqual(installed_detail(empty)["models"], [])


class StatusTests(unittest.TestCase):
    def test_models_status_carries_the_installed_list(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        models = root / "models"
        (models / "blobs").mkdir(parents=True)
        (models / "blobs" / "sha256-aaa111").write_bytes(b"x" * 10)
        man = models / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5"
        man.mkdir(parents=True)
        (man / "3b").write_bytes(manifest([layer("aaa111", 10, "model")]))
        cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
        cfg.models_dir = str(models)
        cfg.resolve_paths()
        status = models_status(cfg)
        self.assertEqual([m["name"] for m in status["installed_detail"]["models"]],
                         ["qwen2.5:3b"])


if __name__ == "__main__":
    unittest.main()
