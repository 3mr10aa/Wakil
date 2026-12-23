"""Review 1.0.1 core regressions (§4.1, §4.6-4.12, §5.2-5.6, Phase 1).

Covers: Action Journal lifecycle + crash-uncertain + compensation,
restricted-subprocess honesty, backup/staged-restore safety,
memory/embedding space separation + reindex, approval policy coverage,
cron validation/OR semantics + job leases, tool-role protocol with
deferred parallel calls, and MCP env/output/timeout hardening.
"""
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agent import complete as C
from agent.actions import ActionLog, canonical_state, idempotency_key, needs_approval
from agent.config import Config, ProviderCfg
from agent.embeddings import HashEmbedder, OllamaEmbedder, cosine, pack
from agent.jobs import JobStore, cron_matches, next_run, validate_cron
from agent.loop import Agent
from agent.memory import Memory
from agent.providers import Router
from agent.registry import ALWAYS_APPROVAL, approval_level
from agent.tools import ToolError, Tools

CAIRO = ZoneInfo("Africa/Cairo")


def make_cfg(tmp):
    cfg = Config()
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    cfg.providers = [ProviderCfg("mock", "http://mock/v1", "m")]
    cfg.skills_dir = str(Path(tmp) / "skills")
    return cfg


def make_tools(tmp):
    cfg = make_cfg(tmp)
    mem = Memory(cfg.data_dir / "memory.db")
    return cfg, mem, Tools(cfg, mem)


