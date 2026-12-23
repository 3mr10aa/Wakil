"""The installer: one Windows EXE, one question, then done.

Amr's requirements (21 Dec, in order):

1. It asks which drive to install to — C or D — **before it writes anything**,
   with nothing preselected, and every path it uses follows that choice:
   program, data, models, logs. His C drive is small; D is where he wants it.
2. The engine rides inside the package (CPU + Vulkan only, no CUDA folders), so
   nothing is downloaded after the window opens.
3. The models live inside the app folder and the app reads whatever is placed
   there. A model he already has on disk is accepted where it is — never
   re-downloaded.
4. One double-click installs and opens the app. No script, no zip, no admin.

So this file is itself the installer. PyInstaller freezes it with the real
``Wakil.exe``, the assets, the skills, config.toml and ``engine-trimmed.zip``.
Running it

  0. serves one local page (127.0.0.1) with the drive question and opens it,
  1. copies the payload into the chosen folder — nothing else is written,
  2. unpacks the engine beside the app (engine\\ollama.exe + lib\\),
  3. looks for models already on the machine and points the app at them,
  4. makes a desktop shortcut and a Start Menu entry, registers one
     Add/Remove row, and starts the app.

Re-running keeps ``data\\``, ``workspace\\``, ``logs\\``, ``config.toml`` and any
model already in the folder.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import subprocess
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

try:                     # winreg does not exist off Windows (tests import this file)
    import winreg
except ImportError:      # pragma: no cover
    winreg = None       # type: ignore[assignment]

APP_NAME = "Wakil"
VERSION = "0.0.1"
KEEP = ("data", "workspace", "logs", "config.toml", "engine", "updates")
ENGINE_ZIP = "engine-trimmed.zip"
ENGINE_PACK = "engine-pack-0.0.1.zip"   # shipped beside the installer
MODEL_PACK = "model-pack-0.0.1.zip"   # optional: the model, shipped this once
MODEL_PACK_SHA = "model-pack-0.0.1.sha256"   # the digest file that must sit beside it
ENGINE_PACK_SHA256 = {
    "engine-pack-0.0.1.zip":
        "ac00bf92456cf1511f5dfe8f16bdff6c49af7e2ed401dfa631cdf6b1d8fc3ba3",
}
CHOICE_TIMEOUT = 240          # seconds to answer the drive question
EXIT_NO_CHOICE = 3


# --------------------------------------------------------------------- paths
def note_path(name: str) -> Path:
    """A file the installer can leave behind when it refuses to install."""
    try:
        base = Path(tempfile.gettempdir())
    except OSError:
        base = Path(".")
    return base / name


def payload_dir() -> Path:
    """Where the frozen payload sits (one-file build extracts to _MEIPASS)."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "payload"
    return Path(__file__).resolve().parent / "payload"


def local_appdata() -> Path:
    raw = os.environ.get("LOCALAPPDATA")
    if raw:
        return Path(raw)
    return Path(os.environ.get("USERPROFILE", str(Path.home()))) / "AppData" / "Local"


def install_dir_for(drive: str) -> Path:
    """The folder for a chosen drive. C stays under the user's profile."""
    letter = (drive or "").strip().upper().rstrip(":")
    if letter == "C":
        return local_appdata() / "Programs" / APP_NAME
    return Path(f"{letter}:\\{APP_NAME}")


def drive_exists(drive: str) -> bool:
    letter = (drive or "").strip().upper().rstrip(":")
    if not letter:
        return False
    if os.name != "nt":
        return Path(f"/mnt/{letter.lower()}").exists() or Path(f"{letter}:\\").exists()
    return Path(f"{letter}:\\").exists()


def free_space(drive: str) -> int:
    letter = (drive or "").strip().upper().rstrip(":")
    try:
        usage = shutil.disk_usage(f"{letter}:\\" if os.name == "nt" else
                                  (f"/mnt/{letter.lower()}" if Path(f"/mnt/{letter.lower()}").exists()
                                   else f"{letter}:\\"))
    except OSError:
        return 0
    return usage.free


def fixed_drives() -> list[str]:
    """Which of C and D are actually there, C first."""
    found = []
    for letter in ("C", "D"):
        if drive_exists(letter):
            found.append(letter)
    return found


