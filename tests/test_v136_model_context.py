"""0.0.1 — سياق الموديل من ملفه، مش من تخمين.

طبقة الإعدادات في المانيفست فيها `num_ctx`. الصفحة كانت بتعرض الاسم والحجم
بس؛ بقت تعرض السياق اللي الموديل متثبت بيه فعلاً.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from agent.model_store import installed_detail


def build(models: Path, name: str, params_text: str) -> None:
    blobs = models / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    (blobs / "sha256-model1").write_bytes(b"x" * 32)
    (blobs / "sha256-params1").write_text(params_text, encoding="utf-8")
    man = models / "manifests" / "registry.ollama.ai" / "library" / name.split(":")[0]
    man.mkdir(parents=True, exist_ok=True)
    (man / name.split(":")[1]).write_text(json.dumps({
        "schemaVersion": 2,
        "layers": [
            {"mediaType": "application/vnd.ollama.image.model",
             "digest": "sha256:model1", "size": 32},
            {"mediaType": "application/vnd.ollama.image.params",
             "digest": "sha256:params1", "size": len(params_text)},
        ]}), encoding="utf-8")


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.models = self.root / "models"

    def test_context_comes_from_the_params_layer(self):
        build(self.models, "qwen2.5:3b", "num_ctx 16384\ntemperature 0.7\n")
        row = installed_detail(self.models)["models"][0]
        self.assertEqual(row["context"], 16384)
        self.assertEqual(row["params"]["temperature"], "0.7")

    def test_no_params_means_zero_not_a_guess(self):
        models = self.root / "m2"
        blobs = models / "blobs"
        blobs.mkdir(parents=True)
        (blobs / "sha256-model1").write_bytes(b"x" * 8)
        man = models / "manifests" / "registry.ollama.ai" / "library" / "x"
        man.mkdir(parents=True)
        (man / "latest").write_text(json.dumps({"layers": [
            {"mediaType": "application/vnd.ollama.image.model",
             "digest": "sha256:model1", "size": 8}]}), encoding="utf-8")
        row = installed_detail(models)["models"][0]
        self.assertEqual(row["context"], 0)
        self.assertEqual(row["params"], {})

    def test_a_junk_context_does_not_crash_the_page(self):
        build(self.models, "q:1", "num_ctx lots\n")
        row = installed_detail(self.models)["models"][0]
        self.assertEqual(row["context"], 0)


if __name__ == "__main__":
    unittest.main()
