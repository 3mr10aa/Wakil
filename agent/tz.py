"""Africa/Cairo timezone that never crashes the agent at import time.

On Windows, Python ships no IANA tz database, so ``ZoneInfo("Africa/Cairo")``
raises ``ZoneInfoNotFoundError`` (backed by ``ModuleNotFoundError: tzdata``)
unless the ``tzdata`` pip package is installed — this killed Start-Agent on
Amr's real Windows machine (2026-12-20). requirements.txt now installs
``tzdata`` on Windows, and this module additionally falls back to a built-in
Egypt tzinfo (UTC+2, DST UTC+3 from the last Friday of April to the last
Thursday of October, per Egypt's 2023 law) so a missing tz database degrades
gracefully instead of preventing startup.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover - zoneinfo is stdlib >=3.9
    ZoneInfo = None  # type: ignore
    ZoneInfoNotFoundError = Exception  # type: ignore


class _EgyptFallback(tzinfo):
    """Africa/Cairo without the tz database (Egypt DST rule since 2023)."""

    _STD = timedelta(hours=2)
    _DST = timedelta(hours=3)

    @staticmethod
    def _last_weekday(year: int, month: int, weekday: int) -> datetime:
        # weekday: Monday=0 ... Friday=4, Thursday=3
        if month == 12:
            last = datetime(year, 12, 31)
        else:
            last = datetime(year, month + 1, 1) - timedelta(days=1)
        return last - timedelta(days=(last.weekday() - weekday) % 7)

    def _is_dst(self, dt: datetime) -> bool:
        naive = dt.replace(tzinfo=None)
        start = self._last_weekday(dt.year, 4, 4)   # last Friday of April
        end = self._last_weekday(dt.year, 10, 3)    # last Thursday of October
        return start <= naive < end

    def utcoffset(self, dt):
        if dt is None:
            return self._STD
        return self._DST if self._is_dst(dt) else self._STD

    def dst(self, dt):
        if dt is None:
            return timedelta(0)
        return timedelta(hours=1) if self._is_dst(dt) else timedelta(0)

    def tzname(self, dt):
        return "EET" if dt is None or not self._is_dst(dt) else "EEST"

    def __repr__(self):
        return "Africa/Cairo (built-in fallback)"


def load_cairo(loader=None):
    """Return a tzinfo for Africa/Cairo; never raise for a missing tz db.

    ``loader`` is injectable for tests simulating a Windows box with no
    tzdata package (loader raising ZoneInfoNotFoundError/ModuleNotFoundError).
    """
    if loader is None:
        if ZoneInfo is None:
            return _EgyptFallback()
        loader = ZoneInfo
    try:
        return loader("Africa/Cairo")
    except Exception:
        return _EgyptFallback()


CAIRO = load_cairo()
