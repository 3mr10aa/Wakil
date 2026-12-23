"""المحرك كعملية تابعة: بورت بنختاره، مفتاح لكل تشغيل، وبيتقتل مع التطبيق.

الستَب هنا بيحاكي عقد llama-server (health + Bearer + chat) على نفس الأوامر
اللي بنشغّل بيها الحقيقي. اللي بيتقاس: اختيار البورت، المفتاح، دورة الحياة،
وشكل الرسائل اللي بتخرج — مش سرعة الموديل.
"""
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

from agent.engine_local import EnginePaths, EngineServer, EngineUnavailable

FAKE = Path(__file__).with_name("fake_llama_server.py")


def make_root(tmp: Path) -> EnginePaths:
    root = tmp / "app"
    (root / "engine" / "models").mkdir(parents=True)
    (root / "engine" / "models" / "tiny.gguf").write_bytes(b"GGUF" + b"\0" * 64)
    target = root / "engine" / "llama-server"
    target.write_text(f"#!/bin/sh\nexec {sys.executable} {FAKE} \"$@\"\n")
    target.chmod(target.stat().st_mode | stat.S_IEXEC)
    return EnginePaths(root)


class EngineServerTests(unittest.TestCase):
    def test_starts_on_a_chosen_port_with_a_key_and_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = make_root(Path(tmp))
            srv = EngineServer(paths, startup_timeout=20)
            try:
                url = srv.start()
                self.assertTrue(srv.running())
                self.assertNotIn("11434", url)
                self.assertGreater(srv.port, 1023)
                self.assertTrue(srv._key and len(srv._key) > 20)
                out = srv.chat([{"role": "user", "content": "أهلاً"}])
                self.assertIn("المحرك", out["content"])
            finally:
                srv.stop()
            self.assertFalse(srv.running())

    def test_each_start_gets_a_new_key_and_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = make_root(Path(tmp))
            a = EngineServer(paths, startup_timeout=20)
            a.start(); key1, port1 = a._key, a.port; a.stop()
            b = EngineServer(paths, startup_timeout=20)
            b.start()
            try:
                self.assertNotEqual(key1, b._key)
                self.assertNotEqual(port1, b.port)
            finally:
                b.stop()

    def test_tool_calls_come_back_in_the_internal_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = make_root(Path(tmp))
            srv = EngineServer(paths, startup_timeout=20)
            try:
                out = srv.chat([{"role": "user", "content": "ابحث"}],
                               [{"type": "function", "function": {"name": "web_search"}}])
                self.assertEqual(out["tool_calls"][0]["function"]["name"], "web_search")
            finally:
                srv.stop()

    def test_missing_binary_says_which_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = EnginePaths(Path(tmp))
            srv = EngineServer(paths)
            with self.assertRaises(EngineUnavailable) as ctx:
                srv.start()
            self.assertIn("engine", str(ctx.exception))

    def test_missing_model_says_which_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            (root / "engine").mkdir(parents=True)
            target = root / "engine" / "llama-server"
            target.write_text("#!/bin/sh\nexit 1\n")
            target.chmod(target.stat().st_mode | stat.S_IEXEC)
            srv = EngineServer(EnginePaths(root))
            with self.assertRaises(EngineUnavailable) as ctx:
                srv.start()
            self.assertIn("models", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()


class EngineSpeedCheckTests(unittest.TestCase):
    """فحص السرعة بيدخل شاشة الفحص اللي عمرو بيشوفها، وبيرجع COULD-NOT-RUN بسبب."""

    def test_numbers_appear_in_the_report_line(self):
        from agent.selfcheck import SKIP, SelfCheck

        class A:
            cfg = type("C", (), {"data_dir": Path(tempfile.mkdtemp()),
                                 "host": "127.0.0.1", "port": 1})()

        fake = lambda: {"ok": True, "ttft_ms": 812.4, "tokens_per_second": 7.3,
                        "peak_rss_mb": 2140.0, "model": "tiny-q4_k_m.gguf",
                        "note": "تقدير"}
        res = SelfCheck(A(), engine_speed=fake).check_engine_speed()
        self.assertIn("812.4", res.detail)
        self.assertIn("7.3", res.detail)
        self.assertIn("2140", res.detail)
        self.assertIn("tiny-q4_k_m.gguf", res.engine)

    def test_no_engine_is_could_not_run_with_reason(self):
        from agent.selfcheck import SKIP, SelfCheck

        class A:
            cfg = type("C", (), {"data_dir": Path(tempfile.mkdtemp()),
                                 "host": "127.0.0.1", "port": 1})()

        res = SelfCheck(A(), engine_speed=lambda: {"ok": False,
                                                   "why": "مفيش موديل GGUF"}).check_engine_speed()
        self.assertEqual(res.status, SKIP)
        self.assertIn("GGUF", res.detail)