class JournalTests(unittest.TestCase):
    def test_lifecycle_states_and_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = ActionLog(Path(tmp) / "actions.db")
            key = idempotency_key("write_file", {"path": "a.txt"})
            self.assertEqual(log.plan(key, "write_file", {"path": "a.txt"}),
                             "planned")
            log.transition(key, "awaiting_approval", evidence="approval 1")
            self.assertEqual(log.get_action(key)["status"], "awaiting_approval")
            # Not yet approved: claim must not execute.
            self.assertEqual(log.claim(key, "write_file", {"path": "a.txt"})[0],
                             "awaiting_approval")
            approval_id = log.request_approval(key, "write_file", {"path": "a.txt"})
            log.decide(approval_id, True)
            self.assertEqual(log.claim(key, "write_file", {"path": "a.txt"})[0],
                             "claimed")
            self.assertEqual(log.get_action(key)["status"], "executing")
            log.record(key, "write_file", {"path": "a.txt"}, "succeeded",
                       "اتكتب", evidence="sha256=abc")
            action = log.get_action(key)
            self.assertEqual(action["status"], "succeeded")
            self.assertEqual(action["state"], "succeeded")
            self.assertEqual(action["evidence"], "sha256=abc")
            self.assertEqual(log.already_done(key)["result"], "اتكتب")
            # Terminal actions are never resurrected or reclaimed.
            self.assertFalse(log.record(key, "write_file", {"path": "a.txt"},
                                        "executing"))
            self.assertEqual(log.claim(key, "write_file", {"path": "a.txt"})[0],
                             "succeeded")
            with self.assertRaises(ValueError):
                log.transition(key, "executing")
            log.close()

    def test_crash_executing_becomes_uncertain_never_reexecuted(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "actions.db"
            log = ActionLog(db)
            key = idempotency_key("send_email", {"to": "a@b.test"})
            log.plan(key, "send_email", {"to": "a@b.test"})
            self.assertEqual(log.claim(key, "send_email", {"to": "a@b.test"})[0],
                             "claimed")
            log.close()  # crash: executing, no result
            reopened = ActionLog(db)
            action = reopened.get_action(key)
            self.assertEqual(action["status"], "uncertain")
            self.assertIn("not reexecuted", action["evidence"])
            self.assertEqual(len(reopened.recovered_uncertain), 1)
            self.assertEqual(
                reopened.claim(key, "send_email", {"to": "a@b.test"})[0],
                "uncertain")
            # Human reconciliation can still compensate it.
            reopened.compensate(key, evidence="checked mailbox: not sent")
            self.assertEqual(reopened.get_action(key)["status"], "compensated")
            reopened.close()

    def test_legacy_done_and_running_rows_migrate(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "actions.db"
            raw = sqlite3.connect(str(db))
            raw.executescript(
                "CREATE TABLE actions(id INTEGER PRIMARY KEY, idem_key TEXT "
                "UNIQUE NOT NULL, tool TEXT NOT NULL, args TEXT NOT NULL, "
                "status TEXT NOT NULL, result TEXT, created_at REAL NOT NULL, "
                "finished_at REAL);")
            raw.execute("INSERT INTO actions VALUES (1,'k1','t','{}','done',"
                        "'ok',0,0)")
            raw.execute("INSERT INTO actions VALUES (2,'k2','t','{}','running',"
                        "'',0,NULL)")
            raw.commit(); raw.close()
            log = ActionLog(db)
            self.assertEqual(log.get_action("k1")["status"], "succeeded")
            self.assertEqual(log.get_action("k2")["status"], "uncertain")
            self.assertEqual(canonical_state("done"), "succeeded")
            log.close()


class CompensationTests(unittest.TestCase):
    def test_write_file_failure_restores_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, mem, tools = make_tools(tmp)
            target = cfg.workspace_dirs[0] / "a.txt"
            target.write_text("original", encoding="utf-8")
            with mock.patch.object(Path, "replace",
                                   side_effect=OSError("disk full")):
                with self.assertRaises(ToolError) as ctx:
                    tools.write_file("a.txt", "new content")
            self.assertTrue(ctx.exception.compensated)
            self.assertEqual(target.read_text(encoding="utf-8"), "original")
            tools.close(); mem.close()

    def test_move_file_no_overwrite_and_hash_verified(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, mem, tools = make_tools(tmp)
            ws = cfg.workspace_dirs[0]
            (ws / "a.txt").write_text("data", encoding="utf-8")
            (ws / "b.txt").write_text("existing", encoding="utf-8")
            with self.assertRaises(ToolError):
                tools.move_file("a.txt", "b.txt")
            self.assertEqual((ws / "b.txt").read_text(encoding="utf-8"),
                             "existing")
            out = tools.move_file("a.txt", "sub/c.txt")
            self.assertIn("sha256=", out)
            self.assertEqual((ws / "sub" / "c.txt").read_text(encoding="utf-8"),
                             "data")
            self.assertFalse((ws / "a.txt").exists())
            tools.close(); mem.close()

    def test_organize_no_overwrite_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "صور").mkdir()
            (root / "x.png").write_bytes(b"new")
            (root / "صور" / "x.png").write_bytes(b"old")
            (root / "y.pdf").write_bytes(b"pdf")
            out = C.organize_execute(root)
            self.assertIn("تخطيت 1", out)
            self.assertEqual((root / "صور" / "x.png").read_bytes(), b"old")
            self.assertTrue((root / "x.png").exists())
            self.assertTrue((root / "مستندات" / "y.pdf").exists())


class RestrictedExecTests(unittest.TestCase):
    def test_description_is_honest_and_disabled_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, mem, tools = make_tools(tmp)
            self.assertIn("restricted_python", tools.registry)
            self.assertIn("sandbox_run", tools.registry)  # legacy alias
            desc = tools.TOOL_GUIDANCE["restricted_python"][0]
            self.assertIn("restricted subprocess", desc)
            self.assertIn("ليست sandbox", desc)
            self.assertFalse(cfg.allow_code_execution)
            with self.assertRaises(ToolError):
                tools.restricted_python("print(1)")
            with self.assertRaises(ToolError):
                tools.sandbox_run("print(1)")
            tools.close(); mem.close()

    def test_restricted_env_temp_cwd_network_attempt_and_cap(self):
        from agent.code_exec import run_code
        with tempfile.TemporaryDirectory() as tmp:
            workdir = Path(tmp) / "restricted"
            env = {"AGENT_TEST_API_KEY": "secret-value-123",
                   "HTTP_PROXY": "http://proxy.invalid:8080"}
            with mock.patch.dict(os.environ, env):
                out = run_code(
                    "import os\n"
                    "print(os.getcwd())\n"
                    "print(repr(os.environ.get('AGENT_TEST_API_KEY')))\n"
                    "print(repr(os.environ.get('HTTP_PROXY')))\n",
                    workdir)
            lines = out.splitlines()
            cwd = Path(lines[1])
            self.assertNotEqual(cwd, workdir)
            self.assertFalse(cwd.exists(), "temp cwd must be deleted")
            self.assertEqual(lines[2], "None")
            self.assertEqual(lines[3], "''")
            out = run_code(
                "import socket\n"
                "try:\n"
                "    socket.create_connection(('127.0.0.1', 9), timeout=2)\n"
                "    print('connected')\n"
                "except OSError as e:\n"
                "    print('blocked', e)\n", workdir)
            self.assertIn("blocked", out)
            out = run_code("print('x' * 100000)", workdir, max_output=500)
            self.assertLess(len(out), 700)


class BackupRestoreTests(unittest.TestCase):
    def _cfg_with_data(self, tmp):
        cfg = make_cfg(tmp)
        (cfg.data_dir / "note.txt").write_text("original", encoding="utf-8")
        return cfg

    def test_wal_included_staged_then_applied_with_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg_with_data(tmp)
            db = sqlite3.connect(str(cfg.data_dir / "memory.db"))
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE t(v TEXT)")
            db.execute("INSERT INTO t VALUES ('wal-row')")
            db.commit()  # committed, may still live only in -wal
            archive = cfg.workspace_dirs[0] / "backup.zip"
            out = C.backup(cfg, archive)
            self.assertIn("manifest SHA-256", out)
            db.close()
            # Mutate live data after backup; staging must not touch it.
            (cfg.data_dir / "note.txt").write_text("changed", encoding="utf-8")
            staged = C.restore(cfg, archive)
            self.assertIn("تجهيز الاستعادة", staged)
            self.assertEqual((cfg.data_dir / "note.txt").read_text(
                encoding="utf-8"), "changed")
            with self.assertRaises(C.CompleteError):
                C.apply_staged_restore(cfg)  # server not asserted stopped
            applied = C.apply_staged_restore(cfg, server_stopped=True)
            self.assertIn("نسخة الرجوع", applied)
            self.assertEqual((cfg.data_dir / "note.txt").read_text(
                encoding="utf-8"), "original")
            restored = sqlite3.connect(str(cfg.data_dir / "memory.db"))
            self.assertEqual(restored.execute("SELECT v FROM t").fetchone()[0],
                             "wal-row")
            restored.close()
            rollbacks = list(Path(tmp).glob(".wakili-rollback-*"))
            self.assertEqual(len(rollbacks), 1)
            self.assertEqual(
                (rollbacks[0] / "data" / "note.txt").read_text(
                    encoding="utf-8"), "changed")

    def test_apply_refused_while_runtime_lock_held(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg_with_data(tmp)
            archive = cfg.workspace_dirs[0] / "backup.zip"
            C.backup(cfg, archive)
            C.restore(cfg, archive)
            lock = C._RuntimeLock(C.runtime_lock_path(cfg))
            self.assertTrue(lock.acquire())
            try:
                with self.assertRaises(C.CompleteError):
                    C.apply_staged_restore(cfg, server_stopped=True)
            finally:
                lock.release()
            self.assertIn("تم تطبيق", C.apply_staged_restore(
                cfg, server_stopped=True))

    def test_tamper_traversal_duplicate_symlink_extra_oversize_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg_with_data(tmp)
            archive = cfg.workspace_dirs[0] / "backup.zip"
            C.backup(cfg, archive)

            def variant(name, mutate):
                path = cfg.workspace_dirs[0] / name
                with zipfile.ZipFile(archive) as zin, \
                        zipfile.ZipFile(path, "w") as zout:
                    mutate(zin, zout)
                return path

            def copy_all(zin, zout, skip=()):
                for item in zin.infolist():
                    if item.filename not in skip:
                        zout.writestr(item.filename, zin.read(item.filename))

            tampered = variant("tampered.zip", lambda zin, zout: [
                zout.writestr(i.filename,
                              b"tampered!" if i.filename.endswith("note.txt")
                              else zin.read(i.filename))
                for i in zin.infolist()])
            extra = variant("extra.zip", lambda zin, zout: (
                copy_all(zin, zout), zout.writestr("data/evil.txt", b"x")))
            for bad in (tampered, extra):
                with self.assertRaises(C.CompleteError, msg=bad.name):
                    C.restore(cfg, bad)
                self.assertFalse(C.staging_dir(cfg).exists())

            # Traversal entry listed in its own manifest.
            evil = cfg.workspace_dirs[0] / "evil.zip"
            payload = b"evil"
            manifest = {"../evil.txt": {
                "sha256": hashlib.sha256(payload).hexdigest(),
                "size": len(payload)}}
            with zipfile.ZipFile(evil, "w") as z:
                z.writestr("../evil.txt", payload)
                z.writestr("manifest.json", json.dumps(
                    {"version": 2, "files": manifest}))
            with self.assertRaises(C.CompleteError):
                C.restore(cfg, evil)

            # Duplicate names.
            dup = cfg.workspace_dirs[0] / "dup.zip"
            with self.assertWarns(UserWarning):
                with zipfile.ZipFile(dup, "w") as z:
                    copy_all(zipfile.ZipFile(archive), z)
                    z.writestr("data/note.txt", b"original")
            with self.assertRaises(C.CompleteError):
                C.restore(cfg, dup)

            # Symlink entry.
            link = cfg.workspace_dirs[0] / "link.zip"
            target = b"/etc/passwd"
            manifest = {"data/link": {
                "sha256": hashlib.sha256(target).hexdigest(),
                "size": len(target)}}
            info = zipfile.ZipInfo("data/link")
            info.external_attr = (0o120777 << 16)
            with zipfile.ZipFile(link, "w") as z:
                z.writestr(info, target)
                z.writestr("manifest.json", json.dumps(
                    {"version": 2, "files": manifest}))
            with self.assertRaises(C.CompleteError):
                C.restore(cfg, link)

            # Oversize via tightened limit.
            with mock.patch.object(C, "MAX_BACKUP_FILE_BYTES", 4):
                with self.assertRaises(C.CompleteError):
                    C.restore(cfg, archive)

    def test_failed_backup_keeps_previous_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg_with_data(tmp)
            archive = cfg.workspace_dirs[0] / "backup.zip"
            C.backup(cfg, archive)
            before = archive.read_bytes()
            with mock.patch.object(C, "MAX_BACKUP_FILE_BYTES", 4):
                with self.assertRaises(C.CompleteError):
                    C.backup(cfg, archive)
            self.assertEqual(archive.read_bytes(), before)


class MemoryEmbeddingTests(unittest.TestCase):
    def test_cosine_never_across_dimensions(self):
        self.assertEqual(cosine([1.0, 0.0], [1.0, 0.0, 0.0]), 0.0)
        self.assertEqual(cosine([], [1.0]), 0.0)
        self.assertAlmostEqual(cosine([1.0, 0.0], [1.0, 0.0]), 1.0)

    def test_fallback_labelled_and_unverified_until_success(self):
        failing = OllamaEmbedder(transport=lambda text: (_ for _ in ()).throw(
            OSError("down")))
        self.assertIn("unverified", failing.name)
        failing.embed("قهوة")
        self.assertEqual(failing.name, "hash-fallback")
        self.assertFalse(failing.verified)
        working = OllamaEmbedder(transport=lambda text: [1.0, 0.0])
        working.embed("قهوة")
        self.assertEqual(working.name, "ollama:nomic-embed-text")
        self.assertTrue(working.verified)

    def test_search_never_ranks_across_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(Path(tmp) / "memory.db", embedder=HashEmbedder())
            fid = mem.remember("قهوة سادة")
            # Stored vector perfectly matches the query, but under another
            # model's name: semantic ranking must ignore it.
            mem.db.execute(
                "UPDATE facts SET embedding=?, embed_model='ollama:other' "
                "WHERE id=?",
                (pack(HashEmbedder().embed("مشروب صباحي")), fid))
            mem.db.commit()
            self.assertEqual(mem.search_facts("مشروب صباحي"), [])
            mem.db.execute("UPDATE facts SET embed_model='hash-fallback' "
                           "WHERE id=?", (fid,))
            mem.db.commit()
            self.assertTrue(mem.search_facts("مشروب صباحي"))
            mem.close()

    def test_reindex_batched_and_aborts_on_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(Path(tmp) / "memory.db", embedder=HashEmbedder())
            for i in range(5):
                mem.remember(f"حقيقة رقم {i} عن المشروع")
            mem.db.execute("UPDATE facts SET embed_model='old-model'")
            mem.db.commit()
            result = mem.reindex_embeddings(batch_size=2)
            self.assertEqual(result["updated"], 5)
            self.assertGreaterEqual(result["batches"], 3)
            self.assertEqual(result["remaining"], 0)
            self.assertEqual(result["model"], "hash-fallback")
            mem.close()

            failing = OllamaEmbedder(
                transport=lambda text: (_ for _ in ()).throw(OSError("down")))
            mem2 = Memory(Path(tmp) / "memory2.db", embedder=failing)
            fid = mem2.remember("حقيقة")  # labelled hash-fallback
            self.assertEqual(mem2.provenance(fid)["embed_model"],
                             "hash-fallback")
            mem2.db.execute("UPDATE facts SET embed_model='old-model' "
                            "WHERE id=?", (fid,))
            mem2.db.commit()
            result = mem2.reindex_embeddings()
            self.assertIn("aborted", result)
            self.assertEqual(mem2.provenance(fid)["embed_model"],
                             "old-model")
            mem2.close()


class ApprovalPolicyTests(unittest.TestCase):
    def test_sensitive_coverage_and_registry_matches_execution(self):
        for name in ("browser_type", "backup_agent", "backup_encrypted",
                     "audit_export", "memory_reindex", "restricted_python",
                     "move_file"):
            self.assertTrue(needs_approval(name, {}), name)
            self.assertEqual(approval_level(name), "always", name)
        with tempfile.TemporaryDirectory() as tmp:
            cfg, mem, tools = make_tools(tmp)
            cfg.allow_code_execution = True  # else code tools error, no ask
            # Every always-approval tool is gated in execution, and every
            # gated registered tool is displayed as always/conditional.
            for name in ALWAYS_APPROVAL:
                self.assertIn(name, tools.registry)
                self.assertTrue(tools.requires_approval(name, {}), name)
            specs = tools.specs()
            self.assertEqual(
                specs["complete_task"]["parameters"]["properties"]
                ["task_id"]["type"], "integer")
            self.assertEqual(
                specs["add_reminder"]["parameters"]["properties"]
                ["minutes_from_now"]["type"], "number")
            self.assertEqual(
                specs["write_file"]["parameters"]["properties"]
                ["content"]["type"], "string")
            self.assertEqual(specs["doc_write"]["approval"], "conditional")
            tools.close(); mem.close()

    def test_document_and_file_overwrite_require_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg, mem, tools = make_tools(tmp)
            self.assertFalse(tools.requires_approval(
                "doc_write", {"path": "new.docx", "content": "x"}))
            (cfg.workspace_dirs[0] / "old.docx").write_bytes(b"x")
            self.assertTrue(tools.requires_approval(
                "doc_write", {"path": "old.docx", "content": "x"}))
            self.assertFalse(tools.requires_approval(
                "write_file", {"path": "new.txt", "content": "x"}))
            (cfg.workspace_dirs[0] / "old.txt").write_text("x")
            self.assertTrue(tools.requires_approval(
                "write_file", {"path": "old.txt", "content": "x"}))
            tools.close(); mem.close()


class CronJobTests(unittest.TestCase):
    def test_validation_rejects_bad_fields(self):
        for expr in ("61 * * * *", "* * * *", "*/0 * * * *", "5-2 * * * *",
                     "a * * * *", "* * 0 * *", "* * * * 8", "1,,2 * * * *",
                     "*/99 * * * *", "* 24 * * *", "* * * 13 *", ""):
            with self.assertRaises(ValueError, msg=expr):
                validate_cron(expr)
        for expr in ("0 8 * * *", "*/15 9-17 * * 1-5", "0 8 1,15 * *",
                     "0 8 * * 0", "0 8 * * 7"):
            self.assertEqual(validate_cron(expr), expr)

    def test_dom_dow_or_semantics(self):
        monday = datetime(2026, 12, 21, 8, 0, tzinfo=CAIRO)
        fifteenth = datetime(2026, 12, 15, 8, 0, tzinfo=CAIRO)
        sixteenth = datetime(2026, 12, 16, 8, 0, tzinfo=CAIRO)
        self.assertTrue(cron_matches("0 8 15 * 1", monday))       # dow hit
        self.assertTrue(cron_matches("0 8 15 * 1", fifteenth))    # dom hit
        self.assertFalse(cron_matches("0 8 15 * 1", sixteenth))
        self.assertFalse(cron_matches("0 8 15 * *", monday))
        self.assertFalse(cron_matches("0 8 * * 1", fifteenth))
        self.assertTrue(cron_matches("0 8 * * *", sixteenth))

    def test_next_run_leap_day(self):
        after = datetime(2027, 3, 1, tzinfo=CAIRO).timestamp()
        nxt = datetime.fromtimestamp(next_run("0 8 29 2 *", after=after),
                                     CAIRO)
        self.assertEqual((nxt.year, nxt.month, nxt.day), (2028, 2, 29))

    def test_job_lease_and_dead_letter(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = JobStore(Path(tmp) / "jobs.db")
            job = store.add("مهمة", "0 8 * * *", "اعمل حاجة")
            now = time.time()
            store.db.execute("UPDATE jobs SET next_run=? WHERE id=?",
                             (now - 10, job["id"]))
            store.db.commit()
            claimed = store.claim_due(now, lease_seconds=60)
            self.assertEqual(len(claimed), 1)
            self.assertEqual(store.claim_due(now), [])  # lease held
            reclaimed = store.claim_due(now + 61, lease_seconds=60)
            self.assertEqual(len(reclaimed), 1)          # lease expired
            self.assertEqual(reclaimed[0]["attempts"], 2)
            for i in range(5):
                store.mark_ran(job["id"], "خطأ", now + 100 + i, success=False)
            final = store.get(job["id"])
            self.assertEqual(final["enabled"], 0)
            self.assertEqual(final["last_status"], "dead_letter")
            self.assertEqual(final["fail_count"], 5)
            store.close()


class LoopProtocolTests(unittest.TestCase):
    def _agent(self, tmp, replies, captured):
        cfg = make_cfg(tmp)
        it = iter(replies)

        def transport(provider, messages, stream):
            captured.append(json.loads(json.dumps(messages, ensure_ascii=False,
                                                  default=str)))
            return next(it)

        return Agent(cfg, router=Router(cfg, transport=transport))

    def test_tool_role_ids_and_parallel_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = []
            calls = {"content": "", "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"name": "read_file",
                              "arguments": json.dumps({"path": "a.txt"})}},
                {"id": "call_2", "type": "function",
                 "function": {"name": "read_file",
                              "arguments": json.dumps({"path": "b.txt"})}}]}
            agent = self._agent(tmp, [calls, "تمام"], captured)
            ws = agent.cfg.workspace_dirs[0]
            (ws / "a.txt").write_text("alpha", encoding="utf-8")
            (ws / "b.txt").write_text("beta-secret", encoding="utf-8")
            out = agent.chat("اقرأ الملفين")
            self.assertTrue(all(t.get("parallel") for t in out["trace"]))
            second = captured[1]
            assistant = [m for m in second if m.get("tool_calls")]
            self.assertEqual(len(assistant), 1)
            self.assertEqual([c["id"] for c in assistant[0]["tool_calls"]],
                             ["call_1", "call_2"])
            tool_msgs = [m for m in second if m.get("role") == "tool"]
            self.assertEqual([m["tool_call_id"] for m in tool_msgs],
                             ["call_1", "call_2"])
            # v1.0.3: independent read-only calls execute in parallel,
            # both results returned in order with matching ids.
            self.assertIn("alpha", tool_msgs[0]["content"])
            self.assertIn("beta-secret", tool_msgs[1]["content"])
            agent.close()

    def test_backup_tool_waits_for_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = []
            agent = self._agent(
                tmp, [json.dumps({"tool": "backup_agent", "args": {}})],
                captured)
            out = agent.chat("اعمل نسخة احتياطية")
            self.assertIn("pending_approval", out)
            self.assertFalse(
                (agent.cfg.workspace_dirs[0] / "backups" / "backup.zip")
                .exists())
            action = agent.actions.trace()[0]
            self.assertEqual(action["status"], "awaiting_approval")
            agent.close()


class McpHardeningTests(unittest.TestCase):
    def _registry(self, tmp, script):
        server = Path(tmp) / "fake_mcp.py"
        server.write_text(script, encoding="utf-8")
        reg = C.McpRegistry(Path(tmp) / "mcp.json")
        reg.register("fake", f"{sys.executable} {server}")
        return reg

    def test_shell_commands_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = C.McpRegistry(Path(tmp) / "mcp.json")
            for command in ("sh -c 'echo hi'", "python x.py; rm -rf /",
                            "python x.py | cat", ""):
                with self.assertRaises(C.CompleteError, msg=command):
                    reg.register("bad", command)

    def test_env_scrubbed_and_output_capped(self):
        script = (
            "import sys,json,os\n"
            "for line in sys.stdin:\n"
            " m=json.loads(line)\n"
            " if m.get('id')==2:\n"
            "  blob='x'*500000 if m.get('params',{}).get('blob') else ''\n"
            "  print(json.dumps({'jsonrpc':'2.0','id':2,'result':"
            "{'secret':os.environ.get('AGENT_TEST_SECRET'),"
            "'blob':blob}}),flush=True)\n")
        with tempfile.TemporaryDirectory() as tmp:
            reg = self._registry(tmp, script)
            with mock.patch.dict(os.environ,
                                 {"AGENT_TEST_SECRET": "topsecret-value"}):
                out = reg.call("fake", "tools/list")
                self.assertNotIn("topsecret-value", out)
                self.assertIn('"secret": null', out)
                with self.assertRaises(C.CompleteError) as ctx:
                    reg.call("fake", "tools/list", '{"blob": true}')
            self.assertIn("أكبر من الحد", str(ctx.exception))
            self.assertTrue(ctx.exception.uncertain)

    @unittest.skipIf(os.name == "nt", "process-group kill is POSIX here")
    def test_timeout_kills_process_group_and_is_uncertain(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "child-ran.txt"
            script = (
                "import subprocess,sys,time\n"
                f"subprocess.Popen([sys.executable,'-c',"
                f"\"import time;time.sleep(2);open({str(marker)!r},'w')"
                ".write('x')\"])\n"
                "time.sleep(30)\n")
            reg = self._registry(tmp, script)
            started = time.time()
            with self.assertRaises(C.CompleteError) as ctx:
                reg.call("fake", "tools/list", timeout=1)
            self.assertLess(time.time() - started, 10)
            self.assertTrue(ctx.exception.uncertain)
            time.sleep(2.5)
            self.assertFalse(marker.exists(),
                             "child process survived the group kill")


class EvalExpansionTests(unittest.TestCase):
    def test_new_eval_cases_registered(self):
        from agent.evals import TASKS
        names = {name for name, _points, _fn in TASKS}
        self.assertTrue({"uncertain_action_never_reexecuted",
                         "compensation_restores_file",
                         "backup_tamper_rejected"} <= names)


if __name__ == "__main__":
    unittest.main()
