"""اختبارات طبقة المهمة (v1.0.30) — السلوك اللي بيفرق، مش عدد الدوال.

كل اختبار هنا بيقفل عيبًا بعينه في اللي كان موجود قبل الطبقة:

- خطة فيها دورة اعتماد أو دور غير معروف كانت هتتنفذ زي ما هي.
- خطوتين مستقلتين كانوا بيتنفذوا ورا بعض بلا سبب.
- خطوة فشلت كان ممكن اللي بعدها يشتغل عليها.
- خطوة قالت «عملت» من غير صف إجراء كانت بتعدّي.
- مهمة كانت هتزوّد أدوات لنفسها أو تتجاوز بوابة الموافقة.
"""
from __future__ import annotations

import json
import threading
import time
import unittest
from pathlib import Path
from tempfile import mkdtemp

from agent.actions import ActionLog
from agent.mission import (
    MAX_PARALLEL_CAP,
    MAX_STEPS_CAP,
    MissionError,
    MissionLayer,
    MissionPolicy,
    validate_plan,
)
from agent.task_frames import TaskFrames

PLAN_2 = {"steps": [
    {"id": "s1", "title": "اجمع الملفات", "role": "researcher", "depends_on": [],
     "check": "قايمة الملفات فيها ٣ ملفات على الأقل"},
    {"id": "s2", "title": "رتّبها في مجلدات", "role": "organizer",
     "depends_on": ["s1"], "check": "مجلد archive فيه ٣ ملفات"},
]}


class FakeCfg:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir


class FakeAgent:
    """أقل وكيل ممكن: سجل إجراءات وإطارات حقيقية، وموديل مزوّغ.

    ``chat`` بيرجّع رد وبيسجّل صف إجراء ناجح — بالظبط اللي ``loop._execute``
    بيعمله — فالاختبار بيختبر الدليل نفسه مش تمثيل له.
    """

    def __init__(self, root: Path, *, plan=None, verdict="الهدف اتحقق بالدليل.",
                 chat=None):
        self.cfg = FakeCfg(root)
        # سجل أدوات حقيقي الشكل: الأسماء بس، زي اللي ``run_subagent`` بيقرأه.
        from agent.extras import PROFILES
        names = set().union(*(set(p["tools"]) for p in PROFILES.values()))
        self.tools = type("Tools", (), {"registry": {n: (lambda **kw: "ok")
                                                     for n in names}})()
        self.actions = ActionLog(root / "actions.db", workspace_roots=[root])
        self.frames = TaskFrames(root / "task_frames.db")
        self._tls = threading.local()
        self.plan_text = json.dumps(plan if plan is not None else PLAN_2,
                                    ensure_ascii=False)
        self.verdict = verdict
        self.chat_fn = chat or self._record_success
        self.calls: list[dict] = []
        self.lock = threading.Lock()
        self.active = 0
        self.max_active = 0

    # -- الحالة لكل thread، زي Agent الحقيقي ---------------------------
    def set_scope(self, run_id: str = "", step_idx: int | None = None) -> None:
        self._tls.scope = (run_id or "", step_idx)

    @property
    def _scope(self):
        return getattr(self._tls, "scope", ("", None))

    # -- الموديل -------------------------------------------------------
    def model_call(self, messages, task: str = "chat") -> str:
        text = str(messages[-1].get("content", ""))
        if "ارجع JSON فقط" in text and "check" in text:
            return self.plan_text
        if "احكم على خطوة" in text or "معيار النجاح المتفق عليه" in text:
            return json.dumps({"verdict": "pass",
                               "reason": "الدليل بيحقق المعيار"}, ensure_ascii=False)
        return self.verdict

    # -- الوكيل الفرعي ------------------------------------------------
    def chat(self, text: str, task: str = "chat", allowed_tools=None,
             system_extra: str = "", **kwargs) -> dict:
        with self.lock:
            self.calls.append({"text": text, "tools": set(allowed_tools or ()),
                               "thread": threading.current_thread().name,
                               "at": time.time()})
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            return self.chat_fn(text, allowed_tools=allowed_tools)
        finally:
            with self.lock:
                self.active -= 1

    def _record_success(self, text: str, allowed_tools=None) -> dict:
        run_id, step_idx = self._scope
        self.actions.record_event("read_file", {"path": "x"}, "succeeded", "ok",
                                  evidence="tool returned: ok",
                                  run_id=run_id, step_idx=step_idx)
        return {"reply": "تم: " + text[:60], "trace": []}

    def close(self) -> None:
        self.actions.close()
        self.frames.close()


class MissionTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(mkdtemp())
        self.agents: list[FakeAgent] = []

    def tearDown(self) -> None:
        for agent in self.agents:
            agent.close()

    def agent(self, **kwargs) -> FakeAgent:
        agent = FakeAgent(self.tmp, **kwargs)
        self.agents.append(agent)
        return agent

    def layer(self, agent, policy: MissionPolicy | None = None) -> MissionLayer:
        return MissionLayer(agent, policy=policy)


# --------------------------------------------------------------------------
# ١) الخطة بتتحقق قبل أي تنفيذ
# --------------------------------------------------------------------------
class PlanValidationTests(MissionTestCase):
    PROFILES = ("researcher", "coder", "organizer", "comms")

    def test_cycle_is_rejected(self):
        steps = [{"id": "a", "title": "أ", "role": "researcher", "depends_on": ["b"]},
                 {"id": "b", "title": "ب", "role": "researcher", "depends_on": ["a"]}]
        with self.assertRaises(MissionError):
            validate_plan(steps, max_steps=8, profiles=self.PROFILES)

    def test_unknown_role_is_rejected(self):
        steps = [{"id": "a", "title": "أ", "role": "hacker", "depends_on": []}]
        with self.assertRaises(MissionError) as ctx:
            validate_plan(steps, max_steps=8, profiles=self.PROFILES)
        self.assertIn("دور غير معروف", str(ctx.exception))

    def test_duplicate_id_missing_dependency_and_self_dependency(self):
        for steps in (
            [{"id": "a", "title": "أ", "role": "researcher", "depends_on": []},
             {"id": "a", "title": "ب", "role": "researcher", "depends_on": []}],
            [{"id": "a", "title": "أ", "role": "researcher", "depends_on": ["zz"]}],
            [{"id": "a", "title": "أ", "role": "researcher", "depends_on": ["a"]}],
        ):
            with self.assertRaises(MissionError):
                validate_plan(steps, max_steps=8, profiles=self.PROFILES)

    def test_too_many_steps_is_rejected(self):
        steps = [{"id": f"s{i}", "title": "ت", "role": "researcher", "depends_on": []}
                 for i in range(5)]
        with self.assertRaises(MissionError):
            validate_plan(steps, max_steps=4, profiles=self.PROFILES)

    def test_a_bad_plan_from_the_model_falls_back_to_one_step(self):
        agent = self.agent(plan={"steps": [{"id": "a", "title": "أ",
                                           "role": "nope", "depends_on": []}]})
        out = self.layer(agent).plan("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "planned")
        self.assertEqual(len(out["plan"]), 1)
        self.assertTrue(out["plan_basis"].startswith("fallback"))
        self.assertEqual(agent.calls, [], "مافيش وكيل اشتغل قبل الموافقة")

    def test_policy_caps_cannot_be_raised_by_config(self):
        policy = MissionPolicy(max_steps=999, max_parallel=999,
                               budget_seconds=999999)
        self.assertEqual(policy.max_steps, MAX_STEPS_CAP)
        self.assertEqual(policy.max_parallel, MAX_PARALLEL_CAP)
        self.assertEqual(policy.budget_seconds, 3600)

    def test_no_profile_can_start_a_mission_inside_a_mission(self):
        from agent.extras import PROFILES
        for name, spec in PROFILES.items():
            self.assertNotIn("subagent_run", spec["tools"], name)


# --------------------------------------------------------------------------
# ٢) التوازي والاعتماديات
# --------------------------------------------------------------------------
class ParallelismTests(MissionTestCase):
    def test_independent_steps_run_at_the_same_time(self):
        def slow(text, allowed_tools=None):
            time.sleep(0.25)
            run_id, step_idx = self.current._scope
            self.current.actions.record_event("web_fetch", {"url": "u"}, "succeeded",
                                              "ok", run_id=run_id, step_idx=step_idx)
            return {"reply": "تم " + text[:30], "trace": []}

        agent = self.agent(chat=slow)
        self.current = agent
        plan = {"steps": [{"id": f"s{i}", "title": f"مهمة {i}", "role": "researcher",
                           "depends_on": [], "check": f"ملف {i} اتقرأ"}
                          for i in (1, 2, 3)]}
        agent.plan_text = json.dumps(plan, ensure_ascii=False)
        layer = self.layer(agent, MissionPolicy(max_parallel=3))
        started = time.time()
        out = layer.start("اجمع تلات حاجات مستقلة")
        elapsed = time.time() - started
        self.assertEqual(out["status"], "done", out)
        self.assertGreaterEqual(agent.max_active, 2,
                                "الخطوات المستقلة ما اشتغلتش مع بعض")
        self.assertLess(elapsed, 0.70, f"استغرقت {elapsed:.2f}s — يعني اتسلسلت")

    def test_dependent_step_waits_and_sees_the_result(self):
        agent = self.agent()
        layer = self.layer(agent, MissionPolicy(max_parallel=3))
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "done", out)
        self.assertEqual(len(agent.calls), 2)
        first, second = agent.calls
        self.assertIn("اجمع الملفات", first["text"])
        self.assertIn("اجمع الملفات", second["text"])       # نتيجة الاعتمادية
        self.assertLessEqual(first["at"], second["at"])


