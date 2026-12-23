"""0.0.1 — تطوير النفس: الاقتراح ما بيوافقش على نفسه، والمرفوض ما بيتنفذش.

المرحلة ٧. البوابة في مكان واحد (`_gate`)، والقرار في `ActionLog.decide` بس.
التستات دي بتحرس إن المسارات التلاتة (أداة/endpoint/أمر) كلها بتعدّي من نفس
البوابة، وإن الرفض نهائي.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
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


class GateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.agent = make_agent(self.root)
        self.addCleanup(self.agent.close)
        self.sd = self.agent.selfdev

    def propose(self, name="gate-demo"):
        return self.sd.propose("skill_add",
                               {"name": name, "body": "# مهارة\nنص.\n"})

    def test_a_proposal_cannot_apply_itself(self):
        change = self.propose()
        result = self.sd.apply(change["id"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["code"], "needs_approval")
        # ولا مرة اتكتب على الحي
        self.assertFalse((self.root / "skills" / "gate-demo.md").exists())

    def test_all_three_surfaces_go_through_the_same_gate(self):
        change = self.propose("gate-three")
        via_run = self.sd.run("apply", change_id=change["id"])
        self.assertEqual(via_run["code"], "needs_approval")
        # نفس التغيير عن طريق الأداة المعلنة
        tool = self.agent.tools.registry["selfdev_apply"](change_id=change["id"])
        self.assertIn("موافقة", str(tool))

    def test_a_rejected_change_never_applies_even_if_asked_again(self):
        change = self.propose("gate-rejected")
        self.assertTrue(self.sd.reject(change["id"], "مش عايزه")["ok"])
        again = self.sd.apply(change["id"])
        self.assertFalse(again["ok"])
        self.assertIn(again["code"], ("not_proposed", "rejected"))
        self.assertFalse((self.root / "skills" / "gate-rejected.md").exists())

    def test_owner_approval_then_apply_is_the_only_way(self):
        change = self.propose("gate-approved")
        pending = self.sd.apply(change["id"])
        self.assertIn("approval_id", pending, pending)
        approval_id = pending["approval_id"]
        self.agent.actions.decide(approval_id, True)
        done = self.sd.apply(change["id"])
        self.assertTrue(done.get("ok"), done)
        self.assertTrue((self.root / "skills" / "gate-approved.md").exists())


if __name__ == "__main__":
    unittest.main()
