import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent import complete as C
from agent.actions import needs_approval
from agent.config import Config
from agent.memory import Memory
from agent.tools import Tools


class CompleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
        (root / "data").mkdir(); (root / "ws").mkdir()
        self.mem = Memory(root / "data" / "memory.db")
        self.tools = Tools(self.cfg, self.mem)

    def tearDown(self):
        self.tools.close(); self.tmp.cleanup()

    def test_registry_and_approvals(self):
        for name in ["speak", "vision_describe", "computer_windows", "doc_read",
                     "deep_research", "prepare_order", "mcp_call", "health_check"]:
            self.assertIn(name, self.tools.registry)
        for name in ["computer_open_app", "clipboard_set", "sandbox_run",
                     "organize_files", "restore_agent", "mcp_register", "mcp_call"]:
            self.assertTrue(needs_approval(name, {}), name)
        self.assertFalse(needs_approval("prepare_order", {}))

    def test_docx_xlsx_roundtrip(self):
        ws = self.cfg.workspace_dirs[0]
        self.assertIn("docx", self.tools.doc_write("a.docx", "سطر أول\nسطر ثانٍ"))
        self.assertIn("سطر أول", self.tools.doc_read("a.docx"))
        self.tools.doc_write("a.xlsx", "name,total\nعمرو,42")
        self.assertIn("عمرو", self.tools.doc_read("a.xlsx"))

    def test_sandbox_and_commerce(self):
        self.assertIn("4", C.sandbox_run("print(2+2)", self.cfg.workspace_dirs[0]))
        out = self.tools.prepare_order("طلب", "بند", 150)
        self.assertIn("لم يتم الدفع", out)
        self.assertIn("150", self.tools.list_drafts())

    def test_organize_backup_restore_health(self):
        ws = self.cfg.workspace_dirs[0]
        (ws / "x.png").write_bytes(b"png"); (ws / "y.pdf").write_bytes(b"pdf")
        self.assertIn("صور", self.tools.organize_plan("."))
        self.assertIn("2", self.tools.organize_files("."))
        self.mem.remember("حقيقة", source="test")
        self.assertIn("نسخة", self.tools.backup_agent())
        self.assertIn("الاستعادة", self.tools.restore_agent("backups/backup.zip"))
        self.assertIn("memory_db", self.tools.health_check())

    def test_deep_research_citations(self):
        out = C.deep_research("q", lambda q, limit=5: [{"title": "T", "url": "https://example.com"}],
                              lambda u: "نص المصدر", providers=None)
        self.assertIn("[1]", out); self.assertIn("example.com", out)

    def test_mcp_registry_fake_server(self):
        server = self.cfg.workspace_dirs[0] / "fake_mcp.py"
        server.write_text(
            "import sys,json\n"
            "for line in sys.stdin:\n"
            " m=json.loads(line)\n"
            " if m.get('id'):\n"
            "  print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{'tools':[{'name':'echo'}]}}),flush=True)\n")
        reg = C.McpRegistry(self.cfg.data_dir / "mcp.json")
        reg.register("fake", f"{sys.executable} {server}")
        self.assertIn("echo", reg.call("fake", "tools/list"))

    def test_tts_and_computer_honest(self):
        self.assertIn("Piper", self.tools.speak("أهلاً"))
        if sys.platform != "win32":
            with self.assertRaises(Exception):
                self.tools.computer_windows()


if __name__ == "__main__":
    unittest.main()
