"""مسار الموافقة — ٢٣ ديسمبر.

عيبان بإعادة إنتاج:
١. الرد كان بيقول «اتنفذت بعد موافقتك» والفعل فشل (النص: «خطأ أثناء تنفيذ…»)،
   والـHTTP بيرجّع 200، فالموبايل يعرضها نجاح.
٢. فشل متابعة الهدف بعد الموافقة كان مبلوع: الفعل اتنفذ، الحلقة وقفت،
   والمستخدم فاكر إن الهدف كمّل.
"""
import json
import sys
import unittest
from pathlib import Path
from tempfile import mkdtemp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_v142_mission_roles import make_agent  # noqa: E402


def _agent():
    root = Path(mkdtemp())
    provider = lambda p, messages, stream: {"content": "تم", "usage": {}, "tool_calls": []}
    return root, make_agent(root, provider)


class ApprovalTruthTests(unittest.TestCase):
    def test_a_failed_action_is_not_called_executed(self):
        root, agent = _agent()
        try:
            aid = agent.actions.request_approval(
                "idem-f", "run_command", {"command": "echo hi"})
            out = agent.decide_approval(aid, True)
            self.assertTrue(out.get("failed"), "فعل فاشل لازم يتعلم")
            self.assertIn("فشل", out["reply"])
            self.assertNotIn("اتنفذت بعد موافقتك", out["reply"])
        finally:
            agent.close()

    def test_a_successful_action_still_says_executed(self):
        root, agent = _agent()
        try:
            aid = agent.actions.request_approval(
                "idem-ok", "write_file", {"path": "out.txt", "content": "hi"})
            out = agent.decide_approval(aid, True)
            self.assertNotIn("failed", out, "النجاح مايزودش حقول على العقد")
            self.assertIn("اتنفذت بعد موافقتك", out["reply"])
            self.assertTrue((root / "ws" / "out.txt").exists())
        finally:
            agent.close()

    def test_a_failed_follow_up_is_said_out_loud(self):
        root, agent = _agent()
        try:
            aid = agent.actions.request_approval(
                "idem-r", "write_file", {"path": "out2.txt", "content": "hi"})
            agent.memory.set_pref(f"resume:{aid}",
                                  json.dumps({"task": "chat", "conversation_id": None}))

            def boom(*a, **k):
                raise RuntimeError("المزوّد وقع")

            agent.chat = boom
            out = agent.decide_approval(aid, True)
            self.assertNotIn("failed", out, "الفعل نفسه نجح")
            self.assertFalse(out.get("resumed"))
            self.assertIn("ما قدرتش أكمّل الهدف", out["reply"])
            self.assertIn("RuntimeError", out["reply"])
            # الـresume بيفضل مكانه عشان المحاولة التانية تبقى ممكنة
            self.assertTrue(agent.memory.get_pref(f"resume:{aid}", ""))
        finally:
            agent.close()

    def test_a_good_follow_up_clears_the_resume_and_says_resumed(self):
        root, agent = _agent()
        try:
            aid = agent.actions.request_approval(
                "idem-g", "write_file", {"path": "out3.txt", "content": "hi"})
            agent.memory.set_pref(f"resume:{aid}",
                                  json.dumps({"task": "chat", "conversation_id": None}))
            agent.chat = lambda *a, **k: {"reply": "كمّلت الهدف", "trace": []}
            out = agent.decide_approval(aid, True)
            self.assertTrue(out.get("resumed"))
            self.assertIn("كمّلت الهدف", out["reply"])
            self.assertFalse(agent.memory.get_pref(f"resume:{aid}", ""),
                             "بعد نجاح المتابعة مفيش داعي لإعادة")
        finally:
            agent.close()


if __name__ == "__main__":
    unittest.main()


class ApprovalHttpStatusTests(unittest.TestCase):
    """الموبايل بيقرا كود HTTP: فعل فاشل ماينفعش يرجع 200."""

    def _serve(self, agent):
        import http.client
        import threading
        from agent.server import make_handler
        from http.server import ThreadingHTTPServer

        handler = make_handler(agent, None)
        handler._principal = lambda self: {"device_id": 1, "role": "owner",
                                           "name": "test"}
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1], http.client

    def test_a_failed_approval_returns_a_failure_code(self):
        root, agent = _agent()
        self.addCleanup(agent.close)
        aid = agent.actions.request_approval("idem-h", "run_command",
                                            {"command": "echo hi"})
        port, http_client = self._serve(agent)
        conn = http_client.HTTPConnection("127.0.0.1", port, timeout=10)
        body = json.dumps({"id": aid, "approved": True})
        conn.request("POST", "/api/approve", body,
                     {"Content-Type": "application/json",
                      "Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        payload = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(resp.status, 409, payload)
        self.assertIn("error", payload)

    def test_a_successful_approval_returns_200(self):
        root, agent = _agent()
        self.addCleanup(agent.close)
        aid = agent.actions.request_approval("idem-s", "write_file",
                                            {"path": "z.txt", "content": "hi"})
        port, http_client = self._serve(agent)
        conn = http_client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("POST", "/api/approve",
                     json.dumps({"id": aid, "approved": True}),
                     {"Content-Type": "application/json",
                      "Host": f"127.0.0.1:{port}"})
        resp = conn.getresponse()
        payload = json.loads(resp.read().decode("utf-8"))
        self.assertEqual(resp.status, 200, payload)
        self.assertIn("اتنفذت بعد موافقتك", payload["reply"])
