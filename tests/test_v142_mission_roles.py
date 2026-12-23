"""v1.0.42 — مهمة كاملة بالأدوار التلاتة على ملفات حقيقية.

السيناريو: مجلد مؤقت فيه ٢٠ ملف، والمطلوب قايمة بيهم وملف فهرس وملف تقرير.
المخطط بيطلّع خطة بمعيار نجاح قابل للقياس لكل خطوة، المنفذ بينفّذ بأدوات
حقيقية (list_files/write_file) على المجلد، والمراجع بيحكم بالدليل من سجل
الإجراءات مش بكلام المنفذ، والتقرير بيجمع الحكم والدليل والمجموع وسببه.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import mkdtemp

PLAN = {"steps": [
    {"id": "s1", "title": "اعمل قايمة بملفات المجلد", "role": "researcher",
     "depends_on": [], "check": "قايمة فيها ٢٠ اسم ملف"},
    {"id": "s2", "title": "اكتب index.md بأسماء الملفات", "role": "coder",
     "depends_on": ["s1"], "check": "index.md موجود وفيه ٢٠ اسم"},
    {"id": "s3", "title": "اكتب report.md بعدد الملفات لكل نوع", "role": "coder",
     "depends_on": ["s1", "s2"], "check": "report.md موجود وفيه ٣ أنواع"},
]}


class ScriptedProvider:
    """مزوّد بيقلّد موديل بنداءات أدوات أصلية على المجلد الحقيقي."""

    def __init__(self, ws: Path, plan=None):
        self.ws = ws
        self.plan = plan or PLAN
        self.judged: list[str] = []
        self.planned = 0

    def __call__(self, provider, messages, stream):
        # رسايل النظام بقت رسالتين: [0] ثابتة للكاش، و[1] فيها الدور والأدوات
        # والحقائق. القراءة من [0] بس كانت بتخلي المزوّد ما يشوفش وصف الدور.
        system = "\n".join(str(m.get("content", "")) for m in messages
                           if m.get("role") == "system")
        if "أنت مخطط مهام" in system:
            self.planned += 1
            return json.dumps(self.plan, ensure_ascii=False)
        if "أنت مراجع مستقل" in system:
            user = self._last(messages, "user").splitlines()[0]
            if "قيّم بصرامة" in self._last(messages, "user"):
                return ("الهدف اتحقق بالدليل: كل خطوة ليها صف إجراء ناجح "
                        "في سجل الوكيل.")
            self.judged.append(user[:60])
            return json.dumps({"verdict": "pass",
                               "reason": "الدليل فيه الصف اللي بيحقق المعيار"},
                              ensure_ascii=False)
        if "أنت وكيل فرعي" not in system:
            return "تم"
        # آخر رسالة «تكليف خطوة» في المحادثة هي اللي بنرد عليها — الرسايل
        # اللي قبلها من خطوات سابقة (الذاكرة بتشارك المحادثة).
        start = 0
        user = ""
        for i in range(len(messages) - 1, -1, -1):
            text = str(messages[i].get("content", ""))
            if messages[i].get("role") == "user" and "نفّذ المهمة دي من خطة" in text:
                start, user = i, text.splitlines()[0]
                break
        used = sum(len(m.get("tool_calls") or []) for m in messages[start:]
                   if m.get("role") == "assistant")
        done = [1] * used
        names = sorted(p.name for p in self.ws.iterdir() if p.is_file())
        if "استئناف بعد موافقة" in user:
            return self._say("اتنفذت بعد موافقتك")
        if "انقل" in user:
            if not done:
                return self._call("move_file",
                                  {"source": "a.txt",
                                   "destination": "sorted/a.txt"})
            return self._say("نقلت a.txt لـ sorted/a.txt")
        if "قايمة بملفات المجلد" in user:
            if not done:
                return self._call("list_files", {"path": "."})
            return self._say(f"المجلد فيه {len(names)} ملف")
        if "index.md" in user:
            if not done:
                body = "\n".join(f"- {n}" for n in names)
                return self._call("write_file",
                                  {"path": "index.md", "content": body})
            return self._say("كتبت index.md")
        if not done:
            kinds: dict[str, int] = {}
            for n in names:
                kinds[Path(n).suffix.lstrip(".")] = kinds.get(
                    Path(n).suffix.lstrip("."), 0) + 1
            body = "تقرير\n" + "\n".join(f"- {k}: {v}" for k, v in sorted(kinds.items()))
            return self._call("write_file", {"path": "report.md", "content": body})
        return self._say("كتبت report.md")

    @staticmethod
    def _last(messages, role):
        found = [str(m.get("content", "")) for m in messages if m.get("role") == role]
        return found[-1] if found else ""

    @staticmethod
    def _call(name, args):
        return {"content": "", "usage": {}, "tool_calls": [
            {"id": f"c_{name}", "type": "function",
             "function": {"name": name, "arguments": json.dumps(args)}}]}

    @staticmethod
    def _say(text):
        return {"content": text, "usage": {}, "tool_calls": []}


def make_agent(root: Path, transport, policy_mode: str = "accept_edits"):
    from agent.config import Config, ProviderCfg
    from agent.loop import Agent
    from agent.providers import Router
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "mock-model")]
    cfg.policy_mode = policy_mode
    return Agent(cfg, router=Router(cfg, transport=transport))


class ThreeRoleMissionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(mkdtemp())
        self.ws = self.root / "ws"
        self.ws.mkdir(parents=True)
        self.names = []
        for i in range(7):
            n = f"note{i}.txt"
            (self.ws / n).write_text(f"نص {i}", encoding="utf-8")
            self.names.append(n)
        for i in range(6):
            n = f"doc{i}.md"
            (self.ws / n).write_text(f"# مستند {i}", encoding="utf-8")
            self.names.append(n)
        for i in range(7):
            n = f"row{i}.csv"
            (self.ws / n).write_text("a,b\n1,2\n", encoding="utf-8")
            self.names.append(n)
        self.provider = ScriptedProvider(self.ws)
        self.agent = make_agent(self.root, self.provider)
        from agent.mission import MissionLayer, MissionPolicy
        self.layer = MissionLayer(self.agent, policy=MissionPolicy(max_parallel=1))

    def tearDown(self) -> None:
        self.layer.close()
        self.agent.close()

    def test_a_full_mission_does_real_work_and_reports_evidence_per_step(self):
        out = self.layer.start("راجع مجلد فيه ٢٠ ملف، اكتب فهرس وتقرير")
        report = out["report"]
        self.assertEqual(out["status"], "done",
                         json.dumps(report, ensure_ascii=False, default=str)[:1500])
        # ١) الشغل حصل فعلاً على القرص
        index = (self.ws / "index.md").read_text(encoding="utf-8")
        for name in self.names:
            self.assertIn(name, index, f"{name} مش في الفهرس")
        rep = (self.ws / "report.md").read_text(encoding="utf-8")
        self.assertIn("txt: 7", rep)
        # ٧ مش ٦: index.md نفسه بقى ملف .md في المجلد قبل ما التقرير يتكتب
        self.assertIn("md: 7", rep)
        self.assertIn("csv: 7", rep)
        # ٢) كل خطوة: معيار قابل للقياس + دليل + حكم مراجع
        self.assertEqual(report["totals"]["steps"], 3)
        self.assertEqual(report["totals"]["passed"], 3)
        for row in report["steps"]:
            self.assertTrue(row["check"], f"خطوة بلا معيار: {row['sid']}")
            self.assertEqual(row["verdict"], "pass", row)
            self.assertTrue(row["evidence"], f"خطوة بلا دليل: {row['sid']}")
            self.assertEqual(row["evidence"][0]["status"], "succeeded")
        # ٣) الدليل من سجل الوكيل نفسه، مربوط بالمهمة والخطوة
        rows = [r for r in self.agent.actions.trace(limit=100)
                if str(r.get("run_id")) == out["mission_id"]]
        tools = sorted({str(r["tool"]) for r in rows})
        self.assertEqual(tools, ["list_files", "write_file"], tools)
        self.assertEqual({int(r["step_idx"]) for r in rows}, {0, 1, 2})
        # ٤) المراجع اتحكم على التلاتة، مش على واحدة
        self.assertEqual(len(self.provider.judged), 3, self.provider.judged)

    def test_resume_after_interruption_continues_and_does_not_restart(self):
        import time
        planned = self.layer.plan("راجع مجلد فيه ٢٠ ملف، اكتب فهرس وتقرير")
        mid = planned["mission_id"]
        self.assertEqual(planned["status"], "planned")
        steps = self.layer.store.steps(mid)
        self.assertEqual(len(steps), 3)
        # الخطوة الأولى خلصت قبل الانقطاع، والتانية كانت شغالة
        self.layer.store.set_step(
            mid, 0, status="done", verdict="pass", finished_at=time.time(),
            note="المراجع: تمام",
            evidence=json.dumps([{"tool": "list_files", "status": "succeeded",
                                  "result": "٢٠ ملف"}]))
        self.layer.store.set_step(mid, 1, status="running",
                                  started_at=time.time() - 5)
        out = self.layer.resume(mid)
        # الخطوة اللي خلصت قبل الانقطاع ماتعادتش
        self.assertEqual(out["steps"][0]["status"], "done", out["steps"][0])
        # واللي كانت شغالة بلا أي أثر اتعادت ونفّذت فعلًا
        self.assertEqual(out["steps"][1]["status"], "done", out["steps"][1])
        self.assertTrue((self.ws / "index.md").exists(),
                        "الخطوة المتقطعة ما اتعادتش")
        writes = [r for r in self.agent.actions.trace(limit=100)
                  if str(r.get("tool")) == "write_file"
                  and "index.md" in str(r.get("args") or "")
                  and str(r.get("status")) == "succeeded"]
        self.assertEqual(len(writes), 1, f"كتابة متكررة: {len(writes)}")


MOVE_PLAN = {"steps": [
    {"id": "s1", "title": "انقل a.txt إلى مجلد sorted", "role": "organizer",
     "depends_on": [], "check": "sorted/a.txt موجود وa.txt مش موجود في الأصل"},
]}


class MoveApprovalTests(unittest.TestCase):
    """النقل الفعلي: أداة موجودة للدور، وبوابة الموافقة شغالة عليه."""

    def setUp(self) -> None:
        self.root = Path(mkdtemp())
        self.ws = self.root / "ws"
        self.ws.mkdir(parents=True)
        (self.ws / "a.txt").write_text("محتوى مهم", encoding="utf-8")
        self.provider = ScriptedProvider(self.ws, plan=MOVE_PLAN)
        self.agent = make_agent(self.root, self.provider,
                                policy_mode="ask_above_low")
        from agent.mission import MissionLayer, MissionPolicy
        # المستوى الافتراضي assist — والبروفايل هو اللي بيرفعه للمهمة دي
        self.layer = MissionLayer(self.agent,
                                  policy=MissionPolicy(max_parallel=1))

    def tearDown(self) -> None:
        self.layer.close()
        self.agent.close()

    def test_the_move_waits_for_approval_and_the_request_says_what_will_happen(self):
        out = self.layer.start("انقل a.txt لـ sorted/a.txt")
        self.assertEqual(out["status"], "paused_for_approval", out["status"])
        self.assertEqual(out["steps"][0]["status"], "awaiting_approval")
        self.assertIsNotNone(out["pending_approval_id"])
        # البروفايل رفع مستوى المهمة دي لوحده، والكارت بيقول السبب
        self.assertEqual(out["level"], "balanced")
        self.assertIn("move_file", out["level_note"])
        self.assertIn("balanced", out["level_note"])
        self.assertIn("بتستنى موافقتك", out["level_note"])
        self.assertIn("لو وافقت", out["reply"])
        self.assertIn("هيتنقل", out["reply"])
        self.assertIn("sorted/a.txt", out["reply"])
        self.assertTrue((self.ws / "a.txt").exists())
        self.assertFalse((self.ws / "sorted" / "a.txt").exists())

    def test_after_approval_the_move_happens_and_the_mission_finishes_with_evidence(self):
        out = self.layer.start("انقل a.txt لـ sorted/a.txt")
        mid = out["mission_id"]
        approved = self.agent.decide_approval(out["pending_approval_id"], True)
        self.assertIn("اتنفذت بعد موافقتك", approved["reply"])
        self.assertTrue((self.ws / "sorted" / "a.txt").exists(), "النقل مش حصل")
        self.assertFalse((self.ws / "a.txt").exists())
        done = self.layer.resume(mid)
        self.assertEqual(done["status"], "done", json.dumps(
            done.get("report"), ensure_ascii=False, default=str)[:800])
        row = done["report"]["steps"][0]
        self.assertEqual(row["verdict"], "pass")
        self.assertEqual(row["evidence"][0]["tool"], "move_file")
        self.assertEqual(row["evidence"][0]["status"], "succeeded")


class LevelTests(unittest.TestCase):
    """بروفايل من غير أدوات HIGH بيفضل على assist من غير أي رفع."""

    def test_a_mission_without_high_tools_stays_at_assist(self):
        root = Path(mkdtemp())
        ws = root / "ws"
        ws.mkdir(parents=True)
        agent = make_agent(root, ScriptedProvider(ws))
        from agent.mission import MissionLayer, MissionPolicy
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        try:
            out = layer.plan("راجع مجلد فيه ٢٠ ملف")
        finally:
            layer.close()
            agent.close()
        self.assertEqual(out["level"], "assist", out.get("level_note"))
        self.assertEqual(out["level_note"], "")
        self.assertEqual({s["role"] for s in out["plan"]}, {"researcher", "coder"})

    def test_an_explicit_observe_level_is_not_raised_behind_the_users_back(self):
        root = Path(mkdtemp())
        ws = root / "ws"
        ws.mkdir(parents=True)
        (ws / "a.txt").write_text("x", encoding="utf-8")
        agent = make_agent(root, ScriptedProvider(ws, plan=MOVE_PLAN),
                           policy_mode="ask_above_low")
        from agent.mission import MissionLayer, MissionPolicy
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1,
                                                         autonomy_level="observe"))
        try:
            out = layer.plan("انقل a.txt لـ sorted/a.txt")
        finally:
            layer.close()
            agent.close()
        # المستخدم اختار قراءة بس، فالمهمة ما بتترفعش لوحدها
        self.assertEqual(out["level"], "observe")
        self.assertIn("مش متاحة", out["level_note"])
        self.assertIn("move_file", out["level_note"])


class ApprovedStepEvidenceTests(unittest.TestCase):
    """خطوة اتنفذت بموافقة: لوحة التفاصيل لازم تعرض دليلها الكامل."""

    def test_the_details_panel_shows_the_action_that_ran_after_approval(self):
        root = Path(mkdtemp())
        ws = root / "ws"; ws.mkdir(parents=True)
        (ws / "a.txt").write_text("محتوى مهم", encoding="utf-8")
        agent = make_agent(root, ScriptedProvider(ws, plan=MOVE_PLAN),
                           policy_mode="ask_above_low")
        from agent.mission import MissionLayer, MissionPolicy
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        try:
            out = layer.start("انقل a.txt لـ sorted/a.txt")
            mid = out["mission_id"]
            agent.decide_approval(out["pending_approval_id"], True)
            layer.resume(mid)
            detail = layer.step_detail(mid, "s1")
            self.assertEqual(detail["status"], "ok", detail)
            self.assertTrue(detail["evidence"], "لوحة التفاصيل فاضية")
            row = detail["evidence"][0]
            self.assertEqual(row["tool"], "move_file")
            self.assertEqual(row["status"], "succeeded")
            self.assertIn("sorted/a.txt", str(row["args"]))
            self.assertTrue(row["result"], "مفيش نتيجة الأداة")
            self.assertIn("اتنقل", row["result"])
        finally:
            layer.close()
            agent.close()


class ApprovalGateTests(unittest.TestCase):
    """وضع عمرو الافتراضي (ask_above_low): خطوة بتكتب ملف لازم تستنى موافقة."""

    def test_a_write_step_pauses_the_mission_under_the_default_mode(self):
        root = Path(mkdtemp())
        ws = root / "ws"
        ws.mkdir(parents=True)
        (ws / "a.txt").write_text("x", encoding="utf-8")
        agent = make_agent(root, ScriptedProvider(ws), policy_mode="ask_above_low")
        agent.model_call = lambda messages, task="chat": (
            json.dumps({"steps": [{"id": "s1", "title": "اكتب index.md بأسماء الملفات",
                                   "role": "coder", "depends_on": [],
                                   "check": "index.md موجود"}]}, ensure_ascii=False)
            if "أنت مخطط مهام" in str(messages[0].get("content", ""))
            else json.dumps({"verdict": "pass", "reason": "تمام"}, ensure_ascii=False))
        from agent.mission import MissionLayer, MissionPolicy
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        try:
            out = layer.start("اكتب فهرس بالملفات")
        finally:
            layer.close()
            agent.close()
        self.assertEqual(out["status"], "paused_for_approval", out["status"])
        self.assertEqual(out["steps"][0]["status"], "awaiting_approval")
        self.assertIsNotNone(out["pending_approval_id"])
        self.assertFalse((ws / "index.md").exists(),
                         "الملف اتكتب قبل الموافقة")


class LyingExecutorTests(unittest.TestCase):
    """منفذ بيقول «تم» من غير أثر: مايتحسبش ناجح."""

    def test_a_claim_without_any_action_row_is_not_done(self):
        root = Path(mkdtemp())
        agent = make_agent(root, lambda *_: {"content": "تم ترتيب كل الملفات",
                                             "usage": {}, "tool_calls": []})
        agent.model_call = lambda messages, task="chat": (
            json.dumps(PLAN, ensure_ascii=False)
            if "أنت مخطط مهام" in str(messages[0].get("content", ""))
            else json.dumps({"verdict": "pass", "reason": "تمام"},
                            ensure_ascii=False))
        from agent.mission import MissionLayer, MissionPolicy
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        try:
            out = layer.start("راجع مجلد فيه ٢٠ ملف")
        finally:
            layer.close()
            agent.close()
        self.assertNotEqual(out["status"], "done", out["status"])
        self.assertEqual(out["status"], "verification_required")
        first = out["report"]["steps"][0]
        self.assertEqual(first["status"], "unverified")
        self.assertEqual(first["evidence"], [], "كلام المنفذ اتحسب دليل")
        self.assertIn("كلام بلا دليل", out["report"]["totals"]["why"])
        self.assertIn("s1", out["report"]["totals"]["why"])
        self.assertIn("مش هعتبرها مكتملة", out["reply"])

    def test_the_reviewer_rejects_evidence_that_does_not_meet_the_check(self):
        from tests.test_v141_mission_reviewer import ReviewAgent
        root = Path(mkdtemp())
        agent = ReviewAgent(root, plan={"steps": [
            {"id": "s1", "title": "رتّب الملفات", "role": "researcher",
             "depends_on": [], "check": "مجلد txt فيه ٧ ملفات"}]},
            review={"action": "stop", "class": "tool", "reason": "الدليل مش بيحقق المعيار"})
        agent.judge = {"verdict": "fail", "reason": "قرأ ملف واحد بس"}
        from agent.mission import MissionLayer, MissionPolicy
        layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
        try:
            out = layer.start("رتّب مجلد فيه ٢٠ ملف")
        finally:
            layer.close()
            agent.close()
        self.assertEqual(out["status"], "needs_attention", out["status"])
        first = out["report"]["steps"][0]
        self.assertIn("رفض الدليل", first["reason"], first["reason"])
        self.assertEqual(out["report"]["totals"]["passed"], 0)
        self.assertEqual(out["report"]["totals"]["failed"], 1)
        self.assertIn("خطوات فشلت", out["report"]["totals"]["why"])


if __name__ == "__main__":
    unittest.main()
