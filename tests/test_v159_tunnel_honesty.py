"""النفق — ٢٣ ديسمبر.

عيوب اتثبتت بإعادة إنتاج قبل الإصلاح:
١. أي سطر فيه كلمة ``Connection`` كان بيتقري «اتصل»، فالشاشة تقول «عنوان
   ثابت» والنفق مش قايم. سطر خطأ حقيقي من cloudflared كان كافي.
٢. محاولة فشلت كانت تسيب عمليتها شغالة، فكل إعادة محاولة ترد
   ``already_running`` — الزرار يبان ميت لحد ما التطبيق يتقفل.
"""
import tempfile
import unittest
from pathlib import Path

from agent.tunnel import Tunnel


def _fake(root: Path, script: str) -> None:
    d = Path(root) / "tunnel"
    d.mkdir(parents=True, exist_ok=True)
    b = d / "cloudflared"
    b.write_text("#!/bin/sh\n" + script, encoding="utf-8")
    b.chmod(0o755)


class TunnelHonestyTests(unittest.TestCase):
    def setUp(self):
        self.tunnels = []

    def tearDown(self):
        for t in self.tunnels:
            if t.process is not None:
                try:
                    t.process.kill()
                except Exception:
                    pass

    def _tunnel(self, root):
        t = Tunnel(Path(root), port=8765)
        self.tunnels.append(t)
        return t

    def test_an_error_line_is_not_a_connected_tunnel(self):
        root = tempfile.mkdtemp()
        _fake(root, 'echo "ERR Failed to establish Connection to edge: i/o timeout"\n'
                    'sleep 5\n')
        out = self._tunnel(root).start_named("tok", "wakil.example.com", timeout=2)
        self.assertFalse(out["started"], "سطر خطأ مايتقريش «اتصل»")
        self.assertFalse(out.get("stable"))
        self.assertNotEqual(out.get("mode"), "named")

    def test_a_short_error_line_is_not_a_connected_tunnel_either(self):
        root = tempfile.mkdtemp()
        _fake(root, 'echo "ERR Connection refused"\nsleep 5\n')
        out = self._tunnel(root).start_named("tok", "wakil.example.com", timeout=2)
        self.assertFalse(out["started"])

    def test_the_real_registration_line_still_counts(self):
        root = tempfile.mkdtemp()
        _fake(root, 'echo "INF Registered tunnel connection connIndex=0"\nsleep 5\n')
        out = self._tunnel(root).start_named("tok", "wakil.example.com", timeout=3)
        self.assertTrue(out["started"], out)
        self.assertTrue(out["stable"])
        self.assertEqual(out["url"], "wakil.example.com")

    def test_a_timed_out_attempt_can_be_retried(self):
        root = tempfile.mkdtemp()
        _fake(root, 'sleep 30\n')
        t = self._tunnel(root)
        first = t.start_quick(timeout=1.2)
        self.assertFalse(first["started"])
        self.assertEqual(first["reason"], "timeout")
        self.assertFalse(t.running(), "محاولة فاشلة ما تسيبش عملية شغالة")
        second = t.start_quick(timeout=1.2)
        self.assertNotEqual(second["reason"], "already_running",
                            "لازم المستخدم يقدر يعيد المحاولة")

    def test_a_client_that_exits_does_not_leave_a_process_behind(self):
        root = tempfile.mkdtemp()
        _fake(root, 'echo "boom"\nexit 7\n')
        t = self._tunnel(root)
        out = t.start_named("tok", "wakil.example.com", timeout=3)
        self.assertFalse(out["started"])
        self.assertEqual(out["reason"], "exited")
        self.assertFalse(t.running())


if __name__ == "__main__":
    unittest.main()
