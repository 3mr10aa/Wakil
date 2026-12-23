"""سجل العمليات: بث حي في الشاشة + ملف دوّار على القرص، بلا أي سر.

كل حدث له: وقت، مستوى (info/warn/error)، نوع (cmd/net/dl/engine/error)،
ونص واحد قصير + حقول رقمية. ممنوع تتكتب مفاتيح أو توكنات أو محتوى رسائل:
القيم الحساسة بتتشال قبل ما توصل للسجل، ولو لازم يظهر مفتاح يظهر أول ٤ حروف بس.

الملف: <root>/logs/ops.log، وبيدور على ops.log.1 لما يعدّي الحد.
"""
from __future__ import annotations

import json
import re
import threading
import time
from collections import deque
from pathlib import Path

MAX_BYTES = 2 * 1024 * 1024        # 2 ميجا لكل ملف
BACKUPS = 2                         # ops.log + ops.log.1 + ops.log.2
MAX_MEMORY = 500                    # آخر ٥٠٠ حدث في الذاكرة للبث الحي

_SECRET_PATTERNS = [
    re.compile(r"(?i)\b(ghp_[A-Za-z0-9]{8,}|github_pat_[A-Za-z0-9_]{8,})"),
    re.compile(r"(?i)\b(sk-[A-Za-z0-9]{8,})"),
    re.compile(r"(?i)\b(xox[baprs]-[A-Za-z0-9-]{6,})"),
    re.compile(r"(?i)\b([0-9]{6,}:[A-Za-z0-9_-]{20,})"),        # توكن بوت تليجرام
    re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._-]{8,}"),
    re.compile(r"(?i)(api[_-]?key|token|password|secret)(\s*[=:]\s*)(\S{4,})"),
]

_LEVELS = ("info", "warn", "error")


def redact(text: str) -> str:
    """يشيل أي سر من نص قبل ما يتكتب أو يتعرض. أول ٤ حروف بس لو لازم يبان."""
    out = str(text or "")
    for pat in _SECRET_PATTERNS[:5]:
        out = pat.sub(lambda m: (m.group(1)[:4] + "…") if m.lastindex else "…", out)
    out = _SECRET_PATTERNS[5].sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)[:4]}…", out)
    return out


class OpsLog:
    def __init__(self, root: Path | str, *, max_bytes: int = MAX_BYTES,
                 backups: int = BACKUPS) -> None:
        self.root = Path(root)
        self.dir = self.root / "logs"
        self.path = self.dir / "ops.log"
        self.max_bytes = max_bytes
        self.backups = backups
        self._lock = threading.RLock()
        self._seq = 0
        self._events: deque[dict] = deque(maxlen=MAX_MEMORY)

    # -- الكتابة --------------------------------------------------------
    def _rotate(self) -> None:
        try:
            if not self.path.is_file() or self.path.stat().st_size < self.max_bytes:
                return
            for i in range(self.backups - 1, 0, -1):
                src = self.dir / f"ops.log.{i}"
                dst = self.dir / f"ops.log.{i + 1}"
                if src.is_file():
                    src.replace(dst)
            self.path.replace(self.dir / "ops.log.1")
        except OSError:
            pass

    def emit(self, kind: str, message: str, *, level: str = "info", **fields) -> dict:
        level = level if level in _LEVELS else "info"
        with self._lock:
            self._seq += 1
            event = {"seq": self._seq, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                     "level": level, "kind": str(kind)[:24],
                     "message": redact(message)[:400]}
            for key, value in fields.items():
                if isinstance(value, (int, float, bool)) or value is None:
                    event[str(key)[:24]] = value
                else:
                    event[str(key)[:24]] = redact(str(value))[:200]
            self._events.append(event)
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                self._rotate()
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(event, ensure_ascii=False) + "\n")
            except OSError:
                pass
            return event

    # -- القراءة --------------------------------------------------------
    def tail(self, since: int = 0, *, level: str = "", query: str = "",
             limit: int = 200) -> list[dict]:
        with self._lock:
            rows = [e for e in self._events if e["seq"] > since]
        if level:
            rows = [e for e in rows if e["level"] == level]
        if query:
            needle = query.strip().lower()
            rows = [e for e in rows
                    if needle in e["message"].lower() or needle in e["kind"].lower()]
        return rows[-limit:]

    def count(self) -> int:
        with self._lock:
            return self._seq

    def file_info(self) -> dict:
        try:
            size = self.path.stat().st_size if self.path.is_file() else 0
        except OSError:
            size = 0
        return {"path": str(self.path), "size": size, "dir": str(self.dir)}


_INSTANCE: OpsLog | None = None


def configure(root: Path | str) -> OpsLog:
    global _INSTANCE
    _INSTANCE = OpsLog(root)
    return _INSTANCE


def log() -> OpsLog | None:
    return _INSTANCE


def emit(kind: str, message: str, *, level: str = "info", **fields) -> dict | None:
    """نقطة النداء الموحّدة: لو السجل مش متظبّط، مفيش حاجة تحصل وخلاص."""
    inst = _INSTANCE
    if inst is None:
        return None
    try:
        return inst.emit(kind, message, level=level, **fields)
    except Exception:
        return None
