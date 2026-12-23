"""v1.0.3 merge tests: native Ollama, tool streaming/autodetect, parallel
read tools, repetition guard, resume-after-approval, diff preview,
policy modes, grep, multi-engine search, numbered browser elements,
conversations, soft delete, SKILL.md discovery, auto-summary, SSE."""
import base64, http.client, json, tempfile, threading, unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from agent.config import Config, ProviderCfg
from agent.context import fit_messages, summarize_messages
from agent.loop import Agent, _validate_image_data_url
from agent.memory import Memory
from agent.policy import decide
from agent.providers import Router, ProviderError
from agent.server import make_handler
from agent.skills import load_skills, skill_catalog
from agent.tools import Tools, ToolError


def make_cfg(tmp):
    cfg = Config(data_dir=Path(tmp) / "data",
                 workspace_dirs=[Path(tmp) / "workspace"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "mock-model")]
    return cfg


def scripted(tmp, replies):
    cfg = make_cfg(tmp)
    it = iter(replies)
    return Agent(cfg, router=Router(cfg, transport=lambda pr, m, s: next(it)))


class ProviderTests(unittest.TestCase):
    def test_ollama_num_ctx_native_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            pr = ProviderCfg("ollama", "http://localhost:11434/v1",
                             "qwen2.5:3b", kind="ollama", num_ctx=32768)
            cfg.providers = [pr]
            router = Router(cfg)
            captured = {}
            def fake_post(url, payload, headers, timeout):
                captured.update(url=url, payload=payload)
                return {"message": {"content": "تمام", "tool_calls": []}}
            with mock.patch("agent.providers._post_headers", fake_post):
                out = router.chat_tools([{"role": "user", "content": "hi"}],
                                        tools=[{"type": "function",
                                                "function": {"name": "x"}}])
            self.assertEqual(out["content"], "تمام")
            self.assertTrue(captured["url"].endswith("/api/chat"))
            self.assertEqual(captured["payload"]["options"]["num_ctx"], 32768)
            self.assertIn("tools", captured["payload"])

    def test_tools_unsupported_autodetect_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            router = Router(cfg)
            calls = []
            def flaky(pr, messages, tools, model):
                calls.append(tools)
                if tools:
                    raise ProviderError("HTTP 400: model does not support tools")
                return {"content": "رد بلا أدوات أصلية", "tool_calls": []}
            router._chat_tools_one = flaky
            out = router.chat_tools([{"role": "user", "content": "hi"}],
                                    tools=[{"type": "function",
                                            "function": {"name": "x"}}])
            self.assertTrue(out.get("tools_unsupported"))
            self.assertIn("mock", router._no_tools)
            # Next call goes straight tool-less.
            router.chat_tools([{"role": "user", "content": "hi"}],
                              tools=[{"type": "function",
                                      "function": {"name": "x"}}])
            self.assertIsNone(calls[-1])

    def test_stream_tools_openai_sse_accumulates_tool_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            router = Router(cfg)
            lines = [
                'data: {"choices":[{"delta":{"content":"أهلاً "}}]}',
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
                '"id":"c1","function":{"name":"read_","arguments":"{\\"path\\":"}}]}}]}',
                'data: {"choices":[{"delta":{"tool_calls":[{"index":0,'
                '"function":{"name":"file","arguments":"\\"a.txt\\"}"}}]}}]}',
                "data: [DONE]"]
            class Resp:
                def __enter__(self): return self
                def __exit__(self, *a): pass
                def __iter__(self):
                    return iter([l.encode() for l in lines])
            with mock.patch("agent.providers.urllib.request.urlopen",
                            return_value=Resp()):
                events = list(router.stream_tools(
                    [{"role": "user", "content": "hi"}],
                    tools=[{"type": "function", "function": {"name": "read_file"}}]))
            kinds = [e["type"] for e in events]
            self.assertEqual(kinds, ["content", "tool_call", "done"])
            fn = events[1]["tool_call"]["function"]
            self.assertEqual(fn["name"], "read_file")
            self.assertEqual(json.loads(fn["arguments"]), {"path": "a.txt"})


