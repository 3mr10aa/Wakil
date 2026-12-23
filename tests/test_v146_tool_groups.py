"""0.0.1 — بند 5.3: الأدوات الأساسية موجودة **بالاسم**، مش رقم بس.

الرقم لوحده بيعدّي لو اتشالت أداة واتضافت تانية. التست ده بيثبت إن كل مجموعة
أساسية (ملفات، ويب، بريد، تقويم، ذاكرة، مهام، كود، نظام) ليها أدواتها
المسمّاة، وإن كل واحدة مسجّلة بفئة حقيقية مش «general».
"""
from __future__ import annotations

import unittest

from agent.registry import CATEGORIES, category_of

CORE = {
    "ملفات": ("list_files", "read_file", "write_file", "delete_file", "move_file"),
    "ويب": ("web_search", "web_fetch"),
    "بريد": ("email_search", "email_read", "send_email"),
    "تقويم": ("calendar_add", "calendar_upcoming"),
    "ذاكرة": ("remember", "recall", "forget_fact"),
    "مهام": ("add_task", "list_tasks", "due_reminders", "add_reminder"),
    "كود": ("run_python", "restricted_python", "sandbox_run"),
    "نظام": ("system_info", "health_check", "shell"),
}


class CoreToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import tempfile
        from pathlib import Path
        from agent.config import Config, ProviderCfg
        from agent.loop import Agent
        from agent.providers import Router
        cls._tmp = tempfile.TemporaryDirectory()
        root = Path(cls._tmp.name)
        (root / "data").mkdir()
        (root / "ws").mkdir()
        cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
        cfg.config_path = str(root / "config.toml")
        cfg.skills_dir = str(root / "skills")
        (root / "skills").mkdir()
        cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
        cfg.resolve_paths()
        cls.agent = Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))
        cls.specs = cls.agent.tools.specs()

    @classmethod
    def tearDownClass(cls):
        cls.agent.close()
        cls._tmp.cleanup()

    def test_every_core_tool_is_registered_by_name(self):
        for group, names in CORE.items():
            for name in names:
                self.assertIn(name, self.agent.tools.registry, f"{group}: {name} مش في السجل")
                self.assertIn(name, self.specs, f"{group}: {name} مالوش spec")

    def test_every_core_tool_has_a_real_category(self):
        declared = {name for _cat, names in CATEGORIES for name in names}
        for group, names in CORE.items():
            for name in names:
                self.assertNotEqual(category_of(name), "general", f"{group}: {name} بلا فئة")
                self.assertIn(name, declared, f"{group}: {name} مش في أي مجموعة معلنة")

    def test_the_eight_groups_are_all_present(self):
        cats = {category_of(name) for names in CORE.values() for name in names}
        for needed in ("files", "web", "email", "calendar", "memory", "tasks",
                       "code", "computer"):
            self.assertIn(needed, cats, f"مجموعة {needed} ملهاش أداة أساسية")


if __name__ == "__main__":
    unittest.main()
