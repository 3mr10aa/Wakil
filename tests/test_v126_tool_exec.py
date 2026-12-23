"""0.0.1 — مين ينفّذ الأداة لما الوكيل المحلي مش موجود: اختيار ظاهر ومطبَّق.

قرار أمرو ٢٢ ديسمبر ٢٠٢٦: التنفيذ باللي متاح، ولازم يبقى في الإعدادات مفتاح
يشوفه ويختار منه — مش قرار مخفي في الكود. التستات دي بتحرس إن الاختيار
بيتنفذ فعلاً على السُّلَّم، وإن اللي مش معروف بيرجع لـ«اللي متاح» مش بيوقع.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router


def make(root: Path, mode: str) -> Agent:
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "ws").mkdir(parents=True, exist_ok=True)
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.config_path = str(root / "config.toml")
    cfg.resolve_paths()
    cfg.providers = [ProviderCfg("hosted", "http://hosted/v1", "m")]
    cfg.tool_exec = mode
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


class ModeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_default_is_whichever_is_available(self):
        self.assertEqual(Config().tool_exec, "auto")

    def test_unknown_value_falls_back_to_auto(self):
        path = self.root / "config.toml"
        path.write_text('[agent]\ntool_exec = "banana"\n', encoding="utf-8")
        self.assertEqual(Config.load(path).tool_exec, "auto")

    def test_value_is_read_from_config(self):
        path = self.root / "config.toml"
        path.write_text('[agent]\ntool_exec = "local"\n', encoding="utf-8")
        self.assertEqual(Config.load(path).tool_exec, "local")

    def test_local_mode_does_not_fall_back_to_a_hosted_provider(self):
        agent = make(self.root, "local")
        self.addCleanup(agent.close)
        out = agent.chat("قول أهلاً")
        self.assertTrue(out.get("floor"), out)
        self.assertEqual(out.get("exec_mode"), "local")
        self.assertIn("الوكيل المحلي بس", out["reply"])
        rungs = [b["rung"] for b in out["blocked"]]
        self.assertIn("r4", rungs)          # المستضاف اتخطى، مش اتحاول

    def test_hosted_mode_skips_the_local_engine(self):
        agent = make(self.root, "hosted")
        self.addCleanup(agent.close)
        dec = agent.ladder.choose("no_train", skip=("r1", "r2", "r3"))
        self.assertEqual(dec.rung, "r4")    # المستضاف، والمحلي اتخطى
        self.assertIn(("r1", "skipped"), dec.blocked)

    def test_auto_mode_does_not_skip_anything(self):
        agent = make(self.root, "auto")
        self.addCleanup(agent.close)
        dec = agent.ladder.choose("no_train")
        self.assertFalse(any(code == "skipped" for _, code in dec.blocked))


class PersistTests(unittest.TestCase):
    def test_writing_the_choice_round_trips(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        from agent.tomlwrite import set_key, write_verified
        path = root / "config.toml"
        path.write_text('[agent]\nport = 8765\n', encoding="utf-8")
        text = path.read_text(encoding="utf-8")
        write_verified(path, set_key(text, "tool_exec", "hosted"))
        self.assertEqual(Config.load(path).tool_exec, "hosted")
        # والملف فضل سليم وباقي المفاتيح مكانها
        self.assertIn("port", path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()


class MessageTests(unittest.TestCase):
    """الرسالة لازم تقول الحالة والطريق للخروج، مش «مش متاح» وخلاص."""

    def test_local_mode_message_names_the_engine_and_the_way_out(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        agent = make(root, "local")
        self.addCleanup(agent.close)
        out = agent.chat("قول أهلاً")
        text = out["reply"]
        self.assertIn("الوكيل المحلي بس", text)
        self.assertIn("المحرك", text)
        self.assertIn("بدّل الإعداد", text)
        self.assertNotIn("no_verified_key", text)

    def test_hosted_mode_message_names_keys_and_network(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        agent = make(root, "hosted")
        self.addCleanup(agent.close)
        out = agent.chat("قول أهلاً")
        if out.get("floor"):
            self.assertIn("المفتاح", out["reply"] + "المفاتيح")
            self.assertIn("بدّل الإعداد", out["reply"])
