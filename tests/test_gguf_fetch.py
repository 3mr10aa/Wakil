"""تنزيل الموديل: بصمة، استكمال، ورفض الملف الغلط — بسيرفر محلي.

الستَب بيحاكي Hugging Face في الحاجة الوحيدة اللي بتهمنا هنا: Content-Length،
وAccept-Ranges، ودعم Range. مفيش نت في التست.
"""
import hashlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent import gguf_fetch
from agent.gguf_fetch import FetchError, fetch, installed, progress_text, sha256_of

PAYLOAD = b"GGUF" + bytes(range(256)) * 400      # ~100 كيلو
DIGEST = hashlib.sha256(PAYLOAD).hexdigest()


class Handler(BaseHTTPRequestHandler):
    supports_range = True
    served = PAYLOAD

    def log_message(self, *a):
        pass

    def do_GET(self):
        data = self.served
        rng = self.headers.get("Range")
        if rng and self.supports_range:
            start = int(rng.split("=")[1].split("-")[0])
            body = data[start:]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
        else:
            body = data
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self.wfile.write(body)


def serve(**attrs):
    cls = type("H", (Handler,), attrs)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), cls)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}/model.gguf"


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self._orig = dict(gguf_fetch.MODELS)
        self._orig_url = gguf_fetch.ModelFile.url.fget

    def tearDown(self):
        gguf_fetch.MODELS.clear(); gguf_fetch.MODELS.update(self._orig)
        gguf_fetch.ModelFile.url = property(self._orig_url)
        self.tmp.cleanup()

    def point_at(self, url, digest=DIGEST):
        spec = gguf_fetch.MODELS["huihui-qwen3.5-4b-abliterated-q4_k_m"]
        gguf_fetch.MODELS[spec.key] = type(spec)(
            key=spec.key, repo=spec.repo, filename=spec.filename,
            sha256=digest, approx_bytes=len(PAYLOAD), label=spec.label)
        gguf_fetch.ModelFile.url = property(lambda self, _u=url: _u)

    def test_downloads_and_verifies(self):
        srv, url = serve()
        try:
            self.point_at(url)
            seen = []
            out = fetch("huihui-qwen3.5-4b-abliterated-q4_k_m", self.dir,
                        progress=lambda d, t: seen.append((d, t)))
            self.assertTrue(out["ok"])
            self.assertEqual(sha256_of(Path(out["path"])), DIGEST)
            self.assertTrue(installed(self.dir, "huihui-qwen3.5-4b-abliterated-q4_k_m"))
            self.assertTrue(seen and seen[-1][0] == len(PAYLOAD))
        finally:
            srv.shutdown()

    def test_resumes_from_a_partial_file(self):
        srv, url = serve()
        try:
            self.point_at(url)
            part = self.dir / "huihui-qwen3.5-4b-abliterated-q4_k_m.gguf.part"
            part.write_bytes(PAYLOAD[:5000])
            out = fetch("huihui-qwen3.5-4b-abliterated-q4_k_m", self.dir)
            self.assertEqual(Path(out["path"]).read_bytes(), PAYLOAD)
        finally:
            srv.shutdown()

    def test_wrong_digest_is_refused_and_nothing_installed(self):
        srv, url = serve()
        try:
            self.point_at(url, digest="0" * 64)
            with self.assertRaises(FetchError) as ctx:
                fetch("huihui-qwen3.5-4b-abliterated-q4_k_m", self.dir)
            self.assertIn("البصمة", str(ctx.exception))
            target = gguf_fetch.target_path(self.dir, "huihui-qwen3.5-4b-abliterated-q4_k_m")
            self.assertFalse(target.exists())
            self.assertFalse(target.with_suffix(target.suffix + ".part").exists())
        finally:
            srv.shutdown()

    def test_already_installed_is_not_downloaded_again(self):
        srv, url = serve()
        try:
            self.point_at(url)
            final = gguf_fetch.target_path(self.dir, "huihui-qwen3.5-4b-abliterated-q4_k_m")
            final.write_bytes(PAYLOAD)
            out = fetch("huihui-qwen3.5-4b-abliterated-q4_k_m", self.dir)
            self.assertTrue(out["already"])
        finally:
            srv.shutdown()

    def test_unknown_model_name_is_refused(self):
        with self.assertRaises(FetchError):
            fetch("../../etc/passwd", self.dir)

    def test_progress_line_is_arabic_and_shows_both_numbers(self):
        line = progress_text(1_052_466_384, 2_104_932_768)
        self.assertIn("50%", line)
        self.assertIn("بننزّل", line)
        self.assertIn("من", line)


