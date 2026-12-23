"""v1.0.8: the route ladder chooses a rung, and a rung that fails is named.

These pin the decisions that make failover safe rather than merely present:
privacy is enforced per content grade, an unknown health state is not a
healthy one, a bad request is not a route failure, and the floor always has
words to say.
"""
from __future__ import annotations

import unittest

from agent.routes import (
    R1, R2, R3, R4,
    Availability, Decision, HealthCache,
    classify_failure, describe, failure_action, failure_line, next_after, select,
)


class _Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def _av(**kw) -> Availability:
    base = dict(local_model=False, lan_host=False, online=False, our_host=False,
                provider_key=False, provider="groq")
    base.update(kw)
    return Availability(**base)


class PrivateContent(unittest.TestCase):
    def test_private_never_leaves_the_machine(self):
        h = HealthCache()
        dec = select(_av(local_model=True, lan_host=True, online=True, provider_key=True), h, "private")
        self.assertEqual(dec.rung, R1)
        self.assertFalse(dec.floor)

    def test_private_without_local_model_is_the_floor_not_a_leak(self):
        h = HealthCache()
        dec = select(_av(lan_host=True, online=True, our_host=True, provider_key=True), h, "private")
        self.assertTrue(dec.floor)
        self.assertEqual(dec.rung, "")
        blocked = {r for r, _ in dec.blocked}
        self.assertEqual(blocked, {R1, R2, R3, R4})
        self.assertEqual({c for _, c in dec.blocked}, {"r1_no_model", "privacy_blocked"})

    def test_forced_rung_does_not_bypass_privacy(self):
        h = HealthCache()
        dec = select(_av(online=True, provider_key=True), h, "private", force=R4)
        self.assertTrue(dec.floor)


class Grades(unittest.TestCase):
    def test_no_train_may_use_our_hosts(self):
        h = HealthCache()
        dec = select(_av(local_model=True, lan_host=True), h, "no_train")
        self.assertEqual(dec.rung, R1)

    def test_no_train_falls_to_lan_host_when_no_local_model(self):
        h = HealthCache()
        dec = select(_av(lan_host=True), h, "no_train")
        self.assertEqual(dec.rung, R2)

    def test_training_provider_refuses_private_content(self):
        h = HealthCache()
        dec = select(_av(online=True, provider_key=True, provider="kilo"), h, "no_train")
        self.assertTrue(dec.floor)
        self.assertIn("r4_training_forbidden", [c for _, c in dec.blocked])

    def test_training_provider_accepts_public_content(self):
        h = HealthCache()
        dec = select(_av(online=True, provider_key=True, provider="kilo"), h, "public")
        self.assertEqual(dec.rung, R4)

    def test_public_content_reaches_a_provider(self):
        h = HealthCache()
        dec = select(_av(online=True, provider_key=True), h, "public")
        self.assertEqual(dec.rung, R4)
        # ومضيفنا متاح: R3 قبل R4
        dec = select(_av(online=True, our_host=True, provider_key=True), h, "public")
        self.assertEqual(dec.rung, R3)


class Health(unittest.TestCase):
    def test_fresh_failure_skips_the_rung(self):
        clock = _Clock()
        h = HealthCache(clock=clock)
        h.record(R2, False, "r2_unreachable")
        dec = select(_av(local_model=True, lan_host=True, online=True), h, "no_train")
        self.assertEqual(dec.rung, R1)
        dec = select(_av(lan_host=True, online=True, our_host=True), h, "no_train")
        self.assertEqual(dec.rung, R3)

    def test_stale_failure_is_tried_again(self):
        clock = _Clock()
        h = HealthCache(clock=clock)
        h.record(R2, False, "r2_unreachable")
        clock.t += 10_000
        dec = select(_av(lan_host=True), h, "no_train")
        self.assertEqual(dec.rung, R2)

    def test_unknown_health_is_not_healthy_and_not_blocking(self):
        h = HealthCache()
        self.assertIsNone(h.usable(R2))
        dec = select(_av(lan_host=True), h, "no_train")
        self.assertEqual(dec.rung, R2)

    def test_cert_mismatch_stops_the_ladder(self):
        h = HealthCache()
        h.record(R2, False, "r2_cert_mismatch")
        dec = select(_av(local_model=False, lan_host=True, online=True), h, "no_train")
        self.assertEqual(next_after("r2_cert_mismatch", dec), "stop")


class Failures(unittest.TestCase):
    def test_bad_request_is_not_a_route_failure(self):
        self.assertEqual(classify_failure(R4, status=413), "r4_bad_request")
        self.assertEqual(failure_action("r4_bad_request"), "stop")
        self.assertEqual(classify_failure(R4, status=415), "r4_bad_request")

    def test_rate_limit_moves_on(self):
        self.assertEqual(classify_failure(R4, status=429), "r4_cooldown")
        self.assertEqual(failure_action("r4_cooldown"), "next")

    def test_next_after_walks_down_the_ladder(self):
        dec = Decision(rung=R1)
        self.assertEqual(next_after("r1_no_model", dec), R2)
        dec = Decision(rung=R4)
        self.assertEqual(next_after("r4_cooldown", dec), "floor")

    def test_unknown_code_is_not_given_a_pretend_line(self):
        self.assertIn("unknown_code", failure_line("unknown_code"))
        self.assertEqual(failure_action("unknown_code"), "floor")

    def test_floor_has_words_and_names_every_route(self):
        h = HealthCache()
        dec = select(_av(), h, "public")
        self.assertTrue(dec.floor)
        line = dec.line()
        self.assertTrue(line)
        for word in ("مفيش", "جهازك", "إنترنت", "مفتاح"):
            self.assertIn(word, line)

    def test_result_shape_carries_the_route(self):
        h = HealthCache()
        dec = select(_av(local_model=True), h, "private")
        out = dec.as_result(target="engine", model="qwen2.5:3b")
        self.assertEqual(out["rung"], R1)
        self.assertEqual(out["model"], "qwen2.5:3b")
        self.assertFalse(out["floor"])
        self.assertIn("reason_code", out)

    def test_describe_lists_each_blocked_route_with_its_line(self):
        h = HealthCache()
        dec = select(_av(), h, "public")
        d = describe(dec)
        self.assertTrue(d["floor"])
        self.assertEqual(len(d["blocked"]), 4)
        self.assertTrue(all(item["line"] for item in d["blocked"]))


