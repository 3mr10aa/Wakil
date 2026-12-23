"""Updating the app in place, from the release feed.

Amr's requirement (21 Dec): a future update must be a small update from the
repository, not a fresh full download, and it must not touch his data folder.

The rules this module exists to enforce:

* **The feed is configuration, not a guess.** Nothing here knows the repository
  name. ``[update] repo`` or ``[update] feed_url`` in config.toml decides where
  to look; with neither set, ``check()`` says ``not_configured`` and stops.
  Guessing coordinates would either 404 forever or, worse, pull a binary from
  the wrong place.
* **A download is verified before it is allowed near the app.** Size when the
  feed gives one, SHA-256 when the feed gives one, and the first two bytes must
  be ``MZ``. A truncated or substituted file is refused, never swapped in.
* **Only the program file is replaced.** ``data\\``, ``workspace\\``,
  ``config.toml`` and ``logs\\`` are never read or written here. The swap runs
  from a small batch file that waits for this process to exit, copies the new
  ``Wakil.exe`` over the old one, and starts it again — no reinstall, no
  installer, no admin.
* **A failed swap leaves the old build in place.** The previous ``Wakil.exe``
  is kept as ``updates\\Wakil-previous.exe`` and the batch file restores it if
  the copy never succeeds.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_ASSET = "Wakil.exe"
GITHUB_LATEST = "https://api.github.com/repos/{repo}/releases/latest"
MAX_BYTES = 400 * 1024 * 1024      # a sanity ceiling for a program update


def current_version() -> str:
    from . import __version__
    return str(__version__)


def parse_version(text: str) -> tuple[int, ...]:
    """'v0.0.10' -> (0, 0, 10). A trailing -beta/+build is ignored."""
    raw = str(text or "").strip()
    if raw[:1] in ("v", "V"):
        raw = raw[1:]
    for cut in ("-", "+"):
        raw = raw.split(cut, 1)[0]
    parts: list[int] = []
    for chunk in raw.split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts)


def is_newer(remote: str, local: str) -> bool:
    return parse_version(remote) > parse_version(local)


def feed_url(cfg) -> str:
    """Explicit feed URL wins; otherwise the repo's latest release."""
    url = str(getattr(cfg, "update_feed_url", "") or "").strip()
    if url:
        return url
    repo = str(getattr(cfg, "update_repo", "") or "").strip().strip("/")
    if repo:
        return GITHUB_LATEST.format(repo=repo)
    return ""


def parse_release(payload: dict, asset_name: str = DEFAULT_ASSET) -> dict:
    """One shape for both feeds: GitHub releases and a plain JSON document.

    GitHub:   {"tag_name": "v0.0.2", "name": ..., "body": ...,
               "assets": [{"name": "Wakil.exe", "browser_download_url": ...,
                           "size": 123, "digest": "sha256:..."}]}
    Plain:    {"version": "0.0.2", "url": "...", "size": 123, "sha256": "...",
               "notes": "..."}
    """
    if not isinstance(payload, dict):
        raise ValueError("feed is not a JSON object")
    if "tag_name" in payload or "assets" in payload:
        version = str(payload.get("tag_name") or payload.get("name") or "")
        notes = str(payload.get("body") or "")
        assets = [a for a in payload.get("assets") or [] if isinstance(a, dict)]
        chosen = None
        for asset in assets:
            if str(asset.get("name", "")).lower() == asset_name.lower():
                chosen = asset
                break
        if chosen is None:
            for asset in assets:
                if str(asset.get("name", "")).lower().endswith(".exe"):
                    chosen = asset
                    break
        if chosen is None:
            return {"version": version, "notes": notes, "url": "", "size": 0,
                    "sha256": "", "assets": [a.get("name") for a in assets],
                    "error": "no_exe_asset"}
        digest = str(chosen.get("digest") or "")
        sha = digest.split(":", 1)[1] if digest.lower().startswith("sha256:") else ""
        return {"version": version, "notes": notes,
                "url": str(chosen.get("browser_download_url") or ""),
                "size": int(chosen.get("size") or 0), "sha256": sha.lower(),
                "asset": str(chosen.get("name") or ""),
                "assets": [a.get("name") for a in assets], "error": ""}
    version = str(payload.get("version") or payload.get("tag") or "")
    sha = str(payload.get("sha256") or "").lower()
    return {"version": version, "notes": str(payload.get("notes") or ""),
            "url": str(payload.get("url") or ""),
            "size": int(payload.get("size") or 0), "sha256": sha,
            "asset": str(payload.get("asset") or asset_name),
            "assets": [], "error": "" if version and payload.get("url") else
            "incomplete_feed"}


