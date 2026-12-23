"""The model engine lives inside the app folder (v1.0.16).

What would go wrong without these tests:
- The engine stays a separate program on PATH, so "one app, one folder" is
  only true until someone checks what the chat is actually talking to.
- Models download into the user's global Ollama folder, so the app's data is
  no longer inside its own folder and a backup misses every model.
- A missing engine crashes the window instead of saying so by name.
"""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent import engine as engine_mod
from agent import models_catalog


class VersionHandler(BaseHTTPRequestHandler):
    """Answers like the engine, but only once the fake binary has run."""

    marker: Path | None = None

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.marker is None or not self.marker.exists():
            self.send_response(503)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = json.dumps({"version": "9.9.9"}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def fake_engine(directory: Path, name: str) -> Path:
    """A stand-in binary that records its environment and stays alive."""
    path = directory / name
    script = (
        "#!/bin/sh\n"
        f'printf "OLLAMA_MODELS=%s\\nPWD=%s\\n" "$OLLAMA_MODELS" "$PWD" > "{directory}/env.txt"\n'
        f'touch "{directory}/started"\n'
        "sleep 30\n"
    )
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return path


@unittest.skipIf(os.name == "nt", "fake engine uses a shell script")
class EngineInsideTheFolder(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        engine_mod.engine_dir(self.root).mkdir(parents=True)
        VersionHandler.marker = engine_mod.engine_dir(self.root) / "started"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), VersionHandler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def make(self, base_url=None):
        return engine_mod.Engine(self.root,
                                 base_url=base_url or f"http://127.0.0.1:{self.port}")

    def test_bundled_engine_wins_over_one_on_path(self):
        bundled = fake_engine(engine_mod.engine_dir(self.root), "ollama")
        other = self.root / "other"
        other.mkdir()
        fake_engine(other, "ollama")
        found = engine_mod.find_binary(self.root, {"PATH": str(other)})
        self.assertEqual(found, bundled)

    def test_no_engine_anywhere_is_reported_by_name(self):
        engine = self.make(base_url="http://127.0.0.1:1")
        self.assertIsNone(engine.binary())
        result = engine.start(timeout=2)
        self.assertFalse(result["started"])
        self.assertEqual(result["reason"], "no_engine")
        self.assertIn("engine", result["message"])

    def test_models_are_kept_inside_the_app_folder(self):
        fake_engine(engine_mod.engine_dir(self.root), "ollama")
        engine = self.make()
        result = engine.start(timeout=10)
        self.assertTrue(result["started"], result)
        self.assertTrue(result["bundled"])
        env_file = engine_mod.engine_dir(self.root) / "env.txt"
        for _ in range(50):
            if env_file.exists() and env_file.stat().st_size:
                break
            threading.Event().wait(0.05)
        text = env_file.read_text(encoding="utf-8")
        models = str(engine_mod.models_dir(self.root))
        self.assertIn(f"OLLAMA_MODELS={models}", text)
        self.assertTrue(engine_mod.models_dir(self.root).is_dir())
        self.assertTrue(engine.stop())
        self.assertFalse(engine.stop())

    def test_status_says_running_only_when_the_endpoint_answers(self):
        engine = self.make()
        self.assertFalse(engine.running())
        self.assertIsNone(engine.version())
        VersionHandler.marker.touch()
        self.assertTrue(engine.running())
        self.assertEqual(engine.version(), "9.9.9")

    def test_models_status_reports_the_engine_and_its_folder(self):
        from agent.config import Config
        cfg = Config()
        cfg.data_dir = self.root / "data"
        fake_engine(engine_mod.engine_dir(self.root), "ollama")
        # مجلد الحزمة في الاختبار = مجلد مؤقت، مش كود الشغل
        from agent.config import Config as CfgClass
        original = CfgClass.__dict__["package_root"]      # staticmethod object
        CfgClass.package_root = staticmethod(lambda: self.root)
        try:
            status = models_catalog.models_status(cfg, fetch=lambda url: {"models": []})
        finally:
            CfgClass.package_root = original
        self.assertTrue(status["engine_bundled"])
        self.assertEqual(status["models_dir"], str(engine_mod.models_dir(self.root)))
        self.assertTrue(status["engine_binary"].endswith("ollama"))

    def test_pull_uses_the_bundled_binary(self):
        bundled = fake_engine(engine_mod.engine_dir(self.root), "ollama")
        name = models_catalog.CATALOG[0]["name"]
        self.assertEqual(models_catalog.pull_command(name, root=self.root)[0],
                         str(bundled))


if __name__ == "__main__":
    unittest.main()
