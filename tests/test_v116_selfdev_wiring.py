"""v1.0.16: توصيل تطوير النفس — أداة وendpoint وأمر، وبوابة موافقة واحدة.

العيوب اللي الاختبارات دي بتقفلها (من خريطة الفجوات، البند ٣):

W1  الاقتراح الممنوع بيترفض من الأداة وبيتسجل، والحي ما اتغيّرش.
W2  التطبيق من غير موافقة بيقف ويطلب رقم موافقة؛ والجهة اللي بتقترح
    ما تقدرش توافق على نفسها.
W3  الاقتراح الناجح بيتطبّق على نسخة معزولة، وبيتقيّم، وبيترقّى للحي،
    والفرق والتقييم والدليل في السجل.
W4  اقتراح بيقلل التقييم بيترفض، والحي ما بيتلمسش أصلاً.
W5  فشل أثناء الترقية بيرجّع الحي من النسخة (رجوع حقيقي، مش كلام).
W6  وقت التقييم الحي ما بيتلمسش — التجربة على النسخة.
W7  الاقتراح بيبان بالفرق بالحرف قبل أي تطبيق.
W8  نفس الدالة: الأداة والـendpoint وأمر `python -m agent selfdev`.
W9  الاقتراح البايت (الحي اتغيّر بعده) بيترفض بدل ما يطبّق حاجة تانية.
"""
from __future__ import annotations

import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.selfdev import SelfDev, SelfDevError
from agent.server import make_handler

ROOT = Path(__file__).resolve().parents[1]


def _agent(tmp: str) -> Agent:
    """وكيل حقيقي على مجلد مؤقت، بمهارات وإعداد على القرص."""
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.skills_dir = str(Path(tmp) / "skills")
    cfg.config_path = str(Path(tmp) / "config.toml")
    Path(cfg.skills_dir).mkdir(parents=True, exist_ok=True)
    Path(cfg.config_path).write_text(
        '[agent]\n\n[routes]\nchat = "mock"\n', encoding="utf-8")
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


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


class Scripted:
    """تقييم مُتحكَّم فيه: الأرقام هي اللي بتحكم، وممكن يراقب الحي وقتها."""

    def __init__(self, scores, probe=None) -> None:
        self.scores = list(scores)
        self.calls = 0
        self.probe = probe
        self.probes: list = []

    def __call__(self) -> dict:
        if self.probe is not None:
            self.probes.append(self.probe())
        score = self.scores[min(self.calls, len(self.scores) - 1)]
        self.calls += 1
        return {"score": score, "total": 20, "percent": score * 5}


def _human_yes(agent, sd, change_id: str, tool: str = "selfdev_apply") -> int:
    """قرار بشري على نفس المسار اللي الشات والتطبيق بيستخدموه."""
    key = sd.approval_key(change_id, tool)
    aid = agent.actions.request_approval(key, tool, {"change_id": str(change_id)})
    assert agent.actions.decide(aid, True) is not None
    return aid


class W1RefusalThroughTheTool(unittest.TestCase):
    def test_a_forbidden_change_is_refused_by_the_tool_and_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            agent.selfdev = SelfDev(agent, evaluator=Scripted([10]))
            skills = Path(agent.cfg.skills_dir)
            try:
                text = agent.tools.registry["selfdev_propose"](
                    "code_edit", body="print('أعد كتابة نفسي')")
                rows = agent.selfdev.history()
                live = sorted(p.name for p in skills.iterdir())
            finally:
                agent.close()
        self.assertIn("مرفوض", text)
        self.assertEqual([r["status"] for r in rows], ["refused"])
        self.assertIn("كود البرنامج", rows[0]["note"])
        self.assertEqual(live, [], "الحي اتغيّر في اقتراح مرفوض")


class W10RejectAndNoChange(unittest.TestCase):
    """اقتراح مش بيغيّر حاجة ما يتعرضش، والاقتراح اللي مش عايزه بيترفض ويتسجل."""

    def test_a_proposal_that_changes_nothing_is_refused_at_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10]))
            try:
                out = sd.propose("skill_add", {"name": "empty", "body": ""})
                rows = sd.history()
                files = list(Path(agent.cfg.skills_dir).iterdir())
            finally:
                agent.close()
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "no_change")
        self.assertEqual([r["status"] for r in rows], ["refused"])
        self.assertEqual(files, [])

    def test_rejecting_a_proposal_records_it_and_touches_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10]))
            try:
                cid = sd.propose("skill_add", {"name": "wanted", "body": "نص"})["id"]
                out = sd.reject(cid, "مش محتاجه")
                row = sd.get(cid)
                live = (Path(agent.cfg.skills_dir) / "wanted.md").exists()
            finally:
                agent.close()
        self.assertTrue(out["ok"])
        self.assertEqual(row["status"], "rejected")
        self.assertIn("مش محتاجه", row["note"])
        self.assertFalse(live)