def check(cfg, opener=None, local_version: str = "") -> dict:
    """Ask the feed what the newest version is. Never raises."""
    local = local_version or current_version()
    url = feed_url(cfg)
    if not getattr(cfg, "update_enabled", True):
        return {"configured": False, "current": local, "latest": "",
                "update_available": False,
                "message": "التحديث التلقائي مقفول في الإعدادات."}
    if not url:
        return {"configured": False, "current": local, "latest": "",
                "update_available": False,
                "message": ("مفيش مستودع تحديث متظبّط — حدّد [update] repo "
                            "أو feed_url في config.toml.")}
    fetch = opener or (lambda u: urllib.request.urlopen(u, timeout=20))
    try:
        with fetch(url) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"configured": True, "current": local, "latest": "",
                    "update_available": False, "feed": url,
                    "message": "المستودع مش منشور عليه إصدارات لسه (404)."}
        return {"configured": True, "current": local, "latest": "",
                "update_available": False, "feed": url,
                "message": f"قراءة التحديثات رجعت {exc.code}."}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"configured": True, "current": local, "latest": "",
                "update_available": False, "feed": url,
                "message": f"مش قادر أوصل للتحديثات: {type(exc).__name__}."}
    try:
        release = parse_release(payload, str(getattr(cfg, "update_asset", "") or DEFAULT_ASSET))
    except ValueError as exc:
        return {"configured": True, "current": local, "latest": "",
                "update_available": False, "feed": url,
                "message": f"ملف التحديثات شكله غلط: {exc}"}
    latest = release["version"]
    newer = bool(latest) and is_newer(latest, local)
    result = {"configured": True, "current": local, "latest": latest,
              "update_available": newer, "feed": url, "notes": release["notes"],
              "url": release["url"], "size": release["size"],
              "sha256": release["sha256"], "asset": release.get("asset", "")}
    if release["error"]:
        result["update_available"] = False
        result["message"] = {
            "no_exe_asset": "الإصدار الجديد مالوش ملف EXE مرفق.",
            "incomplete_feed": "ملف التحديثات ناقص (نسخة أو رابط).",
        }.get(release["error"], "ملف التحديثات ناقص.")
        return result
    result["message"] = (f"فيه إصدار أحدث: {latest} (عندك {local})."
                         if newer else f"إنت على آخر إصدار ({local}).")
    return result


