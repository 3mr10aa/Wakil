"""0.0.1 — P0: عقد السطح العام محفوظ قبل أي تفكيك.

`tests/contracts/surface.json` هو صورة السطح الحالي: أسماء الأدوات، وسائط كل
أداة، مستوى الموافقة، ومسارات الـHTTP. أي تفكيك لـ`server.py`/`tools.py`/
`loop.py` لازم يخلّي الصورة دي زي ما هي؛ لو تغيّرت، التست بيقول إيه اللي
اتغيّر بالظبط. تحديث الصورة قرار واعٍ (تشغيل `scripts/make_surface.py`) مش
حاجة بتحصل بالغلط.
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

ROOT = Path(__file__).resolve().parents[1]
SURFACE = ROOT / "tests" / "contracts" / "surface.json"


class ContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = json.loads(SURFACE.read_text(encoding="utf-8"))
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name)
        (root / "data").mkdir(); (root / "ws").mkdir(); (root / "skills").mkdir()
        cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
        cfg.config_path = str(root / "config.toml")
        cfg.skills_dir = str(root / "skills")
        cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
        cfg.resolve_paths()
        cls.agent = Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))
        cls.specs = cls.agent.tools.specs()

    @classmethod
    def tearDownClass(cls):
        cls.agent.close()
        cls.tmp.cleanup()

    def test_no_tool_disappeared_or_was_renamed(self):
        missing = sorted(set(self.saved["tools"]) - set(self.specs))
        self.assertEqual(missing, [], f"أدوات اختفت من السطح: {missing}")

    def test_every_tool_keeps_its_parameters(self):
        for name, params in self.saved["tools"].items():
            now = sorted((self.specs[name].get("parameters") or {}).get("properties", {}).keys())
            self.assertEqual(now, params, f"وسائط {name} اتغيرت")

    def test_approval_levels_are_unchanged(self):
        from agent.registry import approval_level
        for name, level in self.saved["approval"].items():
            self.assertEqual(approval_level(name), level, f"مستوى الموافقة لـ{name} اتغير")

    def test_no_http_route_disappeared(self):
        server = (ROOT / "agent" / "server.py").read_text(encoding="utf-8")
        missing = [r for r in self.saved["routes"] if f'"{r}"' not in server]
        self.assertEqual(missing, [], f"مسارات اختفت: {missing}")


if __name__ == "__main__":
    unittest.main()
