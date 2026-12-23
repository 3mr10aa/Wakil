"""v1.0.5 regression: phone-pairing LAN toggle in Settings.

Real-device gap: Settings had no LAN toggle, server stayed on loopback
127.0.0.1:8765, Android pairing to the LAN IP failed "can't reach agent".
"""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from agent import lan, wizard
from agent.auth import Auth
from agent.config import Config
from agent.server import UI, make_handler, make_server

ROOT = Path(__file__).resolve().parents[1]
BASE_CONFIG = (
    '[agent]\nhost = "127.0.0.1"\nport = 8765\ninsecure_lan = false\n\n'
    '[[providers]]\nname = "ollama"\nkind = "ollama"\n'
    'base_url = "http://localhost:11434/v1"\nmodel = "qwen2.5:3b"\n')


def stub_agent(tmp: str, config_path: Path, **overrides):
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.config_path = str(config_path)
    for key, value in overrides.items():
        setattr(cfg, key, value)
    return SimpleNamespace(
        cfg=cfg, auth=Auth(cfg.data_dir / "auth.db"),
        router=SimpleNamespace(last_used="mock", health_snapshot=lambda: {}),
        tools=SimpleNamespace(specs=lambda: {}, capability_status=lambda: {}),
        memory=SimpleNamespace(due_reminders=lambda: [],
                               list_conversations=lambda: [],
                               all_facts=lambda: [], contradictions=lambda: [],
                               list_tasks=lambda: []),
        scheduler=SimpleNamespace(drain_notifications=lambda: [],
                                  acknowledge_notifications=lambda ids: len(ids),
                                  daily_briefing=lambda: "briefing"),
        actions=SimpleNamespace(pending_approvals=lambda: [],
                                pending_grouped=lambda: [], trace=lambda: []),
        planner=SimpleNamespace(list_runs=lambda: []),
        arena=SimpleNamespace(compare=lambda q: {"reply": "arena"}),
        jobs=SimpleNamespace(list=lambda: []),
        chat=lambda text, task="chat", **kw: {"reply": "أهلاً"},
        decide_approval=lambda i, ok: {"reply": "decided"},
        decide_batch=lambda ids, ok: {"reply": "batch"})


class LanLogicTests(unittest.TestCase):
    def test_detect_lan_ip_prefers_private_ipv4(self):
        self.assertEqual(
            lan.detect_lan_ip(connector=lambda: "192.168.1.10"), "192.168.1.10")

    def test_detect_lan_ip_falls_back_to_hostname(self):
        def boom():
            raise OSError("no route")
        self.assertEqual(
            lan.detect_lan_ip(connector=boom,
                              resolver=lambda: ["127.0.0.1", "10.0.0.5"]),
            "10.0.0.5")

    def test_detect_lan_ip_none_when_no_lan(self):
        self.assertIsNone(lan.detect_lan_ip(
            connector=lambda: "127.0.0.1", resolver=lambda: []))

    def test_lan_url_exact_phone_address(self):
        self.assertEqual(lan.lan_url(8765, ip="192.168.1.10"),
                         "http://192.168.1.10:8765")

    def test_toggle_persists_and_restores_loopback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text(BASE_CONFIG, encoding="utf-8")
            state = lan.apply_lan_setting(cfg_path, True)
            self.assertTrue(state["enabled"])
            text = cfg_path.read_text(encoding="utf-8")
            self.assertIn('host = "0.0.0.0"', text)
            self.assertIn("insecure_lan = true", text)
            # Provider block untouched by the patch.
            self.assertIn('model = "qwen2.5:3b"', text)
            state = lan.apply_lan_setting(cfg_path, False)
            self.assertFalse(state["enabled"])
            text = cfg_path.read_text(encoding="utf-8")
            self.assertIn('host = "127.0.0.1"', text)
            self.assertIn("insecure_lan = false", text)

    def test_loopback_default_unchanged(self):
        cfg = Config()
        self.assertEqual(cfg.host, "127.0.0.1")
        self.assertFalse(cfg.insecure_lan)
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "config.toml"
            self.assertFalse(lan.read_persisted_lan(missing)["enabled"])

    def test_wizard_checkbox_persists_same_keys(self):
        # First-run wizard and Settings must agree on host+insecure_lan.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "config.toml").write_text(BASE_CONFIG, encoding="utf-8")
            wizard.apply_wizard(root, {"lan_access": True})
            self.assertTrue(
                lan.read_persisted_lan(root / "config.toml")["enabled"])
            wizard.apply_wizard(root, {"lan_access": False})
            self.assertFalse(
                lan.read_persisted_lan(root / "config.toml")["enabled"])

    def test_bind_beyond_loopback_only_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text(BASE_CONFIG, encoding="utf-8")
            lan.apply_lan_setting(cfg_path, True)
            agent = stub_agent(tmp, cfg_path, host="0.0.0.0", port=0,
                               insecure_lan=True)
            server = make_server(agent.cfg, agent)
            try:
                self.assertEqual(server.server_address[0], "0.0.0.0")
            finally:
                server.server_close()
                agent.auth.close()
            # Same bind without the acknowledgment is still refused.
            agent = stub_agent(tmp, cfg_path, host="0.0.0.0", port=0,
                               insecure_lan=False)
            with self.assertRaises(ValueError):
                make_server(agent.cfg, agent)
            agent.auth.close()


class LanApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self._tmp.name) / "config.toml"
        self.cfg_path.write_text(BASE_CONFIG, encoding="utf-8")
        self.agent = stub_agent(self._tmp.name, self.cfg_path)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.agent))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.agent.auth.close()
        self._tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        payload = json.dumps(body) if body is not None else None
        hdrs = dict(headers or {})
        if payload is not None:
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        result = resp.status, dict(resp.getheaders()), data
        conn.close()
        return result

    def pair_web(self, role):
        code = self.agent.auth.new_pairing_code(role=role)
        status, headers, data = self.req(
            "POST", "/api/pair", {"code": code, "name": "web", "web": True})
        self.assertEqual(status, 200, data)
        return headers["Set-Cookie"].split(";")[0]

    def test_settings_lan_owner_only(self):
        cookie = self.pair_web("trusted")
        status, _, _ = self.req("GET", "/api/settings/lan",
                                headers={"Cookie": cookie})
        self.assertEqual(status, 403)
        status, _, _ = self.req(
            "POST", "/api/settings/lan", {"enabled": True, "confirm": True},
            headers={"Cookie": cookie})
        self.assertEqual(status, 403)

    def test_enable_requires_explicit_confirm(self):
        cookie = self.pair_web("owner")
        status, _, data = self.req(
            "POST", "/api/settings/lan", {"enabled": True},
            headers={"Cookie": cookie})
        self.assertEqual(status, 400, data)
        self.assertFalse(lan.read_persisted_lan(self.cfg_path)["enabled"])

    def test_toggle_persists_and_reports_restart_and_url(self):
        cookie = self.pair_web("owner")
        status, _, data = self.req("GET", "/api/settings/lan",
                                   headers={"Cookie": cookie})
        self.assertEqual(status, 200, data)
        before = json.loads(data)
        self.assertFalse(before["enabled"])
        self.assertFalse(before["active"])
        self.assertFalse(before["restart_required"])
        if before["lan_ip"]:
            self.assertEqual(before["lan_url"],
                             f"http://{before['lan_ip']}:8765")

        status, _, data = self.req(
            "POST", "/api/settings/lan", {"enabled": True, "confirm": True},
            headers={"Cookie": cookie})
        self.assertEqual(status, 200, data)
        after = json.loads(data)
        self.assertTrue(after["enabled"])
        self.assertFalse(after["active"])          # still bound loopback
        self.assertTrue(after["restart_required"])
        self.assertIn("Start-Agent.bat", after["message"])
        self.assertTrue(lan.read_persisted_lan(self.cfg_path)["enabled"])

        status, _, data = self.req(
            "POST", "/api/settings/lan", {"enabled": False},
            headers={"Cookie": cookie})
        self.assertEqual(status, 200, data)
        self.assertFalse(json.loads(data)["enabled"])
        self.assertFalse(lan.read_persisted_lan(self.cfg_path)["enabled"])

    def test_pairing_code_generated_in_settings(self):
        cookie = self.pair_web("owner")
        status, _, data = self.req(
            "POST", "/api/settings/pairing-code", {},
            headers={"Cookie": cookie})
        self.assertEqual(status, 200, data)
        body = json.loads(data)
        self.assertRegex(body["code"], r"^\d{6}$")
        self.assertEqual(body["ttl_seconds"], 600)
        self.assertFalse(body["active"])
        self.assertIn("الشبكة المحلية", body["warning"])
        # The minted code actually pairs a phone (trusted role).
        status, _, data = self.req(
            "POST", "/api/pair", {"code": body["code"], "name": "android"})
        self.assertEqual(status, 200, data)
        self.assertEqual(json.loads(data)["role"], "trusted")

    def test_settings_ui_has_lan_toggle_url_and_code(self):
        for needle in ("السماح للموبايل على الشبكة",
                       "العنوان اللي تكتبه في",
                       "كود اقتران الموبايل", "تحذير أمان",
                       "/api/settings/lan", "/api/settings/pairing-code",
                       "insecure_lan"):
            self.assertIn(needle, UI)


if __name__ == "__main__":
    unittest.main()
