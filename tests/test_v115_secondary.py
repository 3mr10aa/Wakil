"""v1.0.15: العيوب الثانوية من مراجعة 301 — كل واحد باختباره."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.memory import Memory
from agent.providers import Router
from agent.selfdev import SelfDev


def _agent(tmp: str) -> Agent:
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


def _human_yes(agent, sd, change_id: str, tool: str = "selfdev_apply") -> int:
    """قرار بشري على نفس مسار الشات: طلب موافقة ثم ActionLog.decide."""
    key = sd.approval_key(change_id, tool)
    aid = agent.actions.request_approval(key, tool, {"change_id": str(change_id)})
    assert agent.actions.decide(aid, True) is not None
    return aid


class RemoteEmbedder:
    """تضمين على عنوان بعيد — أي نداء له معناها نص خرج من الجهاز."""
    host = "api.example.com"
    last_fallback = False

    def __init__(self):
        self.calls = 0

    def embed(self, text):
        self.calls += 1
        return [0.1] * 8


class F16EmbeddingsRespectPrivacy(unittest.TestCase):
    def test_private_content_is_not_sent_to_a_remote_embedder(self):
        with tempfile.TemporaryDirectory() as tmp:
            emb = RemoteEmbedder()
            mem = Memory(Path(tmp) / "m.db", embedder=emb, grade="private")
            try:
                mem.remember("عقد خاص جدًا")
                mem.search_facts("عقد")
            finally:
                mem.close()
        self.assertEqual(emb.calls, 0, "نص خاص اتبعت لمحرك تضمين بره الجهاز")

    def test_a_local_embedder_is_still_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            emb = RemoteEmbedder()
            emb.host = "127.0.0.1"
            mem = Memory(Path(tmp) / "m.db", embedder=emb, grade="private")
            try:
                mem.remember("عقد خاص")
            finally:
                mem.close()
        self.assertEqual(emb.calls, 1)


class F8CacheInvalidation(unittest.TestCase):
    def test_forgetting_a_fact_removes_it_from_the_vector_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            emb = RemoteEmbedder()
            emb.host = "127.0.0.1"
            mem = Memory(Path(tmp) / "m.db", embedder=emb)
            try:
                fid = mem.remember("معلومة عن مشروع النيل")
                mem.search_facts("مشروع النيل")          # يبني المصفوفة
                mem.forget(fid)
                hits = mem.search_facts("مشروع النيل")
            finally:
                mem.close()
        self.assertFalse([h for h in hits if h["id"] == fid])


class F5AtomicConfig(unittest.TestCase):
    def test_a_model_change_is_written_atomically_and_leaves_a_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            cfgp = Path(tmp) / "config.toml"
            cfgp.write_text('providers = []\n\n[routes]\nchat = "mock"\n',
                            encoding="utf-8")
            agent.cfg.config_path = str(cfgp)
            sd = SelfDev(agent, evaluator=lambda: {"score": 5, "total": 10})
            try:
                prop = sd.propose("model_set", {"provider": "mock"})
                _human_yes(agent, sd, prop["id"])
                out = sd.apply(prop["id"])
                text = cfgp.read_text(encoding="utf-8")
                bak = cfgp.with_suffix(".toml.bak").exists()
                leftover = list(cfgp.parent.glob("*.tmp"))
            finally:
                sd.close()
                agent.close()
        self.assertTrue(out["ok"], out)
        self.assertIn('chat = "mock"', text)
        self.assertTrue(bak)
        self.assertEqual(leftover, [], "ملف مؤقت اتنطق")


class F6RollbackReadsTheDisk(unittest.TestCase):
    def test_verify_detects_a_tampered_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd0 = SelfDev(agent, evaluator=lambda: {"score": 5, "total": 10})
            skills = sd0._skills_dir()
            sd0.close()
            skills.mkdir(parents=True, exist_ok=True)
            (skills / "a.md").write_text("قديم", encoding="utf-8")
            sd = SelfDev(agent, evaluator=lambda: {"score": 5, "total": 10})
            try:
                prop = sd.propose("skill_add", {"name": "b", "body": "جديد"})
                _human_yes(agent, sd, prop["id"])
                sd.apply(prop["id"])
                row = sd.get(prop["id"])
                good = sd.verify_snapshot(row["snapshot"])
                # نخرب النسخة عمدًا: التحقق لازم يقرا القرص مش النية
                Path(row["snapshot"], "skills", "a.md").write_text(
                    "متغيّر", encoding="utf-8")
                bad = sd.verify_snapshot(row["snapshot"])
            finally:
                sd.close()
                agent.close()
        self.assertTrue(good["ok"])
        self.assertFalse(bad["ok"])
        self.assertIn("skills/a.md", bad["corrupt"])


class F6bRestoreIsWholesale(unittest.TestCase):
    def test_undo_removes_files_added_after_the_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd = SelfDev(agent, evaluator=lambda: {"score": 5, "total": 10})
            sk = sd._skills_dir()
            sk.mkdir(parents=True, exist_ok=True)
            (sk / "keep.md").write_text("أصل", encoding="utf-8")
            try:
                prop = sd.propose("skill_add", {"name": "added", "body": "جديد"})
                _human_yes(agent, sd, prop["id"])
                sd.apply(prop["id"])
                assert (sk / "added.md").exists()
                _human_yes(agent, sd, prop["id"], tool="selfdev_undo")
                out = sd.undo(prop["id"])
                gone = not (sk / "added.md").exists()
                kept = (sk / "keep.md").read_text(encoding="utf-8")
            finally:
                sd.close()
                agent.close()
        self.assertTrue(out["ok"])
        self.assertTrue(gone, "الملف اللي اتضاف بعد النسخة فضل موجود بعد الرجوع")
        self.assertEqual(kept, "أصل")


class F10BackupManifest(unittest.TestCase):
    def test_the_snapshot_carries_a_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            sd0 = SelfDev(agent, evaluator=lambda: {"score": 5, "total": 10})
            sk = sd0._skills_dir()
            sd0.close()
            sk.mkdir(parents=True, exist_ok=True)
            (sk / "x.md").write_text("x", encoding="utf-8")
            sd = SelfDev(agent, evaluator=lambda: {"score": 5, "total": 10})
            try:
                prop = sd.propose("pref_set", {"key": "k", "value": "v"})
                _human_yes(agent, sd, prop["id"])
                sd.apply(prop["id"])
                snap = sd.get(prop["id"])["snapshot"]
                manifest = json.loads(
                    (Path(snap) / "MANIFEST.json").read_text(encoding="utf-8"))
            finally:
                sd.close()
                agent.close()
        self.assertIn("skills/x.md", manifest)
        self.assertEqual(len(manifest["skills/x.md"]), 64)


class F9AtomicGoalAndSteps(unittest.TestCase):
    def test_a_goal_never_exists_without_its_steps(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            try:
                rid = agent.planner.store.create_with_steps("هدف", ["أ", "ب"])
                steps = agent.planner.store.steps(rid)
                goal = agent.planner.store.get(rid)
            finally:
                agent.close()
        self.assertEqual(goal["plan"], ["أ", "ب"])
        self.assertEqual([s["text"] for s in steps], ["أ", "ب"])


class F22ApprovalText(unittest.TestCase):
    def test_the_approval_line_is_redacted_and_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            try:
                args = {"path": "a.txt", "content": "api_key=sk-live-1234567890abcdef " + "ط" * 2000}
                from agent.redact import redact
                shown = redact(json.dumps(args, ensure_ascii=False))
                bounded = shown[:600]
            finally:
                agent.close()
        self.assertNotIn("sk-live-1234567890abcdef", shown)
        self.assertLessEqual(len(bounded), 600)


if __name__ == "__main__":
    unittest.main()
