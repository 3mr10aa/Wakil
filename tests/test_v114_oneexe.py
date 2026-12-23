"""1.0.14 — one installed app, one EXE, one window (no browser tab).

What these tests are for, stated the way the defect would be stated:

- A one-file EXE unpacks itself to a temp folder and `__file__` points there.
  If the app anchors its data folder on `__file__`, every fact, approval and
  log lands in a folder Windows deletes on exit: the app "works" and loses
  everything. Tested by pretending to be frozen.
- The desktop window must sign itself in. If it cannot, the owner is left at a
  pairing overlay with no console to get a code from — the app would be
  unusable on a clean machine. Tested through the real HTTP route.
- The window must not silently become a browser tab. Each engine is tested in
  order, and the last resort has to be reported as a fallback, not as success.
"""
from __future__ import annotations

import http.client
import json
import socket
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent import app as appmod
from agent.auth import Auth
from agent.config import Config
from agent.server import make_handler

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def stub_agent(tmp: str):
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    agent = SimpleNamespace(
        cfg=cfg,
        auth=Auth(cfg.data_dir / "auth.db"),
        router=SimpleNamespace(last_used="mock", health_snapshot=lambda: {}),
        tools=SimpleNamespace(specs=lambda: {}, capability_status=lambda: {}),
        memory=SimpleNamespace(due_reminders=lambda: []),
        scheduler=SimpleNamespace(drain_notifications=lambda: [],
                                  daily_briefing=lambda: "b"),
        actions=SimpleNamespace(pending_approvals=lambda: []),
        planner=SimpleNamespace(list_runs=lambda: []),
        jobs=SimpleNamespace(list=lambda: []),
        chat=lambda text, **kw: {"reply": "أهلاً"},
    )
    return agent


class FrozenPaths(unittest.TestCase):
    """The EXE's own folder is the only stable anchor in a one-file build."""

    def test_package_root_is_the_exe_folder_when_frozen(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "Wakil.exe"
            exe.write_bytes(b"MZ")
            with mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(sys, "executable", str(exe)):
                self.assertEqual(Config.package_root(), Path(tmp).resolve())
                # and not the module folder it was imported from
                self.assertNotEqual(Config.package_root(),
                                    Path(appmod.__file__).resolve().parents[1])

    def test_frozen_config_puts_data_next_to_the_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "Wakil.exe"
            exe.write_bytes(b"MZ")
            (Path(tmp) / "config.toml").write_text("[agent]\nport = 8791\n", encoding="utf-8")
            with mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(sys, "executable", str(exe)):
                cfg = Config.load(Path(tmp) / "config.toml")
            self.assertEqual(Path(cfg.data_dir), Path(tmp) / "data")
            self.assertTrue((Path(tmp) / "data").is_dir())
            self.assertEqual(cfg.port, 8791)

    def test_source_run_still_anchors_on_the_package(self):
        self.assertEqual(Config.package_root(), ROOT)


class WindowChain(unittest.TestCase):
    """One window, and the engine that got it is always named."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_webview_is_preferred_when_it_works(self):
        calls = {}

        class FakeWebview:
            @staticmethod
            def create_window(title, url, **kw):
                calls["window"] = (title, url, kw)

            @staticmethod
            def start(**kw):
                calls["started"] = kw

        handle = appmod.open_window("http://127.0.0.1:1/", self.root,
                                    import_webview=lambda: FakeWebview,
                                    env={})
        self.assertEqual(handle.engine, "webview")
        handle.run()
        self.assertEqual(calls["window"][1], "http://127.0.0.1:1/")
        self.assertIn("started", calls)
        self.assertTrue(calls["started"]["storage_path"].endswith("window-profile"))

    def test_windows_env_paths_are_expanded(self):
        expanded = appmod._expand(
            r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe",
            {"LOCALAPPDATA": r"C:\Users\amr\AppData\Local"})
        self.assertEqual(
            expanded,
            r"C:\Users\amr\AppData\Local\Microsoft\Edge\Application\msedge.exe")

    def test_edge_app_mode_is_used_when_webview_is_missing(self):
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "msedge.exe").write_bytes(b"MZ")
        spawned = {}

        def fake_spawn(args, **kw):
            spawned["args"] = args
            return SimpleNamespace(poll=lambda: None, wait=lambda timeout=None: 0,
                                   terminate=lambda: None, kill=lambda: None)

        def missing():
            raise ImportError("no pywebview here")

        handle = appmod.open_window(
            "http://127.0.0.1:1/desktop?t=abc", self.root,
            import_webview=missing, spawn=fake_spawn,
            env={"LOCALAPPDATA": str(self.root), "PATH": str(bin_dir)})
        self.assertEqual(handle.engine, "edge")
        args = spawned["args"]
        self.assertTrue(any(a.startswith("--app=http://127.0.0.1:1/desktop")
                            for a in args))
        self.assertTrue(any(a.startswith("--user-data-dir=") for a in args))
        # a chrome-less window, not a tab: no tab strip, no address bar
        self.assertFalse(any(a == "--new-window" for a in args))

    def test_unreadable_path_entry_does_not_kill_the_app(self):
        """A PATH folder this process cannot stat must be skipped, not fatal.

        The frozen build hit this on its first run: /root/.cargo/bin raised
        PermissionError and the windowed EXE died with no window and no
        console. Windows has the same shape (another user's folder, a
        disconnected drive).
        """
        blocked = self.root / "blocked"
        blocked.mkdir()
        blocked.chmod(0o000)
        try:
            self.assertIsNone(appmod.find_browser(
                {"PATH": str(blocked), "LOCALAPPDATA": str(self.root)}))
        finally:
            blocked.chmod(0o755)

    def test_last_resort_browser_is_reported_as_a_fallback(self):
        opened = {}

        def missing():
            raise ImportError("no pywebview here")

        with mock.patch("webbrowser.open",
                        lambda url, *a, **k: opened.setdefault("url", url)):
            handle = appmod.open_window("http://127.0.0.1:1/", self.root,
                                        import_webview=missing, env={"PATH": ""})
        self.assertEqual(handle.engine, "browser")
        self.assertEqual(opened["url"], "http://127.0.0.1:1/")


class DesktopSignIn(unittest.TestCase):
    """The window signs in with a token minted in the app process."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.agent = stub_agent(self._tmp.name)
        self.token = "t0ken-for-the-window"
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.agent, self.token))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.agent.auth.close()
        self._tmp.cleanup()

    def get(self, path, cookie=""):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Cookie": cookie} if cookie else {}
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response, body

    def test_window_signs_in_and_is_the_owner(self):
        response, body = self.get(f"/desktop?t={self.token}")
        self.assertEqual(response.status, 200)
        self.assertIn("<!DOCTYPE html>", body.decode("utf-8"))
        cookie = response.getheader("Set-Cookie") or ""
        self.assertIn("wakili_session=", cookie)
        self.assertIn("HttpOnly", cookie)
        raw = cookie.split(";")[0]
        session, session_body = self.get("/api/session", cookie=raw)
        self.assertEqual(session.status, 200)
        payload = json.loads(session_body.decode("utf-8"))
        self.assertEqual(payload["role"], "owner")
        self.assertEqual(payload["via"], "session")

    def test_wrong_or_missing_token_is_refused(self):
        for path in ("/desktop", "/desktop?t=wrong", "/desktop?t="):
            response, _body = self.get(path)
            self.assertEqual(response.status, 401, path)

    def test_one_desktop_device_no_matter_how_often_it_opens(self):
        for _ in range(3):
            self.get(f"/desktop?t={self.token}")
        names = [d["name"] for d in self.agent.auth.list_devices()]
        self.assertEqual(names.count("Wakil Desktop"), 1)

    def test_no_token_configured_means_the_route_does_not_exist(self):
        """A headless server must not expose a sign-in route at all."""
        server = ThreadingHTTPServer(("127.0.0.1", 0),
                                     make_handler(self.agent, None))
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("GET", "/desktop?t=anything")
            response = conn.getresponse()
            response.read()
            conn.close()
            self.assertEqual(response.status, 404)
        finally:
            server.shutdown()
            server.server_close()


