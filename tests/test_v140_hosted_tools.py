"""v1.0.40 — موديل مستضاف بينادي أدوات البرنامج الحقيقية.

تلات حالات بتتقاس على سيرفر HTTP حقيقي (مش transport مزيّف) لأن السؤال
الحقيقي هو: إيه اللي بيتبعت على الشبكة فعلاً، وإيه اللي بيتنفذ.

1. مزود بيدعم tools → بياخد مخطط الأدوات فعلاً، والنداء بيُنفذ بأداة حقيقية.
2. مزود بيرفض tools (400) → البرنامج بيرجع لبروتوكول JSON في الـsystem،
   والأداة بتتنفذ برضه.
3. موديل بيرد كلام من غير أداة → مفيش تنفيذ ومفيش ادّعاء نجاح.
"""
from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import mkdtemp

from agent.config import Config, ProviderCfg
from agent.loop import Agent


class FakeProvider:
    """مزود OpenAI-compatible وهمي بيسجّل كل طلب، وبيرد حسب السيناريو."""

    def __init__(self, mode: str):
        self.mode = mode            # native | reject_tools | prose
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                outer.requests.append(body)
                has_tools = bool(body.get("tools"))
                if outer.mode == "reject_tools" and has_tools:
                    payload = {"error": {"message":
                                         "tools are not supported by this model",
                                         "type": "invalid_request_error"}}
                    data = json.dumps(payload).encode()
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if outer.mode == "native" and has_tools and not outer._saw_tool_result(body):
                    message = {"role": "assistant", "content": "",
                               "tool_calls": [{
                                   "id": "call_1", "type": "function",
                                   "function": {"name": "read_file",
                                                "arguments": json.dumps(
                                                    {"path": "notes.txt"})}}]}
                elif outer.mode == "native":
                    message = {"role": "assistant",
                               "content": "الملف بيقول: مرحبًا"}
                elif outer.mode == "reject_tools":
                    if outer._saw_tool_result(body):
                        message = {"role": "assistant",
                                   "content": "الملف بيقول: مرحبًا"}
                    else:
                        message = {"role": "assistant", "content": json.dumps(
                            {"tool": "read_file", "args": {"path": "notes.txt"}},
                            ensure_ascii=False)}
                else:
                    message = {"role": "assistant",
                               "content": "أهلاً، إزيك؟"}
                data = json.dumps({"choices": [{"message": message}],
                                   "usage": {}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def _saw_tool_result(body: dict) -> bool:
        return any(m.get("role") == "tool" for m in body.get("messages", []))

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class HostedToolCallingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(mkdtemp())
        (self.tmp / "ws").mkdir()
        (self.tmp / "ws" / "notes.txt").write_text("مرحبًا من الملف", encoding="utf-8")
        self.providers: list[FakeProvider] = []

    def tearDown(self) -> None:
        for p in self.providers:
            p.close()

    def _agent(self, mode: str) -> tuple[Agent, FakeProvider]:
        provider = FakeProvider(mode)
        self.providers.append(provider)
        cfg = Config(data_dir=self.tmp / "data", workspace_dirs=[self.tmp / "ws"])
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.providers = [ProviderCfg("hosted", f"http://127.0.0.1:{provider.port}/v1",
                                     "hosted-model")]
        cfg.content_grade = "public"      # المحتوى ده مش خاص: مفيش سبب يمنع المستضاف
        return Agent(cfg), provider

    def test_a_hosted_model_gets_the_real_tool_schema_and_its_call_executes(self):
        agent, provider = self._agent("native")
        try:
            out = agent.chat("اقرأ notes.txt")
        finally:
            agent.close()
        first = provider.requests[0]
        names = [t["function"]["name"] for t in first.get("tools", [])]
        self.assertIn("read_file", names, "مخطط الأدوات مااتبعتش للمزود")
        self.assertEqual(first.get("tool_choice"), "auto")
        trace = out.get("trace") or []
        self.assertTrue(any(t.get("tool") == "read_file" for t in trace),
                        f"الأداة مااتنفذتش: {trace}")
        self.assertIn("مرحبًا من الملف", json.dumps(trace, ensure_ascii=False))
        self.assertIn("مرحبًا", out.get("reply", ""))

    def test_a_model_that_rejects_tools_still_runs_them_through_the_json_protocol(self):
        agent, provider = self._agent("reject_tools")
        try:
            out = agent.chat("اقرأ notes.txt")
        finally:
            agent.close()
        self.assertTrue(provider.requests[0].get("tools"), "المفروض نحاول tools الأول")
        self.assertTrue(any(not r.get("tools") for r in provider.requests),
                        "مافيش محاولة بدون tools بعد الرفض")
        system = provider.requests[-1]["messages"][0]["content"]
        self.assertIn('{"tool": "اسم_الأداة"', system,
                      "بروتوكول JSON مش في الـsystem")
        trace = out.get("trace") or []
        self.assertTrue(any(t.get("tool") == "read_file" for t in trace),
                        f"الأداة مااتنفذتش في مسار الاحتياط: {trace}")
        self.assertIn("مرحبًا من الملف", json.dumps(trace, ensure_ascii=False))

    def test_prose_without_a_tool_call_never_claims_a_tool_ran(self):
        agent, provider = self._agent("prose")
        try:
            out = agent.chat("اقرأ notes.txt")
        finally:
            agent.close()
        self.assertEqual(out.get("trace"), [])
        self.assertNotIn("read_file", json.dumps(out, ensure_ascii=False))


class ToolGuidanceDriftTests(unittest.TestCase):
    """كل أداة مسجّلة لازم تقول للموديل إزاي يناديها.

    أداة من غير تعليمات بتوصل للموديل بوصف «أداة» ووسائط فاضية، فمستحيل
    يناديها صح في مسار JSON — يعني أداة موجودة ومش قابلة للاستخدام.
    """

    def test_every_registered_tool_has_guidance(self):
        from tempfile import mkdtemp as _mk
        from agent.memory import Memory as _Mem
        from agent.tools import Tools as _Tools
        tmp = Path(_mk())
        cfg = Config(data_dir=tmp / "d", workspace_dirs=[tmp / "w"])
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
        tools = _Tools(cfg, _Mem(cfg.data_dir / "memory.db"))
        missing = sorted(set(tools.registry) - set(_Tools.TOOL_GUIDANCE))
        self.assertEqual(missing, [], "أدوات من غير تعليمات استدعاء")
        for name in tools.registry:
            desc, example = _Tools.TOOL_GUIDANCE[name]
            self.assertNotEqual(desc, name, f"{name}: الوصف هو الاسم نفسه")
            self.assertTrue(example.strip().startswith("{"), name)


if __name__ == "__main__":
    unittest.main()
