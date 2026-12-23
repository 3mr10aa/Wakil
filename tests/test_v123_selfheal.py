"""0.0.1 — the app checks itself and repairs what it can.

Amr's standard: anything I would otherwise ask him to check, the app checks
itself. These tests hold that to its word by breaking each of the five things
in turn and asserting the app notices, says so in Arabic, and fixes the ones it
said it would fix.
"""
from __future__ import annotations

import os
import socket
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from agent import selfheal
from agent.config import Config


class SelfHealTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        (self.root / "config.toml").write_text(
            '[agent]\nport = 8899\ndata_dir = "data"\n', encoding="utf-8")
        self.cfg = Config.load(self.root / "config.toml").resolve_paths()

    def keys(self, items):
        return {i["key"]: i for i in items}

    def test_all_five_checks_are_present(self):
        items = selfheal.check_all(self.cfg, self.root)
        self.assertEqual(sorted(self.keys(items)),
                         ["config", "data", "engine", "models", "port"])

    def test_a_broken_config_is_detected_and_repaired(self):
        (self.root / "config.toml").write_text(
            '[agent]\nport = 8899\nmodels_dir = "C:\\Users\\DELL\\.ollama\\models"\n',
            encoding="utf-8")
        items = self.keys(selfheal.check_all(self.cfg, self.root))
        self.assertFalse(items["config"]["ok"])
        self.assertTrue(items["config"]["auto"])
        result = selfheal.apply_fix(self.cfg, self.root, "config")
        self.assertTrue(result["ok"], result)
        data = tomllib.loads((self.root / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["agent"]["models_dir"], r"C:\Users\DELL\.ollama\models")
        self.assertTrue((self.root / "config.toml.before-repair").is_file())

    def test_a_busy_port_is_detected_and_moved(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        self.addCleanup(sock.close)
        self.cfg.port = port
        items = self.keys(selfheal.check_all(self.cfg, self.root))
        self.assertFalse(items["port"]["ok"])
        self.assertTrue(items["port"]["auto"])
        result = selfheal.apply_fix(self.cfg, self.root, "port")
        self.assertTrue(result["ok"], result)
        self.assertNotEqual(self.cfg.port, port)
        data = tomllib.loads((self.root / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["agent"]["port"], self.cfg.port)

    def test_a_model_found_elsewhere_is_offered_and_moved(self):
        elsewhere = self.root / "old" / "models"
        (elsewhere / "blobs").mkdir(parents=True)
        (elsewhere / "blobs" / "sha256-x").write_bytes(b"w" * 1000)
        man = elsewhere / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5"
        man.mkdir(parents=True)
        (man / "7b").write_text("{}", encoding="utf-8")
        with mock.patch("agent.model_store.candidate_dirs", return_value=[elsewhere]):
            items = self.keys(selfheal.check_all(self.cfg, self.root))
            self.assertFalse(items["models"]["ok"])
            self.assertEqual(items["models"]["fix"], "models_move")
            result = selfheal.apply_fix(self.cfg, self.root, "models")
        self.assertTrue(result["ok"], result)
        moved = self.root / "engine" / "models" / "blobs" / "sha256-x"
        self.assertTrue(moved.is_file())
        self.assertFalse((elsewhere / "blobs" / "sha256-x").exists())

    def test_an_unwritable_data_folder_is_detected(self):
        blocked = self.root / "blocked"
        blocked.mkdir()
        blocked.chmod(0o500)
        self.addCleanup(lambda: blocked.chmod(0o700))
        self.cfg.data_dir = blocked / "data"
        items = self.keys(selfheal.check_all(self.cfg, self.root))
        if os.geteuid() == 0:          # root ignores the permission bits
            self.skipTest("running as root: write permissions are not enforced")
        self.assertFalse(items["data"]["ok"])
        self.assertTrue(items["data"]["auto"])

    def test_auto_fixes_never_claim_what_they_did_not_do(self):
        result = selfheal.run_auto(self.cfg, self.root)
        keys = {i["key"] for i in result["remaining"]}
        # nothing can fetch an engine or a model without the network: those stay
        self.assertIn("engine", keys)
        self.assertIn("models", keys)
        for line in result["fixed"]:
            self.assertTrue(line.strip())


if __name__ == "__main__":
    unittest.main()


class EnginePackTests(unittest.TestCase):
    """The pack he already has must beat a 1.8 GB download."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        (self.root / "config.toml").write_text('[agent]\nport = 8899\n', encoding="utf-8")
        self.cfg = Config.load(self.root / "config.toml").resolve_paths()

    def _pack(self, where: Path) -> Path:
        import zipfile
        where.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(where, "w") as bundle:
            bundle.writestr("ollama.exe", b"MZengine" + b"\0" * 4096)
            bundle.writestr("lib/ollama/libllama.dll", b"dll")
        return where

    def test_the_search_names_every_folder_it_looked_in(self):
        from agent import engine_pack
        result = engine_pack.find_pack(self.cfg)
        self.assertFalse(result["found"])
        self.assertTrue(result["searched"])
        line = engine_pack.describe_search(result)
        self.assertIn("engine-pack-0.0.1.zip", line)

    def test_a_pack_beside_the_app_is_found_and_installed(self):
        from agent import engine_pack
        with mock.patch.object(Config, "package_root", return_value=self.root):
            pack = self._pack(self.root / engine_pack.PACK_NAME)
            found = engine_pack.find_pack(self.cfg)
            self.assertTrue(found["found"], found)
            # authenticity is covered by its own test; here it is about discovery
            with mock.patch.object(engine_pack, "verify_pack", return_value={"ok": True}):
                result = engine_pack.install_pack(self.cfg, str(pack))
        self.assertTrue(result["ok"], result)
        self.assertTrue((self.root / "engine" / "ollama.exe").is_file())

    def test_a_cuda_pack_is_refused(self):
        from agent import engine_pack
        import zipfile
        with mock.patch.object(Config, "package_root", return_value=self.root):
            bad = self.root / "bad.zip"
            with zipfile.ZipFile(bad, "w") as bundle:
                bundle.writestr("ollama.exe", b"MZ")
                bundle.writestr("lib/ollama/cuda_v12/ggml-cuda.dll", b"x")
            with mock.patch.object(engine_pack, "verify_pack", return_value={"ok": True}):
                result = engine_pack.install_pack(self.cfg, str(bad))
        self.assertFalse(result["ok"])
        self.assertIn("CUDA", result["message"])

    def test_the_health_card_offers_the_pack_when_one_exists(self):
        from agent import engine_pack
        with mock.patch.object(Config, "package_root", return_value=self.root), \
             mock.patch("agent.engine_pack.find_pack",
                        return_value={"found": True, "path": str(self.root / "p.zip"),
                                      "searched": [str(self.root / "p.zip")]}), \
             mock.patch("agent.engine_pack.verify_pack", return_value={"ok": True}):
            items = {i["key"]: i for i in selfheal.check_all(self.cfg, self.root)}
        self.assertEqual(items["engine"]["fix"], "engine_pack")
        self.assertIn("حزمة", items["engine"]["detail_ar"])

    def test_a_pack_the_browser_renamed_is_still_found(self):
        from agent import engine_pack
        with mock.patch.object(Config, "package_root", return_value=self.root):
            self._pack(self.root / "engine-pack-0.0.1 (1).zip")
            found = engine_pack.find_pack(self.cfg)
        self.assertTrue(found["found"], found)
        self.assertIn("(1)", found["path"])

    def test_a_pack_with_the_right_name_and_wrong_bytes_is_refused(self):
        """Discovery by name is fine; trust must come from the digest."""
        from agent import engine_pack
        import zipfile
        with mock.patch.object(Config, "package_root", return_value=self.root):
            wrong = self.root / engine_pack.PACK_NAME
            with zipfile.ZipFile(wrong, "w") as bundle:
                bundle.writestr("ollama.exe", b"MZnot-ours" + b"\0" * 4096)
            check = engine_pack.verify_pack(wrong)
            self.assertFalse(check["ok"])
            self.assertIn("مش حزمة وكيل", check["message"])
            result = engine_pack.install_pack(self.cfg, str(wrong))
            self.assertFalse(result["ok"])
            self.assertEqual(result["reason"], "wrong_pack")
            # and nothing was unpacked
            self.assertFalse((self.root / "engine" / "ollama.exe").exists())

    def test_the_installer_refuses_a_wrong_pack_too(self):
        import importlib.util, zipfile
        spec = importlib.util.spec_from_file_location(
            "wakil_setup_pack", Path(__file__).resolve().parents[1] / "build" / "setup_entry.py")
        setup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup)
        payload = self.root / "payload"
        payload.mkdir(exist_ok=True)
        (payload / "Wakil.exe").write_bytes(b"MZ")
        wrong = payload / setup.ENGINE_PACK
        with zipfile.ZipFile(wrong, "w") as bundle:
            bundle.writestr("ollama.exe", b"MZnot-ours" + b"\0" * 4096)
        dst = self.root / "app"
        dst.mkdir()
        result = setup.install_engine(payload, dst)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "wrong_pack")
        self.assertFalse((dst / "engine" / "ollama.exe").exists())
