"""Where the models live, and moving them without breaking anything.

Amr's requirement (21 Dec): the models sit inside the app's own folder, the app
reads whatever model is placed there, and when he points the app at a folder on
another drive the models move there and the app keeps working — no path left
behind that points at nothing.

What that means in code:

* One setting decides: ``[agent] models_dir`` in config.toml. Empty means
  ``<app>\\engine\\models``. Every read of the models folder goes through
  :func:`models_dir`, so there is exactly one answer to "where are the models".
* A move is copy-then-verify-then-delete, file by file. A file already present
  at the destination with the same size is not copied twice, so an interrupted
  move can simply be run again.
* The engine is restarted against the new folder, because ``OLLAMA_MODELS`` is
  read once at start. Moving the folder without restarting would leave the
  engine writing to the old path — the exact "path left behind" to avoid.
"""
from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

MODELS_SUBDIRS = ("blobs", "manifests")


def app_root(cfg=None) -> Path:
    if cfg is not None and hasattr(cfg, "package_root"):
        return Path(cfg.package_root())
    from .config import Config
    return Config.package_root()


def default_dir(cfg=None) -> Path:
    return app_root(cfg) / "engine" / "models"


def models_dir(cfg=None) -> Path:
    """The one answer to 'where are the models'."""
    raw = str(getattr(cfg, "models_dir", "") or "").strip()
    if not raw:
        return default_dir(cfg)
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = app_root(cfg) / path
    return path


def _prune(path: Path, stop: Path) -> None:
    """Remove empty folders left behind, never the stop folder itself."""
    for current, dirs, files in os.walk(path, topdown=False):
        here = Path(current)
        if here == stop:
            continue
        if not any(here.iterdir()):
            here.rmdir()


def _name_from_manifest_path(rel: tuple[str, ...]) -> str:
    """اسم الموديل من مسار المانيفست.

    ``manifests/<registry host>/[library/]<owner>/<model>/<tag>`` → الاسم
    ``owner/model:tag``. الموديلات الرسمية بتبقى ``model:tag``. من غير كده
    أي موديل باسم فيه مالك (زي huihui_ai/...) كان بيتقرا غلط.
    """
    parts = [p for p in rel if p]
    if parts and "." in parts[0]:
        parts = parts[1:]
    if parts and parts[0] == "library":
        parts = parts[1:]
    if len(parts) >= 2:
        return "/".join(parts[:-1]) + ":" + parts[-1]
    return "/".join(parts)


def inventory(root: Path) -> dict:
    """What is actually on disk, counted without starting the engine."""
    root = Path(root)
    files = 0
    total = 0
    manifests: list[str] = []
    blobs = root / "blobs"
    if blobs.is_dir():
        for item in blobs.iterdir():
            if item.is_file():
                files += 1
                try:
                    total += item.stat().st_size
                except OSError:
                    pass
    man = root / "manifests"
    if man.is_dir():
        for item in man.rglob("*"):
            if item.is_file():
                # manifests/registry.ollama.ai/library/qwen2.5/7b -> qwen2.5:7b
                rel = item.relative_to(man).parts
                if len(rel) >= 2:
                    manifests.append(_name_from_manifest_path(rel))
    return {"path": str(root), "blob_files": files, "bytes": total,
            "models": sorted(set(manifests)), "exists": root.is_dir()}