class PolicyTests(unittest.TestCase):
    def test_modes_and_rules(self):
        cfg = Config()
        cfg.policy_mode = "plan"
        self.assertEqual(decide(cfg, "write_file", read_only=False,
                                sensitive=False, needs_approval=False)[0], "block")
        self.assertEqual(decide(cfg, "read_file", read_only=True,
                                sensitive=False, needs_approval=False)[0], "allow")
        cfg.policy_mode = "accept_edits"
        self.assertEqual(decide(cfg, "write_file", read_only=False,
                                sensitive=False, needs_approval=True)[0], "allow")
        self.assertEqual(decide(cfg, "delete_file", read_only=False,
                                sensitive=True, needs_approval=True)[0], "approve")
        cfg.policy_mode = "default"
        cfg.policy_deny = ["shell", "browser_*"]
        self.assertEqual(decide(cfg, "browser_click", read_only=False,
                                sensitive=True, needs_approval=True)[0], "block")
        cfg.policy_allow = ["write_file"]
        self.assertEqual(decide(cfg, "write_file", read_only=False,
                                sensitive=False, needs_approval=True)[0], "allow")
        # allow rules never auto-approve sensitive tools
        cfg.policy_allow = ["delete_file"]
        self.assertEqual(decide(cfg, "delete_file", read_only=False,
                                sensitive=True, needs_approval=True)[0], "approve")

    def test_plan_mode_blocks_mutation_in_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, [
                json.dumps({"tool": "add_task", "args": {"text": "x"}}),
                "دي الخطة بس، ما نفذتش."])
            out = agent.chat("ضيف مهمة", policy_mode="plan")
            self.assertEqual(agent.memory.list_tasks(), [])
            self.assertTrue(any(t.get("policy_blocked") for t in out["trace"]))
            agent.close()


