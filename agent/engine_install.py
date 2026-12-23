"""Bringing the engine in — after the window is up, resumable, visible.

The installer no longer carries the 1.8 GB engine archive. It builds a working
app fast, and the heavy part happens where he can watch it: on first run, in
the background, with a progress line in the window.

Three rules this module exists to enforce:

* **The window never waits for the download.** ``start()`` returns immediately
  and the work happens on a thread; the app is usable while it runs.
* **A dropped connection resumes.** Bytes already on disk are kept in
  ``.part`` and the next attempt asks for the rest with a Range request
  instead of starting from zero.
* **It says what it is doing.** ``status()`` always answers with a phase, how
  much is left, and whether it is waiting rather than dead.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .engine import ENGINE_DIRNAME, binary_name, engine_dir

DEFAULT_URL = ("https://github.com/ollama/ollama/releases/latest/download/"
               "ollama-windows-amd64.zip")

IDLE, DOWNLOADING, EXTRACTING, READY, FAILED = (
    "idle", "downloading", "extracting", "ready", "failed")


@dataclass
class EngineInstaller:
    root: Path
    url: str = DEFAULT_URL
    archive_name: str = "ollama-windows-amd64.zip"
    opener: object = None            # injectable for tests
    _state: dict = field(default_factory=dict, repr=False)
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _thread: threading.Thread | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self._state = {"phase": IDLE, "received": 0, "total": 0, "percent": 0,
                       "message": "", "resumable": True, "at": ""}
        self.archive_name = self.archive_name or "engine.zip"

    # ----------------------------------------------------------------- paths
    @property
    def archive(self) -> Path:
        return Path(self.root) / ".cache" / self.archive_name

    @property
    def partial(self) -> Path:
        return self.archive.with_suffix(self.archive.suffix + ".part")

    def installed(self) -> bool:
        try:
            return (engine_dir(self.root) / binary_name()).is_file()
        except OSError:
            return False

    # ---------------------------------------------------------------- status
    def status(self) -> dict:
        with self._lock:
            state = dict(self._state)
        state["installed"] = self.installed()
        state["binary"] = str(engine_dir(self.root) / binary_name())
        state["archive"] = str(self.archive)
        state["partial_bytes"] = self.partial.stat().st_size \
            if self.partial.exists() else 0
        state["running"] = bool(self._thread and self._thread.is_alive())
        if state["phase"] == DOWNLOADING and not state["running"]:
            # a thread that died without saying so must not look like progress
            state["phase"] = FAILED
            state["message"] = state["message"] or "التنزيل وقف من غير سبب مكتوب."
        return state

    def _set(self, **fields) -> None:
        with self._lock:
            self._state.update(fields)
            self._state["at"] = time.strftime("%Y-%m-%dT%H:%M:%S")

    # ------------------------------------------------------------- lifecycle
    def start(self) -> dict:
        """Start in the background. Returns at once — never blocks the window."""
        if self.installed():
            self._set(phase=READY, percent=100, message="المحرك موجود بالفعل.")
            return self.status()
        with self._lock:
            if self._thread and self._thread.is_alive():
                return self.status()
            self._set(phase=DOWNLOADING, received=0, total=0, percent=0,
                      message="بننزّل المحرك…")
            self._thread = threading.Thread(target=self._run, name="engine-install",
                                            daemon=True)
            self._thread.start()
        return self.status()

    def wait(self, timeout: float = 120.0) -> dict:
        """For tests and the CLI: block until the background work ends."""
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        return self.status()

    def _run(self) -> None:
        try:
            archive = self._download()
            self._set(phase=EXTRACTING, percent=100,
                      message="بينفك في مجلد التطبيق…")
            self._extract(archive)
            if not self.installed():
                raise RuntimeError("الحزمة اتفكت بس ollama.exe مش موجود فيها")
            self._set(phase=READY, message="المحرك جاهز.", percent=100)
        except Exception as exc:  # a failure here must not kill the app
            self._set(phase=FAILED, message=f"{type(exc).__name__}: {exc}")

    # -------------------------------------------------------------- download
    def _open(self, request):
        opener = self.opener or urllib.request.urlopen
        return opener(request, timeout=60)

    def _download(self) -> Path:
        self.archive.parent.mkdir(parents=True, exist_ok=True)
        if self.archive.is_file() and self.archive.stat().st_size > 0:
            self._set(phase=DOWNLOADING, message="الحزمة موجودة من محاولة سابقة.")
            return self.archive
        have = self.partial.stat().st_size if self.partial.exists() else 0
        request = urllib.request.Request(self.url)
        if have:
            request.add_header("Range", f"bytes={have}-")
            self._set(message=f"بنكمّل من {have // (1024 * 1024)} ميجا اتنزّلت قبل كده…")
        try:
            response = self._open(request)
        except urllib.error.HTTPError as exc:
            if exc.code == 416:      # we already have everything
                self.partial.replace(self.archive)
                return self.archive
            raise
        status = getattr(response, "status", 200)
        if have and status == 200:
            # the server ignored Range: start over, and say so rather than
            # silently appending to a file that would end up corrupt
            have = 0
            self._set(resumable=False,
                      message="السيرفر مش بيدعم الاستكمال — بنبدأ من الأول.")
        length = int(response.headers.get("Content-Length") or 0)
        total = length + have
        self._set(total=total, received=have,
                  percent=int(100 * have / total) if total else 0)
        mode = "ab" if have else "wb"
        with open(self.partial, mode) as handle:
            while True:
                chunk = response.read(262_144)
                if not chunk:
                    break
                handle.write(chunk)
                have += len(chunk)
                self._set(received=have,
                          percent=int(100 * have / total) if total else 0,
                          message=(f"بننزّل المحرك… {have // (1024*1024)}"
                                   f"/{total // (1024*1024)} ميجا"))
        if total and have < total:
            raise RuntimeError(f"التنزيل وقف عند {have} من {total} بايت — "
                               "هيكمّل من هنا في المرة الجاية")
        self.partial.replace(self.archive)
        return self.archive

    # -------------------------------------------------------------- extract
    def _extract(self, archive: Path) -> None:
        target = engine_dir(self.root)
        target.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(target)
        # some builds nest everything inside a folder
        binary = target / binary_name()
        if not binary.is_file():
            for candidate in target.rglob(binary_name()):
                for item in candidate.parent.iterdir():
                    if item.is_dir():
                        continue
                    item.replace(target / item.name)
                break
        (target / "models").mkdir(parents=True, exist_ok=True)
        try:
            archive.unlink()
        except OSError:
            pass


def installer_state(root: Path) -> dict:
    """Read-only view for the window, without starting anything."""
    return EngineInstaller(Path(root)).status()
