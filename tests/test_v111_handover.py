"""v1.0.11: وكلاء تانيين — خصوصية مرفوضة، عقد مفروض، ونتيجة منسوبة.

H1  نقل حقيقي على HTTP (مش mock) + مسار الفشل.
H2  العقد مفروض: وكيل مايقبلش الإطار والسجل ماياخدش المهمة.
H3  الرفض الخصوصي: مهمة private لوكيل بره الجهاز بتترفض وبتتسجل، ومفيش نداء شبكة.
H4  النتيجة منسوبة: الرد بيقول مين أنتجها وبأي إطار.
H5  وكيل مات في نص التسليم: حالة ظاهرة + استكمال.
"""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent.config import Config, ProviderCfg
from agent.handover import Contract, Handover, contract_from_frame
from agent.loop import Agent
from agent.providers import Router


def _agent(tmp: str) -> Agent:
    cfg = Config(data_dir=Path(tmp) / "data", workspace_dirs=[Path(tmp) / "ws"])
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    return Agent(cfg, router=Router(cfg, transport=lambda *_: "تم"))


class Peer(BaseHTTPRequestHandler):
    """وكيل تاني حقيقي على الشبكة: بيقبل أو يرفض حسب العقد."""

    hits: list = []
    accept = True
    echo_frame = True

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        Peer.hits.append(body)
        # الوكيل بيقبل العقد لو الإصدار معروف والإطار موجود — مش لأن
        # المرسِل كتب عن نفسه إنه مقبول (ده كان العيب).
        if not Peer.accept or not body.get("contract_version") or not body.get("frame_id"):
            payload = {"accepted": False, "code": "contract_rejected"}
            self.send_response(409)
        else:
            fid = body.get("frame_id") if Peer.echo_frame else "other-frame"
            payload = {"accepted": True, "frame_id": fid,
                       "agent": "peer-agent-7", "result": "خلصت المهمة عندي"}
            self.send_response(200)
        raw = json.dumps(payload).encode()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def _serve():
    Peer.hits = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


class GateH1RealTransport(unittest.TestCase):
    def test_a_handover_over_real_http_returns_and_the_failure_path_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            srv, url = _serve()
            try:
                out = ho.send(url, Contract(goal="راجع الملفات", grade="no_train",
                                            frame_id="f-1", ledger=[{"note": "قرأت"}]))
            finally:
                srv.shutdown()
                srv.server_close()   # نقفل المنفذ فعلاً: اتصال مرفوض، مش معلّق
            # مسار الفشل: نفس الوكيل بعد ما وقف
            dead = ho.send(url, Contract(goal="تاني", grade="no_train", frame_id="f-2"))
            rows = ho.list()
            ho.close()
            agent.close()
        self.assertTrue(out["ok"])
        self.assertEqual(out["code"], "returned")
        self.assertFalse(dead["ok"])
        self.assertEqual(dead["code"], "peer_unreachable")
        self.assertTrue(any(r["status"] == "failed" for r in rows))


class GateH2ContractEnforced(unittest.TestCase):
    def test_an_agent_that_does_not_accept_the_contract_does_not_get_the_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            srv, url = _serve()
            Peer.accept = False
            try:
                out = ho.send(url, Contract(goal="مهمة", frame_id="f-3"))
                row = ho.get(out["id"])
            finally:
                Peer.accept = True
                srv.shutdown()
                ho.close()
                agent.close()
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "contract_rejected")
        self.assertEqual(row["status"], "refused")

    def test_a_peer_that_echoes_a_different_frame_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            srv, url = _serve()
            Peer.echo_frame = False
            try:
                out = ho.send(url, Contract(goal="مهمة", frame_id="f-4"))
            finally:
                Peer.echo_frame = True
                srv.shutdown()
                ho.close()
                agent.close()
        self.assertEqual(out["code"], "frame_mismatch")