def download(url: str, dest: Path, opener=None, expect_size: int = 0,
             expect_sha256: str = "") -> dict:
    """Stream one file to ``dest`` and prove it before anyone can run it."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    fetch = opener or (lambda u: urllib.request.urlopen(u, timeout=60))
    digest = hashlib.sha256()
    written = 0
    with fetch(url) as response, open(part, "wb") as handle:
        while True:
            chunk = response.read(262_144)
            if not chunk:
                break
            written += len(chunk)
            if written > MAX_BYTES:
                part.unlink(missing_ok=True)
                return {"ok": False, "reason": "too_large", "size": written,
                        "message": "ملف التحديث أكبر من الحد المسموح."}
            digest.update(chunk)
            handle.write(chunk)
    if expect_size and written != expect_size:
        part.unlink(missing_ok=True)
        return {"ok": False, "reason": "size_mismatch", "size": written,
                "expected": expect_size,
                "message": f"حجم التحديث مختلف: {written} بدل {expect_size}."}
    sha = digest.hexdigest()
    if expect_sha256 and sha != expect_sha256.lower():
        part.unlink(missing_ok=True)
        return {"ok": False, "reason": "hash_mismatch", "sha256": sha,
                "expected": expect_sha256,
                "message": "بصمة التحديث مش مطابقة — اترفض."}
    with open(part, "rb") as handle:
        head = handle.read(2)
    if head != b"MZ":
        part.unlink(missing_ok=True)
        return {"ok": False, "reason": "not_an_exe", "sha256": sha,
                "message": "الملف اللي نزل مش برنامج ويندوز (مفيش MZ) — اترفض."}
    part.replace(dest)
    return {"ok": True, "path": str(dest), "size": written, "sha256": sha}


def swap_script(new_exe: str, target: str, previous: str = "",
                relaunch: bool = True, tries: int = 90) -> str:
    """A batch file that replaces the program once this process is gone."""
    lines = [
        "@echo off",
        "setlocal",
        f'cd /d "%~dp0"',
        "set n=0",
        ":retry",
        f'copy /Y "{new_exe}" "{target}" >nul 2>&1',
        "if not errorlevel 1 goto done",
        "set /a n+=1",
        f"if %n% GEQ {tries} goto failed",
        "timeout /t 2 /nobreak >nul",
        "goto retry",
        ":failed",
    ]
    if previous:
        lines += [f'copy /Y "{previous}" "{target}" >nul 2>&1',
                  'echo Wakil: update copy failed, previous build restored.'
                  '>"update-error.txt"']
    lines += ["goto end", ":done"]
    if relaunch:
        lines.append(f'start "" "{target}"')
    lines += ["del \"%~f0\"", ":end", "endlocal"]
    return "\r\n".join(lines) + "\r\n"


def prepare_apply(cfg, release: dict, root: Path, opener=None,
                  local_version: str = "") -> dict:
    """Download the new build and stage the swap. Touches nothing else."""
    local = local_version or current_version()
    if not release.get("url"):
        return {"ok": False, "reason": "no_url",
                "message": "مفيش رابط تنزيل في الإصدار الجديد."}
    if not is_newer(release.get("version", ""), local):
        return {"ok": False, "reason": "not_newer",
                "message": f"الإصدار {release.get('version')} مش أحدث من {local}."}
    root = Path(root)
    updates = root / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    name = f"Wakil-{parse_version(release['version'])[0]}." \
           f"{parse_version(release['version'])[1]}." \
           f"{parse_version(release['version'])[2]}.exe"
    staged = download(release["url"], updates / name, opener=opener,
                      expect_size=int(release.get("size") or 0),
                      expect_sha256=str(release.get("sha256") or ""))
    if not staged.get("ok"):
        return {"ok": False, "reason": staged.get("reason", "download_failed"),
                "message": staged.get("message", "التنزيل فشل.")}
    target = root / "Wakil.exe"
    previous = updates / "Wakil-previous.exe"
    try:
        if target.is_file():
            previous.write_bytes(target.read_bytes())
    except OSError:
        previous = Path("")
    script = updates / "apply-update.cmd"
    script.write_text(swap_script(str(updates / name), str(target),
                                  str(previous) if previous else ""),
                      encoding="utf-8")
    return {"ok": True, "staged": str(updates / name), "script": str(script),
            "target": str(target), "size": staged["size"],
            "sha256": staged["sha256"], "version": release["version"],
            "message": (f"التحديث {release['version']} اتنزّل واتأكد — "
                        "هيتركب لما البرنامج يقفل ويفتح لوحده.")}


def launch_apply(script: Path, runner=None) -> dict:
    """Start the swap batch file detached, so this process can exit."""
    runner = runner or subprocess.Popen
    if os.name != "nt":
        return {"ok": False, "reason": "not_windows",
                "message": "تركيب التحديث ده على ويندوز بس."}
    try:
        runner(["cmd", "/c", "start", "", "/min", str(script)],
               cwd=str(Path(script).parent), close_fds=True)
    except OSError as exc:
        return {"ok": False, "reason": "spawn_failed",
                "message": f"مش قادر أشغّل ملف التحديث: {exc}"}
    return {"ok": True, "message": "البرنامج هيقفل ويفتح على النسخة الجديدة."}


def status(cfg, root: Path) -> dict:
    """What the window shows without going to the network."""
    root = Path(root)
    return {"current": current_version(),
            "configured": bool(feed_url(cfg)),
            "feed": feed_url(cfg),
            "staged": sorted(p.name for p in (root / "updates").glob("Wakil-*.exe"))
            if (root / "updates").is_dir() else [],
            "frozen": bool(getattr(sys, "frozen", False))}
