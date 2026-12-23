"""v1.0.55 — رسايل الخطأ بتقول السبب الحقيقي، ومفيش اسم محرك ثابت.

اللي اتصلح (تقرير مراجعة ٢٣ ديسمبر):
* نداء المراجع اللي بيرمي استثناء كان بيتسجل «قرار المراجع غير مفهوم».
* «مش قادر أوصل للمحرك (Ollama)» كانت بتطلع لأي مزوّد بعيد.
* `stop_reason` كان إنجليزي وبيتسرّب لتقرير عربي.
* رسايل ٢/٣/٤/١١/١٣ كانت بتقول النوع بس من غير الرقم/النص.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import mkdtemp

from agent.loop import _connection_kind, _provider_failure_message
from agent.providers import ProviderError, ProviderHTTPError


class ProviderMessageTests(unittest.TestCase):
    def test_a_connection_failure_names_the_host_and_the_kind(self):
        err = ProviderError("https://api.example.test/v1/chat/completions: timed out")
        msg = _provider_failure_message(err)
        self.assertIn("api.example.test", msg)
        self.assertIn("مهلة", msg)
        self.assertNotIn("Ollama", msg)
        self.assertNotIn("أولاما", msg)

    def test_each_connection_kind_says_what_it_is(self):
        cases = {
            "timed out": "مهلة",
            "Connection refused": "رفض الاتصال",
            "Name or service not known": "DNS",
            "certificate verify failed": "شهادة",
        }
        for text, expected in cases.items():
            self.assertIn(expected, _connection_kind(ProviderError(text)), text)

    def test_rate_limit_is_named_as_rate_limit_not_a_generic_error(self):
        err = ProviderHTTPError("x: HTTP 429", 429, '{"error":"FREE_LIMIT"}',
                                "https://api.example.test/v1", retry_after=30)
        msg = _provider_failure_message(err)
        self.assertIn("429", msg)
        self.assertIn("حد المعدل", msg)
        self.assertIn("30", msg)
        self.assertIn("api.example.test", msg)

    def test_auth_and_server_errors_are_told_apart(self):
        auth = _provider_failure_message(
            ProviderHTTPError("x", 401, "", "https://api.example.test/v1"))
        self.assertIn("الصلاحية", auth)
        down = _provider_failure_message(
            ProviderHTTPError("x", 503, "", "https://api.example.test/v1"))
        self.assertIn("عطل داخلي", down)
        bad = _provider_failure_message(
            ProviderHTTPError("x", 400, "", "https://api.example.test/v1"))
        self.assertIn("شكل الطلب", bad)

    def test_a_missing_model_names_the_model_and_the_provider(self):
        body = json.dumps({"error": 'model "qwen2.5:7b" not found'})
        msg = _provider_failure_message(
            ProviderHTTPError("x", 404, body, "https://api.example.test/v1"))
        self.assertIn("qwen2.5:7b", msg)
        self.assertIn("api.example.test", msg)


def make_layer():
    from agent.config import Config, ProviderCfg
    from agent.loop import Agent
    from agent.mission import MissionLayer, MissionPolicy
    from agent.providers import Router

    root = Path(mkdtemp())
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "mock-model")]
    agent = Agent(cfg, router=Router(cfg, transport=lambda *a, **k: "تم"))
    layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
    mid = layer.store.create(
        "مهمة", [{"id": "s1", "title": "خطوة", "role": "coder", "depends_on": [],
                  "check": "الأثر موجود"}], {"max_parallel": 1})
    return agent, layer, mid


class ReviewerMessageTests(unittest.TestCase):
    def setUp(self):
        self.agent, self.layer, self.mid = make_layer()
        self.step = self.layer.store.steps(self.mid)[0]

    def tearDown(self):
        self.layer.close()
        self.agent.close()

    def test_a_crashing_reviewer_call_is_reported_as_an_exception_not_a_vague_decision(self):
        def boom(*a, **k):
            raise TypeError("run_subagent() got an unexpected keyword argument")
        self.agent.model_call = boom
        out = self.layer._review(self.mid, self.step, "فشل", [])
        self.assertEqual(out["action"], "stop")
        self.assertIn("TypeError", out["reason"])
        self.assertIn("unexpected keyword argument", out["reason"])
        self.assertNotIn("غير مفهوم", out["reason"])

    def test_an_unparseable_decision_keeps_the_raw_reply(self):
        self.agent.model_call = lambda *a, **k: "مش عارف أقرر"
        out = self.layer._review(self.mid, self.step, "فشل", [])
        self.assertIn("غير مفهوم", out["reason"])
        self.assertIn("مش عارف أقرر", out["reason"])

    def test_a_crashing_judge_call_says_why(self):
        self.agent.model_call = lambda *a, **k: (_ for _ in ()).throw(
            ProviderError("https://api.example.test/v1: HTTP 429"))
        verdict, reason = self.layer._judge(self.mid, self.step, [], {})
        self.assertEqual(verdict, "evidence_only")
        self.assertIn("ProviderError", reason)
        self.assertIn("429", reason)


class StopReasonTests(unittest.TestCase):
    def test_the_stop_reason_in_the_report_is_arabic(self):
        agent, layer, mid = make_layer()
        try:
            layer.store.set_step(mid, 0, status="failed", note="مفيش أثر")
            layer.store.set_mission(mid, status="running")
            out = layer._finish(mid)
            state = layer.store.get(mid)
            reason = str(state.get("stop_reason") or "")
            self.assertTrue(reason, state)
            self.assertFalse(any(ch.isascii() and ch.isalpha() for ch in reason),
                             f"stop_reason فيه حروف إنجليزية: {reason!r}")
        finally:
            layer.close()
            agent.close()


if __name__ == "__main__":
    unittest.main()
