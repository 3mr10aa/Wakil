"""Secret redaction for logs, traces, errors and audit exports (v0.5).

API keys live in environment variables only. Anything that might be
printed, stored in the action ledger, or exported passes through here.
"""
from __future__ import annotations

import os
import re

_PATTERNS = [
    (re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"), "sk-ant-***"),
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{6,}"), r"\1***"),
    (re.compile(r"(?i)((?:api[_-]?key|token|secret|password|passwd|authorization)"
                r"\s*[:=]\s*)[^\s,;\"']+"), r"\1***"),
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_\-]{30,}\b"), "***telegram-token***"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "AKIA***"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"), "gh_***"),
]

_SECRET_ENV_HINTS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL")


def _env_secret_values() -> list[str]:
    values = []
    for name, value in os.environ.items():
        if value and len(value) >= 6 and any(h in name.upper() for h in _SECRET_ENV_HINTS):
            values.append(value)
    return sorted(values, key=len, reverse=True)


def redact(text) -> str:
    """Return text with known secret shapes and live env secret values masked."""
    out = "" if text is None else str(text)
    for value in _env_secret_values():
        if value in out:
            out = out.replace(value, "***")
    for pattern, repl in _PATTERNS:
        out = pattern.sub(repl, out)
    return out


def redact_obj(obj):
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: ("***" if any(h in str(k).upper() for h in _SECRET_ENV_HINTS)
                    else redact_obj(v)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj


def clean_env(extra: dict | None = None) -> dict:
    """Environment for child processes: no secrets, no PYTHONPATH injection."""
    keep = {"PATH", "HOME", "USER", "USERNAME", "SYSTEMROOT", "WINDIR", "TEMP",
            "TMP", "LANG", "LC_ALL", "TZ", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if extra:
        env.update(extra)
    return env
