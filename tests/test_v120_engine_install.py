"""The 1.8 GB engine arrives after the window, and resumes (v1.0.16).

What goes wrong without these:
- The download blocks the window, so he stares at nothing on first run.
- A dropped connection restarts 1.8 GB from zero.
- A server that ignores Range makes the download append to a partial file and
  produce a corrupt archive that looks complete.
"""
from __future__ import annotations

import io
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent import engine_install as ei
from agent.engine import engine_dir


def make_zip(path: Path, *, nested: bool = False) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        prefix = "inner/" if nested else ""
        # both names so the test means the same thing on Windows and Linux
        for name in ("ollama.exe", "ollama"):
            bundle.writestr(prefix + name, b"MZ fake engine")
        bundle.writestr("lib/ggml.dll", b"x")
    data = buffer.getvalue()
    path.write_bytes(data)
    return data


class RangeHandler(BaseHTTPRequestHandler):
    payload = b""
    honour_range = True
    seen: list = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        RangeHandler.seen.append(self.headers.get("Range"))
        data = RangeHandler.payload
        start = 0
        header = self.headers.get("Range")
        if header and RangeHandler.honour_range:
            start = int(header.split("=")[1].split("-")[0])
            body = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
        else:
            body = data
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Installer(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        RangeHandler.seen = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.port}/engine.zip"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self._tmp.cleanup()

    def test_start_returns_before_the_download_finishes(self):
        RangeHandler.payload = make_zip(self.root / "src.zip")
        installer = ei.EngineInstaller(self.root, url=self.url)
        first = installer.start()
        self.assertIn(first["phase"], (ei.DOWNLOADING, ei.READY))
        self.assertTrue(first["running"] or first["phase"] == ei.READY)
        done = installer.wait(30)
        self.assertEqual(done["phase"], ei.READY, done)
        self.assertTrue(done["installed"])
        self.assertTrue((engine_dir(self.root) / "models").is_dir())

    def test_a_partial_file_resumes_with_a_range_request(self):
        payload = make_zip(self.root / "src.zip")
        RangeHandler.payload = payload
        installer = ei.EngineInstaller(self.root, url=self.url)
        installer.partial.parent.mkdir(parents=True, exist_ok=True)
        installer.partial.write_bytes(payload[:100])
        installer.start()
        done = installer.wait(30)
        self.assertEqual(done["phase"], ei.READY, done)
        self.assertTrue(any(h == "bytes=100-" for h in RangeHandler.seen),
                        RangeHandler.seen)

    def test_a_server_that_ignores_range_starts_over_instead_of_corrupting(self):
        payload = make_zip(self.root / "src.zip")
        RangeHandler.payload = payload
        RangeHandler.honour_range = False
        installer = ei.EngineInstaller(self.root, url=self.url)
        installer.partial.parent.mkdir(parents=True, exist_ok=True)
        installer.partial.write_bytes(b"garbage" * 20)
        installer.start()
        done = installer.wait(30)
        self.assertEqual(done["phase"], ei.READY, done)
        self.assertFalse(done["resumable"])
        # what landed is the real archive's contents, not garbage + full
        extracted = engine_dir(self.root) / "ollama.exe"
        self.assertTrue(extracted.is_file())
        self.assertEqual(extracted.read_bytes(), b"MZ fake engine")
        self.assertFalse(installer.partial.exists(), "الملف الناقص ما اتمسحش")

    def test_a_nested_archive_still_puts_the_binary_where_the_engine_expects(self):
        RangeHandler.payload = make_zip(self.root / "src.zip", nested=True)
        installer = ei.EngineInstaller(self.root, url=self.url)
        installer.start()
        done = installer.wait(30)
        self.assertEqual(done["phase"], ei.READY, done)
        self.assertTrue((engine_dir(self.root) / "ollama.exe").is_file())

    def test_an_unreachable_url_fails_with_a_message_not_a_crash(self):
        installer = ei.EngineInstaller(self.root, url="http://127.0.0.1:1/x.zip")
        installer.start()
        done = installer.wait(30)
        self.assertEqual(done["phase"], ei.FAILED)
        self.assertTrue(done["message"])
        self.assertFalse(done["installed"])


if __name__ == "__main__":
    unittest.main()