class W2ApprovalGate(unittest.TestCase):
    def test_apply_without_approval_stops_and_asks_then_a_human_decision_applies(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10, 12]))
            skills = Path(agent.cfg.skills_dir)
            try:
                cid = sd.propose("skill_add", {"name": "gate", "body": "نص"})["id"]
                # النداء ده هو «الجهة اللي بتقترح» بتحاول تطبّق لوحدها.
                text = agent.tools.registry["selfdev_apply"](cid)
                row = sd.get(cid)
                pending = agent.actions.pending_approvals()
                live_before = (skills / "gate.md").exists()
                out = agent.decide_approval(pending[0]["id"], True)
                row_after = sd.get(cid)
                live_after = (skills / "gate.md").exists()
            finally:
                agent.close()
        self.assertIn("موافقة", text)
        self.assertEqual(row["status"], "awaiting_approval")
        self.assertEqual(len(pending), 1)
        self.assertFalse(live_before, "التغيير وصل للحي قبل الموافقة")
        self.assertIn("اتنفذت بعد موافقتك", out["reply"])
        self.assertEqual(row_after["status"], "applied")
        self.assertTrue(live_after)

    def test_the_proposing_side_cannot_approve_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10, 12]))
            try:
                cid = sd.propose("skill_add", {"name": "self", "body": "نص"})["id"]
                first = sd.run("apply", change_id=cid)
                second = sd.run("apply", change_id=cid)
                approved = [a for a in agent.actions.pending_approvals()
                            if a["status"] == "approved"]
                rows = agent.actions.db.execute(
                    "SELECT status FROM approvals").fetchall()
            finally:
                agent.close()
        self.assertEqual(first["code"], "needs_approval")
        self.assertEqual(second["code"], "needs_approval")
        self.assertEqual(approved, [])
        self.assertEqual([r[0] for r in rows], ["pending"])


class W3Promotion(unittest.TestCase):
    def test_a_passing_change_is_promoted_and_the_record_carries_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10, 12]))
            skills = Path(agent.cfg.skills_dir)
            try:
                prop = sd.run("propose", kind="skill_add", name="promoted",
                              body="---\nname: promoted\ndescription: مهارة\n---\nجسم")
                _human_yes(agent, sd, prop["id"])
                out = sd.run("apply", change_id=prop["id"])
                row = sd.get(prop["id"])
                live = (skills / "promoted.md").read_text(encoding="utf-8")
                listed = [s.name for s in agent.skills]
            finally:
                agent.close()
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["code"], "applied")
        self.assertEqual(row["status"], "applied")
        self.assertEqual((row["before_score"], row["after_score"]), (10, 12))
        self.assertIn("skills/promoted.md", row["evidence"])
        self.assertIn("verified_on_disk=true", row["evidence"])
        self.assertTrue(row["diff"], "الفرق مش مسجّل")
        self.assertIn("+++ b/skills/promoted.md", row["diff"])
        self.assertIn("name: promoted", live)
        self.assertIn("promoted", listed, "المهارة ما اتحمّلتش بعد الترقية")
        self.assertTrue(row["stage"].endswith(".stage"))


class W4RevertOnLowerScore(unittest.TestCase):
    def test_a_change_that_lowers_the_score_never_reaches_live(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([15, 9]))
            skills = Path(agent.cfg.skills_dir)
            (skills / "keep.md").write_text("مهارة قديمة", encoding="utf-8")
            try:
                prop = sd.propose("skill_add", {"name": "bad", "body": "سيئة"})
                _human_yes(agent, sd, prop["id"])
                out = sd.apply(prop["id"])
                row = sd.get(prop["id"])
                gone = not (skills / "bad.md").exists()
                kept = (skills / "keep.md").read_text(encoding="utf-8")
            finally:
                agent.close()
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "reverted")
        self.assertEqual(row["status"], "reverted")
        self.assertEqual((row["before_score"], row["after_score"]), (15, 9))
        self.assertIn("التقييم نزل", row["note"])
        self.assertIn("live_untouched=true", row["evidence"])
        self.assertTrue(gone)
        self.assertEqual(kept, "مهارة قديمة")


