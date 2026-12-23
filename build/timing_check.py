"""Timing check: the chat path must not wait on the engine.

The bug (measured 2026-12-23): the first message in the chat waited ~8 seconds.
The send path asked the engine again on every message — ``running()``,
``version()`` and ``visible_models()``, each an HTTP call with a 2-second
timeout. When the engine was not up yet, that was seconds of waiting before
the message even left.

The fix: the engine state is measured once at startup
(``engine.cache_status`` in ``agent/app.py``) and the chat gate reads that
snapshot (``agent/engine.py: cached_status``). This check proves the gate uses
the snapshot and costs under a second, and that it only reaches for the engine
when no snapshot exists.

Runs with the build's Python (no pytest needed):
    python build/timing_check.py
Exit code 0 = the gate answered from the snapshot, fast, without an engine call.
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import engine as engine_mod  # noqa: E402
from agent.config import Config  # noqa: E402
from agent.loop import Agent  # noqa: E402

BUDGET_MS = 1000.0

tmp = Path(tempfile.mkdtemp(prefix="timing-"))
cfg = Config.load(tmp / "config.toml")
# A local provider the gate will look at, and a model name to compare against.
cfg.providers = [SimpleNamespace(name="ollama", kind="ollama", model="model.gguf")]
cfg.routes = {"chat": "ollama"}
cfg.models_dir = ""

fake_self = SimpleNamespace(cfg=cfg)

touched = {"engine": False}


def note_engine(_root, *a, **k):
    """Stand-in for Engine: records that the gate went to the engine."""
    touched["engine"] = True
    raise RuntimeError("engine reached")


real_find_binary = engine_mod.find_binary
real_engine = engine_mod.Engine
engine_mod.find_binary = lambda _root: Path("/fake/engine/llama-server")
engine_mod.Engine = note_engine  # type: ignore[assignment]


def gate():
    touched["engine"] = False
    t0 = time.perf_counter()
    result = Agent._local_model_gate(fake_self)
    return result, (time.perf_counter() - t0) * 1000, touched["engine"]


try:
    # 1) snapshot says the model is NOT visible -> refuse, from the snapshot
    engine_mod.cache_status({"visible_models": [], "running": False})
    got, ms_missing, went = gate()
    print(f"gate_ms_missing_model={ms_missing:.1f} result={got!r} engine_called={went}")
    if got != "model.gguf" or went:
        print("FAIL: the gate did not report the missing model from the snapshot")
        sys.exit(1)

    # 2) snapshot says it IS visible -> let the message through, from the snapshot
    engine_mod.cache_status({"visible_models": ["model.gguf"], "running": True})
    got, ms_ok, went = gate()
    print(f"gate_ms_model_present={ms_ok:.1f} result={got!r} engine_called={went}")
    if got != "" or went:
        print("FAIL: the gate refused (or asked the engine) with a good snapshot")
        sys.exit(1)

    # 3) no snapshot at all -> it falls back to the engine, which is the old
    #    slow path and must not be the normal one.
    engine_mod._STATUS_SNAPSHOT = None
    engine_mod._STATUS_SNAPSHOT_AT = 0.0
    got, ms_none, went = gate()
    print(f"gate_ms_no_snapshot={ms_none:.1f} result={got!r} engine_called={went}")
    if not went:
        print("FAIL: with no snapshot the gate did not try the engine")
        sys.exit(1)
finally:
    engine_mod.find_binary = real_find_binary
    engine_mod.Engine = real_engine  # type: ignore[assignment]

worst = max(ms_missing, ms_ok)
print(f"worst_gate_ms={worst:.1f} budget_ms={BUDGET_MS:.0f}")
if worst >= BUDGET_MS:
    print("FAIL: the chat gate is still slow")
    sys.exit(1)
print("timing_check OK: chat gate reads the startup snapshot, under 1s")
