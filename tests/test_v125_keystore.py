"""0.0.1 — مفاتيح المزودين متخزنة مشفّرة على الجهاز، ومش بترجع نص صريح.

قرار أمرو ٢٢ ديسمبر ٢٠٢٦: المفاتيح تتخزن على جهازه، مشفّرة، جوّه مجلد
البرنامج، وصفحة المفاتيح تعرض مقنّع + نقطة حالة + آخر فحص + آخر نجاح،
وتستبدل في مكانه، وتحذف بتأكيد.

التستات دي بتحرس الحاجات اللي لو كدبت تبقى مصيبة:
* المفتاح مش موجود في الملف بأي شكل نصّي.
* المفتاح بيعيش بعد إعادة التشغيل (عملية جديدة بتقرا نفس الملف).
* ملف منسوخ من حساب/جهاز تاني مش بيفتح، وما بيرجعش فاضي في صمت.
* الواجهة ما بتشوفش المفتاح أبداً، المقنّع بس.
* المخزن بيسابق متغيّر البيئة، والاحتياطي لسه شغال.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent import keystore
from agent.config import Config, ProviderCfg
from agent.keystore import KeystoreError, KeyStore, mask


KEY = "sk-test-9f2b7c41aa8e4d5cbb01"
OTHER = "sk-live-0a1b2c3d4e5f60718293"

def _have_crypto() -> bool:
    """المخزن المشفّر محتاج مكتبة تشفير على النظام. لو مش موجودة، التستات دي
    بتتخطّى بسبابها بدل ما تبان كأنها فشل في الكود."""
    try:
        import cryptography  # noqa: F401
        return True
    except Exception:
        try:
            import Crypto  # noqa: F401
            return True
        except Exception:
            return False


_WHY = "مكتبة تشفير غير متسطّبة في البيئة دي (cryptography / pycryptodome)"


@unittest.skipUnless(_have_crypto(), _WHY)
class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.ks = KeyStore(self.root)

    def raw(self) -> bytes:
        return (self.root / "keys" / "keys.bin").read_bytes()


class PlaintextTests(Base):
    def test_file_holds_no_plaintext(self):
        self.ks.add("groq", KEY)
        raw = self.raw()
        self.assertNotIn(KEY.encode(), raw)
        self.assertNotIn(KEY[:8].encode(), raw)
        self.assertNotIn(KEY[-8:].encode(), raw)

    def test_nothing_plaintext_on_disk_anywhere(self):
        self.ks.add("groq", KEY)
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(KEY.encode(), path.read_bytes(),
                                 "%s فيه المفتاح صريح" % path)

    def test_public_view_never_carries_the_key(self):
        item = self.ks.add("groq", KEY)
        blob = json.dumps({"item": item, "items": self.ks.items()},
                          ensure_ascii=False)
        self.assertNotIn(KEY, blob)
        self.assertEqual(item["masked"], mask(KEY))
        self.assertIn("…", item["masked"])
        self.assertEqual(item["fingerprint"], keystore.fingerprint(KEY))

    def test_short_key_is_refused(self):
        with self.assertRaises(KeystoreError):
            self.ks.add("groq", "abc")

    def test_key_with_space_is_refused(self):
        with self.assertRaises(KeystoreError):
            self.ks.add("groq", "sk-abc def ghijkl")


class RestartTests(Base):
    def test_key_survives_a_new_process_view(self):
        self.ks.add("groq", KEY)
        # مخزن جديد من نفس المجلد = نفس اللي بيحصل بعد إعادة تشغيل البرنامج
        fresh = KeyStore(self.root)
        self.assertEqual(fresh.get("groq"), KEY)
        self.assertEqual([i["provider"] for i in fresh.items()], ["groq"])

    def test_store_object_is_used_by_config(self):
        self.ks.add("groq", KEY)
        cfg = Config(data_dir=self.root / "data",
                     workspace_dirs=[self.root / "ws"])
        cfg.providers = [ProviderCfg("groq", "https://api.groq.com/openai/v1",
                                     "llama-3.1-8b-instant")]
        with mock.patch.object(Config, "package_root",
                               staticmethod(lambda: self.root)):
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("GROQ_API_KEY", None)
                self.assertEqual(cfg.provider_key(cfg.providers[0]), KEY)
                # ومتغيّر البيئة لسه احتياطي لما المخزن فاضي
                os.environ["GROQ_API_KEY"] = OTHER
                self.assertEqual(cfg.provider_key(cfg.providers[0]), KEY)
                cfg.providers[0].name = "openrouter"
                self.assertEqual(cfg.provider_key(cfg.providers[0]), "")

    def test_env_key_used_when_store_has_none(self):
        cfg = Config(data_dir=self.root / "data",
                     workspace_dirs=[self.root / "ws"])
        pr = ProviderCfg("groq", "https://api.groq.com/openai/v1", "x",
                         api_key_env="GROQ_API_KEY")
        cfg.providers = [pr]
        with mock.patch.object(Config, "package_root",
                               staticmethod(lambda: self.root)):
            with mock.patch.dict(os.environ, {"GROQ_API_KEY": OTHER}):
                self.assertEqual(cfg.provider_key(pr), OTHER)


class ForeignMachineTests(Base):
    def test_copied_file_from_another_account_does_not_open(self):
        """ملف اتنسخ من جهاز/حساب تاني: بيقول كده، مش بيرجع فاضي في صمت."""
        self.ks.add("groq", KEY)
        path = self.root / "keys" / "keys.bin"
        env = json.loads(path.read_text(encoding="utf-8"))
        # نفس الشكل، ونص مشفّر مش بتاعنا (زي ما هو الحال لو الحد فكّه على جهاز تاني)
        env["blob"] = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
        path.write_text(json.dumps(env), encoding="utf-8")
        fresh = KeyStore(self.root)
        with self.assertRaises(KeystoreError):
            fresh.items()
        # الراوتر ما بيقعش: بيرجع «مفيش مفتاح»، والصفحة هي اللي بتسمّي السبب
        self.assertEqual(keystore.key_for(self.root, "groq"), "")

    def test_corrupt_file_is_named_not_ignored(self):
        (self.root / "keys").mkdir(parents=True, exist_ok=True)
        (self.root / "keys" / "keys.bin").write_text("{not json", encoding="utf-8")
        with self.assertRaises(KeystoreError):
            KeyStore(self.root).items()

    def test_no_protector_means_refusal_not_plaintext(self):
        store = KeyStore(self.root, protector="none")
        with self.assertRaises(KeystoreError):
            store.add("groq", KEY)
        self.assertFalse((self.root / "keys" / "keys.bin").exists())


class ManageTests(Base):
    def test_replace_in_place_keeps_one_row_and_resets_state(self):
        first = self.ks.add("groq", KEY)
        self.ks.set_status(first["id"], "ok")
        self.assertTrue(self.ks.items()[0]["last_success"])
        second = self.ks.add("groq", OTHER)
        self.assertEqual(second["id"], first["id"])          # نفس المكان
        self.assertEqual(len(self.ks.items()), 1)
        self.assertEqual(second["status"], "untested")
        self.assertEqual(second["last_success"], 0)
        self.assertEqual(self.ks.get("groq"), OTHER)

    def test_delete_needs_the_id_and_removes_the_key(self):
        item = self.ks.add("groq", KEY)
        self.assertFalse(self.ks.remove("key-nope"))
        self.assertTrue(self.ks.remove(item["id"]))
        self.assertEqual(self.ks.items(), [])
        self.assertEqual(self.ks.get("groq"), "")
        self.assertNotIn(KEY.encode(), self.raw())

    def test_status_is_persisted(self):
        item = self.ks.add("groq", KEY)
        self.ks.set_status(item["id"], "invalid", "المزود رفض المفتاح")
        fresh = KeyStore(self.root)
        got = fresh.items()[0]
        self.assertEqual(got["status"], "invalid")
        self.assertEqual(got["status_label"], "المفتاح مرفوض")
        self.assertTrue(got["last_check"])


@unittest.skipUnless(_have_crypto(), _WHY)
class CheckTests(unittest.TestCase):
    def test_verdicts_from_status_codes(self):
        pr = ProviderCfg("groq", "https://api.groq.com/openai/v1", "m")
        cases = {200: "ok", 401: "invalid", 403: "invalid", 429: "quota",
                 500: "unreachable", 0: "unreachable"}
        for code, want in cases.items():
            with mock.patch.object(keystore, "_http_status",
                                   return_value=(code, "")):
                self.assertEqual(keystore.check_key(pr, "sk-x")["status"], want,
                                 "كود %s" % code)

    def test_400_with_key_named_is_invalid_not_network(self):
        pr = ProviderCfg("google", "https://generativelanguage.googleapis.com/v1beta", "m")
        with mock.patch.object(keystore, "_http_status",
                               return_value=(400, '{"error":"API key not valid"}')):
            self.assertEqual(keystore.check_key(pr, "sk-x")["status"], "invalid")
        with mock.patch.object(keystore, "_http_status",
                               return_value=(400, '{"error":"bad request"}')):
            self.assertEqual(keystore.check_key(pr, "sk-x")["status"], "unreachable")

    def test_messages_are_arabic_one_liners(self):
        pr = ProviderCfg("groq", "https://api.groq.com/openai/v1", "m")
        for code in (200, 401, 429, 500):
            with mock.patch.object(keystore, "_http_status",
                                   return_value=(code, "")):
                msg = keystore.check_key(pr, "sk-x")["message"]
                self.assertTrue(msg.strip())
                self.assertNotIn("\n", msg)


if __name__ == "__main__":
    unittest.main()
