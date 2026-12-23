"""v1.0.14: العيوب الأربعة P1 من مراجعة 301 — كل واحد باختبار بيفشل قبل الإصلاح."""
from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.handover import Contract, Handover
from agent.loop import Agent, NoRoute
from agent.providers import Router


def _agent(tmp: str, replies=None) -> Agent:
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    it = iter(replies or [])
    return Agent(cfg, router=Router(cfg, transport=lambda *_: next(it, "تم")))


class P1WhatIsApprovedIsWhatExecutes(unittest.TestCase):
    """P1-1: التنفيذ بالقيم اللي اتوافق عليها، لا بالنسخة المنقّحة."""

    SECRET = "api_key=sk-live-9f8e7d6c5b4a3210"

    def test_the_file_gets_the_approved_content_not_the_redacted_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            target = agent.cfg.workspace_dirs[0] / "note.txt"
            args = {"path": "note.txt", "content": f"إعداد\n{self.SECRET}\n"}
            try:
                key = f"k-{time.time()}"
                aid = agent.actions.request_approval(key, "write_file", args)
                stored = agent.actions.get_approval(aid)
                agent.decide_approval(aid, True)
                written = target.read_text(encoding="utf-8")
            finally:
                agent.close()
        self.assertIn("sk-live-9f8e7d6c5b4a3210", written,
                      "الملف اتكتب بالنسخة المنقّحة — يعني اللي اتنفذ مش اللي اتوافق عليه")
        self.assertNotIn("sk-live", stored["args"],
                         "النسخة المعروضة لازم تفضل منقّحة")

    def test_a_legacy_approval_row_without_exact_args_still_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            try:
                key = "legacy-1"
                aid = agent.actions.request_approval(key, "write_file",
                                                     {"path": "a.txt", "content": "x"})
                agent.actions.db.execute(
                    "UPDATE approvals SET args_exact=NULL WHERE id=?", (aid,))
                agent.actions.db.commit()
                out = agent.decide_approval(aid, True)
            finally:
                agent.close()
        self.assertIn("reply", out)


class P1OneEnforcementPoint(unittest.TestCase):
    """P1-2: كل نداء موديل بيمرّ من السُّلَّم، مش من الراوتر مباشرة."""

    def test_a_planner_call_is_refused_when_no_route_allows_the_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
            cfg.data_dir.mkdir(parents=True, exist_ok=True)
            cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
            cfg.providers = [ProviderCfg("kilo", "https://api.kilo.ai/v1", "m")]
            cfg.content_grade = "private"
            agent = Agent(cfg, router=Router(cfg, transport=lambda *_: "1. خطوة"))
            try:
                with self.assertRaises(NoRoute):
                    agent.planner.run_goal("هدف", show_only=True)
            finally:
                agent.close()

    def test_a_model_call_records_which_rung_answered(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp, ["جواب"])
            try:
                out = agent.model_call([{"role": "user", "content": "x"}])
                rung = agent.ladder.last_rung
                expected = agent.ladder.rung_of(agent.cfg.providers[0])
            finally:
                agent.close()
        self.assertEqual(out, "جواب")
        # الدرجة اللي اتردّت هي تصنيف عنوان المزود نفسه — مش رقم مكتوب هنا
        self.assertEqual(rung, expected)


class P1PerRequestState(unittest.TestCase):
    """P1-3: حالة الطلب في الـthread، مش في الوكيل."""

    def test_two_concurrent_requests_do_not_share_policy_or_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            seen = {}
            started = threading.Barrier(2)

            def worker(name, policy, run_id):
                agent.set_scope(run_id, 0)
                agent._set_state("policy_mode", policy)
                started.wait(2)
                time.sleep(0.05)
                seen[name] = (agent._state("policy_mode"), agent._scope)

            try:
                t1 = threading.Thread(target=worker, args=("a", "plan", "run-a"))
                t2 = threading.Thread(target=worker, args=("b", "accept_edits", "run-b"))
                t1.start(); t2.start(); t1.join(); t2.join()
            finally:
                agent.close()
        self.assertEqual(seen["a"], ("plan", ("run-a", 0)))
        self.assertEqual(seen["b"], ("accept_edits", ("run-b", 0)))


class P1HandoverResumeKeepsTheJob(unittest.TestCase):
    """P1-4: الاستكمال بيحدّث نفس المهمة، مش بيعمل مهمة جديدة."""

    def test_resume_updates_the_original_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            try:
                def dead(url, payload):
                    raise TimeoutError("x")

                first = ho.send("http://127.0.0.1:9", Contract(goal="مهمة",
                                                              frame_id="f-1"),
                                transport=dead)
                ho.resume(first["id"], force=True, transport=lambda u, p: json.dumps(
                    {"accepted": True, "frame_id": "f-1", "agent": "peer-1",
                     "result": "تم"}))
                rows = ho.list()
                row = ho.get(first["id"])
            finally:
                ho.close()
                agent.close()
        self.assertEqual(len(rows), 1, "الاستكمال عمل صفًا جديدًا وساب الأصل بلا تتبّع")
        self.assertEqual(row["status"], "returned")


if __name__ == "__main__":
    unittest.main()
