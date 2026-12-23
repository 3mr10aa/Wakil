"""Remote access from anywhere, inside the app folder (v1.0.16, item 2).

What goes wrong without these:
- The app needs a second product installed and configured before the phone can
  reach it, which is the condition Amr rejected.
- The screen shows an address that silently changes on the next start, so the
  address he saved on his phone dies overnight.
- The tunnel token ends up in a log or in the wrong file.
"""
from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path

from agent import tunnel as tunnel_mod


def fake_client(directory: Path, name: str, *, url: str = "", connects: bool = True) -> Path:
    path = directory / name
    lines = ["#!/bin/sh"]
    if url:
        lines.append(f'echo "INF Requesting new quick Tunnel on {url}"')
    if connects:
        lines.append('echo "INF Registered tunnel connection connIndex=0"')
    lines.append("sleep 30")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return path


@unittest.skipIf(os.name == "nt", "fake client uses a shell script")
class TunnelInsideTheFolder(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        tunnel_mod.tunnel_dir(self.root).mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_no_client_is_reported_by_name(self):
        tunnel = tunnel_mod.Tunnel(self.root, port=8765)
        result = tunnel.start_quick(timeout=2)
        self.assertFalse(result["started"])
        self.assertEqual(result["reason"], "no_client")
        self.assertIn("tunnel", result["message"])
        self.assertFalse(result["available"])

    def test_quick_tunnel_returns_the_address_it_got(self):
        fake_client(tunnel_mod.tunnel_dir(self.root), "cloudflared",
                    url="https://calm-river-1234.trycloudflare.com")
        tunnel = tunnel_mod.Tunnel(self.root, port=8765)
        result = tunnel.start_quick(timeout=10)
        self.assertTrue(result["started"], result)
        self.assertEqual(result["url"], "https://calm-river-1234.trycloudflare.com")
        self.assertEqual(result["mode"], "quick")
        self.assertFalse(result["stable"], "العنوان المؤقت ما يتقالش عليه ثابت")
        self.assertTrue(tunnel.stop())
        self.assertFalse(tunnel.stop())

    def test_named_tunnel_is_the_stable_one_and_keeps_its_token_private(self):
        fake_client(tunnel_mod.tunnel_dir(self.root), "cloudflared")
        tunnel = tunnel_mod.Tunnel(self.root, port=8765)
        secret = "eyJhIjoiMTIzNDU2Nzg5MCJ9.secret-value"
        result = tunnel.start_named(secret, "wakil.example.com", timeout=10)
        self.assertTrue(result["started"], result)
        self.assertTrue(result["stable"])
        self.assertEqual(result["url"], "wakil.example.com")
        saved = tunnel_mod.token_path(self.root).read_text(encoding="utf-8")
        self.assertEqual(saved, secret)
        state = tunnel_mod.state_path(self.root).read_text(encoding="utf-8")
        self.assertNotIn(secret, state, "التوكن اتكتب في ملف الحالة")
        tunnel.stop()

    def test_named_tunnel_without_a_token_says_so(self):
        fake_client(tunnel_mod.tunnel_dir(self.root), "cloudflared")
        tunnel = tunnel_mod.Tunnel(self.root, port=8765)
        result = tunnel.start_named("", "wakil.example.com", timeout=2)
        self.assertFalse(result["started"])
        self.assertEqual(result["reason"], "no_token")

    def test_a_client_that_dies_is_reported_as_exited(self):
        path = tunnel_mod.tunnel_dir(self.root) / "cloudflared"
        path.write_text("#!/bin/sh\nexit 7\n", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)
        tunnel = tunnel_mod.Tunnel(self.root, port=8765)
        result = tunnel.start_quick(timeout=5)
        self.assertFalse(result["started"])
        self.assertEqual(result["reason"], "exited")

    def test_status_after_a_restart_still_shows_the_last_address(self):
        fake_client(tunnel_mod.tunnel_dir(self.root), "cloudflared")
        tunnel = tunnel_mod.Tunnel(self.root, port=8765)
        tunnel.start_named("t0ken", "wakil.example.com", timeout=10)
        tunnel.stop()
        fresh = tunnel_mod.Tunnel(self.root, port=8765)  # as if the app restarted
        status = fresh.status()
        self.assertEqual(status["mode"], "named")
        self.assertEqual(status["url"], "wakil.example.com")
        self.assertTrue(status["stable"])
        self.assertTrue(status["has_token"])


if __name__ == "__main__":
    unittest.main()
