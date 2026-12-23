"""طبقة HTTP — ٢٣ ديسمبر.

عيبان بإعادة إنتاج:
١. جسم طلب ناقص (العميل قطع الاتصال في النص) كان يترد عليه «JSON غير صالح»
   — يعني «بياناتك غلط» بدل «طلبك وصل ناقص».
٢. أي استثناء غير متوقع جوه مسار كان يقفل الاتصال من غير أي رد، فالموبايل
   يقول «مشكلة في الشبكة» من غير سبب.
"""
import io
import types
import unittest

from agent.server import make_handler


def _handler():
    cfg = types.SimpleNamespace(
        max_request_bytes=1 << 20, connection_timeout_seconds=5.0,
        allowed_hosts=[], tls_proxy=False)
    agent = types.SimpleNamespace(cfg=cfg)
    cls = make_handler(agent, None)
    h = cls.__new__(cls)
    h._responded = False
    h.responses = []
    def _fake_json(obj, code=200, extra_headers=None):
        h._responded = True                     # زي _json الحقيقية
        h.responses.append((code, obj))

    h._json = _fake_json
    h._path = lambda: "/api/test"
    h.headers = {}
    return h


class ShortBodyTests(unittest.TestCase):
    def test_a_truncated_body_says_it_is_truncated(self):
        h = _handler()
        h.headers = {"Content-Length": "10"}
        h.rfile = io.BytesIO(b"abc")
        data = h._read_json()
        self.assertIsNone(data)
        code, body = h.responses[-1]
        self.assertEqual(code, 400)
        self.assertIn("ناقص", body["error"])
        self.assertIn("3", body["error"])
        self.assertIn("10", body["error"])

    def test_invalid_json_still_says_invalid_json(self):
        h = _handler()
        h.headers = {"Content-Length": "3"}
        h.rfile = io.BytesIO(b"abc")
        self.assertIsNone(h._read_json())
        code, body = h.responses[-1]
        self.assertEqual(code, 400)
        self.assertIn("JSON غير صالح", body["error"])


class HandlerGuardTests(unittest.TestCase):
    def test_an_unexpected_exception_becomes_a_clear_500(self):
        h = _handler()

        def boom():
            raise RuntimeError("حاجة وقعت")

        h._guarded(boom)
        code, body = h.responses[-1]
        self.assertEqual(code, 500)
        self.assertIn("خطأ داخلي", body["error"])
        self.assertIn("RuntimeError", body["error"])

    def test_a_normal_response_is_untouched(self):
        h = _handler()
        h._guarded(lambda: h._json({"ok": True}))
        self.assertEqual(h.responses[-1], (200, {"ok": True}))

    def test_no_second_response_after_headers_went_out(self):
        h = _handler()

        def half_then_boom():
            h._json({"partial": True})
            raise RuntimeError("بعد ما اترد")

        h._guarded(half_then_boom)
        self.assertEqual(len(h.responses), 1, "مايبعتش رد تاني على نفس الاتصال")

    def test_a_client_disconnect_is_not_reported_as_a_server_error(self):
        h = _handler()

        def gone():
            raise BrokenPipeError("العميل قفل")

        h._guarded(gone)
        self.assertEqual(h.responses, [])


if __name__ == "__main__":
    unittest.main()