if __name__ == "__main__":
    unittest.main()


class LadderClassification(unittest.TestCase):
    """التصنيف من عنوان المزود، لا من اسمه، ولا من جدول يُصان باليد."""

    def _cfg(self, rows, our_hosts=(), grade="no_train"):
        from types import SimpleNamespace
        provs = [SimpleNamespace(name=n, base_url=u, api_key_env=e)
                 for n, u, e in rows]
        return SimpleNamespace(providers=provs, our_hosts=list(our_hosts),
                               content_grade=grade)

    def test_rungs_come_from_the_address(self):
        from agent.routes import Ladder
        lad = Ladder(self._cfg([
            ("engine", "http://127.0.0.1:11435", ""),
            ("desk", "http://192.168.1.10:8765", ""),
            ("ours", "https://wakil.example.com", ""),
            ("groq", "https://api.groq.com/openai/v1", "GROQ_KEY"),
        ], our_hosts=["wakil.example.com"]))
        self.assertEqual(lad.rung_of(lad.cfg.providers[0]), R1)
        self.assertEqual(lad.rung_of(lad.cfg.providers[1]), R2)
        self.assertEqual(lad.rung_of(lad.cfg.providers[2]), R3)
        self.assertEqual(lad.rung_of(lad.cfg.providers[3]), R4)

    def test_a_training_provider_is_not_offered_for_no_train(self):
        from agent.routes import Ladder
        lad = Ladder(self._cfg([("kilo", "https://api.kilo.ai/v1", "")]))
        self.assertEqual(lad.provider_names(R4, "no_train"), set())
        self.assertEqual(lad.provider_names(R4, "public"), {"kilo"})

    def test_offline_after_a_network_failure_takes_the_floor(self):
        from agent.routes import Ladder
        lad = Ladder(self._cfg([("groq", "https://api.groq.com/openai/v1", "")]))
        dec = lad.choose("public")
        self.assertEqual(dec.rung, R4)
        lad.record(R4, False, "r3_offline")
        dec = lad.choose("public")
        self.assertTrue(dec.floor)

    def test_local_engine_answers_when_the_network_is_gone(self):
        from agent.routes import Ladder
        lad = Ladder(self._cfg([("engine", "http://127.0.0.1:11435", ""),
                                ("groq", "https://api.groq.com/openai/v1", "")]))
        lad.offline = True
        dec = lad.choose("private")
        self.assertEqual(dec.rung, R1)
        self.assertFalse(dec.floor)


class FloorInTheLoop(unittest.TestCase):
    """الأرضية رد، مش استثناء: التطبيق بيردّ بكلام حتى لو مفيش طريق."""

    def test_floor_returns_a_reply_not_an_exception(self):
        import tempfile
        from pathlib import Path
        from agent.config import Config
        from agent.loop import Agent

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config()
            cfg.data_dir = Path(tmp)
            cfg.workspace_dirs = [Path(tmp)]
            cfg.providers = []          # مفيش أي طريق
            cfg.content_grade = "no_train"
            agent = Agent(cfg)
            try:
                out = agent.chat("أهلاً")
            finally:
                agent.close()
        self.assertTrue(out["reply"])
        self.assertTrue(out.get("floor"))
        self.assertEqual(out["route"]["rung"], "floor")
        self.assertTrue(out["blocked"])
        for item in out["blocked"]:
            self.assertTrue(item["code"])


class EndToEndThroughTheLadder(unittest.TestCase):
    """محادثة كاملة تمر من السُّلَّم إلى المزود وترجع بسطرها."""

    def test_a_local_engine_answers_and_the_route_says_so(self):
        import tempfile
        from pathlib import Path
        from agent.config import Config, ProviderCfg
        from agent.loop import Agent
        from agent.providers import Router

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Config()
            cfg.data_dir = Path(tmp)
            cfg.workspace_dirs = [Path(tmp)]
            cfg.providers = [ProviderCfg(name="engine",
                                         base_url="http://127.0.0.1:11435",
                                         model="qwen2.5:3b", kind="ollama")]
            cfg.content_grade = "private"
            seen = {}

            def transport(pr, messages, stream):
                seen["provider"] = pr.name
                return "أهلاً بيك"

            agent = Agent(cfg, router=Router(cfg, transport=transport))
            try:
                out = agent.chat("أهلاً")
            finally:
                agent.close()

        self.assertEqual(out["reply"], "أهلاً بيك")
        self.assertEqual(seen["provider"], "engine")
        self.assertEqual(out["route"]["rung"], R1)
        self.assertFalse(out["route"]["floor"])
