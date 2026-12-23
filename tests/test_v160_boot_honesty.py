"""الإقلاع — ٢٣ ديسمبر.

العيب اللي اتصلح هنا (اتثبت بإعادة إنتاج): فتح التطبيق مرتين كان يطلع
``OSError: [Errno 98] Address already in use`` إنجليزي خام، والـtraceback
يطلع للمستخدم، والوكيل يفضل مفتوح من غير ما يتقفل.
"""
import socket
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from agent import server


def _cfg(port: int):
    return types.SimpleNamespace(
        host="127.0.0.1", port=port, data_dir=tempfile.mkdtemp(),
        tls_cert_file="", tls_key_file="", insecure_lan=False)


def _agent(cfg):
    closed = {"n": 0}

    def close():
        closed["n"] += 1

    return types.SimpleNamespace(cfg=cfg, close=close), closed


class BusyPortTests(unittest.TestCase):
    def _busy_port(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        self.addCleanup(s.close)
        return s.getsockname()[1]

    def test_a_busy_port_says_so_in_arabic(self):
        port = self._busy_port()
        cfg = _cfg(port)
        agent, _ = _agent(cfg)
        with self.assertRaises(ValueError) as ctx:
            server.make_server(cfg, agent)
        msg = str(ctx.exception)
        self.assertIn(str(port), msg)
        self.assertIn("مشغول", msg)
        self.assertNotIn("Errno", msg, "مايتعرضش خطأ نظام إنجليزي خام")

    def test_a_busy_port_is_a_value_error_not_a_raw_oserror(self):
        port = self._busy_port()
        cfg = _cfg(port)
        agent, _ = _agent(cfg)
        try:
            server.make_server(cfg, agent)
        except OSError as exc:          # OSError بيورّث ValueError؟ لأ
            self.fail(f"طلع OSError خام: {exc}")
        except ValueError:
            pass

    def test_the_desktop_launcher_closes_the_agent_when_the_port_is_busy(self):
        from agent import app
        port = self._busy_port()
        cfg = _cfg(port)
        agent, closed = _agent(cfg)
        with mock.patch.object(app, "Agent", return_value=agent) if hasattr(app, "Agent") else mock.patch("agent.loop.Agent", return_value=agent):
            with self.assertRaises(ValueError):
                app.serve_in_background(cfg, desktop_token="t")
        self.assertEqual(closed["n"], 1, "الوكيل لازم يتقفل بعد فشل الإقلاع")


if __name__ == "__main__":
    unittest.main()
