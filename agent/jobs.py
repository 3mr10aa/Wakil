"""Cron-like scheduled jobs. Jobs run agent prompts through the same
approval/idempotency gates; quiet hours are enforced by the scheduler.

Cron format: 5 fields (minute hour day-of-month month day-of-week),
supporting ``*``, lists, ranges and steps. Day-of-month/day-of-week use
the traditional cron OR rule: when *both* are restricted, a day matches
if either matches; when one is ``*``, the other governs (§5.6).

Durability (§4.8, feasible Phase 1 slice): due jobs are claimed with a
lease so a crash mid-run makes the job claimable again after the lease
expires instead of losing it, attempts/failures are counted, and a job
that keeps failing is dead-lettered (disabled, ``last_status`` =
``dead_letter``) instead of retrying forever. Side effects inside a job
still pass the Action Journal, so an uncertain action is not reexecuted
even if the job itself is retried.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from .tz import CAIRO  # never crashes without tzdata (Windows)
MAX_CONSECUTIVE_FAILURES = 5
_FIELDS = (("minute", 0, 59), ("hour", 0, 23), ("day-of-month", 1, 31),
           ("month", 1, 12), ("day-of-week", 0, 7))


def _parse_field(expr: str, name: str, lo: int, hi: int) -> set[int]:
    """Parse one cron field into its value set, rejecting anything vague."""
    if not expr or expr.strip() != expr:
        raise ValueError(f"خانة cron {name} فارغة أو غير صالحة: {expr!r}")
    values: set[int] = set()
    for part in expr.split(","):
        if not part:
            raise ValueError(f"خانة cron {name} فيها عنصر فارغ: {expr!r}")
        base, slash, step_s = part.partition("/")
        step = 1
        if slash:
            if not step_s.isdigit() or int(step_s) < 1:
                raise ValueError(
                    f"خطوة cron غير صالحة في {name}: {part!r} (لازم عدد صحيح ≥ 1)")
            step = int(step_s)
            if step > hi - lo + 1:
                raise ValueError(f"خطوة cron أكبر من نطاق {name}: {part!r}")
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, _, b = base.partition("-")
            if not a.isdigit() or not b.isdigit():
                raise ValueError(f"نطاق cron غير صالح في {name}: {part!r}")
            start, end = int(a), int(b)
            if start > end:
                raise ValueError(f"نطاق cron معكوس في {name}: {part!r}")
        elif base.isdigit():
            start = int(base)
            # "N/step" means N..max/step in traditional cron.
            end = hi if slash else start
        else:
            raise ValueError(f"قيمة cron غير صالحة في {name}: {part!r}")
        if start < lo or end > hi:
            raise ValueError(
                f"قيمة cron خارج نطاق {name} ({lo}-{hi}): {part!r}")
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError(f"خانة cron {name} لا تطابق أي قيمة: {expr!r}")
    return values


def parse_cron(expr: str) -> tuple[list[set[int]], bool, bool]:
    """Validate a cron expression; return (field value sets, dom_restricted,
    dow_restricted). Raises ValueError with the offending field."""
    if not isinstance(expr, str):
        raise ValueError("صيغة cron لازم تكون نصاً من 5 خانات")
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("صيغة cron لازم 5 خانات: دقيقة ساعة يوم شهر يوم-أسبوع")
    sets = [_parse_field(f, name, lo, hi)
            for f, (name, lo, hi) in zip(fields, _FIELDS)]
    if 7 in sets[4]:  # cron weekday 7 == Sunday == 0
        sets[4].discard(7)
        sets[4].add(0)
    dom_restricted = fields[2] != "*"
    dow_restricted = fields[4] != "*"
    return sets, dom_restricted, dow_restricted


def validate_cron(expr: str) -> str:
    parse_cron(expr)
    return expr


def _matches(parsed, dt: datetime) -> bool:
    sets, dom_restricted, dow_restricted = parsed
    if dt.minute not in sets[0] or dt.hour not in sets[1] \
            or dt.month not in sets[3]:
        return False
    cron_wd = (dt.weekday() + 1) % 7  # cron: 0=Sunday .. 6=Saturday
    dom_ok = dt.day in sets[2]
    dow_ok = cron_wd in sets[4]
    if dom_restricted and dow_restricted:
        return dom_ok or dow_ok  # traditional cron OR semantics
    if dom_restricted:
        return dom_ok
    if dow_restricted:
        return dow_ok
    return True


def cron_matches(expr: str, dt: datetime) -> bool:
    return _matches(parse_cron(expr), dt)


def next_run(expr: str, after: float | None = None) -> float:
    parsed = parse_cron(expr)  # validates
    dt = datetime.fromtimestamp(time.time() if after is None else after, CAIRO)
    dt = dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
    # Up to ~5 years so Feb-29 schedules resolve across leap cycles.
    for _ in range(60 * 24 * 366 * 5):
        if _matches(parsed, dt):
            return dt.timestamp()
        dt += timedelta(minutes=1)
    raise ValueError(f"لا موعد قادم خلال 5 سنوات لـ cron: {expr}")


class JobStore:
    def __init__(self, path: str | Path):
        self.db = sqlite3.connect(str(path), check_same_thread=False, timeout=15)
        self.db.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=15000")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS jobs(
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, cron TEXT NOT NULL,
          prompt TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
          next_run REAL NOT NULL, last_run REAL, last_result TEXT DEFAULT '',
          attempts INTEGER NOT NULL DEFAULT 0,
          fail_count INTEGER NOT NULL DEFAULT 0,
          last_status TEXT NOT NULL DEFAULT '',
          lease_until REAL,
          created_at REAL NOT NULL);""")
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(jobs)")}
        for col, ddl in {
                "attempts": "ALTER TABLE jobs ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
                "fail_count": "ALTER TABLE jobs ADD COLUMN fail_count INTEGER NOT NULL DEFAULT 0",
                "last_status": "ALTER TABLE jobs ADD COLUMN last_status TEXT NOT NULL DEFAULT ''",
                "lease_until": "ALTER TABLE jobs ADD COLUMN lease_until REAL"}.items():
            if col not in cols:
                self.db.execute(ddl)
        self.db.commit()

    def add(self, name: str, cron: str, prompt: str) -> dict:
        nxt = next_run(cron)  # validates
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO jobs(name,cron,prompt,next_run,created_at) VALUES (?,?,?,?,?)",
                (name, cron, prompt, nxt, time.time()))
            self.db.commit()
            return self.get(int(cur.lastrowid))

    def get(self, job_id: int) -> dict | None:
        with self._lock:
            row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            return dict(row) if row else None

    def list(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute("SELECT * FROM jobs ORDER BY id")]

    def cancel(self, job_id: int) -> bool:
        with self._lock:
            cur = self.db.execute(
                "UPDATE jobs SET enabled=0, lease_until=NULL WHERE id=?", (job_id,))
            self.db.commit()
            return cur.rowcount > 0

    def due(self, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        with self._lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM jobs WHERE enabled=1 AND next_run<=? "
                "AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_run",
                (now, now))]

    def claim_due(self, now: float | None = None,
                  lease_seconds: float = 900) -> list[dict]:
        """Atomically lease due jobs; a crashed run's lease expires and the
        job becomes claimable again instead of being lost or double-run."""
        now = time.time() if now is None else now
        claimed = []
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                rows = self.db.execute(
                    "SELECT * FROM jobs WHERE enabled=1 AND next_run<=? "
                    "AND (lease_until IS NULL OR lease_until<=?) ORDER BY next_run",
                    (now, now)).fetchall()
                for row in rows:
                    self.db.execute(
                        "UPDATE jobs SET lease_until=?, attempts=attempts+1 "
                        "WHERE id=?", (now + lease_seconds, row["id"]))
                    claimed.append({**dict(row), "lease_until": now + lease_seconds,
                                    "attempts": int(row["attempts"]) + 1})
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
        return claimed

    def mark_ran(self, job_id: int, result: str, now: float | None = None,
                 success: bool = True) -> None:
        now = time.time() if now is None else now
        job = self.get(job_id)
        if not job:
            return
        fail_count = 0 if success else int(job.get("fail_count") or 0) + 1
        dead = not success and fail_count >= MAX_CONSECUTIVE_FAILURES
        with self._lock:
            self.db.execute(
                "UPDATE jobs SET last_run=?, last_result=?, next_run=?, "
                "lease_until=NULL, fail_count=?, last_status=?, enabled=? "
                "WHERE id=?",
                (now, result[:4000], next_run(job["cron"], after=now),
                 fail_count,
                 "dead_letter" if dead else ("succeeded" if success else "failed"),
                 0 if dead else job["enabled"], job_id))
            self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()
