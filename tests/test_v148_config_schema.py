"""0.0.1 — P0: تحقق مخطط الإعداد — القيمة الغلط تبان، مش تتبلع.

قبل كده أي `content_grade` مش معروف كان بيرجع للافتراضي في صمت، وأي مفتاح
غريب في `[agent]` كان بيتجاهل بلا أثر. السلوك الآمن ما اتغيّرش (لسه بيرجع
للافتراضي)، بس بقى مسجّل في `config.config_warnings` عشان يظهر في التشخيص.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.config import Config


def load(text: str) -> Config:
    tmp = Path(tempfile.mkdtemp())
    (tmp / "config.toml").write_text(text, encoding="utf-8")
    return Config.load(tmp / "config.toml")


BASE = '''
[agent]
data_dir = "{data}"
workspace_dirs = ["{ws}"]
{extra}
'''


class ConfigSchemaTests(unittest.TestCase):
    def make(self, extra: str) -> Config:
        tmp = Path(tempfile.mkdtemp())
        (tmp / "data").mkdir(exist_ok=True)
        (tmp / "ws").mkdir(exist_ok=True)
        (tmp / "config.toml").write_text(
            BASE.format(data=tmp / "data", ws=tmp / "ws", extra=extra), encoding="utf-8")
        return Config.load(tmp / "config.toml")

    def test_an_unknown_content_grade_is_reported_and_falls_back(self):
        cfg = self.make('content_grade = "train_everything"')
        self.assertEqual(cfg.content_grade, "no_train")
        self.assertTrue(any("content_grade" in w for w in cfg.config_warnings),
                        cfg.config_warnings)

    def test_a_known_content_grade_passes_without_warning(self):
        cfg = self.make('content_grade = "private"')
        self.assertEqual(cfg.content_grade, "private")
        self.assertEqual([w for w in cfg.config_warnings if "content_grade" in w], [])

    def test_an_unknown_agent_key_is_named(self):
        cfg = self.make('definitely_not_a_key = 1')
        self.assertTrue(any("definitely_not_a_key" in w for w in cfg.config_warnings),
                        cfg.config_warnings)

    def test_a_clean_config_has_no_warnings(self):
        cfg = self.make("")
        self.assertEqual(cfg.config_warnings, [], cfg.config_warnings)


if __name__ == "__main__":
    unittest.main()