class LoopTests(unittest.TestCase):
    def test_repetition_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            call = json.dumps({"tool": "list_files", "args": {"path": "."}})
            agent = scripted(tmp, [call, call, call, "وقفت التكرار."])
            out = agent.chat("اعرض الملفات")
            self.assertTrue(any(t.get("repetition_guard") for t in out["trace"]))
            agent.close()

    def test_resume_after_approval_continues_goal(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, [
                json.dumps({"tool": "delete_file", "args": {"path": "x.txt"}}),
                "خلصت الهدف بعد الحذف."])
            (agent.cfg.workspace_dirs[0] / "x.txt").write_text("x")
            out = agent.chat("احذف x وكمّل")
            self.assertIn("pending_approval", out)
            done = agent.decide_approval(out["pending_approval"], True)
            self.assertTrue(done.get("resumed"))
            self.assertIn("خلصت الهدف", done["reply"])
            self.assertFalse((agent.cfg.workspace_dirs[0] / "x.txt").exists())
            agent.close()

    def test_diff_preview_on_overwrite_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, [
                json.dumps({"tool": "write_file",
                            "args": {"path": "a.txt", "content": "سطر جديد"}})])
            (agent.cfg.workspace_dirs[0] / "a.txt").write_text(
                "سطر قديم", encoding="utf-8")
            out = agent.chat("حدّث الملف")
            self.assertIn("pending_approval", out)
            self.assertIn("diff", out["reply"])
            self.assertIn("-سطر قديم", out["reply"])
            self.assertIn("+سطر جديد", out["reply"])
            agent.close()

    def test_image_message_parts_and_validation(self):
        png = base64.b64encode(b"\x89PNG").decode()
        url = f"data:image/png;base64,{png}"
        _validate_image_data_url(url)
        with self.assertRaises(ValueError):
            _validate_image_data_url("data:text/html;base64,PHNjcmlwdD4=")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            captured = []
            def transport(pr, messages, stream):
                captured.append(messages)
                return "شفت الصورة."
            agent = Agent(cfg, router=Router(cfg, transport=transport))
            out = agent.chat("إيه دي؟", image_data_url=url)
            self.assertEqual(out["reply"], "شفت الصورة.")
            parts = captured[0][-1]["content"]
            self.assertEqual(parts[1]["type"], "image_url")
            agent.close()


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.cfg = make_cfg(self.tmp.name)
        self.tools = Tools(self.cfg, Memory(base / "m.db"))
        ws = self.cfg.workspace_dirs[0]
        (ws / "a.py").write_text("x=1  # TODO fix\ny=2\n", encoding="utf-8")
        (ws / "b.txt").write_text("todo later\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_grep_regex_confined(self):
        out = self.tools.grep_files(r"TODO")
        self.assertIn("a.py:1", out)
        self.assertNotIn("b.txt", out)
        self.assertIn("b.txt:1", self.tools.grep_files("todo", ignore_case=True))
        with self.assertRaises(ToolError):
            self.tools.grep_files("[unclosed")
        with self.assertRaises(ToolError):
            self.tools.grep_files("x", path="../..")

    def test_multi_engine_search_merges_dedupes(self):
        pages = {
            "duckduckgo": '<a class="result__a" href="https://a.example">A</a>'
                          '<a class="result__a" href="https://b.example">B</a>',
            "bing": '<h2><a href="https://b.example">B again</a></h2>'
                    '<h2><a href="https://c.example">C</a></h2>'}
        class Resp:
            def __init__(self, body): self.body = body.encode()
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def read(self, n=-1): return self.body
        def fake_open(req, timeout=0):
            url = req.full_url
            for name, body in pages.items():
                if name in url:
                    return Resp(body)
            raise OSError("down")
        with mock.patch("agent.tools.urllib.request.urlopen", fake_open):
            out = self.tools.web_search("q", limit=5,
                                        engines="duckduckgo,bing,brave")
        self.assertIn("[duckduckgo] A", out)
        self.assertIn("[bing] C", out)
        self.assertEqual(out.count("https://b.example"), 1)

    def test_browser_numbered_snapshot_and_click(self):
        from agent.browser_tools import Browser
        class FakePage:
            title_text = "صفحة"
            url = "https://example.com"
            def __init__(self): self.clicked = None
            def evaluate(self, js):
                return [{"index": 1, "tag": "a", "type": "",
                         "label": "رابط", "href": "https://example.com/x"},
                        {"index": 2, "tag": "button", "type": "submit",
                         "label": "ابعت", "href": ""}]
            def click(self, selector, timeout=0): self.clicked = selector
            def wait_for_timeout(self, ms): pass
            def title(self): return self.title_text
        page = FakePage()
        browser = Browser(Path(self.tmp.name) / "prof",
                          page_factory=lambda: page)
        snap = browser.snapshot_numbered()
        self.assertIn("[1] <a> رابط", snap)
        self.assertIn("[2] <button:submit> ابعت", snap)
        browser.click_index(2)
        self.assertEqual(page.clicked, '[data-wakili-index="2"]')
        with self.assertRaises(Exception):
            browser.click_index(99)

    def test_registry_new_tools(self):
        specs = self.tools.specs()
        # الرقم الثابت كان بيقع مع كل أداة جديدة (وبقى 84 → 90 بعد حصاد UAA).
        # الصح: كل أداة في السجل لها spec، والعدد ما يقلّش عن الأرضية المعروفة.
        self.assertEqual(len(specs), len(self.tools.registry))
        self.assertGreaterEqual(len(specs), 84)
        for name in ("grep_files", "browser_snapshot", "read_document"):
            self.assertTrue(specs[name]["read_only"], name)
        for name in ("browser_click_index", "restore_fact"):
            self.assertEqual(specs[name]["approval"], "always", name)
            self.assertTrue(self.tools.requires_approval(name, {}), name)
        for name in ("selfdev_propose", "selfdev_history"):
            self.assertTrue(specs[name]["read_only"], name)
        for name in ("selfdev_apply", "selfdev_undo"):
            self.assertEqual(specs[name]["approval"], "always", name)
            self.assertTrue(self.tools.requires_approval(name, {}), name)


class MemoryTests(unittest.TestCase):
    def test_conversations_and_soft_delete(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(Path(tmp) / "m.db")
            c1 = mem.default_conversation()
            c2 = mem.create_conversation("شغل")
            mem.add_message("user", "رسالة أولى", conversation_id=c1)
            mem.add_message("user", "رسالة شغل", conversation_id=c2)
            self.assertEqual([m["content"] for m in mem.history(conversation_id=c2)],
                             ["رسالة شغل"])
            self.assertEqual(len(mem.list_conversations()), 2)
            fid = mem.remember("عمرو بيحب القهوة")
            self.assertTrue(mem.search_facts("قهوة"))
            self.assertTrue(mem.forget(fid))
            self.assertEqual(mem.search_facts("قهوة"), [])
            self.assertTrue(mem.restore_fact(fid))
            self.assertTrue(mem.search_facts("قهوة"))
            self.assertTrue(mem.delete_conversation(c2))
            self.assertFalse(mem.conversation_exists(c2))
            mem.close()

    def test_skill_md_progressive_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "skills"
            (base / "pdf").mkdir(parents=True)
            (base / "pdf" / "SKILL.md").write_text(
                "---\nname: pdf-tools\ndescription: التعامل مع PDF\n---\nخطوات…",
                encoding="utf-8")
            (base / "flat.md").write_text(
                "---\nname: flat\ndescription: مهارة مسطحة\n---\nجسم",
                encoding="utf-8")
            skills = load_skills(base)
            self.assertEqual({s.name for s in skills}, {"pdf-tools", "flat"})
            catalog = skill_catalog(skills)
            self.assertIn("pdf-tools", catalog)
            self.assertNotIn("خطوات", catalog)

    def test_auto_summary_of_dropped_context(self):
        msgs = [{"role": "system", "content": "قواعد"}] + [
            {"role": "user", "content": "هدف قديم مهم " + "x" * 900},
            {"role": "assistant", "content": "رد قديم " + "y" * 900},
            {"role": "user", "content": "الحالي"}]
        out = fit_messages(msgs, 300)
        joined = "\n".join(str(m.get("content", "")) for m in out)
        self.assertIn("ملخص تلقائي", joined)
        self.assertIn("هدف قديم مهم", joined)
        self.assertEqual(out[-1]["content"], "الحالي")
        self.assertIn("بيانات فقط", summarize_messages(msgs[1:3]))


class ServerTests(unittest.TestCase):
    def test_sse_and_panels_endpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            cfg.allow_localhost = True
            agent = Agent(cfg, router=Router(
                cfg, transport=lambda pr, m, s: "رد البث"))
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(agent))
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def req(method, path, body=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                    conn.request(method, path,
                                 body=json.dumps(body) if body else None,
                                 headers={"Content-Type": "application/json"})
                    resp = conn.getresponse()
                    data = resp.read().decode("utf-8")
                    conn.close()
                    return resp.status, resp.getheader("Content-Type"), data
                status, ctype, data = req("POST", "/api/chat/stream",
                                          {"message": "سلام"})
                self.assertEqual(status, 200)
                self.assertIn("text/event-stream", ctype)
                self.assertIn('"type": "done"', data)
                self.assertIn("رد البث", data)
                for path in ("/api/conversations", "/api/memory", "/api/tasks"):
                    status, _, data = req("GET", path)
                    self.assertEqual(status, 200, path)
                status, _, data = req("POST", "/api/conversations",
                                      {"title": "جديدة"})
                self.assertEqual(status, 200)
                self.assertIn("id", json.loads(data))
                status, _, data = req("GET", "/")
                self.assertIn("screen-memory", data)
                self.assertIn("conv-select", data)
                self.assertNotIn("unsafe-inline", data)
            finally:
                server.shutdown(); server.server_close(); agent.close()


if __name__ == "__main__":
    unittest.main()
