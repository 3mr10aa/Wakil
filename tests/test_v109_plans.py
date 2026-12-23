"""v1.0.9: بوابات الخطط — دليل لكل خطوة، واستكمال بلا تنفيذ مزدوج.

P1  الخطة بتتعرض قبل التنفيذ، والخطوات اللي بتتنفذ هي نفسها اللي اتعرضت.
P2  الخطوة بتتقفل بدليل (صف إجراء)، مش بكلام موديل.
P3  خطة اتقطعت في خطوة ٣ بتستكمل منها، ومفيش تنفيذ مزدوج.
P4  خطوة فشلت بتتعاد مرة، وبتتبلّغ، ومابتتخطاش بصمت.
P5  الخطوة اللي بتغيّر حاجة بره بتستنى موافقة، والرفض بيتسجل.
"""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router


def _cfg(tmp: str) -> Config:
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "mock-model")]
    return cfg


def _agent(tmp: str, replies: list) -> Agent:
    cfg = _cfg(tmp)
    state = {"i": 0}

    def transport(*_):
        i = min(state["i"], len(replies) - 1)
        state["i"] += 1
        return replies[i]

    agent = Agent(cfg, router=Router(cfg, transport=transport))
    agent._transport_calls = state          # للعدّ في الاختبار
    return agent


class GateP1ShowBeforeRun(unittest.TestCase):
    def test_the_plan_is_shown_and_the_executed_steps_are_the_shown_ones(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp, [
                "1. اقرا الملفات\n2. اكتب الملخص",
                '{"tool":"list_files","args":{"path":"."}}', "تم",
                '{"tool":"list_files","args":{"path":"."}}', "تم",
                "الهدف اتحقق",
            ])
            try:
                preview = agent.planner.run_goal("لخص الشغل", show_only=True)
                self.assertEqual(preview["status"], "planned")
                self.assertEqual(len(preview["plan"]), 2)
                self.assertEqual(agent.actions.trace(limit=10), [])  # مفيش تنفيذ
                run = agent.planner.start_planned(preview["run_id"])
                rows = agent.planner.store.steps(preview["run_id"])
            finally:
                agent.close()
        self.assertEqual([r["text"] for r in rows], preview["plan"])


class GateP2Evidence(unittest.TestCase):
    def test_a_step_without_an_action_row_is_not_finished(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp, ["1. اكتب فقرة", "كتبت الفقرة", "الهدف اتحقق"])
            try:
                out = agent.planner.run_goal("اكتب فقرة")
                rows = agent.planner.store.steps(out["run_id"])
            finally:
                agent.close()
        self.assertEqual(rows[0]["status"], "unverified")
        self.assertNotEqual(out["status"], "done")

    def test_a_step_with_a_succeeded_action_is_done_with_its_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp, ["1. اقرا الملفات",
                                 '{"tool":"list_files","args":{"path":"."}}', "تم",
                                 "الهدف اتحقق"])
            try:
                out = agent.planner.run_goal("اقرا الملفات")
                rows = agent.planner.store.steps(out["run_id"])
            finally:
                agent.close()
        self.assertEqual(rows[0]["status"], "done")
        evidence = json.loads(rows[0]["evidence"])
        self.assertTrue(evidence and evidence[0]["key"])


class GateP3ResumeWithoutDoubleExecution(unittest.TestCase):
    def test_a_step_interrupted_after_success_is_not_executed_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp, [
                "1. اقرا\n2. اكتب\n3. راجع",
                '{"tool":"list_files","args":{"path":"."}}', "تم الخطوة ١",
                '{"tool":"list_files","args":{"path":"."}}', "تم الخطوة ٢",
                "تمت المراجعة", "الهدف اتحقق",
            ])
            try:
                preview = agent.planner.run_goal("مهمة", show_only=True)
                run_id = preview["run_id"]
                agent.planner.start_planned(run_id)
                before = len(agent.actions.trace(limit=50))
                # نحاكي موت العملية في نص الخطوة ٢: نرجّع حالتها «شغالة»
                # ونسيب دليلها (صف الإجراء الناجح) موجودًا.
                agent.planner.store.set_step(run_id, 1, status="running",
                                             started_at=time.time() - 60)
                # الموت بيسب التشغيل في حالة running — نعيد نفس الحالة.
                agent.planner.store.save(run_id, results=[], current_index=1,
                                         status="running")
                out = agent.planner.resume_goal(run_id)
                after = len(agent.actions.trace(limit=50))
                rows = agent.planner.store.steps(run_id)
            finally:
                agent.close()
        self.assertEqual(after, before, "اتنفذت أداة زيادة عند الاستكمال")
        self.assertEqual(rows[1]["status"], "done")
        self.assertIn("استُعيدت", rows[1]["note"])

    def test_a_step_interrupted_without_evidence_is_not_rerun_by_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp, ["1. اقرا\n2. اكتب", "تم"])
            try:
                preview = agent.planner.run_goal("مهمة", show_only=True)
                run_id = preview["run_id"]
                agent.planner.store.set_step(run_id, 0, status="running",
                                             started_at=time.time())
                agent.planner.store.save(run_id, results=[], current_index=0,
                                         status="running")
                out = agent.planner.resume_goal(run_id)
                rows = agent.planner.store.steps(run_id)
            finally:
                agent.close()
        self.assertEqual(out["status"], "needs_attention")
        self.assertEqual(rows[0]["status"], "uncertain")


class GateP4FailureIsReported(unittest.TestCase):
    def test_a_failing_step_is_retried_once_then_reported_not_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp, [
                "1. اقرا ملف مش موجود\n2. اكتب النتيجة",
                '{"tool":"read_file","args":{"path":"nope.txt"}}', "الملف مش موجود",
                '{"tool":"read_file","args":{"path":"nope.txt"}}', "لسه مش موجود",
                "الهدف اتحقق",
            ])
            try:
                out = agent.planner.run_goal("اقرا الملف")
                rows = agent.planner.store.steps(out["run_id"])
            finally:
                agent.close()
        self.assertEqual(rows[0]["status"], "failed")
        self.assertEqual(int(rows[0]["attempts"]), 1, "مفيش محاولة تانية")
        self.assertIn("فشلت مرتين", rows[0]["note"])
        self.assertEqual(out["status"], "needs_attention")


class GateP5ApprovalRecorded(unittest.TestCase):
    def test_a_refused_approval_is_written_on_the_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _cfg(tmp)
            target = cfg.workspace_dirs[0] / "keep.txt"
            target.write_text("x", encoding="utf-8")
            it = iter(["1. احذف الملف",
                       '{"tool":"delete_file","args":{"path":"keep.txt"}}',
                       "الهدف اتحقق"])
            agent = Agent(cfg, router=Router(cfg, transport=lambda *_: next(it)))
            try:
                paused = agent.planner.run_goal("احذف الملف")
                self.assertEqual(paused["status"], "paused_for_approval")
                self.assertTrue(target.exists())
                agent.decide_approval(paused["pending_approval_id"], False)
                out = agent.planner.resume_goal(paused["run_id"])
                rows = agent.planner.store.steps(paused["run_id"])
            finally:
                agent.close()
        self.assertEqual(out["status"], "blocked")
        self.assertEqual(rows[0]["status"], "failed")
        self.assertIn("رفض", rows[0]["note"])


if __name__ == "__main__":
    unittest.main()
