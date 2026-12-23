"""v1.0.7: the attachment path behind the phone's plus control.

Covers the upload route (type and size limits, filename safety, auth, storage
inside the app data folder), the chat hand-off, and that the agent can really
open what it was sent with its own tools.
"""
from __future__ import annotations

import base64
import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from agent import attachments as A
from agent.auth import Auth
from agent.config import Config, ProviderCfg
from agent.loop import Agent
from agent.providers import Router
from agent.server import make_handler

PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 64)
PDF = b"%PDF-1.4\n" + b"x" * 200 + b"\n%%EOF\n"


def make_cfg(tmp, **over):
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    for key, value in over.items():
        setattr(cfg, key, value)
    return cfg


def stub_agent(tmp, **over):
    cfg = make_cfg(tmp, **over)
    seen = {}

    def chat(text, task="chat", **kw):
        seen["text"] = text
        seen["image"] = kw.get("image_data_url")
        return {"reply": "أهلاً", "conversation_id": kw.get("conversation_id") or 1}

    agent = SimpleNamespace(
        cfg=cfg,
        auth=Auth(cfg.data_dir / "auth.db"),
        router=SimpleNamespace(last_used="mock", health_snapshot=lambda: {}),
        tools=SimpleNamespace(specs=lambda: {}, capability_status=lambda: {}),
        memory=SimpleNamespace(due_reminders=lambda: [],
                               list_conversations=lambda: [],
                               create_conversation=lambda title="x": 1,
                               delete_conversation=lambda cid: True,
                               all_facts=lambda: [], contradictions=lambda: [],
                               list_tasks=lambda: []),
        scheduler=SimpleNamespace(drain_notifications=lambda: [],
                                  acknowledge_notifications=lambda ids: len(ids),
                                  daily_briefing=lambda: "briefing"),
        actions=SimpleNamespace(pending_approvals=lambda: [],
                                pending_grouped=lambda: [], trace=lambda: []),
        planner=SimpleNamespace(list_runs=lambda: [],
                                run_goal=lambda goal: {"reply": "goal"},
                                resume_goal=lambda run_id: {"reply": "resumed"}),
        arena=SimpleNamespace(compare=lambda q: {"reply": "arena"}),
        jobs=SimpleNamespace(list=lambda: []),
        chat=chat,
        decide_approval=lambda i, ok: {"reply": "decided"},
        decide_batch=lambda ids, ok: {"reply": "batch"},
    )
    return agent, seen


class UploadCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.agent, self.seen = stub_agent(self._tmp.name)
        self.cfg = self.agent.cfg
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.agent))
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.token = self._pair("trusted")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.agent.auth.close()
        self._tmp.cleanup()

    def _pair(self, role):
        code = self.agent.auth.new_pairing_code(role=role)
        status, _, data = self.req("POST", "/api/pair",
                                   json.dumps({"code": code, "name": "android"}).encode(),
                                   {"Content-Type": "application/json"})
        self.assertEqual(status, 200, data)
        return json.loads(data)["token"]

    def req(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        hdrs = dict(headers or {})
        payload = body
        if body is not None:
            payload = body.encode() if isinstance(body, str) else body
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        out = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return out

    def upload(self, blob, name="report.pdf", mime="application/pdf", token=None):
        # A real client percent-encodes UTF-8 names: HTTP headers are latin-1.
        from urllib.parse import quote
        return self.req("POST", "/api/attachments", blob,
                        {"Content-Type": mime,
                         "X-Filename": quote(name, safe=""),
                         "Authorization": f"Bearer {token or self.token}"})


class StoreTests(UploadCase):
    def test_upload_stores_inside_data_folder_and_returns_metadata(self):
        status, _, data = self.upload(PDF, "تقرير.pdf", "application/pdf")
        self.assertEqual(status, 201, data)
        meta = json.loads(data)
        self.assertTrue(A.ID_RE.match(meta["id"]))
        self.assertEqual(meta["name"], "تقرير.pdf")
        self.assertEqual(meta["mime"], "application/pdf")
        self.assertEqual(meta["size"], len(PDF))
        self.assertEqual(len(meta["sha256"]), 64)
        stored = Path(meta["path"])
        self.assertTrue(stored.is_file())
        self.assertEqual(stored.read_bytes(), PDF)
        root = (self.cfg.data_dir / "attachments").resolve()
        self.assertIn(root, stored.resolve().parents)

    def test_filename_is_stripped_to_a_bare_name(self):
        status, _, data = self.upload(PDF, "../../etc/passwd", "application/pdf")
        self.assertEqual(status, 201, data)
        meta = json.loads(data)
        self.assertEqual(meta["name"], "passwd")
        root = (self.cfg.data_dir / "attachments").resolve()
        self.assertIn(root, Path(meta["path"]).resolve().parents)

    def test_percent_encoded_arabic_name_is_decoded(self):
        # upload() percent-encodes, exactly like a real client must.
        status, _, data = self.upload(PDF, "تقرير.pdf", "application/pdf")
        self.assertEqual(status, 201, data)
        self.assertEqual(json.loads(data)["name"], "تقرير.pdf")

    def test_oversize_is_refused_before_writing(self):
        self.cfg.max_attachment_bytes = 4096
        status, _, data = self.upload(b"%PDF-" + b"x" * 5000, "big.pdf")
        self.assertEqual(status, 413, data)
        files = list((self.cfg.data_dir / "attachments").rglob("*"))
        self.assertFalse([f for f in files if f.is_file() and f.name != "index.jsonl"])

    def test_disallowed_type_is_refused(self):
        status, _, data = self.upload(b"<html>x</html>", "page.html", "text/html")
        self.assertEqual(status, 415, data)
        self.assertIn("مش مسموح", json.loads(data)["error"])

    def test_type_must_match_content(self):
        status, _, data = self.upload(b"not really a png", "x.png", "image/png")
        self.assertEqual(status, 415, data)
        status, _, data = self.upload(b"plain text", "notes.txt", "text/plain")
        self.assertEqual(status, 201, data)

    def test_empty_body_is_refused(self):
        status, _, _ = self.upload(b"", "x.pdf", "application/pdf")
        self.assertEqual(status, 400)

    def test_requires_pairing_and_trusted_role(self):
        status, _, data = self.req("POST", "/api/attachments", PDF,
                                   {"Content-Type": "application/pdf",
                                    "X-Filename": "x.pdf"})
        self.assertEqual(status, 401, data)
        readonly = self._pair("readonly")
        status, _, data = self.upload(PDF, "x.pdf", token=readonly)
        self.assertEqual(status, 403, data)

    def test_json_guard_does_not_apply_to_upload_but_does_to_chat(self):
        status, _, _ = self.upload(PDF, "x.pdf")
        self.assertEqual(status, 201)
        status, _, data = self.req("POST", "/api/chat", PDF,
                                   {"Content-Type": "application/pdf",
                                    "Authorization": f"Bearer {self.token}"})
        self.assertEqual(status, 415, data)


class ChatHandoffTests(UploadCase):
    def test_chat_receives_attachment_note_with_usable_path(self):
        _, _, data = self.upload(PDF, "تقرير.pdf", "application/pdf")
        meta = json.loads(data)
        status, _, body = self.req(
            "POST", "/api/chat",
            json.dumps({"message": "لخص الملف", "attachments": [meta["id"]]}),
            {"Content-Type": "application/json",
             "Authorization": f"Bearer {self.token}"})
        self.assertEqual(status, 200, body)
        text = self.seen["text"]
        self.assertIn("لخص الملف", text)
        self.assertIn("تقرير.pdf", text)
        self.assertIn(meta["path"], text)
        self.assertIn("read_file", text)

    def test_chat_accepts_attachment_only_message(self):
        _, _, data = self.upload(PDF, "a.pdf", "application/pdf")
        meta = json.loads(data)
        status, _, body = self.req(
            "POST", "/api/chat",
            json.dumps({"attachments": [{"id": meta["id"]}]}),
            {"Content-Type": "application/json",
             "Authorization": f"Bearer {self.token}"})
        self.assertEqual(status, 200, body)
        self.assertIn("a.pdf", self.seen["text"])

    def test_image_attachment_reaches_the_model_as_image_data(self):
        _, _, data = self.upload(PNG, "صورة.png", "image/png")
        meta = json.loads(data)
        status, _, _ = self.req(
            "POST", "/api/chat",
            json.dumps({"message": "شوف الصورة", "attachments": [meta["id"]]}),
            {"Content-Type": "application/json",
             "Authorization": f"Bearer {self.token}"})
        self.assertEqual(status, 200)
        self.assertTrue(str(self.seen["image"]).startswith("data:image/png;base64,"))
        decoded = base64.b64decode(self.seen["image"].split(",", 1)[1])
        self.assertEqual(decoded, PNG)

    def test_unknown_id_is_reported_not_ignored(self):
        status, _, _ = self.req(
            "POST", "/api/chat",
            json.dumps({"message": "x", "attachments": ["att_0000000000000000"]}),
            {"Content-Type": "application/json",
             "Authorization": f"Bearer {self.token}"})
        self.assertEqual(status, 200)
        self.assertIn("مرفق غير موجود", self.seen["text"])

    def test_empty_message_without_attachments_still_refused(self):
        status, _, data = self.req(
            "POST", "/api/chat", json.dumps({"message": "  "}),
            {"Content-Type": "application/json",
             "Authorization": f"Bearer {self.token}"})
        self.assertEqual(status, 400, data)


class EndToEndTests(unittest.TestCase):
    """Upload over HTTP -> chat -> the agent opens the file with read_file."""

    def test_upload_then_agent_opens_it_in_the_same_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
            replies = iter([
                {"content": "", "tool_calls": [{
                    "id": "call_1", "type": "function",
                    "function": {"name": "read_file",
                                 "arguments": "{}"}}]},
                {"content": "الملف فيه سطرين.", "tool_calls": []},
            ])
            calls = []

            def transport(pr, messages, stream):
                calls.append(messages)
                reply = next(replies)
                if reply.get("tool_calls") and len(calls) == 1:
                    # The model can only know the path from the note it got.
                    note = json.dumps(messages, ensure_ascii=False)
                    import re as _re
                    m = _re.search(r"(/[^\s\"]*att_[0-9a-f]{16}-notes\.txt)", note)
                    reply["tool_calls"][0]["function"]["arguments"] = json.dumps(
                        {"path": m.group(1)} if m else {})
                return reply

            agent = Agent(cfg, router=Router(cfg, transport=transport))
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(agent))
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def req(method, path, body=None, headers=None):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                    conn.request(method, path, body=body, headers=headers or {})
                    resp = conn.getresponse()
                    data = resp.read()
                    conn.close()
                    return resp.status, data

                code = agent.auth.new_pairing_code(role="trusted")
                status, data = req("POST", "/api/pair",
                                   json.dumps({"code": code, "name": "android"}).encode(),
                                   {"Content-Type": "application/json"})
                self.assertEqual(status, 200, data)
                token = json.loads(data)["token"]
                auth = {"Authorization": f"Bearer {token}"}
                status, data = req(
                    "POST", "/api/attachments",
                    "سطر أول\nسطر تاني\n".encode("utf-8"),
                    {**auth, "Content-Type": "text/plain",
                     "X-Filename": "notes.txt"})
                self.assertEqual(status, 201, data)
                att = json.loads(data)
                status, data = req(
                    "POST", "/api/chat",
                    json.dumps({"message": "لخص الملف",
                                "attachments": [att["id"]]}).encode(),
                    {**auth, "Content-Type": "application/json"})
                self.assertEqual(status, 200, data)
                out = json.loads(data)
                self.assertIn("سطرين", out["reply"])
                used = [t for t in out["trace"] if t.get("tool") == "read_file"]
                self.assertTrue(used, out["trace"])
                self.assertIn("سطر أول", str(used[0]["result"]))
            finally:
                server.shutdown()
                server.server_close()
                agent.close()


