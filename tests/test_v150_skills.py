"""0.0.1 — (أ-5) مهارة المهمة موجودة، وأدوات المهارات كلها موجودة فعلًا.

الغلطة اللي التست ده بيمنعها: مهارة بتعلن أداة مش في السجل، فالموديل
بيقراها ويحاول يناديها وياخد خطأ. والمهارة نفسها بتشرح محركنا (مستويات
الاستقلال، paused_for_approval، إمتى يستخدم mission_run) مش محرك تاني.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.skills import load_skills

ROOT = Path(__file__).resolve().parents[1]


class SkillContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        for name in ("data", "ws", "skills"):
            (root / name).mkdir(parents=True, exist_ok=True)
        cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
        cfg.config_path = str(root / "config.toml")
        cfg.skills_dir = str(ROOT / "skills")
        cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
        cfg.resolve_paths()
        cls.agent = Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))
        cls.skills = load_skills(str(ROOT / "skills"))

    @classmethod
    def tearDownClass(cls):
        cls.agent.close()
        cls.tmp.cleanup()

    def test_the_mission_skill_is_present_with_its_tools(self):
        by_name = {s.name: s for s in self.skills}
        self.assertIn("missions", by_name)
        self.assertEqual(sorted(by_name["missions"].tools),
                         ["agent_define", "agent_list", "mission_run", "mission_status"])

    def test_every_skill_tool_exists_in_the_registry(self):
        known = set(self.agent.tools.registry)
        for skill in self.skills:
            missing = [t for t in (skill.tools or []) if t not in known]
            self.assertEqual(missing, [], f"{skill.name}: أدوات مش في السجل {missing}")

    def test_the_mission_skill_documents_our_engine_not_another_one(self):
        text = (ROOT / "skills" / "missions.md").read_text(encoding="utf-8")
        for needed in ("paused_for_approval", "observe", "assist", "balanced",
                       "full", "mission_run", "مهمة جوّه مهمة"):
            self.assertIn(needed, text, needed)


if __name__ == "__main__":
    unittest.main()
