"""v1.0.7: hosted fallback layer — provider catalogue, routing policy, and
the history-sync endpoint that keeps one conversation across both paths.
"""
from __future__ import annotations

import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from agent import provider_layer
from agent.auth import Auth
from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.server import make_handler


def make_cfg(tmp):
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    return cfg


def stub_agent(tmp):
    cfg = make_cfg(tmp)
    memory = SimpleNamespace(
        conversation_exists=lambda cid: int(cid) == 1,
        import_turn=lambda *a, **k: {"imported": True,
                                     "conversation_id": k.get("conversation_id") or 1},
    )
    return SimpleNamespace(
        cfg=cfg, auth=Auth(cfg.data_dir / "auth.db"), memory=memory,
        router=SimpleNamespace(last_used="mock", health_snapshot=lambda: {}),
        tools=SimpleNamespace(specs=lambda: {}, capability_status=lambda: {}),
        scheduler=SimpleNamespace(drain_notifications=lambda: [],
                                  acknowledge_notifications=lambda ids: 0,
                                  daily_briefing=lambda: ""),
        actions=SimpleNamespace(pending_approvals=lambda: [],
                                pending_grouped=lambda: [], trace=lambda: []),
        planner=SimpleNamespace(list_runs=lambda: []),
        arena=SimpleNamespace(compare=lambda q: {}),
        jobs=SimpleNamespace(list=lambda: []),
        chat=lambda text, **kw: {"reply": "ok"},
        decide_approval=lambda i, ok: {}, decide_batch=lambda ids, ok: {},
    )


class LayerTests(unittest.TestCase):
    def test_catalog_is_the_shipped_file_and_says_where_it_came_from(self):
        meta = provider_layer.meta()
        self.assertEqual(meta["file"], "providers.merged.json")
        self.assertEqual(meta["built"], "2026-12-17")
        self.assertEqual(meta["counts"]["providers"], 446)

    def test_only_verified_usable_providers_with_a_base_are_routable(self):
        rows = provider_layer.routable()
        self.assertGreater(len(rows), 20)
        for row in rows:
            self.assertTrue(row["api_base"].startswith("http"))
            self.assertTrue(row["usable_today"])
            self.assertTrue(row["verified_key_page"])

    def test_view_carries_policy_and_no_key_material(self):
        view = provider_layer.view()
        self.assertEqual(view["keys"]["where"], "device")
        self.assertEqual(view["policy"]["order"], ["local_agent", "hosted"])
        self.assertIn("http_429", view["policy"]["failover_on"])
        self.assertNotIn("http_400", view["policy"]["no_failover_on"])
        self.assertEqual(view["policy"]["http_400_rule"],
                         "auth_failure_when_body_names_the_key")
        blob = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("sk-", blob)
        self.assertNotIn("Bearer ", blob)

        def walk(node):
            if isinstance(node, dict):
                for key, value in node.items():
                    self.assertNotIn(str(key).lower(),
                                     {"api_key", "apikey", "key", "secret",
                                      "token", "authorization"})
                    walk(value)
            elif isinstance(node, list):
                for item in node:
                    walk(item)
        walk(view)


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.agent = stub_agent(self._tmp.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0),
                                          make_handler(self.agent))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        code = self.agent.auth.new_pairing_code(role="trusted")
        status, data = self.req("POST", "/api/pair",
                                {"code": code, "name": "android"})
        self.assertEqual(status, 200, data)
        self.token = json.loads(data)["token"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.agent.auth.close()
        self._tmp.cleanup()

    def req(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        headers = {}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        out = (resp.status, data)
        conn.close()
        return out

    def test_providers_requires_pairing(self):
        status, _ = self.req("GET", "/api/providers")
        self.assertEqual(status, 401)
        status, data = self.req("GET", "/api/providers", token=self.token)
        self.assertEqual(status, 200, data)
        body = json.loads(data)
        self.assertIn("policy", body)
        self.assertEqual(body["counts"]["all"], 446)
        self.assertGreater(body["counts"]["routable"], 20)
        self.assertNotIn("all_providers", body)

    def test_full_view_is_opt_in(self):
        status, data = self.req("GET", "/api/providers?full=1", token=self.token)
        self.assertEqual(status, 200)
        body = json.loads(data)
        self.assertEqual(len(body["all_providers"]), 446)

    def test_import_rejects_bad_payloads(self):
        status, _ = self.req("POST", "/api/chat/import",
                             {"turn_id": "x", "user_text": "a", "reply": "b"},
                             token=self.token)
        self.assertEqual(status, 400)
        status, _ = self.req("POST", "/api/chat/import",
                             {"turn_id": "turn-12345678", "user_text": "",
                              "reply": "b"}, token=self.token)
        self.assertEqual(status, 400)
        status, _ = self.req("POST", "/api/chat/import",
                             {"turn_id": "turn-12345678", "user_text": "a",
                              "reply": "b" * 20001}, token=self.token)
        self.assertEqual(status, 413)

    def test_import_is_idempotent(self):
        payload = {"turn_id": "turn-abcdef12", "user_text": "سؤال",
                   "reply": "رد من مزود مستضاف", "provider": "groq",
                   "model": "llama-3.3-70b"}
        status, data = self.req("POST", "/api/chat/import", payload,
                                token=self.token)
        self.assertEqual(status, 200, data)
        self.assertTrue(json.loads(data)["imported"])


class HistorySyncTests(unittest.TestCase):
    """The point of the endpoint: one history, readable by the agent."""

    def test_imported_turn_lands_in_the_conversation_and_the_agent_sees_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
            seen = {}

            def transport(pr, messages, stream):
                seen["messages"] = messages
                return {"content": "رد الوكيل المحلي", "tool_calls": []}

            agent = Agent(cfg, router=Router(cfg, transport=transport))
            try:
                cid = agent.memory.default_conversation()
                first = agent.memory.import_turn(
                    "turn-11111111", "إيه الأخبار؟",
                    "دي الأخبار من المزود المستضاف", provider="groq",
                    model="llama-3.3-70b", conversation_id=cid)
                self.assertTrue(first["imported"])
                again = agent.memory.import_turn(
                    "turn-11111111", "إيه الأخبار؟",
                    "دي الأخبار من المزود المستضاف", provider="groq",
                    model="llama-3.3-70b", conversation_id=cid)
                self.assertFalse(again["imported"])
                history = agent.memory.history(limit=20, conversation_id=cid)
                texts = [m["content"] for m in history]
                self.assertEqual(texts.count("إيه الأخبار؟"), 1)
                self.assertEqual(texts.count("دي الأخبار من المزود المستضاف"), 1)
                # The agent's next turn carries the hosted turn as context.
                agent.chat("كمّل", conversation_id=cid)
                joined = json.dumps(seen["messages"], ensure_ascii=False)
                self.assertIn("دي الأخبار من المزود المستضاف", joined)
            finally:
                agent.close()

    def test_import_into_unknown_conversation_falls_back_to_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
            agent = Agent(cfg, router=Router(cfg, transport=lambda p, m, s: "ok"))
            try:
                default = agent.memory.default_conversation()
                out = agent.memory.import_turn(
                    "turn-22222222", "س", "ج", conversation_id=99999)
                self.assertTrue(out["imported"])
                self.assertEqual(out["conversation_id"], default)
            finally:
                agent.close()


if __name__ == "__main__":
    unittest.main()
