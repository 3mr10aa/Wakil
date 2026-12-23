"""Phase 3 — proactive scheduler: reminders, follow-ups, daily briefing.

Quiet hours default 06:30–21:30 Africa/Cairo (Amr's proactive window):
nothing proactive is emitted outside it; due items wait for the window.
The scheduler is a pure check function + optional thread; notifications are
stored for the PWA to poll and optionally pushed.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from .tz import CAIRO  # never crashes without tzdata (Windows)


def in_window(now: float | None = None, start=(6, 30), end=(21, 30)) -> bool:
    dt = datetime.fromtimestamp(time.time() if now is None else now, CAIRO)
    minutes = dt.hour * 60 + dt.minute
    return start[0] * 60 + start[1] <= minutes <= end[0] * 60 + end[1]


class Scheduler:
    def __init__(self, agent, briefing_hour: int = 8):
        self.agent = agent
        self.briefing_hour = briefing_hour
        self._last_briefing_day = self.agent.memory.get_pref("scheduler_last_briefing_day")
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._thread = None

    def daily_briefing(self, now: float | None = None) -> str:
        mem, cal = self.agent.memory, self.agent.calendar
        lines = ["صباح الخير يا رئيس — ملخص النهارده:"]
        events = cal.upcoming(days=1, now=now)
        lines.append("مواعيد: " + ("؛ ".join(
            f"{e['title']} {datetime.fromtimestamp(e['starts_at'], CAIRO):%H:%M}"
            for e in events) or "لا مواعيد"))
        tasks = mem.list_tasks()
        lines.append(f"مهام مفتوحة: {len(tasks)}" + (
            " — " + "؛ ".join(t["text"] for t in tasks[:5]) if tasks else ""))
        due = mem.due_reminders(now)
        lines.append(f"تذكيرات مستحقة: {len(due)}")
        pending = self.agent.actions.pending_approvals()
        if pending:
            lines.append(f"موافقات منتظرة قرارك: {len(pending)}")
        return "\n".join(lines)

    def check(self, now: float | None = None) -> list[dict]:
        """Enqueue due items durably; they remain until a client acknowledges them."""
        now = time.time() if now is None else now
        if not in_window(now):
            return []
        new: list[dict] = []
        for reminder in self.agent.memory.due_reminders(now):
            text = f"⏰ {reminder['text']}"
            notification_id = self.agent.memory.enqueue_notification(
                f"reminder:{reminder['id']}", "reminder", text,
                related_reminder_id=int(reminder["id"]))
            if notification_id is not None:
                item = {"id": notification_id, "kind": "reminder", "text": text, "at": now}
                new.append(item)
                self.agent.memory.add_message("assistant", text)

        # Cron jobs: leased claim (crash-safe), run through the full agent
        # (approval + Action Journal gates intact), failure counting with
        # dead-letter after repeated failures (§4.8).
        jobs = getattr(self.agent, "jobs", None)
        if jobs is not None:
            claim = getattr(jobs, "claim_due", None)
            due_jobs = claim(now) if claim else jobs.due(now)
            for job in due_jobs:
                success = True
                try:
                    out = self.agent.chat(job["prompt"])
                    result = out.get("reply", "")
                    if out.get("pending_approval"):
                        result += f" [موافقة معلقة {out['pending_approval']}]"
                except Exception as exc:
                    success = False
                    result = f"خطأ: {exc}"
                try:
                    jobs.mark_ran(job["id"], result, now, success=success)
                except TypeError:  # older JobStore signature
                    jobs.mark_ran(job["id"], result, now)
                text = f"🕐 مهمة مجدولة «{job['name']}»: {result[:1000]}"
                # Key by the scheduled occurrence, not wall-clock now, so
                # a lease-expiry retry does not duplicate the notification.
                nid = self.agent.memory.enqueue_notification(
                    f"job:{job['id']}:{int(job['next_run'])}", "job", text)
                if nid is not None:
                    new.append({"id": nid, "kind": "job", "text": text, "at": now})
        dt = datetime.fromtimestamp(now, CAIRO)
        day = dt.date().isoformat()
        last_day = self.agent.memory.get_pref("scheduler_last_briefing_day")
        if dt.hour >= self.briefing_hour and last_day != day:
            text = self.daily_briefing(now)
            notification_id = self.agent.memory.enqueue_notification(
                f"briefing:{day}", "briefing", text)
            self.agent.memory.set_pref("scheduler_last_briefing_day", day)
            self._last_briefing_day = day
            if notification_id is not None:
                new.append({"id": notification_id, "kind": "briefing", "text": text, "at": now})
                self.agent.memory.add_message("assistant", text)
        return new

    def drain_notifications(self) -> list[dict]:
        """Compatibility name: reads pending items without deleting them."""
        return self.agent.memory.pending_notifications()

    def acknowledge_notifications(self, ids: list[int]) -> int:
        return self.agent.memory.ack_notifications(ids)

    def run_forever(self, interval: float = 60.0) -> None:
        while not self._stop.wait(interval):
            try:
                self.check()
            except Exception:
                pass  # scheduler never kills the agent

    def start_thread(self) -> threading.Thread:
        if self._thread and self._thread.is_alive():
            return self._thread
        self._stop.clear()
        self._thread = threading.Thread(target=self.run_forever, daemon=True, name="scheduler")
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)
