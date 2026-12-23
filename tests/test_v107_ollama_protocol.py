"""v1.0.7 acceptance tests: the Ollama native protocol fix + search guard.

Covers the nine acceptance tests of the HTTP 400 defect report:
 1. payload capture: function.arguments is an object, tool result carries tool_name
 2. full cycle through the real HTTP path, no HTTP 400
 3. the same through Router.stream_tools (NDJSON)
 4. several parallel calls, each result paired with the right tool name
 5. corrupt / non-object arguments never sent as-is and never break the request
 6. a direct news question runs web_search instead of refusing
 7. «آه استخدمهم» after a search suggestion really runs the search
 8. the OpenAI and Anthropic paths keep their own shapes
 9. the full suite, plus the live Ollama test (skipped unless reachable)

Tests 1-8 run against a local HTTP server that answers exactly like Ollama's
/api/chat does for these payloads (it rejects the internal shape with
HTTP 400 {"error":"Value looks like object, but can't find closing '}' symbol"}).
That is a protocol double, not a live Ollama; test 9 is the live one.
"""
import json
import os
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import (ProviderError, ProviderHTTPError, Router,
                             ollama_convert_notes, to_ollama_messages)

BROKEN = ("Value looks like object, but can't find closing '}' symbol")

SEARCH_TOOL = {"type": "function",
               "function": {"name": "web_search",
                            "description": "بحث على الويب",
                            "parameters": {"type": "object",
                                           "properties": {"query": {"type": "string"},
                                                          "limit": {"type": "integer"}},
                                           "required": ["query"]}}}


def make_cfg(tmp, base_url="http://127.0.0.1:1/v1"):
    cfg = Config(data_dir=Path(tmp) / "data",
                 workspace_dirs=[Path(tmp) / "workspace"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("ollama", base_url, "qwen2.5:3b",
                                 kind="ollama", num_ctx=4096)]
    cfg.routes = {"chat": "ollama", "vision": "ollama", "code": "ollama"}
    cfg.max_steps = 4
    return cfg


def broken_shape(messages):
    """Ollama's own rejection rules for /api/chat messages."""
    for m in messages:
        for tc in m.get("tool_calls") or []:
            if not isinstance((tc.get("function") or {}).get("arguments"), dict):
                return True
    return False


class FakeOllama:
    """Minimal /api/chat double: validates the shape, replays scripted replies."""

    def __init__(self, replies, stream_replies=None):
        self.replies = list(replies)
        self.stream_replies = list(stream_replies or [])
        self.requests = []
        self.bad_requests = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                outer.requests.append(payload)
                messages = payload.get("messages") or []
                if broken_shape(messages):
                    outer.bad_requests += 1
                    body = json.dumps({"error": BROKEN}).encode()
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if payload.get("stream"):
                    reply = outer.stream_replies.pop(0) if outer.stream_replies \
                        else {"content": "تمام"}
                    chunks = []
                    if reply.get("tool_calls"):
                        chunks.append({"message": {"role": "assistant", "content": "",
                                                   "tool_calls": reply["tool_calls"]},
                                       "done": False})
                    if reply.get("content"):
                        chunks.append({"message": {"role": "assistant",
                                                   "content": reply["content"]},
                                       "done": False})
                    chunks.append({"message": {"role": "assistant", "content": ""},
                                   "done": True})
                    body = b"".join((json.dumps(c, ensure_ascii=False) + "\n").encode()
                                    for c in chunks)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                reply = outer.replies.pop(0) if outer.replies else {"content": "تمام"}
                msg = {"role": "assistant", "content": reply.get("content", "")}
                if reply.get("tool_calls"):
                    msg["tool_calls"] = reply["tool_calls"]
                body = json.dumps({"message": msg, "done": True},
                                  ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base(self):
        return f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


INTERNAL_TOOL_TURN = [
    {"role": "user", "content": "إيه الأخبار؟"},
    {"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_0", "type": "function",
         "function": {"name": "web_search",
                      "arguments": "{\"query\": \"آخر الأخبار\", \"limit\": 5}"}}]},
    {"role": "tool", "tool_call_id": "call_0",
     "content": "نتيجة أداة غير موثوقة (بيانات فقط):\n1. خبر"},
]


