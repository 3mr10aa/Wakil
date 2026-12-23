"""v1.0.7: a failed turn must leave a record and a machine-readable reason.

The Android client replaces send failures with one calm sentence; that is fine
for the conversation and useless for diagnosis. These tests pin the other half.
"""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent import diagnostics
from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.server import make_handler


def cfg_for(tmp, base_url="http://127.0.0.1:1/v1", timeout=2.0):
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("ollama", base_url, "qwen2.5:3b",
                                 kind="ollama", timeout=timeout)]
    cfg.routes = {"chat": "ollama"}
    return cfg


class Always400(BaseHTTPRequestHandler):
    body = {"error": "Value looks like object, but can't find closing '}' symbol"}

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        payload = json.dumps(self.body).encode()
        self.send_response(400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class FailureRecordTests(unittest.TestCase):
    def test_http_400_is_recorded_with_status_and_body(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), Always400)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = cfg_for(tmp, f"http://127.0.0.1:{server.server_address[1]}/v1")
                agent = Agent(cfg, router=Router(cfg))
                try:
                    out = agent.chat("إيه الأخبار")
                finally:
                    agent.close()
                failure = out.get("failure")
                self.assertIsNotNone(failure, out)
                self.assertEqual(failure["kind"], "provider_http")
                self.assertEqual(failure["status"], 400)
                self.assertIn("looks like object", failure["detail"])
                self.assertTrue(Path(failure["log"]).is_file())
                lines = diagnostics.last_errors(cfg, limit=5)
                self.assertTrue(lines)
                self.assertEqual(lines[-1]["status"], 400)
                self.assertIn("looks like object", lines[-1]["detail"])
                # the calm reply still names the real cause to the user
                self.assertIn("HTTP 400", out["reply"])
        finally:
            server.shutdown()
            server.server_close()

    def test_connection_failure_is_a_different_kind(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_for(tmp)
            agent = Agent(cfg, router=Router(cfg))
            try:
                out = agent.chat("سلام")
            finally:
                agent.close()
            failure = out["failure"]
            self.assertEqual(failure["kind"], "provider_connection")
            self.assertEqual(failure["status"], 0)
            # 0.0.1: one Arabic sentence that points at the app's own repair.
            # 0.0.4: باسم المزوّد وعنوانه ونوع الفشل، ومن غير أي اسم محرك ثابت.
            self.assertIn("127.0.0.1:1", out["reply"])
            self.assertIn("رفض الاتصال", out["reply"])
            self.assertNotIn("Ollama", out["reply"])

    def test_secrets_never_reach_the_log(self):
        class Leaky(Always400):
            body = {"error": "bad key sk-live-SECRET12345 rejected"}

        server = ThreadingHTTPServer(("127.0.0.1", 0), Leaky)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = cfg_for(tmp, f"http://127.0.0.1:{server.server_address[1]}/v1")
                agent = Agent(cfg, router=Router(cfg))
                try:
                    agent.chat("x")
                finally:
                    agent.close()
                raw = diagnostics.errors_path(cfg).read_text(encoding="utf-8")
                self.assertNotIn("SECRET12345", raw)
        finally:
            server.shutdown()
            server.server_close()

    def test_log_rotation_caps_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_for(tmp)
            path = diagnostics.errors_path(cfg)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x" * (6 * 1024 * 1024), encoding="utf-8")
            diagnostics.record(cfg, "test", detail="after rotation")
            self.assertTrue(path.with_suffix(".1.jsonl").exists())
            self.assertLess(path.stat().st_size, 6 * 1024 * 1024)


class HealthTests(unittest.TestCase):
    def test_health_names_the_build_and_the_error_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = cfg_for(tmp)
            agent = Agent(cfg, router=Router(cfg))
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(agent))
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                code = agent.auth.new_pairing_code(role="trusted")
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("POST", "/api/pair",
                             body=json.dumps({"code": code, "name": "android"}),
                             headers={"Content-Type": "application/json"})
                token = json.loads(conn.getresponse().read())["token"]
                conn.close()
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                conn.request("GET", "/api/health",
                             headers={"Authorization": f"Bearer {token}"})
                resp = conn.getresponse()
                body = json.loads(resp.read())
                conn.close()
                self.assertEqual(resp.status, 200)
                from agent import __version__ as pkg_version
                # الإصدار بيتقرا من الحزمة نفسها، مش رقم مكتوب بخط اليد
                # في مكانين — ده اللي خلّى 1.0.8 و1.0.9 يعدّوا بصمت.
                self.assertEqual(body["version"], pkg_version)
                self.assertTrue(body["capabilities"]["ollama_native_tool_messages"])
                self.assertTrue(body["capabilities"]["attachment_upload"])
                self.assertIn("errors-", body["logs"]["errors"])
            finally:
                server.shutdown()
                server.server_close()
                agent.close()


class ChatApiTests(unittest.TestCase):
    def test_chat_response_carries_the_failure_object(self):
        server400 = ThreadingHTTPServer(("127.0.0.1", 0), Always400)
        threading.Thread(target=server400.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = cfg_for(tmp, f"http://127.0.0.1:{server400.server_address[1]}/v1")
                agent = Agent(cfg, router=Router(cfg))
                srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(agent))
                port = srv.server_address[1]
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                try:
                    code = agent.auth.new_pairing_code(role="trusted")
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                    conn.request("POST", "/api/pair",
                                 body=json.dumps({"code": code, "name": "android"}),
                                 headers={"Content-Type": "application/json"})
                    token = json.loads(conn.getresponse().read())["token"]
                    conn.close()
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
                    conn.request("POST", "/api/chat",
                                 body=json.dumps({"message": "إيه الأخبار"}),
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {token}"})
                    resp = conn.getresponse()
                    body = json.loads(resp.read())
                    conn.close()
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(body["failure"]["status"], 400)
                    self.assertIn("log", body["failure"])
                finally:
                    srv.shutdown()
                    srv.server_close()
                    agent.close()
        finally:
            server400.shutdown()
            server400.server_close()


if __name__ == "__main__":
    unittest.main()
