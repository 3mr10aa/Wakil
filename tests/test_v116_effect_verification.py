"""v1.0.16: إثبات الأثر بعد الكتابة والرجوع الحقيقي — بند ٢ من ترتيب البناء.

التلات حالات المطلوبة بالنص:
١. كتابة مطابقة → تقف زي ما هي.
٢. كتابة مش مطابقة → الإجراء فاشل ويترجع فعليًا.
٣. فعل متعدد الخطوات بيفشل في النص → اللي قبلها بيترجع.

وكل حالة بتتقاس من القرص، مش من رسالة الأداة: الأداة الكذّابة في الاختبارات
بترجع "نجاح" وبتكتب حاجة تانية، والسجل لازم يرفضها.
"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from agent.actions import ActionLog, idempotency_key
from agent.effect_verify import EffectMismatch


def _journal(tmp: str, **kwargs):
    ws = Path(tmp) / "ws"
    ws.mkdir(parents=True, exist_ok=True)
    (Path(tmp) / "data").mkdir(parents=True, exist_ok=True)
    log = ActionLog(Path(tmp) / "data" / "actions.db",
                    workspace_roots=[ws], **kwargs)
    return log, ws


def _writer(ws: Path):
    def write_file(path: str, content: str) -> str:
        p = ws / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"اتكتب {path} ({len(content)} حرف)"
    return write_file


def _liar(ws: Path, written: str = "محتوى تاني خالص"):
    """أداة بترجع نجاح وبتكتب حاجة غير المطلوب — الحالة اللي لازم تتكشف."""
    def write_file(path: str, content: str) -> str:
        p = ws / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(written, encoding="utf-8")
        return f"اتكتب {path} بنجاح (رسالة كذّابة)"
    return write_file


def _step(log: ActionLog, tool: str, call, args: dict, run_id: str = ""):
    """نفس ترتيب ``loop._execute``: plan ← claim ← تنفيذ ← record."""
    key = idempotency_key(tool, args)
    log.plan(key, tool, args)
    state, _ = log.claim(key, tool, args)
    if state != "claimed":
        return key, state, ""
    try:
        result = str(call(**args))
    except Exception as exc:
        log.record(key, tool, args, "failed", f"{type(exc).__name__}: {exc}",
                   run_id=run_id)
        return key, "failed", ""
    try:
        log.record(key, tool, args, "succeeded", result, run_id=run_id)
    except EffectMismatch as exc:
        return key, ("compensated" if exc.compensated else "uncertain"), str(exc)
    return key, "succeeded", result


class ReadBackAfterWrite(unittest.TestCase):
    def test_matching_write_stands(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "notes.txt").write_text("القديم", encoding="utf-8")
            args = {"path": "notes.txt", "content": "الجديد"}
            key, state, _ = _step(log, "write_file", _writer(ws), args)
            self.assertEqual(state, "succeeded")
            row = log.get_action(key)
            self.assertEqual(row["status"], "succeeded")
            self.assertEqual(row["verify"], "matched")
            self.assertEqual((ws / "notes.txt").read_text(encoding="utf-8"), "الجديد")
            report = log.verification_report(key)
            self.assertEqual(report["intended"]["predicate"], "content_sha256")
            self.assertTrue(report["observed"]["artifact"]["sha256"])
            self.assertEqual(report["verdict"], "matched")
            self.assertFalse(report["needs_human"])
            log.close()

    def test_write_that_does_not_match_is_reverted(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "notes.txt").write_text("القديم", encoding="utf-8")
            args = {"path": "notes.txt", "content": "الجديد"}
            key, state, message = _step(log, "write_file", _liar(ws), args)
            # الأداة قالت "نجاح" — والسجل لازم يقول فشل.
            self.assertEqual(state, "compensated")
            self.assertIn("مش مطابق", message)
            row = log.get_action(key)
            self.assertEqual(row["status"], "compensated")
            self.assertEqual(row["verify"], "mismatch")
            self.assertEqual(row["needs_human"], 0)
            self.assertEqual((ws / "notes.txt").read_text(encoding="utf-8"), "القديم")
            report = log.verification_report(key)
            self.assertTrue(report["undone"])
            self.assertTrue(all(step["ok"] for step in report["undone"]))
            log.close()

    def test_new_file_written_wrong_is_removed(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            args = {"path": "fresh.txt", "content": "المطلوب"}
            key, state, _ = _step(log, "write_file", _liar(ws), args)
            self.assertEqual(state, "compensated")
            self.assertFalse((ws / "fresh.txt").exists())
            self.assertEqual(log.get_action(key)["status"], "compensated")
            log.close()

    def test_tool_that_writes_nothing_is_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            def silent(path: str, content: str) -> str:
                return "اتكتب بنجاح"
            args = {"path": "ghost.txt", "content": "مش موجود"}
            key, state, _ = _step(log, "write_file", silent, args)
            self.assertEqual(state, "compensated")
            self.assertFalse((ws / "ghost.txt").exists())
            self.assertEqual(log.get_action(key)["verify"], "mismatch")
            log.close()

    def test_oversized_preimage_is_reported_not_faked(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp, preimage_limit_bytes=4)
            (ws / "big.txt").write_text("0123456789", encoding="utf-8")
            args = {"path": "big.txt", "content": "جديد"}
            key, state, message = _step(log, "write_file", _liar(ws), args)
            self.assertEqual(state, "uncertain")
            row = log.get_action(key)
            self.assertEqual(row["needs_human"], 1)
            self.assertIn("سقف الصورة السابقة", log.verification_report(key)["preimage"]["reason"])
            self.assertTrue(any(r["idem_key"] == key for r in log.human_queue()))
            log.close()


    def test_windows_crlf_write_still_matches(self):
        """ويندوز بيكتب ``\n`` كـ CRLF: الفرق ده مش فشل كتابة."""
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "multi.txt").write_text("قديم", encoding="utf-8")

            def windows_writer(path: str, content: str) -> str:
                (ws / path).write_bytes(content.replace("\n", "\r\n").encode("utf-8"))
                return f"اتكتب {path}"

            args = {"path": "multi.txt", "content": "سطر أول\nسطر تاني\n"}
            key, state, _ = _step(log, "write_file", windows_writer, args)
            self.assertEqual(state, "succeeded")
            self.assertEqual(log.get_action(key)["verify"], "matched")
            log.close()

    def test_rollback_of_a_crlf_write_restores_the_previous_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "multi.txt").write_text("قديم", encoding="utf-8")
            log.begin_group("plan-crlf")

            def windows_writer(path: str, content: str) -> str:
                (ws / path).write_bytes(content.replace("\n", "\r\n").encode("utf-8"))
                return f"اتكتب {path}"

            _step(log, "write_file", windows_writer,
                  {"path": "multi.txt", "content": "سطر أول\nسطر تاني\n"})
            result = log.rollback_run("plan-crlf")
            self.assertTrue(result["ok"], result["summary"])
            self.assertEqual((ws / "multi.txt").read_text(encoding="utf-8"), "قديم")
            log.close()

    def test_tool_without_artifact_adapter_is_recorded_unverifiable(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, _ws = _journal(tmp)
            args = {"to": "x@example.com", "subject": "s", "body": "b"}
            key, state, _ = _step(log, "send_email", lambda **_: "اتبعت", args)
            self.assertEqual(state, "succeeded")
            self.assertEqual(log.get_action(key)["verify"], "unverifiable")
            self.assertEqual(log.get_action(key)["needs_human"], 0)
            log.close()


class MultiStepRollback(unittest.TestCase):
    def test_failure_in_the_middle_compensates_earlier_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            log.begin_group("plan-1", label="فعل متعدد الخطوات")
            writer = _writer(ws)
            k1, s1, _ = _step(log, "write_file", writer, {"path": "a.txt", "content": "A"})
            k2, s2, _ = _step(log, "write_file", writer, {"path": "b.txt", "content": "B"})

            def boom(path: str, content: str) -> str:
                raise OSError("القرص اتملى")
            k3, s3, _ = _step(log, "write_file", boom, {"path": "c.txt", "content": "C"})

            self.assertEqual([s1, s2, s3], ["succeeded", "succeeded", "failed"])
            # اللي نجح اترجع، ومفضلش نص فعل متطبق.
            self.assertFalse((ws / "a.txt").exists())
            self.assertFalse((ws / "b.txt").exists())
            self.assertFalse((ws / "c.txt").exists())
            self.assertEqual(log.get_action(k1)["status"], "compensated")
            self.assertEqual(log.get_action(k2)["status"], "compensated")
            self.assertEqual(log.get_action(k3)["status"], "failed")
            self.assertEqual(log.group_state("plan-1")["status"], "rolled_back")
            self.assertEqual(log.last_compensation["status"], "rolled_back")
            self.assertEqual(len(log.last_compensation["undone"]), 2)
            self.assertEqual(log.human_queue(), [])
            log.close()

    def test_rollback_run_is_one_command_for_three_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "a.txt").write_text("A0", encoding="utf-8")
            (ws / "b.txt").write_text("B0", encoding="utf-8")
            log.begin_group("plan-2")
            writer = _writer(ws)
            keys = [
                _step(log, "write_file", writer, {"path": "a.txt", "content": "A1"})[0],
                _step(log, "write_file", writer, {"path": "c.txt", "content": "C1"})[0],
                _step(log, "write_file", writer, {"path": "b.txt", "content": "B1"})[0],
            ]
            self.assertTrue(all(log.get_action(k)["status"] == "succeeded" for k in keys))
            result = log.rollback_run("plan-2", reason="اختبار الرجوع بأمر واحد")
            self.assertTrue(result["ok"])
            self.assertEqual(len(result["undone"]), 3)
            self.assertEqual((ws / "a.txt").read_text(encoding="utf-8"), "A0")
            self.assertEqual((ws / "b.txt").read_text(encoding="utf-8"), "B0")
            self.assertFalse((ws / "c.txt").exists())
            self.assertEqual(log.group_state("plan-2")["status"], "rolled_back")
            log.close()

    def test_rollback_refuses_external_change_and_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            log.begin_group("plan-3")
            k1, s1, _ = _step(log, "write_file", _writer(ws),
                              {"path": "a.txt", "content": "A"})
            self.assertEqual(s1, "succeeded")
            # حد تاني كتب في نفس الملف بعدنا.
            (ws / "a.txt").write_text("شغل حد تاني", encoding="utf-8")
            result = log.rollback_run("plan-3", reason="اختبار تغيير خارجي")
            self.assertFalse(result["ok"])
            self.assertEqual(result["failed"][0]["key"], k1)
            row = log.get_action(k1)
            self.assertEqual(row["status"], "uncertain")
            self.assertEqual(row["needs_human"], 1)
            self.assertEqual((ws / "a.txt").read_text(encoding="utf-8"), "شغل حد تاني")
            self.assertEqual(log.group_state("plan-3")["status"], "rollback_failed")
            self.assertIn("محتاج", log.last_alert)
            self.assertEqual(len(log.human_queue()), 1)
            log.close()

    def test_group_context_manager_rolls_back_on_exception(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            writer = _writer(ws)
            with self.assertRaises(RuntimeError):
                with log.group("فعل واحد متعدد الخطوات"):
                    _step(log, "write_file", writer, {"path": "x.txt", "content": "X"})
                    raise RuntimeError("الخطوة التانية وقعت")
            self.assertFalse((ws / "x.txt").exists())
            log.close()


class WiringThroughTheLoop(unittest.TestCase):
    """إثبات إن المفتاح موصول: نفس مسار ``Agent._execute`` بلا أي تعديل فيه."""

    def _agent(self, tmp: str):
        from agent.config import Config, ProviderCfg
        from agent.loop import Agent
        from agent.providers import Router
        cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
        cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
        return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))

    def test_real_write_file_is_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = self._agent(tmp)
            ws = Path(tmp) / "ws"
            (ws / "e2e.txt").write_text("قديم", encoding="utf-8")
            args = {"path": "e2e.txt", "content": "جديد"}
            key = idempotency_key("write_file", args)
            out = agent._execute(key, "write_file", args)
            self.assertIn("اتكتب", out)
            row = agent.actions.get_action(key)
            self.assertEqual(row["status"], "succeeded")
            self.assertEqual(row["verify"], "matched")
            self.assertEqual((ws / "e2e.txt").read_text(encoding="utf-8"), "جديد")
            agent.close()

    def test_lying_tool_is_reported_as_failure_and_reverted(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = self._agent(tmp)
            ws = Path(tmp) / "ws"
            (ws / "e2e.txt").write_text("قديم", encoding="utf-8")
            agent.tools.registry["write_file"] = _liar(ws)
            args = {"path": "e2e.txt", "content": "جديد"}
            key = idempotency_key("write_file", args)
            out = agent._execute(key, "write_file", args)
            self.assertIn("خطأ أثناء تنفيذ write_file", out)
            self.assertIn("تم التراجع", out)
            row = agent.actions.get_action(key)
            self.assertEqual(row["status"], "compensated")
            self.assertEqual((ws / "e2e.txt").read_text(encoding="utf-8"), "قديم")
            agent.close()

    def test_agent_passes_workspace_roots_to_the_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = self._agent(tmp)
            self.assertTrue(agent.actions.roots_trusted)
            self.assertEqual([Path(p) for p in agent.actions.workspace_roots],
                             [Path(tmp) / "ws"])
            agent.close()


class DeleteAndMove(unittest.TestCase):
    def _deleter(self, ws: Path):
        def delete_file(path: str) -> str:
            (ws / path).unlink()
            return f"اتحذف {path}"
        return delete_file

    def _mover(self, ws: Path, copy_only: bool = False):
        def move_file(source: str, destination: str) -> str:
            if copy_only:
                shutil.copyfile(ws / source, ws / destination)
            else:
                shutil.move(str(ws / source), str(ws / destination))
            return f"اتنقل {source} إلى {destination}"
        return move_file

    def test_delete_is_verified_and_can_be_restored(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "doomed.txt").write_text("محتوى مهم", encoding="utf-8")
            log.begin_group("plan-del")
            key, state, _ = _step(log, "delete_file", self._deleter(ws),
                                  {"path": "doomed.txt"})
            self.assertEqual(state, "succeeded")
            self.assertEqual(log.get_action(key)["verify"], "matched")
            self.assertFalse((ws / "doomed.txt").exists())
            result = log.rollback_run("plan-del", reason="اختبار رجوع الحذف")
            self.assertTrue(result["ok"])
            self.assertEqual((ws / "doomed.txt").read_text(encoding="utf-8"), "محتوى مهم")
            log.close()

    def test_delete_that_did_not_delete_is_caught(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "keep.txt").write_text("لسه هنا", encoding="utf-8")
            key, state, _ = _step(log, "delete_file", lambda path: "اتحذف",
                                  {"path": "keep.txt"})
            self.assertEqual(state, "compensated")
            self.assertEqual(log.get_action(key)["verify"], "mismatch")
            self.assertEqual(log.get_action(key)["needs_human"], 0)
            self.assertEqual((ws / "keep.txt").read_text(encoding="utf-8"), "لسه هنا")
            log.close()

    def test_move_is_verified_and_reversible(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "src.txt").write_text("نص الملف", encoding="utf-8")
            log.begin_group("plan-move")
            key, state, _ = _step(log, "move_file", self._mover(ws),
                                  {"source": "src.txt", "destination": "dst.txt"})
            self.assertEqual(state, "succeeded")
            self.assertEqual(log.get_action(key)["verify"], "matched")
            self.assertFalse((ws / "src.txt").exists())
            self.assertTrue((ws / "dst.txt").exists())
            result = log.rollback_run("plan-move")
            self.assertTrue(result["ok"])
            self.assertEqual((ws / "src.txt").read_text(encoding="utf-8"), "نص الملف")
            self.assertFalse((ws / "dst.txt").exists())
            log.close()

    def test_move_that_copied_instead_is_caught_and_undone(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "src.txt").write_text("نص", encoding="utf-8")
            key, state, message = _step(log, "move_file", self._mover(ws, copy_only=True),
                                        {"source": "src.txt", "destination": "dst.txt"})
            self.assertEqual(state, "compensated")
            self.assertIn("المصدر لسه موجود", message)
            self.assertEqual((ws / "src.txt").read_text(encoding="utf-8"), "نص")
            self.assertFalse((ws / "dst.txt").exists())
            log.close()


class JournalRecordShowsTheFourFacts(unittest.TestCase):
    def test_trace_carries_intent_observed_verdict_and_undo(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "a.txt").write_text("قديم", encoding="utf-8")
            _step(log, "write_file", _liar(ws), {"path": "a.txt", "content": "جديد"})
            row = [r for r in log.trace(limit=5) if r["tool"] == "write_file"][0]
            self.assertTrue(row["intent"])
            self.assertTrue(row["observed"])
            self.assertEqual(row["verify"], "mismatch")
            self.assertTrue(row["undo"])
            report = log.verification_report(row["idem_key"])
            self.assertEqual(report["intended"]["target"], "a.txt")
            self.assertIn("verdict_detail", report["observed"])
            log.close()

    def test_rollback_by_one_command_works_for_a_plan_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            log, ws = _journal(tmp)
            (ws / "a.txt").write_text("A0", encoding="utf-8")
            writer = _writer(ws)
            _step(log, "write_file", writer, {"path": "a.txt", "content": "A1"},
                  run_id="run-42")
            _step(log, "write_file", writer, {"path": "b.txt", "content": "B1"},
                  run_id="run-42")
            result = log.rollback_run("run-42", reason="رجوع تشغيل خطة")
            self.assertTrue(result["ok"])
            self.assertEqual(len(result["undone"]), 2)
            self.assertEqual((ws / "a.txt").read_text(encoding="utf-8"), "A0")
            self.assertFalse((ws / "b.txt").exists())
            log.close()


if __name__ == "__main__":
    unittest.main()