# ------------------------------------------------------------ drive question
class _Choice:
    def __init__(self) -> None:
        self.drive = ""
        self.done = threading.Event()


def chooser_page(drives: list[str]) -> str:
    html = (Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
            / "payload" / "chooser.html")
    if not html.is_file():
        html = Path(__file__).resolve().parent / "chooser.html"
    text = html.read_text(encoding="utf-8")
    cards = []
    for letter in drives:
        free_gb = free_space(letter) / (1024 ** 3)
        if letter == "C":
            name = "قرص النظام"
            path = str(install_dir_for("C"))
            note = "المساحة هنا ضيقة عندك"
        else:
            name = "القرص اللي انت عايزه"
            path = str(install_dir_for(letter))
            note = "ده اللي اخترته للتطبيق"
        tag = '<span class="tag">مقترح</span>' if letter == "D" else ""
        cards.append(
            f'<button class="card" data-drive="{letter}" type="button">'
            f'<span class="letter">{letter}:</span>'
            f'<span class="meta"><p class="name">{name} {tag}</p>'
            f'<p class="free">{free_gb:.0f} جيجا فاضية — {note}</p>'
            f'<p class="path">{path}</p></span></button>')
    return text.replace("<!--DRIVES-->", "\n".join(cards))


def model_cards(found_path: str, target: str) -> str:
    """The second question: move the model found elsewhere, or leave it."""
    return (
        f'<button class="card" data-move="1" type="button">'
        f'<span class="letter">↦</span><span class="meta">'
        f'<p class="name">انقلها جوّه مجلد البرنامج <span class="tag">مقترح</span></p>'
        f'<p class="free">هتتنقل من القرص الصغير لمكان البرنامج على القرص اللي اخترته — '
        f'نفس الملفات بتتحرك، مش بتتنسخ.</p>'
        f'<p class="path">{target}</p></span></button>'
        f'<button class="card" data-move="0" type="button">'
        f'<span class="letter">✕</span><span class="meta">'
        f'<p class="name">سيبها مكانها</p>'
        f'<p class="free">البرنامج هيقرأها من مكانها الحالي، ومش هتنقل ولا هتتنزّل تاني.</p>'
        f'<p class="path">{found_path}</p></span></button>')


def _ask(pages_html: str, valid, timeout: float, opener=None) -> dict:
    """Serve one page, wait for one answer, return the parsed body."""
    page = pages_html.encode("utf-8")
    answer: dict = {}
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):                     # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(page)

        def do_POST(self):                    # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(length, 4096))
            try:
                body = json.loads(raw.decode("utf-8"))
            except ValueError:
                body = {}
            ok = bool(valid(body))
            payload = json.dumps({"ok": ok}).encode("utf-8")
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            if ok:
                answer.update(body)
                done.set()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    launch = opener or (lambda target: subprocess.Popen(
        ["cmd", "/c", "start", "", target], close_fds=True))
    try:
        launch(url)
    except OSError:
        pass
    answered = done.wait(timeout)
    server.shutdown()
    server.server_close()
    return answer if answered else {}


def ask_model_move(found_path: str, target: str, timeout: float = CHOICE_TIMEOUT,
                   opener=None) -> bool | None:
    """True = move it into the app folder. None = no answer (do nothing)."""
    html = (Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
            / "payload" / "chooser.html")
    if not html.is_file():
        html = Path(__file__).resolve().parent / "chooser.html"
    text = html.read_text(encoding="utf-8")
    text = text.replace("<h1>وكيل — فين نثبّته؟</h1>",
                        "<h1>وكيل — لقيت الموديل بتاعك</h1>")
    text = text.replace(
        "مفيش حاجة اتكتبت على الجهاز لسه. اختار القرص، وكل حاجة بعد كده\n"
        "    تتبع اختيارك: البرنامج، والبيانات، والموديلات، واللوجات.",
        "الموديل اللي عندك من شغل سابق مش جوّه مجلد البرنامج. تحب ننقله؟")
    page = text.replace("<!--DRIVES-->", model_cards(found_path, target))
    answer = _ask(page, lambda b: isinstance(b.get("move"), bool), timeout, opener)
    if not answer:
        return None
    return bool(answer.get("move"))