def installed_detail(root: Path) -> dict:
    """اللي متثبت فعلاً على الجهاز، من مجلد الموديلات نفسه.

    المانيفست هو اللي بيقول اسم الموديل وطبقاته، والبلوبات هي الملفات. بنقرا
    الاتنين ونطابقهم: موديل كامل، موديل ناقص طبقة، مانيفست تالف، بلوب مالوش
    مانيفست، وملف GGUF محطوط بإيده. أي حاجة في المجلد بتتقال — ما بنسيبش ملف
    من غير ما نقول إنه موجود.
    """
    import json

    root = Path(root)
    out: dict = {"path": str(root), "exists": root.is_dir(), "models": [],
                 "unmapped": [], "loose": [], "total_bytes": 0}
    if not out["exists"]:
        return out
    blobs_dir = root / "blobs"
    blobs: dict[str, int] = {}
    if blobs_dir.is_dir():
        for item in blobs_dir.iterdir():
            if item.is_file():
                try:
                    blobs[item.name] = item.stat().st_size
                except OSError:
                    blobs[item.name] = 0
    used: set[str] = set()
    manifests_dir = root / "manifests"
    if manifests_dir.is_dir():
        for path in sorted(manifests_dir.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(manifests_dir).parts
            name = _name_from_manifest_path(rel)
            row = {"name": name, "files": 0, "size_bytes": 0, "declared_bytes": 0,
                   "missing": 0, "manifest": str(path), "state": "",
                   "model_bytes": 0, "model_digest": "", "context": 0,
                   "params": {}}
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                layers = data.get("layers") or []
            except (OSError, json.JSONDecodeError):
                row["state"] = "مانيفست تالف"
                out["models"].append(row)
                continue
            for layer in layers:
                digest = str((layer or {}).get("digest", ""))
                key = digest.replace("sha256:", "sha256-")
                size = int((layer or {}).get("size") or 0)
                row["declared_bytes"] += size
                if key in blobs:
                    used.add(key)
                    row["files"] += 1
                    row["size_bytes"] += blobs[key]
                else:
                    row["missing"] += 1
                media = str((layer or {}).get("mediaType", ""))
                if media.endswith(".params") and key in blobs:
                    # طبقة الإعدادات: فيها num_ctx وغيره. بنقراها بدل ما نخمّن.
                    try:
                        raw = (blobs_dir / key).read_text(encoding="utf-8",
                                                          errors="replace")
                    except OSError:
                        raw = ""
                    for line in raw.splitlines():
                        bits = line.split()
                        if len(bits) == 2:
                            row["params"][bits[0]] = bits[1]
                    try:
                        row["context"] = int(row["params"].get("num_ctx", 0))
                    except (TypeError, ValueError):
                        row["context"] = 0
                if media.endswith(".model"):
                    row["model_bytes"] = size
                    row["model_digest"] = digest.replace("sha256:", "")
            row["state"] = "ناقص" if row["missing"] else "كامل"
            out["models"].append(row)
    for name, size in sorted(blobs.items()):
        if name not in used:
            out["unmapped"].append({"name": name, "size_bytes": size})
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        parts = path.relative_to(root).parts
        if parts and parts[0] in ("blobs", "manifests"):
            continue
        if path.name.startswith("."):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        row = {"name": path.name, "path": str(path), "size_bytes": size}
        if path.suffix.lower() == ".gguf":
            # الملف المحطوط بإيده: نقرا هيدره بدل ما نقول «ملف عادي» وخلاص.
            from .gguf import describe, read_header
            info = read_header(path)
            row["gguf"] = info
            row["gguf_line"] = describe(info)
        out["loose"].append(row)
    out["total_bytes"] = (sum(row["size_bytes"] for row in out["models"])
                          + sum(row["size_bytes"] for row in out["unmapped"])
                          + sum(row["size_bytes"] for row in out["loose"]))
    return out


def installed_from_disk(cfg=None) -> list[str]:
    """Model names readable straight from the folder, engine or not."""
    return inventory(models_dir(cfg))["models"]


def set_config_key(text: str, key: str, value: str,
                   section: str = "agent") -> str:
    """Set one key with a properly escaped TOML string (see agent/tomlwrite)."""
    from .tomlwrite import set_key
    return set_key(text, key, value, section=section)


def persist(cfg, path: Path) -> dict:
    """Write models_dir to config.toml and update the live config object."""
    from .tomlwrite import write_verified
    target = Path(getattr(cfg, "config_path", "config.toml"))
    if target.is_file():
        text = target.read_text(encoding="utf-8")
        write_verified(target, set_config_key(text, "models_dir", str(path)))
    cfg.models_dir = str(path)
    return {"config": str(target), "models_dir": str(path)}


def move_models(src: Path, dst: Path) -> dict:
    """Copy everything across, prove it, then remove the source files."""
    src, dst = Path(src), Path(dst)
    result = {"from": str(src), "to": str(dst), "files": 0, "bytes": 0,
              "skipped": 0, "failed": [], "ok": True}
    if src.resolve() == dst.resolve():
        result["message"] = "المجلد هو هو — مفيش حاجة تتنقل."
        return result
    dst.mkdir(parents=True, exist_ok=True)
    for name in MODELS_SUBDIRS:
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
                    result["skipped"] += 1
                else:
                    shutil.copy2(item, target)
                    if target.stat().st_size != size:
                        raise OSError(f"size mismatch after copy: {rel}")
                    result["files"] += 1
                    result["bytes"] += size
                item.unlink()
            except OSError as exc:
                result["failed"].append(f"{rel}: {exc}")
    if result["failed"]:
        result["ok"] = False
        result["message"] = (f"اتنقل {result['files']} ملف، وفشل "
                             f"{len(result['failed'])} — الملفات القديمة زي ما هي.")
        return result
    _prune(src, src)
    result["message"] = (f"اتنقل {result['files']} ملف "
                         f"({result['bytes'] / (1024 * 1024):.0f} ميجا) "
                         f"لـ{dst}.")
    return result


def relocate(cfg, new_dir: str, engine=None, move: bool = True) -> dict:
    """Point the app at a new models folder, moving what is already there."""
    current = models_dir(cfg)
    target = Path(new_dir).expanduser()
    if not target.is_absolute():
        return {"ok": False, "message": "لازم مسار كامل (مثال D:\\Wakil\\models)."}
    target.mkdir(parents=True, exist_ok=True)
    was_running = bool(engine is not None and getattr(engine, "process", None)
                       and engine.process.poll() is None)
    if was_running:
        engine.stop()
    report = {"ok": True, "message": "", "from": str(current), "to": str(target)}
    if move and current.is_dir() and current.resolve() != target.resolve():
        report.update(move_models(current, target))
    persist(cfg, target)
    if engine is not None:
        engine.models = target
        if was_running:
            started = engine.start()
            report["engine"] = started.get("reason", "")
    report.setdefault("message", f"الموديلات بقت في {target}.")
    return report


def candidate_dirs(cfg=None) -> list[Path]:
    """Every place a model from earlier work could plausibly sit."""
    import os as _os
    home = Path(_os.environ.get("USERPROFILE", str(Path.home())))
    local = Path(_os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
    found: list[Path] = [models_dir(cfg)]
    env = _os.environ.get("OLLAMA_MODELS", "").strip()
    if env:
        found.append(Path(env))
    found += [
        home / ".ollama" / "models",
        local / "Ollama" / "models",
        local / "Programs" / "Ollama" / "models",
        home / ".cache" / "lm-studio" / "models",
        home / "AppData" / "Local" / "LM-Studio" / "models",
    ]
    root = app_root(cfg)
    for letter in ("C", "D", "E", "F"):
        base = Path(f"{letter}:\\")
        try:
            if not base.exists():
                continue
        except OSError:
            continue
        found += [base / "Wakil" / "engine" / "models",
                  base / "Wakili" / "engine" / "models",
                  base / "Wakili" / "models",
                  base / "Ollama" / "models",
                  base / "models"]
    found.append(root / "engine" / "models")
    unique: list[Path] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique


def scan(cfg=None) -> dict:
    """Which of those folders actually hold models, and what is in them."""
    hits = []
    checked = []
    for candidate in candidate_dirs(cfg):
        checked.append(str(candidate))
        try:
            if not candidate.is_dir():
                continue
        except OSError:
            continue
        info = inventory(candidate)
        if info["blob_files"]:
            hits.append(info)
    inside_app = str(models_dir(cfg)).startswith(str(app_root(cfg)))
    return {"found": hits, "checked": checked, "inside_app": inside_app,
            "app_models_dir": str(app_root(cfg) / "engine" / "models"),
            "current": str(models_dir(cfg))}
