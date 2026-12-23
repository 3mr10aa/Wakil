"""Phases 2-4 tests: browser (fake page), email (fake IMAP/SMTP), calendar,
auth pairing, scheduler window, planner, consolidation, arena, PWA server."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

from agent.auth import Auth
from agent.browser_tools import Browser
from agent.calendar_store import Calendar
from agent.config import Config, ProviderCfg
from agent.email_tools import EmailTools, EmailUnavailable
from agent.loop import Agent
from agent.memory import Memory
from agent.planner import ArenaLite, consolidate_memory, parse_plan
from agent.providers import Router
from agent.scheduler import Scheduler, in_window
from agent.server import make_handler


def make_cfg(tmp):
    cfg = Config()
    cfg.providers = [ProviderCfg(name="mock", base_url="http://x/v1", model="m")]
    cfg.data_dir = Path(tmp) / "data"
    cfg.workspace_dirs = [Path(tmp) / "workspace"]
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dirs[0].mkdir(parents=True, exist_ok=True)
    return cfg


class FakePage:
    def __init__(self):
        self.url = "about:blank"
        self.clicked = []
        self.filled = {}

    def goto(self, url, **kw):
        self.url = url

    def title(self):
        return "صفحة تجريبية"

    def inner_text(self, selector, **kw):
        return "محتوى الصفحة هنا"

    def click(self, selector, **kw):
        self.clicked.append(selector)

    def fill(self, selector, text, **kw):
        self.filled[selector] = text

    def wait_for_timeout(self, ms):
        pass

    def screenshot(self, path):
        Path(path).write_bytes(b"\x89PNG")


class BrowserTests(unittest.TestCase):
    def test_browser_flow_with_fake_page(self):
        with tempfile.TemporaryDirectory() as tmp:
            page = FakePage()
            b = Browser(Path(tmp) / "profile", page_factory=lambda: page)
            self.assertIn("اتفتح", b.open("https://example.com"))
            self.assertIn("محتوى", b.extract())
            b.type_text("#q", "بحث")
            self.assertEqual(page.filled["#q"], "بحث")
            self.assertIn("موافقة", b.type_text("#q", "x"))  # not sent yet
            b.submit("#send")
            self.assertIn("#send", page.clicked)
            self.assertIn("لقطة", b.screenshot(Path(tmp) / "shots"))
            b.close()


class FakeIMAP:
    def select(self, box, readonly=False):
        return ("OK", [b"1"])

    def search(self, charset, criteria):
        return ("OK", [b"1 2"])

    def fetch(self, mid, spec):
        raw = (b"Subject: Hello\r\nFrom: a@b.com\r\nDate: today\r\n\r\nBody text here")
        return ("OK", [(b"1 (RFC822)", raw)])

    def logout(self):
        pass


class FakeSMTP:
    sent = []

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)

    def quit(self):
        pass


class EmailTests(unittest.TestCase):
    def setUp(self):
        os.environ["AGENT_EMAIL"] = "me@example.com"
        os.environ["AGENT_EMAIL_PASSWORD"] = "app-pass"

    def tearDown(self):
        os.environ.pop("AGENT_EMAIL", None)
        os.environ.pop("AGENT_EMAIL_PASSWORD", None)

    def test_search_read_send(self):
        tools = EmailTools(imap_factory=lambda c: FakeIMAP(),
                           smtp_factory=lambda c: FakeSMTP())
        self.assertIn("Hello", tools.search("x"))
        self.assertIn("Body text", tools.read("1"))
        self.assertIn("اتبعت", tools.send("x@y.com", "موضوع", "نص"))
        self.assertEqual(FakeSMTP.sent[-1]["To"], "x@y.com")

    def test_unconfigured_is_honest(self):
        os.environ.pop("AGENT_EMAIL_PASSWORD")
        with self.assertRaises(EmailUnavailable):
            EmailTools().search("x")


class CalendarTests(unittest.TestCase):
    def test_add_conflict_ics_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cal = Calendar(Path(tmp) / "cal.db")
            start = time.time() + 3600
            cal.add("اجتماع", start, start + 3600, "المكتب")
            self.assertEqual(len(cal.upcoming(days=1)), 1)
            self.assertEqual(len(cal.conflicts(start + 100, start + 200)), 1)
            ics = cal.export_ics()
            cal2 = Calendar(Path(tmp) / "cal2.db")
            self.assertEqual(cal2.import_ics(ics), 1)
            self.assertEqual(cal2.upcoming(days=1)[0]["title"], "اجتماع")
            cal.close(); cal2.close()


class AuthTests(unittest.TestCase):
    def test_pair_verify_revoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            auth = Auth(Path(tmp) / "auth.db")
            code = auth.new_pairing_code()
            token = auth.pair(code, "موبايل عمرو")
            self.assertTrue(token)
            self.assertIsNone(auth.pair(code, "تاني"))  # code single-use
            self.assertIsNotNone(auth.verify(token))
            self.assertIsNone(auth.verify("غلط"))
            dev = auth.list_devices()[0]
            auth.revoke(dev["id"])
            self.assertIsNone(auth.verify(token))
            auth.close()


class SchedulerTests(unittest.TestCase):
    def test_window_and_briefing(self):
        cairo = ZoneInfo("Africa/Cairo")
        noon = datetime(2026, 12, 19, 12, 0, tzinfo=cairo).timestamp()
        night = datetime(2026, 12, 19, 23, 0, tzinfo=cairo).timestamp()
        self.assertTrue(in_window(noon))
        self.assertFalse(in_window(night))
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            agent = Agent(cfg, router=Router(cfg, transport=lambda p, m, s: "تمام"))
            agent.memory.add_reminder("كلم المهندس", noon - 60)
            sched = Scheduler(agent)
            self.assertEqual(sched.check(night), [])  # quiet hours hold it
            items = sched.check(noon)
            kinds = [i["kind"] for i in items]
            self.assertIn("reminder", kinds)
            self.assertIn("briefing", kinds)
            self.assertIn("ملخص", sched.daily_briefing(noon))
            # Outbox survives scheduler recreation and a due reminder is not
            # marked complete until a mobile/PWA client acknowledges delivery.
            self.assertEqual(len(agent.memory.due_reminders(noon)), 1)
            self.assertEqual(len(sched.drain_notifications()), 2)
            restarted_scheduler = Scheduler(agent)
            self.assertEqual(restarted_scheduler.check(noon), [])
            pending = restarted_scheduler.drain_notifications()
            self.assertEqual(len(pending), 2)
            reminder_id = next(n["id"] for n in pending if n["kind"] == "reminder")
            self.assertEqual(restarted_scheduler.acknowledge_notifications([reminder_id]), 1)
            self.assertEqual(len(agent.memory.due_reminders(noon)), 0)
            self.assertEqual(len(restarted_scheduler.drain_notifications()), 1)
            agent.close()


class PlannerTests(unittest.TestCase):
    def test_parse_plan(self):
        steps = parse_plan("1. افتح الملف\n2) عدّل السطر\nكلام عادي\n3- احفظ")
        self.assertEqual(len(steps), 3)

    def test_run_goal_with_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            replies = iter(["1. خطوة أولى\n2. خطوة تانية",
                            "تمت الأولى", "تمت التانية", "الهدف اتحقق"])
            agent = Agent(cfg, router=Router(
                cfg, transport=lambda p, m, s: next(replies)))
            out = agent.planner.run_goal("هدف تجريبي")
            # v1.0.9: خطوة بلا صف إجراء = بلا دليل. الخطة مبتتسماش «تمت»
            # لمجرد إن الموديل قال تمت — ودي البوابة نفسها.
            self.assertEqual(out["status"], "verification_required")
            self.assertEqual(out["unverified"], [0, 1])
            self.assertEqual(len(out["steps"]), 2)
            self.assertIn("اتحقق", out["verification"])
            agent.close()

    def test_consolidation_merges_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            mem = Memory(Path(tmp) / "m.db")
            mem.remember("عمرو بيحب القهوة سادة الصبح")
            mem.remember("عمرو بيحب القهوة سادة الصبح")
            mem.remember("المشروع اسمه CONTINUUM")
            result = consolidate_memory(mem)
            self.assertEqual(result["merged"], 1)
            self.assertEqual(len(mem.all_facts()), 2)
            mem.close()

    def test_arena_single_provider_honest(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            arena = ArenaLite(Router(cfg, transport=lambda p, m, s: "x"))
            self.assertIn("مزودين", arena.compare("سؤال")["reply"])


class ServerTests(unittest.TestCase):
    def test_pwa_pairing_and_chat(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(tmp)
            agent = Agent(cfg, router=Router(cfg, transport=lambda p, m, s: "أهلاً يا رئيس"))
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(agent))
            port = server.server_address[1]
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def get(path):
                    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as r:
                        return r.read().decode()
                self.assertIn("وكيل عمرو", get("/"))
                self.assertIn("standalone", get("/manifest.webmanifest"))
                self.assertIn("serviceWorker", get("/"))  # registration in UI
                self.assertIn("push", get("/sw.js"))
                self.assertIn("<svg", get("/icon.svg"))
                code = agent.auth.new_pairing_code()
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/pair",
                    data=json.dumps({"code": code, "name": "موبايل"}).encode(),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req) as r:
                    auth_token = json.loads(r.read())["token"]
                    self.assertTrue(auth_token)
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/chat",
                    data=json.dumps({"message": "سلام"}).encode(),
                    headers={"Content-Type": "application/json", "Authorization": "Bearer " + auth_token}, method="POST")
                with urllib.request.urlopen(req) as r:
                    self.assertIn("أهلاً", json.loads(r.read())["reply"])
                # Validate the durable notification read + explicit ACK route.
                from datetime import datetime
                from zoneinfo import ZoneInfo
                noon = datetime(2026, 12, 19, 12, 0, tzinfo=ZoneInfo("Africa/Cairo")).timestamp()
                agent.memory.add_reminder("اختبار تنبيه", noon - 60)
                agent.scheduler.check(noon)
                pending_notifications = json.loads(urllib.request.urlopen(
                    urllib.request.Request(f"http://127.0.0.1:{port}/api/notifications",
                        headers={"Authorization": "Bearer " + auth_token})).read())["notifications"]
                reminder = next(n for n in pending_notifications if n["kind"] == "reminder")
                ack_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/notifications/ack",
                    data=json.dumps({"ids": [reminder["id"]]}).encode(),
                    headers={"Content-Type": "application/json", "Authorization": "Bearer " + auth_token},
                    method="POST")
                # Acknowledge only after the client receives the queued reminder.
                with urllib.request.urlopen(ack_req) as r:
                    self.assertEqual(json.loads(r.read())["acked"], 1)
                self.assertEqual(agent.memory.due_reminders(noon), [])
            finally:
                server.shutdown()
                server.server_close()
                agent.close()


if __name__ == "__main__":
    unittest.main()
