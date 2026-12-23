"""Self-check for the operations log: three events, in memory and on disk.

Runs with the build's Python (no pytest needed):
    python build/ops_check.py
Exit code 0 = all three operations are in the buffer and in logs/ops.log.
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import oplog  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="opscheck-"))
inst = oplog.configure(tmp)

# 1) command (hidden PowerShell path uses the same emitter)
oplog.emit("cmd", "powershell (مخفي)", exit=0, ms=42)
# 2) network
oplog.emit("net", "GET huggingface.co", status=200, ms=133)
# 3) download
oplog.emit("dl", "تنزيل", pct=100, done=1024, total=1024)
# a secret must never survive
oplog.emit("error", "فشل بمفتاح ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789", level="error")

kinds = {e["kind"] for e in inst.tail(0, limit=100)}
missing = {"cmd", "net", "dl"} - kinds
if missing:
    print("FAIL missing in buffer:", missing)
    sys.exit(1)

lines = (tmp / "logs" / "ops.log").read_text(encoding="utf-8").strip().splitlines()
if len(lines) < 4:
    print("FAIL file has", len(lines), "lines")
    sys.exit(1)
parsed = [json.loads(line) for line in lines]
if {e["kind"] for e in parsed} - {"cmd", "net", "dl", "error"}:
    print("FAIL unexpected kinds in file")
    sys.exit(1)

blob = (tmp / "logs" / "ops.log").read_text(encoding="utf-8")
if "ABCDEFGHIJKLMNOP" in blob:
    print("FAIL a secret reached the log file")
    sys.exit(1)

print("ops_check OK: events=%d kinds=%s file_lines=%d secret_gone=%s"
      % (len(parsed), ",".join(sorted(kinds)), len(lines),
         "ABCDEFGHIJKLMNOP" not in blob))
