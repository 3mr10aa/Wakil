"""0.0.1 — تنزيل ملف بيتحقق من البصمة والحجم، والمخالف بيتشال.

المرحلة ٩: أول أداة خارجية بلا حساب. القاعدة اللي بتحمي: «الثقة من البايتات».
ملف بحجم أو بصمة غلط مش بيتساب على القرص ومش بيتقال عنه اتنزّل.
"""
from __future__ import annotations

import hashlib
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.config import Config
from agent.memory import Memory
from agent.tools import ToolError, Tools


class FakeResp:
    def __init__(self, body: bytes, ctype: str = "application/octet-stream"):
        self.body = body
        self.headers = {"Content-Length": str(len(body)), "Content-Type": ctype}
        self._sent = False

    def read(self, n: int = -1) -> bytes:
        if self._sent:
            return b""
        self._sent = True
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def make_tools(root: Path) -> Tools:
    (root / "ws").mkdir(parents=True, exist_ok=True)
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.resolve_paths()
    mem = Memory(root / "data" / "memory.db")
    return Tools(cfg, mem)


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.tools = make_tools(self.root)
        self.body = b"hello-verified-file" * 10

    def run_download(self, **kwargs):
        with mock.patch.object(Tools, "_fetch_with_redirects",
                               return_value=(FakeResp(self.body), "http://x/f.bin")):
            return self.tools.download_file("http://x/f.bin", "f.bin", **kwargs)

    def test_matching_hash_and_size_is_accepted(self):
        digest = hashlib.sha256(self.body).hexdigest()
        out = self.run_download(expect_sha256=digest, expect_bytes=len(self.body))
        self.assertIn("اتحقق", out)
        self.assertTrue((self.root / "ws" / "f.bin").is_file())

    def test_wrong_hash_removes_the_file_and_says_both(self):
        with self.assertRaises(ToolError) as ctx:
            self.run_download(expect_sha256="0" * 64)
        message = str(ctx.exception)
        self.assertIn("البصمة", message)
        self.assertIn("اتمسح", message)
        self.assertFalse((self.root / "ws" / "f.bin").exists())

    def test_wrong_size_removes_the_file(self):
        with self.assertRaises(ToolError) as ctx:
            self.run_download(expect_bytes=5)
        self.assertIn("الحجم", str(ctx.exception))
        self.assertFalse((self.root / "ws" / "f.bin").exists())

    def test_no_expectation_still_reports_the_hash(self):
        out = self.run_download()
        self.assertIn(hashlib.sha256(self.body).hexdigest(), out)
        self.assertNotIn("اتحقق", out)


if __name__ == "__main__":
    unittest.main()
