"""v1.0.13: القرارات الأربعة المفتوحة بقت مقفولة بكود واختبار."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent.comprehension import QuestionLedger, classify, question_key
from agent.config import Config, ProviderCfg
from agent.handover import Contract, Handover
from agent.loop import Agent
from agent.memory import Memory
from agent.providers import Router


def _agent(tmp: str) -> Agent:
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


class Decision1ScopedEvidence(unittest.TestCase):
    def test_another_actors_action_row_is_not_a_plan_step_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            try:
                # إجراء عمله actor تاني، في نفس اللحظة، بلا run_id
                agent.actions.record_event("list_files", {"path": "."}, "succeeded",
                                           "من actor تاني")
                ev = agent.planner._evidence_since(0.0, "run-abc", 0)
            finally:
                agent.close()
        self.assertEqual(ev, [])

    def test_the_steps_own_rows_are_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            try:
                agent.set_scope("run-abc", 0)
                agent.actions.record_event("list_files", {"path": "."}, "succeeded",
                                           "بتاع الخطوة",
                                           run_id="run-abc", step_idx=0)
                agent.set_scope()
                ev = agent.planner._evidence_since(0.0, "run-abc", 0)
                other = agent.planner._evidence_since(0.0, "run-abc", 1)
            finally:
                agent.close()
        self.assertEqual(len(ev), 1)
        self.assertEqual(other, [])

    def test_old_rows_without_a_run_stay_readable(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            try:
                agent.actions.record("legacy:1", "read_file", {}, "succeeded", "قديم")
                rows = agent.actions.trace(limit=10)
            finally:
                agent.close()
        self.assertTrue(rows)
        self.assertIn("run_id", rows[0])


class Decision2NoAutoMerge(unittest.TestCase):
    def test_duplicates_are_surfaced_and_nothing_is_merged(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(Path(tmp) / "m.db")
            try:
                a = mem.remember("التسليم يوم ٣ يناير الساعة ١٠")
                b = mem.remember("التسليم يوم ٣ يناير الساعة ١٠ صباحا")
                before = mem.db.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
                groups = mem.duplicate_candidates(threshold=0.8)
                after = mem.db.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
            finally:
                mem.close()
        self.assertEqual(before, after, "الدمج التلقائي حصل — المفروض مايحصلش")
        self.assertTrue(groups)
        pair = {groups[0]["keep"], *groups[0]["duplicates"]}
        self.assertEqual(pair, {a, b})   # الاقتراح بيشاور على الاتنين، والقرار للمستخدم


class Decision3QuestionKey(unittest.TestCase):
    def test_two_different_questions_no_longer_collide(self):
        k1, key1 = classify("أنهي ملف أفتح من مجلد المشروع؟")
        k2, key2 = classify("أنهي ملف أحذف من مجلد المشروع؟")
        self.assertNotEqual(key1, key2)
        self.assertEqual(question_key("نفس السؤال"), question_key("نفس  السؤال"))

    def test_a_legitimate_question_is_not_blocked_by_a_near_repeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            led = QuestionLedger(Path(tmp) / "q.db")
            try:
                kind, key = classify("أنهي ملف أفتح من مجلد المشروع؟")
                led.record_ask(kind, key, "أنهي ملف أفتح من مجلد المشروع؟")
                led.record_ask(kind, key, "أنهي ملف أفتح من مجلد المشروع؟")
                # سؤال مختلف بنفس البداية: لازم يعدي
                k2, key2 = classify("أنهي ملف أحذف من مجلد المشروع؟")
                allowed, why = led.should_ask(k2, key2,
                                              "أنهي ملف أحذف من مجلد المشروع؟")
                # ونفس السؤال بصياغة قريبة: ممنوع
                allowed2, why2 = led.should_ask(kind, key,
                                                "أنهي ملف أفتح من مجلد المشروع")
            finally:
                led.close()
        self.assertTrue(allowed, why)
        self.assertFalse(allowed2)
        self.assertEqual(why2, "third")


class Decision4OnePolicy(unittest.TestCase):
    def test_handover_asks_the_single_policy(self):
        calls = []

        def policy(grade, host):
            calls.append((grade, host))
            return False, "privacy_blocked"

        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent, policy=policy)
            try:
                out = ho.send("http://127.0.0.1:9", Contract(goal="مهمة",
                                                            frame_id="f-1"))
                row = ho.get(out["id"])
            finally:
                ho.close()
                agent.close()
        self.assertEqual(len(calls), 1)
        self.assertEqual(out["code"], "privacy_blocked")
        self.assertEqual(row["status"], "refused")

    def test_the_default_policy_is_the_ladders(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            try:
                allow_remote = agent.handover_policy("no_train", "agents.example.com")
                deny_private = agent.handover_policy("private", "agents.example.com")
                allow_private_local = agent.handover_policy("private", "127.0.0.1")
            finally:
                agent.close()
        self.assertTrue(allow_remote[0])
        self.assertFalse(deny_private[0])
        self.assertTrue(allow_private_local[0])


if __name__ == "__main__":
    unittest.main()
