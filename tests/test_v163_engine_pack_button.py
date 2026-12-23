"""زرار حزمة المحرك — ٢٣ ديسمبر.

العيب: البطاقة الصحية كانت تقول «مكتبة المحرك مش موجودة» من غير أي زرار،
مع إن مُوزّع الإصلاحات لسه بيعرف ``engine_pack``. تشخيص بلا حل.
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent import selfheal
from agent.config import Config


def _cfg(root: Path):
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    return cfg


class EnginePackButtonTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.cfg = _cfg(self.root)

    def test_the_button_is_there_when_the_library_is_missing_and_a_pack_exists(self):
        with mock.patch.object(Config, "package_root", return_value=self.root), \
             mock.patch("agent.engine_pack.find_pack",
                        return_value={"found": True,
                                      "path": str(self.root / "p.zip")}):
            items = {i["key"]: i for i in selfheal.check_all(self.cfg, self.root)}
        engine = items["engine"]
        self.assertFalse(engine["ok"])
        self.assertEqual(engine["fix"], "engine_pack")
        self.assertIn("حزمة", engine["fix_label_ar"])
        self.assertIn("حزمة", engine["detail_ar"])

    def test_no_button_when_there_is_no_pack_to_install(self):
        with mock.patch.object(Config, "package_root", return_value=self.root), \
             mock.patch("agent.engine_pack.find_pack",
                        return_value={"found": False, "searched": []}):
            items = {i["key"]: i for i in selfheal.check_all(self.cfg, self.root)}
        self.assertEqual(items["engine"]["fix"], "",
                         "ماينفعش نعرض زرار لحاجة مش موجودة")

    def test_no_button_when_the_engine_is_healthy(self):
        with mock.patch.object(Config, "package_root", return_value=self.root), \
             mock.patch("agent.engine_local.available",
                        return_value=(True, "qwen.gguf + libllama")):
            items = {i["key"]: i for i in selfheal.check_all(self.cfg, self.root)}
        engine = items["engine"]
        self.assertTrue(engine["ok"])
        self.assertEqual(engine["fix"], "")

    def test_a_broken_pack_lookup_does_not_hide_the_diagnosis(self):
        with mock.patch.object(Config, "package_root", return_value=self.root), \
             mock.patch("agent.engine_pack.find_pack",
                        side_effect=RuntimeError("المسار مش مقروء")):
            items = {i["key"]: i for i in selfheal.check_all(self.cfg, self.root)}
        engine = items["engine"]
        self.assertFalse(engine["ok"])
        self.assertEqual(engine["fix"], "")
        self.assertIn("RuntimeError", engine["detail_ar"])


if __name__ == "__main__":
    unittest.main()
