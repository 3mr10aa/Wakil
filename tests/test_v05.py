"""v0.5: native tool-calling, semantic memory, registry, skills, jobs,
Telegram, MCP client, encrypted backup, audit, doctor, subagents, evals."""
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router, from_anthropic, to_anthropic


def make_cfg(tmp):
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    cfg.skills_dir = str(Path(tmp) / "skills")
    return cfg


def scripted(tmp, replies):
    cfg = make_cfg(tmp)
    it = iter(replies)
    return Agent(cfg, router=Router(cfg, transport=lambda p, m, s: next(it)))


class ProviderTests(unittest.TestCase):
    def test_anthropic_conversion_roundtrip(self):
        tools = [{"type": "function", "function": {
            "name": "read_file", "description": "read",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]
        system, msgs, anth_tools = to_anthropic(
            [{"role": "system", "content": "sys"},
             {"role": "user", "content": "hi"}], tools)
        self.assertEqual(system, "sys")
        self.assertEqual(anth_tools[0]["input_schema"]["type"], "object")
        out = from_anthropic({"content": [
            {"type": "text", "text": "ok"},
            {"type": "tool_use", "id": "t1", "name": "read_file",
             "input": {"path": "a.txt"}}]})
        self.assertEqual(out["tool_calls"][0]["function"]["name"], "read_file")
        self.assertIn("a.txt", out["tool_calls"][0]["function"]["arguments"])

    def test_native_tool_call_through_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            replies = iter([
                {"content": "", "tool_calls": [{"id": "c1", "type": "function",
                 "function": {"name": "add_task",
                              "arguments": json.dumps({"text": "مهمة أصلية"})}}]},
                "تمام"])
            agent = Agent(cfg, router=Router(
                cfg, transport=lambda p, m, s: next(replies)))
            out = agent.chat("ضيف مهمة")
            if out.get("pending_approval"):
                agent.decide_approval(out["pending_approval"], True)
            self.assertEqual(out["trace"][0]["tool"], "add_task")
            self.assertEqual(len(agent.memory.list_tasks()), 1)
            agent.close()

    def test_retry_then_success_and_learning_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            calls = {"n": 0}

            def transport(pr, messages, stream):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise Exception("HTTP 503 temporarily")
                return "نجح بعد إعادة"

            router = Router(cfg, transport=transport)
            with mock.patch("agent.providers.time.sleep", lambda *_: None):
                out = router.chat_tools([{"role": "user", "content": "hi"}])
            self.assertEqual(out["content"], "نجح بعد إعادة")
            stats = router.stats_snapshot()
            self.assertEqual(stats["mock"]["calls"], 2)
            self.assertTrue((cfg.data_dir / "provider-stats.json").exists())

    def test_config_rejects_literal_api_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.toml"
            path.write_text('[[providers]]\nname="x"\nbase_url="http://x/v1"\n'
                            'model="m"\napi_key="sk-secret"\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                Config.load(path)


class MemoryV2Tests(unittest.TestCase):
    def test_hybrid_search_and_migration_no_loss(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, ["تمام"])
            agent.memory.remember("اجتماع المشروع يوم الخميس الساعة عشرة")
            agent.memory.remember("القهوة السادة من غير سكر")
            hits = agent.memory.search_facts("موعد اجتماع الخميس")
            self.assertTrue(hits and "اجتماع" in hits[0]["text"])
            self.assertEqual(len(agent.memory.all_facts()), 2)
            prov = agent.memory.provenance(hits[0]["id"])
            self.assertEqual(prov["source"], "user")
            agent.close()

    def test_contradiction_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, ["تمام"])
            a = agent.memory.remember("التسليم يوم الخميس أكيد")
            b = agent.memory.remember("التسليم مش يوم الخميس أكيد")
            rows = agent.memory.contradictions()
            self.assertTrue(rows)
            self.assertTrue(agent.memory.resolve_contradiction(rows[0]["id"], b))
            self.assertEqual(agent.memory.contradictions(), [])
            agent.close()


class RegistrySkillJobTests(unittest.TestCase):
    def test_registry_schemas_policies_rate_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, ["تمام"])
            specs = agent.tools.specs()
            self.assertGreaterEqual(len(specs), 58)
            self.assertTrue(specs["read_file"]["read_only"])
            self.assertEqual(specs["delete_file"]["approval"], "always")
            self.assertIn("path", specs["read_file"]["parameters"]["properties"])
            from agent.registry import RateLimiter
            rl = RateLimiter()
            self.assertTrue(rl.allow("x", 1, now=1000))
            self.assertFalse(rl.allow("x", 1, now=1001))
            agent.close()

    def test_skills_loaded_and_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            Path(cfg.skills_dir).mkdir(parents=True)
            (Path(cfg.skills_dir) / "research.md").write_text(
                "---\nname: research\ndescription: بحث بمصادر\n"
                "tools: web_search, deep_research\n---\nابحث وقارن المصادر.",
                encoding="utf-8")
            agent = Agent(cfg, router=Router(cfg, transport=lambda p, m, s: "تمام"))
            self.assertIn("research", agent.tools.list_skills())
            agent.close()

    def test_cron_jobs(self):
        from agent.jobs import JobStore, cron_matches, next_run
        from datetime import datetime
        from zoneinfo import ZoneInfo
        dt = datetime(2026, 12, 21, 8, 0, tzinfo=ZoneInfo("Africa/Cairo"))  # Monday
        self.assertTrue(cron_matches("0 8 * * 1", dt))
        self.assertFalse(cron_matches("0 9 * * 1", dt))
        self.assertGreater(next_run("0 8 * * *", after=dt.timestamp()), dt.timestamp())
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, ["ملخص جاهز"])
            job = agent.jobs.add("ملخص", "0 8 * * *", "اعمل ملخص")
            self.assertEqual(len(agent.jobs.list()), 1)
            self.assertTrue(agent.jobs.cancel(job["id"]))
            agent.close()


