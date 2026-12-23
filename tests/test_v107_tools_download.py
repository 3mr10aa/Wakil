"""v1.0.7: download_file and prepare_files against real inputs."""
from __future__ import annotations

import hashlib
import http.server
import io
import json
import socket
import tempfile
import threading
import unittest
import urllib.request
import zipfile
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.tools import ToolError

PAYLOAD = b"Wakil real download test\n" + bytes(range(256)) * 40


def serve(payload=PAYLOAD, name="file.bin", content_type="application/octet-stream"):
    class H(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path == "/big":
                body = b"x" * (3 * 1024 * 1024)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, srv.server_address[1]


def make_agent(tmp, private=False):
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.allow_private_network_access = private
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return cfg, Agent(cfg, router=Router(cfg, transport=lambda p, m, s: "تمام"))


class DownloadTests(unittest.TestCase):
    def test_downloads_a_real_file_with_hash_and_name(self):
        srv, port = serve()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg, agent = make_agent(tmp, private=True)
                try:
                    out = agent.tools.download_file(
                        f"http://127.0.0.1:{port}/thing")
                    self.assertIn("اتنزّل", out)
                    target = Path(tmp) / "ws" / "file.bin"
                    self.assertTrue(target.is_file())
                    self.assertEqual(target.read_bytes(), PAYLOAD)
                    self.assertIn(hashlib.sha256(PAYLOAD).hexdigest(), out)
                    self.assertIn(str(len(PAYLOAD)), out)
                finally:
                    agent.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_explicit_path_is_honoured_and_stays_in_workspace(self):
        srv, port = serve()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg, agent = make_agent(tmp, private=True)
                try:
                    agent.tools.download_file(f"http://127.0.0.1:{port}/x",
                                              path="sub/out.bin")
                    self.assertTrue((Path(tmp) / "ws" / "sub" / "out.bin").is_file())
                    with self.assertRaises(ToolError):
                        agent.tools.download_file(f"http://127.0.0.1:{port}/x",
                                                  path="../escape.bin")
                finally:
                    agent.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_private_addresses_are_refused_by_default(self):
        srv, port = serve()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg, agent = make_agent(tmp, private=False)
                try:
                    with self.assertRaises(ToolError):
                        agent.tools.download_file(f"http://127.0.0.1:{port}/x")
                    self.assertFalse((Path(tmp) / "ws" / "file.bin").exists())
                finally:
                    agent.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_size_cap_is_enforced_while_reading(self):
        srv, port = serve()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg, agent = make_agent(tmp, private=True)
                try:
                    with self.assertRaises(ToolError):
                        agent.tools.download_file(f"http://127.0.0.1:{port}/big",
                                                  max_mb=1)
                    leftovers = list((Path(tmp) / "ws").glob("*.part"))
                    self.assertEqual(leftovers, [])
                finally:
                    agent.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_overwrite_needs_approval_and_read_only_is_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, agent = make_agent(tmp)
            try:
                specs = agent.tools.specs()
                self.assertFalse(specs["download_file"]["read_only"])
                self.assertEqual(specs["download_file"]["approval"], "conditional")
                self.assertFalse(agent.tools.requires_approval(
                    "download_file", {"url": "https://x.test/a", "path": "new.bin"}))
                (Path(tmp) / "ws" / "exists.bin").write_bytes(b"x")
                self.assertTrue(agent.tools.requires_approval(
                    "download_file", {"url": "https://x.test/a",
                                      "path": "exists.bin"}))
            finally:
                agent.close()


class PrepareTests(unittest.TestCase):
    def _files(self, tmp):
        ws = Path(tmp) / "ws"
        ws.mkdir(parents=True, exist_ok=True)
        (ws / "a.txt").write_text("أول ملف\n", encoding="utf-8")
        (ws / "b.txt").write_text("تاني ملف\n", encoding="utf-8")
        (ws / "c.bin").write_bytes(b"\x00\x01\x02")
        return ws

    def test_zip_is_a_real_archive_with_the_real_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = self._files(tmp)
            cfg, agent = make_agent(tmp)
            try:
                out = agent.tools.prepare_files("zip", ["a.txt", "b.txt", "c.bin"],
                                                "bundle.zip")
                target = ws / "bundle.zip"
                self.assertTrue(target.is_file())
                self.assertIn("sha256", out)
                with zipfile.ZipFile(target) as zf:
                    self.assertEqual(sorted(zf.namelist()),
                                     ["a.txt", "b.txt", "c.bin"])
                    self.assertEqual(zf.read("c.bin"), b"\x00\x01\x02")
            finally:
                agent.close()

    def test_merge_text_concatenates_with_headers(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = self._files(tmp)
            cfg, agent = make_agent(tmp)
            try:
                agent.tools.prepare_files("merge_text", ["a.txt", "b.txt"],
                                          "all.txt")
                body = (ws / "all.txt").read_text(encoding="utf-8")
                self.assertIn("===== a.txt =====", body)
                self.assertIn("تاني ملف", body)
            finally:
                agent.close()

    def test_unknown_mode_and_missing_file_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._files(tmp)
            cfg, agent = make_agent(tmp)
            try:
                with self.assertRaises(ToolError):
                    agent.tools.prepare_files("pdf", ["a.txt"], "x.pdf")
                with self.assertRaises(ToolError):
                    agent.tools.prepare_files("zip", ["nope.txt"], "x.zip")
                with self.assertRaises(ToolError):
                    agent.tools.prepare_files("zip", [], "x.zip")
            finally:
                agent.close()

    def test_inputs_outside_workspace_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._files(tmp)
            cfg, agent = make_agent(tmp)
            try:
                with self.assertRaises(ToolError):
                    agent.tools.prepare_files("zip", ["../../etc/passwd"], "x.zip")
            finally:
                agent.close()


class FrameLoggingTests(unittest.TestCase):
    def test_tool_runs_are_logged_in_the_frame_with_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            ws.mkdir(parents=True, exist_ok=True)
            (ws / "a.txt").write_text("محتوى", encoding="utf-8")
            replies = iter([
                {"content": "", "tool_calls": [{
                    "id": "c1", "type": "function",
                    "function": {"name": "calculator",
                                 "arguments": "{\"expression\": \"3*7\"}"}}]},
                {"content": "جهزت الملف", "tool_calls": []},
            ])
            cfg, _ = make_agent(tmp)
            agent = Agent(cfg, router=Router(cfg, transport=lambda p, m, s: next(replies)))
            try:
                fid = agent.frames.open("جهّز الملفات")
                out = agent.chat("جهّز a.txt في zip", frame_id=fid)
                self.assertIn("جهزت", out["reply"])
                events = agent.frames.get(fid)["events"]
                tool_events = [e for e in events if e["kind"] == "tool"]
                self.assertTrue(tool_events)
                self.assertIn("calculator", tool_events[-1]["summary"])
                self.assertIn("21", tool_events[-1]["evidence"])
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
