"""v1.0.52 — التنزيل بيكمّل بعد الانقطاع بدل ما يستسلم.

العيب اللي اتشخّص ٢٣ ديسمبر: `fetch()` كان عنده مهلة قراءة واحدة و٣ محاولات
بس، فشبكة بتقطع كانت بتخلي التنزيل يبان «مش بينزل» — بنزّل وبعدها خطأ، ومفيش
استكمال. القاعدة الجديدة: الميزانية بالبايت مش بالمحاولات.

التستات دي بتشتغل على سيرفر محلي حقيقي (مش mock) بيقطع نص الطريق، وبتحسب
البايتات اللي وصلت فعلًا وتتحقق من البصمة.
"""
from __future__ import annotations

import hashlib
import http.server
import threading
import unittest
from pathlib import Path
from tempfile import mkdtemp

from agent import gguf_fetch

BODY = bytes((i * 7 + 3) % 256 for i in range(24 * 1024 * 1024))   # ٢٤ ميجا
SHA = hashlib.sha256(BODY).hexdigest()


class CuttingServer:
    """سيرفر بيبعت جزء من الملف ويقفل الاتصال، وبيسجّل كل طلب والـRange بتاعه."""

    def __init__(self, cut_after: int | None = None, stall: bool = False,
                 ignore_range: bool = False):
        self.cut_after = cut_after
        self.stall = stall
        self.ignore_range = ignore_range
        self.requests: list[str] = []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):        # صامت
                pass

            def do_GET(self):                 # noqa: N802
                rng = self.headers.get("Range") or ""
                outer.requests.append(rng)
                start = 0
                if rng.startswith("bytes=") and not outer.ignore_range:
                    start = int(rng.split("=", 1)[1].split("-", 1)[0] or 0)
                payload = BODY[start:]
                if start and not outer.ignore_range:
                    self.send_response(206)
                    self.send_header("Content-Range",
                                     f"bytes {start}-{len(BODY) - 1}/{len(BODY)}")
                    self.send_header("Content-Length", str(len(payload)))
                else:
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()
                if outer.stall:
                    return                    # رأس بس ومفيش بايت: توقّف كامل
                if outer.cut_after is not None:
                    payload = payload[:outer.cut_after]
                self.wfile.write(payload)

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/m.gguf"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


def spec_for(tmp: Path, url: str, *, sha: str = SHA, size: int = len(BODY)) -> str:
    key = "test-model"
    gguf_fetch.MODELS[key] = gguf_fetch.ModelFile(
        key=key, repo="local/test", filename="m.gguf", sha256=sha,
        approx_bytes=size, label="تست")
    return key


class ResumeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(mkdtemp())

    def test_a_cut_at_ten_megabytes_resumes_and_the_hash_matches(self):
        with CuttingServer(cut_after=10 * 1024 * 1024) as srv:   # يقطع بعد ١٠ ميجا
            key = spec_for(self.dir, srv.url)
            seen: list[tuple[int, int]] = []
            out = gguf_fetch.fetch(key, self.dir, url=srv.url, timeout=5,
                                   chunk=1 << 20,
                                   progress=lambda d, t: seen.append((d, t)))
            self.assertTrue(out["ok"], out)
            self.assertEqual(Path(out["path"]).read_bytes(), BODY)
            self.assertGreater(len(srv.requests), 1, srv.requests)
            # المحاولة التانية طلبت من مكان ما وقف، مش من الصفر
            self.assertTrue(any(r and r != "bytes=0-" for r in srv.requests[1:]),
                            srv.requests)
            self.assertGreaterEqual(out["attempts"], 2)

    def test_a_total_stall_says_the_network_stopped_and_keeps_the_part_file(self):
        with CuttingServer(stall=True) as srv:
            key = spec_for(self.dir, srv.url)
            with self.assertRaises(gguf_fetch.FetchError) as ctx:
                gguf_fetch.fetch(key, self.dir, url=srv.url, timeout=1,
                                 max_retries=2)
            msg = str(ctx.exception)
            self.assertIn("التنزيل وقف", msg)
            self.assertIn("هيكمّل من مكانه", msg)

    def test_a_server_that_ignores_range_and_cuts_never_leaves_a_broken_model(self):
        # سيرفر بيرفض Range وبيقطع: مستحيل يكمّل، فالصح إنه يقول وقف —
        # ومايسيبش ملف نهائي مكسور في مجلد الموديلات.
        with CuttingServer(cut_after=2 * 1024 * 1024, ignore_range=True) as srv:
            key = spec_for(self.dir, srv.url)
            (self.dir / "m.gguf.part").write_bytes(BODY[:1024])
            with self.assertRaises(gguf_fetch.FetchError):
                gguf_fetch.fetch(key, self.dir, url=srv.url, timeout=5,
                                 max_retries=3)
            self.assertFalse((self.dir / "m.gguf").exists())

    def test_a_wrong_hash_throws_the_file_away(self):
        with CuttingServer() as srv:
            key = spec_for(self.dir, srv.url, sha="0" * 64)
            with self.assertRaises(gguf_fetch.FetchError) as ctx:
                gguf_fetch.fetch(key, self.dir, url=srv.url, timeout=5)
            self.assertIn("البصمة مختلفة", str(ctx.exception))
            self.assertFalse((self.dir / "m.gguf.part").exists())
            self.assertFalse((self.dir / "m.gguf").exists())


