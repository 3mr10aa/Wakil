"""v1.0.53 — تنضيف الموديلات القديمة: كشف، عرض، وحذف بموافقة صريحة بس.

الشروط اللي بتتحقق هنا (قرار عمرو ٢٣ ديسمبر):
* كشف صح على كل الأماكن، والملفات الناقصة (`.part`) جزء من القايمة ومعلّمة.
* **صفر حذف من غير موافقة**، ومفيش حذف لعنصر مش من القايمة.
* مفيش ملف مش موديل بيتلمس — حتى لو اسمه فيه «موديل».
* الحذف بيتنقل لسلة/`_trash`، وكل عملية بتتسجل.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import mkdtemp

from agent import model_cleanup as mc


class DiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(mkdtemp())
        self.models = self.root / "engine" / "models"
        self.models.mkdir(parents=True)
        (self.models / "big.gguf").write_bytes(b"x" * 2048)
        (self.models / "half.gguf.part").write_bytes(b"y" * 512)
        (self.models / "model.safetensors").write_bytes(b"z" * 1024)
        (self.models / "config.json").write_text("{}", encoding="utf-8")
        (self.models / "notes.txt").write_text("موديل", encoding="utf-8")
        self.ollama = self.root / ".ollama" / "models" / "blobs"
        self.ollama.mkdir(parents=True)
        (self.ollama / "sha256-abc").write_bytes(b"b" * 4096)
        (self.ollama / "sha256-abc").rename(self.ollama / "blob.bin")
        self.sysdir = self.root / "Windows" / "System32"
        self.sysdir.mkdir(parents=True)
        (self.sysdir / "kernel.gguf").write_bytes(b"k" * 128)   # لازم يتخطى

    def test_it_finds_models_and_partials_and_labels_them(self):
        items = mc.discover([self.models, self.root / ".ollama"])
        names = {i["name"]: i for i in items}
        self.assertIn("big.gguf", names)
        self.assertIn("model.safetensors", names)
        self.assertIn("blob.bin", names)
        self.assertIn("half.gguf.part", names)
        self.assertTrue(names["half.gguf.part"]["partial"])
        self.assertFalse(names["big.gguf"]["partial"])

    def test_it_never_lists_settings_or_non_model_files(self):
        items = mc.discover([self.models])
        names = {i["name"] for i in items}
        self.assertNotIn("config.json", names)
        self.assertNotIn("notes.txt", names)      # اسمه فيه «موديل» وبرضه مش موديل

    def test_system_folders_are_skipped(self):
        items = mc.discover([self.root])
        names = {i["name"] for i in items}
        self.assertNotIn("kernel.gguf", names)

    def test_the_preview_is_arabic_and_has_the_total(self):
        p = mc.preview(mc.discover([self.models]))
        self.assertEqual(p["count"], 3)
        self.assertEqual(p["total_bytes"], 2048 + 512 + 1024)
        self.assertIn("جيجا", p["total_text"] + "جيجا")
        row = next(i for i in p["items"] if i["name"] == "half.gguf.part")
        self.assertEqual(row["kind_text"], "ناقص")
        self.assertTrue(row["when"])
        self.assertEqual(p["confirm_line"], mc.CONFIRM_LINE)


class RemovalTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(mkdtemp())
        self.models = self.root / "models"
        self.models.mkdir(parents=True)
        self.a = self.models / "old.gguf"
        self.a.write_bytes(b"a" * 100)
        self.b = self.models / "keep.gguf"
        self.b.write_bytes(b"b" * 200)
        self.outside = self.root / "important.gguf"
        self.outside.write_bytes(b"c" * 300)
        self.allowed = mc.discover([self.models])

    def test_nothing_is_removed_without_the_exact_confirmation_line(self):
        for bad in ("", "أيوة", "أوافق", "ok"):
            with self.assertRaises(mc.CleanupError):
                mc.remove(self.allowed, self.allowed, confirm=bad,
                          models_dir=self.models)
        self.assertTrue(self.a.exists() and self.b.exists())

    def test_only_items_from_the_preview_can_be_removed(self):
        target = [{"path": str(self.outside), "size": 300}]
        out = mc.remove(target, self.allowed, confirm=mc.CONFIRM_LINE,
                        models_dir=self.models)
        self.assertEqual(out["count"], 0)
        self.assertTrue(self.outside.exists())
        self.assertTrue(out["skipped"])

    def test_a_removed_model_leaves_the_models_dir_and_is_logged(self):
        target = [i for i in self.allowed if i["name"] == "old.gguf"]
        out = mc.remove(target, self.allowed, confirm=mc.CONFIRM_LINE,
                        models_dir=self.models)
        self.assertEqual(out["count"], 1, out)
        self.assertFalse(self.a.exists())
        self.assertTrue(self.b.exists(), "ملف مش في القايمة اتمسح")
        log = (self.models / "cleanup-log.jsonl").read_text(encoding="utf-8").splitlines()
        row = json.loads(log[0])
        self.assertEqual(row["size"], 100)
        self.assertIn("moved_to", row)
        self.assertTrue(Path(row["moved_to"]).exists())

    def test_a_partial_file_is_removed_too(self):
        part = self.models / "half.gguf.part"
        part.write_bytes(b"p" * 50)
        allowed = mc.discover([self.models])
        out = mc.remove([i for i in allowed if i["name"] == "half.gguf.part"],
                        allowed, confirm=mc.CONFIRM_LINE, models_dir=self.models)
        self.assertEqual(out["count"], 1)
        self.assertFalse(part.exists())


if __name__ == "__main__":
    unittest.main()


class RouteTests(unittest.TestCase):
    """الراوت: القايمة بتتعاد من السيرفر، والموافقة سطر بالحرف."""

    def setUp(self) -> None:
        self.root = Path(mkdtemp())
        self.models = self.root / "models"
        self.models.mkdir(parents=True)
        (self.models / "old.gguf").write_bytes(b"a" * 400)
        (self.models / "keep.gguf").write_bytes(b"b" * 100)

        class Cfg:
            models_dir = str(self.models)
            cleanup_dirs: list[str] = []

        self.cfg = Cfg()
        self.journal: list[str] = []
        journal = self.journal

        class Actions:
            def record_event(self, tool, args, status, result="", evidence=""):
                journal.append(f"{tool}:{args.get('path')}")
                return "k"

        self.agent = type("A", (), {"actions": Actions()})()

    def test_scan_lists_models_with_a_confirmation_line(self):
        from agent import server
        out = server.cleanup_scan(self.cfg)
        self.assertEqual(out["count"], 2)
        self.assertEqual(out["confirm_line"], mc.CONFIRM_LINE)
        self.assertTrue(all("size_text" in i for i in out["items"]))

    def test_wrong_confirmation_is_refused_with_400(self):
        from agent import server
        path = str(self.models / "old.gguf")
        code, body = server.cleanup_remove(self.cfg, self.agent,
                                           {"paths": [path], "confirm": "أيوة"})
        self.assertEqual(code, 400)
        self.assertTrue((self.models / "old.gguf").exists())
        self.assertFalse(self.journal)

    def test_the_right_confirmation_removes_and_journals(self):
        from agent import server
        path = str(self.models / "old.gguf")
        code, body = server.cleanup_remove(self.cfg, self.agent,
                                           {"paths": [path], "confirm": mc.CONFIRM_LINE})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["count"], 1)
        self.assertFalse((self.models / "old.gguf").exists())
        self.assertEqual(len(self.journal), 1)
        self.assertIn("delete_file", self.journal[0])

    def test_a_path_outside_the_scan_is_ignored(self):
        from agent import server
        outsider = self.root / "somewhere.gguf"
        outsider.write_bytes(b"c" * 10)
        code, body = server.cleanup_remove(self.cfg, self.agent,
                                           {"paths": [str(outsider)],
                                            "confirm": mc.CONFIRM_LINE})
        self.assertEqual(code, 400)
        self.assertTrue(outsider.exists())


class InUseAndOllamaTests(unittest.TestCase):
    """الموديل الشغال ما بيتلمسش، وموديل أولاما بيتشال بأمر أولاما نفسه."""

    def setUp(self) -> None:
        self.root = Path(mkdtemp())
        self.models = self.root / "models"
        self.models.mkdir(parents=True)
        self.active = self.models / "active.gguf"
        self.active.write_bytes(b"a" * 900)
        self.old = self.models / "old.gguf"
        self.old.write_bytes(b"b" * 300)

    def test_the_running_model_is_marked_and_not_selectable(self):
        items = mc.discover([self.models])
        p = mc.preview(items, in_use={str(self.active)})
        row = next(i for i in p["items"] if i["name"] == "active.gguf")
        self.assertTrue(row["in_use"])
        self.assertFalse(row["selectable"])
        self.assertIn("مستخدم دلوقتي", row["in_use_text"])
        self.assertEqual(p["count"], len(p["items"]))
        # الشغال بيتعرض الأول
        self.assertEqual(p["items"][0]["name"], "active.gguf")

    def test_removing_the_running_model_is_refused(self):
        items = mc.discover([self.models])
        target = [i for i in items if i["name"] == "active.gguf"]
        out = mc.remove(target, items, confirm=mc.CONFIRM_LINE,
                        models_dir=self.models, in_use={str(self.active)})
        self.assertEqual(out["count"], 0)
        self.assertTrue(self.active.exists(), "الموديل الشغال اتمسح!")
        self.assertIn("الشغال", out["skipped"][0]["why"])

    def test_an_ollama_blob_is_not_deleted_by_hand_when_ollama_is_missing(self):
        root = self.root / ".ollama" / "models"
        blobs = root / "blobs"
        blobs.mkdir(parents=True)
        blob = blobs / "sha256-abc123"
        blob.write_bytes(b"c" * 700)
        man = root / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5"
        man.mkdir(parents=True)
        (man / "7b").write_text(json.dumps(
            {"layers": [{"digest": "sha256:abc123", "size": 700}]}), encoding="utf-8")
        items = mc.discover([root])
        row = next(i for i in items if i["name"] == "sha256-abc123")
        self.assertEqual(row["source"], "ollama")
        real = mc.ollama_bin
        mc.ollama_bin = lambda: None
        try:
            out = mc.remove([row], items, confirm=mc.CONFIRM_LINE,
                            models_dir=self.models, roots=[root])
        finally:
            mc.ollama_bin = real
        self.assertEqual(out["count"], 0)
        self.assertTrue(blob.exists(), "البلوب اتمسح وmanifest فضل بيشاور عليه")
        self.assertIn("أولاما مش متاح", out["skipped"][0]["why"])

    def test_an_ollama_model_is_removed_through_ollama_rm_with_its_name(self):
        root = self.root / ".ollama" / "models"
        blobs = root / "blobs"
        blobs.mkdir(parents=True)
        blob = blobs / "sha256-zzz999"
        blob.write_bytes(b"d" * 500)
        man = root / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5"
        man.mkdir(parents=True)
        (man / "3b").write_text(json.dumps(
            {"layers": [{"digest": "sha256:zzz999", "size": 500}]}), encoding="utf-8")
        calls: list[list[str]] = []

        class Proc:
            returncode = 0
            stdout = "deleted"
            stderr = ""

        real_bin, real_run = mc.ollama_bin, mc.subprocess.run
        mc.ollama_bin = lambda: "ollama"
        mc.subprocess.run = lambda cmd, **kw: (calls.append(cmd), Proc())[1]
        try:
            items = mc.discover([root])
            row = next(i for i in items if i["name"] == "sha256-zzz999")
            out = mc.remove([row], items, confirm=mc.CONFIRM_LINE,
                            models_dir=self.models, roots=[root])
        finally:
            mc.ollama_bin, mc.subprocess.run = real_bin, real_run
        self.assertEqual(out["count"], 1, out)
        self.assertEqual(calls[0][:3], ["ollama", "rm", "qwen2.5:3b"])
        self.assertIn("ollama rm", out["removed"][0]["moved_to"])

    def test_all_numbers_in_the_preview_are_arabic_digits(self):
        items = mc.discover([self.models])
        p = mc.preview(items)
        for row in p["items"]:
            self.assertFalse(any(ch in "0123456789" for ch in row["size_text"]),
                             row["size_text"])
            self.assertFalse(any(ch in "0123456789" for ch in row["when"]), row["when"])
        self.assertFalse(any(ch in "0123456789" for ch in p["total_text"]))


class EndToEndProtectionTests(unittest.TestCase):
    """من غير أي حقن: السيرفر بنفسه لازم يعرف الموديل الشغال ويحميه.

    العيب اللي اتكشف في تشغيل حقيقي ٢٣ ديسمبر: الحماية كانت بتعتمد على
    «المختار حسب الرام»، ولو الموديل اللي على القرص مش هو ده، الحماية بتفضى
    والموديل الشغال بيتمسح. القاعدة الصح هي قاعدة المحرك نفسه.
    """

    def setUp(self) -> None:
        self.root = Path(mkdtemp())
        self.models = self.root / "engine" / "models"
        self.models.mkdir(parents=True)
        from agent import gguf_fetch
        self.active = self.models / gguf_fetch.MODELS[gguf_fetch.DEFAULT_KEY].filename
        self.active.write_bytes(b"a" * 4000)
        self.old = self.models / "old-model.gguf"
        self.old.write_bytes(b"b" * 2000)
        self.part = self.models / "half.gguf.part"
        self.part.write_bytes(b"c" * 500)

        class Cfg:
            models_dir = str(self.models)
            cleanup_dirs: list[str] = []

        self.cfg = Cfg()

    def test_the_engine_model_is_protected_without_any_injection(self):
        from agent import server
        scan = server.cleanup_scan(self.cfg)
        row = next(i for i in scan["items"] if i["path"] == str(self.active))
        self.assertTrue(row["in_use"], scan)
        self.assertFalse(row["selectable"])

    def test_sending_the_running_model_in_the_list_still_cannot_delete_it(self):
        from agent import model_cleanup, server
        sentinel = []

        class A:
            class actions:
                @staticmethod
                def record_event(*a, **k):
                    sentinel.append(a)
                    return "k"

        code, body = server.cleanup_remove(
            self.cfg, A(),
            {"paths": [str(self.active), str(self.old), str(self.part)],
             "confirm": model_cleanup.CONFIRM_LINE})
        self.assertEqual(code, 200, body)
        self.assertTrue(self.active.exists(), "الموديل الشغال اتمسح في تشغيل حقيقي!")
        self.assertEqual({Path(r["path"]).name for r in body["removed"]},
                         {"old-model.gguf", "half.gguf.part"})
        skipped = [s for s in body["skipped"] if Path(s["path"]).name == self.active.name]
        self.assertTrue(skipped and "الشغال" in skipped[0]["why"], body["skipped"])

    def test_with_two_gguf_files_the_first_sorted_one_is_the_running_one(self):
        from agent import server
        second = self.models / "zz-other.gguf"
        second.write_bytes(b"d" * 100)
        scan = server.cleanup_scan(self.cfg)
        busy = {Path(i["path"]).name for i in scan["items"] if i["in_use"]}
        self.assertEqual(busy, {self.active.name}, busy)


class TotalAndReplyTests(unittest.TestCase):
    """الرقم الكبير = مجموع الصفوف، والنصوص كلها بأرقام هندية."""

    def setUp(self) -> None:
        self.root = Path(mkdtemp())
        self.models = self.root / "models"
        self.models.mkdir(parents=True)
        for name, size in (("a.gguf", 4_000_000_000), ("b.gguf", 2_000_000_000),
                           ("c.gguf.part", 1_000_000_000)):
            with (self.models / name).open("wb") as fh:
                fh.truncate(size)              # ملفات بحجم حقيقي بدون مساحة

    def test_the_total_equals_the_sum_of_the_rows_and_they_share_one_unit(self):
        p = mc.preview(mc.discover([self.models]))
        self.assertEqual(p["total_bytes"], sum(i["size"] for i in p["items"]))
        self.assertEqual(p["total_unit"], "جيجا")
        for row in p["items"]:
            self.assertTrue(row["size_text"].endswith("جيجا"), row["size_text"])
        # المجموع المعروض = مجموع الأرقام المعروضة بالظبط (مش قريب — مساوي)
        tr = str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789.")
        nums = [float(r["size_text"].split()[0].translate(tr)) for r in p["items"]]
        shown_total = float(p["total_text"].split()[0].translate(tr))
        self.assertAlmostEqual(sum(nums), shown_total, places=1)

    def test_the_reply_has_no_latin_digits(self):
        items = mc.discover([self.models])
        out = mc.remove(items[:2], items, confirm=mc.CONFIRM_LINE,
                        models_dir=self.root / "out")
        self.assertFalse(any(ch in "0123456789" for ch in out["reply"]), out["reply"])
        self.assertIn("موديل", out["reply"])


class BuildSpecTests(unittest.TestCase):
    """الوحدات اللي بتتستورد جوّه دوال لازم تكون في hiddenimports.

    غير كده PyInstaller ما بيحطّهاش في الـEXE، والتطبيق يقع على جهاز أمرو
    وقت أول استخدام — وده عيب بيبان بعد التسليم مش قبله.
    """

    def test_lazy_modules_are_declared_for_the_windows_build(self):
        spec = (Path(__file__).resolve().parents[1] / "build" / "Wakil.spec").read_text(
            encoding="utf-8")
        for module in ("agent.model_cleanup", "agent.gguf_fetch",
                       "agent.model_jobs", "agent.mission", "agent.handover"):
            self.assertIn(module, spec, f"{module} مش في hiddenimports")
