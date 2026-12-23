"""0.0.1 — (أ-2) شاشة الحالة بتحمل الهوية والموارد والنماذج والمهارات وحالة القدرات.

بديل تست `self_model` اللي كان بيتخطى: بدل ما نستورد وحدة مش في شجرتنا،
بنسأل السيرفر الحقيقي ونقيس اللي بيوصل للشاشة فعلًا — ونتأكد إن مفيش سر
ولا مسار مطلق جوّاه.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from agent import __version__
from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.server import make_handler


class StatusPayloadTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        for name in ("data", "ws", "skills"):
            (self.root / name).mkdir(parents=True, exist_ok=True)
        (self.root / "skills" / "demo.md").write_text(
            "---\nname: demo\ndescription: مهارة تجريبية\ntools: [read_file]\n---\nنص\n",
            encoding="utf-8")
        cfg = Config(data_dir=self.root / "data", workspace_dirs=[self.root / "ws"])
        cfg.config_path = str(self.root / "config.toml")
        cfg.skills_dir = str(self.root / "skills")
        cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
        cfg.resolve_paths()
        self.agent = Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))
        self.addCleanup(self.agent.close)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.agent))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        code = self.agent.auth.new_pairing_code(role="owner")
        status, headers, _ = self.req("POST", "/api/pair",
                                      {"code": code, "name": "web", "web": True})
        self.assertEqual(status, 200)
        self.cookie = headers["Set-Cookie"].split(";")[0]

    def req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        payload = json.dumps(body) if body is not None else None
        headers = {"Cookie": getattr(self, "cookie", "")}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, dict(resp.getheaders()), json.loads(data or b"{}")

    def status(self) -> dict:
        code, _h, body = self.req("GET", "/api/status")
        self.assertEqual(code, 200, body)
        return body

    def test_identity_is_the_running_version_and_role(self):
        body = self.status()
        self.assertEqual(body["identity"]["version"], __version__)
        self.assertEqual(body["identity"]["role"], "owner")
        self.assertTrue(body["identity"]["name"])

    def test_resources_are_numbers_not_paths(self):
        body = self.status()
        res = body["resources"]
        self.assertIsInstance(res["facts"], int)
        self.assertIsInstance(res["devices"], int)
        self.assertIsInstance(res["workspace_dirs"], int)
        self.assertNotIn("archive_dir", res)

    def test_models_and_skills_are_listed(self):
        body = self.status()
        self.assertTrue(body["providers"], "مفيش نماذج في الحالة")
        names = [s["name"] for s in body["skills"]]
        self.assertIn("demo", names)
        self.assertTrue(body["capabilities"], "مفيش حالة قدرات")

    def test_no_secret_and_no_absolute_path_leaks(self):
        os.environ["AGENT_EMAIL_PASSWORD"] = "sup3r-s3cret-value"
        os.environ["AGENT_API_KEY"] = "sk-live-should-never-appear"
        self.addCleanup(os.environ.pop, "AGENT_EMAIL_PASSWORD", None)
        self.addCleanup(os.environ.pop, "AGENT_API_KEY", None)
        raw = json.dumps(self.status(), ensure_ascii=False)
        self.assertNotIn("sup3r-s3cret-value", raw)
        self.assertNotIn("sk-live-should-never-appear", raw)
        self.assertNotIn(str(self.root), raw, "مسار مطلق ظاهر في الحالة")
        self.assertNotIn("/tmp/", raw)


if __name__ == "__main__":
    unittest.main()
