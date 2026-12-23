"""Diagnostics (v1.0.7): a failure must leave a record someone can read.

The Android client now replaces any send failure with one calm sentence, which
is right for the conversation and wrong for diagnosis. This module is the other
half: every provider failure is written as one JSON line under
``<data_dir>/logs/errors-YYYYMMDD.jsonl`` with the upstream status, the upstream
body excerpt and where it happened. Secrets are redacted before writing, and the
file is size-capped so it cannot grow without bound.

Nothing here is a secret store: keys never enter these lines because the code
that raises the error never carries them, and `redact` is applied anyway.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from .redact import redact

_LOCK = threading.Lock()
_MAX_BYTES = 5 * 1024 * 1024


def log_dir(cfg) -> Path:
    return Path(cfg.data_dir) / "logs"


def errors_path(cfg, when: float | None = None) -> Path:
    stamp = time.strftime("%Y%m%d", time.localtime(when or time.time()))
    return log_dir(cfg) / f"errors-{stamp}.jsonl"


def record(cfg, kind: str, detail: str = "", status: int = 0,
           url: str = "", provider: str = "", extra: dict | None = None) -> str:
    """Append one failure line. Returns the file path (empty on failure).

    Never raises: a diagnostic that can break the turn is worse than none.
    """
    try:
        path = errors_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.stat().st_size > _MAX_BYTES:
                rotated = path.with_suffix(".1.jsonl")
                os.replace(path, rotated)
        except OSError:
            pass
        line = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "kind": str(kind)[:40],
            "status": int(status or 0),
            "url": redact(str(url or ""))[:300],
            "provider": str(provider or "")[:80],
            "detail": redact(str(detail or ""))[:600],
        }
        if extra:
            line["extra"] = {str(k)[:40]: redact(str(v))[:300]
                             for k, v in list(extra.items())[:10]}
        with _LOCK:
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False) + "\n")
        return str(path)
    except Exception:
        return ""


def last_errors(cfg, limit: int = 20) -> list[dict]:
    """The newest failure lines, for the status page or a support request."""
    path = errors_path(cfg)
    if not path.is_file():
        return []
    out: list[dict] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    out.append(json.loads(raw))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return out[-int(limit):]