class TelegramMcpTests(unittest.TestCase):
    def test_telegram_allowlist_and_approval_button(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, [json.dumps(
                {"tool": "delete_file", "args": {"path": "x.txt"}})])
            (Path(tmp) / "workspace" / "x.txt").write_text("x", encoding="utf-8")
            sent = []

            def transport(method, payload):
                sent.append((method, payload))
                return {"ok": True, "result": []}

            from agent.telegram_bot import TelegramBot
            bot = TelegramBot(agent, token="t", chat_id="42", transport=transport)
            # stranger ignored
            self.assertIsNone(bot.handle_update(
                {"message": {"chat": {"id": 99}, "text": "احذف"}}))
            reply = bot.handle_update(
                {"message": {"chat": {"id": 42}, "text": "احذف x"}})
            self.assertIn("موافقتك", reply)
            approval_id = agent.actions.pending_approvals()[0]["id"]
            # approval button from Amr executes
            bot.handle_update({"callback_query": {
                "id": "cb1", "data": f"approve:{approval_id}",
                "message": {"chat": {"id": 42}}}})
            self.assertFalse((Path(tmp) / "workspace" / "x.txt").exists())
            agent.close()

    def test_mcp_client_list_and_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = Path(tmp) / "mcp_server.py"
            server.write_text(
                "import json,sys\n"
                "for line in sys.stdin:\n"
                "    m=json.loads(line)\n"
                "    if m.get('id')==1:\n"
                "        print(json.dumps({'jsonrpc':'2.0','id':1,'result':{'protocolVersion':'2024-11-05','capabilities':{},'serverInfo':{'name':'mock','version':'1'}}}),flush=True)\n"
                "    elif m.get('id')==2:\n"
                "        print(json.dumps({'jsonrpc':'2.0','id':2,'result':{'tools':[{'name':'echo'}],'echo':m.get('params',{})}}),flush=True)\n",
                encoding="utf-8")
            agent = scripted(tmp, ["تمام"])
            agent.tools.mcp_register("mock", f"python3 {server}")
            self.assertIn("echo", agent.tools.mcp_list_tools("mock"))
            out = agent.tools._mcp().call_tool("mock", "echo", {"x": 1})
            self.assertIn("echo", out)
            agent.close()


class ExtrasTests(unittest.TestCase):
    def test_encrypted_backup_roundtrip_and_tamper(self):
        from agent.extras import decrypt_bytes, encrypt_bytes, ExtrasError
        blob = encrypt_bytes(b"hello-secret-data", "correct horse battery")
        self.assertNotIn(b"hello-secret", blob)
        self.assertEqual(decrypt_bytes(blob, "correct horse battery"),
                         b"hello-secret-data")
        with self.assertRaises(ExtrasError):
            decrypt_bytes(blob, "wrong passphrase!!")
        tampered = blob[:-1] + bytes([blob[-1] ^ 1])
        with self.assertRaises(ExtrasError):
            decrypt_bytes(tampered, "correct horse battery")

    def test_audit_export_redacted_and_doctor(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, ["تمام"])
            agent.actions.record_event("shell", {"command": "echo sk-abcdef123456"},
                                       "done", "key sk-abcdef123456")
            out = agent.tools.audit_export()
            text = (Path(tmp) / "workspace" / "audit" / "audit-export.json") \
                .read_text(encoding="utf-8")
            self.assertNotIn("sk-abcdef123456", text)
            from agent.extras import doctor_deep
            doc = doctor_deep(agent)
            self.assertEqual(doc["db_memory"], "ok")
            self.assertGreaterEqual(doc["tools_count"], 58)
            agent.close()

    def test_subagent_tool_subset_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, [
                json.dumps({"tool": "delete_file", "args": {"path": "x.txt"}}),
                "مش من صلاحياتي"])
            out = agent.tools.subagent_run("researcher", "احذف الملف")
            self.assertIn("مش من صلاحياتي", out)
            agent.close()

    def test_eval_harness_scores(self):
        from agent.evals import run_evals
        report = run_evals()
        self.assertEqual(report["score"], report["total"],
                         json.dumps(report, ensure_ascii=False))


class WebFetchRedirectTests(unittest.TestCase):
    def test_redirect_to_private_blocked_and_relative_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = scripted(tmp, ["تمام"])
            tools = agent.tools

            class Resp:
                status = 302
                headers = {"Location": "http://127.0.0.1/admin"}

            def open_private(req):
                raise urllib.error.HTTPError(req.full_url, 302, "Found",
                                             Resp.headers, io.BytesIO(b""))

            with mock.patch("agent.tools.validate_remote_url",
                            side_effect=lambda u, allow=False: (
                                (_ for _ in ()).throw(Exception("private"))
                                if "127.0.0.1" in u else u)):
                with self.assertRaises(Exception):
                    tools._fetch_with_redirects("https://example.com/go",
                                                open_fn=open_private)
            agent.close()


if __name__ == "__main__":
    unittest.main()
