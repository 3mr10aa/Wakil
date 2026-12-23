"""Regression tests for the v0.3 security and concurrency controls."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agent.actions import ActionLog, APPROVAL_TTL_SECONDS, idempotency_key
from agent.auth import Auth, PAIR_ATTEMPT_LIMIT
from agent.config import Config, ProviderCfg
from agent.memory import Memory
from agent.security import UnsafeTarget, validate_remote_url
from agent.tools import ToolError, Tools


class HardeningTests(unittest.TestCase):
    def test_env_file_loads_values_without_overriding_existing_environment(self):
        import os
        from unittest.mock import patch
        from agent.config import load_env_file
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("EXAMPLE_AGENT_KEY='value with spaces'\nEXAMPLE_AGENT_KEEP=file\n# comment\n", encoding="utf-8")
            with patch.dict(os.environ, {"EXAMPLE_AGENT_KEEP": "process"}, clear=False):
                os.environ.pop("EXAMPLE_AGENT_KEY", None)
                load_env_file(env_path)
                self.assertEqual(os.environ["EXAMPLE_AGENT_KEY"], "value with spaces")
                self.assertEqual(os.environ["EXAMPLE_AGENT_KEEP"], "process")
                os.environ.pop("EXAMPLE_AGENT_KEY", None)

    def test_concurrent_claim_is_single_winner(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = ActionLog(Path(tmp) / "actions.db")
            key = idempotency_key("send_email", {"to": "a@b.test"})
            barrier = threading.Barrier(8)

            def attempt(_):
                barrier.wait()
                return log.claim(key, "send_email", {"to": "a@b.test"})[0]

            with ThreadPoolExecutor(max_workers=8) as pool:
                states = list(pool.map(attempt, range(8)))
            self.assertEqual(states.count("claimed"), 1)
            self.assertEqual(states.count("running"), 7)
            log.close()

    def test_approval_is_one_time_and_expires(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = ActionLog(Path(tmp) / "actions.db")
            key = idempotency_key("delete_file", {"path": "x"})
            approval_id = log.request_approval(key, "delete_file", {"path": "x"})
            first = log.decide(approval_id, True)
            self.assertIsNotNone(first)
            self.assertIsNone(log.decide(approval_id, True))

            key2 = idempotency_key("send_email", {"to": "a@b.test"})
            old_id = log.request_approval(key2, "send_email", {"to": "a@b.test"})
            log.db.execute("UPDATE approvals SET created_at=? WHERE id=?",
                           (time.time() - APPROVAL_TTL_SECONDS - 5, old_id))
            log.db.commit()
            self.assertIsNone(log.decide(old_id, True))
            log.close()

    def test_pairing_attempts_are_rate_limited(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth = Auth(Path(tmp) / "auth.db")
            code = auth.new_pairing_code()
            for _ in range(PAIR_ATTEMPT_LIMIT):
                self.assertIsNone(auth.pair("wrong", "attacker", remote_ip="192.0.2.8"))
            self.assertIsNone(auth.pair(code, "attacker", remote_ip="192.0.2.8"))
            token = auth.pair(code, "owner", remote_ip="192.0.2.9")
            self.assertTrue(token)
            auth.close()

    def test_shell_chaining_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "workspace"])
            cfg.data_dir.mkdir()
            cfg.workspace_dirs[0].mkdir()
            tools = Tools(cfg, Memory(cfg.data_dir / "memory.db"))
            with self.assertRaises(ToolError):
                tools.shell("echo safe && whoami")
            with self.assertRaises(ToolError):
                tools.shell("echo safe; del important.txt")
            self.assertIn("exit=0", tools.shell("echo safe"))
            tools.close(); tools.memory.close()

    def test_python_execution_is_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "workspace"])
            cfg.data_dir.mkdir()
            cfg.workspace_dirs[0].mkdir()
            tools = Tools(cfg, Memory(cfg.data_dir / "memory.db"))
            with self.assertRaises(ToolError):
                tools.run_python("print('unsafe by default')")
            tools.close(); tools.memory.close()

    def test_private_network_targets_rejected(self):
        for url in ("http://127.0.0.1:8765", "http://192.168.1.1", "http://169.254.169.254"):
            with self.subTest(url=url):
                with self.assertRaises(UnsafeTarget):
                    validate_remote_url(url)
        self.assertEqual(validate_remote_url("https://8.8.8.8"), "https://8.8.8.8")
        self.assertEqual(validate_remote_url("http://192.168.1.1", allow_private=True),
                         "http://192.168.1.1")

    def test_existing_file_overwrite_requires_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "workspace"])
            cfg.data_dir.mkdir()
            cfg.workspace_dirs[0].mkdir()
            tools = Tools(cfg, Memory(cfg.data_dir / "memory.db"))
            tools.write_file("existing.txt", "first")
            self.assertFalse(tools.requires_approval("write_file", {
                "path": "new.txt", "content": "new"}))
            self.assertTrue(tools.requires_approval("write_file", {
                "path": "existing.txt", "content": "second"}))
            tools.close(); tools.memory.close()


if __name__ == "__main__":
    unittest.main()

class GoalResumeTests(unittest.TestCase):
    def test_goal_resumes_after_approval_without_repeating_action(self):
        from agent.loop import Agent
        from agent.providers import Router
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "workspace"])
            cfg.data_dir.mkdir()
            cfg.workspace_dirs[0].mkdir()
            target = cfg.workspace_dirs[0] / "remove-me.txt"
            target.write_text("keep until approved", encoding="utf-8")
            replies = iter([
                "1. احذف الملف المحدد\n2. تحقق من نتيجة الحذف",
                '{"tool":"delete_file","args":{"path":"remove-me.txt"}}',
                "فحصت: الملف لم يعد موجوداً.",
                "الهدف اتحقق بناءً على نتيجة الأداة.",
            ])
            cfg.providers = [ProviderCfg("mock", "http://mock/v1", "mock-model")]
            router = Router(cfg, transport=lambda *_: next(replies))
            agent = Agent(cfg, router=router)
            try:
                paused = agent.planner.run_goal("احذف الملف وتأكد من اختفائه")
                self.assertEqual(paused["status"], "paused_for_approval")
                self.assertTrue(target.exists())
                approval_id = paused["pending_approval_id"]
                agent.decide_approval(approval_id, True)
                self.assertFalse(target.exists())
                resumed = agent.planner.resume_goal(paused["run_id"])
                # v1.0.9: الخطوة الأولى مقفولة بدليل الإجراء؛ والتانية («تحقق»)
                # ما عملتش أي أداة، فبقت بلا دليل — والخطة مبتتسماش «تمت».
                self.assertEqual(resumed["status"], "verification_required")
                self.assertEqual(resumed["unverified"], [1])
                self.assertEqual(len(resumed["steps"]), 2)
                # A second resume is read-only; the action is not repeated.
                again = agent.planner.resume_goal(paused["run_id"])
                self.assertEqual(again["status"], "verification_required")
                self.assertEqual(len(agent.actions.trace(limit=50)), 1)
            finally:
                agent.close()

class ToolArgumentValidationTests(unittest.TestCase):
    def test_unknown_missing_and_nested_tool_arguments_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "workspace"])
            cfg.data_dir.mkdir()
            cfg.workspace_dirs[0].mkdir()
            tools = Tools(cfg, Memory(cfg.data_dir / "memory.db"))
            try:
                with self.assertRaises(ToolError):
                    tools.validate_args("read_file", {"path": "a.txt", "unexpected": True})
                with self.assertRaises(ToolError):
                    tools.validate_args("read_file", {})
                with self.assertRaises(ToolError):
                    tools.validate_args("write_file", {"path": "a.txt", "content": {"nested": "value"}})
                with self.assertRaises(ToolError):
                    tools.validate_args("remember", {"text": "x" * 100_001})
                tools.validate_args("read_file", {"path": "a.txt"})
            finally:
                tools.close()
                tools.memory.close()


class PlannerFailureSafetyTests(unittest.TestCase):
    def test_needs_attention_goal_cannot_be_auto_resumed_or_skipped(self):
        from types import SimpleNamespace
        from agent.planner import Planner

        class NeverExecuteAgent:
            def __init__(self, data_dir):
                self.cfg = SimpleNamespace(data_dir=data_dir)
                self.chat_calls = 0

            def chat(self, *_args, **_kwargs):
                self.chat_calls += 1
                raise AssertionError("A failed step must not be auto-retried")

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            data_dir.mkdir()
            fake = NeverExecuteAgent(data_dir)
            planner = Planner(fake)
            try:
                run_id = planner.store.create("اختبار فشل", ["الخطوة الأولى", "الخطوة الثانية"])
                planner.store.save(run_id, results=[{"step": "الخطوة الأولى", "reply": "خطأ: فشل"}],
                                   current_index=1, status="needs_attention")
                result = planner.resume_goal(run_id)
                self.assertEqual(result["status"], "needs_attention")
                self.assertEqual(fake.chat_calls, 0)
                stored = planner.store.get(run_id)
                self.assertEqual(stored["current_index"], 1)
                self.assertEqual(len(stored["results"]), 1)
            finally:
                planner.store.close()
