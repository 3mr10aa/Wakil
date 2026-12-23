from __future__ import annotations
import tempfile
import unittest
from pathlib import Path
from agent.capabilities import CapabilityRegistry

class CapabilityRegistryTests(unittest.TestCase):
    def test_sync_registers_runtime_contracts(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = CapabilityRegistry(Path(tmp) / "capabilities.db")
            count = registry.sync_tools({"read_file": {"category": "files", "description": "Read a file", "approval": "none", "read_only": True, "parameters": {"type": "object", "properties": {}}}})
            row = registry.get("tool:read_file")
            self.assertEqual(count, 1)
            self.assertEqual(row["category"], "files")
            self.assertTrue(row["read_only"])
            self.assertEqual(row["contract"]["parameters"]["type"], "object")
            registry.close()

    def test_execution_health_is_persistent_and_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "capabilities.db"
            registry = CapabilityRegistry(path)
            registry.sync_tools({"calculator": {"category": "general"}})
            registry.record_result("calculator", True, 12.0)
            registry.record_result("calculator", False, 8.0, "bad input")
            registry.close()
            reopened = CapabilityRegistry(path)
            row = reopened.get("tool:calculator")
            self.assertEqual(row["success_count"], 1)
            self.assertEqual(row["failure_count"], 1)
            self.assertAlmostEqual(row["success_rate"], 0.5)
            self.assertAlmostEqual(row["average_latency_ms"], 10.0)
            self.assertEqual(row["last_error"], "bad input")
            reopened.close()


    def test_agent_syncs_real_tools_and_records_runtime_results(self):
        from agent.config import Config, ProviderCfg
        from agent.loop import Agent
        from agent.providers import Router
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = Config(data_dir=root / "data", workspace_dirs=[root / "workspace"])
            cfg.data_dir.mkdir(parents=True, exist_ok=True)
            cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
            cfg.providers = [ProviderCfg("mock", "http://mock/v1", "mock")]
            agent = Agent(cfg, router=Router(cfg, transport=lambda *_: "ok"))
            try:
                self.assertGreaterEqual(agent.capabilities.summary()["available"], 70)
                result = agent._execute("cap-test", "calculator", {"expression": "2+2"})
                self.assertIn("4", result)
                row = agent.capabilities.get("tool:calculator")
                self.assertEqual(row["success_count"], 1)
                self.assertEqual(row["failure_count"], 0)
            finally:
                agent.close()

    def test_skills_models_and_mcp_are_distinguished_by_trust_state(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            registry = CapabilityRegistry(Path(tmp) / "capabilities.db")
            registry.sync_skills([SimpleNamespace(name="research", description="Research")])
            registry.sync_models([SimpleNamespace(name="local", model="qwen2.5:3b")])
            mcp = Path(tmp) / "mcp-servers.json"
            mcp.write_text('{"untrusted": {"command": "echo"}}', encoding="utf-8")
            registry.sync_mcp_servers(mcp)
            self.assertEqual(registry.get("skill:research")["status"], "available")
            self.assertEqual(registry.get("model:local:qwen2.5:3b")["status"], "configured")
            self.assertEqual(registry.get("mcp-server:untrusted")["status"], "discovered")
            registry.close()

    # التست اللي كان هنا بيختبر agent/self_model.py (مش في شجرتنا) وكان
    # بيتخطى بقرار — اتحوّل لتست حقيقي على شاشة الحالة عندنا في
    # tests/test_v149_status_selfmodel.py، فالتخطي اتشال خلاص.

    def test_external_discovery_does_not_enable_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = CapabilityRegistry(Path(tmp) / "capabilities.db")
            registry.register_external("mcp:sample:search", name="search", category="research", description="Search", source="mcp://sample")
            row = registry.get("mcp:sample:search")
            self.assertEqual(row["status"], "discovered")
            self.assertEqual(row["approval"], "always")
            registry.close()

if __name__ == "__main__":
    unittest.main()


class CapabilityPersistenceTests(unittest.TestCase):
    """C4: نجاح/فشل/زمن كل أداة بيتسجل على القرص ويفضل بعد إعادة التشغيل."""

    def test_tool_health_survives_a_restart(self):
        import tempfile
        from pathlib import Path as _P
        from agent.config import Config, ProviderCfg
        from agent.loop import Agent
        from agent.providers import Router

        with tempfile.TemporaryDirectory() as tmp:
            root = _P(tmp)
            cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
            cfg.config_path = str(root / "config.toml")
            cfg.skills_dir = str(root / "skills")
            (root / "skills").mkdir(parents=True, exist_ok=True)
            (root / "ws").mkdir(parents=True, exist_ok=True)
            (root / "data").mkdir(parents=True, exist_ok=True)
            cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
            cfg.resolve_paths()

            agent = Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))
            try:
                (root / "ws" / "note.txt").write_text("مرحبا", encoding="utf-8")
                agent._execute("ro:1", "read_file", {"path": "note.txt"})     # نجاح
                agent._execute("ro:2", "read_file", {"path": "ghost.txt"})    # فشل
            finally:
                agent.close()

            # إعادة تشغيل: وكيل جديد على نفس مجلد البيانات
            again = Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))
            try:
                row = again.capabilities.get("tool:read_file")
                self.assertIsNotNone(row, "الأداة مش مسجلة في سجل القدرات")
                self.assertEqual(row["success_count"], 1)
                self.assertEqual(row["failure_count"], 1)
                self.assertGreater(row["total_latency_ms"], 0.0)
                self.assertIn("ghost", str(row.get("last_error") or ""))
                self.assertGreaterEqual(len(again.capabilities.list()), 80)
            finally:
                again.close()