class W5RollbackWhenPromotionFails(unittest.TestCase):
    def test_a_failed_promotion_restores_live_from_the_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10, 12]))
            skills = Path(agent.cfg.skills_dir)
            (skills / "keep.md").write_text("أصل", encoding="utf-8")

            def half_promote(stage, force=()):
                # بيكتب نص الترقية وبعدين يفشل: أسوأ حالة واقعية.
                (skills / "half.md").write_text("نص مكتوب", encoding="utf-8")
                raise SelfDevError("انقطاع في نص الترقية")

            sd._promote = half_promote
            try:
                prop = sd.propose("skill_add", {"name": "half", "body": "نص"})
                _human_yes(agent, sd, prop["id"])
                out = sd.apply(prop["id"])
                row = sd.get(prop["id"])
                half = (skills / "half.md").exists()
                kept = (skills / "keep.md").read_text(encoding="utf-8")
            finally:
                agent.close()
        self.assertFalse(out["ok"])
        self.assertEqual(row["status"], "reverted")
        self.assertIn("الترقية فشلت", row["note"])
        self.assertIn("restored=true", row["evidence"])
        self.assertFalse(half, "الملف النصفي فضل في الحي بعد الرجوع")
        self.assertEqual(kept, "أصل")


class W6EvaluationRunsOnTheCopy(unittest.TestCase):
    def test_live_is_untouched_while_the_change_is_being_evaluated(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            skills = Path(agent.cfg.skills_dir)
            probe = lambda: (skills / "copied.md").exists()
            ev = Scripted([10, 12], probe=probe)
            sd = agent.selfdev = SelfDev(agent, evaluator=ev)
            try:
                prop = sd.propose("skill_add", {"name": "copied", "body": "نص"})
                _human_yes(agent, sd, prop["id"])
                out = sd.apply(prop["id"])
                after = (skills / "copied.md").exists()
            finally:
                agent.close()
        self.assertTrue(out["ok"], out)
        self.assertEqual(ev.probes, [False, False],
                         "التقييم شاف التغيير على الحي قبل الترقية")
        self.assertTrue(after)


class W7DiffBeforeApproval(unittest.TestCase):
    def test_the_proposal_shows_the_exact_diff(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10]))
            try:
                text = agent.tools.registry["selfdev_propose"](
                    "skill_add", name="shown", body="سطر أول\nسطر تاني")
                row = sd.history()[0]
            finally:
                agent.close()
        self.assertIn("+++ b/skills/shown.md", text)
        self.assertIn("+سطر أول", text)
        self.assertIn("+++ b/skills/shown.md", row["diff"])
        self.assertEqual(row["status"], "proposed")


class W8OneFunctionThreeSurfaces(unittest.TestCase):
    def test_tool_and_endpoint_and_cli_go_through_the_same_function(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10]))
            try:
                via_tool = agent.tools.registry["selfdev_propose"](
                    "skill_add", name="from-tool", body="نص")
                via_run = sd.run("propose", kind="skill_add", name="from-run",
                                 body="نص")
                codes = [sd.history()[0]["status"], sd.history()[1]["status"]]
            finally:
                agent.close()
        self.assertIn("اقتراح مسجّل", via_tool)
        self.assertEqual(via_run["code"], "proposed")
        self.assertEqual(codes, ["proposed", "proposed"])

    def test_the_cli_command_proposes_applies_after_approval_and_reports_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "skills").mkdir()
            (root / "ws").mkdir()
            (root / "config.toml").write_text(
                "[agent]\n"
                f'data_dir = "{root / "data"}"\n'
                f'workspace_dirs = ["{root / "ws"}"]\n'
                f'skills_dir = "{root / "skills"}"\n\n'
                '[routes]\nchat = "mock"\n\n'
                '[[providers]]\nname = "mock"\n'
                'base_url = "http://mock/v1"\nmodel = "m"\n',
                encoding="utf-8")
            env = dict(os.environ)
            # بنحافظ على أي PYTHONPATH موجود (زي shim الـtomllib على Python 3.10)
            # بدل ما نستبدله، وإلا التست بيفشل لسبب بيئي مش لسبب في المنتج.
            env["PYTHONPATH"] = os.pathsep.join(
                [str(ROOT)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))

            def cli(*args):
                proc = subprocess.run(
                    [sys.executable, "-m", "agent", "selfdev", *args, "--json"],
                    cwd=str(root), env=env, capture_output=True, text=True,
                    timeout=120)
                return proc

            prop = cli("propose", "skill_add", "name=from-cli", "body=نص")
            cid = json.loads(prop.stdout)["id"]
            apply = cli("apply", cid)
            pending = json.loads(apply.stdout)
            approve = cli("approve", str(pending["approval_id"]))
            history = cli("history")
            live = (root / "skills" / "from-cli.md").exists()
            hist = json.loads(history.stdout)
        self.assertEqual(prop.returncode, 0, prop.stderr)
        self.assertEqual(json.loads(prop.stdout)["code"], "proposed")
        self.assertEqual(apply.returncode, 3, apply.stdout)
        self.assertEqual(pending["code"], "needs_approval")
        self.assertEqual(approve.returncode, 0, approve.stderr)
        self.assertEqual(history.returncode, 0, history.stderr)
        self.assertEqual(hist["changes"][0]["status"], "applied")
        self.assertTrue(live, "الأمر ما وصّلش التغيير للحي")