class GateH3PrivacyRefusal(unittest.TestCase):
    def test_a_private_task_never_reaches_an_off_device_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            Peer.hits = []
            out = ho.send("https://agents.example.com", Contract(
                goal="راجع عقدي الخاص", grade="private", frame_id="f-5"))
            rows = ho.list()
            hits = list(Peer.hits)
            ho.close()
            agent.close()
        self.assertFalse(out["ok"])
        self.assertEqual(out["code"], "privacy_blocked")
        self.assertEqual(rows[0]["status"], "refused")
        self.assertEqual(hits, [], "خرجت محاولة شبكة لمهمة خاصة")

    def test_a_private_task_is_allowed_to_an_agent_on_the_same_machine(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            srv, url = _serve()
            try:
                out = ho.send(url, Contract(goal="مهمة", grade="private",
                                            frame_id="f-6"))
            finally:
                srv.shutdown()
                ho.close()
                agent.close()
        self.assertTrue(out["ok"])


class GateH4Attribution(unittest.TestCase):
    def test_the_answer_says_which_agent_produced_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            srv, url = _serve()
            try:
                out = ho.send(url, Contract(goal="مهمة", frame_id="f-7"))
                row = ho.get(out["id"])
            finally:
                srv.shutdown()
                ho.close()
                agent.close()
        self.assertEqual(out["produced_by"], "peer-agent-7")
        self.assertEqual(row["produced_by"], "peer-agent-7")
        self.assertEqual(row["frame_id"], "f-7")


class GateH5CrashMidHandover(unittest.TestCase):
    def test_a_dead_peer_leaves_a_visible_state_that_can_be_resumed(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            srv, url = _serve()
            Peer.accept = True
            try:
                first = ho.send(url, Contract(goal="مهمة", frame_id="f-8"))
                # الوكيل مات: الحالة بتتعلّم stale وبتفضل ظاهرة
                ho.db.execute("UPDATE handovers SET status='in_progress' WHERE id=?",
                              (first["id"],))
                ho.db.commit()
                stale = ho.mark_stale(first["id"])
                # رجع تاني: استكمال بنفس الإطار
                again = ho.resume(first["id"], transport=lambda u, p: json.dumps(
                    {"accepted": True, "frame_id": "f-8", "agent": "peer-agent-7",
                     "result": "كمّلت"}))
            finally:
                srv.shutdown()
                ho.close()
                agent.close()
        self.assertEqual(stale["status"], "stale")
        self.assertTrue(again["ok"])
        self.assertEqual(again["frame_id"], "f-8")


class FencingTokens(unittest.TestCase):
    """بند ٤٧: مفتاح idempotency ما بيجاوبش «حصل ولا لأ».

    الطلب اللي ماراحش آمن نعيده. الطلب اللي راح والنتيجة مش معروفة بيتحول
    لحالة معلّقة، ومابيتعادش إلا بقرار.
    """

    def test_a_timeout_leaves_the_task_pending_not_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            try:
                def transport(url, payload):
                    raise TimeoutError("read timeout after send")

                out = ho.send("http://127.0.0.1:9", Contract(goal="مهمة",
                                                            frame_id="f-t"),
                              transport=transport)
                row = ho.get(out["id"])
                again = ho.resume(out["id"], transport=lambda u, p: "{}")
            finally:
                ho.close()
                agent.close()
        self.assertEqual(out["code"], "outcome_unknown")
        self.assertEqual(row["status"], "indeterminate")
        self.assertEqual(again["code"], "needs_decision")

    def test_a_refused_connection_is_safe_to_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            try:
                out = ho.send("http://127.0.0.1:1", Contract(goal="مهمة",
                                                            frame_id="f-r"))
                row = ho.get(out["id"])
            finally:
                ho.close()
                agent.close()
        self.assertEqual(out["code"], "peer_unreachable")
        self.assertEqual(row["status"], "failed")

    def test_an_unknown_outcome_can_be_forced_by_the_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            ho = Handover(agent)
            try:
                def dead(url, payload):
                    raise TimeoutError("x")

                out = ho.send("http://127.0.0.1:9", Contract(goal="مهمة",
                                                            frame_id="f-f"),
                              transport=dead)
                forced = ho.resume(out["id"], force=True, transport=lambda u, p:
                                   json.dumps({"accepted": True, "frame_id": "f-f",
                                               "agent": "peer-9", "result": "تم"}))
            finally:
                ho.close()
                agent.close()
        self.assertTrue(forced["ok"])


class ContractFromFrame(unittest.TestCase):
    def test_the_contract_carries_the_frame_not_the_conversation(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = _agent(tmp)
            try:
                fid = agent.frames.open("هدف تجريبي", actor="main")
                agent.frames.append(fid, "قرأت الملفات", actor="worker")
                c = contract_from_frame(agent.frames, fid, "راجع", ["read_file"])
                payload = c.to_payload()
            finally:
                agent.close()
        self.assertEqual(payload["frame_id"], fid)
        self.assertTrue(payload["ledger"])
        self.assertNotIn("messages", payload)
        self.assertNotIn("memory", payload)


if __name__ == "__main__":
    unittest.main()