def ask_drive(drives: list[str], timeout: float = CHOICE_TIMEOUT,
              opener=None) -> str:
    """Serve the one page, open it, and wait for a click. '' = no answer."""
    def valid(body: dict) -> bool:
        drive = str(body.get("drive", "")).strip().upper().rstrip(":")
        return drive in drives

    answer = _ask(chooser_page(drives), valid, timeout, opener)
    if not answer:
        return ""
    return str(answer.get("drive", "")).strip().upper().rstrip(":")


# ------------------------------------------------------------------ payload
def copy_payload(src: Path, dst: Path) -> list[str]:
    """Copy everything except the user's own files. Returns what was written."""
    written: list[str] = []
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.iterdir():
        target = dst / item.name
        if item.name in (ENGINE_ZIP, "chooser.html"):   # used by the installer only
            continue
        if item.name in KEEP and target.exists():
            continue
        if item.is_dir():
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(item, target)
        else:
            shutil.copy2(item, target)
        written.append(item.name)
    for folder in ("data", "workspace", "logs"):
        (dst / folder).mkdir(parents=True, exist_ok=True)
    return written


def install_engine(src: Path, dst: Path) -> dict:
    """Unpack the engine from the pack beside the installer. Never the network.

    The pack rides next to WakilSetup.exe, so the installer stays small enough
    to hand over and the engine is still one file the user never has to open.
    No pack means the app installs anyway and the health card says the engine is
    missing — an install that half-works and says so beats a silent failure.
    """
    engine = dst / "engine"
    binary = engine / "ollama.exe"
    if binary.is_file():
        return {"ok": True, "reason": "already_present", "path": str(binary)}
    candidates = []
    try:
        here = Path(sys.executable).resolve().parent
        candidates.append(here / ENGINE_PACK)
        # المتصفح بيسجّل الملف أحيانًا "engine-pack-0.0.1 (1).zip"
        for extra in sorted(here.glob("engine-pack*.zip")):
            if extra not in candidates:
                candidates.append(extra)
    except OSError:
        pass
    candidates.append(src / ENGINE_PACK)
    candidates.append(src / ENGINE_ZIP)
    # the pack often lands in Downloads or on the Desktop before the installer
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    for folder in (home / "Downloads", home / "Desktop"):
        candidates.append(folder / ENGINE_PACK)
        try:
            for extra in sorted(folder.glob("engine-pack*.zip")):
                if extra not in candidates:
                    candidates.append(extra)
        except OSError:
            pass
    archive = next((c for c in candidates if c.is_file()), None)
    if archive is None:
        return {"ok": False, "reason": "no_pack",
                "path": str(candidates[0]),
                "message": "مفيش ملف محرك جانب المثبّت."}
    # الاسم مش دليل: البايتات هي الدليل.
    import hashlib
    digest = hashlib.sha256()
    try:
        with open(archive, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        return {"ok": False, "reason": "unreadable_pack", "path": str(archive),
                "message": f"مش قادر أقرأ {archive.name}: {exc}"}
    actual = digest.hexdigest()
    expected = ENGINE_PACK_SHA256.get(ENGINE_PACK, "")
    if expected and actual != expected:
        return {"ok": False, "reason": "wrong_pack", "path": str(archive),
                "message": (f"الملف {archive.name} اللي جنب المثبّت مش حزمة وكيل "
                            f"المتوقعة (بصمته {actual[:16]}… والمتوقع "
                            f"{expected[:16]}…) — مش هيتفك.")}
    engine.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(engine)
    if not binary.is_file():
        for candidate in engine.rglob("ollama.exe"):
            for item in candidate.parent.iterdir():
                if item.is_dir():
                    continue
                item.replace(engine / item.name)
            break
    (engine / "models").mkdir(parents=True, exist_ok=True)
    if not binary.is_file():
        return {"ok": False, "reason": "missing_binary", "path": str(engine)}
    return {"ok": True, "reason": f"unpacked from {archive.name}",
            "path": str(binary),
            "files": sum(1 for _ in engine.rglob("*"))}


# ------------------------------------------------------------------- models
def model_dirs_to_check(install: Path | None = None) -> list[Path]:
    """Every place a model from earlier work could already be."""
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    local = local_appdata()
    candidates: list[Path] = []
    env = os.environ.get("OLLAMA_MODELS", "").strip()
    if env:
        candidates.append(Path(env))
    candidates += [
        home / ".ollama" / "models",
        local / "Ollama" / "models",
        local / "Programs" / "Ollama" / "models",
        local / "Wakili" / "engine" / "models",
        local / "Programs" / "Wakili" / "engine" / "models",
        Path(os.environ.get("PROGRAMFILES", "C:\\Program Files")) / "Wakili" / "engine" / "models",
    ]
    if install is not None:
        candidates.append(install / "engine" / "models")
    for letter in ("C", "D", "E"):
        root = Path(f"{letter}:\\")
        if not drive_exists(letter):
            continue
        candidates += [root / APP_NAME / "engine" / "models",
                       root / "Wakili" / "engine" / "models",
                       root / "Wakili" / "models",
                       root / "Ollama" / "models"]
    seen: list[Path] = []
    for item in candidates:
        if item not in seen:
            seen.append(item)
    return seen


def has_models(path: Path) -> bool:
    for name in ("blobs", "manifests"):
        folder = Path(path) / name
        if folder.is_dir():
            try:
                if any(folder.iterdir()):
                    return True
            except OSError:
                continue
    return False


def find_models(install: Path | None = None) -> dict:
    """First folder that actually holds model files, with what is inside it."""
    for candidate in model_dirs_to_check(install):
        try:
            if not candidate.is_dir() or not has_models(candidate):
                continue
        except OSError:
            continue
        blobs = 0
        size = 0
        manifests: list[str] = []
        blobs_dir = candidate / "blobs"
        if blobs_dir.is_dir():
            for item in blobs_dir.iterdir():
                if item.is_file():
                    blobs += 1
                    try:
                        size += item.stat().st_size
                    except OSError:
                        pass
        man = candidate / "manifests"
        if man.is_dir():
            for item in man.rglob("*"):
                if item.is_file():
                    parts = item.relative_to(man).parts
                    if len(parts) >= 3:
                        manifests.append(f"{parts[-2]}:{parts[-1]}")
        return {"found": True, "path": str(candidate), "blobs": blobs,
                "bytes": size, "models": sorted(set(manifests))}
    return {"found": False, "path": "", "blobs": 0, "bytes": 0, "models": []}


def toml_string(value: str) -> str:
    """A TOML basic string with every backslash and quote escaped.

    Kept identical to agent/tomlwrite.toml_string (a test asserts the two
    produce the same bytes) because the frozen installer cannot import the
    agent package. This is the fix for the app dying on launch: a raw
    backslash in a Windows path made tomllib refuse the whole config.
    """
    escapes = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r",
               "\t": "\\t", "\b": "\\b", "\f": "\\f"}
    out = ['"']
    for char in str(value):
        if char in escapes:
            out.append(escapes[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append("\\u%04x" % ord(char))
        else:
            out.append(char)
    out.append('"')
    return "".join(out)


def config_parses(text: str) -> tuple[bool, str]:
    """Would tomllib read this back? Checked before anything is written."""
    import tomllib
    try:
        tomllib.loads(text)
    except (tomllib.TOMLDecodeError, ValueError) as exc:
        return False, str(exc)
    return True, ""


_BARE_LINE = __import__("re").compile(r'(?m)^(\s*[A-Za-z0-9_.-]+\s*=\s*)"(.*)"\s*$')


def repair_config_text(text: str) -> tuple[str, int]:
    """Re-escape every quoted value, so a file written by an older build parses.

    An earlier build wrote raw Windows paths (C:\\Users\\DELL) and tomllib
    reads \\U as a broken unicode escape. Refusing to write would stop the
    install, so the file is repaired instead: each value is taken literally and
    re-encoded, which is what it should have been in the first place.
    """
    fixed = 0

    def fix(match):
        nonlocal fixed
        head, raw = match.group(1), match.group(2)
        candidate = '"' + raw + '"'
        ok, _ = config_parses("x = " + candidate)
        if ok:
            return head + candidate          # already a valid string: leave it
        fixed += 1
        return head + toml_string(raw.replace('\\"', '"'))

    return _BARE_LINE.sub(fix, text), fixed


def write_config(config: Path, text: str) -> dict:
    """Parse, repair if needed, write. Never raises: an install must finish."""
    ok, reason = config_parses(text)
    repaired = 0
    if not ok:
        text, repaired = repair_config_text(text)
        ok, reason = config_parses(text)
        if not ok:
            try:
                (config.parent / "config.toml.broken").write_text(
                    config.read_text(encoding="utf-8"), encoding="utf-8")
            except OSError:
                pass
            text = "[agent]\nport = 8765\n"
            repaired = -1
    try:
        config.write_text(text, encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "reason": f"write_failed: {exc}"}
    return {"ok": True, "repaired": repaired, "reason": "" if repaired == 0 else reason}


def set_models_dir_text(text: str, value: str) -> str:
    """Write ``models_dir`` into [agent] without disturbing anything else."""
    lines = text.splitlines()
    out: list[str] = []
    in_agent = False
    done = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_agent and not done:
                out.append(f"models_dir = {toml_string(value)}")
                done = True
            in_agent = stripped == "[agent]"
        elif in_agent and stripped.split("=")[0].strip() == "models_dir":
            out.append(f"models_dir = {toml_string(value)}")
            done = True
            continue
        out.append(line)
    if in_agent and not done:
        out.append(f"models_dir = {toml_string(value)}")
        done = True
    if not done:
        out += ["", "[agent]", f"models_dir = {toml_string(value)}"]
    return "\n".join(out) + "\n"


def _agent_importable() -> bool:
    try:
        import agent  # noqa: F401
        return True
    except Exception:            # noqa: BLE001 - the installer must not fail here
        return False


def point_config_at_models(dst: Path, models_path: str) -> dict:
    config = dst / "config.toml"
    if not config.is_file() or not models_path:
        return {"ok": False, "reason": "no_config"}
    text = config.read_text(encoding="utf-8")
    result = write_config(config, set_models_dir_text(text, models_path))
    return {"ok": bool(result.get("ok")), "config": str(config),
            "models_dir": models_path, "repaired": result.get("repaired", 0),
            "note": result.get("reason", "")}


# --------------------------------------------------------------- shortcuts
def make_shortcut(link: Path, exe: Path, workdir: Path, icon: Path) -> None:
    """A .lnk without extra dependencies: one throwaway VBS, then delete it."""
    link.parent.mkdir(parents=True, exist_ok=True)
    script = link.with_suffix(".vbs")
    script.write_text(
        'Set s = CreateObject("WScript.Shell")\n'
        f'Set l = s.CreateShortcut("{link}")\n'
        f'l.TargetPath = "{exe}"\n'
        f'l.WorkingDirectory = "{workdir}"\n'
        'l.Description = "Wakil"\n'
        f'l.IconLocation = "{icon},0"\n'
        'l.Save\n', encoding="utf-8")
    try:
        subprocess.run(["wscript", "//nologo", str(script)], check=False,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        script.unlink(missing_ok=True)


def diagnose_text() -> str:
    """One double-click that collects why the app did not start."""
    return (
        "@echo off\r\n"
        "cd /d \"%~dp0\"\r\n"
        "if not exist logs mkdir logs\r\n"
        "echo Wakil diagnose - collecting...\r\n"
        "\"Wakil.exe\" --diagnose\r\n"
        "echo.\r\n"
        "if exist logs\\startup-crash.txt (\r\n"
        "  echo === startup-crash.txt ===\r\n"
        "  type logs\\startup-crash.txt\r\n"
        ")\r\n"
        "echo.\r\n"
        "echo The full report is in logs\\diagnose.txt beside this file.\r\n"
        "pause\r\n")


def uninstaller_text(install: Path) -> str:
    """Remove the app, but never his models: they are moved aside first."""
    return (
        "@echo off\r\n"
        "setlocal\r\n"
        "taskkill /IM Wakil.exe /F >nul 2>&1\r\n"
        "set DEST=%USERPROFILE%\\Wakil-models\r\n"
        "if exist \"%DEST%\" set DEST=%USERPROFILE%\\Wakil-models-2\r\n"
        f'if exist "{install}\\engine\\models\\blobs" (\r\n'
        f'  move "{install}\\engine\\models" "%DEST%" >nul 2>&1\r\n'
        "  if errorlevel 1 (\r\n"
        "    echo Could not move the models out, so nothing was deleted.\r\n"
        f'    echo Move "{install}\\engine\\models" somewhere yourself, then run this again.\r\n'
        "    pause\r\n"
        "    exit /b 1\r\n"
        "  )\r\n"
        "  echo Models kept in %DEST%\r\n"
        ")\r\n"
        f'rmdir /S /Q "{install}"\r\n'
        "reg delete \"HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\Wakil\" /f >nul 2>&1\r\n"
        "echo Wakil removed.\r\n")


def register_uninstall(install: Path, exe: Path, uninstall: Path) -> None:
    if winreg is None:
        return
    key_path = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\Wakil"
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, VERSION)
        winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, "Amr")
        winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(install))
        winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, str(exe))
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ,
                          f'"{uninstall}"')


