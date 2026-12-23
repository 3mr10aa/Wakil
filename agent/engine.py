"""The model engine, inside the app's own folder.

Amr's rule for this build (Telegram, 2026-12-21): one app, one folder, nothing
installed beside it. Until now the engine was Ollama installed separately and
found on PATH; a missing Ollama meant a chat that refused with an install line.
Now the engine is a file inside the app folder:

    <app>\\engine\\ollama.exe      the engine itself (plus its lib\\ folder)
    <app>\\engine\\models\\         every model it downloads, in the same folder

This module owns that: where the binary is, where the models go, whether it is
running, and starting/stopping it with the app. It never downloads anything
(the installer does that) and it never pretends: with no binary and no
listening engine, ``status()`` says so and the router refuses by name.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

ENGINE_DIRNAME = "engine"
DEFAULT_BASE_URL = "http://127.0.0.1:11434"


def engine_dir(root: Path) -> Path:
    return Path(root) / ENGINE_DIRNAME


def models_dir(root: Path) -> Path:
    return engine_dir(root) / "models"


# ── لقطة حالة المحرك: تُقاس مرة، وتُقرأ فورًا ────────────────────────────
# عيب مقيس (2026-12-23): أول رسالة في الشات كانت تستنى ~٨ ثواني، لأن مسار
# الإرسال كان بيسأل المحرك من جديد (running + version + visible_models =
# تلات نداءات HTTP بمهلة ٢ ثانية لكل واحد). الحالة بتتقاس مرة واحدة عند
# البدء وبتتحفظ هنا، والشات بيقرا اللقطة بدل ما يسأل تاني.
_STATUS_LOCK = threading.Lock()
_STATUS_SNAPSHOT: dict | None = None
_STATUS_SNAPSHOT_AT: float = 0.0
STATUS_SNAPSHOT_MAX_AGE = 6 * 3600


def cache_status(state: dict) -> dict:
    """Store the engine state measured once at startup."""
    global _STATUS_SNAPSHOT, _STATUS_SNAPSHOT_AT
    with _STATUS_LOCK:
        _STATUS_SNAPSHOT = dict(state or {})
        _STATUS_SNAPSHOT_AT = time.time()
        return dict(_STATUS_SNAPSHOT)


def cached_status(max_age: float | None = STATUS_SNAPSHOT_MAX_AGE) -> dict | None:
    """The startup snapshot, or None when nothing was measured (or too old)."""
    with _STATUS_LOCK:
        state = dict(_STATUS_SNAPSHOT) if _STATUS_SNAPSHOT is not None else None
        at = _STATUS_SNAPSHOT_AT
    if state is None:
        return None
    age = time.time() - at
    if max_age is not None and age > max_age:
        return None
    state["cached_at"] = at
    state["cache_age_s"] = round(age, 3)
    return state


def binary_name() -> str:
    return "ollama.exe" if os.name == "nt" else "ollama"


def find_binary(root: Path, env: dict[str, str] | None = None) -> Path | None:
    """The engine inside the app folder — and nothing else.

    Amr's rule (21 Dec): the product carries its own engine and never borrows
    the one in his user profile. A missing engine is a fault to report, not a
    reason to reach for somebody else's, so there is no PATH search here any
    more. The ``env`` argument is kept for callers that pass it; it is unused.
    """
    bundled = engine_dir(root) / binary_name()
    try:
        if bundled.is_file():
            return bundled
    except OSError:
        pass
    return None


def _free_port(start: int = 11500, limit: int = 60) -> int:
    import socket as _socket
    for port in range(start, start + limit):
        try:
            with _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", port))
            return port
        except OSError:
            continue
    return 0


def _get_json(url: str, timeout: float = 1.5) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 local
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


@dataclass
class Engine:
    """One engine per app folder, started with the app and stopped with it."""

    root: Path
    base_url: str = DEFAULT_BASE_URL
    # Explicit models folder (config `[agent] models_dir`). Empty = engine/models.
    models: Path | None = None
    # An engine already installed elsewhere on this machine.
    binary_path: Path | None = None
    process: subprocess.Popen | None = field(default=None, repr=False)
    # حالة إعادة التشغيل: مرة واحدة، وبعدها بنقول إننا وقفنا.
    restarts: int = 0
    gave_up: bool = False

    # ------------------------------------------------------------- log
    def log_path(self) -> Path:
        """سجل المحرك في مجلد بيانات التطبيق، يوم بيوم — مش كونسول."""
        import datetime as _dt
        logs = Path(self.root) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        return logs / ("engine-%s.log" % _dt.date.today().strftime("%Y%m%d"))

    def _log(self, line: str) -> None:
        try:
            with open(self.log_path(), "a", encoding="utf-8") as handle:
                handle.write("%s %s\n" % (time.strftime("%H:%M:%S"), line))
        except OSError:
            pass

    # ------------------------------------------------------------- status
    def version(self) -> str | None:
        payload = _get_json(f"{self.base_url}/api/version")
        if payload and payload.get("version"):
            return str(payload["version"])
        return None

    def running(self) -> bool:
        return self.version() is not None

    def visible_models(self) -> list[str] | None:
        """What the engine itself says it has. None = it did not answer."""
        payload = _get_json(f"{self.base_url}/api/tags", timeout=2.0)
        if not payload:
            return None
        return sorted({str(m.get("name", "")) for m in payload.get("models", [])})

    def owns_engine(self) -> bool:
        """True only for an engine this process started."""
        return bool(self.process and self.process.poll() is None)

    def binary(self) -> Path | None:
        """Our engine in the app folder. A configured system engine is ignored."""
        return find_binary(self.root)

    def status(self) -> dict:
        binary = self.binary()
        return {
            "bundled": bool(binary and engine_dir(self.root) in binary.parents),
            "binary": str(binary) if binary else "",
            "running": self.running(),
            "version": self.version() if binary else None,
            "models_dir": str(self.models or models_dir(self.root)),
            "base_url": self.base_url,
            "owned": bool(self.process and self.process.poll() is None),
            "visible_models": self.visible_models(),
            # إعادة التشغيل: مرة واحدة بس، وبعدها بنقول إننا وقفنا.
            "restarts": int(getattr(self, "restarts", 0)),
            "gave_up": bool(getattr(self, "gave_up", False)),
            "log": str(self.log_path()),
        }

    # ---------------------------------------------------------- lifecycle
    def start(self, timeout: float = 40.0) -> dict:
        """Start our own engine, with our own models folder, and prove it.

        An engine already answering on the port may be someone else's — it will
        have its own OLLAMA_MODELS and cannot see our models, which is exactly
        how a complete model store looked missing. So an engine we did not start
        is not trusted: we take a free port and start ours there.
        """
        if self.running() and self.owns_engine():
            return {"started": False, "reason": "already_running", **self.status()}
        # منفذنا إحنا دايماً — مش 11434، حتى لو حد شغال عليه.
        # (لو المتصل حدّد base_url بنفسه، بنحترمه: ده مسار الاختبارات.)
        if not getattr(self, "_own_port", 0) and self.base_url == DEFAULT_BASE_URL:
            port = _free_port()
            if port:
                self._own_port = port
                self.base_url = f"http://127.0.0.1:{port}"
        binary = self.binary()
        if binary is None:
            return {"started": False,
                    "reason": "no_engine",
                    "message": (f"مفيش محرك موديلات في {engine_dir(self.root)} — "
                                "المثبّت بيحطه جوّه مجلد التطبيق."),
                    **self.status()}
        models = Path(self.models) if self.models else models_dir(self.root)
        models.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["OLLAMA_MODELS"] = str(models)   # everything stays in our folder
        port = getattr(self, "_own_port", 0) or _free_port()
        env["OLLAMA_HOST"] = f"127.0.0.1:{port}"
        flags = 0
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            # مخرجات المحرك بتتكتب في ملفه هو، فمفيش نافذة سودة ومفيش ضياع سبب.
            log = open(self.log_path(), "a", encoding="utf-8", errors="replace")
            self._log_handle = log
            self.process = subprocess.Popen(
                [str(binary), "serve"], env=env, cwd=str(engine_dir(self.root)),
                stdout=log, stderr=subprocess.STDOUT,
                creationflags=flags)
        except OSError as exc:
            return {"started": False, "reason": "spawn_failed",
                    "message": f"تشغيل المحرك فشل: {exc}", **self.status()}
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.running():
                globals()["_CURRENT"] = self
                self._log("engine up on %s, models %s" % (self.base_url, models))
                self._start_monitor()
                return {"started": True, "reason": "started", **self.status()}
            if self.process.poll() is not None:
                return {"started": False, "reason": "exited",
                        "message": (f"المحرك خرج بكود {self.process.returncode} "
                                    "قبل ما يرد — شوف engine\\logs لو موجود."),
                        **self.status()}
            time.sleep(0.4)
        return {"started": False, "reason": "timeout",
                "message": f"المحرك ما ردش في {int(timeout)} ثانية.", **self.status()}

    def _start_monitor(self) -> None:
        """مراقبة كل ١٥ ثانية: لو مات، بنعيد تشغيله مرة واحدة وبنسجل السبب."""
        if getattr(self, "_monitor", None) is not None:
            return
        self.restarts = int(getattr(self, "restarts", 0))
        self.gave_up = False

        def _watch():
            while True:
                time.sleep(15)
                outcome = self._monitor_tick()
                if outcome.get("stop"):
                    return

        thread = threading.Thread(target=_watch, daemon=True)
        self._monitor = thread
        thread.start()

    def _monitor_tick(self) -> dict:
        """خطوة مراقبة واحدة — قابلة للتست من غير ما ننتظر ١٥ ثانية."""
        proc = self.process
        if proc is None:
            return {"stop": True, "reason": "no_process"}
        code = proc.poll()
        if code is None:
            return {"stop": False, "reason": "alive"}
        self._log("engine exited with code %s" % code)
        if int(getattr(self, "restarts", 0)) >= 1:
            self.gave_up = True
            self._log("engine died twice; not restarting again")
            return {"stop": True, "reason": "gave_up", "code": code}
        self.restarts = int(getattr(self, "restarts", 0)) + 1
        self._log("restarting engine once (restart %d)" % self.restarts)
        result = self.start()
        self._log("restart result: %s" % result.get("reason"))
        return {"stop": False, "reason": "restarted",
                "started": result.get("started"), "code": code}

    def stop(self) -> bool:
        """Stop the engine we started. An engine we did not start is left alone."""
        if self.process is None or self.process.poll() is not None:
            return False
        try:
            self.process.terminate()
            self.process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            try:
                self.process.kill()
            except OSError:
                pass
        self.process = None
        return True

    def ensure(self) -> dict:
        """Our engine, or ours started now — never someone else's."""
        if self.running() and self.owns_engine():
            return {"started": False, "reason": "already_running", **self.status()}
        return self.start()


