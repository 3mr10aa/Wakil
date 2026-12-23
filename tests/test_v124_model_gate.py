"""0.0.1 — a missing model must stop the send, not reach him as a raw 400.

The defect: the engine answered, the app sent anyway, and he read
    المحرك رد بخطأ HTTP 400: تفصيل: {"error":"model \"qwen2.5:3b\" not found"}
on the screen. These tests hold the two rules that came out of it:
the send is gated on the model being installed, and any engine error reaches
him as one Arabic sentence with the raw text kept for «تفاصيل».
"""
from __future__ import annotations

import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from agent.config import Config, ProviderCfg
from agent.loop import Agent, _failure_detail, _provider_failure_message
from agent.models_catalog import ModelPuller
from agent.providers import ProviderHTTPError


def make_agent(root: Path) -> Agent:
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "ws").mkdir(parents=True, exist_ok=True)
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.resolve_paths()
    cfg.providers = [ProviderCfg("ollama", "http://localhost:11434/v1",
                                 "qwen2.5:3b", kind="ollama")]
    return Agent(cfg)


class GateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        # لقطة حالة المحرك عند البدء عملية مشتركة على مستوى الوحدة: تست سابق
        # بيخلي فيها قايمة موديلات قديمة، فالبوابة تقراها بدل المحرك المزيّف
        # وتفشل في الترتيب الكامل وهي عدّية لوحدها.
        from agent import engine as _engine
        _engine._STATUS_SNAPSHOT = None
        _engine._STATUS_SNAPSHOT_AT = 0.0
        self.addCleanup(lambda: setattr(_engine, "_STATUS_SNAPSHOT", None))
        self.agent = make_agent(self.root)
        self.addCleanup(self.agent.close)

    def test_a_missing_model_blocks_the_send(self):
        with mock.patch("agent.engine.find_binary", return_value=Path("/fake/ollama")), \
             mock.patch("agent.engine.Engine.visible_models", return_value=[]), \
             mock.patch("agent.model_store.installed_from_disk", return_value=[]), \
             mock.patch.object(self.agent.router, "chat_tools",
                               side_effect=AssertionError("engine was called")):
            result = self.agent.chat("مرحبا")
        self.assertEqual(result["failure"]["kind"], "model_missing")
        self.assertEqual(result["failure"]["model"], "qwen2.5:3b")
        self.assertIn("مش متثبّت", result["reply"])
        self.assertNotIn("400", result["reply"])

    def test_an_installed_model_is_not_blocked(self):
        # العزل: لقطة الموديلات بتتقاس عند البدء وبتفضل في الذاكرة بين
        # الاختبارات، فلقطة فاضية من اختبار تاني كانت بتخلي البوابة ترفض.
        from agent import engine as _e
        _e._STATUS_SNAPSHOT = None
        _e._STATUS_SNAPSHOT_AT = 0.0
        with mock.patch("agent.engine.find_binary", return_value=Path("/fake/ollama")), \
             mock.patch("agent.engine.Engine.visible_models",
                        return_value=["qwen2.5:3b"]):
            self.assertEqual(self.agent._local_model_gate(), "")

    def test_a_different_installed_model_still_blocks(self):
        with mock.patch("agent.engine.find_binary", return_value=Path("/fake/ollama")), \
             mock.patch("agent.engine.Engine.visible_models",
                        return_value=["qwen2.5:7b"]):
            self.assertEqual(self.agent._local_model_gate(), "qwen2.5:3b")

    def test_no_engine_at_all_does_not_gate(self):
        with mock.patch("agent.engine.find_binary", return_value=None):
            self.assertEqual(self.agent._local_model_gate(), "")


class ErrorTextTests(unittest.TestCase):
    def _http_error(self, body: str, status: int = 400) -> ProviderHTTPError:
        err = ProviderHTTPError(f"HTTP {status}")
        err.status = status
        err.body = body
        return err

    def test_a_missing_model_error_becomes_one_sentence(self):
        err = self._http_error('{"error":"model \\"qwen2.5:3b\\" not found"}')
        message = _provider_failure_message(err)
        self.assertIn("qwen2.5:3b", message)
        self.assertNotIn("{", message)
        self.assertNotIn("400", message.split(".")[0])
        detail = _failure_detail(err)
        self.assertEqual(detail["kind"], "model_missing")
        self.assertEqual(detail["model"], "qwen2.5:3b")

    def test_other_engine_errors_keep_their_text_out_of_the_sentence(self):
        err = self._http_error('{"error":"Value looks like object"}')
        message = _provider_failure_message(err)
        self.assertNotIn("Value looks like object", message)
        self.assertEqual(_failure_detail(err)["kind"], "provider_http")


class ProgressTests(unittest.TestCase):
    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _opener(self, lines):
        return lambda request, timeout=0: self.Resp(b"".join(lines))

    def test_progress_carries_size_percent_and_a_message(self):
        lines = [b'{"status":"downloading","total":2000000000,"completed":1000000000}\n',
                 b'{"status":"success"}\n']
        # مفيش مجلد موديلات هنا: التست ده عن التقدّم نفسه. التحقق بعد
        # التنزيل ليه تستاته في test_v130_default_model.py.
        puller = ModelPuller(base_url="http://127.0.0.1:11502",
                             opener=self._opener(lines), models_dir="")
        self.assertTrue(puller.start("qwen2.5:3b")["ok"])
        for _ in range(100):
            if puller.state["done"]:
                break
            time.sleep(0.02)
        self.assertTrue(puller.state["ok"])
        self.assertGreaterEqual(puller.state["percent"], 50)
        self.assertEqual(puller.state["total"], 2000000000)
        self.assertTrue(puller.state["message"])

    def test_the_pull_is_addressed_to_our_engine_not_a_subprocess(self):
        lines = [b'{"status":"success"}\n']
        asked = {}

        def opener(request, timeout=0):
            asked["url"] = request.full_url
            return self.Resp(b"".join(lines))

        puller = ModelPuller(base_url="http://127.0.0.1:11502", opener=opener)
        puller.start("qwen2.5:3b")
        for _ in range(100):
            if puller.state["done"]:
                break
            time.sleep(0.02)
        self.assertEqual(asked["url"], "http://127.0.0.1:11502/api/pull")

    def test_an_unknown_model_is_refused_before_any_download(self):
        puller = ModelPuller(base_url="http://127.0.0.1:11502",
                             opener=lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran")))
        result = puller.start("not-a-catalog-model")
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()
