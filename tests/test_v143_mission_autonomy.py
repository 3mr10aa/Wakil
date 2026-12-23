"""0.0.1 — C2: الاستقلالية مفروضة جوّه المهمة، مش في الوحدة لوحدها.

الفرق المهم: التستات دي بتقيس السقف اللي الخطوة بتتعرض له فعلًا
(`run_subagent(allowed_tools=...)`)، وده نفس المدخل اللي الحلقة بتقيس عليه
وترفض أي أداة بره السقف. فمستوى `observe` مش بيخفي `write_file` بس — الحلقة
بترفض النداء نفسه.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from agent import extras
from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.mission import MissionLayer, MissionPolicy
from agent.providers import Router


def make_agent(root: Path) -> Agent:
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "ws").mkdir(parents=True, exist_ok=True)
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.config_path = str(root / "config.toml")
    cfg.skills_dir = str(root / "skills")
    (root / "skills").mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    cfg.resolve_paths()
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


class CeilingTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.agent = make_agent(self.root)
        self.addCleanup(self.agent.close)

    def layer(self, level: str) -> MissionLayer:
        return MissionLayer(self.agent, MissionPolicy(autonomy_level=level))

    def test_observe_never_offers_a_writing_tool(self):
        ceiling = self.layer("observe")._step_ceiling()
        for tool in ("write_file", "delete_file", "shell", "run_python",
                     "send_email", "http_request"):
            self.assertNotIn(tool, ceiling, tool)
        self.assertIn("read_file", ceiling)

    def test_assist_offers_writing_but_not_critical_tools(self):
        """الاختبار المضاد: لو الأول نجح بالصدفة، ده لازم يبان مختلف."""
        ceiling = self.layer("assist")._step_ceiling()
        self.assertIn("write_file", ceiling)
        self.assertNotIn("delete_file", ceiling)
        self.assertNotIn("shell", ceiling)

    def test_recursion_tools_are_never_offered_at_any_level(self):
        for level in ("observe", "assist", "balanced", "full"):
            ceiling = self.layer(level)._step_ceiling()
            for tool in ("mission_run", "subagent_run", "agent_define"):
                self.assertNotIn(tool, ceiling, f"{level}: {tool}")

    def test_the_ceiling_reaches_run_subagent_during_a_mission(self):
        seen = {}
        real = extras.run_subagent

        def spy(agent, profile, task, allowed_tools=None):
            seen["allowed"] = set(allowed_tools or set())
            return {"profile": profile, "reply": "تم", "trace": [],
                    "pending_approval": None}

        extras.run_subagent = spy
        self.addCleanup(setattr, extras, "run_subagent", real)
        layer = self.layer("observe")
        started = layer.start("اقرا الملفات")
        layer.run(started["mission_id"])
        self.assertIn("allowed", seen, "run_subagent ما اتناداش")
        self.assertNotIn("write_file", seen["allowed"])
        self.assertIn("read_file", seen["allowed"])

    def test_a_mission_cannot_start_another_mission_from_inside(self):
        self.agent.set_scope("mi_test", 0)
        self.addCleanup(self.agent.set_scope)
        with self.assertRaises(Exception) as ctx:
            self.agent.tools.mission_run("مهمة جوّه مهمة")
        self.assertIn("جوّه مهمة", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