# --------------------------------------------------------------------------
# ٣) الأدوار والأدوات: المهمة ما بتديش نفسها صلاحيات
# --------------------------------------------------------------------------
class SpecialistTests(MissionTestCase):
    def test_each_step_gets_only_its_profile_tools(self):
        from agent.extras import PROFILES
        agent = self.agent()
        layer = self.layer(agent)
        layer.start("رتّب ملفات المشروع")
        by_role = {c["text"]: c["tools"] for c in agent.calls}
        for call in agent.calls:
            allowed = call["tools"]
            self.assertTrue(allowed, "الخطوة اشتغلت بلا أي أداة محددة")
            self.assertTrue(
                any(allowed <= set(PROFILES[p]["tools"]) for p in PROFILES),
                f"أدوات خارج أي بروفايل: {sorted(allowed)}")
        self.assertEqual(len(by_role), 2)

    def test_an_approval_stops_the_step_and_blocks_its_dependents(self):
        agent = self.agent()

        def needs_approval(text, allowed_tools=None):
            run_id, step_idx = self._scope_for(agent)
            key = f"k{step_idx}"
            approval_id = agent.actions.request_approval(key, "send_email",
                                                         {"to": "x"})
            return {"reply": "محتاج موافقة", "trace": [],
                    "pending_approval": approval_id}

        agent.chat_fn = needs_approval
        layer = self.layer(agent)
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "paused_for_approval", out)
        statuses = {s["sid"]: s["status"] for s in out["steps"]}
        self.assertEqual(statuses["s1"], "awaiting_approval")
        self.assertEqual(statuses["s2"], "pending",
                         "الخطوة اللي بعدها اتحركت قبل ما اعتماديتها تخلص")
        self.assertEqual(len(agent.calls), 1,
                         "اتنفذت خطوة زيادة وهي مستنية موافقة")

    @staticmethod
    def _scope_for(agent):
        return agent._scope