def find_installed_engine() -> str:
    """An engine already on this machine (Ollama from earlier work), if any."""
    candidates: list[Path] = []
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    local = local_appdata()
    candidates += [
        local / "Programs" / "Ollama" / "ollama.exe",
        Path(os.environ.get("PROGRAMFILES", "C:\\Program Files")) / "Ollama" / "ollama.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)")) / "Ollama" / "ollama.exe",
        home / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe",
    ]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if folder:
            candidates.append(Path(folder) / "ollama.exe")
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return ""


def point_config_at_engine(dst: Path, engine_path: str) -> dict:
    config = dst / "config.toml"
    if not config.is_file() or not engine_path:
        return {"ok": False, "reason": "no_config"}
    try:
        text = config.read_text(encoding="utf-8")
        import re as _re
        line = f"engine_path = {toml_string(engine_path)}"
        pattern = _re.compile(r"(?m)^\s*engine_path\s*=\s*.*$")
        if pattern.search(text):
            text = pattern.sub(lambda m: line, text, count=1)
        else:
            header = _re.search(r"(?m)^\[agent\]\s*$", text)
            if header:
                at = header.end()
                text = text[:at] + "\n" + line + text[at:]
            else:
                text = text.rstrip("\n") + f"\n\n[agent]\n{line}\n"
        result = write_config(config, text)
        return {"ok": bool(result.get("ok")), "engine_path": engine_path,
                "repaired": result.get("repaired", 0)}
    except OSError as exc:
        return {"ok": False, "reason": f"write_failed: {exc}"}