def current() -> "Engine | None":
    """The engine this process started, if any (for moving the models folder)."""
    return globals().get("_CURRENT")


# ── المحرك المدمج (2026-12-22): llama.cpp جوّه التطبيق، بلا أولاما ─────────
# الأولاما لسه موجود فوق في الملف ده لحد ما المسار الجديد يتقاس ويبقى أخضر.
# ده مدخل المسار الجديد: نفس مجلد التطبيق، نفس مجلد الموديلات.
def local_engine(root: Path, *, model: Path | None = None, n_ctx: int = 8192):
    """EngineServer على محركنا المدمج — مش على 11434 ومش على أي تطبيق خارجي."""
    from .engine_local import EnginePaths, EngineServer
    return EngineServer(EnginePaths(Path(root)), model=model, n_ctx=n_ctx)


def local_status(root: Path) -> dict:
    """حالة المحرك المدمج للعرض: متاح ولا لأ، وليه، ومن غير أي مفتاح."""
    from .engine_local import EnginePaths, available
    paths = EnginePaths(Path(root))
    ok, why = available(paths)
    models = []
    if paths.models_dir.exists():
        models = sorted(p.name for p in paths.models_dir.glob("*.gguf"))
    return {"embedded": ok, "why": why,
            "engine_dir": str(paths.engine_dir),
            "models": models,
            "server": (paths.engine_dir / "llama-server.exe").is_file()}