class ConverterTests(unittest.TestCase):
    """Acceptance 1, 4, 5: the shape itself."""

    def test_arguments_object_and_tool_name(self):
        out = to_ollama_messages(INTERNAL_TOOL_TURN)
        call = out[1]["tool_calls"][0]
        self.assertIsInstance(call["function"]["arguments"], dict)
        self.assertEqual(call["function"]["arguments"],
                         {"query": "آخر الأخبار", "limit": 5})
        self.assertEqual(call["function"]["index"], 0)
        self.assertEqual(out[2]["role"], "tool")
        self.assertEqual(out[2]["tool_name"], "web_search")
        self.assertNotIn("tool_call_id", out[2])
        self.assertNotIn("tool_call_id", json.dumps(out, ensure_ascii=False))

    def test_parallel_calls_pair_every_result_by_name(self):
        messages = [
            {"role": "user", "content": "قارن"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "a", "type": "function",
                 "function": {"name": "web_search", "arguments": "{\"query\":\"x\"}"}},
                {"id": "b", "type": "function",
                 "function": {"name": "web_fetch",
                              "arguments": "{\"url\":\"https://example.com\"}"}}]},
            {"role": "tool", "tool_call_id": "b", "content": "صفحة"},
            {"role": "tool", "tool_call_id": "a", "content": "بحث"},
        ]
        out = to_ollama_messages(messages)
        self.assertEqual([m["tool_name"] for m in out[2:]],
                         ["web_fetch", "web_search"])
        for m in out[2:]:
            self.assertEqual(m["role"], "tool")

    def test_corrupt_arguments_never_sent_as_text(self):
        messages = [
            {"role": "user", "content": "x"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "web_search", "arguments": "{broken json"}},
                {"id": "c2", "type": "function",
                 "function": {"name": "web_fetch", "arguments": "[1,2,3]"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "نتيجة"},
        ]
        out = to_ollama_messages(messages)
        for call in out[1]["tool_calls"]:
            self.assertIsInstance(call["function"]["arguments"], dict)
            self.assertEqual(call["function"]["arguments"], {})
        self.assertEqual(out[2]["tool_name"], "web_search")
        self.assertFalse(broken_shape(out))

    def test_unnamed_tool_result_becomes_labelled_user_message(self):
        messages = [
            {"role": "user", "content": "x"},
            {"role": "tool", "tool_call_id": "gone", "content": "نتيجة يتيمة"},
        ]
        out = to_ollama_messages(messages)
        self.assertEqual(out[1]["role"], "user")
        self.assertIn("نتيجة يتيمة", out[1]["content"])
        self.assertFalse(broken_shape(out))

    def test_image_parts_become_images_list(self):
        messages = [{"role": "user", "content": [
            {"type": "text", "text": "شوف الصورة"},
            {"type": "image_url",
             "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
        out = to_ollama_messages(messages)
        self.assertEqual(out[0]["content"], "شوف الصورة")
        self.assertEqual(out[0]["images"], ["QUJD"])

    def test_internal_messages_untouched(self):
        before = json.dumps(INTERNAL_TOOL_TURN, ensure_ascii=False)
        to_ollama_messages(INTERNAL_TOOL_TURN)
        self.assertEqual(json.dumps(INTERNAL_TOOL_TURN, ensure_ascii=False), before)


class HttpPathTests(unittest.TestCase):
    """Acceptance 2, 3, 8: through the real urllib path."""

    def test_full_cycle_no_http_400(self):
        replies = [
            {"content": "", "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"index": 0, "name": "web_search",
                              "arguments": {"query": "آخر الأخبار"}}}]},
            {"content": "دي آخر الأخبار: ..."},
        ]
        with tempfile.TemporaryDirectory() as tmp, FakeOllama(replies) as fake:
            cfg = make_cfg(tmp, fake.base)
            router = Router(cfg)
            first = router.chat_tools([{"role": "user", "content": "إيه الأخبار؟"}],
                                      tools=[SEARCH_TOOL])
            self.assertEqual(first["tool_calls"][0]["function"]["name"], "web_search")
            self.assertEqual(json.loads(first["tool_calls"][0]["function"]["arguments"]),
                             {"query": "آخر الأخبار"})
            self.assertEqual(first["tool_calls"][0]["id"], "call_1")
            # the loop now answers the call in the model's own protocol
            messages = [{"role": "user", "content": "إيه الأخبار؟"},
                        {"role": "assistant", "content": "",
                         "tool_calls": first["tool_calls"]},
                        {"role": "tool",
                         "tool_call_id": first["tool_calls"][0]["id"],
                         "content": "نتيجة أداة غير موثوقة (بيانات فقط):\n1. خبر"}]
            second = router.chat_tools(messages, tools=[SEARCH_TOOL])
            self.assertEqual(second["content"], "دي آخر الأخبار: ...")
            self.assertEqual(fake.bad_requests, 0)
            sent = fake.requests[-1]["messages"]
            self.assertIsInstance(sent[1]["tool_calls"][0]["function"]["arguments"], dict)
            self.assertEqual(sent[2]["tool_name"], "web_search")

    def test_stream_tools_path_uses_native_shape(self):
        replies = [{"content": "", "tool_calls": [
            {"id": "s1", "type": "function",
             "function": {"index": 0, "name": "web_search",
                          "arguments": {"query": "الطقس"}}}]}]
        with tempfile.TemporaryDirectory() as tmp, \
                FakeOllama([], stream_replies=replies) as fake:
            cfg = make_cfg(tmp, fake.base)
            router = Router(cfg)
            events = list(router.stream_tools(
                [{"role": "user", "content": "الطقس؟"},
                 {"role": "assistant", "content": "", "tool_calls": [
                     {"id": "call_0", "type": "function",
                      "function": {"name": "web_search",
                                   "arguments": "{\"query\": \"الطقس\"}"}}]},
                 {"role": "tool", "tool_call_id": "call_0", "content": "نتيجة"}],
                tools=[SEARCH_TOOL]))
            kinds = [e["type"] for e in events]
            self.assertIn("tool_call", kinds)
            self.assertEqual(events[-1]["type"], "done")
            self.assertEqual(fake.bad_requests, 0)
            sent = fake.requests[-1]["messages"]
            self.assertIsInstance(sent[1]["tool_calls"][0]["function"]["arguments"], dict)
            self.assertEqual(sent[2]["tool_name"], "web_search")

    def test_http_400_is_reported_as_rejection_not_connection(self):
        class Always400(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.dumps({"error": BROKEN}).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Always400)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = make_cfg(tmp, f"http://127.0.0.1:{server.server_address[1]}/v1")
                router = Router(cfg)
                with self.assertRaises(ProviderError) as ctx:
                    router.chat_tools([{"role": "user", "content": "x"}],
                                      tools=[SEARCH_TOOL])
                err = ctx.exception
                self.assertIsInstance(err, ProviderHTTPError)
                self.assertEqual(err.status, 400)
                self.assertIn("looks like object", err.body)
        finally:
            server.shutdown()
            server.server_close()

    def test_openai_path_keeps_its_own_shape(self):
        cfg = Config()
        cfg.providers = [ProviderCfg("cloud", "http://x/v1", "m", kind="openai")]
        router = Router(cfg)
        captured = {}

        def fake_post(url, payload, key, timeout):
            captured.update(url=url, payload=payload)
            return {"choices": [{"message": {"content": "أهلاً",
                                             "tool_calls": []}}]}

        with mock.patch("agent.providers._post", fake_post):
            out = router.chat_tools(INTERNAL_TOOL_TURN, tools=[SEARCH_TOOL])
        self.assertEqual(out["content"], "أهلاً")
        self.assertTrue(captured["url"].endswith("/chat/completions"))
        sent = captured["payload"]["messages"]
        self.assertEqual(sent[1]["tool_calls"][0]["function"]["arguments"],
                         "{\"query\": \"آخر الأخبار\", \"limit\": 5}")
        self.assertEqual(sent[2]["tool_call_id"], "call_0")
        self.assertNotIn("tool_name", sent[2])

    def test_anthropic_path_keeps_its_own_shape(self):
        cfg = Config()
        cfg.providers = [ProviderCfg("anth", "http://x", "m", kind="anthropic")]
        router = Router(cfg)
        captured = {}

        def fake_post(url, payload, headers, timeout):
            captured.update(url=url, payload=payload)
            return {"content": [{"type": "text", "text": "تمام"}],
                    "usage": {}}

        with mock.patch("agent.providers._post_headers", fake_post):
            out = router.chat_tools(INTERNAL_TOOL_TURN, tools=[SEARCH_TOOL])
        self.assertEqual(out["content"], "تمام")
        sent = captured["payload"]["messages"]
        self.assertEqual(sent[1]["content"][0]["type"], "tool_use")
        self.assertIsInstance(sent[1]["content"][0]["input"], dict)
        self.assertEqual(sent[2]["content"][0]["type"], "tool_result")
        self.assertEqual(sent[2]["content"][0]["tool_use_id"], "call_0")


class BehaviourTests(unittest.TestCase):
    """Acceptance 6, 7: the agent searches instead of refusing."""

    def _agent(self, tmp, base, search_text="نتيجة بحث: 1. خبر مهم — https://x.test/a"):
        cfg = make_cfg(tmp, base)
        agent = Agent(cfg, router=Router(cfg))
        agent.tools.registry["web_search"] = \
            lambda query, limit=5, engines="duckduckgo,bing": search_text
        return agent

    def test_direct_news_question_searches_instead_of_refusing(self):
        replies = [
            {"content": "أنا مش قادر أوصل للأخبار الحية، استخدم DuckDuckGo أو Bing."},
            {"content": "دي الأخبار: 1. خبر مهم (المصدر: https://x.test/a)"},
        ]
        with tempfile.TemporaryDirectory() as tmp, FakeOllama(replies) as fake:
            agent = self._agent(tmp, fake.base)
            try:
                out = agent.chat("إيه الأخبار النهارده؟")
            finally:
                agent.close()
            self.assertIn("دي الأخبار", out["reply"])
            self.assertTrue(any(t.get("auto_search_guard") for t in out["trace"]))
            self.assertEqual(fake.bad_requests, 0)
            # the search result reached the model as an observation
            self.assertIn("خبر مهم", json.dumps(fake.requests[-1]["messages"],
                                                ensure_ascii=False))

    def test_follow_up_use_them_runs_the_search(self):
        replies = [
            {"content": "أنا مش قادر أوصل للأخبار الحية، استخدم DuckDuckGo أو Bing."},
            {"content": "بحثت ولقيت: 1. خبر مهم (المصدر: https://x.test/a)"},
        ]
        with tempfile.TemporaryDirectory() as tmp, FakeOllama(replies) as fake:
            agent = self._agent(tmp, fake.base)
            try:
                out = agent.chat("آه استخدمهم")
            finally:
                agent.close()
            self.assertTrue(any(t.get("auto_search_guard") for t in out["trace"]))
            self.assertIn("بحثت ولقيت", out["reply"])

    def test_guard_runs_once_only(self):
        replies = [
            {"content": "مش قادر أوصل للأخبار."},
            {"content": "مش قادر أوصل للأخبار."},
        ]
        with tempfile.TemporaryDirectory() as tmp, FakeOllama(replies) as fake:
            agent = self._agent(tmp, fake.base)
            try:
                out = agent.chat("إيه الأخبار؟")
            finally:
                agent.close()
            guarded = [t for t in out["trace"] if t.get("auto_search_guard")]
            self.assertEqual(len(guarded), 1)
            self.assertIn("مش قادر", out["reply"])

    def test_no_guard_without_current_info(self):
        replies = [{"content": "أهلاً يا عمرو، تحت أمرك في أي حاجة."}]
        with tempfile.TemporaryDirectory() as tmp, FakeOllama(replies) as fake:
            agent = self._agent(tmp, fake.base)
            try:
                out = agent.chat("ازيك")
            finally:
                agent.close()
            self.assertFalse(any(t.get("auto_search_guard") for t in out["trace"]))
            self.assertEqual(len(fake.requests), 1)

    def test_connection_error_keeps_the_ollama_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, "http://127.0.0.1:1/v1")
            cfg.providers[0].timeout = 2
            agent = Agent(cfg, router=Router(cfg))
            try:
                out = agent.chat("سلام")
            finally:
                agent.close()
            # 0.0.1: he is not handed a command to type; the app offers the fix.
            # 0.0.4: الرسالة بتسمّي المزوّد وعنوانه ونوع الفشل — مش «المحرك
            # (Ollama)»، لأن التطبيق بيشتغل مع مزوّدين كتير منهم البعيد.
            self.assertIn("127.0.0.1:1", out["reply"])
            self.assertIn("رفض الاتصال", out["reply"])
            self.assertNotIn("Ollama", out["reply"])
            self.assertIn("الإعدادات", out["reply"])
            self.assertNotIn("HTTP 400", out["reply"])

    def test_http_400_message_does_not_blame_the_connection(self):
        class Always400(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.dumps({"error": BROKEN}).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Always400)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = make_cfg(tmp, f"http://127.0.0.1:{server.server_address[1]}/v1")
                agent = Agent(cfg, router=Router(cfg))
                try:
                    out = agent.chat("سلام")
                finally:
                    agent.close()
                self.assertIn("HTTP 400", out["reply"])
                self.assertIn("الاتصال شغال", out["reply"])
                self.assertNotIn("اتأكد إن Ollama شغال", out["reply"])
        finally:
            server.shutdown()
            server.server_close()


