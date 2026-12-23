"""0.0.1 — المحرك: إعادة تشغيل مرة واحدة، وسجل في مجلد البرنامج.

المرحلة ٥ في الخطة: لو المحرك مات، التطبيق يعيد تشغيله مرة واحدة ويسجل السبب،
ولو مات تاني يقول إنه وقف بدل ما يلف في حلقة. ومخرجاته بتتكتب في ملفه هو،
مش نافذة سودة ومش /dev/null.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.engine import Engine


class FakeProc:
    def __init__(self, codes):
        self.codes = list(codes)
        self.returncode = None

    def poll(self):
        if self.codes:
            self.returncode = self.codes.pop(0)
            return self.returncode
        self.returncode = None
        return None


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.engine = Engine(self.root)

    def test_log_file_lives_under_the_app_folder(self):
        path = self.engine.log_path()
        self.assertTrue(str(path).startswith(str(self.root)))
        self.assertIn("logs", path.parts)
        self.assertTrue(path.name.startswith("engine-"))
        self.assertTrue(path.name.endswith(".log"))

    def test_a_dead_engine_is_restarted_once(self):
        self.engine.process = FakeProc([7])          # مات بكود ٧
        with mock.patch.object(Engine, "start",
                               return_value={"started": True, "reason": "started"}):
            out = self.engine._monitor_tick()
        self.assertEqual(out["reason"], "restarted")
        self.assertEqual(self.engine.restarts, 1)
        log = self.engine.log_path().read_text(encoding="utf-8")
        self.assertIn("exited with code 7", log)
        self.assertIn("restarting engine once", log)

    def test_a_second_death_stops_the_loop_and_says_so(self):
        self.engine.process = FakeProc([1])
        with mock.patch.object(Engine, "start",
                               return_value={"started": True, "reason": "started"}):
            self.engine._monitor_tick()
        self.engine.process = FakeProc([1])
        with mock.patch.object(Engine, "start") as start:
            out = self.engine._monitor_tick()
        self.assertTrue(out["stop"])
        self.assertEqual(out["reason"], "gave_up")
        self.assertTrue(self.engine.gave_up)
        start.assert_not_called()
        self.assertIn("died twice", self.engine.log_path().read_text(encoding="utf-8"))

    def test_a_live_engine_is_left_alone(self):
        self.engine.process = FakeProc([])
        out = self.engine._monitor_tick()
        self.assertEqual(out["reason"], "alive")
        self.assertEqual(self.engine.restarts, 0)

    def test_status_carries_restart_state_and_log_path(self):
        status = self.engine.status()
        self.assertEqual(status["restarts"], 0)
        self.assertFalse(status["gave_up"])
        self.assertTrue(status["log"].endswith(".log"))


if __name__ == "__main__":
    unittest.main()
