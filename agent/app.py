"""Desktop window mode — one window, one process, no browser tab.

Amr asked for this by name (Telegram voice note, 2026-12-21 16:22): one
installed app whose window *is* the program, "not forever working through a
web interface". ``python -m agent app`` — and ``Wakil.exe``, which is this
same code frozen — starts the ordinary server and puts one window on it.

The window chain, first that works, each step written to ``logs/app.log``:

  1. WebView2 through ``pywebview`` — an embedded window, no browser around it.
  2. Edge (or Chrome) in ``--app`` mode — a chrome-less window: no tabs, no
     address bar, its own taskbar button.
  3. the default browser — last resort, logged as a fallback so nobody
     mistakes it for the intended path.

The server is unchanged; the window is only a view of it. The desktop window
signs in through a one-time token minted in this process (see
``server.make_server(desktop_token=...)``), so the owner never types a pairing
code into his own machine and a 12-hour session expiring cannot lock him out
of his own window.
"""
from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

APP_TITLE = "وكيلي"
# A marker that only this app's UI carries, used to recognise a running instance.
UI_MARKER = "وكيل عمرو"
WINDOW_SIZE = (1180, 820)

# Edge ships with Windows 10/11; Chrome and Brave are only nicer fallbacks.
_BROWSER_CANDIDATES = (
    ("edge", "msedge.exe", (
        r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe",
        r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe",
        r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe",
    )),
    ("chrome", "chrome.exe", (
        r"%ProgramFiles%\Google\Chrome\Application\chrome.exe",
        r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
    )),
    ("brave", "brave.exe", (
        r"%ProgramFiles%\BraveSoftware\Brave-Browser\Application\brave.exe",
        r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe",
    )),
)


