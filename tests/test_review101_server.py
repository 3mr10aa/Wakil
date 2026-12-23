"""Review 1.0.1 Phase 0: session-cookie auth, strict CSP, no localhost
bypass by default, device roles/scopes, Host/Origin/content-type guards,
rate limiting, and TLS bind rules (server/auth/config/wizard only)."""
from __future__ import annotations

import http.client
import json
import re
import shutil
import sqlite3
import ssl
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from agent import wizard
from agent.auth import Auth
from agent.config import Config
from agent.server import make_handler, make_server

ROOT = Path(__file__).resolve().parents[1]


def stub_agent(tmp: str, **cfg_overrides):
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    for key, value in cfg_overrides.items():
        setattr(cfg, key, value)
    agent = SimpleNamespace(
        cfg=cfg,
        auth=Auth(cfg.data_dir / "auth.db"),
        router=SimpleNamespace(last_used="mock",
                               health_snapshot=lambda: {}),
        tools=SimpleNamespace(specs=lambda: {},
                              capability_status=lambda: {}),
        memory=SimpleNamespace(due_reminders=lambda: [],
                               list_conversations=lambda: [],
                               create_conversation=lambda title="x": 1,
                               delete_conversation=lambda cid: True,
                               all_facts=lambda: [], contradictions=lambda: [],
                               list_tasks=lambda: []),
        scheduler=SimpleNamespace(
            drain_notifications=lambda: [],
            acknowledge_notifications=lambda ids: len(ids),
            daily_briefing=lambda: "briefing"),
        actions=SimpleNamespace(pending_approvals=lambda: [],
                                pending_grouped=lambda: [], trace=lambda: []),
        planner=SimpleNamespace(list_runs=lambda: [],
                                run_goal=lambda goal: {"reply": "goal"},
                                resume_goal=lambda run_id: {"reply": "resumed"}),
        arena=SimpleNamespace(compare=lambda q: {"reply": "arena"}),
        jobs=SimpleNamespace(list=lambda: []),
        chat=lambda text, task="chat", **kw: {"reply": "أهلاً", "conversation_id": kw.get("conversation_id") or 1},
        decide_approval=lambda i, ok: {"reply": "decided"},
        decide_batch=lambda ids, ok: {"reply": "batch"},
    )
    return agent


class ServerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.agent = stub_agent(self._tmp.name)
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.agent))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.agent.auth.close()
        self._tmp.cleanup()

    def req(self, method, path, body=None, headers=None, raw_headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        payload = None
        hdrs = dict(headers or {})
        if body is not None:
            payload = body if isinstance(body, (bytes, str)) \
                else json.dumps(body)
            hdrs.setdefault("Content-Type", "application/json")
        if raw_headers is not None:
            conn.putrequest(method, path, skip_host=True,
                            skip_accept_encoding=True)
            for k, v in raw_headers.items():
                conn.putheader(k, v)
            if payload is not None:
                data = payload.encode() if isinstance(payload, str) else payload
                conn.putheader("Content-Length", str(len(data)))
                conn.endheaders(data)
            else:
                conn.endheaders()
        else:
            conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        result = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return result

    def pair_web(self, role="trusted"):
        code = self.agent.auth.new_pairing_code(role=role)
        status, headers, data = self.req(
            "POST", "/api/pair", {"code": code, "name": "web", "web": True})
        self.assertEqual(status, 200, data)
        cookie = headers.get("Set-Cookie", "")
        return cookie, json.loads(data)

    def pair_token(self, role="trusted"):
        code = self.agent.auth.new_pairing_code(role=role)
        status, headers, data = self.req(
            "POST", "/api/pair", {"code": code, "name": "android"})
        self.assertEqual(status, 200, data)
        return headers, json.loads(data)


class SessionCookieTests(ServerCase):
    def test_web_pairing_sets_httponly_cookie_and_never_returns_token(self):
        cookie, body = self.pair_web()
        self.assertNotIn("token", body)
        self.assertEqual(body["role"], "trusted")  # pairing default
        self.assertIn("wakili_session=", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertIn("Path=/", cookie)
        self.assertIn("Max-Age=43200", cookie)  # 12h session
        self.assertNotIn("Secure", cookie)  # plain HTTP loopback
        pair = cookie.split(";")[0]
        status, _, data = self.req("GET", "/api/status",
                                   headers={"Cookie": pair})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["role"], "trusted")
        status, _, data = self.req("POST", "/api/chat", {"message": "سلام"},
                                   headers={"Cookie": pair})
        self.assertEqual(status, 200, data)

    def test_session_stored_hashed_and_logout_revokes(self):
        cookie, _ = self.pair_web()
        pair = cookie.split(";")[0]
        raw = pair.split("=", 1)[1]
        rows = self.agent.auth.db.execute(
            "SELECT session_hash FROM sessions").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotEqual(rows[0][0], raw)
        self.assertNotIn(raw, rows[0][0])
        status, headers, _ = self.req("POST", "/api/logout", {},
                                      headers={"Cookie": pair})
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", headers.get("Set-Cookie", ""))
        status, _, _ = self.req("GET", "/api/status",
                                headers={"Cookie": pair})
        self.assertEqual(status, 401)  # revoked server-side, not just cleared

    def test_android_bearer_token_flow_unchanged(self):
        headers, body = self.pair_token()
        self.assertTrue(body["token"])
        self.assertNotIn("Set-Cookie", headers)
        status, _, _ = self.req(
            "GET", "/api/status",
            headers={"Authorization": "Bearer " + body["token"]})
        self.assertEqual(status, 200)

    def test_login_exchanges_device_token_for_session(self):
        _, body = self.pair_token()
        status, headers, data = self.req(
            "POST", "/api/login", {},
            headers={"Authorization": "Bearer " + body["token"]})
        self.assertEqual(status, 200, data)
        self.assertIn("HttpOnly", headers.get("Set-Cookie", ""))
        status, _, _ = self.req("POST", "/api/login", {"token": "wrong"})
        self.assertEqual(status, 401)

    def test_localhost_bypass_off_by_default(self):
        self.assertFalse(Config().allow_localhost)
        status, _, _ = self.req("GET", "/api/status")
        self.assertEqual(status, 401)
        status, _, _ = self.req("POST", "/api/chat", {"message": "سلام"})
        self.assertEqual(status, 401)

    def test_localhost_bypass_only_with_explicit_dev_opt_in(self):
        self.agent.cfg.allow_localhost = True
        # Handler reads cfg live; a fresh handler is not required.
        status, _, data = self.req("GET", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["via"], "localhost-dev")


class CspAndUiTests(ServerCase):
    def test_strict_csp_nonce_and_no_token_in_served_js(self):
        status, headers, data = self.req("GET", "/")
        self.assertEqual(status, 200)
        csp = headers.get("Content-Security-Policy", "")
        self.assertNotIn("unsafe-inline", csp)
        match = re.search(r"script-src 'nonce-([^']+)'", csp)
        self.assertIsNotNone(match, csp)
        nonce = match.group(1)
        self.assertIn(f"style-src 'nonce-{nonce}'", csp)
        html = data.decode("utf-8")
        self.assertIn(f'<script nonce="{nonce}">', html)
        self.assertIn(f'<style nonce="{nonce}">', html)
        self.assertNotIn("__CSP_NONCE__", html)
        # JS never reads/stores a credential; only legacy cleanup remains.
        self.assertNotIn('getItem("agent_token")', html)
        self.assertNotIn('setItem("agent_token"', html)
        self.assertNotIn("Authorization", html)
        self.assertNotIn("Bearer", html)
        self.assertIn('localStorage.removeItem("agent_token")', html)
        self.assertNotIn('style="', html)  # no inline style attributes
        # Nonce is per-response.
        _, headers2, _ = self.req("GET", "/")
        self.assertNotEqual(csp, headers2.get("Content-Security-Policy", ""))


class ScopeTests(ServerCase):
    def test_readonly_cannot_execute_approve_or_admin(self):
        cookie, body = self.pair_web(role="readonly")
        self.assertEqual(body["role"], "readonly")
        pair = {"Cookie": cookie.split(";")[0]}
        self.assertEqual(self.req("GET", "/api/status", headers=pair)[0], 200)
        self.assertEqual(self.req("GET", "/api/approvals", headers=pair)[0], 200)
        for method, path, payload in (
                ("POST", "/api/chat", {"message": "نفذ"}),
                ("POST", "/api/approve", {"id": 1, "approved": True}),
                ("POST", "/api/goal", {"goal": "هدف"}),
                ("GET", "/api/notifications", None),
                ("GET", "/api/devices", None),
                ("GET", "/api/settings", None)):
            status, _, data = self.req(method, path, payload, headers=pair)
            self.assertEqual(status, 403, (method, path, data))

    def test_trusted_cannot_manage_devices_settings_backup(self):
        _, body = self.pair_token(role="trusted")
        auth = {"Authorization": "Bearer " + body["token"]}
        self.assertEqual(
            self.req("POST", "/api/chat", {"message": "سلام"}, auth)[0], 200)
        for method, path, payload in (
                ("GET", "/api/devices", None),
                ("POST", "/api/revoke", {"device_id": 1}),
                ("POST", "/api/devices/role",
                 {"device_id": 1, "role": "owner"}),
                ("GET", "/api/settings", None),
                ("POST", "/api/backup", {})):
            status, _, data = self.req(method, path, payload, headers=auth)
            self.assertEqual(status, 403, (method, path, data))

    def test_owner_manages_devices_and_roles(self):
        _, trusted = self.pair_token(role="trusted")
        cookie, owner = self.pair_web(role="owner")
        pair = {"Cookie": cookie.split(";")[0]}
        status, _, data = self.req("GET", "/api/devices", headers=pair)
        self.assertEqual(status, 200)
        devices = json.loads(data)["devices"]
        self.assertEqual({d["role"] for d in devices}, {"trusted", "owner"})
        status, _, data = self.req(
            "POST", "/api/devices/role",
            {"device_id": trusted["device_id"], "role": "readonly"},
            headers=pair)
        self.assertEqual(status, 200, data)
        self.assertTrue(json.loads(data)["updated"])
        # Demoted device immediately loses execute rights.
        auth = {"Authorization": "Bearer " + trusted["token"]}
        self.assertEqual(
            self.req("POST", "/api/chat", {"message": "سلام"}, auth)[0], 403)
        # Owner cannot demote itself into lockout.
        status, _, _ = self.req(
            "POST", "/api/devices/role",
            {"device_id": owner["device_id"], "role": "trusted"},
            headers=pair)
        self.assertEqual(status, 400)
        # Revoke kills token and sessions.
        status, _, _ = self.req(
            "POST", "/api/revoke", {"device_id": trusted["device_id"]},
            headers=pair)
        self.assertEqual(status, 200)
        self.assertEqual(self.req("GET", "/api/status", headers=auth)[0], 401)

    def test_pairing_request_cannot_choose_owner_role(self):
        code = self.agent.auth.new_pairing_code()  # default trusted
        status, _, data = self.req(
            "POST", "/api/pair",
            {"code": code, "name": "x", "web": True, "role": "owner"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["role"], "trusted")


class GuardTests(ServerCase):
    def test_host_allowlist(self):
        status, _, _ = self.req(
            "GET", "/api/status",
            raw_headers={"Host": "evil.example.com"})
        self.assertEqual(status, 403)
        self.agent.cfg.allowed_hosts = ["myhost.ts.net"]
        status, _, _ = self.req(
            "GET", "/api/status", raw_headers={"Host": "myhost.ts.net:8765"})
        self.assertEqual(status, 401)  # host ok, auth still required
        status, _, _ = self.req(
            "GET", "/api/status", raw_headers={"Host": "192.168.1.20:8765"})
        self.assertEqual(status, 401)  # IP literal ok
        status, _, _ = self.req("GET", "/api/status", raw_headers={})
        self.assertEqual(status, 400)  # missing Host

    def test_origin_and_fetch_site_checks(self):
        cookie, _ = self.pair_web()
        pair = cookie.split(";")[0]
        status, _, _ = self.req(
            "POST", "/api/chat", {"message": "سلام"},
            headers={"Cookie": pair, "Origin": "https://evil.example.com"})
        self.assertEqual(status, 403)
        status, _, _ = self.req(
            "POST", "/api/chat", {"message": "سلام"},
            headers={"Cookie": pair,
                     "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 200)
        status, _, _ = self.req(
            "POST", "/api/chat", {"message": "سلام"},
            headers={"Cookie": pair, "Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)

    def test_json_content_type_and_transfer_encoding_enforced(self):
        cookie, _ = self.pair_web()
        pair = cookie.split(";")[0]
        status, _, _ = self.req(
            "POST", "/api/chat", "message=hi",
            headers={"Cookie": pair, "Content-Type": "text/plain"})
        self.assertEqual(status, 415)
        status, _, _ = self.req(
            "POST", "/api/chat", {"message": "سلام"},
            raw_headers={"Host": "127.0.0.1",
                         "Content-Type": "application/json",
                         "Cookie": pair,
                         "Transfer-Encoding": "chunked"})
        self.assertEqual(status, 400)

    def test_rate_limit(self):
        self.agent.cfg.rate_limit_per_minute = 5
        statuses = [self.req("GET", "/api/status")[0] for _ in range(7)]
        self.assertEqual(statuses[:5], [401] * 5)
        self.assertIn(429, statuses[5:])


class AuthUnitTests(unittest.TestCase):
    def test_migration_existing_devices_become_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "auth.db"
            db = sqlite3.connect(path)
            db.executescript("""
            CREATE TABLE devices(id INTEGER PRIMARY KEY, name TEXT NOT NULL,
              token_hash TEXT NOT NULL, created_at REAL NOT NULL,
              last_seen REAL, revoked INTEGER DEFAULT 0);
            CREATE TABLE pairing(code TEXT PRIMARY KEY,
              expires_at REAL NOT NULL, used INTEGER DEFAULT 0);
            """)
            import hashlib
            db.execute("INSERT INTO devices(name,token_hash,created_at)"
                       " VALUES (?,?,?)",
                       ("old-phone",
                        hashlib.sha256(b"old-token").hexdigest(), 1.0))
            db.commit()
            db.close()
            auth = Auth(path)
            device = auth.verify("old-token")
            self.assertEqual(device["role"], "trusted")  # not promoted
            self.assertNotIn("token_hash", device)
            auth.close()

    def test_session_expiry_and_device_revoke_kills_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth = Auth(Path(tmp) / "auth.db")
            result = auth.pair_device(auth.new_pairing_code(), "web")
            expired = auth.create_session(result["device_id"],
                                          ttl_seconds=-1)
            self.assertIsNone(auth.verify_session(expired))
            raw = auth.create_session(result["device_id"])
            self.assertIsNotNone(auth.verify_session(raw))
            auth.revoke(result["device_id"])
            self.assertIsNone(auth.verify_session(raw))
            auth.close()


class ConfigAndTlsTests(unittest.TestCase):
    def test_config_toml_defaults_are_safe(self):
        text = (ROOT / "config.toml").read_text(encoding="utf-8")
        self.assertIn("allow_localhost = false", text)
        self.assertIn("allowed_hosts = []", text)
        self.assertIn("insecure_lan = false", text)
        cfg = Config.load(ROOT / "config.toml")
        self.assertFalse(cfg.allow_localhost)
        self.assertFalse(cfg.insecure_lan)
        self.assertEqual(cfg.session_ttl_hours, 12)

    def test_non_loopback_bind_refused_without_tls_or_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = stub_agent(tmp, host="0.0.0.0", port=0)
            with self.assertRaises(ValueError):
                make_server(agent.cfg, agent)
            agent.cfg.insecure_lan = True
            server = make_server(agent.cfg, agent)
            server.server_close()
            agent.cfg.insecure_lan = False
            agent.cfg.tls_cert_file = "only-cert.pem"  # key missing
            with self.assertRaises(ValueError):
                make_server(agent.cfg, agent)
            agent.auth.close()

    @unittest.skipUnless(shutil.which("openssl"), "openssl not available")
    def test_https_cookie_is_secure_and_hsts_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert, key = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
            subprocess.run(
                ["openssl", "req", "-x509", "-newkey", "rsa:2048",
                 "-keyout", str(key), "-out", str(cert), "-days", "1",
                 "-nodes", "-subj", "/CN=localhost"],
                check=True, capture_output=True)
            agent = stub_agent(tmp, host="127.0.0.1", port=0,
                               tls_cert_file=str(cert),
                               tls_key_file=str(key))
            server = make_server(agent.cfg, agent)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                code = agent.auth.new_pairing_code()
                ctx = ssl._create_unverified_context()
                conn = http.client.HTTPSConnection(
                    "127.0.0.1", port, timeout=10, context=ctx)
                conn.request("POST", "/api/pair",
                             body=json.dumps({"code": code, "web": True}),
                             headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 200)
                cookie = resp.getheader("Set-Cookie") or ""
                self.assertIn("__Host-wakili_session=", cookie)
                self.assertIn("Secure", cookie)
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=Strict", cookie)
                self.assertIn("max-age=", resp.getheader(
                    "Strict-Transport-Security") or "")
                conn.close()
            finally:
                server.shutdown()
                server.server_close()
                agent.auth.close()


class WizardTests(unittest.TestCase):
    def test_wizard_page_strict_csp_no_inline_handlers(self):
        with tempfile.TemporaryDirectory() as tmp:
            handler = wizard.make_wizard_handler(
                Path(tmp), "test-token", wizard.Puller(), lambda: None)
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port,
                                                  timeout=10)
                conn.request("GET", "/")
                resp = conn.getresponse()
                html = resp.read().decode("utf-8")
                csp = resp.getheader("Content-Security-Policy") or ""
                self.assertNotIn("unsafe-inline", csp)
                nonce = re.search(r"script-src 'nonce-([^']+)'", csp).group(1)
                self.assertIn(f'<script nonce="{nonce}">', html)
                self.assertIn(f'<style nonce="{nonce}">', html)
                self.assertNotIn("onclick=", html)
                self.assertNotIn('style="', html)
                conn.close()
                # JSON content type enforced on wizard POSTs.
                conn = http.client.HTTPConnection("127.0.0.1", port,
                                                  timeout=10)
                conn.request("POST", "/wizard/pair", body="{}",
                             headers={"Content-Type": "text/plain",
                                      "X-Wizard-Token": "test-token"})
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 415)
                conn.close()
                # Wizard-minted code is the local owner path.
                conn = http.client.HTTPConnection("127.0.0.1", port,
                                                  timeout=10)
                conn.request("POST", "/wizard/pair", body="{}",
                             headers={"Content-Type": "application/json",
                                      "X-Wizard-Token": "test-token"})
                resp = conn.getresponse()
                code = json.loads(resp.read())["code"]
                conn.close()
                auth = Auth(Path(tmp) / "data" / "auth.db")
                result = auth.pair_device(code, "owner-phone")
                self.assertEqual(result["role"], "owner")
                auth.close()
            finally:
                server.shutdown()
                server.server_close()

    def test_wizard_lan_choice_writes_insecure_lan_ack(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wizard.apply_wizard(root, {"lan_access": True})
            cfg = (root / "config.toml").read_text(encoding="utf-8")
            self.assertIn('host = "0.0.0.0"', cfg)
            self.assertIn("insecure_lan = true", cfg)
            wizard.apply_wizard(root, {"lan_access": False})
            cfg = (root / "config.toml").read_text(encoding="utf-8")
            self.assertIn("insecure_lan = false", cfg)


if __name__ == "__main__":
    unittest.main()