# --------------------------------------------------------------------------
# ٤) الفشل والدليل
# --------------------------------------------------------------------------
class EvidenceAndFailureTests(MissionTestCase):
    def test_a_failed_step_blocks_dependents_and_stops_the_mission(self):
        agent = self.agent()

        def boom(text, allowed_tools=None):
            if "اجمع" in text:
                raise RuntimeError("الشبكة وقعت")
            return {"reply": "ما كانش المفروض أوصل هنا", "trace": []}

        agent.chat_fn = boom
        layer = self.layer(agent)
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "needs_attention", out)
        statuses = {s["sid"]: s["status"] for s in out["steps"]}
        self.assertEqual(statuses["s1"], "failed")
        self.assertEqual(statuses["s2"], "blocked")
        self.assertEqual(len(agent.calls), 2,
                         "الخطوة التانية اتنفذت مع إن اعتماديتها فشلت "
                         "(الأولى اتعادت مرة واحدة زي السياسة)")

    def test_a_step_that_only_talks_is_not_done(self):
        agent = self.agent(chat=lambda text, allowed_tools=None:
                           {"reply": "خلصت كل حاجة", "trace": []},
                           plan={"steps": [{"id": "s1", "title": "رتّب الملفات",
                                            "role": "organizer", "depends_on": []}]})
        layer = self.layer(agent)
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "verification_required", out)
        self.assertEqual({s["status"] for s in out["steps"]}, {"unverified"})
        self.assertNotEqual(out["status"], "done",
                            "المهمة اتقال عليها تمت من غير دليل")

    def test_evidence_from_another_mission_does_not_count(self):
        agent = self.agent(chat=lambda text, allowed_tools=None:
                           {"reply": "كلام بس", "trace": []},
                           plan={"steps": [{"id": "s1", "title": "رتّب الملفات",
                                            "role": "organizer", "depends_on": []}]})
        agent.actions.record_event("read_file", {"path": "x"}, "succeeded", "ok",
                                   run_id="mi_someone_else", step_idx=0)
        layer = self.layer(agent)
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual({s["status"] for s in out["steps"]}, {"unverified"})

    def test_a_negative_verdict_keeps_the_mission_open(self):
        agent = self.agent(verdict="لم يتحقق الهدف: مفيش دليل على الترتيب.")
        layer = self.layer(agent)
        out = layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "verification_required", out)
        self.assertIn("لم يتحقق", out["verdict"])

    def test_an_interrupted_step_with_no_effect_is_retried_once(self):
        """انقطاع قبل أي أثر: الخطوة تتعاد (آمن)، مش تتقفل «غير مؤكدة»."""
        agent = self.agent()
        layer = self.layer(agent)
        planned = layer.plan("رتّب ملفات المشروع")
        mid = planned["mission_id"]
        layer.store.set_step(mid, 0, status="running", started_at=time.time() - 5)
        out = layer.run(mid)
        self.assertTrue(agent.calls, "الخطوة المتقطعة ما اتعادتش")
        self.assertEqual(out["steps"][0]["status"], "done", out["steps"][0])

    def test_an_interrupted_step_with_a_half_effect_is_uncertain_and_not_replayed(self):
        """انقطاع بعد أثر مش مثبت: ما نعيدش فعل ممكن يكون حصل."""
        agent = self.agent()
        layer = self.layer(agent)
        planned = layer.plan("رتّب ملفات المشروع")
        mid = planned["mission_id"]
        layer.store.set_step(mid, 0, status="running", started_at=time.time() - 5)
        # أداة مش قابلة للتحقق من أثرها (بريد): مفيش طريقة نعرف حصل ولا لأ
        agent.actions.record_event("send_email", {"to": "a@b.c"}, "executing",
                                   "بدأ التنفيذ", run_id=mid, step_idx=0)
        out = layer.run(mid)
        self.assertEqual(out["steps"][0]["status"], "uncertain", out["steps"][0])
        self.assertEqual(out["status"], "needs_attention", out["status"])
        self.assertEqual(agent.calls, [], "خطوة غير مؤكدة اتعادت لوحدها")

    def test_budget_stops_the_mission_and_cancels_what_is_left(self):
        def slow(text, allowed_tools=None):
            time.sleep(1.2)
            run_id, step_idx = self._scope_of(agent)
            agent.actions.record_event("read_file", {"path": "x"}, "succeeded",
                                       "ok", run_id=run_id, step_idx=step_idx)
            return {"reply": "تم", "trace": []}

        def _scope_of(a):
            return a._scope

        agent = self.agent(chat=slow)
        policy = MissionPolicy(max_parallel=1)
        policy.budget_seconds = 1            # أقل من الأرضية، للاختبار بس
        layer = self.layer(agent, policy)
        plan = {"steps": [{"id": "s1", "title": "أول", "role": "researcher",
                           "depends_on": [], "check": "أول ملف اتقرأ"},
                          {"id": "s2", "title": "تاني", "role": "researcher",
                           "depends_on": [], "check": "تاني ملف اتقرأ"}]}
        agent.plan_text = json.dumps(plan, ensure_ascii=False)
        out = layer.start("مهمة طويلة")
        self.assertEqual(out["status"], "stopped", out)
        self.assertEqual(out["steps"][1]["status"], "cancelled")

    def test_cancelling_a_planned_mission_runs_nothing(self):
        agent = self.agent()
        layer = self.layer(agent)
        planned = layer.plan("رتّب ملفات المشروع")
        out = layer.cancel(planned["mission_id"])
        self.assertEqual(out["status"], "cancelled", out)
        self.assertEqual({s["status"] for s in out["steps"]}, {"cancelled"})
        self.assertEqual(agent.calls, [])


