"""Reaching the app from anywhere, with nothing else installed.

Amr's condition (21 Dec): from anywhere, in any circumstance, and one app, one
folder. A separate Tailscale install fails that: it is a second product he has
to configure, and its driver needs admin.

So the app carries its own tunnel client: ``cloudflared`` — one static binary,
no driver, no admin, outbound only, so no router changes and no port to open.
It lives in the app folder and this module owns its lifecycle, the same way
``agent.engine`` owns the model engine:

    <app>\\tunnel\\cloudflared.exe
    <app>\\data\\tunnel.json        which mode, which address (never the token)
    <app>\\data\\tunnel-token       the named-tunnel token, 0600 where the OS allows

Two paths, one screen:

* **quick** — ``cloudflared tunnel --url http://127.0.0.1:<port>``. Zero setup,
  works the moment the app starts, and the address changes on every start.
  Fine for a first run, useless as the address he types on his phone daily.
* **named** — a tunnel he owns, run with its token, on a hostname that never
  changes. That is the one he lives on; the quick tunnel is only the fallback,
  and ``status()`` says which one is live so the screen can say it too.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

TUNNEL_DIRNAME = "tunnel"
_QUICK_URL = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")


def tunnel_dir(root: Path) -> Path:
    return Path(root) / TUNNEL_DIRNAME


def binary_name() -> str:
    return "cloudflared.exe" if os.name == "nt" else "cloudflared"


def find_binary(root: Path, env: dict[str, str] | None = None) -> Path | None:
    """The tunnel client inside the app folder, else one already on PATH."""
    env = dict(os.environ if env is None else env)
    bundled = tunnel_dir(root) / binary_name()
    try:
        if bundled.is_file():
            return bundled
    except OSError:
        pass
    for folder in env.get("PATH", "").split(os.pathsep):
        if not folder:
            continue
        candidate = Path(folder) / binary_name()
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def state_path(root: Path) -> Path:
    return Path(root) / "data" / "tunnel.json"


def token_path(root: Path) -> Path:
    return Path(root) / "data" / "tunnel-token"


def read_state(root: Path) -> dict:
    try:
        return json.loads(state_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(root: Path, payload: dict) -> None:
    path = state_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                    encoding="utf-8")


@dataclass
class Tunnel:
    """One tunnel process, started and stopped with the app."""

    root: Path
    port: int = 8765
    process: subprocess.Popen | None = field(default=None, repr=False)
    mode: str = ""
    url: str = ""
    _reader: threading.Thread | None = field(default=None, repr=False)

    # ------------------------------------------------------------- status
    def binary(self) -> Path | None:
        return find_binary(self.root)

    def running(self) -> bool:
        return bool(self.process and self.process.poll() is None)

    def status(self) -> dict:
        state = read_state(self.root)
        mode = self.mode or state.get("mode", "")
        url = self.url or state.get("url", "")
        return {
            "available": self.binary() is not None,
            "binary": str(self.binary() or ""),
            "running": self.running(),
            "mode": mode,
            "url": url,
            "stable": bool(mode == "named" and url),
            "has_token": token_path(self.root).is_file(),
            "note": ("" if not mode else
                     ("عنوان ثابت" if mode == "named" else
                      "عنوان مؤقت بيتغيّر مع كل تشغيل")),
        }

    # ---------------------------------------------------------- lifecycle
    def _spawn(self, args: list[str]) -> subprocess.Popen:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        return subprocess.Popen(
            args, cwd=str(tunnel_dir(self.root)),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, creationflags=flags)

    def start_quick(self, timeout: float = 45.0) -> dict:
        """Zero-setup tunnel. Returns the address it got, or why it did not."""
        binary = self.binary()
        if binary is None:
            return {"started": False, "reason": "no_client",
                    "message": (f"مفيش عميل النفق في {tunnel_dir(self.root)} — "
                                "المثبّت بيحطه جوّه مجلد التطبيق."),
                    **self.status()}
        if self.running():
            return {"started": False, "reason": "already_running", **self.status()}
        try:
            self.process = self._spawn([str(binary), "tunnel", "--no-autoupdate",
                                        "--url", f"http://127.0.0.1:{self.port}"])
        except OSError as exc:
            return {"started": False, "reason": "spawn_failed",
                    "message": f"تشغيل النفق فشل: {exc}", **self.status()}
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self._readline(1.0)
            if line is None:
                if self.process.poll() is not None:
                    code = self.process.returncode
                    self._discard()
                    return {"started": False, "reason": "exited",
                            "message": (f"عميل النفق خرج بكود {code}"
                                        " قبل ما يدّي عنوان."), **self.status()}
                continue
            found = _QUICK_URL.search(line)
            if found:
                self.mode = "quick"
                self.url = found.group(0)
                write_state(self.root, {"mode": "quick", "url": self.url,
                                        "port": self.port,
                                        "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
                return {"started": True, "reason": "started", **self.status()}
        self._discard()
        return {"started": False, "reason": "timeout",
                "message": f"النفق ما ادّاش عنوان في {int(timeout)} ثانية.",
                **self.status()}

    def start_named(self, token: str, hostname: str, timeout: float = 45.0) -> dict:
        """Stable tunnel from a token. The token is written to disk, never logged."""
        binary = self.binary()
        token = (token or "").strip()
        if binary is None:
            return {"started": False, "reason": "no_client", **self.status()}
        if not token:
            return {"started": False, "reason": "no_token",
                    "message": "النفق الثابت محتاج توكن من Cloudflare.",
                    **self.status()}
        if self.running():
            return {"started": False, "reason": "already_running", **self.status()}
        path = token_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token, encoding="utf-8")
        try:  # the token is a credential; tighten it where the OS allows it
            os.chmod(path, 0o600)
        except OSError:
            pass
        try:
            self.process = self._spawn([str(binary), "tunnel", "--no-autoupdate",
                                        "run", "--token", token])
        except OSError as exc:
            return {"started": False, "reason": "spawn_failed",
                    "message": f"تشغيل النفق فشل: {exc}", **self.status()}
        deadline = time.time() + timeout
        while time.time() < deadline:
            line = self._readline(1.0)
            if line is None:
                if self.process.poll() is not None:
                    code = self.process.returncode
                    self._discard()
                    return {"started": False, "reason": "exited",
                            "message": (f"عميل النفق خرج بكود {code}"
                                        " — التوكن أو الاسم غلط."), **self.status()}
                continue
            # السطر اللي بيعني اتصال فعلي عند cloudflared. «Connection» لوحدها
            # بتظهر في أسطر أخطاء كتير، وكانت بتخلي الشاشة تقول «عنوان ثابت»
            # والنفق مش قايم أصلًا.
            if "Registered tunnel connection" in line:
                self.mode = "named"
                self.url = hostname
                write_state(self.root, {"mode": "named", "url": hostname,
                                        "port": self.port,
                                        "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
                return {"started": True, "reason": "started", **self.status()}
        self._discard()
        return {"started": False, "reason": "timeout",
                "message": f"النفق ما اتصلش في {int(timeout)} ثانية.", **self.status()}

    def _discard(self) -> None:
        """محاولة فاشلة مابتسيبش عملية وراها.

        قبل كده، نفق اتأخر كان يفضل شغال، وكل محاولة تانية ترد
        «already_running» — فالزرار يبان ميت والمستخدم يعيد تشغيل التطبيق.
        """
        proc, self.process = self.process, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        except (OSError, ValueError):
            pass

    def _readline(self, timeout: float) -> str | None:
        """One line from the client, or None if nothing came in time."""
        if self.process is None or self.process.stdout is None:
            return None
        result: list[str] = []

        def read():
            try:
                line = self.process.stdout.readline()
            except (OSError, ValueError):
                line = ""
            if line:
                result.append(line)

        thread = threading.Thread(target=read, daemon=True)
        thread.start()
        thread.join(timeout)
        return result[0] if result else None

    def save_named(self, token: str, hostname: str) -> dict:
        """Save the two values a stable tunnel needs, without starting it.

        The permanent address can be switched on later — no rebuild — once the
        domain resolves; this is the switch's storage.
        """
        token = (token or "").strip()
        hostname = (hostname or "").strip()
        if not token or not hostname:
            return {"ok": False, "reason": "no_token",
                    "message": "محتاج التوكن واسم النطاق الاتنين."}
        path = token_path(self.root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token, encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        write_state(self.root, {"mode": "named", "url": hostname,
                                "port": self.port,
                                "saved": time.strftime("%Y-%m-%dT%H:%M:%S")})
        return {"ok": True, "mode": "named", "url": hostname,
                "message": "اتحفظوا — أول تشغيل جاي هيفتح النفق الثابت."}

    def stop(self) -> bool:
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
        self.mode = ""
        self.url = ""
        return True
