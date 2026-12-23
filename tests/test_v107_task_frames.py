"""v1.0.7: the shared task frame carried between agents.

Amr's rule (20 Dec 18:49): every agent knows the goal, what the agent before it
did, and where to continue. These tests prove the frame is a record, not text.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import http.client
import json
import threading
from http.server import ThreadingHTTPServer

from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.server import make_handler
from agent.task_frames import FrameError, TaskFrames


class FrameStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.frames = TaskFrames(Path(self._tmp.name) / "frames.db")

    def tearDown(self):
        self.frames.close()
        self._tmp.cleanup()

    def test_open_requires_a_goal_and_starts_with_a_plan_event(self):
        with self.assertRaises(FrameError):
            self.frames.open("  ")
        fid = self.frames.open("انشر المقال على الموقع")
        frame = self.frames.get(fid)
        self.assertEqual(frame["status"], "open")
        self.assertEqual(len(frame["events"]), 1)
        self.assertEqual(frame["events"][0]["kind"], "plan")

    def test_events_are_append_only_and_numbered(self):
        fid = self.frames.open("مهمة")
        self.assertEqual(self.frames.append(fid, "خطوة أولى", actor="a1"), 2)
        self.assertEqual(self.frames.append(fid, "خطوة تانية", actor="a2"), 3)
        events = self.frames.get(fid)["events"]
        self.assertEqual([e["seq"] for e in events], [1, 2, 3])
        self.assertEqual([e["actor"] for e in events[1:]], ["a1", "a2"])

    def test_unknown_frame_is_refused(self):
        with self.assertRaises(FrameError):
            self.frames.append("fr_ffffffffffffffff", "x")

    def test_render_carries_goal_steps_and_where_to_continue(self):
        fid = self.frames.open("جيب آخر الأخبار وابعتهم")
        self.frames.append(fid, "بحثت ولقيت ٣ مصادر", actor="agent-1",
                           kind="tool", evidence="https://x.test/a")
        brief = self.frames.render(fid)
        self.assertIn("جيب آخر الأخبار وابعتهم", brief)
        self.assertIn("بحثت ولقيت ٣ مصادر", brief)
        self.assertIn("agent-1", brief)
        self.assertIn("https://x.test/a", brief)
        self.assertIn("نقطة الاستكمال", brief)

    def test_long_frames_stay_bounded(self):
        fid = self.frames.open("مهمة طويلة")
        for i in range(40):
            self.frames.append(fid, f"خطوة رقم {i} " + "ك" * 300, actor="a")
        brief = self.frames.render(fid, full_events=5)
        self.assertLess(len(brief), 12000)
        self.assertIn("ملخص أقدم", brief)

    def test_close_marks_the_frame_and_logs_it(self):
        fid = self.frames.open("مهمة")
        self.frames.close_frame(fid, "done", actor="agent-9")
        frame = self.frames.get(fid)
        self.assertEqual(frame["status"], "done")
        self.assertEqual(frame["events"][-1]["kind"], "result")


class AgentFrameTests(unittest.TestCase):
    def _agent(self, tmp, replies):
        cfg = Config(data_dir=Path(tmp) / "data",
                     workspace_dirs=[Path(tmp) / "ws"])
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
        cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
        it = iter(replies)
        return Agent(cfg, router=Router(cfg, transport=lambda p, m, s: next(it)))

    def test_second_agent_receives_what_the_first_one_did(self):
        with tempfile.TemporaryDirectory() as tmp:
            seen = []

            def transport(pr, messages, stream):
                seen.append(messages)
                if len(seen) == 1:
                    return {"content": "", "tool_calls": [{
                        "id": "c1", "type": "function",
                        "function": {"name": "calculator",
                                     "arguments": "{\"expression\": \"2+2\"}"}}]}
                return {"content": "تم", "tool_calls": []}

            cfg = Config(data_dir=Path(tmp) / "data",
                         workspace_dirs=[Path(tmp) / "ws"])
            cfg.data_dir.mkdir(parents=True, exist_ok=True)
            cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
            cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
            agent = Agent(cfg, router=Router(cfg, transport=transport))
            try:
                fid = agent.frames.open("احسب ٢+٢")
                agent.chat("احسب ٢+٢", frame_id=fid)
                events = agent.frames.get(fid)["events"]
                self.assertTrue(any(e["kind"] == "tool" and "calculator" in e["summary"]
                                    for e in events))
                # a second agent, same frame, gets the first agent's step
                agent.frames.append(fid, "خلّص الحساب", actor="agent-1",
                                    kind="handoff")
                seen.clear()
                agent.chat("كمّل", frame_id=fid)
                # الإطار بيتحط في رسالة النظام الديناميكية، مش الأولى.
                system = "\n".join(str(m.get("content", ""))
                                   for m in seen[-1] if m.get("role") == "system")
                self.assertIn("إطار مهمة مشترك", system)
                self.assertIn("احسب ٢+٢", system)
                self.assertIn("خلّص الحساب", system)
            finally:
                agent.close()

    def test_bad_frame_id_does_not_break_the_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = self._agent(tmp, [{"content": "أهلاً", "tool_calls": []}])
            try:
                out = agent.chat("سلام", frame_id="fr_ffffffffffffffff")
                self.assertEqual(out["reply"], "أهلاً")
            finally:
                agent.close()


class FrameRouteTests(unittest.TestCase):
    """End to end over HTTP: open, append, read the brief, chat inside it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.seen = []
        self.replies = [{"content": "تم", "tool_calls": []}] * 5

        def transport(pr, messages, stream):
            self.seen.append(messages)
            return self.replies.pop(0) if self.replies else {
                "content": "تم", "tool_calls": []}

        cfg = Config(data_dir=Path(self._tmp.name) / "data",
                     workspace_dirs=[Path(self._tmp.name) / "ws"])
        cfg.data_dir.mkdir(parents=True, exist_ok=True)
        cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
        cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
        self.agent = Agent(cfg, router=Router(cfg, transport=transport))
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
        self.agent.close()
        self._tmp.cleanup()

    def req(self, method, path, body=None, token=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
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
        conn.close()
        return resp.status, data

    def test_open_append_read_and_chat_inside_the_frame(self):
        status, _ = self.req("GET", "/api/frames")
        self.assertEqual(status, 401)
        status, data = self.req("POST", "/api/frames",
                                {"goal": "انشر المقال", "actor": "planner"},
                                token=self.token)
        self.assertEqual(status, 201, data)
        fid = json.loads(data)["frame_id"]
        self.assertTrue(fid.startswith("fr_"))
        status, data = self.req("POST", "/api/frames/append",
                                {"frame_id": fid, "summary": "جبت المقال",
                                 "actor": "agent-1", "kind": "step",
                                 "evidence": "https://x.test/a"},
                                token=self.token)
        self.assertEqual(status, 200, data)
        self.assertEqual(json.loads(data)["seq"], 2)
        status, data = self.req("GET", f"/api/frames/{fid}", token=self.token)
        self.assertEqual(status, 200, data)
        body = json.loads(data)
        self.assertIn("جبت المقال", body["brief"])
        self.assertIn("https://x.test/a", body["brief"])
        self.assertEqual(len(body["frame"]["events"]), 2)
        # a chat turn inside the frame carries the brief to the model
        status, data = self.req("POST", "/api/chat",
                                {"message": "كمّل", "frame_id": fid},
                                token=self.token)
        self.assertEqual(status, 200, data)
        # الإطار في رسالة النظام الديناميكية، مش الأولى.
        system = "\n".join(str(m.get("content", ""))
                           for m in self.seen[-1] if m.get("role") == "system")
        self.assertIn("إطار مهمة مشترك", system)
        self.assertIn("جبت المقال", system)
        status, data = self.req("GET", "/api/frames", token=self.token)
        self.assertEqual(status, 200)
        self.assertIn(fid, [f["id"] for f in json.loads(data)["frames"]])

    def test_append_to_unknown_frame_is_404_and_bad_goal_is_400(self):
        status, data = self.req("POST", "/api/frames/append",
                                {"frame_id": "fr_ffffffffffffffff",
                                 "summary": "x"}, token=self.token)
        self.assertEqual(status, 404, data)
        status, _ = self.req("POST", "/api/frames", {"goal": "  "},
                             token=self.token)
        self.assertEqual(status, 400)
        status, _ = self.req("GET", "/api/frames/fr_ffffffffffffffff",
                             token=self.token)
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
