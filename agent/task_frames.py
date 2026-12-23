"""Shared task frame (v1.0.7): the work carried between agents, not prompt text.

Amr's rule, 20 December 18:49: every agent that enters a task knows what it is
going to do, knows what the one before it did, and knows where to continue from.
That is a record, not a paragraph: this module keeps one frame per task with an
append-only event log, and renders the brief every agent starts from.

Design points that are not negotiable:

* The frame is the source of truth. An agent may not claim a step happened
  without an event that says so, and the brief always carries the log.
* Events are append-only and numbered, so two agents writing at once cannot
  overwrite each other's account of what happened.
* The rendered brief is bounded: the newest events in full, older ones as one
  line each, so a long task cannot blow the context window.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS frames(
  id TEXT PRIMARY KEY, goal TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
  created_at REAL NOT NULL, updated_at REAL NOT NULL, closed_at REAL);
CREATE TABLE IF NOT EXISTS frame_events(
  frame_id TEXT NOT NULL, seq INTEGER NOT NULL, at REAL NOT NULL,
  actor TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL DEFAULT 'note',
  summary TEXT NOT NULL, evidence TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(frame_id, seq));
"""

KINDS = {"note", "plan", "step", "tool", "blocked", "handoff", "result"}
STATUSES = {"open", "done", "blocked", "abandoned"}


class FrameError(RuntimeError):
    pass


class TaskFrames:
    def __init__(self, db_path: str | Path):
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def open(self, goal: str, actor: str = "") -> str:
        goal = str(goal or "").strip()
        if not goal:
            raise FrameError("الهدف مطلوب")
        frame_id = "fr_" + uuid.uuid4().hex[:16]
        now = time.time()
        with self._lock:
            self.db.execute(
                "INSERT INTO frames(id, goal, status, created_at, updated_at)"
                " VALUES (?,?,?,?,?)", (frame_id, goal, "open", now, now))
            self.db.execute(
                "INSERT INTO frame_events(frame_id, seq, at, actor, kind, summary)"
                " VALUES (?,?,?,?,?,?)",
                (frame_id, 1, now, actor, "plan", "الهدف: " + goal[:500]))
            self.db.commit()
        return frame_id

    def append(self, frame_id: str, summary: str, actor: str = "",
               kind: str = "note", evidence: str = "") -> int:
        summary = str(summary or "").strip()
        if not summary:
            raise FrameError("ملخص الخطوة مطلوب")
        kind = kind if kind in KINDS else "note"
        with self._lock:
            if not self._exists(frame_id):
                raise FrameError("إطار مهمة غير موجود")
            seq = int(self.db.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM frame_events WHERE frame_id=?",
                (frame_id,)).fetchone()[0])
            now = time.time()
            self.db.execute(
                "INSERT INTO frame_events(frame_id, seq, at, actor, kind, summary,"
                " evidence) VALUES (?,?,?,?,?,?,?)",
                (frame_id, seq, now, str(actor or ""), kind, summary[:4000],
                 str(evidence or "")[:4000]))
            self.db.execute("UPDATE frames SET updated_at=? WHERE id=?",
                            (now, frame_id))
            self.db.commit()
            return seq

    def close_frame(self, frame_id: str, status: str = "done",
                    actor: str = "") -> None:
        if status not in STATUSES:
            raise FrameError("حالة غير معروفة")
        with self._lock:
            if not self._exists(frame_id):
                raise FrameError("إطار مهمة غير موجود")
            now = time.time()
            self.db.execute(
                "UPDATE frames SET status=?, updated_at=?, closed_at=? WHERE id=?",
                (status, now, now, frame_id))
            self.db.commit()
            self.append(frame_id, f"إغلاق الإطار: {status}", actor=actor,
                        kind="result")

    def get(self, frame_id: str) -> dict | None:
        with self._lock:
            row = self.db.execute("SELECT * FROM frames WHERE id=?",
                                  (frame_id,)).fetchone()
            if not row:
                return None
            events = [dict(r) for r in self.db.execute(
                "SELECT seq, at, actor, kind, summary, evidence FROM frame_events"
                " WHERE frame_id=? ORDER BY seq", (frame_id,))]
        return {**dict(row), "events": events}

    def recent(self, limit: int = 20) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(
                "SELECT id, goal, status, updated_at FROM frames"
                " ORDER BY updated_at DESC LIMIT ?", (int(limit),))]

    def render(self, frame_id: str, full_events: int = 8,
               old_line_chars: int = 160) -> str:
        """The brief an agent starts from: goal, latest steps, full log tail."""
        frame = self.get(frame_id)
        if not frame:
            raise FrameError("إطار مهمة غير موجود")
        events = frame["events"]
        head = (f"[إطار مهمة مشترك — {frame['id']} — الحالة: {frame['status']}]\n"
                f"الهدف: {frame['goal']}\n"
                "دي سجل الشغل على المهمة دي. اللي قبلك سجّل اللي عمله، وانت "
                "مطالب تسجّل خطوتك وتسيب اللي بعدك يعرف يكمل من فين.\n")
        if not events:
            return head
        cut = max(0, len(events) - max(1, int(full_events)))
        lines = []
        for ev in events[:cut]:
            stamp = time.strftime("%H:%M", time.localtime(ev["at"]))
            who = ev["actor"] or "-"
            lines.append(f"- {stamp} [{who}/{ev['kind']}] "
                         f"{str(ev['summary'])[:old_line_chars]}")
        tail = []
        for ev in events[cut:]:
            stamp = time.strftime("%H:%M", time.localtime(ev["at"]))
            who = ev["actor"] or "-"
            block = f"- {stamp} [{who}/{ev['kind']}] {ev['summary']}"
            if ev.get("evidence"):
                block += f"\n  الدليل: {ev['evidence'][:600]}"
            tail.append(block)
        body = ""
        if lines:
            body += "ملخص أقدم:\n" + "\n".join(lines) + "\n"
        body += "آخر الخطوات بالتفصيل:\n" + "\n".join(tail)
        return head + body + "\n[آخر خطوة مسجّلة هي نقطة الاستكمال]"

    # ------------------------------------------------------------------
    def _exists(self, frame_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM frames WHERE id=?",
                               (frame_id,)).fetchone() is not None