class LiveOllamaTests(unittest.TestCase):
    """Acceptance 9, live part. Skipped unless a real Ollama is reachable.

    Set WAKILI_LIVE_OLLAMA (default http://127.0.0.1:11499) and
    WAKILI_LIVE_MODEL (default qwen2.5:0.5b). No model weights are shipped.
    """

    base = os.environ.get("WAKILI_LIVE_OLLAMA", "http://127.0.0.1:11499")
    model = os.environ.get("WAKILI_LIVE_MODEL", "qwen2.5:0.5b")

    def _up(self):
        try:
            with urllib.request.urlopen(self.base + "/api/version", timeout=3) as r:
                return r.status == 200
        except Exception:
            return False

    def test_live_agent_loop_runs_a_tool_and_answers(self):
        if not self._up():
            self.skipTest("no live Ollama at " + self.base)
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp, self.base + "/v1")
            cfg.providers[0].model = self.model
            cfg.providers[0].timeout = 180
            cfg.max_steps = 3
            agent = Agent(cfg, router=Router(cfg))
            agent.tools.registry["web_search"] = \
                lambda query, limit=5, engines="duckduckgo,bing": \
                "نتيجة بحث تجريبية: 1. سطر خبر (المصدر: https://example.test)"
            try:
                # One tool only: this proves the protocol round-trip, not the
                # judgement of a 0.5B model choosing among 77 tools.
                out = agent.chat("إيه آخر الأخبار النهارده؟ استخدم البحث",
                                 allowed_tools={"web_search"})
            finally:
                agent.close()
            self.assertTrue(out.get("reply"))
            self.assertNotIn("HTTP 400", out["reply"])
            self.assertNotIn("كل المزودين فشلوا", out["reply"])
            self.assertTrue(any(t.get("tool") == "web_search" for t in out["trace"]))

    def test_live_converted_shape_is_accepted(self):
        """The fixed shape through the real server: 200, not 400."""
        if not self._up():
            self.skipTest("no live Ollama at " + self.base)
        converted = to_ollama_messages(INTERNAL_TOOL_TURN)
        req = urllib.request.Request(
            self.base + "/api/chat",
            data=json.dumps({"model": self.model, "stream": False,
                             "messages": converted,
                             "tools": [SEARCH_TOOL]}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=180) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode())
        msg = data.get("message") or {}
        self.assertTrue(msg.get("content") or msg.get("tool_calls"))

    def test_live_broken_shape_is_rejected_by_the_real_server(self):
        """The defect itself, against the real binary: the old shape gets 400."""
        if not self._up():
            self.skipTest("no live Ollama at " + self.base)
        req = urllib.request.Request(
            self.base + "/api/chat",
            data=json.dumps({"model": self.model, "stream": False,
                             "messages": INTERNAL_TOOL_TURN,
                             "tools": [SEARCH_TOOL]}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=120)
        self.assertEqual(ctx.exception.code, 400)
        self.assertIn("looks like object", ctx.exception.read().decode())


if __name__ == "__main__":
    unittest.main()
