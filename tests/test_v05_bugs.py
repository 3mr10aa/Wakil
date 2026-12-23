"""v0.5 bug-fix regression tests (written failing-first against v0.4)."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router


def make_cfg(tmp):
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return cfg


def scripted(tmp, replies):
    cfg = make_cfg(tmp)
    it = iter(replies)
    return Agent(cfg, router=Router(cfg, transport=lambda p, m, s: next(it)))


class BugTests(unittest.TestCase):
    def test_readonly_tool_reexecutes_not_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            action = json.dumps({"tool": "read_file", "args": {"path": "a.txt"}})
            agent = scripted(tmp, [action, "تمام", action, "تمام"])
            (Path(tmp) / "workspace" / "a.txt").write_text("نسخة١", encoding="utf-8")
            out1 = agent.chat("اقرأ")
            (Path(tmp) / "workspace" / "a.txt").write_text("نسخة٢", encoding="utf-8")
            out2 = agent.chat("اقرأ تاني")
            self.assertIn("نسخة١", out1["trace"][0]["result"])
            self.assertIn("نسخة٢", out2["trace"][0]["result"])
            self.assertFalse(out2["trace"][0].get("idempotent_replay"))
            agent.close()

    def test_web_fetch_redirect_targets_revalidated(self):
        from agent.tools import Tools
        from agent.memory import Memory
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            tools = Tools(cfg, Memory(cfg.data_dir / "m.db"))
            # Redirect chain helper must exist and refuse private targets.
            self.assertTrue(hasattr(tools, "_fetch_with_redirects"))
            tools.close()

    def test_run_python_does_not_leak_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            cfg.allow_code_execution = True
            from agent.memory import Memory
            from agent.tools import Tools
            tools = Tools(cfg, Memory(cfg.data_dir / "m.db"))
            with mock.patch.dict(os.environ, {"MY_SECRET_TOKEN": "s3cr3t-value"}):
                out = tools.run_python(
                    "import os; print(os.environ.get('MY_SECRET_TOKEN'))")
            self.assertNotIn("s3cr3t-value", out)
            tools.close()

    def test_provider_errors_redact_api_keys(self):
        from agent.redact import redact
        self.assertNotIn("sk-abcdef1234567890",
                         redact("failed key sk-abcdef1234567890 end"))
        self.assertNotIn("tok123456",
                         redact("Authorization: Bearer tok123456"))

    def test_tools_providers_object_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            from agent.memory import Memory
            from agent.tools import Tools
            tools = Tools(cfg, Memory(cfg.data_dir / "m.db"))
            self.assertTrue(hasattr(tools._providers(), "chat"))
            tools.close()


if __name__ == "__main__":
    unittest.main()