# --------------------------------------------------------------------------
# ٥) الموافقة: توقف، ثم استكمال بعد قرار عمرو
# --------------------------------------------------------------------------
class ApprovalTests(MissionTestCase):
    def test_pause_then_resume_after_an_approved_action(self):
        agent = self.agent()
        holder = {}

        def needs_approval(text, allowed_tools=None):
            run_id, step_idx = agent._scope
            if step_idx != 0:
                agent.actions.record_event("read_file", {"path": "x"}, "succeeded",
                                           "ok", run_id=run_id, step_idx=step_idx)
                return {"reply": "تم الترتيب", "trace": []}
            key = f"idem-{step_idx}"
            holder["key"] = key
            holder["approval"] = agent.actions.request_approval(
                key, "send_email", {"to": "amr@example.com"})
            return {"reply": "محتاج موافقة", "trace": [],
                    "pending_approval": holder["approval"]}

        agent.chat_fn = needs_approval
        layer = self.layer(agent)
        out = layer.start("رتّب ملفات المشروع")
        mid = out["mission_id"]
        self.assertEqual(out["status"], "paused_for_approval")

        waiting = layer.resume(mid)
        self.assertEqual(waiting["status"], "paused_for_approval",
                         "استكملت قبل ما عمرو يقرر")

        agent.actions.decide(holder["approval"], True)
        agent.actions.record(holder["key"], "send_email",
                             {"to": "amr@example.com"}, "succeeded", "اتبعت")
        resumed = layer.resume(mid)
        statuses = {s["sid"]: s["status"] for s in resumed["steps"]}
        self.assertEqual(statuses["s1"], "done")
        self.assertIn(resumed["status"], ("done", "verification_required"), resumed)

    def test_a_rejected_approval_fails_the_step_and_blocks_the_rest(self):
        agent = self.agent()
        holder = {}

        def needs_approval(text, allowed_tools=None):
            key = f"idem-{agent._scope[1]}"
            holder["key"] = key
            holder["approval"] = agent.actions.request_approval(
                key, "send_email", {"to": "amr@example.com"})
            return {"reply": "محتاج موافقة", "trace": [],
                    "pending_approval": holder["approval"]}

        agent.chat_fn = needs_approval
        layer = self.layer(agent)
        out = layer.start("رتّب ملفات المشروع")
        agent.actions.decide(holder["approval"], False)
        resumed = layer.resume(out["mission_id"])
        statuses = {s["sid"]: s["status"] for s in resumed["steps"]}
        self.assertEqual(statuses["s1"], "failed")
        self.assertEqual(statuses["s2"], "blocked")
        self.assertEqual(resumed["status"], "needs_attention")


