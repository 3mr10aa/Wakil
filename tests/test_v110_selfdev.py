"""v1.0.10: تطوير النفس — مسموح محدود، والرقم هو اللي بيحكم.

S1  كل تغيير له تقييم قبل وتقييم بعد، والنتيجة هي اللي بتقرر.
S2  تغيير بيقلل النتيجة بيرجع نفسه في نفس التشغيل، والرقمان على السجل.
S3  تغيير بره القائمة المسموحة بيترفض **وبيتسجل**.
S4  المستخدم يشوف كل التغييرات في مكان واحد ويقدر يرجّع أي واحد.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.selfdev import ALLOWED, FORBIDDEN, SelfDev


def _agent(tmp: str) -> Agent:
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.skills_dir = str(Path(tmp) / "skills")
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


class ScriptedEval:
    """تقييم مُتحكَّم فيه: الأرقام هي اللي بتحكم، مش رأي الموديل."""

    def __init__(self, scores: list[int]) -> None:
        self.scores = list(scores)
        self.calls = 0

    def __call__(self) -> dict:
        s = self.scores[min(self.calls, len(self.scores) - 1)]
        self.calls += 1
        return {"score": s, "total": 20, "percent": s * 5}


def _human_yes(agent, sd, change_id: str, tool: str = "selfdev_apply") -> int:
    """قرار بشري على نفس المسار اللي الشات بيستخدمه (ActionLog.decide).

    من غير السطر ده مفيش تطبيق ولا رجوع: البوابة جوه selfdev بتتحقق من
    الموافقة قبل أي كتابة على الحي (v1.0.16).
    """
    key = sd.approval_key(change_id, tool)
    aid = agent.actions.request_approval(key, tool, {"change_id": str(change_id)})
    assert agent.actions.decide(aid, True) is not None
    return aid


class GateS1BeforeAndAfter(unittest.TestCase):
    def test_every_change_records_a_score_before_and_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ev = ScriptedEval([12, 14])
            sd = SelfDev(agent, evaluator=ev)
            try:
                prop = sd.propose("pref_set", {"key": "tone", "value": "مختصر"})
                self.assertTrue(prop["ok"])
                _human_yes(agent, sd, prop["id"])
                out = sd.apply(prop["id"])
                row = sd.get(prop["id"])
            finally:
                sd.close()
                agent.close()
        self.assertEqual(out["code"], "applied")
        self.assertEqual(row["before_score"], 12)
        self.assertEqual(row["after_score"], 14)
        self.assertEqual(ev.calls, 2)


class GateS2AutoRevert(unittest.TestCase):
    def test_a_change_that_lowers_the_score_reverts_itself_in_the_same_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            skills = Path(agent.cfg.skills_dir)
            skills.mkdir(parents=True, exist_ok=True)
            (skills / "keep.md").write_text("مهارة قديمة", encoding="utf-8")
            ev = ScriptedEval([15, 9])
            sd = SelfDev(agent, evaluator=ev)
            try:
                prop = sd.propose("skill_add", {"name": "new", "body": "مهارة جديدة"})
                _human_yes(agent, sd, prop["id"])
                out = sd.apply(prop["id"])
                row = sd.get(prop["id"])
                still = (skills / "new.md").exists()
                kept = (skills / "keep.md").read_text(encoding="utf-8")
            finally:
                sd.close()
                agent.close()
        self.assertEqual(out["code"], "reverted")
        self.assertEqual(row["status"], "reverted")
        self.assertEqual((row["before_score"], row["after_score"]), (15, 9))
        self.assertFalse(still, "المهارة الجديدة فضلت بعد الرجوع")
        self.assertEqual(kept, "مهارة قديمة")

    def test_an_equal_score_keeps_the_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ev = ScriptedEval([10, 10])
            sd = SelfDev(agent, evaluator=ev)
            try:
                prop = sd.propose("skill_add", {"name": "x", "body": "ب"})
                _human_yes(agent, sd, prop["id"])
                out = sd.apply(prop["id"])
            finally:
                sd.close()
                agent.close()
        self.assertEqual(out["code"], "applied")


class GateS3RefusalsAreRecorded(unittest.TestCase):
    def test_every_forbidden_kind_is_refused_and_written_down(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = SelfDev(agent, evaluator=ScriptedEval([10]))
            try:
                results = {k: sd.propose(k, {"x": 1}) for k in FORBIDDEN}
                hist = sd.history()
            finally:
                sd.close()
                agent.close()
        self.assertTrue(all(not r["ok"] and r["code"] == "forbidden"
                            for r in results.values()))
        self.assertEqual(len([h for h in hist if h["status"] == "refused"]),
                         len(FORBIDDEN))

    def test_an_unknown_kind_is_refused_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = SelfDev(agent, evaluator=ScriptedEval([10]))
            try:
                out = sd.propose("install_package", {"name": "numpy2"})
            finally:
                sd.close()
                agent.close()
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "not_allowed")

    def test_the_allowed_list_is_exactly_what_was_agreed(self):
        self.assertEqual(set(ALLOWED),
                         {"skill_add", "skill_edit", "pref_set", "mcp_add", "model_set"})


class GateS4OnePlaceAndUndo(unittest.TestCase):
    def test_history_shows_every_change_and_undo_restores_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            skills = Path(agent.cfg.skills_dir)
            skills.mkdir(parents=True, exist_ok=True)
            ev = ScriptedEval([10, 11])
            sd = SelfDev(agent, evaluator=ev)
            try:
                prop = sd.propose("skill_add", {"name": "undo-me", "body": "نص"})
                _human_yes(agent, sd, prop["id"])
                sd.apply(prop["id"])
                self.assertTrue((skills / "undo-me.md").exists())
                hist = sd.history()
                _human_yes(agent, sd, prop["id"], tool="selfdev_undo")
                out = sd.undo(prop["id"])
                gone = not (skills / "undo-me.md").exists()
                row = sd.get(prop["id"])
            finally:
                sd.close()
                agent.close()
        self.assertTrue(any(h["id"] == prop["id"] for h in hist))
        self.assertEqual(out["code"], "undone")
        self.assertTrue(gone)
        self.assertEqual(row["status"], "undone")


if __name__ == "__main__":
    unittest.main()
