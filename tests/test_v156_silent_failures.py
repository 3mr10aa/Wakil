"""v1.0.56 — الفشل الصامت بقى حاجز أو رسالة، مش سطر بيتبلع.

جرد ٢٣ ديسمبر لقى ١١٣ بلوك `except` بيرجع `pass` في الشجرة. الستة اللي
اتصلحوا هنا هم اللي كانوا بيخلّوا شغل ناقص يبان كامل:

١. فشل إلغاء استئناف الحلقة بعد طلب الموافقة ⇒ وقف (خطر تنفيذ مزدوج).
٢. موافقة على فعل أثره مش مقروء ⇒ ممنوعة.
٣. selfheal بيقول «اتصلح» والملف ما اتكتبش ⇒ الرسالة تفرّق.
٤. رام الجهاز مش مقروءة ⇒ تخطيط آمن، مش توزيع على رقم مش موجود.
٥. `close_frame` بيفشل ⇒ محاولة تانية، والفشل بيتسجل.
٦. سجل الأفعال في حذف الموديلات ⇒ الفشل بيتبلّغ في الرد.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import mkdtemp
from types import SimpleNamespace

from agent import placement


class MemoryThatFails:
    def set_pref(self, *a, **k):
        raise OSError("disk full")

    def close(self):
        pass


class FakeActions:
    def __init__(self, args="{}", tool="write_file"):
        self.row = {"id": 1, "tool": tool, "args": args, "status": "pending",
                    "idem_key": "k1"}

    def get_approval(self, _id):
        return dict(self.row)

    def record_event(self, *a, **k):
        return "k"

    def close(self):
        pass


def make_layer(memory=None, actions=None):
    from agent.config import Config, ProviderCfg
    from agent.loop import Agent
    from agent.mission import MissionLayer, MissionPolicy
    from agent.providers import Router

    root = Path(mkdtemp())
    cfg = Config(data_dir=root / "data", workspace_dirs=[root / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "mock-model")]
    agent = Agent(cfg, router=Router(cfg, transport=lambda *a, **k: "تم"))
    if memory is not None:
        agent.memory = memory
    if actions is not None:
        agent.actions = actions
    layer = MissionLayer(agent, policy=MissionPolicy(max_parallel=1))
    mid = layer.store.create(
        "مهمة", [{"id": "s1", "title": "خطوة", "role": "coder", "depends_on": [],
                  "check": "الأثر موجود"}], {"max_parallel": 1})
    return agent, layer, mid


def run_step_with_approval(layer, mid, approval=1):
    """بنشغّل خطوة والمنفذ بيرجع «محتاجة موافقة» — من غير أي شبكة."""
    from agent import extras
    real = extras.run_subagent
    extras.run_subagent = lambda *a, **k: {"reply": "محتاج موافقة",
                                           "pending_approval": approval}
    try:
        step = layer.store.steps(mid)[0]
        layer._run_step(mid, step)
    finally:
        extras.run_subagent = real


class DoubleExecutionBarrierTests(unittest.TestCase):
    def test_a_failure_to_clear_the_loop_snapshot_stops_the_step(self):
        agent, layer, mid = make_layer(memory=MemoryThatFails())
        try:
            layer._effect_known = lambda _id: True
            run_step_with_approval(layer, mid)
            row = layer.store.steps(mid)[0]
            self.assertEqual(row["status"], "failed", row)
            self.assertIn("مرتين", row["note"])
            self.assertNotEqual(layer.store.get(mid)["status"], "paused_for_approval")
        finally:
            layer.close()
            agent.close()


class EffectKnownTests(unittest.TestCase):
    def test_a_pending_approval_with_unreadable_args_is_refused(self):
        agent, layer, mid = make_layer(actions=FakeActions(args="{not json"))
        try:
            run_step_with_approval(layer, mid)
            row = layer.store.steps(mid)[0]
            self.assertEqual(row["status"], "failed", row)
            self.assertIn("أثر", row["note"])
        finally:
            layer.close()
            agent.close()

    def test_a_readable_effect_passes_the_check(self):
        agent, layer, mid = make_layer(actions=FakeActions(
            args=json.dumps({"path": "x.md", "content": "نص"})))
        try:
            self.assertTrue(layer._effect_known(1))
        finally:
            layer.close()
            agent.close()


class SelfHealMessageTests(unittest.TestCase):
    def test_a_failed_config_write_is_not_reported_as_fixed(self):
        from agent import selfheal

        class Cfg:
            port = 8000
            host = "127.0.0.1"
            data_dir = Path("/tmp")
            config_path = Path("/proc/nope/config.toml")

        real_port = selfheal.next_free_port
        selfheal.next_free_port = lambda host, p: 8123
        try:
            out = selfheal.apply_fix(Cfg(), Path("/tmp"), "port")
        finally:
            selfheal.next_free_port = real_port
        self.assertFalse(out["ok"], out)
        self.assertIn("مش قادر أكتب الإعدادات", out["message"])
        self.assertIn("إعادة التشغيل", out["message"])


class SafePlacementTests(unittest.TestCase):
    def test_unknown_ram_means_a_safe_plan_not_a_guess(self):
        plan, why = placement._try({"block_count": 32, "layer_bytes": 100 * placement.MB},
                                   {"ram_total_mb": None, "ram_free_mb": None,
                                    "vram_free_mb": 8000},
                                   ngl_cap=32, ctx=4096, kv_type="f16", rung="كامل")
        self.assertIsNone(plan, plan)
        self.assertIn("رام", why)

    def test_a_full_plan_with_unknown_ram_lands_on_the_safest_rung(self):
        layout = {"ok": True, "block_count": 32, "layer_bytes": 100 * placement.MB,
                  "total_bytes": 3200 * placement.MB,
                  "meta": {"context_length": 4096}}
        hw = {"ram_total_mb": None, "ram_free_mb": None, "vram_free_mb": 8000,
              "vram_total_mb": 8000, "gpu": "test", "disk_free_mb": 50000,
              "cores": 8}
        p = placement.plan(layout, hw)
        self.assertEqual(p.ngl, 0, p)
        self.assertEqual(p.ctx, 1024, p)
        self.assertIn("مش مقروءة", p.reason)


class FrameCloseTests(unittest.TestCase):
    def test_a_frame_that_fails_to_close_is_recorded_not_swallowed(self):
        class Frames:
            def close_frame(self, *a, **k):
                raise OSError("db locked")

            def close(self):
                pass

        agent, layer, mid = make_layer()
        try:
            agent.frames = Frames()
            layer.store.set_mission(mid, frame_id="f1", status="running")
            layer._close_frame(mid, "done")
            state = layer.store.get(mid)
            self.assertIn("الإطار f1 مفتوح", str(state.get("stop_reason") or ""))
        finally:
            layer.close()
            agent.close()


class CleanupJournalTests(unittest.TestCase):
    def test_a_journal_failure_is_reported_in_the_reply(self):
        from agent import server

        models = Path(mkdtemp())
        (models / "aa-active.gguf").write_bytes(b"a" * 100)   # الشغال (أول ملف)
        (models / "zz-old.gguf").write_bytes(b"x" * 100)

        class Cfg:
            models_dir = str(models)
            cleanup_dirs: list[str] = []

        class Actions:
            def record_event(self, *a, **k):
                raise OSError("journal down")

        agent = SimpleNamespace(actions=Actions())
        code, body = server.cleanup_remove(
            Cfg(), agent, {"paths": [str(models / "zz-old.gguf")],
                           "confirm": "أوافق على حذف الموديلات"})
        self.assertEqual(code, 200, body)
        self.assertTrue(body.get("journal_errors"), body)
        self.assertIn("مش مسجّل", body["reply"])


if __name__ == "__main__":
    unittest.main()


class BlockedPlanTests(unittest.TestCase):
    """الخطة المسدودة معناها رسالة، مش تشغيل بيعلّق الجهاز."""

    def setUp(self):
        from agent import placement
        self.placement = placement
        self.layout = {"ok": True, "block_count": 32,
                       "layer_bytes": 100 * placement.MB,
                       "total_bytes": 3200 * placement.MB,
                       "meta": {"context_length": 4096}}

    def test_unreadable_ram_blocks_the_plan_with_a_message(self):
        hw = {"ram_total_mb": None, "ram_free_mb": None, "vram_free_mb": 0,
              "gpu": "", "disk_free_mb": 50000, "cores": 8}
        p = self.placement.plan(self.layout, hw)
        self.assertTrue(p.blocked, p)
        self.assertIn("مش مقروءة", p.reason)
        self.assertEqual(p.ngl, 0)
        self.assertTrue(p.as_dict()["blocked"])

    def test_a_model_bigger_than_the_machine_says_so(self):
        hw = {"ram_total_mb": 2000, "ram_free_mb": 1900, "vram_free_mb": 0,
              "gpu": "", "disk_free_mb": 50000, "cores": 4}
        p = self.placement.plan(self.layout, hw)
        self.assertTrue(p.blocked, p)
        self.assertIn("مش قادر", p.reason)

    def test_a_machine_that_fits_is_not_blocked(self):
        hw = {"ram_total_mb": 32000, "ram_free_mb": 30000, "vram_free_mb": 0,
              "gpu": "", "disk_free_mb": 50000, "cores": 8}
        p = self.placement.plan(self.layout, hw)
        self.assertFalse(p.blocked, p)

    def test_the_engine_refuses_to_start_on_a_blocked_plan(self):
        from agent import engine_local
        from agent.placement import Plan

        paths = engine_local.EnginePaths(root=Path(mkdtemp()))
        engine = engine_local.EngineServer(paths)
        blocked = Plan(ngl=0, ctx=1024, kv_type="q8_0", threads=1,
                       ram_floor_mb=2048, vram_used_mb=0, ram_used_mb=9000,
                       rung="الحد الأدنى", blocked=True,
                       reason="رام الجهاز مش مقروءة — مش هشغّل")
        engine.plan = blocked
        real_rungs, real_binary, real_model = engine._rungs, engine.binary, engine.model_path
        engine._rungs = lambda: [{"rung": "الحد الأدنى", "ngl": 0, "ctx": 1024,
                                  "kv": "q8_0", "threads": 1}]
        engine.binary = lambda: Path("/bin/true")
        engine.model_path = lambda: Path("/tmp/model.gguf")
        try:
            with self.assertRaises(engine_local.EngineUnavailable) as ctx:
                engine.start()
            self.assertIn("مش مقروءة", str(ctx.exception))
        finally:
            engine._rungs, engine.binary, engine.model_path = real_rungs, real_binary, real_model