# --------------------------------------------------------------------------
# ٦) مع الوكيل الحقيقي: نفس الأسماء، ونفس السجل، ونفس الـthread-local
# --------------------------------------------------------------------------
class RealAgentTests(unittest.TestCase):
    """الطبقة بتشتغل على ``Agent`` الحقيقي مش على نسخة مقلّدة بس.

    اللي بيتأكد هنا: ``set_scope`` الحقيقي (thread-local)، وسجل الإجراءات
    الحقيقي، وإطار المهمة الحقيقي. موديل فقط هو اللي مزوّغ.
    """

    def setUp(self) -> None:
        from agent.config import Config, ProviderCfg
        from agent.loop import Agent
        from agent.providers import Router
        self.tmp = Path(mkdtemp())
        cfg = Config(data_dir=self.tmp / "data", workspace_dirs=[self.tmp / "ws"])
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
        cfg.providers = [ProviderCfg("mock", "http://mock/v1", "mock-model")]
        self.agent = Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))
        def _model(messages, task="chat"):
            text = str(messages[-1].get("content", ""))
            if "ارجع JSON فقط" in text and "check" in text:
                return json.dumps(PLAN_2, ensure_ascii=False)
            if "معيار النجاح المتفق عليه" in text:
                return json.dumps({"verdict": "pass",
                                   "reason": "الدليل بيحقق المعيار"},
                                  ensure_ascii=False)
            return "الهدف اتحقق بالدليل."

        self.agent.model_call = _model

        def chat(text, task="chat", allowed_tools=None, system_extra="", **kw):
            run_id, step_idx = self.agent._scope
            self.agent.actions.record_event("read_file", {"path": "x"}, "succeeded",
                                            "ok", run_id=run_id, step_idx=step_idx)
            return {"reply": "تم " + text[:40], "trace": [],
                    "tools": sorted(allowed_tools or ())}

        self.agent.chat = chat
        self.layer = MissionLayer(self.agent)

    def tearDown(self) -> None:
        self.layer.close()
        self.agent.close()

    def test_mission_runs_on_the_real_agent_and_evidence_lands_in_its_journal(self):
        out = self.layer.start("رتّب ملفات المشروع")
        self.assertEqual(out["status"], "done", out)
        rows = self.agent.actions.trace(limit=50)
        mission_rows = [r for r in rows if str(r.get("run_id")) == out["mission_id"]]
        self.assertEqual(len(mission_rows), 2, "الدليل مااتسجلش في سجل الوكيل")
        self.assertEqual({int(r["step_idx"]) for r in mission_rows}, {0, 1})
        frame_id = self.layer.store.get(out["mission_id"])["frame_id"]
        frame = self.agent.frames.get(frame_id)
        self.assertEqual(frame["status"], "done")
        self.assertGreaterEqual(len(frame["events"]), 3)

    def test_a_tool_that_always_needs_approval_is_still_gated_inside_a_mission(self):
        """المهمة مش بتفتح باب: أي أداة في ALWAYS_APPROVAL بتفضل محتاجة موافقة."""
        from agent.extras import PROFILES
        from agent.registry import ALWAYS_APPROVAL
        gated = {tool for spec in PROFILES.values() for tool in spec["tools"]} \
            & ALWAYS_APPROVAL
        self.assertTrue(gated, "مفيش أداة حساسة في أي بروفايل — الاختبار بقى بلا معنى")
        for tool in sorted(gated):
            if tool in {"run_python", "restricted_python", "sandbox_run"}:
                self.agent.cfg.allow_code_execution = True
            self.assertTrue(self.agent.tools.requires_approval(tool, {"path": "x"}),
                            f"{tool} بقى بيتنفذ بلا موافقة جوّه مهمة")

    def test_the_mission_store_is_separate_from_the_goal_store(self):
        self.layer.start("رتّب ملفات المشروع")
        self.assertEqual(self.agent.planner.list_runs(), [],
                         "المهمة اتسجلت في مخزن الأهداف التسلسلي كمان")
        self.assertTrue((self.tmp / "data" / "missions.db").exists())


