"""0.0.1 — the drive question, the models folder, and updating in place.

What these tests are for, stated the way the defect would be stated:

- The installer must ask before it writes. If it silently picked C, Amr's small
  system drive fills up; if it silently picked D, it writes to a drive that may
  not exist. Tested through the real argument/env path and the real page.
- A model he already has must never be downloaded again. If the installer only
  looked at the app's own folder, a 4.7 GB model sitting in `.ollama` would be
  ignored and fetched a second time. Tested with a prepared folder.
- Moving the models folder must leave nothing behind that breaks. If the config
  still points at the old path, the app starts with no models and no error.
- An update must not be able to install a truncated or substituted file, and it
  must not touch `data\\`. Both are tested by trying.
"""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from agent import model_store, updater
from agent.config import Config
from agent.engine import Engine

ROOT = Path(__file__).resolve().parents[1]


def load_setup_entry():
    path = ROOT / "build" / "setup_entry.py"
    spec = importlib.util.spec_from_file_location("wakil_setup_entry", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Resp:
    """A tiny stand-in for urlopen(): context manager + read()."""

    def __init__(self, payload: bytes, status: int = 200):
        self._payload = payload
        self.status = status
        self._done = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size: int | None = None):
        if size is None:
            size = len(self._payload)
        chunk, self._payload = self._payload[:size], self._payload[size:]
        return chunk


def cfg_with(**kw) -> Config:
    cfg = Config()
    for key, value in kw.items():
        setattr(cfg, key, value)
    return cfg


class VersionTests(unittest.TestCase):
    def test_versions_compare_numerically_not_as_text(self):
        self.assertTrue(updater.is_newer("0.0.10", "0.0.9"))
        self.assertFalse(updater.is_newer("0.0.9", "0.0.10"))
        self.assertTrue(updater.is_newer("v0.1", "0.0.1"))
        self.assertFalse(updater.is_newer("0.0.1", "0.0.1"))
        self.assertEqual(updater.parse_version("v0.0.2-beta+9"), (0, 0, 2))


class CheckTests(unittest.TestCase):
    def test_no_repository_configured_is_said_plainly(self):
        result = updater.check(cfg_with(update_repo="", update_feed_url=""))
        self.assertFalse(result["configured"])
        self.assertIn("repo", result["message"])

    def test_disabled_update_never_calls_the_network(self):
        def boom(_url):
            raise AssertionError("network touched while disabled")
        result = updater.check(cfg_with(update_repo="a/b", update_enabled=False),
                               opener=boom)
        self.assertFalse(result["configured"])

    def test_github_release_shape_is_understood(self):
        payload = {
            "tag_name": "v0.0.2",
            "body": "fixes",
            "assets": [
                {"name": "notes.txt", "browser_download_url": "u0", "size": 1},
                {"name": "Wakil.exe", "browser_download_url": "https://x/Wakil.exe",
                 "size": 1000, "digest": "sha256:" + "a" * 64},
            ],
        }
        cfg = cfg_with(update_repo="amr/wakil", update_asset="Wakil.exe")
        result = updater.check(cfg, opener=lambda u: _Resp(json.dumps(payload).encode()),
                               local_version="0.0.1")
        self.assertTrue(result["update_available"])
        self.assertEqual(result["latest"], "v0.0.2")
        self.assertEqual(result["url"], "https://x/Wakil.exe")
        self.assertEqual(result["sha256"], "a" * 64)
        self.assertEqual(result["feed"], "https://api.github.com/repos/amr/wakil/releases/latest")

    def test_plain_feed_shape_is_understood(self):
        payload = {"version": "0.0.3", "url": "https://x/Wakil.exe",
                   "size": 42, "sha256": "b" * 64}
        result = updater.check(cfg_with(update_feed_url="https://x/feed.json"),
                               opener=lambda u: _Resp(json.dumps(payload).encode()),
                               local_version="0.0.1")
        self.assertTrue(result["update_available"])
        self.assertEqual(result["size"], 42)

    def test_same_version_is_not_an_update(self):
        payload = {"tag_name": "v0.0.1", "assets": [
            {"name": "Wakil.exe", "browser_download_url": "u", "size": 5}]}
        result = updater.check(cfg_with(update_repo="a/b"),
                               opener=lambda u: _Resp(json.dumps(payload).encode()),
                               local_version="0.0.1")
        self.assertFalse(result["update_available"])

    def test_missing_release_404_is_a_message_not_a_crash(self):
        class NotFound(Exception):
            code = 404

        def opener(_url):
            raise updater.urllib.error.HTTPError(_url, 404, "nope", {}, io.BytesIO(b""))
        result = updater.check(cfg_with(update_repo="a/b"), opener=opener,
                               local_version="0.0.1")
        self.assertFalse(result["update_available"])
        self.assertIn("404", result["message"])


class DownloadGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_a_short_file_is_refused(self):
        result = updater.download("u", self.tmp / "a.exe",
                                  opener=lambda u: _Resp(b"MZ" + b"x" * 10),
                                  expect_size=100)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "size_mismatch")
        self.assertFalse((self.tmp / "a.exe").exists())

    def test_a_wrong_hash_is_refused(self):
        result = updater.download("u", self.tmp / "a.exe",
                                  opener=lambda u: _Resp(b"MZ" + b"x" * 10),
                                  expect_sha256="0" * 64)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "hash_mismatch")

    def test_something_that_is_not_an_exe_is_refused(self):
        result = updater.download("u", self.tmp / "a.exe",
                                  opener=lambda u: _Resp(b"<html>nope</html>"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "not_an_exe")

    def test_a_good_file_lands_with_its_hash(self):
        body = b"MZ" + b"y" * 40
        import hashlib
        sha = hashlib.sha256(body).hexdigest()
        result = updater.download("u", self.tmp / "a.exe",
                                  opener=lambda u: _Resp(body), expect_size=len(body),
                                  expect_sha256=sha)
        self.assertTrue(result["ok"])
        self.assertEqual(result["sha256"], sha)
        self.assertEqual((self.tmp / "a.exe").read_bytes(), body)


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        (self.root / "Wakil.exe").write_bytes(b"MZold")
        (self.root / "data").mkdir()
        (self.root / "data" / "facts.json").write_text("keep me", encoding="utf-8")

    def test_apply_refuses_an_older_release(self):
        result = updater.prepare_apply(cfg_with(), {"version": "0.0.0", "url": "u"},
                                       self.root, local_version="0.0.1")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "not_newer")

    def test_apply_stages_the_file_and_leaves_data_alone(self):
        body = b"MZnew"
        result = updater.prepare_apply(
            cfg_with(), {"version": "0.0.2", "url": "u", "size": len(body)},
            self.root, opener=lambda u: _Resp(body), local_version="0.0.1")
        self.assertTrue(result["ok"])
        self.assertTrue(Path(result["staged"]).is_file())
        script = Path(result["script"]).read_text(encoding="utf-8")
        self.assertIn("copy /Y", script)
        self.assertIn("Wakil.exe", script)
        self.assertIn(":retry", script)
        self.assertEqual((self.root / "data" / "facts.json").read_text(encoding="utf-8"),
                         "keep me")
        self.assertEqual((self.root / "Wakil.exe").read_bytes(), b"MZold")

    def test_swap_script_restores_the_previous_build_on_failure(self):
        script = updater.swap_script("new.exe", "Wakil.exe", "prev.exe")
        self.assertIn(":failed", script)
        self.assertIn('copy /Y "prev.exe" "Wakil.exe"', script)


class ModelStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def _fake_models(self, root: Path, model: str = "qwen2.5:7b") -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / "blobs").mkdir(exist_ok=True)
        (root / "blobs" / "sha256-abc").write_bytes(b"weights")
        man = root / "manifests" / "registry.ollama.ai" / "library" / model.split(":")[0]
        man.mkdir(parents=True, exist_ok=True)
        (man / model.split(":")[1]).write_text("{}", encoding="utf-8")
        return root

    def test_models_dir_defaults_to_the_app_folder(self):
        cfg = cfg_with()
        with mock.patch.object(Config, "package_root", return_value=self.tmp):
            self.assertEqual(model_store.models_dir(cfg),
                             self.tmp / "engine" / "models")

    def test_config_key_is_updated_in_place(self):
        text = '[agent]\nport = 8765\n'
        out = model_store.set_config_key(text, "models_dir", r"D:\Wakil\models")
        # escaped, so the file still parses (the launch crash of 21 Dec)
        import tomllib
        self.assertEqual(tomllib.loads(out)["agent"]["models_dir"], r"D:\Wakil\models")
        self.assertIn("port = 8765", out)
        again = model_store.set_config_key(out, "models_dir", r"E:\m")
        self.assertEqual(again.count("models_dir"), 1)

    def test_move_carries_blobs_and_manifests_and_removes_the_old_files(self):
        src = self._fake_models(self.tmp / "old")
        dst = self.tmp / "new"
        report = model_store.move_models(src, dst)
        self.assertTrue(report["ok"], report)
        self.assertTrue((dst / "blobs" / "sha256-abc").is_file())
        self.assertFalse((src / "blobs" / "sha256-abc").exists())
        self.assertEqual(model_store.installed_from_disk(cfg_with(models_dir=str(dst))),
                         ["qwen2.5:7b"])

    def test_a_second_move_skips_files_already_copied(self):
        src = self._fake_models(self.tmp / "old")
        dst = self._fake_models(self.tmp / "new")
        report = model_store.move_models(src, dst)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["files"], 0)
        self.assertEqual(report["skipped"], 2)

    def test_relocate_persists_the_new_folder(self):
        cfg = cfg_with(config_path=str(self.tmp / "config.toml"))
        (self.tmp / "config.toml").write_text("[agent]\nport = 1\n", encoding="utf-8")
        src = self._fake_models(self.tmp / "engine" / "models")
        with mock.patch.object(Config, "package_root", return_value=self.tmp):
            report = model_store.relocate(cfg, str(self.tmp / "d" / "models"))
        self.assertTrue(report["ok"], report)
        self.assertTrue((self.tmp / "d" / "models" / "blobs" / "sha256-abc").is_file())
        saved = (self.tmp / "config.toml").read_text(encoding="utf-8")
        self.assertIn("models_dir", saved)
        self.assertEqual(cfg.models_dir, str(self.tmp / "d" / "models"))

    def test_engine_reports_the_configured_folder(self):
        cfg = cfg_with(models_dir=str(self.tmp / "m"))
        engine = Engine(self.tmp, models=Path(cfg.models_dir))
        self.assertEqual(engine.status()["models_dir"], str(self.tmp / "m"))


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.setup = load_setup_entry()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True))

    def test_the_two_drives_get_different_folders(self):
        c = self.setup.install_dir_for("C")
        d = self.setup.install_dir_for("D")
        self.assertEqual(d, Path("D:\\Wakil"))
        self.assertIn("Programs", str(c))
        self.assertNotEqual(c, d)

    def test_the_drive_can_come_from_the_command_line(self):
        self.assertEqual(self.setup.requested_drive(["--drive", "d"]), "D")
        self.assertEqual(self.setup.requested_drive(["--drive=D:"]), "D")
        with mock.patch.dict("os.environ", {"WAKIL_DRIVE": "D"}):
            self.assertEqual(self.setup.requested_drive([]), "D")

    def test_no_choice_writes_nothing_and_exits_cleanly(self):
        payload = self.tmp / "payload"
        payload.mkdir()
        (payload / "Wakil.exe").write_bytes(b"MZ")
        with mock.patch.object(self.setup, "payload_dir", return_value=payload), \
             mock.patch.object(self.setup, "fixed_drives", return_value=["C"]), \
             mock.patch.object(self.setup, "ask_drive", return_value=""), \
             mock.patch.object(self.setup, "install_dir_for",
                               side_effect=AssertionError("wrote before asking")):
            code = self.setup.main([])
        self.assertEqual(code, self.setup.EXIT_NO_CHOICE)

    def test_the_page_offers_the_drives_it_was_given(self):
        page = self.setup.chooser_page(["C", "D"])
        self.assertIn('data-drive="C"', page)
        self.assertIn('data-drive="D"', page)
        self.assertNotIn("<!--DRIVES-->", page)

    def test_engine_zip_is_unpacked_into_the_app_folder(self):
        payload = self.tmp / "payload"
        payload.mkdir()
        pack = payload / self.setup.ENGINE_ZIP
        with zipfile.ZipFile(pack, "w") as bundle:
            bundle.writestr("ollama.exe", b"MZengine")
            bundle.writestr("lib/ollama/libllama.dll", b"dll")
        dst = self.tmp / "app"
        dst.mkdir()
        # البصمة المثبّتة بتتحط هنا على البصمة الحقيقية للملف المصنوع، عشان
        # التست يعدّي على المسار الحقيقي (فك الضغط) مش يتخطّاه.
        digest = hashlib.sha256(pack.read_bytes()).hexdigest()
        pin = {self.setup.ENGINE_ZIP: digest}
        with mock.patch.object(self.setup, "ENGINE_PACK_SHA256", pin):
            result = self.setup.install_engine(payload, dst)
        self.assertTrue(result["ok"], result)
        self.assertTrue((dst / "engine" / "ollama.exe").is_file())
        self.assertTrue((dst / "engine" / "lib" / "ollama" / "libllama.dll").is_file())
        self.assertTrue((dst / "engine" / "models").is_dir())

    def test_a_pack_with_the_right_name_and_wrong_bytes_is_refused(self):
        """نفس اسم الحزمة، محتوى تاني: يترفض ومش يتفك — بالبصمة المثبّتة الحقيقية."""
        payload = self.tmp / "payload"
        payload.mkdir()
        with zipfile.ZipFile(payload / self.setup.ENGINE_PACK, "w") as bundle:
            bundle.writestr("ollama.exe", b"MZnot-ours")
        dst = self.tmp / "app"
        dst.mkdir()
        result = self.setup.install_engine(payload, dst)
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["reason"], "wrong_pack")
        self.assertIn(self.setup.ENGINE_PACK, result["message"])
        self.assertFalse((dst / "engine" / "ollama.exe").exists())

    def test_copy_payload_does_not_copy_the_engine_archive(self):
        payload = self.tmp / "payload"
        payload.mkdir()
        (payload / "Wakil.exe").write_bytes(b"MZ")
        (payload / self.setup.ENGINE_ZIP).write_bytes(b"zip")
        dst = self.tmp / "app"
        self.setup.copy_payload(payload, dst)
        self.assertTrue((dst / "Wakil.exe").is_file())
        self.assertFalse((dst / self.setup.ENGINE_ZIP).exists())

    def test_an_existing_model_folder_is_found_and_used(self):
        models = self.tmp / ".ollama" / "models"
        (models / "blobs").mkdir(parents=True)
        (models / "blobs" / "sha256-x").write_bytes(b"w")
        man = models / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5"
        man.mkdir(parents=True)
        (man / "7b").write_text("{}", encoding="utf-8")
        with mock.patch.object(self.setup, "model_dirs_to_check",
                               return_value=[self.tmp / "nothing", models]):
            found = self.setup.find_models()
        self.assertTrue(found["found"])
        self.assertEqual(found["path"], str(models))
        self.assertIn("qwen2.5:7b", found["models"])

    def test_models_dir_is_written_into_the_config(self):
        text = "[agent]\nport = 8765\n\n[providers]\nname = \"ollama\"\n"
        out = self.setup.set_models_dir_text(text, r"D:\Wakil\engine\models")
        import tomllib
        self.assertEqual(tomllib.loads(out)["agent"]["models_dir"],
                         r"D:\Wakil\engine\models")
        self.assertIn("port = 8765", out)
        self.assertLess(out.index("models_dir"), out.index("[providers]"))

    def test_config_loads_the_update_settings_and_models_dir(self):
        path = self.tmp / "config.toml"
        path.write_text(
            "[agent]\nmodels_dir = \"D:/Wakil/engine/models\"\n"
            "[update]\nrepo = \"amr/wakil\"\nasset = \"Wakil.exe\"\n",
            encoding="utf-8")
        cfg = Config.load(path)
        self.assertEqual(cfg.update_repo, "amr/wakil")
        self.assertTrue(cfg.update_enabled)
        self.assertEqual(cfg.models_dir, "D:/Wakil/engine/models")


class RouteWiringTests(unittest.TestCase):
    def test_update_routes_are_owner_only_and_wired(self):
        from agent import server
        self.assertIn("/api/update", server._OWNER_GET)
        self.assertIn("/api/update", server._OWNER_POST)
        source = (ROOT / "agent" / "server.py").read_text(encoding="utf-8")
        self.assertIn("prepare_apply", source)
        self.assertIn("/api/settings/models-dir", source)


if __name__ == "__main__":
    unittest.main()