class PinnedDigests(unittest.TestCase):
    """البصمات المثبتة هي اللي في جدول الموديلات — مفيش بصمة تتغير بصمت."""

    def test_the_three_approved_files_are_pinned(self):
        self.assertEqual(
            gguf_fetch.MODELS["huihui-qwen3.5-9b-abliterated-q4_k_m"].sha256,
            "ea1858ef4dc4b648b8dbb44612962a0333e945060dd0545ac0f28d7c4416e4b3")
        self.assertEqual(
            gguf_fetch.MODELS["huihui-qwen3.5-9b-abliterated-q3_k_m"].sha256,
            "5a9dd2c815674a38ee8f1d8c5beddda609dd6ae8a3142e451de45333a074cfd0")
        self.assertEqual(
            gguf_fetch.MODELS["huihui-qwen3.5-4b-abliterated-q4_k_m"].sha256,
            "423f10b6ec2d99c3378143d7cd3b80eb4887b3ed92103103ac59173b404f4f7c")
        # الـ3B خرج من القايمة بقرار عمرو
        self.assertFalse(any("qwen2.5-3b" in k for k in gguf_fetch.MODELS))

    def test_machine_picks_the_agreed_model_then_the_fallback(self):
        # المتفق عليه (7B) على أي جهاز يشيله، والبديل (4B) على الأصغر.
        for ram in (32, 16, 8):
            self.assertEqual(gguf_fetch.choose_key(ram),
                             "qwen2.5-7b-instruct-abliterated-q4_k_m", ram)
        for ram in (4, 6, None):
            self.assertEqual(gguf_fetch.choose_key(ram),
                             "huihui-qwen3.5-4b-abliterated-q4_k_m", ram)
        # الـ9B ما بيتختارش تلقائيًا أبدًا
        for ram in (32, 16, 12, 8, 4, None):
            self.assertNotIn(gguf_fetch.choose_key(ram), gguf_fetch.NOT_AGREED)

    def test_the_agreed_pin_and_its_size(self):
        spec = gguf_fetch.MODELS["qwen2.5-7b-instruct-abliterated-q4_k_m"]
        self.assertEqual(spec.sha256,
                         "72a55f16d3fe3647f5e4bd4a59bd3db000cc61f0e050f51993176e5bcbf0f93c")
        self.assertEqual(spec.approx_bytes, 4_683_074_560)
        self.assertEqual(gguf_fetch.DEFAULT_KEY, "qwen2.5-7b-instruct-abliterated-q4_k_m")

    def test_9b_is_marked_not_agreed_in_its_label(self):
        for key in gguf_fetch.NOT_AGREED:
            self.assertIn("مش المتفق عليه", gguf_fetch.MODELS[key].label)
        why = gguf_fetch.choose_reason(8, gguf_fetch.choose_key(8))
        self.assertIn("8 جيجا", why)
        self.assertIn("تقدر تغيّره", why)

    def test_override_wins(self):
        self.assertEqual(
            gguf_fetch.choose_key(32, override="huihui-qwen3.5-4b-abliterated-q4_k_m"),
            "huihui-qwen3.5-4b-abliterated-q4_k_m")


class ToolCheckTests(unittest.TestCase):
    """بوابة نداء الأداة: الموديل لازم يطلّع نداء بالشكل الداخلي."""

    class Fake:
        def __init__(self, out):
            self.out = out

        def chat(self, messages, tools=None, **kw):
            return self.out

    def test_valid_call_passes(self):
        from agent.engine_local import tool_call_check
        out = {"content": "", "tool_calls": [{"id": "call_0", "type": "function",
               "function": {"name": "web_search", "arguments": '{"query": "أخبار"}'}}]}
        res = tool_call_check(self.Fake(out))
        self.assertTrue(res["ok"])
        self.assertEqual(res["arguments"], {"query": "أخبار"})

    def test_chat_only_answer_fails_and_keeps_the_raw(self):
        from agent.engine_local import tool_call_check
        res = tool_call_check(self.Fake({"content": "أقدر أقولك الأخبار من غير بحث.",
                                         "tool_calls": []}))
        self.assertFalse(res["ok"])
        self.assertIn("من غير", res["raw"])

    def test_wrong_tool_fails(self):
        from agent.engine_local import tool_call_check
        out = {"content": "", "tool_calls": [{"id": "c", "type": "function",
               "function": {"name": "send_email", "arguments": "{}"}}]}
        self.assertFalse(tool_call_check(self.Fake(out))["ok"])

    def test_tool_call_in_text_is_accepted(self):
        from agent.engine_local import tool_call_check
        out = {"content": '<tool_call>{"name":"web_search","arguments":{"query":"x"}}</tool_call>',
               "tool_calls": []}
        self.assertTrue(tool_call_check(self.Fake(out))["ok"])


if __name__ == "__main__":
    unittest.main()
