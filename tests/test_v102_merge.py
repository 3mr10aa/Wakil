"""v1.0.2 merge tests: context budget, docker sandbox argv/fail-closed,
calculator, glob confinement, skills pack, config validation."""
import tempfile, unittest
from pathlib import Path
from unittest import mock
from agent.context import fit_messages, total_tokens
from agent.code_exec import docker_command, run_code, CodeExecError
from agent.config import Config
from agent.memory import Memory
from agent.skills import load_skills
from agent.tools import Tools, ToolError

class ContextTests(unittest.TestCase):
    def test_fit_keeps_system_and_latest_drops_old(self):
        msgs=[{"role":"system","content":"قواعد"}]+[
            {"role":"user","content":"سؤال قديم "*200},
            {"role":"assistant","content":"رد قديم "*200},
            {"role":"user","content":"السؤال الحالي"}]
        out=fit_messages(msgs,300)
        self.assertEqual(out[0]["role"],"system")
        self.assertEqual(out[-1]["content"],"السؤال الحالي")
        self.assertLessEqual(total_tokens(out),400)
    def test_tool_group_atomic(self):
        msgs=[{"role":"system","content":"s"},
              {"role":"user","content":"x "*500},
              {"role":"assistant","content":"","tool_calls":[{"id":"1"}]},
              {"role":"tool","content":"نتيجة "*500,"tool_call_id":"1"},
              {"role":"user","content":"التالي"}]
        out=fit_messages(msgs,200)
        roles=[m["role"] for m in out]
        if "tool" in roles:  # never orphan
            self.assertIn("assistant",roles[:roles.index("tool")])

class DockerTests(unittest.TestCase):
    def test_argv_hardened_no_code_in_argv(self):
        argv=docker_command("python:3.12-slim")
        for flag in ("--network","none","--read-only","--cap-drop","ALL","no-new-privileges"):
            self.assertIn(flag,argv)
        self.assertNotIn("print(1)",argv)
    def test_fail_closed_without_docker(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("agent.code_exec.shutil.which",return_value=None):
            with self.assertRaises(CodeExecError):
                run_code("print(1)",Path(d),sandbox="docker")

class ToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); base=Path(self.tmp.name)
        cfg=Config(data_dir=base/"data",workspace_dirs=[base/"ws"])
        cfg.workspace_dirs[0].mkdir(parents=True); cfg.data_dir.mkdir(parents=True,exist_ok=True)
        (cfg.workspace_dirs[0]/"a.py").write_text("x=1",encoding="utf-8")
        (cfg.workspace_dirs[0]/"b.txt").write_text("y",encoding="utf-8")
        self.tools=Tools(cfg,Memory(base/"m.db"))
    def tearDown(self): self.tmp.cleanup()
    def test_calculator(self):
        self.assertIn("= 59",self.tools.calculator("(12.5*4)+sqrt(81)"))
        for bad in ("__import__('os')","open('x')","2**1000","x+1"):
            with self.assertRaises(ToolError): self.tools.calculator(bad)
    def test_glob_confined(self):
        self.assertIn("a.py",self.tools.glob_files("**/*.py"))
        with self.assertRaises(ToolError): self.tools.glob_files("../*.py")
    def test_registry_read_only(self):
        specs=self.tools.specs()
        for n in ("calculator","glob_files"):
            self.assertTrue(specs[n]["read_only"]); self.assertEqual(specs[n]["approval"],"none")

class PackTests(unittest.TestCase):
    def test_skills_pack_loads(self):
        skills=load_skills(Path(__file__).parent.parent/"skills")
        self.assertGreaterEqual(len(skills),12)
    def test_config_sandbox_validation(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"config.toml"
            p.write_text('[agent]\ndata_dir="%s/data"\nworkspace_dirs=["%s/ws"]\ncode_sandbox="evil"\ncontext_budget_tokens=5\n'%(d,d),encoding="utf-8")
            cfg=Config.load(p)
            self.assertEqual(cfg.code_sandbox,"none")
            self.assertEqual(cfg.context_budget_tokens,1000)
if __name__=="__main__": unittest.main()