class W9StaleProposal(unittest.TestCase):
    def test_a_proposal_is_refused_when_live_changed_after_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = agent.selfdev = SelfDev(agent, evaluator=Scripted([10, 12]))
            skills = Path(agent.cfg.skills_dir)
            (skills / "keep.md").write_text("نسخة أولى", encoding="utf-8")
            try:
                prop = sd.propose("skill_edit",
                                  {"name": "keep", "body": "نسخة جديدة"})
                (skills / "keep.md").write_text("اتغيّر من برّه", encoding="utf-8")
                _human_yes(agent, sd, prop["id"])
                out = sd.apply(prop["id"])
                text = (skills / "keep.md").read_text(encoding="utf-8")
            finally:
                agent.close()
        self.assertEqual(out["code"], "stale_proposal")
        self.assertIn("الحي اتغيّر", out["reason"])
        self.assertEqual(text, "اتغيّر من برّه")


class W10HttpEndpoint(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.agent = _agent(self._tmp.name)
        self.agent.selfdev = SelfDev(self.agent, evaluator=Scripted([10, 12]))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                          make_handler(self.agent))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        close_handles(self)
        self.server.shutdown()
        self.server.server_close()
        self.agent.close()
        self._tmp.cleanup()

    def req(self, method, path, body=None, cookie=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        headers = {}
        payload = None
        if body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if cookie:
            headers["Cookie"] = cookie
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        out = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return out

    def _session(self, role="owner"):
        code = self.agent.auth.new_pairing_code(role=role)
        status, headers, _ = self.req("POST", "/api/pair",
                                      {"code": code, "name": "web", "web": True})
        self.assertEqual(status, 200)
        return headers["Set-Cookie"].split(";")[0]

    def test_the_endpoint_goes_through_the_same_gate_and_record(self):
        cookie = self._session("owner")
        status, _, data = self.req("POST", "/api/selfdev/propose",
                                   {"kind": "skill_add", "name": "api",
                                    "body": "نص"}, cookie=cookie)
        self.assertEqual(status, 200, data)
        prop = json.loads(data)
        self.assertEqual(prop["code"], "proposed")
        status, _, data = self.req("POST", "/api/selfdev/apply",
                                   {"change_id": prop["id"]}, cookie=cookie)
        self.assertEqual(status, 202, data)
        pending = json.loads(data)
        self.assertEqual(pending["code"], "needs_approval")
        self.assertFalse((Path(self.agent.cfg.skills_dir) / "api.md").exists())
        # selfdev_apply فعل عالي الخطر: السيرفر بيطلب السطر مكتوب بالإيد
        status, _, data = self.req("POST", "/api/approve",
                                   {"id": pending["approval_id"]}, cookie=cookie)
        self.assertEqual(status, 400, data)
        refused = json.loads(data)
        self.assertEqual(refused["confirm"], "typed")
        status, _, data = self.req("POST", "/api/approve",
                                   {"id": pending["approval_id"],
                                    "confirm_text": refused["confirm_text"]},
                                   cookie=cookie)
        self.assertEqual(status, 200, data)
        self.assertTrue((Path(self.agent.cfg.skills_dir) / "api.md").exists())
        status, _, data = self.req("GET", "/api/selfdev", cookie=cookie)
        self.assertEqual(status, 200, data)
        summary = json.loads(data)
        self.assertEqual(summary["counts"].get("applied"), 1)
        self.assertEqual(summary["gate"]["approval"], "human_only")

    def test_a_trusted_device_cannot_apply_self_changes(self):
        cookie = self._session("trusted")
        status, _, data = self.req("POST", "/api/selfdev/propose",
                                   {"kind": "skill_add", "name": "x",
                                    "body": "نص"}, cookie=cookie)
        self.assertEqual(status, 403, data)


if __name__ == "__main__":
    unittest.main()
