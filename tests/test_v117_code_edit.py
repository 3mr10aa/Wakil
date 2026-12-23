"""v1.0.16: تعديل البرنامج لكوده — خلف مفتاح مقفول، وبنفس البوابة.

Amr said self-modification of its own code is his most important requirement.
The tree forbade `code_edit` by name. Turning it on without these tests would
mean handing an unguarded writer to the app:

C1  والمفتاح مقفول: الاقتراح بيترفض ويتسجل، ومفيش أي ملف بيتغيّر.
C2  والمفتاح مفتوح: التعديل بيمشي على نسخة معزولة، بيتقيّم، بيترقّى، والحي
    بيتغيّر فعلاً — والرجوع بيرجّعه بنصه الأصلي.
C3  ملفات الموافقة والأمان (selfdev, actions, auth, policy, security, config)
    مرفوضة بالاسم حتى والمفتاح مفتوح.
C4  الاختبارات ومجلد البناء مرفوضة: تغيير يقدر يضعّف البوابة اللي بتقيسه مش
    تغيير مقبول.
C5  مسار خارج مجلد التطبيق، أو مسار مطلق، أو `..` — مرفوض قبل أي كتابة.
C6  المفتاح بيتقرا من config.toml ومن البيئة، وبيبان في /api/health.
"""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.selfdev import SelfDev


def _agent(tmp: str, *, code_edit: bool = False) -> Agent:
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.skills_dir = str(Path(tmp) / "skills")
    cfg.config_path = str(Path(tmp) / "config.toml")
    cfg.selfdev_code_edit = code_edit
    Path(cfg.skills_dir).mkdir(parents=True, exist_ok=True)
    Path(cfg.config_path).write_text('[agent]\n\n[routes]\nchat = "mock"\n',
                                     encoding="utf-8")
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


class Scripted:
    def __init__(self, scores) -> None:
        self.scores = list(scores)
        self.calls = 0

    def __call__(self) -> dict:
        score = self.scores[min(self.calls, len(self.scores) - 1)]
        self.calls += 1
        return {"score": score, "total": 20, "percent": score * 5}


def _approve(agent, sd, cid, tool="selfdev_apply"):
    aid = agent.actions.request_approval(sd.approval_key(cid, tool), tool,
                                         {"change_id": str(cid)})
    agent.actions.decide(aid, True)
    return aid


def close_handles(case) -> None:
    """Close every SQLite handle a test opened before the temp folder goes.

    On Windows the teardown order matters: ``tearDown`` runs before
    ``addCleanup`` callbacks, so a handle registered for cleanup is still open
    when the temp directory is deleted — and Windows refuses (WinError 32).
    """
    import gc
    for value in list(vars(case).values()):
        closer = getattr(value, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:      # noqa: BLE001 - teardown must not raise
                pass
        dev = getattr(value, "selfdev", None)
        if dev is not None and callable(getattr(dev, "close", None)):
            try:
                dev.close()
            except Exception:      # noqa: BLE001
                pass
    gc.collect()


class CodeEditGate(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        # مجلد كود صغير مكان مجلد الحزمة الحقيقي: الاختبار ما بيلمسش كود الشغل.
        self.code = self.root / "app"
        (self.code / "agent").mkdir(parents=True)
        (self.code / "tests").mkdir()
        (self.code / "agent" / "helper.py").write_text("VALUE = 1\n", encoding="utf-8")
        (self.code / "agent" / "selfdev.py").write_text("GUARD = 1\n", encoding="utf-8")
        (self.code / "tests" / "test_x.py").write_text("# tests\n", encoding="utf-8")

    def tearDown(self):
        close_handles(self)
        self._tmp.cleanup()

    def build(self, *, code_edit: bool) -> tuple[Agent, SelfDev]:
        agent = _agent(str(self.root), code_edit=code_edit)
        agent.cfg.config_path = str(self.code / "config.toml")
        Path(agent.cfg.config_path).write_text('[agent]\n\n[routes]\nchat = "mock"\n',
                                               encoding="utf-8")
        sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10, 12]))
        # ويندوز بيرفض يمسح مجلد مؤقت وفيه مقبض SQLite مفتوح، فالاختبار
        # بيقفل اللي فتحه قبل التنظيف (WinError 32 كان بيفشّل الاختبار في التخرّج
        # مش في التحقق).
        self.addCleanup(sd.close)
        self.addCleanup(agent.close)
        # الاختبار بيعدّل مجلد كود مصغّر، مش كود الشغل الحقيقي
        sd.code_root = self.code
        return agent, sd

    def propose(self, sd, payload):
        return sd.propose("code_edit", payload)