class AgentCanOpenItTests(unittest.TestCase):
    def test_real_agent_reads_the_uploaded_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
            agent = Agent(cfg, router=Router(cfg, transport=lambda p, m, s: "تمام"))
            try:
                meta = A.store(cfg, "سطر أول\nسطر تاني\n".encode("utf-8"),
                               "notes.txt", "text/plain")
                out = agent.tools.read_file(meta["path"])
                self.assertIn("سطر أول", out)
                self.assertIn(Path(meta["path"]).name, agent.tools.list_files(
                    str(Path(meta["path"]).parent)))
            finally:
                agent.close()

    def test_file_tools_still_refuse_paths_outside_the_app(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
            agent = Agent(cfg, router=Router(cfg, transport=lambda p, m, s: "تمام"))
            try:
                with self.assertRaises(Exception):
                    agent.tools.read_file("/etc/passwd")
                with self.assertRaises(Exception):
                    agent.tools.read_file("../../etc/passwd")
            finally:
                agent.close()

    def test_tampered_index_cannot_escape_the_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            root = A.root(cfg)
            root.mkdir(parents=True, exist_ok=True)
            evil = Path(tmp) / "outside.txt"
            evil.write_text("secret", encoding="utf-8")
            (root / "index.jsonl").write_text(json.dumps({
                "id": "att_0123456789abcdef", "name": "outside.txt",
                "mime": "text/plain", "size": 6, "sha256": "x",
                "path": str(evil)}) + "\n", encoding="utf-8")
            self.assertIsNone(A.resolve(cfg, "att_0123456789abcdef"))

    def test_bad_id_shapes_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            for bad in ("../index.jsonl", "att_zz", "", None, "att_0123456789ABCDEF"):
                self.assertIsNone(A.resolve(cfg, bad))


if __name__ == "__main__":
    unittest.main()