class AppRun(unittest.TestCase):
    """The whole path: server up, window opened, health answered."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def make_cfg(self):
        cfg = Config()
        cfg.data_dir = self.root / "data"
        cfg.workspace_dirs = [self.root / "workspace"]
        cfg.port = free_port()
        cfg.host = "127.0.0.1"
        cfg.providers = []
        return cfg

    def test_window_check_proves_the_server_and_records_the_engine(self):
        cfg = self.make_cfg()
        seen = {}

        def fake_open(url, root, **kw):
            seen["url"] = url
            return appmod.WindowHandle(engine="edge")

        code = appmod.run(cfg, window_check=True, root=self.root,
                          open_window_fn=fake_open)
        self.assertEqual(code, 0)
        self.assertIn("/desktop?t=", seen["url"])
        record = json.loads((self.root / "data" / "window-mode.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(record["engine"], "edge")
        self.assertEqual(record["health"], "ok")
        self.assertTrue((self.root / "logs" / "app.log").is_file())

    def test_second_launch_does_not_start_a_second_server(self):
        cfg = self.make_cfg()
        agent = stub_agent(str(self.root))
        agent.cfg.port = cfg.port
        server = ThreadingHTTPServer(("127.0.0.1", cfg.port),
                                     make_handler(agent, None))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            seen = {}

            def fake_open(url, root, **kw):
                seen["url"] = url
                return appmod.WindowHandle(engine="edge")

            code = appmod.run(cfg, window_check=True, root=self.root,
                              open_window_fn=fake_open)
            self.assertEqual(code, 0)
            self.assertTrue(seen["url"].endswith("/"))
            self.assertNotIn("/desktop", seen["url"])
            record = json.loads((self.root / "data" / "window-mode.json")
                                .read_text(encoding="utf-8"))
            self.assertTrue(record["second_instance"])
        finally:
            server.shutdown()
            server.server_close()
            agent.auth.close()


if __name__ == "__main__":
    unittest.main()
