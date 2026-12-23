"""عيوب «الفشل في الاتجاه الغلط» — ٢٣ ديسمبر.

كل اختبار هنا بيفشل على الكود القديم ويعدّي بعد الإصلاح:
١. حماية الموديل الشغال كانت ترجّع مجموعة فاضية لما تفشل، فيبقى الموديل
   المستخدم قابل للحذف. دلوقتي «مش معروف» بتوقف الحذف.
٢. سجل MCP التالف كان يطلع «لا خوادم MCP مسجلة» — كدبة.
٣. ثريد قراءة MCP لو وقع، النداء كان يبان ناجح بمخرَج فاضي.
٤. ALTER TABLE في mission كان يبلع كل خطأ، مش بس «العمود موجود».
٥. مسار إحصائيات المزوّدين كان يرجع None في سكوت.
"""
import io
import json
import sqlite3
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from agent import complete as C
from agent import mission, model_cleanup, providers, server


def _cfg(tmp: Path):
    return types.SimpleNamespace(data_dir=str(tmp), cleanup_dirs=[], gguf_model="")


class ActiveModelFailClosedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.models = self.tmp / "models"
        self.models.mkdir()
        for name in ("a-small.gguf", "b-in-use.gguf"):
            (self.models / name).write_bytes(b"GGUF" + b"\0" * 64)
        self._orig = server.__dict__.get("_mdir_override")
        from agent import model_store
        self._ms = model_store
        self._real = model_store.models_dir
        model_store.models_dir = lambda cfg: self.models

    def tearDown(self):
        self._ms.models_dir = self._real

    def test_unreadable_engine_means_unknown_not_empty(self):
        class Broken:
            def status(self):
                raise RuntimeError("IPC مات")
        used = server.active_model_paths(_cfg(self.tmp), types.SimpleNamespace(engine=Broken()))
        self.assertIsNone(used, "لازم ترجّع None (مش معروف) بدل مجموعة فاضية")

    def test_a_healthy_engine_still_reports_its_model(self):
        target = str(self.models / "b-in-use.gguf")
        class Ok:
            def status(self):
                return {"model": "b-in-use.gguf"}
        used = server.active_model_paths(_cfg(self.tmp), types.SimpleNamespace(engine=Ok()))
        self.assertIn(target, used)

    def test_unknown_blocks_every_row_and_says_why(self):
        items = model_cleanup.discover([self.models])
        out = model_cleanup.preview(items, in_use=set(), in_use_known=False)
        self.assertFalse(out["in_use_known"])
        self.assertTrue(out["blocked_note"].strip())
        self.assertTrue(out["items"])
        self.assertTrue(all(not r["selectable"] for r in out["items"]))
        self.assertTrue(all("مقفول" in r["in_use_text"] for r in out["items"]))

    def test_removal_refuses_when_in_use_is_unknown(self):
        items = model_cleanup.discover([self.models])
        with self.assertRaises(model_cleanup.CleanupError) as ctx:
            model_cleanup.remove(items, items, confirm=model_cleanup.CONFIRM_LINE,
                                 models_dir=self.models, in_use=set(),
                                 in_use_known=False)
        self.assertIn("مش قادر أتأكد", str(ctx.exception))

    def test_a_known_empty_set_still_allows_removal(self):
        """العكس مهم: لو المحرك أكّد إن مفيش موديل شغال، الحذف يشتغل عادي."""
        items = model_cleanup.discover([self.models])
        out = model_cleanup.preview(items, in_use=set(), in_use_known=True)
        self.assertTrue(out["in_use_known"])
        self.assertFalse(out["blocked_note"])
        self.assertTrue(all(r["selectable"] for r in out["items"]))


class McpRegistryHonestyTests(unittest.TestCase):
    def test_a_corrupt_registry_does_not_claim_there_are_no_servers(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "mcp.json"
        path.write_text("{ده مش JSON", encoding="utf-8")
        reg = C.McpRegistry(path)
        text = reg.list()
        self.assertNotIn("لا خوادم MCP مسجلة", text)
        self.assertIn("مش مقروء", text)
        self.assertIn(str(path), text)
        self.assertTrue(reg.load_error)

    def test_a_missing_file_still_reads_as_empty(self):
        tmp = Path(tempfile.mkdtemp())
        reg = C.McpRegistry(tmp / "nothing.json")
        self.assertEqual(reg.load_error, "")
        self.assertIn("لا خوادم MCP", reg.list())

    def test_a_broken_read_is_not_reported_as_success(self):
        class BadStream(io.BytesIO):
            def read(self, *a, **k):
                raise OSError("الأنبوب اتقطع")
        tmp = Path(tempfile.mkdtemp())
        reg = C.McpRegistry(tmp / "mcp.json")
        reg.register("srv", "python -m srv")
        proc = mock.Mock()
        proc.stdout = BadStream(b"")
        proc.stderr = io.BytesIO(b"")
        proc.wait.return_value = 0
        with mock.patch.object(C.subprocess, "Popen", return_value=proc):
            with self.assertRaises(C.CompleteError) as ctx:
                reg.call("srv", "tools/list", "{}", timeout=5)
        msg = str(ctx.exception)
        self.assertIn("اتقطعت", msg)
        self.assertTrue(getattr(ctx.exception, "uncertain", False))


class MissionSchemaHonestyTests(unittest.TestCase):
    def test_a_real_sqlite_error_is_not_swallowed(self):
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "m.sqlite3"
        mission.MissionStore(path)
        class Wrapped:
            """اتصال حقيقي، بس ALTER بترمي خطأ قاعدة مقفولة."""

            def __init__(self, conn):
                self._conn = conn

            def __getattr__(self, name):
                return getattr(self._conn, name)

            def execute(self, sql, *a, **k):
                if "ALTER TABLE mission_steps" in str(sql):
                    raise sqlite3.OperationalError("database is locked")
                return self._conn.execute(sql, *a, **k)

        real_connect = sqlite3.connect
        with mock.patch.object(mission.sqlite3, "connect",
                               lambda *a, **k: Wrapped(real_connect(*a, **k))):
            with self.assertRaises(sqlite3.OperationalError):
                mission.MissionStore(path)

    def test_duplicate_column_is_still_tolerated(self):
        """الحالة المتوقعة تفضل مسموحة: العمود موجود بالفعل."""
        tmp = Path(tempfile.mkdtemp())
        path = tmp / "m.sqlite3"
        mission.MissionStore(path)
        mission.MissionStore(path)  # فتح تاني = ALTER بيترمي «duplicate column»
        self.assertTrue(path.exists())


class ProviderStatsHonestyTests(unittest.TestCase):
    def test_a_broken_stats_file_records_the_reason(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "provider-stats.json").write_text("{مش JSON", encoding="utf-8")
        cfg = types.SimpleNamespace(data_dir=str(tmp), providers=[],
                                    provider_order=[], model="")
        router = providers.Router(cfg, policy=types.SimpleNamespace())
        self.assertTrue(router._stats_error)
        snap = providers._router_stats_snapshot(router)
        self.assertIn("_stats_error", snap)


if __name__ == "__main__":
    unittest.main()
