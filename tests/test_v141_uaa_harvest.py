"""0.0.1 — حصاد حزمة UAA: مهمة، وكلاء، ملفات بيانات، وطلب HTTP واحد.

اللي التستات دي بتحرسه:
* كل أداة جديدة معلنة في السجل بالبوابة الصح (قراءة = بلا موافقة، والباقي
  موافقة إلزامية)، ومفيش أداة جديدة بتوصل من غير تسجيل.
* تعريف وكيل ما يقدرش يمنح أدوات ممنوعة (mission_run/subagent_run/agent_define)
  ولا أدوات مش موجودة.
* وصف ملف بيانات بيقرا من مساحة العمل بس، والملف بره المساحة بيترفض.
* طلب HTTP: الوجهة الخاصة مرفوضة من جوّه الأداة حتى لو الطلب طلب غير كده،
  وGET بجسم مرفوض.
"""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.registry import approval_level, category_of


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


class RegistryWiringTests(unittest.TestCase):
    def test_the_six_tools_are_declared_with_the_right_gate(self):
        expected = {"mission_status": "none", "agent_list": "none",
                    "data_profile": "none", "mission_run": "always",
                    "agent_define": "always", "http_request": "always"}
        for name, level in expected.items():
            self.assertEqual(approval_level(name), level, name)

    def test_the_two_gate_lists_do_not_drift(self):
        """ALWAYS_APPROVAL في السجل لازم تكون جوّه actions.SENSITIVE.

        الغلطة اللي التست ده بيمنعها: أداة تتعلن «موافقة إلزامية» في السجل
        وتعدّي من غير موافقة لأن البوابة الحقيقية قايمة تانية.
        """
        from agent.actions import SENSITIVE
        from agent.registry import ALWAYS_APPROVAL
        missing = sorted(ALWAYS_APPROVAL - SENSITIVE)
        self.assertEqual(missing, [], f"أدوات معلنة موافقة ومش محمية: {missing}")

    def test_new_categories_are_known(self):
        self.assertEqual(category_of("mission_run"), "autonomy")
        self.assertEqual(category_of("http_request"), "api")
        self.assertEqual(category_of("data_profile"), "data")


class RealAgentTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.agent = make_agent(self.root)
        self.addCleanup(self.agent.close)
        self.tools = self.agent.tools

    def test_every_new_tool_is_in_the_registry_and_has_a_spec(self):
        specs = self.tools.specs()
        for name in ("mission_run", "mission_status", "agent_define",
                     "agent_list", "http_request", "data_profile"):
            self.assertIn(name, self.tools.registry, name)
            self.assertIn(name, specs, f"مفيش spec للـ{name}")

    def test_always_approval_tools_are_gated_by_the_tool_layer(self):
        for name in ("mission_run", "agent_define", "http_request"):
            self.assertTrue(self.tools.requires_approval(name, {}), name)
        for name in ("mission_status", "agent_list", "data_profile"):
            self.assertFalse(self.tools.requires_approval(name, {}), name)

    def test_agent_define_refuses_forbidden_and_unknown_tools(self):
        with self.assertRaises(Exception):
            self.tools.agent_define("helper", "مساعد", "mission_run")
        with self.assertRaises(Exception):
            self.tools.agent_define("helper", "مساعد", "no_such_tool")
        out = json.loads(self.tools.agent_define("helper", "مساعد", "read_file, recall"))
        self.assertEqual(out["name"], "helper")
        self.assertEqual(out["tools"], ["read_file", "recall"])
        names = [a["name"] for a in json.loads(self.tools.agent_list())["agents"]]
        self.assertIn("helper", names)
        self.assertIn("researcher", names)

    def test_data_profile_reads_a_csv_inside_the_workspace(self):
        (self.root / "ws" / "sales.csv").write_text(
            "city,amount\nCairo,10\nGiza,20\nCairo,30\n", encoding="utf-8")
        out = json.loads(self.tools.data_profile("sales.csv"))
        self.assertEqual(out["rows"], 3)
        self.assertEqual(out["columns"]["amount"]["type"], "number")
        self.assertEqual(out["columns"]["amount"]["sum"], 60.0)
        self.assertEqual(out["columns"]["city"]["distinct"], 2)

    def test_data_profile_refuses_a_path_outside_the_workspace(self):
        with self.assertRaises(Exception):
            self.tools.data_profile("/etc/passwd")

    def test_http_request_refuses_private_targets_and_get_with_body(self):
        with self.assertRaises(Exception) as ctx:
            self.tools.http_request("GET", "http://127.0.0.1:8765/api/state")
        self.assertIn("رفض", str(ctx.exception))
        with self.assertRaises(Exception):
            self.tools.http_request("GET", "https://example.com", "", "body")

    def test_mission_run_goes_through_the_mission_layer(self):
        out = json.loads(self.tools.mission_run("رتّب خطة أسبوع"))
        self.assertIn("mission_id", out)
        status = json.loads(self.tools.mission_status(out["mission_id"]))
        self.assertEqual(status["mission_id"], out["mission_id"])


if __name__ == "__main__":
    unittest.main()