# --------------------------------------------------------------------------
# ٧) الطريق من التطبيق: /api/mission و /api/missions
# --------------------------------------------------------------------------
class MissionRouteTests(unittest.TestCase):
    """المسار HTTP بيتكلم مع نفس الطبقة، وبيمرّ من نفس بوابة الصلاحية."""

    def setUp(self) -> None:
        import http.client
        from http.server import ThreadingHTTPServer
        from types import SimpleNamespace
        from agent.auth import Auth
        from agent.server import make_handler

        from agent.config import Config

        self.tmp = Path(mkdtemp())
        self.agent = FakeAgent(self.tmp)
        # إعداد حقيقي: السيرفر بيقرأ منه حدود الطلب وباقي الحقول.
        cfg = Config()
        cfg.data_dir = self.tmp / "data"
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.workspace_dirs = [self.tmp / "ws"]
        cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
        self.agent.cfg = cfg
        self.agent.tools.specs = lambda: {}
        self.agent.tools.capability_status = lambda: {}
        self.agent.auth = Auth(self.tmp / "auth.db")
        self.agent.router = SimpleNamespace(last_used="mock",
                                           health_snapshot=lambda: {})
        self.agent.memory = SimpleNamespace(
            due_reminders=lambda: [], list_conversations=lambda: [],
            create_conversation=lambda title="x": 1,
            delete_conversation=lambda cid: True, all_facts=lambda: [],
            contradictions=lambda: [], list_tasks=lambda: [])
        self.agent.scheduler = SimpleNamespace(
            drain_notifications=lambda: [],
            acknowledge_notifications=lambda ids: len(ids),
            daily_briefing=lambda: "")
        self.agent.planner = SimpleNamespace(
            list_runs=lambda: [], run_goal=lambda goal: {"reply": "goal"},
            resume_goal=lambda run_id: {"reply": "resumed"})
        self.agent.arena = SimpleNamespace(compare=lambda q: {"reply": "arena"})
        self.agent.jobs = SimpleNamespace(list=lambda: [])
        self.agent.decide_approval = lambda i, ok: {"reply": "decided"}
        self.agent.decide_batch = lambda ids, ok: {"reply": "batch"}

        self.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                          make_handler(self.agent))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.http = http.client

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.agent.auth.close()
        self.agent.close()

    def _req(self, method: str, path: str, body=None, cookie: str = ""):
        conn = self.http.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        payload = None
        if body is not None:
            payload = json.dumps(body)
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        status, hdrs = resp.status, dict(resp.getheaders())
        conn.close()
        return status, hdrs, data

    def _pair(self) -> str:
        code = self.agent.auth.new_pairing_code(role="trusted")
        status, headers, data = self._req("POST", "/api/pair",
                                          {"code": code, "name": "web", "web": True})
        self.assertEqual(status, 200, data)
        return headers.get("Set-Cookie", "").split(";")[0]

    def test_mission_routes_start_list_and_reject_an_empty_goal(self):
        cookie = self._pair()
        status, _, data = self._req("POST", "/api/mission",
                                    {"goal": "رتّب ملفات المشروع"}, cookie)
        self.assertEqual(status, 200, data)
        body = json.loads(data)
        self.assertIn("mission_id", body)
        self.assertIn(body["status"], ("done", "verification_required"), body)

        status, _, data = self._req("GET", "/api/missions", cookie=cookie)
        self.assertEqual(status, 200, data)
        listed = json.loads(data)["missions"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], body["mission_id"])

        status, _, data = self._req("POST", "/api/mission", {"goal": "  "}, cookie)
        self.assertEqual(status, 400, data)

    def test_the_plan_route_shows_the_plan_without_running_it(self):
        cookie = self._pair()
        status, _, data = self._req("POST", "/api/mission/plan",
                                    {"goal": "رتّب ملفات المشروع"}, cookie)
        self.assertEqual(status, 200, data)
        body = json.loads(data)
        self.assertEqual(body["status"], "planned", body)
        self.assertEqual([s["sid"] for s in body["steps"]], ["s1", "s2"])
        self.assertEqual(self.agent.calls, [], "الخطة اتنفذت قبل ما عمرو يوافق")

        status, _, data = self._req("POST", "/api/mission/run",
                                    {"mission_id": body["mission_id"]}, cookie)
        self.assertEqual(status, 200, data)
        after = json.loads(data)
        self.assertEqual(after["status"], "done", after)
        self.assertEqual(len(self.agent.calls), 2)

    def test_the_desktop_page_carries_the_mission_button_and_flow(self):
        status, _, data = self._req("GET", "/")
        self.assertEqual(status, 200)
        html = data.decode("utf-8")
        for needle in ('id="mission-btn"', 'id="mission-overlay"',
                       'id="mission-text"', "/api/mission/plan", "/api/mission/run"):
            self.assertIn(needle, html, needle)
