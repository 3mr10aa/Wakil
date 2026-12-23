"""Wizard logic tests: validation, .env/config writing, model check, HTTP."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from agent import wizard


class WizardLogicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_needs_wizard_until_flag_written(self):
        self.assertTrue(wizard.needs_wizard(self.root))
        wizard.apply_wizard(self.root, {})
        self.assertFalse(wizard.needs_wizard(self.root))

    def test_apply_defaults_writes_config_and_env(self):
        summary = wizard.apply_wizard(self.root, {})
        self.assertEqual(summary["model"], "qwen3:4b")
        self.assertEqual(summary["host"], "127.0.0.1")
        cfg = (self.root / "config.toml").read_text(encoding="utf-8")
        self.assertIn('model = "qwen3:4b"', cfg)
        self.assertIn('embedding_model = "nomic-embed-text"', cfg)
        self.assertTrue((self.root / ".env").is_file())

    def test_secrets_go_to_env_only_never_config_or_summary(self):
        payload = {
            "email": "amr@example.com", "email_password": "app-pass-1234",
            "telegram_token": "123456789:AAEabcdefghijklmnopqrstuvwxyz0123456789",
            "telegram_chat_id": "424242", "lan_access": True,
            "model": "llama3.2:3b",
        }
        summary = wizard.apply_wizard(self.root, payload)
        env = (self.root / ".env").read_text(encoding="utf-8")
        cfg = (self.root / "config.toml").read_text(encoding="utf-8")
        self.assertIn("AGENT_EMAIL=amr@example.com", env)
        self.assertIn("AGENT_TELEGRAM_CHAT_ID=424242", env)
        for secret in ("app-pass-1234", payload["telegram_token"]):
            self.assertNotIn(secret, cfg)
            self.assertNotIn(secret, json.dumps(summary))
        self.assertIn('host = "0.0.0.0"', cfg)
        self.assertIn("telegram_enabled = true", cfg)
        self.assertIn('model = "llama3.2:3b"', cfg)
        status = wizard.configured_status(self.root)
        self.assertEqual(status, {"email_configured": True,
                                  "telegram_configured": True})

    def test_existing_env_and_config_are_preserved(self):
        (self.root / ".env").write_text(
            "# mine\nCLOUD_API_KEY=keepme\nAGENT_EMAIL=old@example.com\n",
            encoding="utf-8")
        (self.root / "config.toml").write_text(
            '[agent]\nhost = "127.0.0.1"\nport = 9999\nmax_steps = 5\n\n'
            '[[providers]]\nname = "ollama"\n'
            'base_url = "http://localhost:11434/v1"\nmodel = "qwen2.5:3b"\n',
            encoding="utf-8")
        wizard.apply_wizard(self.root, {"email": "new@example.com",
                                        "email_password": "pw123456"})
        env = (self.root / ".env").read_text(encoding="utf-8")
        cfg = (self.root / "config.toml").read_text(encoding="utf-8")
        self.assertIn("CLOUD_API_KEY=keepme", env)
        self.assertIn("AGENT_EMAIL=new@example.com", env)
        self.assertNotIn("old@example.com", env)
        self.assertIn("port = 9999", cfg)       # untouched settings survive
        self.assertIn("max_steps = 5", cfg)
        self.assertIn('model = "qwen3:4b"', cfg)

    def test_validation_rejects_bad_input(self):
        bad = [
            {"model": "huge:70b"},
            {"email": "not-an-email", "email_password": "x"},
            {"email": "a@b.com"},                                  # no password
            {"telegram_token": "nope", "telegram_chat_id": "1"},
            {"telegram_token": "123456789:AAEabcdefghijklmnopqrstuvwxyz0123456789"},
            {"telegram_chat_id": "abc"},
            {"email": "a@b.com", "email_password": "x",
             "imap_host": "evil host; rm"},
        ]
        for payload in bad:
            with self.assertRaises(ValueError, msg=str(payload)):
                wizard.apply_wizard(self.root, payload)
        self.assertTrue(wizard.needs_wizard(self.root))  # nothing half-written

    def test_check_models_with_injected_fetch(self):
        def fetch(url):
            return {"models": [{"name": "qwen3:4b"},
                               {"name": "nomic-embed-text:latest"}]}
        result = wizard.check_models(fetch)
        self.assertTrue(result["ollama_up"])
        self.assertTrue(result["recommended_present"])
        self.assertTrue(result["embed_present"])

        def down(url):
            raise OSError("refused")
        self.assertFalse(wizard.check_models(down)["ollama_up"])

    def test_puller_rejects_unknown_and_reports_success(self):
        class Done:
            returncode = 0
        puller = wizard.Puller(runner=lambda model: Done())
        self.assertFalse(puller.start("evil:model")["ok"])
        self.assertTrue(puller.start("qwen2.5:3b")["ok"])
        for _ in range(100):
            if puller.state["done"]:
                break
            threading.Event().wait(0.02)
        self.assertTrue(puller.state["ok"])


class WizardHttpTests(unittest.TestCase):
    def test_http_flow_token_pair_finish(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            finished = threading.Event()
            server = ThreadingHTTPServer(
                ("127.0.0.1", 0),
                wizard.make_wizard_handler(root, "test-token",
                                           wizard.Puller(), finished.set))
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                page = urllib.request.urlopen(base + "/", timeout=5).read().decode()
                self.assertIn("إعداد وكيلي", page)
                # POST without token is rejected
                req = urllib.request.Request(
                    base + "/wizard/finish", data=b"{}", method="POST",
                    headers={"Content-Type": "application/json"})
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(req, timeout=5)
                self.assertEqual(ctx.exception.code, 403)
                # Pairing code + finish with token
                headers = {"Content-Type": "application/json",
                           "X-Wizard-Token": "test-token"}
                req = urllib.request.Request(base + "/wizard/pair", data=b"{}",
                                             method="POST", headers=headers)
                code = json.loads(urllib.request.urlopen(req, timeout=5).read())["code"]
                self.assertRegex(code, r"^\d{6}$")
                req = urllib.request.Request(
                    base + "/wizard/finish",
                    data=json.dumps({"model": "qwen2.5:3b"}).encode(),
                    method="POST", headers=headers)
                summary = json.loads(urllib.request.urlopen(req, timeout=5).read())
                self.assertTrue(summary["ok"])
                self.assertTrue(finished.wait(5))
                self.assertFalse(wizard.needs_wizard(root))
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
