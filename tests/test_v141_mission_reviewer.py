"""v1.0.41 — المراجع في المهمة: يعيد بتعليمات مختلفة أو يوقف.

الفرق بين «تلات أدوار» و«تلاتة بالتوالي» إن المراجع بياخد قرار بعد الفشل:
إعادة الخطوة بمدخل مختلف، أو وقف. والاختبارات هنا بتثبت إن القرار ده
بيوصل للخطوة فعلاً، وإنه مابيفتحش صلاحية ومابيتكررش بلا حد.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import mkdtemp

from agent.mission import MissionLayer, MissionPolicy
from tests.test_v130_mission import PLAN_2, FakeAgent


class ReviewAgent(FakeAgent):
    """وكيل مزوّغ بيرد على المراجع بقرار محدد."""

    def __init__(self, root: Path, *, review=None, **kwargs):
        super().__init__(root, **kwargs)
        self.review = review if review is not None else {
            "action": "stop", "reason": "مفيش صلاحية"}

    def model_call(self, messages, task: str = "chat") -> str:
        text = str(messages[-1].get("content", ""))
        if "معيار النجاح المتفق عليه" in text:
            return json.dumps(getattr(self, "judge", {"verdict": "pass",
                                                     "reason": "الدليل بيحقق المعيار"}),
                              ensure_ascii=False)
        if "أنت المراجع" in text or "خطوة فشلت" in text:
            return json.dumps(self.review, ensure_ascii=False)
        return super().model_call(messages, task)


class ReviewerLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(mkdtemp())
        self.agents: list[ReviewAgent] = []

    def tearDown(self) -> None:
        for agent in self.agents:
            agent.close()

    def _agent(self, *, review=None, chat=None, plan=None) -> ReviewAgent:
        agent = ReviewAgent(self.tmp, review=review, chat=chat, plan=plan)
        self.agents.append(agent)
        return agent

    def test_a_retry_decision_re_runs_the_step_with_the_new_instruction(self):
        attempts = {"n": 0}

        def flaky(text, allowed_tools=None):
            attempts["n"] += 1
            if attempts["n"] <= 2:                 # محاولتين فاشلتين
                raise RuntimeError("المسار ده مسدود")
            run_id, step_idx = agent._scope
            agent.actions.record_event("read_file", {"path": "x"}, "succeeded",
                                       "ok", run_id=run_id, step_idx=step_idx)
            return {"reply": "نجحت بالمسار التاني", "trace": []}

        agent = self._agent(review={"action": "retry",
                                    "instruction": "استخدم list_files الأول بدل read_file",
                                    "reason": "المسار المباشر مسدود"})
        agent.chat_fn = flaky
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "done", out)
        # السطر الأول هو التكليف؛ نتايج الاعتماديات بتحتوي نفس العنوان، فمنعتمدش على "in"
        s1_calls = [c for c in agent.calls
                    if c["text"].splitlines()[0].endswith("اجمع الملفات")]
        self.assertEqual(len(s1_calls), 3,
                         f"محاولات الخطوة الأولى: {len(s1_calls)} بدل 3")
        self.assertIn("list_files الأول", s1_calls[-1]["text"],
                      "تعليمات المراجع ماوصلتش للمحاولة الجديدة")
        self.assertNotIn("list_files الأول", s1_calls[0]["text"],
                         "التعليمات ظهرت في محاولة قبل قرار المراجع")

    def test_a_stop_decision_ends_the_mission_with_the_reason(self):
        def always_fails(text, allowed_tools=None):
            raise RuntimeError("مفيش شبكة")

        agent = self._agent(review={"action": "stop",
                                    "reason": "مفيش شبكة على الجهاز"})
        agent.chat_fn = always_fails
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "needs_attention", out)
        first = out["steps"][0]
        self.assertEqual(first["status"], "failed")
        self.assertIn("مفيش شبكة على الجهاز", first["note"])
        self.assertEqual(out["steps"][1]["status"], "blocked")

    def test_an_unreadable_review_decision_stops_instead_of_retrying(self):
        def always_fails(text, allowed_tools=None):
            raise RuntimeError("فشل")

        agent = self._agent(review={"action": "skip", "reason": "خلاص"})
        agent.chat_fn = always_fails
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "needs_attention", out)
        self.assertEqual(len(agent.calls), 2, "المحاولات زادت بقرار غير مفهوم")
        self.assertIn("غير مفهوم", out["steps"][0]["note"])

    def test_corrections_are_capped(self):
        def always_fails(text, allowed_tools=None):
            raise RuntimeError("فشل دائم")

        agent = self._agent(review={"action": "retry",
                                    "instruction": "جرّب حاجة تانية",
                                    "reason": "لسه"})
        agent.chat_fn = always_fails
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1,
                                                         max_corrections=1))
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "needs_attention", out)
        self.assertEqual(len(agent.calls), 3,
                         "المحاولات تعدّت السقف (2 محاولة + تصحيح واحد)")
        self.assertIn("حد التصحيحات", out["steps"][0]["note"])


if __name__ == "__main__":
    unittest.main()


class ReviewJournalTests(unittest.TestCase):
    """قرار المراجع لازم يبان في سجل الأفعال، ومش يتعدّ دليل تنفيذ."""

    def setUp(self) -> None:
        self.tmp = Path(mkdtemp())
        self.agents: list[ReviewAgent] = []

    def tearDown(self) -> None:
        for agent in self.agents:
            agent.close()

    def _agent(self, *, review) -> ReviewAgent:
        agent = ReviewAgent(self.tmp, review=review)
        self.agents.append(agent)
        return agent

    def test_every_reviewer_decision_is_recorded_with_its_failure_class(self):
        agent = self._agent(review={"action": "retry", "class": "tool",
                                    "instruction": "استخدم list_files",
                                    "reason": "الأداة رفضت المسار"})

        def fails(text, allowed_tools=None):
            raise RuntimeError("الأداة رفضت")

        agent.chat_fn = fails
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        out = layer.start("رتّب ملفات المشروع")
        rows = [r for r in agent.actions.trace(limit=200)
                if str(r.get("tool")) == "mission_review"]
        self.assertTrue(rows, "مفيش أي صف مراجعة في سجل الأفعال")

        def _args(row):
            return json.loads(row["args"]) if isinstance(row["args"], str) else row["args"]

        retry_rows = [r for r in rows if _args(r).get("decision") == "retry"]
        self.assertTrue(retry_rows,
                        f"مفيش قرار إعادة مسجل: {[r['args'] for r in rows]}")
        args = _args(retry_rows[0])
        self.assertEqual(args["class"], "tool")
        self.assertEqual(args["step"], "s1")
        self.assertIn("list_files", args["instruction"])
        # الملاحظة النهائية بتحكي آخر قرار (حد التصحيحات)، والتصنيف محفوظ في صف السجل
        self.assertIn("حد التصحيحات", out["steps"][0]["note"])

    def test_a_review_row_never_counts_as_step_evidence(self):
        agent = self._agent(review={"action": "retry", "class": "environment",
                                    "instruction": "جرّب تاني بعدين",
                                    "reason": "مفيش شبكة"})

        def fails(text, allowed_tools=None):
            raise RuntimeError("مفيش شبكة")

        agent.chat_fn = fails
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["steps"][0]["status"], "failed")
        self.assertEqual(out["status"], "needs_attention")
        review_rows = [r for r in agent.actions.trace(limit=200)
                       if str(r.get("tool")) == "mission_review"]
        self.assertTrue(review_rows)


PLAN_3 = {"steps": [
    {"id": "s1", "title": "اجمع الملفات", "role": "researcher", "depends_on": [],
     "check": "٣ ملفات اتقرأت"},
    {"id": "s2", "title": "راجع الأسماء", "role": "researcher", "depends_on": [],
     "check": "مفيش اسم مكرر"},
    {"id": "s3", "title": "رتّبها في مجلدات", "role": "organizer",
     "depends_on": ["s1"], "check": "مجلد archive فيه ٣ ملفات"},
]}


class MultiStepCorrectionTests(unittest.TestCase):
    """تصحيح أكتر من خطوة: سقف لكل خطوة، وسقف للمهمة، والعدّاد بيفضل بعد إعادة التشغيل."""

    def setUp(self) -> None:
        self.tmp = Path(mkdtemp())
        self.agents: list[ReviewAgent] = []

    def tearDown(self) -> None:
        for agent in self.agents:
            agent.close()

    def _agent(self, *, review, chat, plan=None) -> ReviewAgent:
        agent = ReviewAgent(self.tmp, review=review, chat=chat,
                            plan=plan if plan is not None else PLAN_3)
        self.agents.append(agent)
        return agent

    @staticmethod
    def _title(text: str) -> str:
        return text.splitlines()[0].rsplit(":", 1)[-1].strip()

    def test_two_different_steps_can_each_be_corrected_once(self):
        seen: dict[str, int] = {}

        def flaky(text, allowed_tools=None):
            title = self._title(text)
            seen[title] = seen.get(title, 0) + 1
            # محاولتين فاشلتين للخطوتين المستقلتين: الأولى بتتعاد لوحدها،
            # والتانية بتوصل للمراجع. الخطوة التالتة بتنجح من أول مرة.
            if seen[title] <= 2 and title != "رتّبها في مجلدات":
                raise RuntimeError("فشل")
            run_id, step_idx = agent._scope
            agent.actions.record_event("read_file", {"path": "x"}, "succeeded",
                                       "ok", run_id=run_id, step_idx=step_idx)
            return {"reply": "تم", "trace": []}

        agent = self._agent(review={"action": "retry", "class": "tool",
                                    "instruction": "جرّب أداة تانية",
                                    "reason": "الأداة رفضت"}, chat=flaky)
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1,
                                                         max_corrections=1,
                                                         max_corrections_total=3))
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "done", out)
        corrections = {s["sid"]: int(s["corrections"]) for s in out["steps"]}
        self.assertEqual(corrections["s1"], 1)
        self.assertEqual(corrections["s2"], 1, "الخطوة التانية ماتصححتش")
        self.assertEqual(corrections["s3"], 0)

    def test_the_total_budget_stops_the_second_correction(self):
        def always_fails(text, allowed_tools=None):
            raise RuntimeError("فشل دايم")

        agent = self._agent(review={"action": "retry", "class": "environment",
                                    "instruction": "جرّب تاني", "reason": "لسه"},
                            chat=always_fails)
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1,
                                                         max_corrections=1,
                                                         max_corrections_total=1))
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "needs_attention", out)
        corrections = {s["sid"]: int(s["corrections"]) for s in out["steps"]}
        self.assertEqual(sum(corrections.values()), 1,
                         f"المهمة استهلكت أكتر من السقف الكلي: {corrections}")
        notes = " ".join(s["note"] for s in out["steps"])
        self.assertIn("حد التصحيحات الكلي", notes)

    def test_the_correction_counter_survives_a_restart(self):
        def always_fails(text, allowed_tools=None):
            raise RuntimeError("فشل")

        agent = self._agent(review={"action": "retry", "class": "tool",
                                    "instruction": "جرّب", "reason": "لسه"},
                            chat=always_fails)
        policy = MissionPolicy(max_parallel=1, max_corrections=1,
                               max_corrections_total=1)
        layer = MissionLayer(agent, policy=policy)
        out = layer.start("رتّب ملفات المشروع")
        mid = out["mission_id"]
        layer.close()
        fresh = MissionLayer(agent, policy=policy)
        steps = {s["sid"]: int(s["corrections"]) for s in fresh.store.steps(mid)}
        self.assertEqual(sum(steps.values()), 1, "العدّاد رجع صفر بعد إعادة التشغيل")
        again = fresh.resume(mid)
        self.assertEqual(sum(int(s["corrections"]) for s in again["steps"]), 1,
                         "إعادة التشغيل فتحت تصحيح جديد")
        fresh.close()

    def test_an_amendment_reaches_only_a_dependent_step_that_has_not_run(self):
        state = {"fails": 0}

        def fails_twice(text, allowed_tools=None):
            if self._title(text) == "اجمع الملفات" and state["fails"] < 2:
                state["fails"] += 1
                raise RuntimeError("الملفات مقفولة")
            run_id, step_idx = agent._scope
            agent.actions.record_event("read_file", {"path": "x"}, "succeeded",
                                       "ok", run_id=run_id, step_idx=step_idx)
            return {"reply": "تم", "trace": []}

        agent = self._agent(review={"action": "retry", "class": "tool",
                                    "instruction": "افتح الملفات بالمسار التاني",
                                    "reason": "مقفولة",
                                    "amend": [
                                        {"id": "s3", "instruction": "استخدم مجلد أرشيف بدل مجلدات"},
                                        {"id": "s2", "instruction": "ده مالهوش علاقة بالفشل"}]},
                            chat=fails_twice)
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "done", out)
        s3_calls = [c for c in agent.calls
                    if self._title(c["text"]) == "رتّبها في مجلدات"]
        self.assertTrue(s3_calls)
        self.assertIn("مجلد أرشيف", s3_calls[0]["text"],
                      "تعديل المراجع ماوصلش للخطوة التابعة")
        s2_calls = [c for c in agent.calls if self._title(c["text"]) == "راجع الأسماء"]
        self.assertTrue(s2_calls)
        self.assertNotIn("مالهوش علاقة", s2_calls[0]["text"],
                         "المراجع عدّل خطوة مالهاش علاقة بالفشل")
        rows = [r for r in agent.actions.trace(limit=200)
                if str(r.get("tool")) == "mission_review"]
        amend_rows = [r for r in rows
                      if (json.loads(r["args"]) if isinstance(r["args"], str)
                          else r["args"]).get("amend")]
        self.assertTrue(amend_rows, "التعديلات ماتسجلتش في السجل")
