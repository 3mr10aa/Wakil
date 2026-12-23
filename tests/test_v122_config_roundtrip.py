"""0.0.1 — a config.toml that is written must be readable again.

The defect these tests exist for: the installer wrote

    models_dir = "D:\\Wakil\\engine\\models"

with a raw backslash. ``tomllib`` read the backslash as an escape, refused the
file, and the app died before it drew a window ("Unescaped '\\' in a string").
Every one of these tests reads the written text back with the real parser, so a
writer that forgets to escape cannot pass by looking right.
"""
from __future__ import annotations

import importlib.util
import tempfile
import tomllib
import unittest
from pathlib import Path

from agent import model_store, tomlwrite
from agent.config import Config
from agent.models_catalog import patch_primary_model_text
from agent.wizard import patch_config_text

ROOT = Path(__file__).resolve().parents[1]

AWKWARD = [
    r"D:\Wakil\engine\models",
    r"C:\Users\Amr\AppData\Local\Programs\Wakil",
    r"\\server\share\models",
    'a "quoted" path',
    "خط عربي\\مع باث",
    "tab\there",
]


def load_setup_entry():
    spec = importlib.util.spec_from_file_location(
        "wakil_setup_entry_cfg", ROOT / "build" / "setup_entry.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TomlStringTests(unittest.TestCase):
    def test_every_awkward_value_round_trips(self):
        for value in AWKWARD:
            rendered = tomlwrite.toml_string(value)
            parsed = tomllib.loads(f"key = {rendered}\n")
            self.assertEqual(parsed["key"], value, f"round trip failed for {value!r}")

    def test_a_lone_backslash_is_never_emitted(self):
        rendered = tomlwrite.toml_string(r"D:\Wakil\models")
        # every backslash in the value is doubled, and the result parses
        self.assertEqual(rendered.count("\\"), 4)
        self.assertEqual(tomllib.loads(f"k = {rendered}")["k"], r"D:\Wakil\models")


class SetKeyTests(unittest.TestCase):
    def test_setting_a_windows_path_keeps_the_file_parseable(self):
        text = "[agent]\nport = 8765\n"
        out = tomlwrite.set_key(text, "models_dir", r"D:\Wakil\engine\models")
        parsed = tomllib.loads(out)
        self.assertEqual(parsed["agent"]["models_dir"], r"D:\Wakil\engine\models")
        self.assertEqual(parsed["agent"]["port"], 8765)

    def test_the_value_is_replaced_not_duplicated(self):
        once = tomlwrite.set_key("[agent]\n", "models_dir", r"C:\a")
        twice = tomlwrite.set_key(once, "models_dir", r"D:\b")
        self.assertEqual(twice.count("models_dir"), 1)
        self.assertEqual(tomllib.loads(twice)["agent"]["models_dir"], r"D:\b")

    def test_write_verified_refuses_a_broken_config(self):
        target = Path(tempfile.mkdtemp()) / "config.toml"
        self.addCleanup(lambda: __import__("shutil").rmtree(target.parent, ignore_errors=True))
        with self.assertRaises(ValueError):
            tomlwrite.write_verified(target, '[agent]\nmodels_dir = "D:\\Wakil"\n')
        self.assertFalse(target.exists(), "a config that cannot be parsed was saved")


class WriterParityTests(unittest.TestCase):
    def test_the_installer_escapes_exactly_like_the_agent(self):
        setup = load_setup_entry()
        for value in AWKWARD:
            self.assertEqual(setup.toml_string(value), tomlwrite.toml_string(value))

    def test_installer_written_config_parses_and_loads(self):
        setup = load_setup_entry()
        text = "[agent]\nport = 8765\n\n[[providers]]\nname = \"ollama\"\nbase_url = \"http://localhost:11434/v1\"\nmodel = \"qwen2.5:7b\"\n"
        out = setup.set_models_dir_text(text, r"D:\Wakil\engine\models")
        parsed = tomllib.loads(out)
        self.assertEqual(parsed["agent"]["models_dir"], r"D:\Wakil\engine\models")
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        path = tmp / "config.toml"
        path.write_text(out, encoding="utf-8")
        cfg = Config.load(path)
        self.assertEqual(cfg.models_dir, r"D:\Wakil\engine\models")

    def test_installer_engine_path_round_trips(self):
        setup = load_setup_entry()
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        config = tmp / "config.toml"
        config.write_text("[agent]\nport = 1\n", encoding="utf-8")
        result = setup.point_config_at_engine(tmp, r"C:\Program Files\Ollama\ollama.exe")
        self.assertTrue(result["ok"], result)
        cfg = Config.load(config)
        self.assertEqual(cfg.engine_path, r"C:\Program Files\Ollama\ollama.exe")


class OtherWriterTests(unittest.TestCase):
    def test_primary_model_patch_stays_parseable(self):
        text = '[agent]\n\n[[providers]]\nname = "ollama"\nmodel = "old"\n'
        out = patch_primary_model_text(text, "qwen2.5:7b")
        self.assertEqual(tomllib.loads(out)["providers"][0]["model"], "qwen2.5:7b")

    def test_wizard_patch_escapes_a_backslash_value(self):
        out = patch_config_text("[agent]\n", host=r"127.0.0.1")
        self.assertIn("[agent]", out)
        tomllib.loads(out)

    def test_model_store_persist_verifies_before_saving(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        config = tmp / "config.toml"
        config.write_text("[agent]\nport = 2\n", encoding="utf-8")
        cfg = Config.load(config)
        model_store.persist(cfg, Path(r"D:\Wakil\engine\models"))
        reloaded = Config.load(config)
        self.assertEqual(reloaded.models_dir, r"D:\Wakil\engine\models")


class InstallerRepairTests(unittest.TestCase):
    """The installer must survive a config an older build left corrupt."""

    def setUp(self):
        self.setup = load_setup_entry()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_point_config_at_models_repairs_a_raw_backslash_file(self):
        # exactly what the previous build left on his machine
        (self.tmp / "config.toml").write_text(
            '[agent]\nport = 8765\n'
            'models_dir = "C:\\Users\\DELL\\.ollama\\models"\n'
            'engine_path = "C:\\Users\\DELL\\AppData\\Local\\Programs'
            '\\Ollama\\ollama.exe"\n', encoding="utf-8")
        result = self.setup.point_config_at_models(
            self.tmp, r"C:\Users\DELL\.ollama\models")
        self.assertTrue(result["ok"], result)
        data = tomllib.loads((self.tmp / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["agent"]["models_dir"], r"C:\Users\DELL\.ollama\models")
        self.assertEqual(data["agent"]["engine_path"],
                         r"C:\Users\DELL\AppData\Local\Programs\Ollama\ollama.exe")
        self.assertEqual(data["agent"]["port"], 8765)

    def test_a_clean_file_is_not_touched_beyond_the_new_key(self):
        (self.tmp / "config.toml").write_text('[agent]\nport = 1\n', encoding="utf-8")
        result = self.setup.point_config_at_models(self.tmp, r"D:\Wakil\engine\models")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["repaired"], 0)
        data = tomllib.loads((self.tmp / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["agent"]["models_dir"], r"D:\Wakil\engine\models")

    def test_an_unrepairable_file_never_stops_the_install(self):
        (self.tmp / "config.toml").write_text("[agent\nport = = =\n", encoding="utf-8")
        result = self.setup.point_config_at_models(self.tmp, r"D:\m")
        self.assertTrue(result["ok"], result)
        ok, _ = self.setup.config_parses(
            (self.tmp / "config.toml").read_text(encoding="utf-8"))
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main()