# --------------------------------------------------------------------- paths
def app_root() -> Path:
    """The folder the app lives in: the EXE's folder when frozen.

    Inside a one-file build ``__file__`` points at the unpacked temp copy, so
    data written next to it would vanish on exit. The EXE's own folder is the
    only correct anchor.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    from .config import Config
    return Config.package_root()


def _data_dir(root: Path) -> Path:
    path = root / "data"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _logs_dir(root: Path) -> Path:
    path = root / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log(root: Path, message: str) -> None:
    """One line to logs/app.log. A windowed EXE has no console, so the file is
    the only place a failure can be read afterwards."""
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n"
    try:
        path = _logs_dir(root) / "app.log"
        if path.exists() and path.stat().st_size > 1_000_000:
            path.write_text("", encoding="utf-8")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass
    try:  # present only when a console is attached (source runs, not the EXE)
        if sys.stdout is not None:
            sys.stdout.write(line)
            sys.stdout.flush()
    except (AttributeError, ValueError, OSError):
        pass


# ------------------------------------------------------------------ windows
HANDOFF_GRACE_SECONDS = 8.0


def _wait_forever() -> None:
    """Keep the process (and its server thread) alive until it is stopped."""
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        return


@dataclass
class WindowHandle:
    """A window that has been opened, plus how to wait for it and close it."""

    engine: str
    process: subprocess.Popen | None = None
    _starter: Callable[[], None] | None = None

    def run(self) -> None:
        """Block until the window is closed.

        ``webbrowser.open`` (engine ``browser``) returns immediately and has no
        process to wait on. Treating that as "the window closed" killed the
        server seconds after start: on Amr's laptop the page then showed
        ERR_CONNECTION_REFUSED (2026-12-23). So that engine keeps the app up
        until the user stops it. A browser process that hands off to another
        instance and exits at once is treated the same way.
        """
        if self._starter is not None:
            self._starter()
            return
        if self.process is not None:
            started = time.monotonic()
            self.process.wait()
            if time.monotonic() - started > HANDOFF_GRACE_SECONDS:
                return
            # خرج بسرعة: سلّم النافذة لعملية تانية، مش إن المستخدم قفلها.
        _wait_forever()

    def close(self) -> None:
        if self.process is not None and self.process.poll() is None:
            try:
                self.process.terminate()
                self.process.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    self.process.kill()
                except OSError:
                    pass


def _expand(path: str, env: dict[str, str]) -> str:
    def sub(match):
        return env.get(match.group(1), "")

    import re
    return re.sub(r"%([A-Za-z0-9_()]+)%", sub, path)


def _is_file(path: str | Path) -> bool:
    """True for a readable file; an inaccessible path is just "not here".

    A PATH entry the process cannot stat (another user's folder, a disconnected
    network drive) must not kill the app: it happened the first time the frozen
    build ran with a real machine's PATH, and a windowed EXE dies silently.
    """
    try:
        return Path(path).is_file()
    except OSError:
        return False


def find_browser(env: dict[str, str] | None = None) -> tuple[str, str] | None:
    """First installed Chromium browser, as (engine, exe path)."""
    env = dict(os.environ if env is None else env)
    for engine, exe_name, candidates in _BROWSER_CANDIDATES:
        for raw in candidates:
            path = _expand(raw, env)
            if path and _is_file(path):
                return engine, path
        found = _which(exe_name, env)
        if found:
            return engine, found
    return None


def _which(name: str, env: dict[str, str]) -> str | None:
    for folder in env.get("PATH", "").split(os.pathsep):
        if not folder:
            continue
        candidate = Path(folder) / name
        if _is_file(candidate):
            return str(candidate)
    try:
        import shutil
        found = shutil.which(name)
        if found and _is_file(found):
            return found
    except OSError:
        pass
    return _from_app_paths(name)


def _from_app_paths(exe_name: str) -> str | None:
    """App Paths في الريجستري: المكان اللي ويندوز نفسه بيلاقي بيه المتصفح.

    على جهاز فيه Edge، المسارات الثابتة ممكن تكون مختلفة (نسخة المستخدم، أو
    تثبيت في مكان تاني)، والنتيجة إن التطبيق كان بيرجع للمتصفح الافتراضي.
    """
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:
        return None
    sub = "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + exe_name
    views = [0]
    for flag in ("KEY_WOW64_64KEY", "KEY_WOW64_32KEY"):
        value = getattr(winreg, flag, 0)
        if value:
            views.append(value)
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in views:
            try:
                with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view) as key:
                    value, _kind = winreg.QueryValueEx(key, "")
                    if value and _is_file(value):
                        return value
            except OSError:
                continue
    return None


def _browser_args(exe: str, url: str, profile: Path) -> list[str]:
    width, height = WINDOW_SIZE
    return [
        exe,
        f"--app={url}",
        f"--window-size={width},{height}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate,MediaRouter",
        "--disable-background-networking",
    ]


def open_window(
    url: str,
    root: Path,
    *,
    env: dict[str, str] | None = None,
    spawn: Callable[..., subprocess.Popen] = subprocess.Popen,
    import_webview: Callable[[], object] | None = None,
) -> WindowHandle:
    """Open exactly one window on ``url`` and say which engine got it.

    Never raises for a missing engine: each step falls through to the next and
    the chosen engine is in the returned handle, so the caller can record it.
    """
    profile = _data_dir(root) / "window-profile"
    profile.mkdir(parents=True, exist_ok=True)

    loader = import_webview or (lambda: __import__("webview"))
    try:
        webview = loader()
    except Exception:
        webview = None
    if webview is not None:
        try:
            webview.create_window(APP_TITLE, url,
                                  width=WINDOW_SIZE[0], height=WINDOW_SIZE[1])
            return WindowHandle(
                engine="webview",
                _starter=lambda: webview.start(private_mode=False,
                                               storage_path=str(profile)),
            )
        except Exception:
            webview = None

    found = find_browser(env)
    if found is not None:
        engine, exe = found
        try:
            process = spawn(_browser_args(exe, url, profile),
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return WindowHandle(engine=engine, process=process)
        except OSError:
            pass

    import webbrowser
    webbrowser.open(url)
    return WindowHandle(engine="browser")


# ------------------------------------------------------------------- server
def _port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _http_get(url: str, timeout: float = 3.0) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 local
            return response.status, response.read(4096).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except (urllib.error.URLError, OSError):
        return 0, ""


def is_wakili(host: str, port: int) -> bool:
    """True when the thing listening on the port is this app, not something else."""
    status, body = _http_get(f"http://{host}:{port}/")
    return status == 200 and UI_MARKER in body


def serve_in_background(cfg, desktop_token: str):
    """Start the HTTP server on a thread. Returns (server, thread)."""
    from .loop import Agent
    from .server import make_server

    agent = Agent(cfg)
    try:
        server = make_server(cfg, agent, desktop_token=desktop_token)
    except BaseException:
        # السيرفر ما قامش: ما نسيبش وكيل مفتوح ورا محاولة فاشلة.
        agent.close()
        raise
    thread = threading.Thread(target=server.serve_forever, name="wakili-http",
                              daemon=True)
    thread.start()
    return server, thread, agent


def wait_until_up(host: str, port: int, timeout: float = 30.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, _ = _http_get(f"http://{host}:{port}/")
        if status:
            return True
        time.sleep(0.25)
    return False


# ---------------------------------------------------------------------- run
def _write_mode(root: Path, payload: dict) -> None:
    try:
        (_data_dir(root) / "window-mode.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def run(cfg=None, *, window_check: bool = False, root: Path | None = None,
        pair_mode: bool = False,
        open_window_fn: Callable[..., WindowHandle] = open_window) -> int:
    """Start the server, put one window on it, and stay until the window closes.

    ``window_check=True`` is the installer's self-test: it opens the window,
    proves the server answers over HTTP, records which engine was used, closes
    the window and returns 0/1. It is the one check that can only run on the
    machine it will be used on.
    """
    from .config import Config

    root = Path(root) if root is not None else app_root()
    os.chdir(root)  # relative paths in config.toml mean "next to the EXE"
    if cfg is None:
        try:
            cfg = Config.load(root / "config.toml")
        except Exception as exc:                  # noqa: BLE001 - a bad file must not kill the app
            from .tomlwrite import repair_text, parses, write_verified
            path = root / "config.toml"
            fixed = False
            if path.is_file():
                text = path.read_text(encoding="utf-8")
                repaired, changed = repair_text(text)
                ok, _reason = parses(repaired)
                if ok:
                    try:
                        (root / "logs").mkdir(exist_ok=True)
                        (root / "logs" / "config.before-repair.txt").write_text(
                            text, encoding="utf-8")
                    except OSError:
                        pass
                    write_verified(path, repaired)
                    fixed = True
                    log(root, f"config: repaired {changed} value(s) before start "
                              f"({type(exc).__name__})")
            if not fixed:
                log(root, f"config: unreadable and not repairable: {exc}")
                raise
            cfg = Config.load(path)
    # قبل ما النافذة تبقى صالحة: بنفحص نفسنا ونصلّح اللي ينفع يتصلح.
    try:
        from .selfheal import run_auto
        heal = run_auto(cfg, root)
        _write_mode(root, {"selfheal": heal.get("fixed", []),
                           "selfheal_left": [i["key"] for i in heal.get("remaining", [])]})
        for line in heal.get("fixed", []):
            log(root, f"selfheal: {line}")
        if heal.get("remaining"):
            log(root, "selfheal: needs him: " +
                      ", ".join(i["key"] for i in heal["remaining"]))
    except Exception as exc:                      # noqa: BLE001 - never block the window
        log(root, f"selfheal: skipped {type(exc).__name__}: {exc}")
    for folder in (cfg.data_dir, *cfg.workspace_dirs):
        Path(folder).mkdir(parents=True, exist_ok=True)
    host = cfg.host if cfg.host in ("127.0.0.1", "localhost") else "127.0.0.1"
    port = int(cfg.port)
    base = f"http://{host}:{port}"
    log(root, f"app start: root={root} frozen={bool(getattr(sys, 'frozen', False))} "
              f"url={base}")

    if _port_open(host, port):
        if not is_wakili(host, port):
            log(root, f"app: port {port} is taken by another program; not starting")
            return 3
        log(root, "app: already running; opening a second window on it")
        handle = open_window_fn(f"{base}/", root)
        _write_mode(root, {"engine": handle.engine, "url": f"{base}/",
                           "second_instance": True,
                           "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        return 0

    from .tunnel import Tunnel, read_state as _tunnel_state
    from .engine import Engine
    engine = Engine(root,
                    models=(Path(cfg.models_dir) if getattr(cfg, 'models_dir', '') else None),
                    binary_path=(Path(cfg.engine_path) if getattr(cfg, 'engine_path', '') else None))
    # المحرك المدمج: ما بيبدأش موديل لوحده عند أول تشغيل. بيتفتح لما حد
    # يستخدمه (أو من شاشة الفحص). الأولاما اتلغى، فمش بنحاول نشغّله أصلًا
    # لو المحرك المدمج متشحّن.
    try:
        _unpacked = unpack_engine(root)
        if _unpacked:
            log(root, f"engine: فكّيت {_unpacked} ملف محرك من الحزمة")
    except Exception as _exc:
        log(root, f"engine: فك المحرك فشل: {_exc}")
    from .engine import local_status as _local_status
    _local = _local_status(root)
    if _local.get("embedded"):
        engine_state = {"running": False, "binary": None, "owned": False,
                        "base_url": "", "models_dir": str(Path(root) / "engine" / "models"),
                        "visible_models": _local.get("models") or [],
                        "reason": "المحرك المدمج متشحّن — بيبدأ لما تحتاجه بس"}
    else:
        engine_state = engine.ensure()
    # اللقطة بتتحفظ مرة واحدة هنا: الشات والحالة بيقروا منها بدل ما يسألوا
    # المحرك تاني في كل رسالة.
    try:
        from .engine import cache_status as _cache_engine_status
        _cache_engine_status(engine_state)
    except Exception as _exc:
        log(root, f"engine: cache failed: {_exc}")
    log(root, f"engine: {engine_state.get('reason')} "
              f"running={engine_state.get('running')} "
              f"binary={engine_state.get('binary') or 'none'}")
    # الدليل: المحرك اللي إحنا شغّلناه، على المنفذ بتاعنا، شايف إيه بالظبط.
    log(root, f"engine: url={engine_state.get('base_url')} "
              f"owned={engine_state.get('owned')} "
              f"models_dir={engine_state.get('models_dir')} "
              f"sees={engine_state.get('visible_models')}")

    tunnel = Tunnel(root, port=port)
    tunnel_state = {"started": False, "reason": "skipped"}
    try:
        saved = _tunnel_state(root)
        if saved.get("mode") == "named" and tunnel.status()["has_token"]:
            # عنوان ثابت: هو ده اللي بيعيش عليه، والمؤقت احتياطي بس
            tunnel_state = tunnel.start_named(
                Path(root, "data", "tunnel-token").read_text(encoding="utf-8").strip(),
                str(saved.get("url", "")), timeout=45)
        elif tunnel.binary() is not None:
            tunnel_state = tunnel.start_quick(timeout=45)
        log(root, f"tunnel: {tunnel_state.get('reason')} "
                  f"mode={tunnel_state.get('mode')} url={tunnel_state.get('url')}")
    except Exception as exc:  # الوصول من بره ما يمنعش التطبيق إنه يشتغل محلي
        log(root, f"tunnel: failed {type(exc).__name__}: {exc}")

    try:
        from . import oplog
        oplog.configure(root)
        oplog.emit("engine", "التطبيق بدأ", level="info",
                   frozen=bool(getattr(sys, "frozen", False)))
    except Exception:
        pass

    token = secrets.token_urlsafe(32)
    try:
        server, _thread, agent = serve_in_background(cfg, token)
    except ValueError as exc:
        log(root, f"app: refused to start: {exc}")
        return 4
    try:
        if not wait_until_up(host, port, timeout=45):
            log(root, "app: the server did not answer on HTTP; giving up")
            return 5
        url = f"{base}/desktop?t={token}" + ("&pair=1" if pair_mode else "")
        handle = open_window_fn(url, root)
        log(root, f"app: window engine = {handle.engine}")
        _write_mode(root, {"engine": handle.engine, "url": base,
                           "health": "ok",
                           "remote_url": tunnel_state.get("url", ""),
                           "remote_mode": tunnel_state.get("mode", ""),
                           "remote_stable": bool(tunnel_state.get("mode") == "named"),
                           "model_engine": engine_state.get("reason"),
                           "model_engine_running": engine_state.get("running"),
                           "at": time.strftime("%Y-%m-%dT%H:%M:%S")})
        # مفيش أي تنزيل تلقائي: المحرك جوّه الحزمة. لو مش موجود، بنقولها
        # بصراحة في اللوج وبنسيب الزرار اليدوي في الإعدادات — مش بننزّل من
        # غير ما حد يطلب.
        try:
            from .engine import find_binary
            if find_binary(root) is None:
                log(root, "engine: missing from the package folder; "
                          "no automatic download (manual button only)")
        except Exception as exc:
            log(root, f"engine check: {type(exc).__name__}: {exc}")
        if pair_mode:
            # مسار احتياطي من سطر الأوامر: Wakil.exe --pair
            # النافذة مش بتفتح على كونسول (الـEXE بلا console)، فالكود
            # بيتكتب في ملف تقدر تقراه: logs\pair.txt
            # نفس النداء بيكتب الملف وبيجهّز الـQR — فالملف والـQR ما يختلفوش.
            try:
                from . import pairing as _pairing
                info = _pairing.start(agent.auth, root, int(port))
                log(root, f"pair: code + address written to logs/pair.txt "
                          f"(kind={info['kind']} address={info['address'] or 'none'} "
                          f"qr={'yes' if info.get('svg') else 'no'})")
            except Exception as exc:                 # noqa: BLE001
                log(root, f"pair: failed {type(exc).__name__}: {exc}")
        if window_check:
            status, _ = _http_get(f"{base}/")
            ok = status == 200
            log(root, f"app: window-check engine={handle.engine} http={status} "
                      f"ok={ok}")
            handle.close()
            return 0 if ok else 6
        handle.run()
        log(root, "app: window closed; stopping")
        return 0
    finally:
        try:
            tunnel.stop()
        except Exception:
            pass
        try:
            if engine.stop():
                log(root, "engine: stopped (we started it)")
        except Exception:
            pass
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
        try:
            agent.close()
        except Exception:
            pass


def unpack_engine(root: Path) -> int:
    """بيفك محرك llama.cpp المشحون جوّه الـEXE لمجلد التطبيق أول مرة.

    الـEXE بيحمل الملفات في مجلد مؤقت بيتغيّر كل تشغيل، فلازم تتحط مرة واحدة
    في `<app>/engine` وتفضل. الملف الموجود بنفس الحجم ما بيتنسخش تاني.
    """
    import shutil as _shutil
    import sys as _sys
    src = Path(getattr(_sys, "_MEIPASS", ""))
    if not src.is_dir():
        return 0
    copied = 0
    engine_src = src / "engine"
    if engine_src.is_dir():
        dst = Path(root) / "engine"
        dst.mkdir(parents=True, exist_ok=True)
        for item in sorted(engine_src.iterdir()):
            if not item.is_file():
                continue
            target = dst / item.name
            try:
                if target.is_file() and target.stat().st_size == item.stat().st_size:
                    continue
                _shutil.copy2(item, target)
                copied += 1
            except OSError:
                continue
    # المهارات والإعداد جوّه الـEXE كمان: الملف الواحد لازم يبقى كامل.
    skills_src = src / "skills"
    if skills_src.is_dir():
        dst = Path(root) / "skills"
        dst.mkdir(parents=True, exist_ok=True)
        for item in sorted(skills_src.glob("*")):
            if not item.is_file():
                continue
            target = dst / item.name
            try:
                if target.is_file() and target.stat().st_size == item.stat().st_size:
                    continue
                _shutil.copy2(item, target)
                copied += 1
            except OSError:
                continue
    cfg_src = src / "config.toml"
    if cfg_src.is_file():
        target = Path(root) / "config.toml"
        try:
            if not target.is_file():
                _shutil.copy2(cfg_src, target)
                copied += 1
        except OSError:
            pass
    return copied


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        return run(window_check="--window-check" in argv,
                   pair_mode="--pair" in argv)
    except SystemExit:
        raise
    except BaseException:  # a windowed EXE has no console to show a traceback in
        import traceback
        root = app_root()
        log(root, "app crashed:\n" + traceback.format_exc())
        return 1
