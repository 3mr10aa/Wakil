"""0.0.1 — تبريد بنطاق (مزود، موديل، مفتاح)، وسجل محاولة لكل نداء.

السياسة المكتوبة كانت بتقول (مزود + موديل + مفتاح)، والكود كان بيبرد بالمزود
بس: موديل فشل كان بيوقف موديل تاني على نفس المزود. والمرحلة ٣ في الخطة
بتقيس البندين دول.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.config import Config, ProviderCfg
from agent.providers import ProviderHTTPError, Router


def make_router(providers, transport) -> Router:
    root = Path(tempfile.mkdtemp())
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.providers = providers
    router = Router(cfg, transport=transport)
    router._tmp = root
    return router


class ScopeTests(unittest.TestCase):
    def tearDown(self):
        for name in list(getattr(self, "_roots", [])):
            shutil.rmtree(name, True)

    def test_a_failure_cools_only_that_model_and_key(self):
        a = ProviderCfg("p", "http://p/v1", "model-a")
        b = ProviderCfg("p", "http://p/v1", "model-b")
        router = make_router([a, b], lambda pr, m, s: "ok")
        router._mark_failure(a, ProviderHTTPError("boom", status=500), "model-a")
        self.assertGreater(router.cooling(a), 0)
        self.assertEqual(router.cooling(b), 0.0)

    def test_a_different_key_is_a_different_scope(self):
        pr = ProviderCfg("p", "http://p/v1", "m", api_key_env="A_KEY")
        router = make_router([pr], lambda p, m, s: "ok")
        with mock.patch.dict("os.environ", {"A_KEY": "key-one"}):
            router._mark_failure(pr, ProviderHTTPError("bad", status=401), "m")
            self.assertGreater(router.cooling(pr), 0)
        with mock.patch.dict("os.environ", {"A_KEY": "key-two"}):
            self.assertEqual(router.cooling(pr), 0.0)

    def test_retry_after_is_honoured(self):
        pr = ProviderCfg("p", "http://p/v1", "m")
        router = make_router([pr], lambda p, m, s: "ok")
        router._mark_failure(pr, ProviderHTTPError("slow down", status=429,
                                                   retry_after=45), "m")
        self.assertGreaterEqual(router.cooling(pr), 40)

    def test_a_cooled_provider_is_skipped_in_the_chain(self):
        a = ProviderCfg("a", "http://a/v1", "m-a")
        b = ProviderCfg("b", "http://b/v1", "m-b")
        router = make_router([a, b], lambda p, m, s: "ok")
        router._mark_failure(a, ProviderHTTPError("boom", status=500), "m-a")
        names = [p.name for p in router.chain_for("chat")]
        self.assertNotIn("a", names)
        self.assertIn("b", names)


class AttemptLogTests(unittest.TestCase):
    def test_one_row_per_attempt_with_key_id_and_latency(self):
        good = ProviderCfg("good", "http://g/v1", "m", api_key_env="K")
        bad = ProviderCfg("bad", "http://b/v1", "m", api_key_env="K")

        def transport(pr, messages, stream):
            if pr.name == "bad":
                raise ProviderHTTPError("nope", status=401)
            return "تم"

        router = make_router([bad, good], transport)
        with mock.patch.dict("os.environ", {"K": "sk-test-123"}):
            router.cfg.routes = {"chat": "bad"}   # المفضّل الأول عشان يجرب الفاشل قبل السليم
            router.chat_tools([{"role": "user", "content": "هاي"}])
        rows = router.attempts()
        self.assertGreaterEqual(len(rows), 2)
        failed = [r for r in rows if not r["ok"]]
        passed = [r for r in rows if r["ok"]]
        self.assertTrue(failed and passed)
        self.assertEqual(failed[0]["provider"], "bad")
        self.assertEqual(failed[0]["code"], "401")
        self.assertTrue(failed[0]["answered"])      # المزود رد ورفض
        self.assertEqual(passed[0]["provider"], "good")
        for row in rows:
            self.assertEqual(row["key_id"], failed[0]["key_id"])
            self.assertNotEqual(row["key_id"], "none")
            self.assertIn("latency_ms", row)
            self.assertEqual(len(row["key_id"]), 8)

    def test_the_key_itself_never_appears_in_the_log(self):
        pr = ProviderCfg("p", "http://p/v1", "m", api_key_env="K")

        def transport(p, m, s):
            raise ProviderHTTPError("bad key sk-secret-999", status=401)

        router = make_router([pr], transport)
        with mock.patch.dict("os.environ", {"K": "sk-secret-999"}):
            with self.assertRaises(Exception):
                router.chat_tools([{"role": "user", "content": "x"}])
        blob = str(router.attempts())
        self.assertNotIn("sk-secret-999", blob)


if __name__ == "__main__":
    unittest.main()