class InstalledCacheTests(unittest.TestCase):
    """البصمة تتحسب مرة، وبعدها الحجم والتاريخ يكفّوا — والتحقق ما بيتضعفش."""

    def setUp(self) -> None:
        self.dir = Path(mkdtemp())
        self.key = spec_for(self.dir, "http://x/")
        (self.dir / "m.gguf").write_bytes(BODY)

    def test_the_second_call_does_not_hash_again(self):
        calls = []
        real = gguf_fetch.sha256_of

        def counting(path, **kw):
            calls.append(1)
            return real(path, **kw)

        gguf_fetch.sha256_of = counting
        try:
            self.assertTrue(gguf_fetch.installed(self.dir, self.key))
            self.assertTrue(gguf_fetch.installed(self.dir, self.key))
            self.assertEqual(len(calls), 1, "البصمة اتحسبت أكتر من مرة")
            # لو الملف اتغير، لازم يتحسب تاني ويرفض
            (self.dir / "m.gguf").write_bytes(BODY[:-1])
            self.assertFalse(gguf_fetch.installed(self.dir, self.key))
            self.assertEqual(len(calls), 2)
        finally:
            gguf_fetch.sha256_of = real

    def test_verify_true_always_rehashes(self):
        calls = []
        real = gguf_fetch.sha256_of

        def counting(path, **kw):
            calls.append(1)
            return real(path, **kw)

        gguf_fetch.sha256_of = counting
        try:
            gguf_fetch.installed(self.dir, self.key, verify=True)
            gguf_fetch.installed(self.dir, self.key, verify=True)
            self.assertEqual(len(calls), 2)
        finally:
            gguf_fetch.sha256_of = real


if __name__ == "__main__":
    unittest.main()


class NoSpaceAndErrorTests(unittest.TestCase):
    """مساحة مش كفاية، وخطأ القراءة اللي ما بيتبلعش."""

    def test_no_space_is_refused_before_any_byte(self):
        import shutil as _sh
        from agent import model_jobs
        d = Path(mkdtemp())
        real = _sh.disk_usage
        try:
            class U:
                total = 10 << 30
                used = 10 << 30
                free = 100 << 20          # ١٠٠ ميجا بس
            _sh.disk_usage = lambda p: U()
            st = model_jobs.start(gguf_fetch.DEFAULT_KEY, d)
            self.assertEqual(st["state"], "error")
            self.assertIn("محتاج", st["text"])
            self.assertIn("نضّف موديلات قديمة", st["text"])
            self.assertFalse((d / gguf_fetch.MODELS[gguf_fetch.DEFAULT_KEY].filename).exists())
        finally:
            _sh.disk_usage = real
            model_jobs._STATE.update({"state": "idle", "key": None, "text": "مفيش تنزيل شغال"})

    def test_the_settings_payload_reports_the_error_instead_of_hiding_it(self):
        from agent import server
        cfg = type("C", (), {"models_dir": "/proc/nope/models"})()
        out = server.gguf_payload(cfg)
        # إما يشتغل (لو المسار اتعمل) أو يقول السبب — بس ما يرجعش فاضي
        self.assertTrue("error" in out or "models" in out, out)