def move_tree(src: Path, dst: Path) -> dict:
    """Move model files across drives: copy, prove the size, then delete.

    Never a copy left behind: the whole point is getting 4.7 GB off the small
    drive. A file already at the destination with the same size is not copied
    again, so an interrupted move can be run a second time safely.
    """
    src, dst = Path(src), Path(dst)
    report = {"ok": True, "from": str(src), "to": str(dst), "files": 0,
              "bytes": 0, "skipped": 0, "failed": []}
    if src.resolve() == dst.resolve():
        return report
    dst.mkdir(parents=True, exist_ok=True)
    for name in ("blobs", "manifests"):
        source = src / name
        if not source.is_dir():
            continue
        for item in sorted(source.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(src)
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                size = item.stat().st_size
                if target.is_file() and target.stat().st_size == size:
                    report["skipped"] += 1
                else:
                    shutil.copy2(item, target)
                    if target.stat().st_size != size:
                        raise OSError(f"size mismatch after copy: {rel}")
                    report["files"] += 1
                    report["bytes"] += size
                item.unlink()
            except OSError as exc:
                report["failed"].append(f"{rel}: {exc}")
    if report["failed"]:
        report["ok"] = False
        return report
    for current, _dirs, _files in os.walk(src, topdown=False):
        here = Path(current)
        if here != src and not any(here.iterdir()):
            here.rmdir()
    return report


def requested_model_choice(argv: list[str] | None = None) -> bool | None:
    """``--model-move yes|no`` or WAKIL_MODEL_MOVE — the headless path."""
    argv = list(sys.argv[1:] if argv is None else argv)
    value = os.environ.get("WAKIL_MODEL_MOVE", "").strip().lower()
    for index, item in enumerate(argv):
        if item == "--model-move" and index + 1 < len(argv):
            value = argv[index + 1].strip().lower()
        elif item.startswith("--model-move="):
            value = item.split("=", 1)[1].strip().lower()
    if value in ("yes", "y", "1", "true", "move"):
        return True
    if value in ("no", "n", "0", "false", "keep"):
        return False
    return None


def find_model_pack(here: Path | None = None) -> Path | None:
    """أرشيف الموديل اللي جنب المثبّت، لو موجود. البحث بالاسم، والثقة بالبصمة."""
    here = Path(here or Path(sys.executable).resolve().parent)
    candidates = [here / MODEL_PACK] + sorted(here.glob("model-pack*.zip"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def expected_model_digest(archive: Path) -> str:
    """البصمة المتوقعة من ملف جنب الأرشيف — مفيش ملف يعني مفيش ثقة."""
    for side in (archive.with_name(archive.name + ".sha256"),
                 archive.parent / MODEL_PACK_SHA):
        if side.is_file():
            text = side.read_text(encoding="utf-8", errors="replace").split()
            if text and len(text[0]) == 64:
                return text[0].lower()
    return ""


def install_model_pack(src: Path, dst: Path) -> dict:
    """موديل جنب المثبّت: يتركّب جوّه مجلد الموديلات، والتطبيق ما ينزّلوش.

    مفيش أرشيف = السلوك الحالي بالظبط (التطبيق بينزّل أول مرة). أرشيف موجود
    بلا ملف بصمة = يترفض، لأن الاسم مش دليل. بصمة غلط = يترفض ومش يتفك.
    """
    archive = find_model_pack(src)
    if archive is None:
        return {"ok": True, "reason": "no_model_pack", "path": "",
                "message": "مفيش أرشيف موديل جنب المثبّت — التطبيق هينزّل زي الأول"}
    expected = expected_model_digest(archive)
    if not expected:
        return {"ok": False, "reason": "unpinned_model_pack", "path": str(archive),
                "message": (f"الملف {archive.name} جنب المثبّت ومفيش ملف بصمة جنبه "
                            f"({MODEL_PACK_SHA}) — مش هيتفك.")}
    digest = hashlib.sha256()
    try:
        with open(archive, "rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        return {"ok": False, "reason": "unreadable_model_pack", "path": str(archive),
                "message": f"مش قادر أقرأ {archive.name}: {exc}"}
    actual = digest.hexdigest()
    if actual != expected:
        return {"ok": False, "reason": "wrong_model_pack", "path": str(archive),
                "message": (f"الملف {archive.name} اللي جنب المثبّت مش الموديل المتوقع "
                            f"(بصمته {actual[:16]}… والمتوقع {expected[:16]}…) — مش هيتفك.")}
    target = dst / "engine" / "models"
    target.mkdir(parents=True, exist_ok=True)
    files = 0
    total = 0
    try:
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                if info.is_dir():
                    continue
                # مسارات نسبية بس: مفيش خروج من مجلد الموديلات
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in Path(name).parts:
                    return {"ok": False, "reason": "unsafe_model_pack",
                            "path": str(archive),
                            "message": "الأرشيف فيه مسار خارج المجلد — مش هيتفك."}
                bundle.extract(info, target)
                files += 1
                total += info.file_size
    except (OSError, zipfile.BadZipFile) as exc:
        return {"ok": False, "reason": "bad_model_pack", "path": str(archive),
                "message": f"الأرشيف مش سليم: {exc}"}
    if not files:
        return {"ok": False, "reason": "empty_model_pack", "path": str(archive),
                "message": "الأرشيف فاضي — مفيش ملفات موديل جواه."}
    try:
        (target / ".from-installer.txt").write_text(
            f"{archive.name}\n{actual}\n{time.strftime('%Y-%m-%dT%H:%M:%S')}\n",
            encoding="utf-8")
    except OSError:
        pass
    return {"ok": True, "reason": "model_pack_installed", "path": str(target),
            "files": files, "bytes": total,
            "message": (f"الموديل اتركّب من {archive.name} "
                        f"({files} ملف، {total / (1024 ** 3):.1f} جيجا) — "
                        f"التطبيق مش هينزّله")}


def write_report(dst: Path, lines: list[str]) -> Path:
    path = dst / "install-report.txt"
    try:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:
        pass
    return path


# --------------------------------------------------------------------- main
def requested_drive(argv: list[str] | None = None) -> str:
    """``--drive D`` or WAKIL_DRIVE — the headless path used by tests."""
    argv = list(sys.argv[1:] if argv is None else argv)
    for index, item in enumerate(argv):
        if item == "--drive" and index + 1 < len(argv):
            return argv[index + 1].strip().upper().rstrip(":")
        if item.startswith("--drive="):
            return item.split("=", 1)[1].strip().upper().rstrip(":")
    return os.environ.get("WAKIL_DRIVE", "").strip().upper().rstrip(":")


def main(argv: list[str] | None = None) -> int:
    src = payload_dir()
    if not (src / "Wakil.exe").is_file():
        note_path("wakil-setup-error.txt").write_text(
            f"payload missing at {src}", encoding="utf-8")
        return 2
    drives = fixed_drives() or ["C"]
    drive = requested_drive(argv)
    if drive and drive not in drives:
        drive = ""
    if not drive:
        drive = ask_drive(drives)
    if not drive:
        # Nothing has been written at this point — say why and stop.
        note_path("wakil-setup-cancelled.txt").write_text(
            "no drive chosen; nothing was installed", encoding="utf-8")
        return EXIT_NO_CHOICE

    dst = install_dir_for(drive)
    dst.mkdir(parents=True, exist_ok=True)
    written = copy_payload(src, dst)
    engine = install_engine(src, dst)
    # الموديل: لو حزمة جنب المثبّت، تتركّب هنا والتطبيق ما ينزّلش. غير كده زي الأول.
    model_pack = install_model_pack(src, dst)
    # مفيش استعارة لمحرك من بره: المحرك بتاعنا بس، ولو مش موجود يبقى عيب يتقال.
    external = ""
    models = find_models(dst)
    moved_line = ""
    if models["found"]:
        target = dst / "engine" / "models"
        found = Path(models["path"])
        if found.resolve() != target.resolve():
            choice = requested_model_choice(argv)
            if choice is None:
                choice = ask_model_move(str(found), str(target))
            if choice:
                report_move = move_tree(found, target)
                if report_move["ok"]:
                    models["path"] = str(target)
                    moved_line = (f"moved {report_move['files']} files "
                                  f"({report_move['bytes'] / (1024 ** 3):.1f} GB) "
                                  f"to {target}")
                else:
                    moved_line = (f"move failed, left in place: "
                                  f"{len(report_move['failed'])} files")
            elif choice is False:
                moved_line = "left where it was (he chose no)"
            else:
                moved_line = "no answer; left where it was"
        point_config_at_models(dst, models["path"])

    exe = dst / "Wakil.exe"
    icon = dst / "assets" / "wakil.ico"
    uninstall = dst / "Uninstall-Wakil.cmd"
    uninstall.write_text(uninstaller_text(dst), encoding="utf-8")
    try:
        (dst / "Wakil-Diagnose.cmd").write_text(diagnose_text(), encoding="utf-8")
    except OSError:
        pass
    try:
        desktop = Path(os.environ.get("USERPROFILE", "")) / "Desktop"
        make_shortcut(desktop / f"{APP_NAME}.lnk", exe, dst, exe)
        start = (Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows"
                 / "Start Menu" / "Programs")
        make_shortcut(start / f"{APP_NAME}.lnk", exe, dst, exe)
    except OSError:
        pass
    try:
        register_uninstall(dst, exe, uninstall)
    except OSError:
        pass

    report = [
        f"Wakil {VERSION}",
        f"installed to: {dst}",
        f"drive chosen: {drive}:",
        f"payload items: {len(written)}",
        f"engine: {engine.get('reason')} -> {engine.get('path')}"
        + (f" | {engine.get('message')}" if engine.get("message") else ""),
        ("models: found at " + models["path"] + (" | " + moved_line if moved_line else "") + " (" + str(models["blobs"]) +
         " files, " + f"{models['bytes'] / (1024 ** 3):.1f} GB" +
         (", " + ", ".join(models["models"]) if models["models"] else "") + ")")
        if models["found"] else
        "models: none found on this machine; the wizard offers the download",
        "downloads during install: none",
        "at: " + time.strftime("%Y-%m-%dT%H:%M:%S"),
    ]
    if model_pack.get("reason") != "no_model_pack":
        # حزمة الموديل: سطر واحد بس لما يكون فيه حزمة. غيابها مش حدث.
        report.insert(4, f"model pack: {model_pack.get('reason')} -> "
                         f"{model_pack.get('path')}"
                         + (f" | {model_pack.get('message')}"
                            if model_pack.get("message") else ""))
    write_report(dst, report)
    subprocess.Popen([str(exe)], cwd=str(dst), close_fds=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
