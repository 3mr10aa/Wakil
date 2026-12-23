"""Finding and installing the engine pack, without a 1.8 GB download.

The installer looks for ``engine-pack-0.0.1.zip`` beside itself. That is fine
until the pack arrives later, or lands in Downloads, or the installer was run
before the pack was saved. Amr's rule: the app must say exactly what it looked
for and where, and must use the pack he already has instead of downloading the
engine again.

So this module owns three things:

* :func:`candidate_paths` — every place a pack could reasonably be, named.
* :func:`find_pack` — the first one that exists, plus the full list it searched
  so the screen can say where it looked instead of shrugging.
* :func:`install_pack` — unpack it into ``engine\\`` and prove ollama.exe landed.
"""
from __future__ import annotations

import os
import zipfile
from pathlib import Path

PACK_NAME = "engine-pack-0.0.1.zip"
# What our pack is. A file with the right name and the wrong bytes is not ours,
# and must never be unpacked into the app folder.
PACK_SHA256 = {
    "engine-pack-0.0.1.zip":
        "ac00bf92456cf1511f5dfe8f16bdff6c49af7e2ed401dfa631cdf6b1d8fc3ba3",
}
EXPECTED_SHA256 = PACK_SHA256[PACK_NAME]


def file_sha256(path: str | Path) -> str:
    import hashlib
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_pack(path: str | Path) -> dict:
    """Is this file the pack we built? Name is not evidence; bytes are."""
    path = Path(path)
    try:
        actual = file_sha256(path)
    except OSError as exc:
        return {"ok": False, "message": f"مش قادر أقرأ الملف: {exc}"}
    expected = EXPECTED_SHA256
    if actual != expected:
        return {"ok": False, "actual": actual, "expected": expected,
                "message": (f"الملف {path.name} مش حزمة وكيل المتوقعة — "
                            f"بصمته {actual[:16]}… والمتوقع {expected[:16]}…؛ "
                            "مش هيتفك.")}
    return {"ok": True, "sha256": actual}


def app_root(cfg=None) -> Path:
    if cfg is not None and hasattr(cfg, "package_root"):
        return Path(cfg.package_root())
    from .config import Config
    return Config.package_root()


def candidate_paths(cfg=None, extra: str = "") -> list[Path]:
    """Every folder worth looking in, in the order a person would expect."""
    root = app_root(cfg)
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    downloads = home / "Downloads"
    desktop = home / "Desktop"
    found: list[Path] = []
    if extra:
        found.append(Path(extra).expanduser())
    found += [
        root / PACK_NAME,                      # beside the installed app
        root.parent / PACK_NAME,               # beside the installer
        downloads / PACK_NAME,
        desktop / PACK_NAME,
    ]
    configured = str(getattr(cfg, "engine_pack_path", "") or "").strip()
    if configured:
        found.append(Path(configured).expanduser())
    # the folder the app was started from (double-clicked installer)
    try:
        found.append(Path.cwd() / PACK_NAME)
    except OSError:
        pass
    # and anything the browser renamed: "engine-pack-0.0.1 (1).zip"
    for folder in {p.parent for p in found}:
        try:
            for extra in sorted(folder.glob("engine-pack*.zip")):
                found.append(extra)
        except OSError:
            continue
    unique: list[Path] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique


def find_pack(cfg=None, extra: str = "") -> dict:
    """The first pack that exists, and the list that was searched either way."""
    searched = candidate_paths(cfg, extra)
    for path in searched:
        try:
            if path.is_file() and path.stat().st_size > 256:
                return {"found": True, "path": str(path),
                        "searched": [str(p) for p in searched]}
        except OSError:
            continue
    return {"found": False, "path": "", "searched": [str(p) for p in searched]}


def install_pack(cfg, pack_path: str) -> dict:
    """Unpack the pack into the app's engine folder and prove the binary."""
    root = app_root(cfg)
    engine = root / "engine"
    archive = Path(pack_path).expanduser()
    if not archive.is_file():
        return {"ok": False, "message": f"مفيش ملف حزمة في {archive}."}
    binary = engine / "ollama.exe"
    if binary.is_file():
        return {"ok": True, "message": "المحرك موجود بالفعل في مجلد البرنامج.",
                "path": str(binary)}
    check = verify_pack(archive)
    if not check.get("ok"):
        return {"ok": False, "reason": "wrong_pack", **check}
    engine.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive) as bundle:
            names = bundle.namelist()
            if any("cuda_v1" in name for name in names):
                return {"ok": False,
                        "message": "الحزمة دي فيها مكتبات CUDA — مش حزمتنا."}
            bundle.extractall(engine)
    except (OSError, zipfile.BadZipFile) as exc:
        return {"ok": False, "message": f"الحزمة مش مقروءة: {exc}"}
    if not binary.is_file():
        for candidate in engine.rglob("ollama.exe"):
            for item in candidate.parent.iterdir():
                if item.is_dir():
                    continue
                item.replace(engine / item.name)
            break
    (engine / "models").mkdir(parents=True, exist_ok=True)
    if not binary.is_file():
        return {"ok": False,
                "message": "الحزمة اتفكت بس مفيش ollama.exe جوّاها."}
    from .tomlwrite import rewrite
    try:
        rewrite(getattr(cfg, "config_path", root / "config.toml"),
                {"engine_pack_path": str(archive)})
    except (OSError, ValueError):
        pass
    return {"ok": True, "path": str(binary),
            "message": "المحرك اتفك من الحزمة اللي عندك — مش محتاج تنزيل."}


def describe_search(result: dict) -> str:
    """One line naming the file and the folders, for the health card."""
    names = ", ".join(result.get("searched", [])[:4])
    return f"دورت على {PACK_NAME} في: {names}"