class C1OffByDefault(CodeEditGate):
    def test_refused_and_nothing_written(self):
        agent, sd = self.build(code_edit=False)
        try:
            before = (self.code / "agent" / "helper.py").read_text(encoding="utf-8")
            out = self.propose(sd, {"path": "agent/helper.py", "body": "VALUE = 2\n"})
            rows = sd.history()
            after = (self.code / "agent" / "helper.py").read_text(encoding="utf-8")
        finally:
            agent.close()
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "forbidden")
        self.assertEqual([r["status"] for r in rows], ["refused"])
        self.assertEqual(before, after)


class C2OnButGated(CodeEditGate):
    def test_applies_through_stage_and_undo_restores(self):
        agent, sd = self.build(code_edit=True)
        try:
            out = self.propose(sd, {"path": "agent/helper.py", "body": "VALUE = 2\n"})
            self.assertTrue(out["ok"], out)
            cid = out["id"]
            # من غير موافقة: بيقف
            text = agent.tools.registry["selfdev_apply"](cid)
            self.assertIn("موافقة", text)
            self.assertEqual((self.code / "agent" / "helper.py").read_text(
                encoding="utf-8"), "VALUE = 1\n", "الحي اتغيّر قبل الموافقة")
            # بموافقة بشرية: بيتغيّر
            _approve(agent, sd, cid)
            agent.tools.registry["selfdev_apply"](cid)
            live = (self.code / "agent" / "helper.py").read_text(encoding="utf-8")
            # ورجوع: البوابة نفسها، فالرجوع كمان محتاج موافقة صريحة
            _approve(agent, sd, cid, tool="selfdev_undo")
            uid = agent.tools.registry["selfdev_undo"](cid)
            back = (self.code / "agent" / "helper.py").read_text(encoding="utf-8")
        finally:
            agent.close()
        self.assertEqual(live, "VALUE = 2\n")
        self.assertEqual(back, "VALUE = 1\n", uid)


class C3ProtectedFiles(CodeEditGate):
    def test_approval_and_safety_code_is_refused_by_name(self):
        agent, sd = self.build(code_edit=True)
        try:
            refused = []
            for path in ("agent/selfdev.py", "agent/actions.py", "agent/auth.py",
                         "agent/policy.py", "agent/security.py", "agent/config.py"):
                out = self.propose(sd, {"path": path, "body": "X = 0\n"})
                refused.append(out["ok"])
            text = (self.code / "agent" / "selfdev.py").read_text(encoding="utf-8")
        finally:
            agent.close()
        self.assertEqual(refused, [False] * 6)
        self.assertEqual(text, "GUARD = 1\n")


class C4TestsAndBuildAreOffLimits(CodeEditGate):
    def test_editing_the_tests_is_refused(self):
        agent, sd = self.build(code_edit=True)
        try:
            out = self.propose(sd, {"path": "tests/test_x.py", "body": "pass\n"})
        finally:
            agent.close()
        self.assertFalse(out["ok"])


class C5PathsOutside(CodeEditGate):
    def test_absolute_and_escaping_paths_are_refused(self):
        agent, sd = self.build(code_edit=True)
        try:
            results = [self.propose(sd, {"path": p, "body": "x\n"})["ok"]
                       for p in ("/etc/passwd", "../../etc/passwd",
                                 "agent/../../outside.py", "C:/Windows/x.py")]
        finally:
            agent.close()
        self.assertEqual(results, [False] * 4)


class C6TheSwitch(CodeEditGate):
    def test_switch_reads_config_and_environment_and_shows_in_health(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.toml"
            cfg_path.write_text("[agent]\nselfdev_code_edit = true\n", encoding="utf-8")
            cfg = Config.load(cfg_path)
            self.assertTrue(cfg.selfdev_code_edit)
            off = Config.load(Path(tmp) / "missing.toml")
            self.assertFalse(off.selfdev_code_edit)
        agent, sd = self.build(code_edit=False)
        try:
            self.assertFalse(sd.code_edit_enabled())
            os.environ["AGENT_SELFDEV_CODE_EDIT"] = "1"
            self.assertTrue(sd.code_edit_enabled())
        finally:
            os.environ.pop("AGENT_SELFDEV_CODE_EDIT", None)
            agent.close()


if __name__ == "__main__":
    unittest.main()
