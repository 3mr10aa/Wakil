"""Proof gate: memory, idempotency, approval gate, router fallback, tools, loop."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from agent.actions import ActionLog, idempotency_key, needs_approval
from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.memory import Memory
from agent.providers import ProviderError, Router
from agent.tools import ToolError, Tools


def make_cfg(tmp: str) -> Config:
    cfg = Config(data_dir=Path(tmp) / "data",
                 workspace_dirs=[Path(tmp) / "workspace"],
                 providers=[ProviderCfg("mock", "http://mock/v1", "mock-model")])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    return cfg


class MemoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mem = Memory(Path(self.tmp.name) / "m.db")

    def tearDown(self):
        self.mem.close()
        self.tmp.cleanup()

    def test_fact_source_timestamp_confidence(self):
        fid = self.mem.remember("عمرو بيحب الشاي", source="user", confidence=0.9)
        facts = self.mem.search_facts("الشاي")
        self.assertEqual(facts[0]["id"], fid)
        self.assertEqual(facts[0]["source"], "user")
        self.assertAlmostEqual(facts[0]["confidence"], 0.9)
        self.assertGreater(facts[0]["created_at"], 0)

    def test_survives_restart_and_export_import(self):
        self.mem.remember("موعد التسليم الخميس")
        self.mem.set_pref("اللغة", "عربي")
        exported = self.mem.export_json()
        mem2 = Memory(Path(self.tmp.name) / "m2.db")
        counts = mem2.import_json(exported)
        self.assertEqual(counts["facts"], 1)
        self.assertEqual(mem2.get_pref("اللغة"), "عربي")
        self.assertTrue(mem2.search_facts("التسليم"))
        mem2.close()

    def test_reminders_and_tasks(self):
        self.mem.add_reminder("اتصل بالمهندس", time.time() - 10)
        self.assertEqual(len(self.mem.due_reminders()), 1)
        tid = self.mem.add_task("راجع الرسومات")
        self.assertTrue(self.mem.complete_task(tid))
        self.assertEqual(self.mem.list_tasks(), [])


class ActionTests(unittest.TestCase):
    def test_idempotency_key_stable(self):
        self.assertEqual(idempotency_key("write_file", {"path": "a", "content": "x"}),
                         idempotency_key("write_file", {"content": "x", "path": "a"}))
        self.assertNotEqual(idempotency_key("write_file", {"path": "a"}),
                            idempotency_key("write_file", {"path": "b"}))

    def test_sensitive_needs_approval(self):
        self.assertTrue(needs_approval("delete_file", {"path": "a"}))
        self.assertTrue(needs_approval("shell", {"command": "rm -rf x"}))
        self.assertFalse(needs_approval("read_file", {"path": "a"}))
        self.assertFalse(needs_approval("shell", {"command": "echo hi"}))

    def test_log_and_approval_flow(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = ActionLog(Path(tmp) / "a.db")
            key = idempotency_key("delete_file", {"path": "x"})
            aid = log.request_approval(key, "delete_file", {"path": "x"})
            self.assertFalse(log.is_approved(key))
            log.decide(aid, True)
            self.assertTrue(log.is_approved(key))
            log.record(key, "delete_file", {"path": "x"}, "done", "اتحذف")
            self.assertEqual(log.already_done(key)["result"], "اتحذف")
            log.close()


class RouterTests(unittest.TestCase):
    def test_fallback_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            cfg.providers = [ProviderCfg("down", "http://down/v1", "m"),
                             ProviderCfg("up", "http://up/v1", "m")]

            def transport(pr, messages, stream):
                if pr.name == "down":
                    raise ProviderError("down")
                return "رد من الاحتياطي"

            router = Router(cfg, transport=transport)
            self.assertEqual(router.chat([{"role": "user", "content": "hi"}]),
                             "رد من الاحتياطي")
            self.assertEqual(router.last_used, "up")

    def test_all_down_raises_arabic(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            router = Router(cfg, transport=lambda *a: (_ for _ in ()).throw(
                ProviderError("x")))
            with self.assertRaises(ProviderError):
                router.chat([{"role": "user", "content": "hi"}])


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_cfg(self.tmp.name)
        self.mem = Memory(self.cfg.data_dir / "m.db")
        self.tools = Tools(self.cfg, self.mem)

    def tearDown(self):
        self.tools.close()
        self.mem.close()
        self.tmp.cleanup()

    def test_file_roundtrip_and_confinement(self):
        self.tools.write_file("notes/a.txt", "سلام")
        self.assertEqual(self.tools.read_file("notes/a.txt"), "سلام")
        self.assertIn("a.txt", self.tools.list_files("notes"))
        with self.assertRaises(ToolError):
            self.tools.read_file("../../etc/passwd")

    def test_shell_allowlist(self):
        self.assertIn("exit=0", self.tools.shell("echo hello"))
        with self.assertRaises(ToolError):
            self.tools.shell("curl http://example.com")

    def test_browser_unavailable_is_honest(self):
        # Phase 2: real Playwright browser; without it, a clear install
        # error — never a faked success. With it, this opens the page.
        try:
            import playwright  # noqa: F401
            self.skipTest("playwright installed; live browser not run in tests")
        except ImportError:
            from agent.browser_tools import BrowserUnavailable
            with self.assertRaises(BrowserUnavailable):
                self.tools.browser_open("https://example.com")


class LoopTests(unittest.TestCase):
    def scripted_agent(self, tmp, replies):
        cfg = make_cfg(tmp)
        it = iter(replies)
        router = Router(cfg, transport=lambda pr, m, s: next(it))
        return Agent(cfg, router=router)

    def test_tool_then_answer_with_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = self.scripted_agent(tmp, [
                json.dumps({"tool": "write_file",
                            "args": {"path": "hello.txt", "content": "أهلا"}}),
                "كتبت الملف يا رئيس."])
            out = agent.chat("اكتب ملف ترحيب")
            # approval_mode = ask_above_low: الكتابة الجديدة بتطلب إذن، فبنوافق
            # صريح بدل ما نفترض إنها بتتنفذ من غير سؤال.
            # الكتابة الجديدة بقت تطلب إذن (ask_above_low)، فبنوافق وبعدها
            # بنتأكد إن الملف اتكتب فعلًا.
            if out.get("pending_approval"):
                agent.decide_approval(out["pending_approval"], True)
            self.assertEqual(out["trace"][0]["tool"], "write_file")
            self.assertTrue((Path(tmp) / "workspace" / "hello.txt").exists())
            agent.close()

    def test_same_action_never_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            action = json.dumps({"tool": "add_task", "args": {"text": "مهمة واحدة"}})
            agent = self.scripted_agent(tmp, [action, "تمام", action, "تمام تاني"])
            first = agent.chat("ضيف مهمة")
            if first.get("pending_approval"):
                agent.decide_approval(first["pending_approval"], True)
            out = agent.chat("ضيف نفس المهمة تاني")
            if out.get("pending_approval"):
                agent.decide_approval(out["pending_approval"], True)
            self.assertTrue(out["trace"][0].get("idempotent_replay"))
            self.assertEqual(len(agent.memory.list_tasks()), 1)
            agent.close()

    def test_delete_waits_for_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = self.scripted_agent(tmp, [
                json.dumps({"tool": "write_file",
                            "args": {"path": "x.txt", "content": "x"}}),
                "اتكتب",
                json.dumps({"tool": "delete_file", "args": {"path": "x.txt"}})])
            wrote = agent.chat("اكتب x")
            if wrote.get("pending_approval"):
                agent.decide_approval(wrote["pending_approval"], True)
            out = agent.chat("احذف x")
            self.assertIn("pending_approval", out)
            self.assertTrue((Path(tmp) / "workspace" / "x.txt").exists())
            done = agent.decide_approval(out["pending_approval"], True)
            self.assertIn("اتنفذت", done["reply"])
            self.assertFalse((Path(tmp) / "workspace" / "x.txt").exists())
            agent.close()

    def test_ambiguous_asks_question(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = self.scripted_agent(tmp, [
                json.dumps({"ask": "تقصد أنهي ملف بالظبط؟"})])
            out = agent.chat("احذفه")
            self.assertTrue(out.get("question"))
            self.assertIn("أنهي ملف", out["reply"])
            agent.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
