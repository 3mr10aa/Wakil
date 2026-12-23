"""Phase 2 — local calendar store (SQLite) + ICS import/export.

CalDAV/Google sync is optional config documented in README; the local store
is the source of truth and works fully offline.
"""
from __future__ import annotations

import re
import sqlite3
import time
import threading
from functools import wraps
from datetime import datetime, timezone
from pathlib import Path


def _locked(method):
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return wrapper


class Calendar:
    def __init__(self, db_path: str | Path):
        self._lock = threading.RLock()
        self.db = sqlite3.connect(str(db_path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=15000")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS events(
          id INTEGER PRIMARY KEY, title TEXT NOT NULL, starts_at REAL NOT NULL,
          ends_at REAL, location TEXT DEFAULT '', notes TEXT DEFAULT '',
          source TEXT DEFAULT 'local', created_at REAL NOT NULL);
        """)
        self.db.commit()

    @_locked
    def add(self, title: str, starts_at: float, ends_at: float | None = None,
            location: str = "", notes: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO events(title,starts_at,ends_at,location,notes,created_at) "
            "VALUES (?,?,?,?,?,?)", (title, starts_at, ends_at, location, notes, time.time()))
        self.db.commit()
        return int(cur.lastrowid)

    @_locked
    def upcoming(self, days: float = 7, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM events WHERE starts_at>=? AND starts_at<=? ORDER BY starts_at",
            (now - 3600, now + days * 86400))]

    @_locked
    def conflicts(self, starts_at: float, ends_at: float) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM events WHERE starts_at<? AND COALESCE(ends_at,starts_at+3600)>?",
            (ends_at, starts_at))]

    @_locked
    def delete(self, event_id: int) -> bool:
        cur = self.db.execute("DELETE FROM events WHERE id=?", (event_id,))
        self.db.commit()
        return cur.rowcount > 0

    @_locked
    def export_ics(self) -> str:
        def fmt(ts):
            return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//amr-agent//AR"]
        for e in self.db.execute("SELECT * FROM events ORDER BY starts_at"):
            lines += ["BEGIN:VEVENT", f"UID:{e['id']}@amr-agent",
                      f"DTSTART:{fmt(e['starts_at'])}",
                      f"DTEND:{fmt(e['ends_at'] or e['starts_at'] + 3600)}",
                      f"SUMMARY:{e['title']}", f"LOCATION:{e['location']}", "END:VEVENT"]
        lines.append("END:VCALENDAR")
        return "\r\n".join(lines)

    @_locked
    def import_ics(self, text: str) -> int:
        count = 0
        for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
            def field(name):
                m = re.search(rf"^{name}[^:]*:(.*)$", block, re.M)
                return m.group(1).strip() if m else ""
            def parse(v):
                v = v.strip()
                for f in ("%Y%m%dT%H%M%SZ", "%Y%m%dT%H%M%S", "%Y%m%d"):
                    try:
                        return datetime.strptime(v, f).replace(
                            tzinfo=timezone.utc).timestamp()
                    except ValueError:
                        continue
                return None
            start = parse(field("DTSTART"))
            if start is None:
                continue
            self.add(field("SUMMARY") or "بدون عنوان", start,
                     parse(field("DTEND")), field("LOCATION"))
            count += 1
        return count

    def close(self) -> None:
        with self._lock:
            self.db.close()
